"""What the platform wrote to GitHub, and which run did it.

GitHub shows every write in the name of the App. Here each one has its run, step and agent. The
record starts before the write. So after a process stopped in the middle, the record says that
nobody knows how the write ended, and the run completes it when it continues.
"""

from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Literal, Protocol

import psycopg
from psycopg.rows import class_row

from .errors import ServiceError
from .hiding import hide_secrets
from .log import current

Kind = Literal["branch", "commit", "pull request", "text of the pull request", "label", "comment", "issue"]
# `unknown` is one that GitHub did not give.
WriteState = Literal["started", "failed", "done"]
PullRequestState = Literal["open", "merged", "closed", "unknown"]

_TABLE = """
SELECT pg_advisory_xact_lock(124);
CREATE TABLE IF NOT EXISTS github_writes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,  -- empty for the source, which has no run
    step text NOT NULL,
    agent text NOT NULL,
    repository text NOT NULL,
    kind text NOT NULL,
    target text NOT NULL,
    key text NOT NULL,  -- tells apart two writes of one kind to the same target
    pull_request integer,
    state text NOT NULL DEFAULT 'started' CHECK (state IN ('started', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 1,
    result text NOT NULL DEFAULT '',
    error text NOT NULL DEFAULT '',  -- the last one, also when a later attempt worked
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS github_writes_run_id ON github_writes (run_id);
CREATE INDEX IF NOT EXISTS github_writes_pull_request ON github_writes (pull_request);
CREATE TABLE IF NOT EXISTS pull_request_states (
    repository text NOT NULL,
    number integer NOT NULL,
    state text NOT NULL CHECK (state IN ('open', 'merged', 'closed', 'unknown')),
    checked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (repository, number)
);
-- Only when it is missing, because a change waits for everybody who uses the table.
DO $$ BEGIN
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'github_writes' AND column_name = 'attempt_id'
) THEN
    -- The last attempt of the run that wrote it, of `run_attempts`.
    ALTER TABLE github_writes ADD COLUMN attempt_id uuid;
END IF;
END $$;
"""

# A merge is final. A person can open a closed one again, so it is still asked, but less often.
_TO_CHECK = """
SELECT w.pull_request FROM (
    SELECT DISTINCT repository, pull_request FROM github_writes
    WHERE repository = %s AND pull_request IS NOT NULL
) w LEFT JOIN pull_request_states p ON p.repository = w.repository AND p.number = w.pull_request
WHERE p.state IS NULL
    OR p.state IN ('open', 'unknown') AND p.checked_at < now() - interval '10 minutes'
    OR p.state = 'closed' AND p.checked_at < now() - interval '1 day'
ORDER BY p.checked_at NULLS FIRST, w.pull_request LIMIT 20
"""

_NEWEST = """
SELECT id, state FROM github_writes
WHERE run_id = %(run_id)s AND repository = %(repository)s AND kind = %(kind)s AND target = %(target)s
    AND key = %(key)s
ORDER BY id DESC LIMIT 1
"""
_START = """
INSERT INTO github_writes (run_id, step, agent, repository, kind, target, key, pull_request,
    attempt_id)
VALUES (%(run_id)s, %(step)s, %(agent)s, %(repository)s, %(kind)s, %(target)s, %(key)s, %(pull_request)s,
    %(attempt_id)s)
RETURNING id
"""
_START_AGAIN = """
UPDATE github_writes
SET state = 'started', attempts = attempts + 1, attempt_id = %s, updated_at = now() WHERE id = %s
"""
_END = """
UPDATE github_writes
SET state = %s, result = %s, error = coalesce(nullif(%s, ''), error),
    pull_request = coalesce(%s, pull_request), updated_at = now()
WHERE id = %s
"""


@dataclass(frozen=True)
class Write:
    """One change on GitHub. Two equal ones of the same run are the same change, tried again.

    Only what has a `key` can be written again after it worked, such as a comment with the same text.
    """

    kind: Kind
    target: str
    pull_request: int | None = None
    key: str = ""


@dataclass(frozen=True)
class Saved:
    run_id: str
    step: str
    agent: str
    repository: str
    kind: str
    target: str
    state: str
    attempts: int
    result: str
    error: str
    created_at: datetime


@dataclass(frozen=True)
class ShownWrite(Saved):
    id: int
    state: WriteState
    # The older runs have no page.
    has_page: bool


@dataclass(frozen=True)
class WriteList:
    # What failed, or has no answer, comes first. Then the newest.
    writes: list[ShownWrite]
    # Of all the writes of this run and agent, also the ones that are not in the list.
    counts: dict[WriteState, int]
    # All the names, for the filter. An empty one is the source, which has no agent.
    agents: list[str]


_FILTER = (
    "(%(run_id)s::text IS NULL OR run_id = %(run_id)s) AND (%(agent)s::text IS NULL OR agent = %(agent)s)"
)


def list_writes(
    connection: psycopg.Connection,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    state: WriteState | None = None,
    limit: int = 100,
) -> WriteList:
    """The same records of `platform-agent writes`, for the pages."""
    values = {"run_id": run_id, "agent": agent, "state": state, "limit": limit}
    columns = ", ".join(f"w.{field.name}" for field in fields(ShownWrite) if field.name != "has_page")
    query = f"""
        SELECT {columns}, EXISTS (SELECT FROM runs WHERE run_id = w.run_id)
            OR EXISTS (SELECT FROM requests WHERE run_id = w.run_id) AS has_page
        FROM github_writes w WHERE {_FILTER} AND (%(state)s::text IS NULL OR state = %(state)s)
        ORDER BY state = 'done', id DESC LIMIT %(limit)s
    """  # noqa: S608 - only our own texts
    counts = f"SELECT state, count(*) FROM github_writes WHERE {_FILTER} GROUP BY state"  # noqa: S608
    with _explained():
        with connection.cursor(row_factory=class_row(ShownWrite)) as cursor:
            writes = cursor.execute(query, values).fetchall()
        found = dict(connection.execute(counts, values).fetchall())
        agents = connection.execute("SELECT DISTINCT agent FROM github_writes ORDER BY agent").fetchall()
    return WriteList(writes, found, [name for (name,) in agents])


class WriteStore(Protocol):
    def start(self, values: dict[str, object]) -> int:
        """Returns the number of the record, which is the same one for a new attempt."""

    def find(self, values: dict[str, object]) -> int | None:
        """The record of a write that is not known to be done."""

    def end(self, number: int, state: str, result: str, error: str, pull_request: int | None) -> None: ...


class PostgresWrites:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def find(self, values: dict[str, object]) -> int | None:
        with _explained():
            found = self.connection.execute(_NEWEST, values).fetchone()
        return found[0] if found and found[1] != "done" else None

    def start(self, values: dict[str, object]) -> int:
        with _explained():
            found = self.connection.execute(_NEWEST, values).fetchone()
            if found is None or (found[1] == "done" and values["key"]):
                return self.connection.execute(_START, values).fetchone()[0]
            self.connection.execute(_START_AGAIN, (values["attempt_id"], found[0]))
        return found[0]

    def end(self, number: int, state: str, result: str, error: str, pull_request: int | None) -> None:
        with _explained():
            self.connection.execute(_END, (state, result, error, pull_request, number))

    def of_run(self, run_id: str) -> list[Saved]:
        return self._read("run_id = %s ORDER BY id", (run_id,))

    def of_pull_request(self, repo: str, number: int) -> list[Saved]:
        """All that was written by the runs that opened it or changed it."""
        runs = "SELECT run_id FROM github_writes WHERE repository = %s AND pull_request = %s"
        return self._read(f"run_id IN ({runs}) ORDER BY id", (repo.lower(), number))

    def last(self, count: int) -> list[Saved]:
        return self._read("true ORDER BY id DESC LIMIT %s", (count,))[::-1]

    def pull_requests_to_check(self, repo: str) -> list[int]:
        """The ones of our runs whose end is not known yet. Only some, so that a read stays short."""
        with _explained():
            return [number for (number,) in self.connection.execute(_TO_CHECK, (repo.lower(),))]

    def save_pull_request(self, repo: str, number: int, state: PullRequestState) -> None:
        query = """
            INSERT INTO pull_request_states (repository, number, state) VALUES (%s, %s, %s)
            ON CONFLICT (repository, number) DO UPDATE SET state = excluded.state, checked_at = now()
        """
        with _explained():
            self.connection.execute(query, (repo.lower(), number, state))

    def _read(self, condition: str, values: tuple[object, ...]) -> list[Saved]:
        columns = ", ".join(field.name for field in fields(Saved))
        query = f"SELECT {columns} FROM github_writes WHERE {condition}"  # noqa: S608 - only our own texts
        with _explained(), self.connection.cursor(row_factory=class_row(Saved)) as cursor:
            return cursor.execute(query, values).fetchall()


class WriteRecorder:
    """Records the writes of one run. Without a run, they are of the source."""

    def __init__(
        self,
        open_store: Callable[[], AbstractContextManager[WriteStore]],
        repo: str,
        *,
        run_id: str = "",
        agent: str = "",
        secrets: Iterable[str] = (),
    ) -> None:
        """The store is opened for each write, because a run has few of them and waits a lot between them."""
        self.open_store = open_store
        self.repo = repo.lower()
        self.run_id = run_id
        self.agent = agent
        self.secrets = tuple(secrets)

    def start(self, write: Write) -> int:
        with self.open_store() as store:
            return store.start(self._values(write))

    def is_open(self, write: Write) -> bool:
        """Whether it was tried before, and nobody knows that it worked."""
        with self.open_store() as store:
            return store.find(self._values(write)) is not None

    def done(self, number: int, result: str, pull_request: int | None = None) -> None:
        with self.open_store() as store:
            store.end(number, "done", self._clean(result), "", pull_request)

    def failed(self, number: int, error: Exception) -> None:
        with self.open_store() as store:
            store.end(number, "failed", "", self._clean(str(error)), None)

    def confirm(self, write: Write, result: str) -> None:
        """The change was found on GitHub. Completes its record, if it still needs it."""
        with self.open_store() as store:
            number = store.find(self._values(write))
            if number is not None:
                store.end(number, "done", self._clean(result), "", write.pull_request)

    def _values(self, write: Write) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "step": current("step"),
            "attempt_id": current("attempt_id") or None,
            "agent": self.agent,
            "repository": self.repo,
            "kind": write.kind,
            "target": self._clean(write.target),
            "key": write.key,
            "pull_request": write.pull_request,
        }

    def _clean(self, text: str) -> str:
        # Postgres refuses the character zero.
        return hide_secrets(text, self.secrets).replace("\0", "\ufffd")


def describe_writes(writes: list[Saved]) -> str:
    lines = []
    for write in writes:
        who = ", ".join(filter(None, (write.run_id, write.step, write.agent)))
        times = f" in {write.attempts} attempts" if write.attempts > 1 else ""
        end = {
            "done": f"done{times}: {write.result}" if write.result else f"done{times}",
            "failed": f"failed{times}: {' '.join(write.error.split())}",
            "started": "unknown, because the process stopped before the answer",
        }[write.state]
        lines.append(
            f"{write.created_at.astimezone():%Y-%m-%d %H:%M:%S}  {write.kind} {write.target} ({who})\n  {end}"
        )
    return "\n".join(lines)


@contextmanager
def open_writes(database_url: str) -> Iterator[PostgresWrites]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(_TABLE)
        yield PostgresWrites(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record what is written to GitHub: {error}") from error
