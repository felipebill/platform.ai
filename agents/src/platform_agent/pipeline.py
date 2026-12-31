"""The steps of a run, from a file that a person can change (ADR 0008).

The file has only a list of steps, in the order in which they run. A gate can send the work back to
an earlier one. Our own steps are never in the file: `nodes` adds them, so nobody can remove them.
"""

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

import yaml

from .errors import AgentError, Refused
from .guardrails import MAX_APPROVALS, MAX_PIPELINE_STEPS, MAX_REVIEWS, MAX_TEAM_CALLS, MAX_TEAM_DEPTH
from .rules import MAX_VALUE, RULES

Action = Literal[
    "read", "plan", "ask", "approve", "choose", "code", "check", "review", "rule", "publish", "stop"
]
Kind = Literal["model", "code", "person"]

_FIELDS = ("name", "description", "steps")
# The fields of each type of step. All of them are required.
_TYPES = {
    "agent": ("name", "type", "agent", "writes"),
    "supervisor": ("name", "type", "agent", "writes", "team", "max_calls"),
    "approval": ("name", "type", "back_to", "max_rounds"),
    "review": ("name", "type", "agent", "back_to", "max_rounds", "after_last"),
    "rule": ("name", "type", "rule", "value", "back_to", "max_rounds", "after_last"),
}
_MAX_ROUNDS = {"approval": MAX_APPROVALS, "review": MAX_REVIEWS, "rule": MAX_REVIEWS}
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_MAX_NAME = 40
_MAX_DESCRIPTION = 200
# Our own steps. When there is more than one of them, the name of the step that they belong to comes after
# `check-` or `ask-`.
_FIXED = ("read", "ask", "check", "publish", "stop")
_FIXED_PREFIXES = ("ask-", "check-")
# What a supervisor answers when the work is ready, so no agent of a team can have this name.
DONE = "done"


@dataclass(frozen=True)
class Member:
    """One agent of a team. With its own team, it is a supervisor too, and never works itself."""

    agent: str
    team: "tuple[Member, ...]" = ()
    max_calls: int = 0


@dataclass(frozen=True)
class Step:
    """One step of the file. What its type does not have is empty."""

    name: str
    type: str
    agent: str = ""
    # `plan` or `change`.
    writes: str = ""
    back_to: str = ""
    max_rounds: int = 0
    # What happens after the last round of a gate: `continue` or `stop`.
    after_last: str = ""
    # One of `RULES`, and its number.
    rule: str = ""
    value: int = 0
    # The agents that a supervisor can call, and how many times each time that the work comes to it.
    team: tuple[Member, ...] = ()
    max_calls: int = 0

    @property
    def can_stop(self) -> bool:
        """Whether it can end the run with a reason. Nobody goes on without the approval of a person, or
        when a team made nothing.
        """
        return self.type in ("approval", "supervisor") or self.after_last == "stop"


@dataclass(frozen=True)
class Node:
    """One step of the run, from the file or ours."""

    name: str
    # Which function of `Steps` does it.
    action: Action
    kind: Kind
    # The step of the file that it belongs to. Ours before and after all of them have none.
    step: Step | None = None
    # In the steps of a team, who works, and the step of the supervisor that called it. The guardrails of
    # the team have only the first supervisor, because they come after any agent.
    member: Member | None = None
    called_by: str | None = None

    @property
    def agent(self) -> str:
        """Who works in it. Empty in a step without a model."""
        if self.member:
            return self.member.agent
        return self.step.agent if self.step and self.kind == "model" else ""

    @property
    def team(self) -> tuple[Member, ...]:
        """Who the supervisor of this step can call."""
        return (self.member or self.step).team if self.action == "choose" else ()

    @property
    def max_calls(self) -> int:
        return (self.member or self.step).max_calls if self.action == "choose" else 0


@dataclass(frozen=True)
class Pipeline:
    name: str
    description: str
    steps: tuple[Step, ...]

    def saved(self) -> dict[str, Any]:
        """For the state of the run, in the same format as the file."""
        steps = [{field: getattr(step, field) for field in _TYPES[step.type]} for step in self.steps]
        # A tuple would not be the same after it is saved.
        steps = [{**step, "team": _saved_team(step["team"])} if "team" in step else step for step in steps]
        return {"name": self.name, "description": self.description, "steps": steps}

    @property
    def version(self) -> str:
        """The same content always has the same one. Comments and the order of the fields do not count."""
        return sha256(json.dumps(self.saved(), sort_keys=True).encode()).hexdigest()[:12]

    @property
    def writers(self) -> tuple[Step, ...]:
        """The steps that change files."""
        return tuple(step for step in self.steps if step.writes == "change")

    @property
    def author(self) -> str:
        """The agent whose name represents the run."""
        return self.writers[0].agent

    @property
    def planner(self) -> str:
        """Empty when there is no plan to approve."""
        return next((step.agent for step in self.steps if step.writes == "plan"), "")

    @property
    def agents(self) -> tuple[str, ...]:
        """Each one once, in order."""
        names = (name for step in self.steps for name in (step.agent, *_names(step.team)))
        return tuple(dict.fromkeys(name for name in names if name))

    @property
    def asks_a_person(self) -> bool:
        return any(step.type == "approval" for step in self.steps)

    def approves(self, step: Step) -> str:
        """What a person approves in this step: `plan` or `change`."""
        return next(one.writes for one in self.steps if one.name == step.back_to)

    @property
    def nodes(self) -> tuple[Node, ...]:
        """All the steps of a run, in order. Only here our own steps are put between the ones of the file."""
        found = [Node("read", "read", "code")]
        approvals = [step for step in self.steps if step.type == "approval"]
        for step in self.steps:
            if step.type == "approval":
                ask = "ask" if len(approvals) == 1 else f"ask-{step.name}"
                found += [Node(ask, "ask", "code", step), Node(step.name, "approve", "person", step)]
            elif step.type == "review":
                found.append(Node(step.name, "review", "model", step))
            elif step.type == "rule":
                found.append(Node(step.name, "rule", "code", step))
            elif step.writes == "plan":
                found.append(Node(step.name, "plan", "model", step))
            else:
                check = Node(
                    "check" if len(self.writers) == 1 else f"check-{step.name}", "check", "code", step
                )
                if step.team:
                    check = replace(check, called_by=step.name)
                    found += [Node(step.name, "choose", "model", step), *_team_nodes(step), check]
                else:
                    found += [Node(step.name, "code", "model", step), check]
        found.append(Node("publish", "publish", "code"))
        if any(step.can_stop for step in self.steps):
            found.append(Node("stop", "stop", "code"))
        return tuple(found)

    @property
    def max_steps(self) -> int:
        """More than any run can need. It only stops a mistake in our own code."""
        once = len(self.nodes) + sum(_most_steps(step) for step in self.steps)
        return once * (1 + sum(step.max_rounds for step in self.steps)) + 1

    def node(self, name: str | None) -> Node | None:
        return next((node for node in self.nodes if node.name == name), None)

    def action(self, name: str | None) -> Action | None:
        """What a step does, whatever its name is."""
        node = self.node(name)
        return node.action if node else None

    def with_author(self, agent: str) -> "Pipeline":
        """The same steps, with another agent that writes the change."""
        if agent == self.author:
            return self
        if len(self.writers) > 1 or self.writers[0].team:
            raise AgentError(
                f"the pipeline {self.name!r} has more than one agent that writes the change, "
                "so choose them in its file"
            )
        steps = (replace(step, agent=agent) if step in self.writers else step for step in self.steps)
        return replace(self, steps=tuple(steps))


def load_pipeline(folder: Path, name: str) -> Pipeline:
    files = {path.stem: path for path in folder.glob("*.yaml") if path.is_file()}
    if name not in files:
        available = ", ".join(sorted(files)) or "none"
        raise AgentError(f"unknown pipeline {name!r}; available pipelines: {available}")
    path = files[name]
    try:
        found = parse_pipeline(path.read_text(encoding="utf-8"))
        if found.name != name:
            raise AgentError(f"name: expected {name!r}, as the name of the file")
    except (OSError, UnicodeError) as error:
        raise AgentError(f"{path}: cannot read the pipeline: {error}") from error
    except AgentError as error:
        raise type(error)(f"{path}: {error}") from error
    return found


def parse_pipeline(text: str) -> Pipeline:
    """From the text of a file, wherever it comes from."""
    try:
        data = yaml.load(text, _UniqueKeys)  # noqa: S506 - it is a safe loader
    except (ValueError, RecursionError, yaml.YAMLError) as error:
        raise AgentError(f"cannot read the YAML: {error}") from error
    return read_pipeline(data)


def pipeline_of(state: Mapping[str, Any] | None) -> Pipeline | None:
    """The one that a run started with, also after its file changed. Nothing in a run from before the files.

    It is checked again, because a maximum can be lower now than when the run started.
    """
    # LangGraph has the state there until the first step.
    values = {**(state or {}).get("__start__", {}), **(state or {})}
    return read_pipeline(values["pipeline"]) if "pipeline" in values else None


def as_saved(content: Mapping[str, Any]) -> Pipeline:
    """An old one, only to show it. It does not check it, because a rule can be new."""
    steps = tuple(Step(**{**step, "team": _members(step.get("team", ()))}) for step in content["steps"])
    return Pipeline(content["name"], content["description"], steps)


def read_pipeline(data: object) -> Pipeline:
    """The only function that says if a pipeline is valid, for the run, the CI and the pages."""
    fields = _mapping(data, _FIELDS, "the pipeline")
    name = _name(fields["name"], "name")
    description = fields["description"]
    if not isinstance(description, str) or not description.strip() or len(description) > _MAX_DESCRIPTION:
        raise AgentError(f"description: expected a text with up to {_MAX_DESCRIPTION} characters")
    if not isinstance(fields["steps"], list) or not fields["steps"]:
        raise AgentError("steps: expected a list of steps")
    if len(fields["steps"]) > MAX_PIPELINE_STEPS:
        raise Refused(f"steps: there are {len(fields['steps'])}, and the maximum is {MAX_PIPELINE_STEPS}")
    steps = tuple(_step(step, number) for number, step in enumerate(fields["steps"], 1))
    _check_order(steps)
    return Pipeline(name, description, steps)


def _step(data: object, number: int) -> Step:
    place = f"step {number}"
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise AgentError(f"{place}: expected a mapping with a type")
    if data["type"] not in _TYPES:
        raise AgentError(f"{place}: unknown type {data['type']!r}. The types are {', '.join(_TYPES)}")
    fields = _mapping(data, _TYPES[data["type"]], place)
    name = _name(fields["name"], f"{place}: name")
    if name in _FIXED or name.startswith(_FIXED_PREFIXES):
        raise Refused(f"{place}: {name!r} is a step of the platform, which cannot be changed")
    place = f"step {name!r}"
    if "agent" in fields and (not isinstance(fields["agent"], str) or not fields["agent"].strip()):
        raise AgentError(f"{place}: agent: expected the name of an agent")
    if "writes" in fields and fields["writes"] not in ("plan", "change"):
        raise AgentError(f"{place}: writes: expected plan or change")
    if "team" in fields:
        if fields["writes"] != "change":
            raise AgentError(f"{place}: writes: a team can only write a change")
        _check_team(fields, place, ())
        fields = {**fields, "team": _members(fields["team"])}
    if "max_rounds" in fields:
        # In Python, `true` is a number too.
        if type(fields["max_rounds"]) is not int:
            raise AgentError(f"{place}: max_rounds: expected an integer")
        most = _MAX_ROUNDS[fields["type"]]
        if not 1 <= fields["max_rounds"] <= most:
            raise Refused(f"{place}: max_rounds: must be between 1 and {most}")
    if "after_last" in fields and fields["after_last"] not in ("continue", "stop"):
        raise AgentError(f"{place}: after_last: expected continue or stop")
    if "rule" in fields:
        if not isinstance(fields["rule"], str) or fields["rule"] not in RULES:
            raise AgentError(f"{place}: unknown rule {fields['rule']!r}. The rules are {', '.join(RULES)}")
        if type(fields["value"]) is not int or not 1 <= fields["value"] <= MAX_VALUE:
            raise AgentError(f"{place}: value: expected an integer between 1 and {MAX_VALUE}")
    return Step(**fields)


def _check_team(fields: dict[str, Any], place: str, above: tuple[str, ...]) -> None:
    """`above` are the supervisors over this one, from the first."""
    supervisors = (*above, fields["agent"])
    if len(supervisors) > MAX_TEAM_DEPTH:
        raise Refused(
            f"{place}: team: there are more than {MAX_TEAM_DEPTH} supervisors, one inside the other"
        )
    team = fields["team"]
    if not isinstance(team, list) or not team:
        raise AgentError(f"{place}: team: expected a list of agents")
    if type(fields["max_calls"]) is not int:
        raise AgentError(f"{place}: max_calls: expected an integer")
    if not 1 <= fields["max_calls"] <= MAX_TEAM_CALLS:
        raise Refused(f"{place}: max_calls: must be between 1 and {MAX_TEAM_CALLS}")
    names = []
    for member in team:
        if isinstance(member, dict):
            member = _mapping(member, ("agent", "team", "max_calls"), f"{place}: team")
        # It becomes the name of a step.
        name = _name(member["agent"] if isinstance(member, dict) else member, f"{place}: team")
        if name == DONE:
            raise Refused(f"{place}: team: {DONE!r} is what a supervisor answers when the work is ready")
        if name in supervisors:
            raise Refused(f"{place}: team: {name!r} cannot be in its own team")
        if name in names:
            raise AgentError(f"{place}: team: {name!r} is repeated")
        names.append(name)
        if isinstance(member, dict):
            _check_team(member, f"{place}: {name}", supervisors)


def _members(team: Iterable[Any]) -> tuple[Member, ...]:
    """From the file: a name, or a supervisor with its own team."""
    return tuple(
        Member(one["agent"], _members(one["team"]), one["max_calls"])
        if isinstance(one, dict)
        else Member(one)
        for one in team
    )


def _saved_team(team: tuple[Member, ...]) -> list[Any]:
    return [
        {"agent": one.agent, "team": _saved_team(one.team), "max_calls": one.max_calls}
        if one.team
        else one.agent
        for one in team
    ]


def _names(team: tuple[Member, ...]) -> Iterator[str]:
    for member in team:
        yield member.agent
        yield from _names(member.team)


def _team_nodes(step: Step, name: str = "", team: tuple[Member, ...] | None = None) -> Iterator[Node]:
    """The steps below a supervisor. Each name has the path to it, and no name in a file has a slash."""
    caller = name or step.name
    for member in step.team if team is None else team:
        own = f"{caller}/{member.agent}"
        action: Action = "choose" if member.team else "code"
        yield Node(own, action, "model", step, member, caller)
        if member.team:
            yield from _team_nodes(step, own, member.team)


def _most_steps(supervisor: Step | Member) -> int:
    """Each call is who chooses, who works, and the guardrails. At the end, it can choose again."""
    if not supervisor.team:
        return 0
    return supervisor.max_calls * (2 + max(1, *(_most_steps(one) for one in supervisor.team))) + 1


def _check_order(steps: tuple[Step, ...]) -> None:
    names = [step.name for step in steps]
    if repeated := next((name for name in names if names.count(name) > 1), None):
        raise AgentError(f"step {repeated!r}: the name is repeated")
    kinds = [step.writes or step.type for step in steps]
    if "change" not in kinds:
        raise AgentError("steps: no step writes the change")
    first = kinds.index("change")
    if kinds[:first] not in ([], ["plan", "approval"]) or "plan" in kinds[first:]:
        raise AgentError("steps: before the change there can be only a plan, and its approval right after it")
    # What each gate looks at has to come before it, and it can only go back to who wrote that.
    for number, step in enumerate(steps):
        if step.writes:
            continue
        looks_at = "change" if number > first else "plan"
        if not any(one.name == step.back_to and one.writes == looks_at for one in steps[:number]):
            raise AgentError(
                f"step {step.name!r}: back_to: expected an earlier step that writes the {looks_at}, "
                f"and not {step.back_to!r}"
            )
    last = len(kinds) - 1 - kinds[::-1].index("change")
    if "review" not in kinds[last:]:
        raise Refused("steps: expected a review after the last step that writes the change")


def _name(value: object, place: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or len(value) > _MAX_NAME:
        raise AgentError(
            f"{place}: expected up to {_MAX_NAME} lowercase letters, digits and dashes, and not {value!r}"
        )
    return value


def _mapping(data: object, expected: tuple[str, ...], place: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AgentError(f"{place}: expected a mapping")
    for key in data:
        if key not in expected:
            raise AgentError(f"{place}: {key!r}: unknown field")
    if missing := next((key for key in expected if key not in data), None):
        raise AgentError(f"{place}: {missing}: required field is missing")
    return data


class _UniqueKeys(yaml.SafeLoader):
    """YAML accepts the same key twice, and uses the last one without saying it."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key, _ in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value in seen:
                raise AgentError(f"line {key.start_mark.line + 1}: {key.value!r} is there twice")
            seen.add(key.value if isinstance(key, yaml.ScalarNode) else id(key))
        return super().construct_mapping(node, deep)


# The steps of the runs from before the files. Their names are still in the records.
BEFORE_THE_FILES = Pipeline(
    "",
    "",
    (
        Step("plan", "agent", "planner", "plan"),
        Step("approve", "approval", back_to="plan", max_rounds=MAX_APPROVALS),
        Step("code", "agent", "coder", "change"),
        Step("review", "review", "reviewer", "", "code", MAX_REVIEWS, "continue"),
    ),
)
