"""Interrupt the publishing after each write, and run it again."""

import pytest
from platform_agent import cli
from test_checkpoints import continue_run, stop
from test_run import PROPOSAL, README, gateway, push_files, read  # noqa: F401 - a fixture

# The same moment of the run, with an error that is tried again by itself and one that is not.
LOST_ANSWER = "POST https://api.github.com/x: 502 Bad Gateway []"
STOPPED = "the process stopped"
UPDATE = {
    "title": "docs: improve the title",
    "summary": "Improve the title.",
    "changes": [{**README, "edits": [{"old": "# Demo", "new": "# Better"}]}],
}


def interrupt(gateway, capsys, monkeypatch, tool, error):  # noqa: F811
    gateway.interrupt = (tool, error)
    if error == LOST_ANSWER:
        cli.main()
        assert "Temporary failure" in capsys.readouterr().out
    else:
        run_id = stop(capsys, STOPPED)
        continue_run(monkeypatch, run_id)
    assert gateway.interrupt is None


@pytest.mark.parametrize("error", [LOST_ANSWER, STOPPED])
@pytest.mark.parametrize("tool", ["create_branch", "push_files", "create_pull_request"])
def test_a_new_pull_request_is_opened_once(gateway, capsys, monkeypatch, tool, error):  # noqa: F811
    interrupt(gateway, capsys, monkeypatch, tool, error)
    assert gateway.writes == ["create_branch", "push_files", "create_pull_request", "issue_write"]
    assert len(gateway.branches) == 2
    assert [pull["labels"] for pull in gateway.pulls] == [["agent-authored"]]


@pytest.mark.parametrize("error", [LOST_ANSWER, STOPPED])
@pytest.mark.parametrize("tool", ["push_files", "update_pull_request"])
def test_a_pull_request_is_updated_once(gateway, capsys, monkeypatch, tool, error):  # noqa: F811
    cli.main()
    capsys.readouterr()
    gateway.writes.clear()
    gateway.answers = [read("README.md"), UPDATE]
    interrupt(gateway, capsys, monkeypatch, tool, error)
    assert gateway.writes == ["push_files", "update_pull_request"]
    [pull] = gateway.pulls
    assert pull["body"].count("## 🔄 Update") == 1
    assert "# Better" in gateway.commits[gateway.branches[pull["branch"]]]["README.md"]


def test_the_name_of_the_branch_has_the_id_of_the_run(gateway, capsys):  # noqa: F811
    gateway.failing_tool = "push_files"
    run_id = stop(capsys, "GitHub is down")
    assert f"agent/issue-{run_id}" in gateway.branches


def test_a_closed_pull_request_is_not_reused(gateway, capsys, monkeypatch):  # noqa: F811
    gateway.interrupt = ("create_pull_request", STOPPED)
    run_id = stop(capsys, STOPPED)
    gateway.pulls[0]["state"] = "closed"
    writes = list(gateway.writes)
    with pytest.raises(SystemExit, match="pull/50 was closed"):
        continue_run(monkeypatch, run_id)
    assert gateway.writes == writes

    # A new run starts over.
    gateway.answers = [read("README.md"), PROPOSAL]
    monkeypatch.setattr("sys.argv", ["platform-agent", "run", "--issue", "12", "--repo", "me/app"])
    cli.main()
    assert [pull.get("state", "open") for pull in gateway.pulls] == ["closed", "open"]


def test_another_pull_request_for_the_issue_stops_the_run(gateway, capsys, monkeypatch):  # noqa: F811
    gateway.interrupt = ("create_branch", STOPPED)
    run_id = stop(capsys, STOPPED)
    gateway.branches["agent/issue-12-other"] = "c0"
    gateway.pulls.append(
        {"number": 50, "title": "x", "body": "", "branch": "agent/issue-12-other", "labels": []}
    )
    with pytest.raises(SystemExit, match="pull/50 was opened during the run"):
        continue_run(monkeypatch, run_id)
    assert gateway.writes == ["create_branch"]


@pytest.mark.parametrize("path", ["README.md", "src/app.py"])
def test_a_commit_of_somebody_else_is_never_overwritten(gateway, capsys, monkeypatch, path):  # noqa: F811
    """Also when it comes after the commit of the run, and before the run continues."""
    cli.main()
    capsys.readouterr()
    [pull] = gateway.pulls
    gateway.answers = [read("README.md"), UPDATE]
    gateway.interrupt = ("push_files", STOPPED)
    run_id = stop(capsys, STOPPED)
    push_files(gateway, pull["branch"], [{"path": path, "content": "mine"}], "x")
    gateway.writes.clear()
    with pytest.raises(SystemExit, match="the pull request changed during the run"):
        continue_run(monkeypatch, run_id)
    assert gateway.writes == []


def test_a_branch_that_cannot_be_read_does_not_get_a_second_commit(gateway, capsys, monkeypatch):  # noqa: F811
    gateway.interrupt = ("push_files", STOPPED)
    run_id = stop(capsys, STOPPED)
    gateway.failing_tool = "get_file_contents"
    with pytest.raises(SystemExit, match="GitHub is down"):
        continue_run(monkeypatch, run_id)
    assert gateway.writes == ["create_branch", "push_files"]
