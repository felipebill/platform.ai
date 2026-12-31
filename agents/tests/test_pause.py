"""Pause all the agents in each of the moments of a run.

The tests need TEST_DATABASE_URL, an empty database, and TEST_REDIS_URL. The CI sets both.
"""

import re

import pytest
from platform_agent import cli, worker
from platform_agent.github import Repository
from platform_agent.pauses import Pauses, open_pauses
from platform_agent.steps import Steps
from test_checkpoints import DATABASE_URL, saved  # noqa: F401 - a fixture
from test_locks import REDIS_URL, client  # noqa: F401 - a fixture
from test_run import gateway, read, use  # noqa: F401 - a fixture
from test_source import published, requests  # noqa: F401 - fixtures
from test_worker import without_waiting, work  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set")


@pytest.fixture(autouse=True)
def pauses(gateway, monkeypatch):  # noqa: F811
    use(monkeypatch, "open_pauses", open_pauses)
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    with open_pauses(DATABASE_URL) as pauses:
        pauses.connection.execute("DELETE FROM pauses")
        yield pauses
        pauses.connection.execute("DELETE FROM pauses")


@pytest.fixture
def while_paused(monkeypatch):
    """The pause ends after somebody found it a few times. Returns what to do then, and before it ends."""
    monkeypatch.setattr(worker, "WAIT_SECONDS", 0.01)
    monkeypatch.setattr(cli, "WAIT_SECONDS", 0.01)
    before_the_end = []
    find, found = Pauses.find, []

    def count(self):
        pause = find(self)
        if pause:
            found.append(pause)
            if len(found) == 4:
                for look in before_the_end:
                    look()
                self.end("ana")
        return pause

    monkeypatch.setattr(Pauses, "find", count)
    return before_the_end


def command(monkeypatch, *arguments):
    monkeypatch.setattr("sys.argv", ["platform-agent", *arguments])
    cli.main()


def test_the_commands_say_since_when_and_by_whom(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_user", lambda: "ana")
    command(monkeypatch, "pause")
    assert "All the agents are paused" in capsys.readouterr().out
    monkeypatch.setattr(cli, "_user", lambda: "rui")
    command(monkeypatch, "pause")
    assert re.search(r"already paused since \d{4}-\d\d-\d\d \d\d:\d\d, by ana\.", capsys.readouterr().out)
    monkeypatch.delenv("PLATFORM_REDIS_URL", raising=False)
    command(monkeypatch, "status")
    assert re.search(r"are PAUSED since .*, by ana\.", capsys.readouterr().out)
    command(monkeypatch, "unpause")
    assert "go on in a few seconds" in capsys.readouterr().out
    command(monkeypatch, "unpause")
    assert "They were not paused." in capsys.readouterr().out
    command(monkeypatch, "status")
    assert "PAUSED" not in capsys.readouterr().out


def test_no_run_starts_while_it_is_paused(gateway, work, requests, pauses, while_paused, capsys):  # noqa: F811
    pauses.start("ana")
    states = []
    while_paused.append(lambda: states.append(requests.state(work.request_id)))
    cli.main()
    # Nothing was used while it waited, and then it is the first attempt.
    assert states == [("waiting", 0)]
    assert requests.state(work.request_id) == ("finished", 1)
    output = capsys.readouterr().out
    assert "by ana. Waiting for the end of the pause" in output
    assert "the pause ended" in output
    assert "attempt 1 of 3" in output


@pytest.mark.parametrize("call", [1, 2])
def test_a_run_of_a_worker_goes_on_from_its_last_step(
    gateway,  # noqa: F811
    work,  # noqa: F811
    requests,  # noqa: F811
    pauses,
    while_paused,
    capsys,
    call,
):
    """In the middle of the step of the coder, and between it and the next step."""
    gateway.before_answer[call] = lambda: pauses.start("ana")
    if call == 1:
        # Its step did not end, so the agent starts it again.
        gateway.answers.insert(0, read("README.md"))
    cli.main()
    assert cli.results == [True]
    assert len(gateway.prompts) == (3 if call == 1 else 2)
    assert requests.state(work.request_id)[0] == "finished"
    # The pause used no attempt.
    assert "attempt 1 of 3" in capsys.readouterr().out.partition("the pause ended")[2]
    # One comment and one pull request, as without the pause.
    assert gateway.writes.count("create_pull_request") == 1
    query = "SELECT count(*) FROM step_visits WHERE run_id = '12-a' AND step = 'read'"
    assert requests.connection.execute(query).fetchone() == (0,)


def test_a_run_in_the_terminal_waits_and_goes_on(gateway, saved, pauses, while_paused, monkeypatch, capsys):  # noqa: F811
    monkeypatch.delenv("PLATFORM_REDIS_URL", raising=False)
    gateway.before_answer[2] = lambda: pauses.start("ana")
    cli.main()
    output = capsys.readouterr().out
    assert "Waiting for `platform-agent unpause`" in output
    assert "from the step" in output
    assert len(gateway.prompts) == 2
    assert gateway.writes.count("create_pull_request") == 1


def test_a_run_in_the_terminal_does_not_start(gateway, saved, pauses, monkeypatch, capsys):  # noqa: F811
    pauses.start("ana")

    def stop(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", stop)
    with pytest.raises(SystemExit, match="The run did not start"):
        cli.main()
    assert gateway.prompts == gateway.writes == gateway.comments == []


def test_the_source_reads_nothing_while_it_is_paused(gateway, requests, published, pauses, capsys):  # noqa: F811
    events, _ = published
    pauses.start("ana")
    cli.main()
    assert events == []
    assert "The issues are read again after the pause." in capsys.readouterr().out
    pauses.end("ana")
    cli.main()
    assert len(events) == 1


def test_a_pause_before_the_first_step_ends(gateway, work, requests, pauses, while_paused, monkeypatch):  # noqa: F811
    """The comment that says that it started is a write too, so it waits."""
    files, comments = Repository.files, []

    def pause_once(self):
        if not comments:
            pauses.start("ana")
        return files(self)

    while_paused.append(lambda: comments.append(len(gateway.comments)))
    monkeypatch.setattr(Repository, "files", pause_once)
    cli.main()
    assert comments == [0]
    assert len(gateway.comments) == 1
    assert requests.state(work.request_id)[0] == "finished"


def test_nothing_is_written_while_it_is_paused(gateway, work, requests, pauses, while_paused, monkeypatch):  # noqa: F811
    review, writes = Steps.review, []

    def pause_at_the_end(self, state, node):
        result = review(self, state, node)
        pauses.start("ana")
        return result

    while_paused.append(lambda: writes.extend(gateway.writes))
    monkeypatch.setattr(Steps, "review", pause_at_the_end)
    cli.main()
    assert writes == []
    assert gateway.writes.count("create_pull_request") == 1
    assert len(gateway.prompts) == 2
    assert len(gateway.review_requests) == 1
