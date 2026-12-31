"""The options of the flow: how the file is read, and what each one changes in a run."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import yaml
from platform_agent import cli
from platform_agent.errors import AgentError, Refused
from platform_agent.flow import Flow, configuration, flow_of, hash_of, load_flow
from platform_agent.guardrails import MAX_CALL_RETRIES
from platform_agent.pipeline import load_pipeline
from platform_agent.runtime import Agent, Harness
from platform_agent.spending import AgentUse
from test_run import PROPOSAL, SIMPLE, gateway, read, use  # noqa: F401 - a fixture


@pytest.fixture
def options(tmp_path, monkeypatch):
    path = tmp_path / "flow.yaml"
    monkeypatch.setattr(cli, "FLOW_FILE", path)
    return lambda **values: path.write_text(yaml.safe_dump(values), encoding="utf-8")


def saved(gateway):  # noqa: F811
    [(run_id, hash_, content)] = gateway.history.configurations
    assert run_id.startswith("12-")
    assert hash_of(content) == hash_
    return content


def test_the_file_of_the_repository_has_the_defaults(tmp_path):
    assert load_flow(cli.FLOW_FILE) == load_flow(tmp_path / "missing.yaml") == Flow()
    options = yaml.safe_load(cli.FLOW_FILE.read_text(encoding="utf-8"))
    # A new option has to be there too, because the file is how a person finds it.
    assert options == Flow().saved()


def test_an_empty_file_is_valid(tmp_path):
    (tmp_path / "flow.yaml").write_text("# Nothing\n")
    assert load_flow(tmp_path / "flow.yaml") == Flow()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([], "the file: expected a mapping"),
        ({"publish": False}, "publish: unknown option"),
        ({"check": False}, "check: unknown option"),
        ({"max_run_cost": 10}, "max_run_cost: unknown option"),
        ({"pipeline": ""}, "pipeline: expected the name"),
        ({"pipeline": ["simple"]}, "pipeline: expected the name"),
        ({"coder": "coder"}, "coder: this option moved: .* agents/pipelines/"),
        ({"max_reviews": 2}, "max_reviews: this option moved"),
        ({"plan_first": True}, "plan_first: this option moved: use the pipeline with-plan"),
        ({"harness": 3}, "harness: expected a mapping"),
        ({"harness": {"tools": []}}, r"harness\.tools: unknown option"),
        (
            {"harness": {"call_retries": MAX_CALL_RETRIES + 1}},
            r"harness\.call_retries: must be between 0 and 3",
        ),
        ({"harness": {"rejection": "Again."}}, r"harness\.rejection: expected a text with \{problem\} once"),
        ({"harness": {"rejection": "{problem}" + "x" * 1000}}, "up to 1000 characters"),
    ],
)
def test_an_option_that_is_not_valid_names_the_file(tmp_path, options, message):
    path = tmp_path / "flow.yaml"
    path.write_text(yaml.safe_dump(options), encoding="utf-8")
    with pytest.raises(AgentError, match=rf"flow\.yaml: {message}|flow\.yaml: .*{message}"):
        load_flow(path)


def test_a_maximum_is_a_refusal(tmp_path):
    (tmp_path / "flow.yaml").write_text("harness: {call_retries: 99}")
    with pytest.raises(Refused):
        load_flow(tmp_path / "flow.yaml")


def test_a_run_from_before_the_file_has_the_defaults():
    assert flow_of(None) == Flow()
    flow = Flow("with-plan", harness=Harness(rejection="No: {problem}"))
    assert flow_of(json.loads(json.dumps(flow.saved()))) == flow


def test_the_hash_changes_with_anything_that_was_used():
    agents = [Agent("coder", "Write.", ())]
    changes = [
        (Flow(), SIMPLE, agents),
        (Flow(harness=Harness(call_retries=1)), SIMPLE, agents),
        (Flow(), load_pipeline(cli.PIPELINES_DIR, "with-plan"), agents),
        (Flow(), SIMPLE.with_author("docs-writer"), agents),
        (Flow(), SIMPLE, [Agent("coder", "Write well.", ())]),
    ]
    hashes = [hash_of(configuration(*change)) for change in changes]
    assert len(set(hashes)) == len(changes)
    assert hash_of(configuration(Flow(), SIMPLE, list(agents))) == hashes[0]


def test_a_run_records_its_options_and_agents(gateway, options):  # noqa: F811
    cli.main()
    content = saved(gateway)
    assert content["flow"] == Flow().saved()
    assert content["pipeline"] == {"version": SIMPLE.version, **SIMPLE.saved()}
    assert set(content["agents"]) == {"coder", "reviewer"}
    assert content["maximums"]["max_run_seconds"] == 1800


def test_the_command_shows_the_configuration(gateway, options, monkeypatch, capsys):  # noqa: F811
    cli.main()
    [(run_id, hash_, content)] = gateway.history.configurations
    calls = SimpleNamespace(
        uses=lambda run: [AgentUse("coder", "v", "p", "m", 1, 0.1, None)], version=lambda of: None
    )
    use(monkeypatch, "open_model_calls", lambda url: nullcontext(calls))
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", run_id])
    cli.main()
    assert f"{hash_}  the whole configuration" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", hash_])
    cli.main()
    assert json.loads(capsys.readouterr().out.partition("\n\n")[2]) == content


def test_the_text_of_a_rejection(gateway, options):  # noqa: F811
    options(harness={"rejection": "Wrong {here}: {problem} Try again."})
    gateway.answers = [read("README.md"), {"files": "README.md"}, PROPOSAL]
    cli.main()
    assert gateway.prompts[-1] == "Wrong {here}: wrong format Try again."


def test_a_run_goes_on_with_the_options_that_it_had(gateway, options, monkeypatch):  # noqa: F811
    options(harness={"rejection": "No: {problem}"})
    gateway.failing_tool = "create_branch"
    with pytest.raises(SystemExit):
        cli.main()
    gateway.failing_tool = None
    options(harness={"call_retries": 0})
    run_id = gateway.history.configurations[0][0]
    monkeypatch.setattr("sys.argv", ["platform-agent", "continue", run_id])
    cli.main()
    first, second = gateway.history.configurations
    assert first == second
