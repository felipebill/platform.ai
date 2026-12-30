"""The final record of each request: its state, and which attempt is the current one (ADR 0005).

Kafka can deliver a request twice, and the lock in Redis can be lost. This table cannot, so it
decides whether a request still has to run and whether a worker can still write.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import psycopg

from .errors import AgentError, Cancelled, ServiceError
from .events import RequestEvent
from .locks import Lock, Locks, TaskLost
from .run_attempts import TABLE as RUN_ATTEMPTS
from .run_attempts import AttemptRecord, RunAttempts

# A request in one of these does not run again, unless a person sends it back.
End = Literal["finished", "waiting for a person", "failed"]

# Only when a column is missing, because a change in the table waits for everybody who uses it.
_TABLE = """
SELECT pg_advisory_xact_lock(47);
DO $$ BEGIN
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'requests' AND column_name = 'given_back'
) THEN
    CREATE TABLE IF NOT EXISTS requests (
        request_id text PRIMARY KEY,
        task_key text NOT NULL,
        event text NOT NULL,
        published_at timestamptz,  -- empty while Kafka may not have it
        state text NOT NULL DEFAULT 'waiting'
            CHECK (state IN ('waiting', 'running', 'finished', 'waiting for a person', 'failed')),
        attempt integer NOT NULL DEFAULT 0,
        reason text NOT NULL DEFAULT '',
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS requests_task_key ON requests (task_key);
    ALTER TABLE requests ADD COLUMN run_id text;
    -- The attempts that ended because the worker was asked to stop. They do not count for the limit.
    ALTER TABLE requests ADD COLUMN given_back integer NOT NULL DEFAULT 0;
END IF;
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'requests' AND column_name = 'answered'
) THEN
    -- The end that the source already told to the person who asked.
    ALTER TABLE requests ADD COLUMN answered text NOT NULL DEFAULT '';
END IF;
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'requests' AND column_name = 'retry_at'
) THEN
    -- When the worker starts the next attempt. Only between two attempts.
    ALTER TABLE requests ADD COLUMN retry_at timestamptz;
END IF;
IF NOT EXISTS (
    SELECT FROM pg_constraint
    WHERE conrelid = 'requests'::regclass AND conname = 'requests_state_check'
        AND pg_get_constraintdef(oid) LIKE '%cancelled%'
) THEN
    ALTER TABLE requests DROP CONSTRAINT IF EXISTS requests_state_check;
    ALTER TABLE requests ADD CONSTRAINT requests_state_check CHECK (
        state IN ('waiting', 'running', 'finished', 'waiting for a person', 'failed', 'cancelled')
    );
END IF;
END $$;
"""

# Between two attempts nobody has the lock. The time after it is for the worker to start, and then
# it probably disappeared.
IS_TRYING_AGAIN = "coalesce(state = 'running' AND retry_at + interval '15 seconds' > now(), false)"

# Another process can publish at the same time, and takes a different row.
_NEXT_TO_PUBLISH = """
SELECT request_id, event FROM requests WHERE published_at IS NULL AND state = 'waiting'
ORDER BY created_at, request_id LIMIT 1 FOR UPDATE SKIP LOCKED
"""

# The attempt of another request of the same issue is over too, and that request waits for its turn again.
_STOP_OTHERS = """
UPDATE requests SET state = 'waiting', updated_at = now()
WHERE task_key = %s AND request_id <> %s AND state = 'running'
"""
# All the attempts continue the same run, so the id of the first one stays.
_START = """
UPDATE requests
SET state = 'running', attempt = attempt + 1, run_id = coalesce(run_id, %s), reason = '', retry_at = NULL,
    updated_at = now()
WHERE request_id = %s AND state IN ('waiting', 'running')
RETURNING attempt, run_id, attempt - given_back
"""
_GIVE_BACK = """
UPDATE requests SET state = 'waiting', given_back = given_back + 1, updated_at = now()
WHERE request_id = %s AND attempt = %s AND state = 'running'
"""
_NOT_ANSWERED = """
SELECT event, state, run_id FROM requests
WHERE state IN ('finished', 'failed', 'cancelled') AND answered <> state AND event::jsonb ->> 'source' = %s
ORDER BY updated_at
"""
_TRY_AGAIN = """
UPDATE requests SET retry_at = now() + make_interval(secs => %s), reason = %s, updated_at = now()
WHERE request_id = %s AND attempt = %s AND state = 'running'
"""
_END = """
UPDATE requests SET state = %s, reason = %s, updated_at = now()
WHERE request_id = %s AND attempt = %s AND state = 'running'
"""
_CANCEL = """
UPDATE requests SET state = 'cancelled', reason = 'cancelled by a person', updated_at = now()
WHERE run_id = %s AND state IN ('waiting', 'running', 'waiting for a person')
"""
# The attempts of before do not count for the limit again. The run is the same, so its cost does.
_SEND_BACK = """
UPDATE requests
SET state = 'waiting', published_at = NULL, reason = '', answered = '', given_back = attempt,
    updated_at = now()
WHERE run_id = %s AND state = 'failed'
"""
# A run that a person started in a terminal has no request until the pages continue it.
_RESUME = """
UPDATE requests
SET state = 'waiting', published_at = NULL, reason = '', answered = '', given_back = attempt,
    updated_at = now()
WHERE run_id = %s AND state = ANY(%s)
"""
_ADD_FOR_RUN = """
INSERT INTO requests (request_id, task_key, event, run_id) SELECT %s, %s, %s, %s
WHERE NOT EXISTS (SELECT FROM requests WHERE run_id = %s)
    AND NOT EXISTS (SELECT FROM cancellations WHERE run_id = %s)
ON CONFLICT DO NOTHING
"""


@dataclass(frozen=True)
class Failure:
    event: RequestEvent
    run_id: str
    attempts: int
    reason: str
    at: datetime


@dataclass(frozen=True)
class Attempt:
    request_id: str
    task_key: str
    number: int
    run_id: str
    # The number of this one, without the ones that were given back.
    tries: int
    # With its worker and its code. It stays after the next attempt starts.
    record: AttemptRecord


class Requests:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection
        self.records = RunAttempts(connection)

    def add(self, event: RequestEvent, run_id: str | None = None) -> bool:
        """Record a request that waits. Returns whether it is new, because a source can be read twice.

        With `run_id`, a person can cancel it before it starts.
        """
        with _explained():
            query = """
                INSERT INTO requests (request_id, task_key, event, run_id) VALUES (%s, %s, %s, %s)
                ON CONFLICT DO NOTHING
            """
            values = (event.request_id, event.task_key, event.to_json(), run_id)
            added = self.connection.execute(query, values)
            return added.rowcount == 1

    def publish_next(self, publish: Callable[[RequestEvent], None]) -> RequestEvent | None:
        """Publish the oldest request that was not published. If it fails, the request stays for later."""
        with _explained(), self.connection.transaction():
            found = self.connection.execute(_NEXT_TO_PUBLISH).fetchone()
            if found is None:
                return None
            request_id, text = found
            event = RequestEvent.from_json(text)
            publish(event)
            query = "UPDATE requests SET published_at = now(), updated_at = now() WHERE request_id = %s"
            self.connection.execute(query, (request_id,))
            return event

    def publish_again(self) -> int:
        """After Kafka lost its data: every request that did not end is published again."""
        with _explained():
            query = """
                UPDATE requests SET published_at = NULL, state = 'waiting', updated_at = now()
                WHERE published_at IS NOT NULL AND state IN ('waiting', 'running')
            """
            return self.connection.execute(query).rowcount

    def is_known(self, request_id: str) -> bool:
        with _explained():
            query = "SELECT FROM requests WHERE request_id = %s"
            return self.connection.execute(query, (request_id,)).rowcount == 1

    def answer_ends(self, source: str, answer: Callable[[RequestEvent, str, str], None]) -> None:
        """Tell each end to the source. After an error, the ones that are left wait for the next time."""
        with _explained():
            rows = self.connection.execute(_NOT_ANSWERED, (source,)).fetchall()
        for text, state, run_id in rows:
            event = RequestEvent.from_json(text)
            answer(event, state, run_id)
            with _explained():
                query = "UPDATE requests SET answered = %s WHERE request_id = %s"
                self.connection.execute(query, (state, event.request_id))

    def failed(self) -> list[Failure]:
        """The requests that will not run again, unless a person sends them back. The newest is the last."""
        with _explained():
            query = """
                SELECT event, run_id, attempt, reason, updated_at FROM requests
                WHERE state = 'failed' ORDER BY updated_at
            """
            rows = self.connection.execute(query).fetchall()
        return [Failure(RequestEvent.from_json(event), *others) for event, *others in rows]

    def send_back(self, run_id: str) -> None:
        """The request waits to be published again, and its run continues."""
        with _explained():
            if self.connection.execute(_SEND_BACK, (run_id,)).rowcount == 0:
                raise AgentError(f"there is no failed task with the run {run_id}")

    def resume(self, event: RequestEvent, run_id: str, *, after_failure: bool = False) -> bool:
        """A run that waited for a person can go on. Returns whether it goes to the queue."""
        # A person can continue in a terminal a run that waited, and there it can fail.
        states = ["waiting for a person", *(["failed"] if after_failure else [])]
        with _explained():
            if self.connection.execute(_RESUME, (run_id, states)).rowcount:
                return True
            values = (event.request_id, event.task_key, event.to_json(), run_id, run_id, run_id)
            return self.connection.execute(_ADD_FOR_RUN, values).rowcount == 1

    def find(self, run_id: str) -> RequestEvent | None:
        """The request of a run. A run that a person started has none."""
        with _explained():
            query = "SELECT event FROM requests WHERE run_id = %s"
            found = self.connection.execute(query, (run_id,)).fetchone()
        return RequestEvent.from_json(found[0]) if found else None

    def cancel(self, run_id: str) -> str | None:
        """Nothing runs it after this. If it already ended, returns how, and changes nothing."""
        with _explained():
            if self.connection.execute(_CANCEL, (run_id,)).rowcount:
                return None
            query = "SELECT state FROM requests WHERE run_id = %s"
            found = self.connection.execute(query, (run_id,)).fetchone()
        return found[0] if found else None

    def state(self, request_id: str) -> tuple[str, int]:
        """The state, and the number of the last attempt."""
        with _explained():
            query = "SELECT state, attempt FROM requests WHERE request_id = %s"
            found = self.connection.execute(query, (request_id,)).fetchone()
        if found is None:
            raise AgentError(f"the request {request_id} is not recorded")
        return found

    def start(self, request_id: str, task_key: str, new_run_id: str) -> Attempt | None:
        """Start a new attempt, which ends the ones before it. Nothing when the request already ended.

        Only the first attempt uses `new_run_id`, and only if the request has no run yet.
        """
        with _explained(), self.connection.transaction():
            # Two workers without the lock could stop each other at the same time.
            self.connection.execute("SELECT pg_advisory_xact_lock(47, hashtext(%s))", (task_key,))
            started = self.connection.execute(_START, (new_run_id, request_id)).fetchone()
            if started:
                self.connection.execute(_STOP_OTHERS, (task_key, request_id))
                number, run_id, _ = started
                record = self.records.start(run_id, "worker", at_least=number)
        if started is None:
            # Explains a request that nobody recorded.
            self.state(request_id)
            return None
        return Attempt(request_id, task_key, *started, record)

    def check(self, attempt: Attempt) -> None:
        """Before each write."""
        state, number = self.state(attempt.request_id)
        if (state, number) != ("running", attempt.number):
            raise _lost(attempt, state)

    def end(self, attempt: Attempt, state: End, reason: str = "") -> None:
        """Only the current attempt can say how the request ended."""
        with _explained(), self.connection.transaction():
            ended = self.connection.execute(_END, (state, reason, attempt.request_id, attempt.number))
            if ended.rowcount:
                self.records.end(attempt.record, state, reason)
        if ended.rowcount == 0:
            raise _lost(attempt, self.state(attempt.request_id)[0])

    def try_again(self, attempt: Attempt, seconds: float, reason: str) -> None:
        """This worker waits, and then starts the next attempt."""
        with _explained(), self.connection.transaction():
            self.connection.execute(_TRY_AGAIN, (seconds, reason, attempt.request_id, attempt.number))
            self.records.end(attempt.record, "failed", reason)

    def give_back(self, attempt: Attempt, reason: str = "") -> None:
        """This worker stops, and the request waits for another one."""
        with _explained(), self.connection.transaction():
            self.connection.execute(_GIVE_BACK, (attempt.request_id, attempt.number))
            self.records.end(attempt.record, "stopped", reason)


@dataclass(frozen=True)
class Claim:
    """The right to work on a request, while the lock and the attempt are both ours."""

    lock: Lock
    requests: Requests
    attempt: Attempt

    def check(self) -> None:
        # The lock is the last one, because it gives the write its time.
        self.requests.check(self.attempt)
        self.lock.check()

    def end(self, state: End, reason: str = "") -> None:
        self.requests.end(self.attempt, state, reason)

    def try_again(self, seconds: float, reason: str) -> None:
        self.requests.try_again(self.attempt, seconds, reason)

    def give_back(self, reason: str = "") -> None:
        self.requests.give_back(self.attempt, reason)


@contextmanager
def claim(
    locks: Locks, requests: Requests, request_id: str, task_key: str, new_run_id: str
) -> Iterator[Claim | None]:
    """Lock the task and start an attempt. Gives nothing when the request already ended.

    Without a call to `end`, the request can start again with a new attempt.
    """
    with locks.hold(task_key) as lock:
        attempt = requests.start(request_id, task_key, new_run_id)
        if attempt is None:
            yield None
            return
        with requests.records.ending(attempt.record):
            yield Claim(lock, requests, attempt)


@contextmanager
def open_requests(database_url: str) -> Iterator[Requests]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(_TABLE)
            connection.execute(RUN_ATTEMPTS)
        yield Requests(connection)


def _lost(attempt: Attempt, state: str) -> AgentError:
    if state == "cancelled":
        return Cancelled(f"the run {attempt.run_id} was cancelled")
    name = f"attempt {attempt.number} of {attempt.request_id}"
    return TaskLost(f"{name} is not the current one, so nothing else was written")


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record the request in the database: {error}") from error
