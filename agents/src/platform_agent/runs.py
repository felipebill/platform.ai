"""Read the runs and their steps for the pages. Nothing here can change them."""

import json
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

import psycopg
from psycopg.rows import class_row

from .attempts import IS_TRYING_AGAIN
from .conversation import PostgresEvents
from .details import StepDetails, describe_step
from .errors import ServiceError
from .events import RequestEvent
from .github import task_key
from .graph import read_moments
from .guardrails import MAX_TASK_ATTEMPTS
from .history import pipeline_used
from .messages import Conversation, read_messages
from .pipeline import Pipeline
from .run_attempts import RunAttempt, attempts_of

State = Literal[
    "waiting for a person", "failed", "stopped", "trying again", "running", "waiting", "finished", "cancelled"
]
# What needs a person comes first.
STATES: tuple[State, ...] = State.__args__
StepState = Literal["running", "done", "waiting", "failed", "cancelled", "stopped"]

# Which of these tasks have somebody working on them. Nothing when nobody knows.
FindHeld = Callable[[Collection[str]], Collection[str] | None]

# A run is in `runs` since v0.7.0, and in `requests` when it came from the queue.
_RUNS = f"""
SELECT coalesce(h.run_id, q.run_id) AS run_id, h.repository, h.issue, h.agent, h.title,
    coalesce(h.dry_run, false) AS dry_run,
    coalesce(h.finished_at, CASE WHEN q.state = 'finished' THEN q.updated_at END) AS finished_at,
    coalesce(h.started_at, q.created_at) AS started_at,
    q.event, q.state AS request_state, coalesce(q.reason, '') AS reason, c.run_id IS NOT NULL AS is_cancelled,
    CASE WHEN q.is_trying_again THEN q.retry_at END AS retry_at, q.attempt - q.given_back AS tries,
    s.step, s.state AS step_state, coalesce(s.error, '') AS step_error,
    coalesce(t.seconds, 0) AS seconds, m.calls, m.cost, w.pull_request
FROM runs h
FULL JOIN (
    SELECT *, {IS_TRYING_AGAIN} AS is_trying_again FROM requests WHERE run_id IS NOT NULL
) q USING (run_id)
LEFT JOIN cancellations c USING (run_id)
LEFT JOIN run_times t USING (run_id)
LEFT JOIN LATERAL (
    SELECT step, state, error FROM step_visits WHERE run_id = coalesce(h.run_id, q.run_id)
    ORDER BY id DESC LIMIT 1
) s ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS calls, coalesce(sum(cost), 0) AS cost FROM model_calls
    WHERE run_id = coalesce(h.run_id, q.run_id)
) m ON true
LEFT JOIN LATERAL (
    SELECT max(pull_request) AS pull_request FROM github_writes
    WHERE run_id = coalesce(h.run_id, q.run_id)
) w ON true
WHERE %(run_id)s::text IS NULL OR coalesce(h.run_id, q.run_id) = %(run_id)s
ORDER BY started_at DESC
"""  # noqa: S608 - only our own text

# The calls between the start of a step and the start of the next one are of that step, because only
# one process works on a run. A sum with a call that did not say its tokens would be wrong, so it is empty.
_NAMES = "SELECT step FROM step_visits WHERE run_id = %s ORDER BY id LIMIT %s"

_STEPS = """
SELECT v.step, v.state, v.attempts, v.seconds, v.error, v.started_at, v.ended_at,
    m.agent, m.version, m.calls, m.tokens, m.input_tokens, m.output_tokens, m.cached_tokens, m.cost
FROM (
    SELECT *, lead(started_at) OVER (ORDER BY id) AS next_at FROM step_visits WHERE run_id = %(run_id)s
) v LEFT JOIN LATERAL (
    SELECT min(agent) AS agent, max(agent_version) AS version, count(*) AS calls,
        coalesce(sum(tokens), 0) AS tokens, coalesce(sum(cost), 0) AS cost,
        CASE WHEN count(input_tokens) = count(*) THEN sum(input_tokens) END AS input_tokens,
        CASE WHEN count(output_tokens) = count(*) THEN sum(output_tokens) END AS output_tokens,
        CASE WHEN count(cached_tokens) = count(*) THEN sum(cached_tokens) END AS cached_tokens
    FROM model_calls
    WHERE run_id = %(run_id)s AND created_at >= v.started_at
        AND (v.next_at IS NULL OR created_at < v.next_at)
) m ON true
ORDER BY v.id
"""


@dataclass(frozen=True)
class Row:
    run_id: str
    repository: str | None
    issue: int | None
    agent: str | None
    title: str | None
    dry_run: bool
    finished_at: datetime | None
    started_at: datetime
    event: str | None
    request_state: str | None
    reason: str
    is_cancelled: bool
    # Only while a worker waits to start the next attempt.
    retry_at: datetime | None
    tries: int | None
    step: str | None
    step_state: str | None
    step_error: str
    seconds: float
    calls: int
    cost: float
    pull_request: int | None

    @property
    def task_key(self) -> str | None:
        """What the lock of the run protects. A dry run writes nothing, so it takes no lock."""
        if self.event:
            return RequestEvent.from_json(self.event).task_key
        return None if self.dry_run else task_key(self.repository, self.issue)


@dataclass(frozen=True)
class Retry:
    """The next attempt, which starts by itself."""

    at: datetime
    attempt: int
    max_attempts: int


@dataclass(frozen=True)
class Run:
    id: str
    repository: str
    issue: int | None
    title: str
    agent: str
    state: State
    # Why it failed, or why the last attempt did.
    reason: str
    # Only when it is trying again.
    retry: Retry | None
    # The one where it is, or where it stopped. Empty in the runs from before v0.7.0.
    step: str | None
    dry_run: bool
    started_at: datetime
    finished_at: datetime | None
    seconds: float
    calls: int
    cost: float
    pull_request: int | None


@dataclass(frozen=True)
class Step:
    """One time that a run reached a step. What comes from the model is empty in the other steps."""

    step: str
    state: StepState
    attempts: int
    seconds: float
    error: str
    started_at: datetime
    ended_at: datetime | None
    agent: str | None
    version: str | None
    calls: int
    tokens: int
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    cost: float


class Runs:
    def __init__(self, connection: psycopg.Connection, find_held: FindHeld) -> None:
        self.connection = connection
        self.find_held = find_held

    def all(self) -> list[Run]:
        """What needs a person comes first, and the newest first in each state."""
        return sorted(self._read(None), key=lambda run: STATES.index(run.state))

    def find(self, run_id: str) -> tuple[Run, list[Step]] | None:
        found = self._read(run_id)
        if not found:
            return None
        with _explained(), self.connection.cursor(row_factory=class_row(Step)) as cursor:
            steps = cursor.execute(_STEPS, {"run_id": run_id}).fetchall()
        return found[0], [_as_seen(step, found[0].state) for step in steps]

    def attempts(self, run: Run) -> list[RunAttempt]:
        """In order. Empty for a run from before they were recorded."""
        found = attempts_of(self.connection, run.id)
        if run.state == "running":
            return found
        # The record of a process that disappeared still says that it works.
        return [replace(one, state="disappeared") if one.state == "running" else one for one in found]

    def pipeline(self, run: Run) -> Pipeline | None:
        """Nothing in a run from before the files, or that no worker started yet."""
        with _explained():
            return pipeline_used(self.connection, run.id)

    def details(self, run_id: str, number: int) -> StepDetails | None:
        """What the step with this number did, from 1, in the order of `find`."""
        with _explained():
            rows = self.connection.execute(_NAMES, (run_id, number)).fetchall()
            if number < 1 or len(rows) < number:
                return None
            moments = read_moments(self.connection, run_id)
        events = PostgresEvents(self.connection).events(run_id)
        return describe_step([name for (name,) in rows], moments, events)

    def messages(
        self, run_id: str, *, after: int = 0, before: int | None = None, search: str = "", limit: int = 50
    ) -> Conversation:
        """A part of the conversation of a run."""
        with _explained():
            return read_messages(
                self.connection, run_id, after=after, before=before, search=search, limit=limit
            )

    def _read(self, run_id: str | None) -> list[Run]:
        rows = self._rows(run_id)
        held = self._held(rows)
        if held is not None and any(_state(row, held) == "stopped" for row in rows):
            # It can have ended between the two questions, and then its record says so now.
            rows = self._rows(run_id)
        return [_run(row, _state(row, held)) for row in rows]

    def _rows(self, run_id: str | None) -> list[Row]:
        with _explained(), self.connection.cursor(row_factory=class_row(Row)) as cursor:
            return cursor.execute(_RUNS, {"run_id": run_id}).fetchall()

    def _held(self, rows: list[Row]) -> Collection[str] | None:
        keys = {row.task_key for row in rows if row.task_key and _state(row, None) != "finished"}
        return self.find_held(keys) if keys else ()


def _state(row: Row, held: Collection[str] | None) -> State:
    """What the run is doing now. The record of a process that disappeared still says that it works."""
    if row.is_cancelled or row.request_state == "cancelled":
        return "cancelled"
    if row.finished_at or row.request_state == "finished":
        return "finished"
    if row.request_state == "waiting":
        return "waiting"
    if row.retry_at:
        # Nobody has the lock, and the worker did not disappear.
        return "trying again"
    knows = held is not None and row.task_key is not None
    is_held = knows and row.task_key in held
    if row.request_state == "running":
        return "stopped" if knows and not is_held else "running"
    # From here, a person started it, or can have continued what the workers left.
    if row.step_state == "waiting":
        return "waiting for a person"
    # The same process can be waiting to try a step that failed again.
    if row.step_state in ("failed", "stopped") and not is_held:
        return row.step_state
    if row.request_state and not is_held:
        return row.request_state
    return "stopped" if knows and not is_held else "running"


def _as_seen(step: Step, state: State) -> Step:
    """A run that does not work has no step that works, and one that works tries its step again."""
    if step.state == "failed" and state == "running":
        return replace(step, state="running")
    if step.state == "running" and state != "running":
        return replace(step, state="cancelled" if state == "cancelled" else "stopped")
    if step.state == "waiting" and state == "cancelled":
        return replace(step, state="cancelled")
    return step


def _run(row: Row, state: State) -> Run:
    event = RequestEvent.from_json(row.event) if row.event else None
    repository, issue = row.repository, row.issue
    if repository is None:
        repository, issue = issue_of(event)
    title = row.title or (title_of(event) if event else "")
    return Run(
        id=row.run_id,
        repository=repository,
        issue=issue,
        title=title,
        agent=row.agent or event.agent,
        state=state,
        reason=(row.reason or row.step_error) if state in ("failed", "trying again") else "",
        retry=Retry(row.retry_at, row.tries + 1, MAX_TASK_ATTEMPTS) if state == "trying again" else None,
        step=row.step,
        dry_run=row.dry_run,
        started_at=row.started_at,
        finished_at=row.finished_at,
        seconds=row.seconds,
        calls=row.calls,
        cost=row.cost,
        pull_request=row.pull_request,
    )


def issue_of(event: RequestEvent) -> tuple[str, int | None]:
    """One strange record must not hide the others."""
    try:
        _, repo, number = json.loads(event.task_key)
        return str(repo), int(number)
    except (ValueError, TypeError):
        return event.task_key, None


def title_of(event: RequestEvent) -> str:
    return event.text.partition("\n")[0].removeprefix("# ")


@contextmanager
def open_runs(database_url: str, find_held: FindHeld) -> Iterator[Runs]:
    """Postgres refuses any change in this connection, whatever the code does."""
    with _explained():
        connection = psycopg.connect(database_url, connect_timeout=5)
    with connection:
        connection.read_only = True
        yield Runs(connection, find_held)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot read the runs in the database: {error}") from error
