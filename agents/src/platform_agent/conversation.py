"""What each agent received and answered, to audit a run or find out why it did something.

The checkpoints have only the result of each step (ADR 0004). Here each message, tool call,
tool result, error and decision of a person is one event. An event is written as soon as it
happens, and never changes. Another place to keep them only needs the methods of `EventStore`.
"""

import re
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from .errors import ServiceError

HIDDEN = "[hidden]"
Kind = Literal["message", "tool_call", "tool_result", "error", "decision"]

# The keys and tokens that we know by their shape. The ones of the run are also hidden by their value.
_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)"
    r"|\bsk-[\w-]{16,}"
    r"|\bgh[opsur]_[\w.-]{16,}"
    r"|\bgithub_pat_\w{16,}"
    r"|\bxox[a-z]-[\w-]{10,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|(?<=://)[^\s:/@]+:[^\s/@]+(?=@)",
    re.DOTALL,
)

_TABLE = """
SELECT pg_advisory_xact_lock(85);
CREATE TABLE IF NOT EXISTS conversation_events (
    id uuid PRIMARY KEY,
    run_id text NOT NULL,
    position integer NOT NULL,
    step text NOT NULL,
    agent text NOT NULL,
    organization text NOT NULL,
    repository text NOT NULL,
    kind text NOT NULL,
    content jsonb NOT NULL,
    tokens integer NOT NULL,
    cost double precision,  -- in US$, and empty when the gateway did not say
    created_at timestamptz NOT NULL,
    UNIQUE (run_id, position)
);
CREATE OR REPLACE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'an event of a conversation never changes'; END $$;
CREATE OR REPLACE TRIGGER conversation_events_never_change
    BEFORE UPDATE ON conversation_events FOR EACH ROW EXECUTE FUNCTION refuse_change();
"""

# The database gives the position, so a run that continues goes on from where it stopped.
_INSERT = """
INSERT INTO conversation_events
    (id, run_id, position, step, agent, organization, repository, kind, content, tokens, cost, created_at)
SELECT %(id)s, %(run_id)s, coalesce(max(position), 0) + 1, %(step)s, %(agent)s, %(organization)s,
    %(repository)s, %(kind)s, %(content)s, %(tokens)s, %(cost)s, %(created_at)s
FROM conversation_events WHERE run_id = %(run_id)s
ON CONFLICT (id) DO NOTHING
"""

# A run goes away as a whole, because half of a conversation would be misleading.
_DELETE = """
DELETE FROM conversation_events WHERE run_id IN (
    SELECT run_id FROM conversation_events
    GROUP BY run_id HAVING max(created_at) < now() - make_interval(days => %s)
)
RETURNING run_id
"""


@dataclass(frozen=True)
class Event:
    run_id: str
    step: str
    agent: str
    organization: str
    repository: str
    kind: Kind
    content: dict[str, Any]
    tokens: int = 0
    cost: float | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class EventStore(Protocol):
    def append(self, event: Event) -> None:
        """Save it after the others of its run. The same event can arrive twice, and is saved once."""


class PostgresEvents:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def append(self, event: Event) -> None:
        with _explained():
            self.connection.execute(_INSERT, {**vars(event), "content": Jsonb(event.content)})

    def events(self, run_id: str) -> list[Event]:
        """The conversation of a run, in order."""
        columns = "run_id, step, agent, organization, repository, kind, content, tokens, cost, id, created_at"
        query = f"SELECT {columns} FROM conversation_events WHERE run_id = %s ORDER BY position"  # noqa: S608
        with _explained(), self.connection.cursor(row_factory=class_row(Event)) as cursor:
            return cursor.execute(query, (run_id,)).fetchall()

    def delete_older(self, days: int) -> int:
        """Delete the runs without an event in the last days, and return how many they were."""
        with _explained():
            return len(set(self.connection.execute(_DELETE, (days,)).fetchall()))


class Recorder:
    """Write the events of one run, without its keys and tokens.

    An error here stops the run, because a conversation with a gap that nobody sees is worse than none.
    """

    def __init__(self, store: EventStore, run_id: str, repo: str, secrets: Iterable[str] = ()) -> None:
        self.store = store
        self.run_id = run_id
        self.organization, _, self.repository = repo.partition("/")
        self.secrets = set(secrets)
        self.last_error: Exception | None = None

    def hide(self, secret: str) -> str:
        """Never save this text. Returns it, to use where the secret is created."""
        self.secrets.add(secret)
        return secret

    def add(
        self,
        kind: Kind,
        content: dict[str, Any],
        *,
        step: str,
        agent: str = "",
        tokens: int = 0,
        cost: float | None = None,
        same_as: str = "",
    ) -> None:
        """`same_as` names an event that a step can record again when it runs twice."""
        identity = {"id": uuid.uuid5(uuid.NAMESPACE_URL, f"{self.run_id}/{same_as}")} if same_as else {}
        self.store.append(
            Event(
                run_id=self.run_id,
                step=step,
                agent=agent,
                organization=self.organization,
                repository=self.repository,
                kind=kind,
                content=self._clean(content),
                tokens=tokens,
                cost=cost,
                **identity,
            )
        )

    def error(self, error: Exception, *, step: str, agent: str = "") -> None:
        """The same error passes through several places on its way out, and is recorded in the first."""
        if error is not self.last_error:
            self.add("error", {"type": type(error).__name__, "text": str(error)}, step=step, agent=agent)
            self.last_error = error

    def _clean(self, value: Any) -> Any:
        if isinstance(value, str):
            for secret in sorted(filter(None, self.secrets), key=len, reverse=True):
                value = value.replace(secret, HIDDEN)
            value = _SECRETS.sub(HIDDEN, value)
            # Postgres refuses these two, and a model can write them.
            return value.replace("\0", "\ufffd").encode("utf-8", "replace").decode("utf-8")
        if isinstance(value, dict):
            return {self._clean(key): self._clean(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self._clean(item) for item in value]
        return value


@dataclass(frozen=True)
class AgentRecorder:
    """The recorder of one agent in one step."""

    recorder: Recorder
    step: str
    agent: str

    def add(self, kind: Kind, content: dict[str, Any], tokens: int = 0, cost: float | None = None) -> None:
        self.recorder.add(kind, content, step=self.step, agent=self.agent, tokens=tokens, cost=cost)

    def error(self, error: Exception) -> None:
        self.recorder.error(error, step=self.step, agent=self.agent)


@contextmanager
def open_conversations(database_url: str) -> Iterator[PostgresEvents]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(_TABLE)
        yield PostgresEvents(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record the conversation in the database: {error}") from error
