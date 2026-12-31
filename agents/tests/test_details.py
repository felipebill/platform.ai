"""What the pages show about one step, from a complete run of the fake gateway.

They need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import json

import psycopg
import pytest
from platform_agent import cli
from platform_agent.details import describe_step
from platform_agent.errors import ServiceError
from platform_agent.graph import Moment
from platform_agent.runs import open_runs
from platform_agent.steps import STATE_VERSION
from test_api import (
    pages,  # noqa: F401 - a fixture
    server,  # noqa: F401 - a fixture
)
from test_approval import PLAN, code, waiting  # noqa: F401 - a fixture
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_pipeline import NOTHING, pipelines  # noqa: F401 - a fixture
from test_review import CORRECTION, REJECTED
from test_run import APPROVED, PROPOSAL, gateway, read  # noqa: F401 - a fixture
from test_team import DONE, WITH_TEAM, call

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
in_postgres = pytest.mark.parametrize("saved", ["postgres"], indirect=True)


def details(run_id):
    """The steps of a run, with what each one did."""
    with open_runs(DATABASE_URL, lambda keys: ()) as runs:
        _, steps = runs.find(run_id)
        return [(step.step, runs.details(run_id, number + 1)) for number, step in enumerate(steps)]


def newest_run():
    with psycopg.connect(DATABASE_URL) as connection:
        return connection.execute("SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()[0]


def texts(parts):
    return {part.title: part.text for part in parts}


@needs_postgres
@in_postgres
def test_each_visit_shows_its_own_answer_files_and_changes(gateway, saved):  # noqa: F811
    gateway.answers += [read("README.md", "missing.md"), read("src/app.py", "README.md"), CORRECTION]
    gateway.review_answers = [REJECTED, APPROVED]
    cli.main()
    found = details(newest_run())
    assert [step for step, _ in found] == [
        "read", "code", "check", "review", "code", "check", "review", "publish",
    ]  # fmt: skip
    issue, first, check, rejected, second, _, approved, publish = [step for _, step in found]

    assert gateway.issue["title"] in texts(issue.output)["Text of the issue"]
    assert issue.first_message is None

    assert first.files == ["README.md"]
    assert first.first_message == 1
    assert "Instructions of the agent" in texts(first.input)
    assert "<problems>" not in texts(first.input)["Task for the model"]
    [change] = first.changes
    assert change.path == "README.md"
    assert "+Run `python src/app.py`." in change.diff.splitlines()
    # The agent answers with edits, and the next step makes the file.
    assert check.changes == first.changes

    assert "- `README.md`:" in texts(rejected.output)["Problems"]
    # A file that does not exist was not read, and one that was read again appears once.
    assert second.files == ["README.md", "src/app.py"]
    assert "<problems>" in texts(second.input)["Task for the model"]
    # Only what is new in the correction.
    assert "-Run `python src/app.py`." in second.changes[0].diff.splitlines()
    assert texts(approved.output) == {"Result": "Approved, without problems."}

    # The whole change, from the files of the repository.
    assert "+Run `uv run src/app.py`." in publish.changes[0].diff.splitlines()
    assert "python src" not in publish.changes[0].diff
    assert texts(publish.output) == {"Pull request": "https://github.com/me/app/pull/50"}


@needs_postgres
@in_postgres
def test_the_calls_of_a_team(gateway, saved, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("docs-writer"), call("coder", "Write the command."), DONE]
    gateway.answers = [NOTHING] * 2 + [read("README.md"), PROPOSAL]
    cli.main()
    found = details(newest_run())
    assert [step for step, _ in found][4:8] == ["build", "build/coder", "check", "build"]
    _, first, failed, nothing, second, coder, checked, ended, *_ = [step for _, step in found]
    assert texts(first.output)["Chose"] == "docs-writer"
    assert "It did not finish" in texts(failed.output)["Result"]
    assert failed.changes == nothing.changes == []
    assert "did not finish" in texts(nothing.output)["Result"]
    assert texts(second.output) == {
        "Chose": "coder", "Reason": "It is for coder.", "Task": "Write the command.",
    }  # fmt: skip
    assert "Write the command." in texts(coder.input)["Task for the model"]
    assert [change.path for change in coder.changes] == ["README.md"] == [one.path for one in checked.changes]
    assert texts(ended.output) == {"The work of the team ended": "The criteria are met."}


@needs_postgres
@in_postgres
def test_a_step_that_failed_shows_what_it_received(gateway, saved, capsys):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    step, publish = details(run_id)[-1]
    assert step == "publish"
    assert texts(publish.input)
    assert publish.output == []


@needs_postgres
@in_postgres
def test_an_answer_belongs_to_its_plan(gateway, waiting, monkeypatch):  # noqa: F811
    assert details(waiting)[-1][1].output == []
    gateway.say("me", f"/reject {code(gateway)} Use another title")
    gateway.plan_answers = [read("src/app.py"), PLAN]
    continue_run(monkeypatch, waiting)
    gateway.say("me", f"/approve {code(gateway)}")
    continue_run(monkeypatch, waiting)
    found = details(waiting)
    plans = [step for name, step in found if name == "plan"]
    assert [plan.files for plan in plans] == [["README.md"], ["src/app.py"]]
    answers = [step.output[0] for name, step in found if name == "approve"]
    assert [answer.title for answer in answers] == ["Rejected", "Approved"]
    assert "Use another title" in answers[0].text


@needs_postgres
@in_postgres
def test_a_deleted_conversation_leaves_the_result(gateway, saved):  # noqa: F811
    cli.main()
    run_id = newest_run()
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute("DELETE FROM conversation_events WHERE run_id = %s", (run_id,))
    step = details(run_id)[1][1]
    assert step.first_message is None
    assert step.files == []
    assert step.output
    assert step.changes


def test_a_run_that_does_not_match_its_state_shows_nothing():
    state = {"version": STATE_VERSION, "number": 12, "repo": "me/app"}
    assert describe_step(["read"], [Moment("read", state)], []).input
    # It started before its steps were recorded, so the first record is not its first step.
    assert describe_step(["code"], [Moment("read", state), Moment("code", state)], []).input == []
    # Another version of the program wrote it.
    assert describe_step(["read"], [Moment("read", {**state, "version": 1})], []).input == []
    # It ended before it saved anything.
    assert describe_step(["read"], [], []).input == []


def test_a_run_from_before_the_files_still_shows_its_steps():
    old = {"version": 3, "number": 12, "repo": "me/app", "plan_first": False}
    assert describe_step(["read"], [Moment("read", old)], []).input


def test_a_step_without_a_description_does_not_fail():
    state = {"version": STATE_VERSION}
    found = describe_step(["announce"], [Moment("announce", state), Moment(None, state)], [])
    assert (found.input, found.output, found.changes) == ([], [], [])


@needs_postgres
@in_postgres
def test_the_api_answers_about_one_step(gateway, saved, server):  # noqa: F811
    server.database_url = DATABASE_URL
    # The API hides a key even when the record is from before the key.
    gateway.issue["body"] = "Use sk-virtual-coder"
    cli.main()
    run_id = newest_run()
    found = server.get(f"/api/runs/{run_id}/steps/1")
    assert "Text of the issue" in json.dumps(found["output"])
    assert "sk-virtual-coder" not in json.dumps(found)
    assert server.get(f"/api/runs/{run_id}/steps/2")["files"] == ["README.md"]
    for path, status in ((f"{run_id}/steps/99", 404), (f"{run_id}/steps/0", 422), ("9-zz/steps/1", 404)):
        assert server.ask(f"/api/runs/{path}") == status


@needs_postgres
def test_the_details_cannot_change_a_record():
    with (
        open_runs(DATABASE_URL, lambda keys: ()) as runs,
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
    ):
        runs.connection.execute("DELETE FROM checkpoints")


@needs_postgres
def test_an_error_of_the_database_is_explained(monkeypatch):
    with open_runs(DATABASE_URL, lambda keys: ()) as runs:
        runs.connection.close()
        with pytest.raises(ServiceError, match="cannot read the runs"):
            runs.details("12-a", 1)
