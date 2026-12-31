"""Where a run goes after each step. It looks only at the pipeline and at the state, and never at a name.

Each gate says in `outcome` how it ended, because only it knows if a correction can still be made.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import product
from typing import Any

from .pipeline import Node, Pipeline

State = Mapping[str, Any]
PASSED, BACK, STOPPED = "passed", "back", "stopped"


@dataclass(frozen=True)
class Way:
    """One way out of a step. Without a target, the run ends."""

    label: str
    target: str | None


# The steps where an agent starts to write a change.
_WRITE = ("choose", "code")

NO_CHANGE = Way("nothing to change", None)
DRY_RUN = Way("dry run", None)
_STOP = Way("no change was made", "stop")

_BACK = {"approve": "rejected", "review": "problems to correct", "rule": "problems to correct"}
_TO = {
    "publish": "ready to publish",
    "review": "changes to review",
    "rule": "changes to check",
    "ask": "changes to approve",
    "choose": "next team",
    "code": "next agent",
}


def after_ask(pipeline: Pipeline, node: Node, state: State) -> Way:
    return DRY_RUN if state["dry_run"] else Way("wait for the answer", _next(pipeline, node).name)


def after_choose(pipeline: Pipeline, node: Node, state: State) -> Way:
    """The name was checked against the team, and here only a step of the team can be found."""
    if name := state["calls"][-1]["agent"]:
        return Way(name, next(one.name for one in _team(pipeline, node) if one.agent == name))
    return _after_team(pipeline, node, state)


def after_check(pipeline: Pipeline, node: Node, state: State) -> Way:
    if not node.step.team:
        return _after_change(pipeline, node, state)
    last = state["calls"][-1]
    return Way("result", last["step"]) if last["agent"] else _after_team(pipeline, node, state)


def _after_team(pipeline: Pipeline, node: Node, state: State) -> Way:
    """The last call says which team ended. One inside another gives its result to the supervisor above."""
    caller = pipeline.node(state["calls"][-1]["step"]).called_by
    return Way("result", caller) if caller else _after_change(pipeline, node, state)


def _after_change(pipeline: Pipeline, node: Node, state: State) -> Way:
    """When a step of the file ended its work."""
    if node.step.team and state["outcome"] == STOPPED:
        return _STOP
    if not state["after"]:
        # The gates have nothing to look at, but another agent can still have something to do.
        writer = next((one for one in _after(pipeline, node) if one.action in _WRITE), None)
        return _to(writer, state) if writer else NO_CHANGE
    gate = pipeline.node(state["corrected_for"])
    if gate is None or state["has_changes"]:
        return _to(_next(pipeline, node), state)
    if gate.action == "review" and gate.step.after_last == "continue":
        # The agent did not agree. The problems stay open in the pull request, where a person decides.
        return _to(_next(pipeline, gate), state)
    # The other gates have to say yes, so an answer without changes never goes around them.
    return _to(_entry(pipeline, gate), state)


def after_gate(pipeline: Pipeline, node: Node, state: State) -> Way:
    outcome = state["outcome"]
    if outcome == BACK:
        return Way(_BACK[node.action], node.step.back_to)
    if outcome == STOPPED:
        return Way("no more rounds", _STOP.target)
    way = _to(_next(pipeline, node), state)
    return Way("approved", way.target) if node.action == "approve" else way


def _to(following: Node, state: State) -> Way:
    if following.action == "publish" and state["dry_run"]:
        return DRY_RUN
    return Way(_TO[following.action], following.name)


AFTER: dict[str, Callable[[Pipeline, Node, State], Way]] = {
    "ask": after_ask,
    "approve": after_gate,
    "choose": after_choose,
    "check": after_check,
    "review": after_gate,
    "rule": after_gate,
}


def ways(pipeline: Pipeline, node: Node) -> list[Way]:
    """All the ways out of a step, for the graph. A step with only one has no label."""
    if node.action not in AFTER:
        if node.action in ("publish", "stop"):
            return [Way("", None)]
        following = (one for one in _after(pipeline, node) if node.action != "code" or one.action == "check")
        return [Way("", next(following).name)]
    # Only the step where a gate sends the work back can have a correction.
    gates = [step.name for step in pipeline.steps if node.step and step.back_to == node.step.name]
    outcomes = [PASSED, BACK, STOPPED] if node.step and node.step.can_stop else [PASSED, BACK]
    changes = [
        {"after": after, "has_changes": has_changes, "corrected_for": gate}
        for after, has_changes, gate in product(({"file": ""}, {}), (True, False), ("", *gates))
    ]
    if node.step and node.step.team:
        # The team can go on, end its work, or stop the run.
        ended = {"calls": [{"step": node.step.name, "agent": ""}]}
        changes = [{**ended, "outcome": PASSED, **one} for one in changes]
        # A supervisor calls its own team. The guardrails come after an agent of any of them.
        supervisors = [one for one in pipeline.nodes if one.step == node.step and one.action == "choose"]
        for one in supervisors if node.action == "check" else [node]:
            names = [member.agent for member in one.team]
            if one.called_by:
                names.append("")
            changes += [{"calls": [{"step": one.name, "agent": name}]} for name in names]
        changes.append({**ended, "outcome": STOPPED})
    states = {"ask": [{}], "choose": changes, "check": changes}
    found = states.get(node.action, [{"outcome": outcome} for outcome in outcomes])
    # A real run waits for a person, and a dry run ends before it.
    dry_runs = (False,) if node.action == "approve" else (False, True)
    after = AFTER[node.action]
    return list(
        dict.fromkeys(
            after(pipeline, node, {**state, "dry_run": dry_run})
            for state, dry_run in product(found, dry_runs)
        )
    )


def _team(pipeline: Pipeline, node: Node) -> tuple[Node, ...]:
    return tuple(one for one in pipeline.nodes if one.step == node.step and one.called_by == node.name)


def _after(pipeline: Pipeline, node: Node) -> tuple[Node, ...]:
    nodes = pipeline.nodes
    if node.action == "choose":
        # The next step is the one after the team.
        node = next(one for one in nodes if one.action == "check" and one.step == node.step)
    return nodes[nodes.index(node) + 1 :]


def _next(pipeline: Pipeline, node: Node) -> Node:
    return _after(pipeline, node)[0]


def _entry(pipeline: Pipeline, gate: Node) -> Node:
    """Where a gate starts: a person is asked before the answer."""
    return next(node for node in pipeline.nodes if node.step == gate.step)
