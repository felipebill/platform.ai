"""The plans that wait for a person, and what the pages can do with them (ADR 0007)."""

import json
from collections.abc import Callable
from dataclasses import dataclass

from .answers import Answer, Answers, find_answer, newest_answers
from .errors import NotWaitingError, ServiceError
from .events import RequestEvent, make_request_id
from .github import SOURCE, task_key
from .graph import Moment, read_last_moment
from .log import warn
from .runs import Run, Runs
from .steps import STATE_VERSION, RunState

# How long the page shows a plan after its answer.
DAYS = 7


@dataclass(frozen=True)
class PlannedChange:
    path: str
    change: str


@dataclass(frozen=True)
class PlanToAnswer:
    # Belongs to this plan only, so an answer never approves another one.
    code: str
    run: Run
    summary: str
    files: list[PlannedChange]
    # Only an answer from the pages. One on the issue is read when the run continues.
    answer: Answer | None


def read_plans(runs: Runs) -> list[PlanToAnswer]:
    """The ones that wait, and then the ones that were answered a short time ago."""
    connection = runs.connection
    by_id = {run.id: run for run in runs.all()}
    states: dict[str, Moment | None] = {}

    def read(run_id: str) -> Moment | None:
        if run_id not in states:
            states[run_id] = read_last_moment(connection, run_id)
        return states[run_id]

    waiting = []
    for run in by_id.values():
        if run.state == "waiting for a person" and (state := _asking(read(run.id))):
            plan = state["plans"][-1]
            waiting.append(_plan(run, plan, find_answer(connection, plan["code"])))
    shown = {plan.code for plan in waiting}
    answered = []
    for answer in newest_answers(connection, DAYS):
        moment, run = read(answer.run_id), by_id.get(answer.run_id)
        plans = moment.state.get("plans", []) if moment else []
        found = next((plan for plan in plans if plan["code"] == answer.plan), None)
        if run and found and answer.plan not in shown:
            answered.append(_plan(run, found, answer))
    # An answer that was just saved is not something that waits.
    return [*sorted(waiting, key=lambda plan: plan.answer is not None), *answered]


def answer_plan(
    runs: Runs,
    answers: Answers,
    publish_waiting: Callable[[Answers], None],
    run_id: str,
    code: str,
    *,
    approved: bool,
    text: str,
    by: str,
    place: str,
) -> Answer:
    """Save the answer and put the run in the queue. The first answer to a plan is the one that counts."""
    try:
        event = request_of(_waiting_state(runs, run_id, code))
    except NotWaitingError:
        # Perhaps because of another answer, which can also arrive during the check.
        before = answers.find(code)
        if before is None or before.run_id != run_id:
            raise
        return before
    answer = answers.add(event, run_id, code, approved=approved, text=text, by=by, place=place)
    try:
        publish_waiting(answers)
    except ServiceError as error:
        # The request is recorded, and the source publishes it when Kafka is back.
        warn(f"the answer is saved, but the run {run_id} is not in the queue yet: {error}")
    return answer


def _waiting_state(runs: Runs, run_id: str, code: str) -> RunState:
    state = _asking(read_last_moment(runs.connection, run_id))
    found = runs.find(run_id)
    if not state or not found or found[0].state != "waiting for a person":
        raise NotWaitingError(f"the run {run_id} does not wait for an answer")
    if state["plans"][-1]["code"] != code:
        raise NotWaitingError("there is a newer plan, so read it before you answer")
    return state


def _asking(moment: Moment | None) -> RunState | None:
    if moment is None or moment.next_step != "approve" or moment.state.get("version") != STATE_VERSION:
        return None
    return moment.state


def _plan(run: Run, plan: dict, answer: Answer | None) -> PlanToAnswer:
    files = [PlannedChange(file["path"], file["change"]) for file in plan["files"]]
    return PlanToAnswer(plan["code"], run, plan["summary"], files, answer)


def request_of(state: RunState) -> RequestEvent:
    """What a worker needs to continue a run that started in a terminal."""
    key = task_key(state["repo"], state["number"])
    scope = json.loads(key)[1]
    issue = state["issue"]
    return RequestEvent(
        version=1,
        source=SOURCE,
        request_id=make_request_id(SOURCE, scope, f"run/{state['run_id']}"),
        task_key=key,
        author=issue["author"],
        text=f"# {issue['title']}\n\n{issue['body']}",
        agent=state["agent"],
    )
