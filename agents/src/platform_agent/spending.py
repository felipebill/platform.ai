"""What each run spent, with all its attempts.

A step that fails saves nothing in the checkpoint, not even its cost (ADR 0004). So each
call to the model is recorded here as soon as it is answered, and the time of each step when it ends.
"""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import astuple
from time import monotonic

import psycopg

from .errors import NoTimeError, RunLimitError, ServiceError
from .guardrails import MAX_COST, MAX_MODEL_CALLS, MAX_RUN_COST, MAX_RUN_MODEL_CALLS, MAX_RUN_SECONDS
from .tokens import Tokens

_TABLE = """
SELECT pg_advisory_xact_lock(123);
CREATE TABLE IF NOT EXISTS model_calls (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,
    agent text NOT NULL,
    model text NOT NULL,
    tokens integer NOT NULL,
    cost double precision,  -- in US$, and empty when the gateway did not say
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS model_calls_run_id ON model_calls (run_id);
CREATE TABLE IF NOT EXISTS run_times (
    run_id text PRIMARY KEY,
    seconds double precision NOT NULL  -- how long its steps worked
);
-- Only when they are missing, because a change waits for everybody who uses the table.
DO $$ BEGIN
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'model_calls'
        AND column_name = 'input_tokens'
) THEN
    -- Empty when the gateway did not say, and in the rows from before these columns.
    ALTER TABLE model_calls
        ADD COLUMN input_tokens integer,
        ADD COLUMN output_tokens integer,
        ADD COLUMN cached_tokens integer,  -- a part of the input
        ADD COLUMN reasoning_tokens integer;  -- a part of the output
END IF;
END $$;
"""


class ModelCalls:
    """The table of the calls, and the one of the time."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def add(self, run_id: str, agent: str, model: str, tokens: Tokens, cost: float | None) -> None:
        query = """
            INSERT INTO model_calls (run_id, agent, model, tokens, input_tokens, output_tokens,
                cached_tokens, reasoning_tokens, cost)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        with _explained():
            self.connection.execute(query, (run_id, agent, model, *astuple(tokens), cost))

    def total(self, run_id: str) -> tuple[int, float]:
        """The number of calls, and their cost."""
        with _explained():
            query = "SELECT count(*), coalesce(sum(cost), 0) FROM model_calls WHERE run_id = %s"
            return self.connection.execute(query, (run_id,)).fetchone()

    def add_time(self, run_id: str, seconds: float) -> None:
        query = """
            INSERT INTO run_times (run_id, seconds) VALUES (%s, %s)
            ON CONFLICT (run_id) DO UPDATE SET seconds = run_times.seconds + excluded.seconds
        """
        with _explained():
            self.connection.execute(query, (run_id, seconds))

    def time(self, run_id: str) -> float:
        with _explained():
            query = "SELECT coalesce(sum(seconds), 0) FROM run_times WHERE run_id = %s"
            return self.connection.execute(query, (run_id,)).fetchone()[0]


class RunBudget:
    """The limits of a run. They count every attempt, also the ones before it was continued."""

    def __init__(
        self, calls: ModelCalls, run_id: str, check_cancelled: Callable[[], None] | None = None
    ) -> None:
        """`check_cancelled` raises an error when a person cancelled the run."""
        self.model_calls = calls
        self.check_cancelled = check_cancelled or (lambda: None)
        self.run_id = run_id
        self.calls, self.cost = calls.total(run_id)
        self._saved_seconds = calls.time(run_id)
        # When the time that is not saved yet started. Empty between the steps.
        self._since: float | None = None

    @property
    def seconds(self) -> float:
        return self._saved_seconds + (monotonic() - self._since if self._since is not None else 0)

    @contextmanager
    def working(self) -> Iterator[None]:
        """Count the time of a step, which only starts when the run still has some."""
        self.check_can_go_on()
        self._since = monotonic()
        try:
            yield
        except BaseException:
            # The error of the step is the one to show.
            with suppress(ServiceError):
                self._save_time()
            raise
        else:
            self._save_time()
        finally:
            self._since = None

    def check_can_go_on(self) -> None:
        """Before each step, and before each attempt of a call to the model."""
        self.check_cancelled()
        self._check_time()

    def _check_time(self) -> None:
        if self.seconds >= MAX_RUN_SECONDS:
            minutes = MAX_RUN_SECONDS // 60
            raise NoTimeError(f"the run reached the limit of {minutes} minutes of work, with all attempts")

    def _save_time(self) -> None:
        now = monotonic()
        self.model_calls.add_time(self.run_id, now - self._since)
        self._saved_seconds += now - self._since
        self._since = now

    def check(self) -> None:
        self._check_time()
        if self._since is not None:
            # Before each call, which can be long, so that a process that disappears loses only one.
            self._save_time()
        if self.cost >= MAX_RUN_COST:
            raise RunLimitError(f"the run reached the limit of US$ {MAX_RUN_COST:.2f}, with all attempts")
        # The only limit when the gateway does not know the cost.
        if self.calls >= MAX_RUN_MODEL_CALLS:
            raise RunLimitError(
                f"the run reached the limit of {MAX_RUN_MODEL_CALLS} calls to the model, with all attempts"
            )

    def has_room_for(self, *agents: Mapping[str, int | float]) -> bool:
        """Whether agents with these limits can all work until the end."""
        if self.seconds > MAX_RUN_SECONDS / 2:
            # Nobody knows how long they take, and without time the change that exists is lost.
            return False
        cost = sum(limits.get("max_cost", MAX_COST) for limits in agents)
        calls = sum(limits.get("max_model_calls", MAX_MODEL_CALLS) for limits in agents)
        return self.cost + cost <= MAX_RUN_COST and self.calls + calls <= MAX_RUN_MODEL_CALLS

    def add(self, agent: str, model: str, tokens: Tokens, cost: float | None) -> None:
        self.calls += 1
        self.cost += cost or 0
        self.model_calls.add(self.run_id, agent, model, tokens, cost)


@contextmanager
def open_model_calls(database_url: str) -> Iterator[ModelCalls]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained():
            connection.execute(_TABLE)
        yield ModelCalls(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record the cost in the database: {error}") from error
