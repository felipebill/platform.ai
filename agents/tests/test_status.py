"""The tests need TEST_DATABASE_URL, an empty database, and TEST_REDIS_URL. The CI sets both."""

import pytest
from platform_agent import cli, run_attempts
from platform_agent.github import task_key
from platform_agent.locks import Lock
from platform_agent.spending import open_model_calls
from platform_agent.status import _ORDER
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


def test_only_tasks_in_the_requested_state_count(requests, status):  # noqa: F811
    add(requests, 21, "waiting for a person")
    add(requests, 22, "failed")
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id IN ('21-a', '22-a')")
        calls.add("21-a", "coder", "model", Tokens(10), 0.25)
        calls.add("22-a", "coder", "model", Tokens(10), 0.05)
    output = status("--state", "waiting for a person")
    assert "github me/app 21 for" in output
    assert "github me/app 22 for" not in output
    assert output.splitlines()[-1] == "1 waiting for a person. Cost of all: US$ 0.2500"


def test_no_tasks_match_the_requested_state(requests, status):  # noqa: F811
    add(requests, 1)
    assert status("--state", "failed") == "No tasks in the state failed.\n"


def test_an_unknown_state_lists_the_choices(status, capsys):
    with pytest.raises(SystemExit) as result:
        status("--state", "unknown")
    assert result.value.code == 2
    error = capsys.readouterr().err
    assert "invalid choice: 'unknown'" in error
    assert ", ".join(map(repr, _ORDER)) in error


@pytest.mark.parametrize("options", [(), ("--state", "finished")])
def test_only_the_last_finished_tasks_are_shown(requests, status, options):  # noqa: F811
    numbers = range(100, 112)
    for number in numbers:
        add(requests, number, "finished")
    run_ids = [f"{number}-a" for number in numbers]
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id = ANY(%s)", (run_ids,))
        for run_id in run_ids:
            calls.add(run_id, "coder", "model", Tokens(10), 0.25)
    output = status(*options)
    assert output.count("github me/app") == 10
    assert "Use --all" in output
    if options:
        assert output.splitlines()[-1] == "10 finished. Cost of all: US$ 2.5000"
    else:
        assert output.splitlines()[-2] == "12 finished. Cost of all: US$ 3.0000"
    output = status(*options, "--all")
    assert output.count("github me/app") == 12
    assert output.splitlines()[-1] == "12 finished. Cost of all: US$ 3.0000"


def test_nothing_ran_yet(requests, status):  # noqa: F811
    assert status() == "No tasks yet.\n"


def test_a_running_task_shows_its_worker(requests, client, status, monkeypatch):  # noqa: F811
    monkeypatch.setattr(run_attempts, "worker_name", lambda: "worker-1")
    found = add(requests, 1, "running")
    add(requests, 2, "finished")
    lock = Lock(client, found.task_key, 10)
    assert lock.acquire()
    assert [line.split()[-7] for line in status().splitlines()[1:3]] == ["worker-1", "-"]
    lock.release()
    # Another one continues it.
    monkeypatch.setattr(run_attempts, "worker_name", lambda: "worker-2")
    requests.start(found.request_id, found.task_key, "1-a")
    assert "  worker-2  " in status("--state", "stopped")
    requests.connection.execute("DELETE FROM run_attempts WHERE run_id = '1-a'")
    assert "  unknown  " in status("--state", "stopped")


def test_a_strange_task_does_not_hide_the_others(requests, status):  # noqa: F811
    requests.add(event("strange", "not json"))
    add(requests, 2)
    output = status()
    assert "not json for 'coder'" in output
    assert "github me/app 2 for 'coder'" in output


@pytest.mark.parametrize(("seconds", "state"), [(30, "trying again"), (-20, "stopped")])
def test_a_task_between_two_attempts_is_not_stopped(requests, status, seconds, state):  # noqa: F811
    found = event("r1", task_key("me/app", 1))
    requests.add(found)
    requests.try_again(requests.start(found.request_id, found.task_key, "1-a"), seconds, "GitHub is down")
    assert status("--state", state).splitlines()[1].startswith(state)
