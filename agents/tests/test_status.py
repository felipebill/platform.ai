"""The tests need TEST_DATABASE_URL, an empty database, and TEST_REDIS_URL. The CI sets both."""

import pytest
from platform_agent import cli
from platform_agent.github import task_key
from platform_agent.locks import Lock
from platform_agent.spending import open_model_calls
from platform_agent.tokens import Tokens
from test_checkpoints import DATABASE_URL
from test_locks import REDIS_URL, client, event  # noqa: F401 - a fixture
from test_source import requests  # noqa: F401 - a fixture

pytestmark = pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set")


@pytest.fixture
def status(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)

    def show(*options):
        monkeypatch.setattr("sys.argv", ["platform-agent", "status", *options])
        cli.main()
        return capsys.readouterr().out

    return show


def add(requests, number, state="waiting"):  # noqa: F811
    found = event(f"r{number}", task_key("me/app", number))
    requests.add(found)
    if state != "waiting":
        attempt = requests.start(found.request_id, found.task_key, f"{number}-a")
        if state != "running":
            requests.end(attempt, state)
    return found


def test_the_tasks_are_shown_by_state_with_their_cost(requests, client, status):  # noqa: F811
    states = ["finished", "failed", "waiting for a person", "waiting", "running", "running"]
    found = [add(requests, number, state) for number, state in enumerate(states, 1)]
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id IN ('1-a', '2-a')")
        calls.add("1-a", "coder", "model", Tokens(10), 0.25)
        calls.add("1-a", "reviewer", "model", Tokens(10), 0.05)
        calls.add("2-a", "coder", "model", Tokens(10), None)
    # The computer was turned off during the last one.
    lock = Lock(client, found[4].task_key, 10)
    assert lock.acquire()
    output = status()
    lock.release()
    rows = [line.split("  ")[0] for line in output.splitlines()[1:7]]
    assert rows == ["running", "stopped", "waiting", "waiting for a person", "failed", "finished"]
    [finished] = [line for line in output.splitlines() if line.startswith("finished")]
    assert "1-a" in finished
    assert "US$ 0.3000" in finished
    assert "github me/app 1 for" in finished
    assert "1 finished. Cost of all: US$ 0.3000" in output


def test_only_the_last_finished_tasks_are_shown(requests, status):  # noqa: F811
    for number in range(12):
        add(requests, number, "finished")
    output = status()
    assert output.count("github me/app") == 10
    assert "12 finished." in output
    assert "Use --all" in output
    assert status("--all").count("github me/app") == 12


def test_nothing_ran_yet(requests, status):  # noqa: F811
    assert status() == "No tasks yet.\n"


def test_a_strange_task_does_not_hide_the_others(requests, status):  # noqa: F811
    requests.add(event("strange", "not json"))
    add(requests, 2)
    output = status()
    assert "not json for 'coder'" in output
    assert "github me/app 2 for 'coder'" in output
