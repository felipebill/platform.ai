"""Stop a run in each step and continue it.

The tests with Postgres need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import os
import re
import uuid

import psycopg
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from platform_agent import cli
from platform_agent.answers import open_answers
from platform_agent.cancellations import open_cancellations
from platform_agent.conversation import open_conversations
from platform_agent.errors import AgentError
from platform_agent.graph import open_checkpoints
from platform_agent.history import open_history
from platform_agent.run_attempts import open_run_attempts
from platform_agent.runtime import Usage
from platform_agent.spending import open_model_calls
from platform_agent.writes import open_writes
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
KEY = "sk-virtual-coder"
TOKEN = "ghs_test"


# The real one when there is a database, as in the CI. Both would check the same behavior twice.
@pytest.fixture(params=["postgres" if DATABASE_URL else "memory"])
def saved(request, gateway, monkeypatch):  # noqa: F811
    """The run of the fake gateway, saved in a database. Returns all that was saved."""
    if request.param == "memory":
        return lambda: repr(
            [gateway.checkpoints.storage, gateway.checkpoints.writes, gateway.checkpoints.blobs]
        )
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.setattr(cli, "open_checkpoints", open_checkpoints)
    monkeypatch.setattr(cli, "open_model_calls", open_model_calls)
    monkeypatch.setattr(cli, "open_conversations", open_conversations)
    monkeypatch.setattr(cli, "open_cancellations", open_cancellations)
    monkeypatch.setattr(cli, "open_answers", open_answers)
    monkeypatch.setattr(cli, "open_run_attempts", open_run_attempts)
    monkeypatch.setattr(cli, "open_history", open_history)
    monkeypatch.setattr(cli, "open_writes", open_writes)

    def everything():
        with psycopg.connect(DATABASE_URL) as connection:
            tables = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
            rows = [connection.execute(f"SELECT * FROM {table}").fetchall() for table in tables]  # noqa: S608
        return repr(rows)

    return everything


def stop(capsys, message):
    """Run until the error, and return the id of the run."""
    with pytest.raises(SystemExit, match=message):
        cli.main()
    return re.search(r"^Run (12-[0-9a-f]{8})\.", capsys.readouterr().out, re.MULTILINE)[1]


def continue_run(monkeypatch, run_id):
    monkeypatch.setattr("sys.argv", ["platform-agent", "continue", run_id])
    cli.main()


def test_a_failure_to_publish_does_not_call_the_model_again(gateway, saved, capsys, monkeypatch):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    calls = len(gateway.prompts)

    gateway.failing_tool = None
    continue_run(monkeypatch, run_id)
    assert "from the step 'publish'" in capsys.readouterr().out
    assert len(gateway.prompts) == calls
    assert len(gateway.pulls) == 1

    # The run is finished, so nothing happens again.
    continue_run(monkeypatch, run_id)
    assert "already finished" in capsys.readouterr().out
    assert len(gateway.pulls) == 1


def test_a_stopped_agent_starts_again_from_its_beginning(gateway, saved, capsys, monkeypatch):  # noqa: F811
    gateway.answers = [read("README.md"), {"tools": [("no_such_tool", {})] * 41}]
    run_id = stop(capsys, "limit of 40 calls to tools")

    gateway.answers = [read("README.md"), PROPOSAL]
    continue_run(monkeypatch, run_id)
    assert "from the step 'code'" in capsys.readouterr().out
    # The conversation of the first try is not there.
    assert len(gateway.requests[2]["messages"]) == 2
    assert len(gateway.pulls) == 1


def test_a_dry_run_is_still_dry_when_it_continues(gateway, saved, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    gateway.answers = [read("README.md")] * 20
    run_id = stop(capsys, "limit of 20 calls to the model")

    gateway.answers = [read("README.md"), PROPOSAL]
    continue_run(monkeypatch, run_id)
    assert gateway.writes == []


def test_the_issue_is_checked_again_after_a_long_time(gateway, saved, capsys, monkeypatch):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    gateway.failing_tool = None
    gateway.issue["labels"] = []
    with pytest.raises(SystemExit, match="does not have the label 'agent'"):
        continue_run(monkeypatch, run_id)
    assert gateway.pulls == []


def test_no_token_or_key_is_saved(gateway, saved, capsys):  # noqa: F811
    gateway.failing_tool = "create_pull_request"
    run_id = stop(capsys, "GitHub is down")
    everything = saved()
    # The run and its error are there.
    assert run_id in everything
    assert "GitHub is down" in everything
    assert KEY not in everything
    assert TOKEN not in everything


def test_only_the_steps_are_saved_and_not_the_conversation(gateway, saved, capsys):  # noqa: F811
    cli.main()
    assert "You are the coding agent" not in saved()
    assert "tool_calls=" not in saved()
    if isinstance(gateway.checkpoints, InMemorySaver) and gateway.checkpoints.storage:
        assert {name for run in gateway.checkpoints.storage.values() for name in run} == {""}


def test_an_unknown_run_is_explained(gateway, saved, monkeypatch):  # noqa: F811
    with pytest.raises(SystemExit, match="there is no saved run 12-nothing"):
        continue_run(monkeypatch, "12-nothing")


def test_a_database_that_is_not_running_stops_before_the_model():
    with pytest.raises(AgentError, match="cannot save the run in the database"):  # noqa: SIM117
        with open_checkpoints("postgresql://nobody@127.0.0.1:1/nothing"):
            pytest.fail("the run started")


@pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
def test_a_python_object_does_not_come_back_from_the_database():
    """Another program could write there, so nothing is imported from what it says."""
    config = {"configurable": {"thread_id": uuid.uuid4().hex, "checkpoint_ns": ""}}
    with open_checkpoints(DATABASE_URL) as checkpoints:
        checkpoint = {"v": 1, "id": "1", "ts": "", "channel_values": {"x": [Usage("m")]}}
        checkpoint |= {"channel_versions": {"x": "1"}, "versions_seen": {}}
        checkpoints.put(config, checkpoint, {}, {"x": "1"})
        assert not isinstance(checkpoints.get_tuple(config).checkpoint["channel_values"]["x"][0], Usage)


@pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
def test_the_user_of_the_agents_cannot_open_another_database():
    """The one of LiteLLM is there, with its keys and spend."""
    query = "SELECT datname FROM pg_database WHERE datallowconn AND datname <> current_database()"
    with psycopg.connect(DATABASE_URL) as connection:
        others = [name for (name,) in connection.execute(query)]
    assert len(others) >= 2
    for name in others:
        with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
            psycopg.connect(DATABASE_URL, dbname=name)


def test_a_run_of_another_version_is_explained(gateway, capsys, monkeypatch):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    saved_state = cli.saved_state
    monkeypatch.setattr(
        cli, "saved_state", lambda *args: {k: v for k, v in saved_state(*args).items() if k != "version"}
    )
    with pytest.raises(SystemExit, match="is from another version"):
        continue_run(monkeypatch, run_id)
