"""What the workers are doing, from the records in Postgres."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import psycopg

from .attempts import IS_TRYING_AGAIN
from .errors import ServiceError
from .events import RequestEvent

FINISHED_SHOWN = 10

# The order in which a person wants to see them.
_ORDER = (
    "running",
    "trying again",
    "stopped",
    "waiting",
    "waiting for a person",
    "failed",
    "cancelled",
    "finished",
)

_TASKS = f"""
SELECT r.event, CASE WHEN {IS_TRYING_AGAIN} THEN 'trying again' ELSE r.state END,
    r.run_id, r.attempt, r.updated_at, coalesce(sum(c.cost), 0)
FROM requests r LEFT JOIN model_calls c USING (run_id)
GROUP BY r.request_id ORDER BY r.updated_at DESC
"""  # noqa: S608 - only our own text


@dataclass(frozen=True)
class Task:
    event: RequestEvent
    state: str
    run_id: str | None
    attempts: int
    since: datetime
    cost: float


def read_tasks(connection: psycopg.Connection, is_locked: Callable[[str], bool] | None = None) -> list[Task]:
    """A task without a lock has no worker, whatever its record says. Without `is_locked`, nobody knows."""
    try:
        rows = connection.execute(_TASKS).fetchall()
    except psycopg.Error as error:
        raise ServiceError(f"cannot read the tasks in the database: {error}") from error
    tasks = []
    for text, state, *others in rows:
        event = RequestEvent.from_json(text)
        if state == "running" and is_locked and not is_locked(event.task_key):
            state = "stopped"
        tasks.append(Task(event, state, *others))
    # The newest first in each state.
    return sorted(tasks, key=lambda task: _ORDER.index(task.state))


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
    lines = [f"{'STATE':<20}  {'RUN':<16}  {'TRIES':>5}  {'COST':>10}  {'SINCE':<16}  TASK"]
    finished = 0
    for task in tasks:
        finished += task.state == "finished"
        if task.state == "finished" and finished > FINISHED_SHOWN and not show_all:
            continue
        lines.append(
            f"{task.state:<20}  {task.run_id or '-':<16}  {task.attempts:>5}  {f'US$ {task.cost:.4f}':>10}  "
            f"{task.since.astimezone():%Y-%m-%d %H:%M}  {name(task.event)}"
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
