"""Stop all the agents at once, and let them go on later.

The record is in Postgres, so it is still there after a restart. A run finds it before each step, each
call to the model and each write. It keeps the steps that ended, and does not use an attempt.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import psycopg

from .errors import Paused, ServiceError

# How often who waits asks if the pause ended.
WAIT_SECONDS = 5

_TABLE = """
SELECT pg_advisory_xact_lock(156);
CREATE TABLE IF NOT EXISTS pauses (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    paused_by text NOT NULL,  -- a user of the computer, so it is never published
    paused_at timestamptz NOT NULL DEFAULT now(),
    ended_by text,
    ended_at timestamptz  -- empty while the agents are paused
);
-- Only one at a time, also when two people press the button together.
CREATE UNIQUE INDEX IF NOT EXISTS pauses_open ON pauses ((true)) WHERE ended_at IS NULL;
"""


@dataclass(frozen=True)
class Pause:
    by: str
    at: datetime

    def __str__(self) -> str:
        return f"since {self.at.astimezone():%Y-%m-%d %H:%M}, by {self.by}"


def find_pause(connection: psycopg.Connection) -> Pause | None:
    """Nothing when the agents can work."""
    with _explained():
        found = connection.execute(
            "SELECT paused_by, paused_at FROM pauses WHERE ended_at IS NULL"
        ).fetchone()
    return Pause(*found) if found else None


class Pauses:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def find(self) -> Pause | None:
        return find_pause(self.connection)

    def check(self) -> None:
        if pause := self.find():
            raise Paused(f"all the agents are paused {pause}")

    def start(self, by: str) -> bool:
        """Returns whether it is new. The first one stays, with its person and time."""
        with _explained():
            query = "INSERT INTO pauses (paused_by) VALUES (%s) ON CONFLICT DO NOTHING"
            return self.connection.execute(query, (by,)).rowcount == 1

    def end(self, by: str) -> bool:
        """Returns whether there was a pause."""
        with _explained():
            query = "UPDATE pauses SET ended_by = %s, ended_at = now() WHERE ended_at IS NULL"
            return self.connection.execute(query, (by,)).rowcount == 1


@contextmanager
def open_pauses(database_url: str) -> Iterator[Pauses]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(_TABLE)
        yield Pauses(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot read the pause in the database: {error}") from error
