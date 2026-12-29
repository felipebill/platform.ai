"""Pause a run until the owner answers on the issue."""

import re

import pytest
from platform_agent import cli
from platform_agent.github_app import GitHubAppError
from test_checkpoints import continue_run, saved, stop  # noqa: F401 - a fixture
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture

PLAN = {
    "summary": "Add a section with the command.",
    "files": [{"path": "README.md", "change": "Add how to run."}],
}
SHORTER = {**PLAN, "summary": "Add one line."}


@pytest.fixture
def waiting(gateway, saved, capsys, monkeypatch):  # noqa: F811
    """A run that commented its plan. Returns its id."""
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    gateway.plan_answers = [read("README.md"), PLAN]
    cli.main()
    printed = capsys.readouterr().out
    assert "Waiting for your answer" in printed
    return re.search(r"^Run (12-[0-9a-f]{8})\.", printed, re.MULTILINE)[1]


def code(gateway):  # noqa: F811
    return re.match(r"## 📋 Plan `([0-9a-f]{8})`", gateway.comments[-1][1])[1]


def test_the_plan_is_on_the_issue_and_nothing_is_written(gateway, waiting):  # noqa: F811
    [(token, comment)] = gateway.comments
    assert token == "Bearer ghs_comment"  # noqa: S105
    assert "Add a section with the command.\n\n- `README.md`: Add how to run." in comment
    assert f"/approve {code(gateway)}\n" in comment
    assert f"platform-agent continue {waiting}" in comment
    assert gateway.prompts == []
    assert gateway.writes == []
    assert set(gateway.branches) == {"main"}


def test_continues_after_the_approval(gateway, waiting, monkeypatch):  # noqa: F811
    gateway.say("me", f"/approve {code(gateway)}")
    continue_run(monkeypatch, waiting)
    # Both agents know the plan.
    assert "<plan>\nAdd a section with the command." in gateway.prompts[0]
    assert "<plan>\nAdd a section with the command." in gateway.review_requests[0]["messages"][-1]["content"]
    [pull] = gateway.pulls
    assert (
        "**Plan:** ✅ [approved by the owner of the repository](https://github.com/me/app/issues/12#issuecomment-2)"
        in pull["body"]
    )
    assert "| planner |" in pull["body"]
    assert "Written by the platform.ai agent `coder`" in pull["body"]
    assert len(gateway.comments) == 1


def test_the_note_of_an_approval_reaches_the_coder(gateway, waiting, monkeypatch):  # noqa: F811
    gateway.say("me", f"/approve `{code(gateway)}`\r\n\r\nUse python3.")
    continue_run(monkeypatch, waiting)
    assert "Note of the person who approved it: Use python3." in gateway.prompts[0]


@pytest.mark.parametrize(
    ("author", "answer"),
    [
        ("stranger", "/approve {code}"),
        ("platform-agent[bot]", "/approve {code}"),
        (None, "/approve {code}"),
        ("me", "/approve"),
        ("me", "/approve 00000000"),
        ("me", "/approve {code}x"),
        ("me", "I will not /approve {code}"),
        ("me", "> /approve {code}\n\nNot yet"),
        ("me", "/reject {code}"),
    ],
)
def test_waits_for_a_clear_answer_of_the_owner(gateway, waiting, capsys, monkeypatch, author, answer):  # noqa: F811
    gateway.say(author, answer.format(code=code(gateway)))
    for _ in range(2):
        continue_run(monkeypatch, waiting)
        assert "Waiting for your answer" in capsys.readouterr().out
    assert gateway.prompts == []
    assert gateway.writes == []
    assert len(gateway.comments) == 1


def test_a_rejection_makes_a_new_plan(gateway, waiting, capsys, monkeypatch):  # noqa: F811
    old = code(gateway)
    gateway.say("me", f"/reject {old} Too long.")
    gateway.plan_answers = [SHORTER]
    continue_run(monkeypatch, waiting)
    assert "Waiting for your answer" in capsys.readouterr().out
    task = gateway.plan_requests[-1]["messages"][-1]["content"]
    assert "<rejected_plan>\nAdd a section with the command." in task
    assert "<reason>\nToo long.\n</reason>" in task
    assert "Add one line." in gateway.comments[-1][1]
    assert code(gateway) != old

    # The approval of the old plan is not the approval of the new one.
    gateway.say("me", f"/approve {old}")
    continue_run(monkeypatch, waiting)
    assert gateway.prompts == []
    gateway.say("me", f"/approve {code(gateway)}")
    continue_run(monkeypatch, waiting)
    assert "<plan>\nAdd one line." in gateway.prompts[0]
    assert len(gateway.pulls) == 1


def test_the_last_answer_counts(gateway, waiting, monkeypatch):  # noqa: F811
    gateway.say("me", f"/reject {code(gateway)} Too long.")
    gateway.say("me", f"/approve {code(gateway)}")
    continue_run(monkeypatch, waiting)
    assert len(gateway.pulls) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"body": "Do something else."}, "the issue changed during the run"),
        ({"labels": []}, "does not have the label 'agent'"),
        ({"state": "closed"}, "is closed"),
    ],
)
def test_an_approval_does_not_count_for_another_issue(gateway, waiting, monkeypatch, change, message):  # noqa: F811
    gateway.say("me", f"/approve {code(gateway)}")
    gateway.issue.update(change)
    with pytest.raises(SystemExit, match=message):
        continue_run(monkeypatch, waiting)
    assert gateway.prompts == []


@pytest.mark.parametrize(
    "error", ["POST https://api.github.com/x: 502 Bad Gateway []", "the process stopped"]
)
def test_the_plan_is_commented_once(gateway, capsys, monkeypatch, error):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    gateway.plan_answers = [PLAN]
    gateway.interrupt = ("add_issue_comment", error)
    if "502" in error:
        cli.main()
    else:
        continue_run(monkeypatch, stop(capsys, error))
    assert sum("## 📋 Plan" in comment for _, comment in gateway.comments) == 1


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({**PLAN, "files": [{"path": "gateway/config.yaml", "change": "x"}]}, "blocked path"),
        ({**PLAN, "files": []}, "no files"),
        ({**PLAN, "summary": "Ask @somebody."}, "mentions a user"),
        ({**PLAN, "summary": "x" * 10_001}, "more than 10000 characters"),
        ({**PLAN, "files": [{"path": f"{n}.md", "change": "x"} for n in range(11)]}, "the limit is 10"),
    ],
)
def test_a_plan_that_the_guardrails_would_refuse_is_not_shown(gateway, monkeypatch, bad, message):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    gateway.plan_answers = [bad, PLAN]
    cli.main()
    assert message in gateway.plan_requests[1]["messages"][-1]["content"]
    assert "Add a section with the command." in gateway.comments[0][1]


def test_a_dry_run_only_shows_the_plan(gateway, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan", "--dry-run"])
    gateway.plan_answers = [PLAN]
    cli.main()
    printed = capsys.readouterr().out
    assert "Add a section with the command." in printed
    assert "Waiting" not in printed
    assert gateway.comments == gateway.prompts == []


def test_an_app_that_cannot_comment_stops_before_the_model(gateway, monkeypatch):  # noqa: F811
    def token(env, repo, permissions=None):
        if permissions:
            raise GitHubAppError("the permissions requested are not granted")
        return "ghs_test"

    monkeypatch.setattr(cli, "installation_token", token)
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    with pytest.raises(SystemExit, match="not granted"):
        cli.main()
    assert gateway.plan_requests == []


def test_a_run_without_a_plan_does_not_wait(gateway):  # noqa: F811
    cli.main()
    assert gateway.plan_requests == []
    assert "**Plan:**" not in gateway.pulls[0]["body"]
    assert gateway.answers == [] and PROPOSAL["title"] == gateway.pulls[0]["title"]
