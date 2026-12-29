"""Load the YAML agent format from ADR 0003."""

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import yaml

from . import guardrails
from .errors import AgentError, Refused
from .runtime import Agent

_TEXT_FIELDS = ("name", "description", "model", "prompt")
_FIELDS = (*_TEXT_FIELDS, "tools", "limits")
_MAX_LIMITS = {
    "max_attempts": guardrails.MAX_ATTEMPTS,
    "max_model_calls": guardrails.MAX_MODEL_CALLS,
    "max_tool_calls": guardrails.MAX_TOOL_CALLS,
    "max_cost": guardrails.MAX_COST,
    "max_output_tokens": guardrails.MAX_OUTPUT_TOKENS,
    "max_changes": guardrails.MAX_CHANGES,
    "max_file_bytes": guardrails.MAX_FILE_BYTES,
    "max_total_bytes": guardrails.MAX_TOTAL_BYTES,
    "max_read_bytes": guardrails.MAX_READ_BYTES,
}


@dataclass(frozen=True)
class Limit:
    name: str
    value: float
    # False when the definition says nothing, so it is the maximum of the guardrails.
    is_own: bool


@dataclass(frozen=True)
class Definition:
    description: str
    model: str
    version: str
    prompt: str
    tools: list[str]
    # All of them, also the ones that the file does not have.
    limits: list[Limit]


@dataclass(frozen=True)
class DefinitionFile:
    # Without its extension, which is the name for `--agent`.
    name: str
    # Empty when the file is not valid, and then `problem` says why.
    definition: Definition | None
    problem: str


def read_definitions(folder: Path) -> list[DefinitionFile]:
    """All the files, by name. One that is not valid does not hide the others."""
    return [_read(path) for path in sorted(folder.glob("*.yaml")) if path.is_file()]


def _read(path: Path) -> DefinitionFile:
    try:
        agent = load_agent(path)
    except AgentError as error:
        # The page already says which file it is.
        return DefinitionFile(path.stem, None, str(error).removeprefix(f"{path}: "))
    limits = [
        Limit(name, agent.limits.get(name, maximum), name in agent.limits)
        for name, maximum in _MAX_LIMITS.items()
    ]
    definition = Definition(
        agent.description, agent.model, agent.version, agent.prompt, list(agent.tools), limits
    )
    return DefinitionFile(path.stem, definition, "")


def load_named_agent(folder: Path, name: str) -> Agent:
    definitions = {path.stem: path for path in folder.glob("*.yaml") if path.is_file()}
    if name not in definitions:
        available = ", ".join(sorted(definitions)) or "none"
        raise AgentError(f"unknown agent {name!r}; available agents: {available}")
    return load_agent(definitions[name])


def load_agent(path: str | Path) -> Agent:
    """Read a definition and its prompt, keeping only the specified limit overrides."""
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        # A ValueError is a text that is not UTF-8, or a date that does not exist.
        raise AgentError(f"{path}: cannot read YAML definition: {error}") from error
    if not isinstance(data, dict):
        raise AgentError(f"{path}: expected a mapping of definition fields")
    for key in data:
        if key not in _FIELDS:
            raise AgentError(f"{path}: {key!r}: unknown field")
    for key in _FIELDS:
        if key not in data:
            raise AgentError(f"{path}: {key}: required field is missing")
    for key in _TEXT_FIELDS:
        if not isinstance(data[key], str) or not data[key].strip():
            raise AgentError(f"{path}: {key}: expected non-empty text")

    tools = data["tools"]
    if not isinstance(tools, list) or not all(isinstance(name, str) for name in tools):
        raise AgentError(f"{path}: tools: expected a list of tool names")
    try:
        guardrails.check_tools(tools)
    except Refused as error:
        raise Refused(f"{path}: tools: {error}") from error

    limits = data["limits"]
    if not isinstance(limits, dict):
        raise AgentError(f"{path}: limits: expected a mapping of limit names to numbers")
    for key, value in limits.items():
        if key not in _MAX_LIMITS:
            raise AgentError(f"{path}: limits: {key!r}: unknown field")
        maximum = _MAX_LIMITS[key]
        types = (int, float) if key == "max_cost" else (int,)
        if type(value) not in types:
            expected = "a number" if key == "max_cost" else "an integer"
            raise AgentError(f"{path}: limits.{key}: expected {expected}")
        if not 0 <= value <= maximum:
            raise Refused(f"{path}: limits.{key}: must be between 0 and {maximum}")

    return Agent(
        name=data["name"],
        description=data["description"],
        model=data["model"],
        prompt=_read_prompt(path, data["prompt"]),
        tools=tuple(tools),
        limits=MappingProxyType(limits),
    )


def _read_prompt(definition: Path, name: str) -> str:
    prompt = Path(name)
    if (
        prompt.name != name
        or not name.isprintable()
        or any(character in name for character in "\\:")
        or prompt.suffix.lower() != ".md"
    ):
        raise AgentError(f"{definition}: prompt: expected a Markdown file next to the definition")
    try:
        folder = definition.parent.resolve()
        prompt = (folder / name).resolve()
        if prompt.parent != folder:
            raise AgentError(f"{definition}: prompt: expected a Markdown file next to the definition")
        if not prompt.is_file():
            raise AgentError(f"{definition}: prompt: {name!r} is missing or is not a file")
        text = prompt.read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError) as error:
        raise AgentError(f"{definition}: prompt: cannot read {name!r}: {error}") from error
    if not text.strip():
        raise AgentError(f"{definition}: prompt: {name!r} is empty")
    return text
