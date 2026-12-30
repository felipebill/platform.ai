"""What the workers are doing, from the records in Postgres. Reading it never takes a task or a lock."""

from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

import psycopg

from .attempts import IS_TRYING_AGAIN
from .errors import ServiceError
from .events import RequestEvent
from .runs import issue_of, title_of

FINISHED_SHOWN = 10

TaskState = Literal[
    "running",
    "trying again",
    "stopped",
    "waiting",
    "waiting for a person",
    "failed",
    "cancelled",
    "finished",
]

# The order in which a person wants to see them.
_ORDER: tuple[TaskState, ...] = TaskState.__args__
# The others need no worker.
_IN_QUEUE = ("running", "trying again", "stopped", "waiting", "failed")
# These have a worker, or had one until a moment ago.
_AT_WORK = ("running", "trying again", "stopped")

# Which of these tasks have a lock. Nothing when Redis does not answer.
FindHeld = Callable[[Collection[str]], Collection[str] | None]

_TASKS = f"""
SELECT r.event, CASE WHEN {IS_TRYING_AGAIN} THEN 'trying again' ELSE r.state END,
    r.run_id, r.attempt, r.updated_at, coalesce(c.cost, 0), a.worker, v.step, r.reason,
    r.published_at IS NOT NULL, concat_ws('-', coalesce(v.id, 0), coalesce(v.attempts, 0), r.attempt)
FROM requests r
LEFT JOIN (SELECT run_id, sum(cost) AS cost FROM model_calls GROUP BY run_id) c USING (run_id)
LEFT JOIN LATERAL (
    SELECT worker FROM run_attempts WHERE run_id = r.run_id ORDER BY number DESC LIMIT 1
) a ON true
LEFT JOIN LATERAL (
    SELECT id, step, attempts FROM step_visits WHERE run_id = r.run_id ORDER BY id DESC LIMIT 1
) v ON true
ORDER BY r.updated_at DESC
"""  # noqa: S608 - only our own text


@dataclass(frozen=True)
class Task:
    event: RequestEvent
    state: TaskState
    run_id: str | None
    attempts: int
    since: datetime
    cost: float
    # Of its last attempt. Empty when it never started, or started before the attempts were recorded.
    worker: str | None
    # Where the run is, or where it stopped.
    step: str | None
    reason: str
    # Whether Kafka has it.
    is_published: bool
    # Of this end only, as in `continuing.Stop`.
    stop: str


@dataclass(frozen=True)
class QueuedTask:
    """A task that a worker has, or will have, or that failed."""

    id: str
    repository: str
    issue: int | None
    title: str
    agent: str
    state: TaskState
    # Empty when it never started.
    run_id: str | None
    step: str | None
    # Without the one that comes next.
    attempts: int
    since: datetime
    # Only while a worker has it, or until another one continues it.
    worker: str | None
    # Why it failed, or why the last attempt did.
    reason: str
    # False when it waits and Kafka does not have it yet, so no worker can see it.
    is_published: bool
    # What `continue` needs to run it again. Only when it failed.
    stop: str | None


@dataclass(frozen=True)
class Queue:
    tasks: list[QueuedTask]
    # Of all the tasks, as in `platform-agent status`.
    counts: dict[TaskState, int] = field(default_factory=dict)
    # False when Redis did not answer, so a worker that stopped still looks as if it works.
    knows_workers: bool = True


def read_tasks(connection: psycopg.Connection, find_held: FindHeld | None = None) -> list[Task]:
    """A task without a lock has no worker, whatever its record says. Without `find_held`, nobody knows."""
    return _read_tasks(connection, find_held or (lambda _: None))[0]


def _read_tasks(connection: psycopg.Connection, find_held: FindHeld) -> tuple[list[Task], bool]:
    tasks = _rows(connection)
    keys = {task.event.task_key for task in tasks if task.state == "running"}
    held = find_held(keys) if keys else ()
    if held is None:
        return _sorted(tasks), False
    if keys - set(held):
        # It can have ended between the two questions, and then its record says so now.
        tasks = _rows(connection)
    lost = keys - set(held)
    seen = [
        replace(task, state="stopped") if task.state == "running" and task.event.task_key in lost else task
        for task in tasks
    ]
    return _sorted(seen), True


def _sorted(tasks: list[Task]) -> list[Task]:
    """The newest first in each state."""
    return sorted(tasks, key=lambda task: _ORDER.index(task.state))


def read_queue(connection: psycopg.Connection, find_held: FindHeld, limit: int) -> Queue:
    tasks, knows_workers = _read_tasks(connection, find_held)
    counts = {state: sum(task.state == state for task in tasks) for state in _ORDER}
    shown = [task for task in tasks if task.state in _IN_QUEUE][:limit]
    return Queue([_queued(task) for task in shown], counts, knows_workers)


def _queued(task: Task) -> QueuedTask:
    repository, issue = issue_of(task.event)
    is_failed = task.state == "failed"
    return QueuedTask(
        id=task.event.request_id,
        repository=repository,
        issue=issue,
        title=title_of(task.event),
        agent=task.event.agent,
        state=task.state,
        run_id=task.run_id,
        step=task.step,
        attempts=task.attempts,
        since=task.since,
        worker=task.worker if task.state in _AT_WORK else None,
        reason=task.reason if is_failed or task.state == "trying again" else "",
        is_published=task.is_published,
        stop=task.stop if is_failed else None,
    )


def _rows(connection: psycopg.Connection) -> list[Task]:
    try:
        rows = connection.execute(_TASKS).fetchall()
    except psycopg.Error as error:
        raise ServiceError(f"cannot read the tasks in the database: {error}") from error
    return [Task(RequestEvent.from_json(text), *others) for text, *others in rows]


def describe_tasks(
    tasks: list[Task],
    name: Callable[[RequestEvent], str],
    *,
    show_all: bool = False,
    state: str | None = None,
) -> str:
    if state is not None:
        tasks = [task for task in tasks if task.state == state]
    if not tasks:
        return "No tasks yet." if state is None else f"No tasks in the state {state}."
    lines = [f"{'STATE':<20}  {'RUN':<16}  {'TRIES':>5}  {'COST':>10}  {'SINCE':<16}  {'WORKER':<12}  TASK"]
    finished = 0
    for task in tasks:
        finished += task.state == "finished"
        if task.state == "finished" and finished > FINISHED_SHOWN and not show_all:
            continue
        worker = (task.worker or "unknown") if task.state in _AT_WORK else "-"
        lines.append(
            f"{task.state:<20}  {task.run_id or '-':<16}  {task.attempts:>5}  {f'US$ {task.cost:.4f}':>10}  "
            f"{task.since.astimezone():%Y-%m-%d %H:%M}  {worker:<12}  {name(task.event)}"
        )
    limited = finished > FINISHED_SHOWN and not show_all
    if state is not None and limited:
        tasks = tasks[:FINISHED_SHOWN]
    counts = [f"{count} {kind}" for kind in _ORDER if (count := sum(task.state == kind for task in tasks))]
    summary = f"{', '.join(counts)}. Cost of all: US$ {sum(task.cost for task in tasks):.4f}"
    lines.append("")
    if limited:
        notice = f"Only the last {FINISHED_SHOWN} finished tasks are shown. Use --all to see the others."
        lines.extend((summary, notice) if state is None else (notice, summary))
    else:
        lines.append(summary)
    return "\n".join(lines)
