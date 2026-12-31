"""What one step received and did, from the saved state of the run and its conversation.

Nothing here is recorded only for the pages. The checkpoints have the state before and after each
step, and the conversation has what the model received and the files that it read.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import groupby

from .coder import diff_file
from .conversation import Event
from .graph import Moment
from .planner import describe_plan, plan_comment
from .reviewer import bullet, list_problems
from .steps import READABLE_VERSIONS, RunState
from .supervisor import describe_result


@dataclass(frozen=True)
class Part:
    title: str
    text: str


@dataclass(frozen=True)
class FileChange:
    path: str
    # In the unified format, with + and - at the start of the lines.
    diff: str


@dataclass(frozen=True)
class StepDetails:
    input: list[Part]
    output: list[Part]
    # That the agent read, in order.
    files: list[str]
    # In a correction, only what is new in it.
    changes: list[FileChange]
    # Its number in the conversation. Empty in a step without a model, and after `platform-agent clean`.
    first_message: int | None


def describe_step(names: Sequence[str], moments: Sequence[Moment], events: Sequence[Event]) -> StepDetails:
    """The last one of `names`, which are the steps of the run until then."""
    states = _states(names, moments)
    before, after, later = (*states, None, None, None)[:3]
    numbered = _conversation(names, events)
    conversation = [event for _, event in numbered]
    action = moments[0].pipeline.action(names[-1]) if moments else None
    texts = _TEXTS.get(action)
    received, done = texts(before, after) if texts and before else ([], [])
    return StepDetails(
        input=[*received, *_task(conversation)],
        output=done,
        files=_files(conversation),
        changes=_changes(action, before, after, later),
        first_message=numbered[0][0] if numbered else None,
    )


def _states(names: Sequence[str], moments: Sequence[Moment]) -> list[RunState]:
    """The state before the step, after it, and after the next one, as far as the run went.

    A run that started before its steps were recorded has more moments than steps, and to guess
    which one belongs to a step could show the text of another one.
    """
    if [moment.next_step for moment in moments[: len(names)]] != list(names):
        return []
    states = [moment.state for moment in moments[len(names) - 1 : len(names) + 2]]
    return states if states[0].get("version") in READABLE_VERSIONS else []


def _conversation(names: Sequence[str], events: Sequence[Event]) -> list[tuple[int, Event]]:
    """By order and not by time, because the clocks of the agent and of the database can differ.

    Between two visits to a step with a model there is always another one that records something.
    """
    numbered = enumerate(events, 1)
    visits = [list(group) for step, group in groupby(numbered, lambda one: one[1].step) if step == names[-1]]
    number = names.count(names[-1]) - 1
    return visits[number] if number < len(visits) else []


def _task(events: Sequence[Event]) -> list[Part]:
    """What the model received first. Another attempt of the step receives it again."""
    first: dict[str, str] = {}
    for event in events:
        if event.kind == "message":
            first.setdefault(event.content.get("role", ""), event.content.get("text", ""))
    titles = {"user": "Task for the model", "system": "Instructions of the agent"}
    return [Part(title, first[role]) for role, title in titles.items() if role in first]


def _files(events: Sequence[Event]) -> list[str]:
    asked = {
        event.content.get("id"): event.content.get("args", {}).get("path")
        for event in events
        if event.kind == "tool_call" and event.content.get("name") == "get_file_contents"
    }
    results = {event.content.get("id"): event.content for event in events if event.kind == "tool_result"}
    read = (
        path
        for call, path in asked.items()
        # A problem is also a result, such as a file that does not exist.
        if path and results.get(call, {}).get("text", "").startswith("<file ")
    )
    return list(dict.fromkeys(read))


def _changes(
    action: str | None, before: RunState | None, after: RunState | None, later: RunState | None
) -> list[FileChange]:
    if before is None:
        return []
    if action == "publish" or (action == "ask" and before.get("proposal")):
        return compare(before, {}, before.get("after", {}))
    # The agent answers with edits, and `check` turns them into files.
    checked = {"code": later, "check": after}.get(action)
    return compare(checked, before.get("after", {}), checked["after"]) if checked else []


def compare(state: RunState, old: dict[str, str], new: dict[str, str]) -> list[FileChange]:
    """A file that is in none of the two is as it was in the repository."""
    originals = state.get("originals", {})
    changes = []
    for path in dict.fromkeys([*old, *new]):
        was, now = (files.get(path, originals.get(path)) for files in (old, new))
        if was != now:
            changes.append(FileChange(path, "\n".join(diff_file(path, was, now))))
    return changes


Texts = tuple[list[Part], list[Part]]


def _read(before: RunState, after: RunState | None) -> Texts:
    received = [Part("Issue", f"#{before['number']} of {before['repo']}")]
    if after is None:
        return received, []
    issue, pull_request = after["issue"], after["pull_request"]
    found = [f"{len(after['files'])} files in the repository"]
    if pull_request:
        found.append(f"An open pull request to update: {pull_request['url']}")
        found.append(f"{len(after['review'])} comments of its review")
    text = f"{issue['title']}\n\n{issue['body']}".strip()
    return received, [Part("Text of the issue", text), Part("What it found", "\n".join(found))]


def _plan(before: RunState, after: RunState | None) -> Texts:
    return [], [Part("Plan", describe_plan(after["plans"][-1]))] if after else []


def _ask(before: RunState, after: RunState | None) -> Texts:
    received = _asked(before)
    if after is None:
        return received, []
    if before["dry_run"]:
        return received, [Part("Result", "Dry run: nothing was written to GitHub.")]
    if before.get("proposal"):
        return received, [Part("Result", f"It was commented on the issue #{before['number']}.")]
    return received, [Part("Comment on the issue", plan_comment(before["plans"][-1], before["run_id"]))]


def _asked(before: RunState) -> list[Part]:
    """What the person saw: a plan until there is a change."""
    if proposal := before.get("proposal"):
        return [Part("Change", f"{proposal['title']}\n\n{proposal['summary']}")]
    return [Part("Plan", describe_plan(before["plans"][-1]))]


def _approve(before: RunState, after: RunState | None) -> Texts:
    received = _asked(before)
    if after is None:
        return received, []
    if before.get("proposal"):
        last = after["rounds"][-1]
        text = "\n\n".join([*(problem["reason"] for problem in last["problems"]), last["url"]])
        return received, [Part("Rejected" if last["problems"] else "Approved", text)]
    plan = after["plans"][-1]
    text = "\n\n".join(text for text in (plan["answer"], plan["url"]) if text)
    return received, [Part("Approved" if after["approved"] else "Rejected", text)]


def _choose(before: RunState, after: RunState | None) -> Texts:
    if after is None:
        return [], []
    # The first one that is new. After it, the supervisor above can have ended too.
    call = after["calls"][len(before.get("calls", []))]
    if not call["agent"]:
        return [], [Part("The work of the team ended", call["reason"])]
    return [], [Part("Chose", call["agent"]), Part("Reason", call["reason"]), Part("Task", call["task"])]


def _code(before: RunState, after: RunState | None) -> Texts:
    if after is None:
        return [], []
    # In a team, the result of an agent that did not finish is in its call.
    if (calls := after.get("calls")) and calls[-1]["problem"]:
        return [], [Part("Result", describe_result(calls[-1]))]
    answer = after["answer"]
    done = [Part("Answer", f"{answer['title']}\n\n{answer['summary']}")]
    if answer["changes"]:
        reasons = "\n".join(bullet(change["path"], change["reason"]) for change in answer["changes"])
        done.append(Part("Reason of each change", reasons))
    return [], done


def _check(before: RunState, after: RunState | None) -> Texts:
    if (calls := before.get("calls")) and calls[-1]["problem"]:
        # There is no new answer, and the one in the state is from another agent.
        return [], [Part("Result", "The agent did not finish, so there was nothing to check.")]
    count = len(before["answer"]["changes"])
    received = [Part("Answer of the agent", f"{count} changed {'file' if count == 1 else 'files'}")]
    if after is None:
        return received, []
    text = "The change passed the guardrails." if after["after"] else "Nothing is left to change."
    return received, [Part("Result", text)]


def _review(before: RunState, after: RunState | None) -> Texts:
    if after is None:
        return [], []
    last = after["rounds"][-1]
    if last["failure"]:
        return [], [Part("The review did not finish", last["failure"])]
    if not last["problems"]:
        return [], [Part("Result", "Approved, without problems.")]
    return [], [Part("Problems", list_problems(last["problems"]))]


def _stop(before: RunState, after: RunState | None) -> Texts:
    return [Part("Why the run ended", before["stopped"])], []


def _publish(before: RunState, after: RunState | None) -> Texts:
    proposal = before["proposal"]
    received = [Part("Change", f"{proposal['title']}\n\n{proposal['summary']}")]
    return received, [Part("Pull request", after["url"])] if after else []


# By what the step does, because its name can be any. One that is not here shows only its times, its cost
# and its conversation.
_TEXTS: dict[str, Callable[[RunState, RunState | None], Texts]] = {
    "read": _read,
    "plan": _plan,
    "ask": _ask,
    "approve": _approve,
    "choose": _choose,
    "code": _code,
    "check": _check,
    "review": _review,
    "rule": _review,
    "stop": _stop,
    "publish": _publish,
}
