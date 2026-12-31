"""Continue from the pages a run that stopped with an error (ADR 0007).

A run that waits for a person is different: it needs an answer, which is in `approvals.py`.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg

from .answers import Answers
from .approvals import request_of
from .errors import NotWaitingError, ServiceError
from .graph import Moment, read_last_moment
from .guardrails import MAX_RUN_COST, MAX_RUN_MODEL_CALLS, MAX_RUN_SECONDS
from .log import warn
from .runs import Run, Runs
from .steps import STATE_VERSION

# The lock is only for who changes something, because the pages cannot.
_RECORD = """
SELECT v.id, v.step, v.attempts, v.cause, q.state, q.attempt
FROM (SELECT %(run_id)s::text AS run_id) r
LEFT JOIN LATERAL (
    SELECT * FROM step_visits WHERE run_id = r.run_id ORDER BY id DESC LIMIT 1
) v ON true
LEFT JOIN requests q ON q.run_id = r.run_id
"""
_LOCK = "SELECT FROM requests WHERE run_id = %s FOR UPDATE"


@dataclass(frozen=True)
class Stop:
    """Why a run does not go on by itself, and what a person can do."""

    # Belongs to this stop only, so an old page never continues the run after another error.
    code: str
    # Where it goes on. Empty when it starts from the beginning.
    step: str | None
    # Empty when the button can continue it.
    problem: str
    # The one that continues it after the person solved the problem. Empty when none can.
    command: str
    # Of the run with all its attempts, also the ones after it continues.
    max_cost: float
    max_calls: int
    max_seconds: int


@dataclass(frozen=True)
class Continued:
    # False when it was already in the queue or at work, such as after a second click.
    is_new: bool


@dataclass(frozen=True)
class _Record:
    visit: int | None
    step: str | None
    attempts: int | None
    cause: str | None
    request_state: str | None
    attempt: int | None

    @property
    def code(self) -> str:
        """Each new attempt changes it, whoever makes it."""
        return f"{self.visit or 0}-{self.attempts or 0}-{self.attempt or 0}"


def read_stop(runs: Runs, run: Run) -> Stop | None:
    """Nothing when the run does not need it."""
    if run.state not in ("failed", "stopped"):
        return None
    record = _record(runs.connection, run.id)
    moment = read_last_moment(runs.connection, run.id)
    step = moment.next_step if moment else None
    problem, command = _problem(run, record, moment)
    return Stop(record.code, step, problem, command, MAX_RUN_COST, MAX_RUN_MODEL_CALLS, MAX_RUN_SECONDS)


def continue_from_page(
    runs: Runs, answers: Answers, publish_waiting: Callable[[Answers], None], run_id: str, code: str
) -> Continued:
    """Put the run in the queue, once for each stop."""
    found = runs.find(run_id)
    if found is None:
        raise NotWaitingError(f"there is no run {run_id}")
    run = found[0]
    stop = read_stop(runs, run)
    if stop is None or stop.code != code:
        # Somebody continued it, here or in a terminal.
        return Continued(False)
    if stop.problem:
        raise NotWaitingError(f"the run cannot continue: {stop.problem}")
    requests = answers.requests
    event = requests.find(run_id) or request_of(read_last_moment(runs.connection, run_id).state)
    with _explained(), requests.connection.transaction():
        requests.connection.execute(_LOCK, (run_id,))
        is_same = _record(requests.connection, run_id).code == code
        is_new = is_same and requests.resume(event, run_id, after_failure=True)
    try:
        # Also after a second click, whose lock can have hidden the request from the first one.
        publish_waiting(answers)
    except ServiceError as error:
        # The request is recorded, and the source publishes it when Kafka is back.
        warn(f"the run {run_id} will continue, but it is not in the queue yet: {error}")
    return Continued(is_new)


def _record(connection: psycopg.Connection, run_id: str) -> _Record:
    with _explained():
        return _Record(*connection.execute(_RECORD, {"run_id": run_id}).fetchone())


def _problem(run: Run, record: _Record, moment: Moment | None) -> tuple[str, str]:
    """Why the button cannot continue it, and the command that can."""
    in_terminal = f"platform-agent continue {run.id}"
    if record.request_state == "running":
        return "The worker that had it disappeared. It goes on by itself when a worker is running.", ""
    if run.dry_run:
        return "It is a dry run, and the workers do not run them.", in_terminal
    if moment and moment.state.get("version") != STATE_VERSION:
        return "It is from another version of the platform. Start a new run.", ""
    if moment and moment.action == "stop":
        return "The work was not accepted in the last round of its pipeline. Start a new run.", ""
    command = f"platform-agent send-back {run.id}" if record.request_state == "failed" else in_terminal
    if record.cause == "refused" or (
        run.state == "failed" and moment and moment.pipeline.action(record.step) == "check"
    ):
        # The same rule would refuse it again.
        return "The guardrails refused it. Correct the reason before you continue it.", command
    if record.request_state is None and not (moment and "issue" in moment.state):
        return "It stopped before it read the issue. Start a new run.", ""
    if limit := _limit(run, moment.action if moment else None):
        return f"The run used all its {limit}, and a limit counts all the attempts. Start a new run.", ""
    if record.cause == "no budget":
        return "The key of the agent has no budget. Give it more before you continue the run.", command
    return "", ""


def _limit(run: Run, action: str | None) -> str:
    """As in `RunBudget`: the time stops any step, and the others only stop the model."""
    if run.seconds >= MAX_RUN_SECONDS:
        return "time"
    if action == "publish":
        return ""
    if run.cost >= MAX_RUN_COST:
        return "money"
    return "calls to the model" if run.calls >= MAX_RUN_MODEL_CALLS else ""


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        raise ServiceError(f"cannot continue the run in the database: {error}") from error
