"""The answers of a person to the plans, given in the pages (ADR 0007).

The step `approve` reads them, as it reads the ones written on the issue. An answer never changes,
and it puts the run in the queue at the same time, so a worker continues it.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import class_row

from .attempts import Requests
from .cancellations import open_cancellations
from .errors import NotWaitingError, ServiceError
from .events import RequestEvent

_TABLE = """
SELECT pg_advisory_xact_lock(70);
CREATE TABLE IF NOT EXISTS plan_answers (
    plan text PRIMARY KEY,  -- its code, which belongs to one plan of one run
    run_id text NOT NULL,
    approved boolean NOT NULL,
    text text NOT NULL,
    answered_by text NOT NULL,  -- a user of the computer, so it is never published
    place text NOT NULL,
    answered_at timestamptz NOT NULL DEFAULT now()
);
"""
_COLUMNS = 'plan, run_id, approved, text, answered_by AS "by", place, answered_at AS "at"'


@dataclass(frozen=True)
class Answer:
    plan: str
    run_id: str
    approved: bool
    # The reason of a rejection, or a note with an approval.
    text: str
    by: str
    # Where the person was, such as the address of the page.
    place: str
    at: datetime


class Answers:
    def __init__(self, requests: Requests) -> None:
        self.requests = requests
        self.connection = requests.connection

    def find(self, plan: str) -> Answer | None:
        return find_answer(self.connection, plan)

    def add(
        self, event: RequestEvent, run_id: str, plan: str, *, approved: bool, text: str, by: str, place: str
    ) -> Answer:
        """Save the answer and let the run go on. The first one counts, and is returned to the others.

        `event` is the request of a run that a person started, which has none until now.
        """
        with _explained(), self.connection.transaction():
            query = """
                INSERT INTO plan_answers (plan, run_id, approved, text, answered_by, place)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """
            added = self.connection.execute(query, (plan, run_id, approved, text, by, place))
            # Together, because an answer that nobody continues would look like a run that is stuck.
            if added.rowcount and not self.requests.resume(event, run_id):
                raise NotWaitingError(f"the run {run_id} does not wait for an answer any more")
        return self.find(plan)


def find_answer(connection: psycopg.Connection, plan: str) -> Answer | None:
    with _explained(), connection.cursor(row_factory=class_row(Answer)) as cursor:
        query = f"SELECT {_COLUMNS} FROM plan_answers WHERE plan = %s"  # noqa: S608
        return cursor.execute(query, (plan,)).fetchone()


def newest_answers(connection: psycopg.Connection, days: int) -> list[Answer]:
    with _explained(), connection.cursor(row_factory=class_row(Answer)) as cursor:
        query = f"""
            SELECT {_COLUMNS} FROM plan_answers
            WHERE answered_at > now() - make_interval(days => %s) ORDER BY answered_at DESC
        """  # noqa: S608
        return cursor.execute(query, (days,)).fetchall()


@contextmanager
def open_answers(database_url: str) -> Iterator[Answers]:
    # A cancelled run does not go on, so its table has to exist too.
    with open_cancellations(database_url) as cancellations:
        with _explained(), cancellations.connection.transaction():
            cancellations.connection.execute(_TABLE)
        yield Answers(cancellations.requests)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot use the answers in the database: {error}") from error
