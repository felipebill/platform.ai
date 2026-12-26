"""Read agent definitions without calling the gateway."""

from pathlib import Path

import pytest
import yaml
from platform_agent import guardrails
from platform_agent.definitions import load_agent, load_named_agent
from platform_agent.errors import AgentError
from platform_agent.guardrails import MAX_COST, MAX_MODEL_CALLS
from platform_agent.runtime import Agent

PROMPT = "# Coder\n\nRead the issue before making changes.\n"
DEFINITION = {
    "name": "coder",
    "description": "Implements an issue",
    "model": "default",
    "prompt": "coder.md",
    "tools": ["get_file_contents", "get_repository_tree"],
    "limits": {"max_model_calls": MAX_MODEL_CALLS},
}


@pytest.fixture
def definition(tmp_path):
    (tmp_path / "coder.md").write_text(PROMPT, encoding="utf-8")
    return tmp_path / "coder.yaml"


def write_definition(path, data):
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_loads_definition_and_prompt(definition):
    write_definition(definition, DEFINITION)
    assert load_agent(definition) == Agent(
        name="coder",
        description="Implements an issue",
        model="default",
        prompt=PROMPT,
        tools=("get_file_contents", "get_repository_tree"),
        limits={"max_model_calls": MAX_MODEL_CALLS},
    )


def test_selects_a_definition_by_filename(definition):
    write_definition(definition, DEFINITION)
    assert load_named_agent(definition.parent, "coder") == load_agent(definition)


@pytest.mark.parametrize("name", ["reviewer", "planner"])
def test_the_other_agents_have_only_read_tools_and_lower_limits(name):
    definitions = Path(__file__).resolve().parents[1] / "definitions"
    agent = load_named_agent(definitions, name)
    coder = load_named_agent(definitions, "coder")

    assert agent.name == name
    assert agent.tools == ("get_repository_tree", "get_file_contents")
    assert agent.limits["max_changes"] == 0
    for limit_name, limit in agent.limits.items():
        assert limit < coder.limits.get(limit_name, getattr(guardrails, limit_name.upper()))


def test_unknown_agent_lists_the_available_definitions(definition):
    write_definition(definition, DEFINITION)
    write_definition(definition.with_name("another.yaml"), {**DEFINITION, "name": "another"})
    with pytest.raises(AgentError, match="unknown agent 'missing'; available agents: another, coder"):
        load_named_agent(definition.parent, "missing")


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_rejects_blank_prompt_and_names_the_file(definition, text):
    write_definition(definition, DEFINITION)
    definition.with_name("coder.md").write_text(text, encoding="utf-8")
    with pytest.raises(AgentError, match=r"prompt: 'coder\.md' is empty"):
        load_agent(definition)


def test_a_definition_can_lower_limits(definition):
    limits = {"max_model_calls": MAX_MODEL_CALLS - 1, "max_cost": MAX_COST / 2}
    write_definition(definition, {**DEFINITION, "limits": limits})
    assert load_agent(definition).limits == limits


@pytest.mark.parametrize("field", DEFINITION)
def test_missing_field_names_the_file_and_field(definition, field):
    data = dict(DEFINITION)
    del data[field]
    write_definition(definition, data)
    with pytest.raises(AgentError, match=rf"coder\.yaml: {field}: required field is missing"):
        load_agent(definition)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"extra": "value"}, "'extra': unknown field"),
        ({"name": " "}, "name: expected non-empty text"),
        ({"tools": "get_file_contents"}, "tools: expected a list"),
        ({"tools": ["push_files"]}, "tools: .*push_files"),
        ({"prompt": "missing.md"}, "prompt: .*missing.md"),
        ({"prompt": "../coder.md"}, "prompt: .*next to the definition"),
        ({"prompt": "coder.txt"}, "prompt: expected a Markdown file"),
        ({"limits": []}, "limits: expected a mapping"),
        ({"limits": {"unknown": 1}}, "limits: 'unknown': unknown field"),
        ({"limits": {"max_model_calls": True}}, r"limits\.max_model_calls: expected an integer"),
        ({"limits": {"max_model_calls": MAX_MODEL_CALLS + 1}}, r"limits\.max_model_calls: must be between"),
        ({"limits": {"max_cost": MAX_COST + 0.01}}, r"limits\.max_cost: must be between"),
        ({"limits": {"max_cost": float("nan")}}, r"limits\.max_cost: must be between"),
    ],
)
def test_invalid_definition_names_the_file_and_field(definition, changes, message):
    write_definition(definition, {**DEFINITION, **changes})
    with pytest.raises(AgentError, match=rf"coder\.yaml: {message}"):
        load_agent(definition)


def test_refuses_malformed_yaml(definition):
    definition.write_text("name: [coder", encoding="utf-8")
    with pytest.raises(AgentError, match=r"coder\.yaml: cannot read YAML definition"):
        load_agent(definition)
