"""One record for each attempt of a run: who worked on it, with which code, and how it ended.

A run keeps its id in all its attempts, and each one can run in another worker, from another image.
The record stays after the next attempt starts. One that never got an end is of a process that
disappeared.
"""

import os
import re
import socket
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib.metadata import version
from pathlib import Path
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.rows import class_row

from .errors import AgentError, Cancelled, Paused, ServiceError
from .locks import TaskLost
from .log import without_secrets

# Where it ran: a worker takes its tasks from the queue, and a person starts the others.
Kind = Literal["worker", "terminal"]
End = Literal["finished", "waiting for a person", "failed", "stopped", "cancelled"]
AttemptState = Literal[
    "running", "finished", "waiting for a person", "failed", "stopped", "cancelled", "disappeared"
]

# The folder of the agents, whose code runs. The image receives its commit, because it has no git.
CODE = Path(__file__).resolve().parents[2]
IMAGE_COMMIT = "PLATFORM_COMMIT"

TABLE = """
SELECT pg_advisory_xact_lock(193);
CREATE TABLE IF NOT EXISTS run_attempts (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    run_id text NOT NULL,
    number integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('worker', 'terminal')),
    worker text NOT NULL,
    code_commit text,  -- empty when nobody knows
    has_changes boolean NOT NULL,  -- whether the code had some that were not in the commit
    platform_version text NOT NULL,
    state text NOT NULL DEFAULT 'running' CHECK (state IN (
        'running', 'finished', 'waiting for a person', 'failed', 'stopped', 'cancelled', 'disappeared'
    )),
    reason text NOT NULL DEFAULT '',
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended_at timestamptz,  -- empty while it works, and when its process disappeared
    UNIQUE (run_id, number)
);
"""

# Only one process works on a run, so the one before is not there any more.
_CLOSE_OLD = "UPDATE run_attempts SET state = 'disappeared' WHERE run_id = %s AND state = 'running'"
_START = """
INSERT INTO run_attempts (run_id, number, kind, worker, code_commit, has_changes, platform_version)
SELECT %(run_id)s, greatest(coalesce(max(number), 0) + 1, %(at_least)s), %(kind)s, %(worker)s, %(commit)s,
    %(has_changes)s, %(platform)s
FROM run_attempts WHERE run_id = %(run_id)s
RETURNING id, number
"""
# Only the first end counts. One that seemed to disappear can still say how it ended.
_END = """
UPDATE run_attempts SET state = %s, reason = %s, ended_at = clock_timestamp()
WHERE id = %s AND ended_at IS NULL
"""
_OF_RUN = """
SELECT a.id, a.number, a.kind, a.worker, a.code_commit AS commit, a.has_changes,
    a.platform_version AS platform, a.state, a.reason, a.started_at, a.ended_at,
    coalesce(m.calls, 0)::integer AS calls, coalesce(m.cost, 0) AS cost
FROM run_attempts a LEFT JOIN (
    SELECT attempt_id, count(*) AS calls, sum(cost) AS cost FROM model_calls
    WHERE run_id = %(run_id)s GROUP BY attempt_id
) m ON m.attempt_id = a.id
WHERE a.run_id = %(run_id)s ORDER BY a.number
"""


@dataclass(frozen=True)
class Code:
    """Which code runs here. Without a commit, nobody knows."""

    commit: str | None
    has_changes: bool = False


@dataclass(frozen=True)
class AttemptRecord:
    id: UUID
    # In the run. After a run continues in a terminal, it is higher than the one of the request.
    number: int


@dataclass(frozen=True)
class RunAttempt:
    id: UUID
    number: int
    kind: Kind
    # The id of the container or, without one, the computer and the process.
    worker: str
    # Empty when nobody knows, such as in an image that was built without it.
    commit: str | None
    has_changes: bool
    platform: str
    state: AttemptState
    # Why it failed or stopped.
    reason: str
    started_at: datetime
    # Empty while it works. Nobody knows it for one that disappeared.
    ended_at: datetime | None
    calls: int
    cost: float


class RunAttempts:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def start(self, run_id: str, kind: Kind, at_least: int = 1) -> AttemptRecord:
        """`at_least` is the number for a run whose first attempts are from before this table."""
        code = code_version()
        values = {
            "run_id": run_id,
            "at_least": at_least,
            "kind": kind,
            "worker": worker_name(),
            "commit": code.commit,
            "has_changes": code.has_changes,
            "platform": version("platform-agent"),
        }
        with _explained(), self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(193, hashtext(%s))", (run_id,))
            self.connection.execute(_CLOSE_OLD, (run_id,))
            return AttemptRecord(*self.connection.execute(_START, values).fetchone())

    def end(self, attempt: AttemptRecord, state: End, reason: str = "") -> None:
        with _explained():
            self.connection.execute(_END, (state, without_secrets(reason), attempt.id))

    @contextmanager
    def ending(self, attempt: AttemptRecord) -> Iterator[None]:
        """Record how it ended, if nobody did it inside."""
        try:
            yield
        except BaseException as error:
            # The error of the run is the one to show.
            with suppress(ServiceError):
                self.end(attempt, *_explain(error))
            raise
        self.end(attempt, "stopped")

    def of_run(self, run_id: str) -> list[RunAttempt]:
        return attempts_of(self.connection, run_id)


def attempts_of(connection: psycopg.Connection, run_id: str) -> list[RunAttempt]:
    """In order. The last one can say that it works after its process disappeared."""
    with _explained(), connection.cursor(row_factory=class_row(RunAttempt)) as cursor:
        return cursor.execute(_OF_RUN, {"run_id": run_id}).fetchall()


def _explain(error: BaseException) -> tuple[End, str]:
    if isinstance(error, Cancelled):
        return "cancelled", ""
    if isinstance(error, Paused):
        return "stopped", "all the agents were paused"
    if isinstance(error, TaskLost):
        return "stopped", str(error)
    if isinstance(error, AgentError):
        return "failed", str(error)
    if isinstance(error, Exception):
        # Its text can have anything.
        return "failed", f"unexpected {type(error).__name__}"
    return "stopped", "a person stopped it"


@cache
def code_version() -> Code:
    """Asked once, because the files can change after the process read them."""
    if IMAGE_COMMIT in os.environ:
        return _read_commit(os.environ[IMAGE_COMMIT])
    # Without this file in the repository, git would answer about a folder that only contains us.
    if _git("ls-files", "--error-unmatch", "--", __file__) is None:
        return Code(None)
    commit, changes = _git("rev-parse", "HEAD"), _git("status", "--porcelain", "--", ".")
    if commit is None or changes is None:
        return Code(None)
    return _read_commit(f"{commit}-dirty" if changes else commit)


def _read_commit(text: str) -> Code:
    """What is not a whole commit says nothing."""
    found = re.fullmatch(r"([0-9a-f]{40})(-dirty)?", text.strip())
    return Code(found[1], bool(found[2])) if found else Code(None)


def _git(*arguments: str) -> str | None:
    """Its answer, or nothing when it does not know."""
    # These would make it answer about another repository, such as inside a hook of git.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        found = subprocess.run(  # noqa: S603 - only our own arguments
            ["git", *arguments],  # noqa: S607
            cwd=CODE,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found.stdout.strip() if found.returncode == 0 else None


def worker_name() -> str:
    """In a container it is its id, which `docker logs` accepts. Two processes never have the same one."""
    name = socket.gethostname()
    return name if IMAGE_COMMIT in os.environ else f"{name}:{os.getpid()}"


@contextmanager
def open_run_attempts(database_url: str) -> Iterator[RunAttempts]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(TABLE)
        yield RunAttempts(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record the attempt in the database: {error}") from error
