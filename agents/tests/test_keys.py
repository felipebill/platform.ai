"""Each agent reaches the gateway with its own key, and none of them has the one that writes."""

import pytest
from platform_agent import cli
from platform_agent.errors import AgentError
from platform_agent.keys import all_keys, find_key, key_variable
from test_run import WRITES, gateway  # noqa: F401 - a fixture


def used_by(gateway, wanted):  # noqa: F811
    return {key.removeprefix("Bearer ") for key, body in gateway.keys_seen if wanted(body)}


def tool(body):
    return body.get("params", {}).get("name", "") if body.get("method") == "tools/call" else ""


def test_each_call_has_the_key_of_who_makes_it(gateway):  # noqa: F811
    cli.main()
    agents = {"sk-virtual-coder", "sk-virtual-reviewer"}
    assert used_by(gateway, lambda body: "messages" in body) == agents
    # The file that the model asked for, and what our own code writes.
    assert "sk-virtual-coder" in used_by(gateway, lambda body: tool(body) == "github-get_file_contents")
    assert used_by(gateway, lambda body: tool(body) in WRITES) == {"sk-virtual-platform"}


def test_an_agent_reads_with_a_token_that_cannot_write(gateway):  # noqa: F811
    cli.main()
    assert "Bearer ghs_read" in gateway.headers_seen


@pytest.mark.parametrize("name", ["CODER", "REVIEWER", "PLATFORM"])
def test_a_missing_key_stops_the_run_before_the_first_call(gateway, monkeypatch, name):  # noqa: F811
    monkeypatch.delenv(f"LITELLM_KEY_{name}")
    with pytest.raises(SystemExit, match=f"LITELLM_KEY_{name} is not set in agents/.env.*create_key.py"):
        cli.main()
    assert gateway.requests == gateway.review_requests == gateway.writes == []


def test_the_key_of_the_planner_is_only_for_a_plan(gateway, monkeypatch):  # noqa: F811
    monkeypatch.delenv("LITELLM_KEY_PLANNER")
    cli.main()
    assert len(gateway.pulls) == 1
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    with pytest.raises(SystemExit, match="LITELLM_KEY_PLANNER is not set"):
        cli.main()


def test_the_name_of_the_setting():
    assert key_variable("docs-writer") == "LITELLM_KEY_DOCS_WRITER"
    env = {"LITELLM_KEY_CODER": "a", "LITELLM_KEY_PLATFORM": "", "OTHER": "b"}
    assert find_key(env, "coder") == "a"
    assert all_keys(env) == ("a",)
    with pytest.raises(AgentError):
        find_key(env, "platform")
