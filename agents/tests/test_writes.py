"""The record of what was written to GitHub.

The tests with Postgres need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import pytest
from platform_agent import cli
from platform_agent.errors import ServiceError
from platform_agent.github import comment_on
from platform_agent.log import context
from platform_agent.writes import Write, WriteRecorder, open_writes
from test_approval import code, waiting  # noqa: F401 - a fixture
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_publish import LOST_ANSWER, STOPPED, UPDATE
from test_run import gateway, read  # noqa: F401 - a fixture

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
PULL = "https://github.com/me/app/pull/50"


@pytest.fixture
def store(gateway, monkeypatch):  # noqa: F811
    """The real table, and only for this test."""
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    monkeypatch.setattr(cli, "open_writes", lambda _: open_writes(DATABASE_URL))
    with open_writes(DATABASE_URL) as writes:
        writes.connection.execute("DELETE FROM github_writes")
        yield writes


def show(monkeypatch, capsys, *arguments):
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["platform-agent", "writes", *arguments])
    cli.main()
    return capsys.readouterr().out


def without_comments(gateway):  # noqa: F811
    """A run that fails also explains it on the issue."""
    return [row for row in gateway.record.rows if row["kind"] != "comment"]


def summary(rows):
    return [(row["kind"], row["state"], row["attempts"]) for row in rows]


def test_a_complete_run_has_all_its_writes(gateway):  # noqa: F811
    cli.main()
    rows = gateway.record.rows
    branch = gateway.pulls[0]["branch"]
    found = [(row["kind"], row["target"], row["result"], row["pull_request"]) for row in rows]
    assert found == [
        ("branch", branch, f"https://github.com/me/app/tree/{branch}", None),
        ("commit", branch, "https://github.com/me/app/commit/c1", None),
        ("pull request", branch, PULL, 50),
        ("label", "agent-authored on #50", PULL, 50),
    ]
    assert {(row["step"], row["agent"], row["repository"]) for row in rows} == {
        ("publish", "coder", "me/app")
    }
    assert {row["run_id"] for row in rows} == {branch.removeprefix("agent/issue-")}


@pytest.mark.parametrize("error", [LOST_ANSWER, STOPPED])
@pytest.mark.parametrize("tool", ["create_branch", "push_files", "create_pull_request", "issue_write"])
def test_a_write_that_worked_without_its_answer_is_completed(
    gateway,  # noqa: F811
    capsys,
    monkeypatch,
    tool,
    error,
):
    gateway.interrupt = (tool, error)
    if error == LOST_ANSWER or tool == "issue_write":
        cli.main()
    else:
        continue_run(monkeypatch, stop(capsys, STOPPED))
    assert len(gateway.writes) == 4
    rows = without_comments(gateway)
    states = {row["kind"]: row["state"] for row in rows}
    assert len(states) == len(rows) == 4
    # A label is not worth another attempt, so nobody looked at it again.
    label = "failed" if tool == "issue_write" else "done"
    assert states == {"branch": "done", "commit": "done", "pull request": "done", "label": label}
    assert all(row["pull_request"] == 50 for row in rows if row["kind"] == "pull request")


@pytest.mark.parametrize("tool", ["create_branch", "push_files", "create_pull_request", "issue_write"])
def test_a_stop_before_the_record_does_not_write_again(gateway, capsys, monkeypatch, tool):  # noqa: F811
    """GitHub answered, and then the database was gone."""
    kinds = {"create_branch": "branch", "push_files": "commit", "create_pull_request": "pull request"}
    kind = kinds.get(tool, "label")
    end = gateway.record.end

    def fail(number, *values):
        if gateway.record.rows[number]["kind"] == kind:
            raise ServiceError("the database stopped")
        end(number, *values)

    monkeypatch.setattr(gateway.record, "end", fail)
    if tool == "issue_write":
        # The pull request is complete without its label, so the run ends.
        cli.main()
        assert gateway.record.rows[-1]["state"] == "started"
        return
    run_id = stop(capsys, "the database stopped")
    assert without_comments(gateway)[-1]["state"] == "started"
    monkeypatch.setattr(gateway.record, "end", end)
    continue_run(monkeypatch, run_id)
    assert gateway.writes == ["create_branch", "push_files", "create_pull_request", "issue_write"]
    assert [row["state"] for row in without_comments(gateway)] == ["done"] * 4


def test_a_refused_write_is_recorded_with_its_error(gateway, capsys, monkeypatch):  # noqa: F811
    gateway.failing_tool = "push_files"
    gateway.tool_errors = ["403 ghs_0123456789abcdefgh cannot write"]
    run_id = stop(capsys, "cannot write")
    # The comment about the failure too.
    assert summary(gateway.record.rows) == [
        ("branch", "done", 1),
        ("commit", "failed", 1),
        ("comment", "done", 1),
    ]
    assert gateway.record.rows[1]["error"] == "403 [hidden] cannot write"
    assert gateway.record.rows[2]["step"] == "publish"
    assert gateway.record.rows[2]["result"].startswith("https://github.com/me/app/issues/12#")
    # The next attempt goes on with the same record.
    gateway.failing_tool = None
    continue_run(monkeypatch, run_id)
    assert summary(gateway.record.rows)[1] == ("commit", "done", 2)


def test_a_change_to_an_open_pull_request(gateway):  # noqa: F811
    cli.main()
    gateway.record.rows.clear()
    gateway.answers = [read("README.md"), UPDATE]
    cli.main()
    assert [(row["kind"], row["pull_request"]) for row in gateway.record.rows] == [
        ("commit", None),
        ("text of the pull request", 50),
    ]


def test_the_plan_is_recorded_with_its_own_agent(gateway, waiting):  # noqa: F811
    if not (rows := gateway.record.rows):
        # This time everything is in Postgres.
        with open_writes(DATABASE_URL) as store:  # noqa: F811
            rows = [vars(saved) for saved in store.of_run(waiting)]  # noqa: F811
    [row] = rows
    assert (row["kind"], row["step"], row["agent"], row["run_id"]) == ("comment", "ask", "planner", waiting)


def test_a_comment_whose_answer_got_lost_is_not_written_again(gateway):  # noqa: F811
    repository = cli._repository(dict(cli.os.environ), "me/app", "t", None, run_id="12-a")
    gateway.interrupt = ("add_issue_comment", STOPPED)
    with pytest.raises(ServiceError):
        repository.comment(12, "one\ntwo\n")
    gateway.conversation[-1]["body"] = "one\r\ntwo"
    repository.comment(12, "one\ntwo\n")
    assert len(gateway.comments) == 1
    assert [row["state"] for row in gateway.record.rows] == ["done"]
    # After that, the same text can be written again on purpose.
    repository.comment(12, "one\ntwo\n")
    assert len(gateway.comments) == 2


def test_nothing_is_written_without_a_record(gateway, capsys, monkeypatch):  # noqa: F811
    def fail(values):
        raise ServiceError("the database stopped")

    monkeypatch.setattr(gateway.record, "start", fail)
    stop(capsys, "the database stopped")
    assert gateway.writes == gateway.comments == []


def test_a_run_is_found_from_its_pull_request_and_back(gateway, store, monkeypatch, capsys):  # noqa: F811
    cli.main()
    run_id = gateway.pulls[0]["branch"].removeprefix("agent/issue-")
    of_run = show(monkeypatch, capsys, run_id)
    assert f"pull request agent/issue-{run_id} ({run_id}, publish, coder)\n  done: {PULL}\n" in of_run
    assert of_run.count("  done: ") == 4
    assert show(monkeypatch, capsys, "50", "--repo", "Me/App") == of_run
    assert show(monkeypatch, capsys, "#50", "--repo", "me/app") == of_run
    assert of_run in show(monkeypatch, capsys)
    for unknown in ("51", "12-x"):
        with pytest.raises(SystemExit, match=f"no record of a write of {unknown}"):
            show(monkeypatch, capsys, unknown, "--repo", "me/app")


def test_recent_writes_show_the_newest_requested_count(store, monkeypatch, capsys):  # noqa: F811
    record = WriteRecorder(lambda: open_writes(DATABASE_URL), "me/app", run_id="12-a")
    for number in range(1, 26):
        entry = record.start(Write("text of the pull request", f"change-{number}", pull_request=50))
        record.done(entry, f"write-{number}")

    all_writes = show(monkeypatch, capsys, "12-a").splitlines()
    assert all_writes[1::2] == [f"  done: write-{number}" for number in range(1, 26)]
    assert show(monkeypatch, capsys, "50", "--repo", "me/app").splitlines() == all_writes
    assert show(monkeypatch, capsys).splitlines() == all_writes[-40:]
    for count in (1, 3, 23):
        assert show(monkeypatch, capsys, "--last", str(count)).splitlines() == all_writes[-2 * count :]
    for count in (str(2**63), "9" * 5000):
        assert show(monkeypatch, capsys, "--last", count).splitlines() == all_writes


@pytest.mark.parametrize(
    "arguments",
    [
        ("--last",),
        ("--last", "abc"),
        ("--last", "1.5"),
        ("--last", "0"),
        ("--last", "-1"),
        ("12-a", "--last", "3"),
        ("--last", "3", "#50"),
    ],
)
def test_invalid_last_is_a_command_line_error(monkeypatch, capsys, arguments):
    monkeypatch.setattr(cli, "_database_url", lambda _: pytest.fail("should not need a database"))
    with pytest.raises(SystemExit) as result:
        show(monkeypatch, capsys, *arguments)
    assert result.value.code == 2
    error = capsys.readouterr().err.splitlines()[-1]
    assert "error:" in error and "--last" in error


def test_the_table_keeps_each_end(store, monkeypatch, capsys):  # noqa: F811
    record = WriteRecorder(lambda: open_writes(DATABASE_URL), "Me/App", run_id="1-a", secrets=["hush"])
    with context(step="publish"):
        first = record.start(Write("branch", "x"))
        assert record.is_open(Write("branch", "x"))
        assert "unknown, because the process stopped" in show(monkeypatch, capsys, "1-a")
        record.failed(first, ServiceError("no hush\nno"))
        assert "failed: no [hidden] no" in show(monkeypatch, capsys, "1-a")
        assert record.start(Write("branch", "x")) == first
        record.confirm(Write("branch", "x"), "a link")
        assert "done in 2 attempts: a link" in show(monkeypatch, capsys, "1-a")
        assert not record.is_open(Write("branch", "x"))
        # What is done stays as it is.
        record.confirm(Write("branch", "x"), "another link")
        assert record.start(comment_on(1, "a")) != record.start(comment_on(1, "b"))
        # Asking GitHub again for the same branch is not another branch, and a comment can be another one.
        assert record.start(Write("branch", "x")) == first
        record.done(first, "a link")
        comment = record.start(comment_on(1, "a"))
        record.done(comment, "")
        assert record.start(comment_on(1, "a")) != comment
    [saved, *_] = store.of_run("1-a")  # noqa: F811
    assert (saved.result, saved.step, saved.repository) == ("a link", "publish", "me/app")


@needs_postgres
def test_a_database_that_stops_is_explained():
    with open_writes(DATABASE_URL) as store:  # noqa: F811
        store.connection.close()
        with pytest.raises(ServiceError, match="cannot record what is written to GitHub"):
            store.of_run("1-a")
