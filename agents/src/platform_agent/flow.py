"""The options of every run, from a file that a person can change.

They only choose between what the code already allows, and no option can pass a maximum of
`guardrails.py`. The steps and who does them are in another file (`pipeline.py`).
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from importlib.metadata import version as version_of
from pathlib import Path
from typing import Any

import yaml

from . import guardrails
from .definitions import MAX_LIMITS
from .errors import AgentError, Refused
from .pipeline import Pipeline
from .runtime import Agent, Harness

# Where the options that were here are now.
_MOVED = {
    **dict.fromkeys(("coder", "reviewer", "planner"), "it is the agent of a step, in agents/pipelines/"),
    "max_reviews": "it is the max_rounds of a review, in agents/pipelines/",
    "plan_first": "use the pipeline with-plan",
}
_PROBLEM = "{problem}"
_MAX_REJECTION = 1000


@dataclass(frozen=True)
class Flow:
    # The name of a file in `pipelines/`.
    pipeline: str = "simple"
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


def configuration(flow: Flow, pipeline: Pipeline, agents: Iterable[Agent]) -> dict[str, Any]:
    """All that decides how a run works, apart from the issue and the code.

    The maximums are here because a limit that a definition does not have is one of them.
    """
    return {
        "platform": version_of("platform-agent"),
        "flow": flow.saved(),
        "pipeline": {"version": pipeline.version, **pipeline.saved()},
        "agents": {agent.name: agent.version for agent in agents},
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
    for name, place in _MOVED.items():
        if isinstance(data, dict) and name in data:
            raise AgentError(f"{name}: this option moved: {place}")
    values = _mapping(data, Flow, "")
    if "pipeline" in values and (not isinstance(values["pipeline"], str) or not values["pipeline"].strip()):
        raise AgentError("pipeline: expected the name of a file in agents/pipelines/")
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
