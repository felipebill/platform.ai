"""Stop a run because a person said so, whoever is running it.

The record is what counts. A run finds it before each step, each call to the model and each write.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import psycopg

from .attempts import Requests, open_requests
from .errors import Cancelled, ServiceError

_TABLE = """
SELECT pg_advisory_xact_lock(127);
CREATE TABLE IF NOT EXISTS cancellations (
    run_id text PRIMARY KEY,
    cancelled_by text NOT NULL,  -- a user of the computer, so it is never published
    cancelled_at timestamptz NOT NULL DEFAULT now(),
    told boolean NOT NULL DEFAULT false  -- whether the issue has a comment about it
);
"""


@dataclass(frozen=True)
class Cancellation:
    run_id: str
    by: str
    at: datetime
    told: bool


class Cancellations:
    def __init__(self, requests: Requests) -> None:
        self.requests = requests
        self.connection = requests.connection

    def add(self, run_id: str, by: str) -> str | None:
        """Cancel the run. If its request already ended, nothing changes and its state is returned."""
        with _explained(), self.connection.transaction():
            # Together, so that a worker never sees only one of them.
            if ended := self.requests.cancel(run_id):
                return ended
            query = "INSERT INTO cancellations (run_id, cancelled_by) VALUES (%s, %s) ON CONFLICT DO NOTHING"
            self.connection.execute(query, (run_id, by))
        return None

    def find(self, run_id: str) -> Cancellation | None:
        with _explained():
            query = "SELECT run_id, cancelled_by, cancelled_at, told FROM cancellations WHERE run_id = %s"
            found = self.connection.execute(query, (run_id,)).fetchone()
        return Cancellation(*found) if found else None

    def check(self, run_id: str) -> None:
        if self.find(run_id):
            raise Cancelled(f"the run {run_id} was cancelled")

    def not_told(self, request_id: str) -> str | None:
        """The run of a request that was cancelled, while its issue does not say so."""
        with _explained():
            query = """
                SELECT c.run_id FROM cancellations c JOIN requests r USING (run_id)
                WHERE r.request_id = %s AND NOT c.told
            """
            found = self.connection.execute(query, (request_id,)).fetchone()
        return found[0] if found else None

    def mark_told(self, run_id: str) -> None:
        with _explained():
            self.connection.execute("UPDATE cancellations SET told = true WHERE run_id = %s", (run_id,))


@contextmanager
def open_cancellations(database_url: str) -> Iterator[Cancellations]:
    with open_requests(database_url) as requests:
        with _explained(), requests.connection.transaction():
            requests.connection.execute(_TABLE)
        yield Cancellations(requests)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot use the cancellations in the database: {error}") from error
