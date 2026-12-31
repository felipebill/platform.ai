"""What each run did and when: one row for the run, and one for each time that it reached a step.

The checkpoints say what a step returned, and only when it worked (ADR 0004). Here a step is recorded
when it starts, so a person sees where a run is, how long it takes and why it stopped.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from time import monotonic
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from .errors import Cancelled, NoBudgetError, Paused, Refused, ServiceError
from .pipeline import Pipeline, as_saved

End = Literal["done", "waiting", "failed", "cancelled", "stopped"]
# What a new attempt cannot solve. Empty for the other errors.
Cause = Literal["", "refused", "no budget"]

_TABLE = """
SELECT pg_advisory_xact_lock(66);
CREATE TABLE IF NOT EXISTS runs (
    run_id text PRIMARY KEY,
    repository text NOT NULL,
    issue integer NOT NULL,
    agent text NOT NULL,
    dry_run boolean NOT NULL,
    title text NOT NULL DEFAULT '',  -- of the issue, and empty until the step that reads it
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz  -- when nothing was left to do, and not when it failed
);
-- More than one when the run continued after a change in the agents or in the platform.
CREATE TABLE IF NOT EXISTS run_configurations (
    run_id text NOT NULL,
    hash text NOT NULL,
    content jsonb NOT NULL,
    first_used_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, hash)
);
CREATE TABLE IF NOT EXISTS pipeline_versions (
    version text PRIMARY KEY,
    name text NOT NULL,
    content jsonb NOT NULL,  -- all that the file said
    first_used_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS step_visits (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,
    step text NOT NULL,
    state text NOT NULL DEFAULT 'running'
        CHECK (state IN ('running', 'done', 'waiting', 'failed', 'cancelled', 'stopped')),
    attempts integer NOT NULL DEFAULT 1,
    seconds double precision NOT NULL DEFAULT 0,  -- how long it worked, with all its attempts
    error text NOT NULL DEFAULT '',  -- the last one, also when a later attempt worked
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz  -- empty while it works or waits for a person
);
CREATE INDEX IF NOT EXISTS step_visits_run_id ON step_visits (run_id);
-- Only when it is missing, because a change waits for everybody who uses the table.
DO $$ BEGIN
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'step_visits' AND column_name = 'cause'
) THEN
    ALTER TABLE step_visits ADD COLUMN cause text NOT NULL DEFAULT '';  -- of the last attempt
END IF;
IF NOT EXISTS (
    SELECT FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'runs' AND column_name = 'pipeline_version'
) THEN
    ALTER TABLE runs ADD COLUMN pipeline_version text;  -- empty in the runs from before the files
END IF;
END $$;
"""

_START_RUN = """
INSERT INTO runs (run_id, repository, issue, agent, dry_run, pipeline_version)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING
"""
_NEWEST = "SELECT id, step, state FROM step_visits WHERE run_id = %s ORDER BY id DESC LIMIT 1"
# To look for the answer of a person again is not another attempt.
_START_AGAIN = """
UPDATE step_visits
SET attempts = attempts + (state <> 'waiting')::integer, state = 'running', cause = '', ended_at = NULL
WHERE id = %s RETURNING id, attempts
"""
# Only its own attempt, because another process can already have started the next one.
_END = """
UPDATE step_visits
SET state = %s, cause = %s, seconds = seconds + %s, error = coalesce(nullif(%s, ''), error),
    ended_at = CASE WHEN %s = 'waiting' THEN NULL ELSE clock_timestamp() END
WHERE id = %s AND attempts = %s AND state = 'running'
"""


class History:
    def __init__(self, connection: psycopg.Connection) -> None:
        self.connection = connection

    def start_run(
        self, run_id: str, repo: str, issue: int, agent: str, pipeline: Pipeline, *, dry_run: bool
    ) -> None:
        """Again when it continues, and then nothing changes."""
        query = """
            INSERT INTO pipeline_versions (version, name, content) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
        """
        version = pipeline.version
        with _explained():
            # First the content, so that no run has a version that nobody can read.
            self.connection.execute(query, (version, pipeline.name, Jsonb(pipeline.saved())))
            self.connection.execute(_START_RUN, (run_id, repo.lower(), issue, agent, dry_run, version))

    def pipeline(self, version: str) -> tuple[Pipeline, datetime] | None:
        """What a version says, and when it was used for the first time."""
        query = "SELECT content, first_used_at FROM pipeline_versions WHERE version = %s"
        with _explained():
            found = self.connection.execute(query, (version,)).fetchone()
        return (as_saved(found[0]), found[1]) if found else None

    def pipeline_of_run(self, run_id: str) -> Pipeline | None:
        with _explained():
            return pipeline_used(self.connection, run_id)

    def save_configuration(self, run_id: str, hash_: str, content: dict[str, Any]) -> None:
        query = """
            INSERT INTO run_configurations (run_id, hash, content) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
        """
        with _explained():
            self.connection.execute(query, (run_id, hash_, Jsonb(content)))

    def configurations_of(self, run_id: str) -> list[str]:
        """Their hashes, in the order in which the run used them."""
        query = "SELECT hash FROM run_configurations WHERE run_id = %s ORDER BY first_used_at"
        with _explained():
            return [found for (found,) in self.connection.execute(query, (run_id,))]

    def configuration(self, hash_: str) -> dict[str, Any] | None:
        query = "SELECT content FROM run_configurations WHERE hash = %s LIMIT 1"
        with _explained():
            found = self.connection.execute(query, (hash_,)).fetchone()
        return found[0] if found else None

    def save_title(self, run_id: str, title: str) -> None:
        with _explained():
            self.connection.execute("UPDATE runs SET title = %s WHERE run_id = %s", (title, run_id))

    def finish_run(self, run_id: str) -> None:
        with _explained():
            query = "UPDATE runs SET finished_at = coalesce(finished_at, now()) WHERE run_id = %s"
            self.connection.execute(query, (run_id,))

    def start_step(self, run_id: str, step: str) -> tuple[int, int]:
        """The number of the record and of the attempt.

        No step goes to itself in the graph, so the same step again is another attempt, also when
        the process stopped after it ended and before its checkpoint.
        """
        with _explained():
            newest = self.connection.execute(_NEWEST, (run_id,)).fetchone()
            if newest and newest[1] == step:
                return self.connection.execute(_START_AGAIN, (newest[0],)).fetchone()
            query = "INSERT INTO step_visits (run_id, step) VALUES (%s, %s) RETURNING id, attempts"
            return self.connection.execute(query, (run_id, step)).fetchone()

    def end_step(
        self, visit: tuple[int, int], state: End, seconds: float, error: str, cause: Cause = ""
    ) -> None:
        with _explained():
            self.connection.execute(_END, (state, cause, seconds, error, state, *visit))


def pipeline_used(connection: psycopg.Connection, run_id: str) -> Pipeline | None:
    """The one of a run. Nothing in a run from before the files. It only reads."""
    query = """
        SELECT p.content FROM runs r JOIN pipeline_versions p ON p.version = r.pipeline_version
        WHERE r.run_id = %s
    """
    found = connection.execute(query, (run_id,)).fetchone()
    return as_saved(found[0]) if found else None


class RunHistory:
    """The history of one run. `clean` takes the keys and tokens out of a text."""

    def __init__(self, history: History, run_id: str, clean: Callable[[str], str]) -> None:
        self.history = history
        self.run_id = run_id
        self.clean = clean

    def save_title(self, title: str) -> None:
        self.history.save_title(self.run_id, self.clean(title))

    @contextmanager
    def step(self, name: str, pause: type[BaseException]) -> Iterator[None]:
        """Record one attempt of a step. It raises `pause` when it waits for a person."""
        visit = self.history.start_step(self.run_id, name)
        since = monotonic()
        try:
            yield
        except BaseException as error:
            state, text = _explain(error, pause)
            # The error of the step is the one to show.
            with suppress(ServiceError):
                self.history.end_step(visit, state, monotonic() - since, self.clean(text), _cause(error))
            raise
        self.history.end_step(visit, "done", monotonic() - since, "")


def _explain(error: BaseException, pause: type[BaseException]) -> tuple[End, str]:
    if isinstance(error, pause):
        return "waiting", ""
    if isinstance(error, Cancelled):
        return "cancelled", str(error)
    if isinstance(error, Paused):
        return "stopped", ""
    if isinstance(error, Exception):
        return "failed", str(error) or type(error).__name__
    # The person pressed Ctrl+C, and can continue it.
    return "stopped", ""


def _cause(error: BaseException) -> Cause:
    if isinstance(error, Refused):
        return "refused"
    return "no budget" if isinstance(error, NoBudgetError) else ""


@contextmanager
def open_history(database_url: str) -> Iterator[History]:
    with _explained():
        connection = psycopg.connect(database_url, autocommit=True, connect_timeout=10)
    with connection:
        with _explained(), connection.transaction():
            connection.execute(_TABLE)
        yield History(connection)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot record the steps in the database: {error}") from error
