"""The options of the flow and of the harness, from a file that a person can change.

They only choose between what the code already allows. The order of the steps, the checks and the
publishing are not here, and no option can pass a maximum of `guardrails.py`.
"""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from importlib.metadata import version as version_of
from pathlib import Path
from typing import Any

import yaml

from . import guardrails
from .definitions import MAX_LIMITS
from .errors import AgentError, Refused
from .runtime import Agent, Harness

_AGENTS = ("coder", "reviewer", "planner")
_PROBLEM = "{problem}"
_MAX_REJECTION = 1000


@dataclass(frozen=True)
class Flow:
    # The names of the definitions.
    coder: str = "coder"
    reviewer: str = "reviewer"
    planner: str = "planner"
    plan_first: bool = False
    max_reviews: int = guardrails.MAX_REVIEWS
    harness: Harness = field(default_factory=Harness)

    def saved(self) -> dict[str, Any]:
        """For the state of the run, which has only plain data."""
        return asdict(self)


def load_flow(path: Path) -> Flow:
    """Without the file, or without an option in it, the default is used."""
    if not path.exists():
        return Flow()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise AgentError(f"{path}: cannot read the options of the flow: {error}") from error
    try:
        return _read({} if data is None else data)
    except AgentError as error:
        raise type(error)(f"{path}: {error}") from error


def flow_of(saved: Mapping[str, Any] | None) -> Flow:
    """The options that a run started with, also after the file changed. An older run has none."""
    return _read(saved or {})


def configuration(flow: Flow, used: Mapping[str, Agent]) -> dict[str, Any]:
    """All that decides how a run works, apart from the issue and the code. `used` is by role.

    The maximums are here because a limit that a definition does not have is one of them.
    """
    return {
        "platform": version_of("platform-agent"),
        "flow": flow.saved(),
        "agents": {role: {"name": agent.name, "version": agent.version} for role, agent in used.items()},
        "maximums": {
            **MAX_LIMITS,
            "max_run_cost": guardrails.MAX_RUN_COST,
            "max_run_model_calls": guardrails.MAX_RUN_MODEL_CALLS,
            "max_run_seconds": guardrails.MAX_RUN_SECONDS,
        },
    }


def hash_of(content: Mapping[str, Any]) -> str:
    """The same configuration always has the same one."""
    return sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:12]


def _read(data: object) -> Flow:
    values = _mapping(data, Flow, "")
    for name in _AGENTS:
        if name in values and (not isinstance(values[name], str) or not values[name].strip()):
            raise AgentError(f"{name}: expected the name of an agent")
    if "plan_first" in values and not isinstance(values["plan_first"], bool):
        raise AgentError("plan_first: expected true or false")
    _check_number(values, "max_reviews", 1, guardrails.MAX_REVIEWS)
    harness = _mapping(values.get("harness", {}), Harness, "harness.")
    _check_number(harness, "call_retries", 0, guardrails.MAX_CALL_RETRIES, "harness.")
    if "rejection" in harness:
        _check_rejection(harness["rejection"])
    return Flow(**{**values, "harness": Harness(**harness)})


def _mapping(data: object, kind: type, prefix: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AgentError(f"{prefix.rstrip('.') or 'the file'}: expected a mapping of options")
    for key in data:
        if key not in kind.__dataclass_fields__:
            raise AgentError(f"{prefix}{key}: unknown option")
    return data


def _check_number(values: Mapping[str, Any], name: str, least: int, most: int, prefix: str = "") -> None:
    if name not in values:
        return
    # In Python, `true` is a number too.
    if type(values[name]) is not int:
        raise AgentError(f"{prefix}{name}: expected an integer")
    if not least <= values[name] <= most:
        raise Refused(f"{prefix}{name}: must be between {least} and {most}")


def _check_rejection(text: object) -> None:
    if not isinstance(text, str) or text.count(_PROBLEM) != 1:
        raise AgentError(f"harness.rejection: expected a text with {_PROBLEM} once")
    if len(text) > _MAX_REJECTION:
        raise AgentError(f"harness.rejection: expected up to {_MAX_REJECTION} characters")
