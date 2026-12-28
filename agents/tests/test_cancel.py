"""Cancel a run in each of its moments.

The tests need TEST_DATABASE_URL, an empty database, and TEST_REDIS_URL. The CI sets both.
"""

import threading

import pytest
from platform_agent import cli
from platform_agent.attempts import open_requests
from platform_agent.cancellations import open_cancellations
from platform_agent.errors import AgentError, Cancelled
from platform_agent.locks import Lock
from test_approval import code, waiting  # noqa: F401 - a fixture
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_locks import REDIS_URL, client  # noqa: F401 - a fixture
from test_retries import BUSY
from test_run import gateway  # noqa: F401 - a fixture
from test_source import requests  # noqa: F401 - a fixture
from test_worker import without_waiting, work  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set")


@pytest.fixture(autouse=True)
def no_cancellations():
    with open_cancellations(DATABASE_URL) as cancellations:
        cancellations.connection.execute("DELETE FROM cancellations")


@pytest.fixture
def in_postgres(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "open_cancellations", open_cancellations)
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)


def cancel(run_id):
    cli.cancel(dict(cli.os.environ), run_id)


def cancel_now(run_id="12-a"):
    """From another terminal, while the run works."""
    thread = threading.Thread(target=cancel, args=(run_id,))
    thread.start()
    thread.join()


def last_comment(gateway):  # noqa: F811
    return gateway.comments[-1][1]


def test_a_task_that_waits_never_starts(gateway, work, requests, capsys):  # noqa: F811
    cancel("12-a")
    assert "Run 12-a is cancelled" in capsys.readouterr().out
    assert requests.state(work.request_id) == ("cancelled", 0)
    [(token, comment)] = gateway.comments
    assert token == "Bearer ghs_comment"  # noqa: S105
    assert "The run `12-a` was cancelled by a person" in comment
    assert "It wrote nothing to the repository." in comment
    assert "It made 0 calls to the model, which cost US$ 0.0000." in comment
    # It is not published, and if Kafka already has it, nothing happens.
    assert requests.publish_next(lambda _: pytest.fail("it was published")) is None
    assert requests.publish_again() == 0
    cli.main()
    assert cli.results == [True]
    assert gateway.prompts == []
    assert len(gateway.comments) == 1


def test_a_run_stops_before_its_next_call_to_the_model(gateway, work, requests, capsys):  # noqa: F811
    gateway.before_answer[1] = cancel_now
    cli.main()
    assert cli.results == [True]
    assert len(gateway.prompts) == 1
    assert gateway.writes == []
    assert requests.state(work.request_id) == ("cancelled", 1)
    # The worker says it, and not the command, because the last call was not paid yet.
    [_, (_, comment)] = gateway.comments
    assert "It wrote nothing to the repository." in comment
    assert "It made 1 calls to the model, which cost US$ 0.0025." in comment
    output = capsys.readouterr().out
    assert "it stops before its next call to the model" in output
    assert "the run 12-a was cancelled" in output
    # It is not a failure.
    assert requests.failed() == cli.queue.failed == []
    # The message arrives again.
    cli.main()
    assert len(gateway.prompts) == 1
    assert len(gateway.comments) == 2


def test_without_redis_the_worker_comments(gateway, work, capsys):  # noqa: F811
    """The command cannot see that a worker has the issue, and the call that it is paying for."""
    without_redis = {name: value for name, value in cli.os.environ.items() if name != "PLATFORM_REDIS_URL"}
    gateway.before_answer[1] = lambda: cli.cancel(without_redis, "12-a")
    cli.main()
    [_, (_, comment)] = gateway.comments
    assert "It made 1 calls to the model, which cost US$ 0.0025." in comment
    assert "The worker comments on the issue" in capsys.readouterr().out


def test_the_tries_of_one_call_stop_too(gateway, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr("platform_agent.runtime.CALL_RETRIES", 3)
    errors = []

    class Errors(list):
        def pop(self, *_):
            errors.append(BUSY)
            cancel_now()
            return super().pop()

    gateway.model_errors = Errors([BUSY] * 3)
    cli.main()
    assert len(errors) == 1
    assert gateway.prompts == []


def test_a_run_stops_before_the_next_step(gateway, work, requests):  # noqa: F811
    gateway.before_answer[2] = cancel_now
    cli.main()
    assert gateway.review_requests == []
    assert requests.state(work.request_id) == ("cancelled", 1)


def test_the_pull_request_of_a_cancelled_run_is_in_the_comment(gateway, work, requests):  # noqa: F811
    opened = cli.Repository.add_label

    def cancel_first(*arguments):
        cancel_now()
        return opened(*arguments)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli.Repository, "add_label", cancel_first)
        cli.main()
    assert gateway.writes == ["create_branch", "push_files", "create_pull_request"]
    assert "It had already opened https://github.com/me/app/pull/50." in last_comment(gateway)
    assert requests.state(work.request_id) == ("cancelled", 1)


def test_a_branch_without_a_pull_request_is_in_the_comment(gateway, work):  # noqa: F811
    commit = cli.Repository.commit_files

    def cancel_first(*arguments):
        cancel_now()
        return commit(*arguments)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli.Repository, "commit_files", cancel_first)
        cli.main()
    assert gateway.writes == ["create_branch"]
    assert "If there is a branch `agent/issue-12-a`, you can delete it." in last_comment(gateway)


def test_a_change_to_an_open_pull_request_is_in_the_comment(gateway, work):  # noqa: F811
    gateway.branches["agent/issue-12-old"] = "c0"
    gateway.pulls.append(
        {"number": 50, "branch": "agent/issue-12-old", "title": "", "body": "", "labels": []}
    )
    update = cli.Repository.update_body

    def cancel_first(*arguments):
        cancel_now()
        return update(*arguments)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli.Repository, "update_body", cancel_first)
        cli.main()
    assert gateway.writes == ["push_files"]
    comment = last_comment(gateway)
    assert "a change to https://github.com/me/app/pull/50, which may have a new commit" in comment


def test_cancelling_after_the_last_step_is_not_lost(gateway, work, requests, monkeypatch):  # noqa: F811
    run_graph = cli.run_graph

    def cancel_after(*arguments):
        run_graph(*arguments)
        cancel_now()

    monkeypatch.setattr(cli, "run_graph", cancel_after)
    cli.main()
    assert cli.results == [True]
    assert requests.state(work.request_id) == ("cancelled", 1)
    assert "It had already opened" in last_comment(gateway)


def test_cancelling_twice_or_too_late_changes_nothing(gateway, work, requests, capsys):  # noqa: F811
    cancel("12-a")
    cancel("12-a")
    assert "Run 12-a was already cancelled by" in capsys.readouterr().out
    assert len(gateway.comments) == 1
    with pytest.raises(AgentError, match="there is no run 13-a"):
        cancel("13-a")
    with pytest.raises(AgentError, match="there is no failed task"):
        requests.send_back("12-a")


@pytest.mark.parametrize("end", ["finished", "failed"])
def test_a_run_that_ended_stays_as_it_is(gateway, work, requests, capsys, end):  # noqa: F811
    if end == "failed":
        gateway.failing_tool = "create_branch"
    cli.main()
    before, comments = requests.state(work.request_id), len(gateway.comments)
    assert before[0] == end
    cancel("12-a")
    assert f"already ended, as '{end}'. Nothing changed." in capsys.readouterr().out
    assert requests.state(work.request_id) == before
    assert len(gateway.comments) == comments
    with open_cancellations(DATABASE_URL) as cancellations:
        assert cancellations.find("12-a") is None


def test_a_worker_that_disappeared_leaves_the_comment_to_the_next_one(
    gateway,  # noqa: F811
    work,  # noqa: F811
    requests,  # noqa: F811
    client,  # noqa: F811
):
    requests.start(work.request_id, work.task_key, "12-a")
    dead = Lock(client, work.task_key, 10)
    assert dead.acquire()
    cancel("12-a")
    assert gateway.comments == []
    dead.release()
    cli.main()
    assert gateway.prompts == []
    assert "was cancelled by a person" in last_comment(gateway)


def test_a_comment_that_failed_is_tried_by_cancelling_again(gateway, work, capsys):  # noqa: F811
    gateway.failing_tool = "add_issue_comment"
    cancel("12-a")
    assert "the cancellation was not commented on the issue" in capsys.readouterr().out
    gateway.failing_tool = None
    cancel("12-a")
    assert len(gateway.comments) == 1


def test_a_run_that_waits_for_a_person(gateway, waiting, in_postgres, monkeypatch, capsys):  # noqa: F811
    gateway.say("me", f"/approve {code(gateway)}")
    cancel(waiting)
    assert f"The run `{waiting}` was cancelled" in last_comment(gateway)
    with pytest.raises(SystemExit, match=f"Cancelled: the run {waiting} was cancelled"):
        continue_run(monkeypatch, waiting)
    assert gateway.prompts == []
    assert len(gateway.comments) == 2


def test_a_run_in_a_terminal(gateway, in_postgres, monkeypatch, client, capsys):  # noqa: F811
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)
    gateway.before_answer[1] = lambda: cancel_now(run_in(gateway))
    run_id = stop(capsys, "Cancelled: the run 12-")
    assert len(gateway.prompts) == 1
    [(_, comment)] = gateway.comments
    assert f"The run `{run_id}` was cancelled" in comment
    assert "It made 1 calls to the model, which cost US$ 0.0025." in comment
    assert gateway.writes == []


def run_in(gateway):  # noqa: F811
    return next(iter(gateway.events.saved.values())).run_id


def test_a_dry_run_gets_no_comment(gateway, in_postgres, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    gateway.before_answer[1] = lambda: cancel_now(run_in(gateway))
    stop(capsys, "Cancelled: the run 12-")
    assert gateway.comments == []


def test_a_run_that_finished_in_a_terminal(gateway, in_postgres, capsys):  # noqa: F811
    cli.main()
    cancel(run_in(gateway))
    assert "already ended, as 'finished'" in capsys.readouterr().out


def test_the_other_runs_go_on(requests):  # noqa: F811
    with open_cancellations(DATABASE_URL) as cancellations:
        assert cancellations.add("12-a", "ana") is None
        assert cancellations.find("12-a").by == "ana"
        cancellations.check("13-a")
        with pytest.raises(Cancelled):
            cancellations.check("12-a")


def test_the_table_of_the_version_before_accepts_the_new_state(requests, work):  # noqa: F811
    requests.connection.execute(
        "ALTER TABLE requests DROP CONSTRAINT requests_state_check, "
        "ADD CONSTRAINT requests_state_check CHECK (state IN ('waiting', 'running', 'finished'))"
    )
    with open_requests(DATABASE_URL) as after_the_update:
        assert after_the_update.cancel("12-a") is None
        assert after_the_update.state(work.request_id)[0] == "cancelled"
