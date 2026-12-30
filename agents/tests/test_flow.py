"""The options of the flow: how the file is read, and what each one changes in a run."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import yaml
from platform_agent import cli
from platform_agent.errors import AgentError, Refused
from platform_agent.flow import Flow, configuration, flow_of, hash_of, load_flow
from platform_agent.guardrails import MAX_CALL_RETRIES, MAX_REVIEWS
from platform_agent.runtime import Agent, Harness
from platform_agent.spending import AgentUse
from test_review import REJECTED
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture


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
        ({"coder": ""}, "coder: expected the name"),
        ({"reviewer": None}, "reviewer: expected the name"),
        ({"plan_first": "no"}, "plan_first: expected true or false"),
        ({"max_reviews": MAX_REVIEWS + 1}, "max_reviews: must be between 1 and 3"),
        ({"max_reviews": 0}, "max_reviews: must be between 1 and 3"),
        ({"max_reviews": True}, "max_reviews: expected an integer"),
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
    (tmp_path / "flow.yaml").write_text("max_reviews: 99")
    with pytest.raises(Refused):
        load_flow(tmp_path / "flow.yaml")


def test_a_run_from_before_the_file_has_the_defaults():
    assert flow_of(None) == Flow()
    flow = Flow(max_reviews=1, harness=Harness(rejection="No: {problem}"))
    assert flow_of(json.loads(json.dumps(flow.saved()))) == flow


def test_the_hash_changes_with_anything_that_was_used():
    agents = {"coder": Agent("coder", "Write.", ())}
    changes = [
        (Flow(), agents),
        (Flow(max_reviews=2), agents),
        (Flow(harness=Harness(call_retries=1)), agents),
        (Flow(), {"coder": Agent("coder", "Write well.", ())}),
        (Flow(), {**agents, "planner": Agent("planner", "Plan.", ())}),
    ]
    hashes = [hash_of(configuration(*change)) for change in changes]
    assert len(set(hashes)) == len(changes)
    assert hash_of(configuration(Flow(), dict(agents))) == hashes[0]


def test_a_run_records_its_options_and_agents(gateway, options):  # noqa: F811
    cli.main()
    content = saved(gateway)
    assert content["flow"] == Flow().saved()
    assert set(content["agents"]) == {"coder", "reviewer"}
    assert content["maximums"]["max_run_seconds"] == 1800


def test_the_command_shows_the_configuration(gateway, options, monkeypatch, capsys):  # noqa: F811
    cli.main()
    [(run_id, hash_, content)] = gateway.history.configurations
    calls = SimpleNamespace(
        uses=lambda run: [AgentUse("coder", "v", "p", "m", 1, 0.1, None)], version=lambda of: None
    )
    monkeypatch.setattr(cli, "open_model_calls", lambda url: nullcontext(calls))
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", run_id])
    cli.main()
    assert f"{hash_}  the whole configuration" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", hash_])
    cli.main()
    assert json.loads(capsys.readouterr().out.partition("\n\n")[2]) == content


def test_the_number_of_reviews(gateway, options, capsys):  # noqa: F811
    options(max_reviews=1)
    gateway.review_answers = [REJECTED]
    cli.main()
    assert len(gateway.review_requests) == 1
    assert "Review 1 of up to 1" in capsys.readouterr().out
    # The change is published with what is open.
    assert "create_pull_request" in gateway.writes
    assert saved(gateway)["flow"]["max_reviews"] == 1


def test_who_writes_and_who_reviews(gateway, options):  # noqa: F811
    options(coder="docs-writer", reviewer="planner")
    cli.main()
    assert {role: agent["name"] for role, agent in saved(gateway)["agents"].items()} == {
        "coder": "docs-writer",
        "reviewer": "planner",
    }


def test_the_command_wins_for_one_run(gateway, options, monkeypatch):  # noqa: F811
    options(coder="docs-writer", plan_first=True)
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--agent", "coder", "--no-plan"])
    cli.main()
    flow = saved(gateway)["flow"]
    assert (flow["coder"], flow["plan_first"]) == ("coder", False)
    assert gateway.plan_requests == []


def test_an_agent_that_does_not_exist_stops_before_the_run(gateway, options):  # noqa: F811
    options(reviewer="nobody")
    with pytest.raises(SystemExit, match="unknown agent 'nobody'"):
        cli.main()
    assert gateway.prompts == gateway.writes == []


def test_the_text_of_a_rejection(gateway, options):  # noqa: F811
    options(harness={"rejection": "Wrong {here}: {problem} Try again."})
    gateway.answers = [read("README.md"), {"files": "README.md"}, PROPOSAL]
    cli.main()
    assert gateway.prompts[-1] == "Wrong {here}: wrong format Try again."


def test_a_run_goes_on_with_the_options_that_it_had(gateway, options, monkeypatch):  # noqa: F811
    options(max_reviews=1)
    gateway.review_answers = [REJECTED]
    gateway.failing_tool = "create_branch"
    with pytest.raises(SystemExit):
        cli.main()
    gateway.failing_tool = None
    options(max_reviews=3, harness={"call_retries": 0})
    run_id = gateway.history.configurations[0][0]
    monkeypatch.setattr("sys.argv", ["platform-agent", "continue", run_id])
    cli.main()
    first, second = gateway.history.configurations
    assert first == second
