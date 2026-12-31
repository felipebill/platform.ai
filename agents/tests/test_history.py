"""When each step started, how it ended, and how many times it was tried.

The tests with Postgres need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

from uuid import uuid4

import pytest
from platform_agent import cli, graph
from platform_agent.errors import Cancelled, ServiceError
from platform_agent.history import RunHistory, open_history
from platform_agent.pipeline import load_pipeline
from test_approval import code, waiting  # noqa: F401 - a fixture
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_run import SIMPLE, gateway  # noqa: F401 - a fixture

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")


class Pause(Exception):  # noqa: N818 - it is not an error
    pass


@pytest.fixture
def history():
    with open_history(DATABASE_URL) as history:
        history.connection.execute("DELETE FROM step_visits WHERE run_id = '12-a'")
        history.connection.execute("DELETE FROM runs WHERE run_id = '12-a'")
        history.start_run("12-a", "Me/App", 12, "coder", SIMPLE, dry_run=False)
        yield history


def rows(history):
    query = """
        SELECT step, state, attempts, error, ended_at IS NOT NULL FROM step_visits
        WHERE run_id = '12-a' ORDER BY id
    """
    return history.connection.execute(query).fetchall()


def attempt(run, step, error=None):
    try:
        with run.step(step, Pause):
            if error:
                raise error
    except BaseException as raised:
        assert raised is error  # noqa: PT017 - the error of the step is the one that goes on


def test_a_complete_run_records_its_steps(gateway):  # noqa: F811
    cli.main()
    assert [row[1:] for row in gateway.history.steps] == [
        [step, "done", ""] for step in ("read", "code", "check", "review", "publish")
    ]
    [run_id] = gateway.history.finished
    assert gateway.history.titles == {run_id: gateway.issue["title"]}


def test_a_failed_run_says_where_and_why_and_is_not_finished(gateway, capsys):  # noqa: F811
    gateway.failing_tool = "create_branch"
    stop(capsys, "GitHub is down")
    _, step, state, error = gateway.history.steps[-1]
    assert (step, state) == ("publish", "failed")
    assert "GitHub is down" in error
    assert not gateway.history.finished


def test_a_run_that_waits_for_a_person_is_not_finished(waiting, gateway):  # noqa: F811
    if gateway.history.steps:
        _, step, state, _ = gateway.history.steps[-1]
        assert not gateway.history.finished
    else:
        with open_history(DATABASE_URL) as history:
            query = """
                SELECT step, state FROM step_visits JOIN runs USING (run_id)
                WHERE run_id = %s AND finished_at IS NULL ORDER BY id DESC LIMIT 1
            """
            step, state = history.connection.execute(query, (waiting,)).fetchone()
    assert (step, state) == ("approve", "waiting")


def test_no_step_goes_to_itself():
    """`start_step` depends on it to tell an attempt from a new visit."""
    for path in cli.PIPELINES_DIR.glob("*.yaml"):
        drawn = graph.build(load_pipeline(cli.PIPELINES_DIR, path.stem)).get_graph()
        assert all(edge.source != edge.target for edge in drawn.edges)


@needs_postgres
def test_each_visit_has_its_attempts(history):
    run = RunHistory(history, "12-a", str)
    attempt(run, "read")
    attempt(run, "code", ServiceError("no answer"))
    attempt(run, "code")
    attempt(run, "check")
    attempt(run, "code")
    assert rows(history) == [
        ("read", "done", 1, "", True),
        ("code", "done", 2, "no answer", True),
        ("check", "done", 1, "", True),
        ("code", "done", 1, "", True),
    ]


@needs_postgres
def test_to_look_for_an_answer_again_is_not_an_attempt(history):
    run = RunHistory(history, "12-a", str)
    attempt(run, "approve", Pause())
    attempt(run, "approve", Pause())
    assert rows(history) == [("approve", "waiting", 1, "", False)]
    attempt(run, "approve")
    assert rows(history) == [("approve", "done", 1, "", True)]


@needs_postgres
@pytest.mark.parametrize(
    ("error", "state", "text"),
    [
        (Cancelled("the run was cancelled"), "cancelled", "the run was cancelled"),
        (KeyboardInterrupt(), "stopped", ""),
        (ValueError(), "failed", "ValueError"),
    ],
)
def test_how_a_step_ended(history, error, state, text):
    attempt(RunHistory(history, "12-a", str), "code", error)
    assert rows(history) == [("code", state, 1, text, True)]


@needs_postgres
def test_the_time_is_of_all_the_attempts(history):
    for seconds in (2, 3):
        history.end_step(history.start_step("12-a", "code"), "failed", seconds, "no answer")
    query = "SELECT seconds FROM step_visits WHERE run_id = '12-a'"
    assert history.connection.execute(query).fetchone() == (5,)


@needs_postgres
def test_an_old_attempt_does_not_end_the_new_one(history):
    old = history.start_step("12-a", "code")
    new = history.start_step("12-a", "code")
    history.end_step(old, "failed", 1, "lost its lock")
    assert rows(history) == [("code", "running", 2, "", False)]
    history.end_step(new, "done", 1, "")
    assert rows(history) == [("code", "done", 2, "", True)]


@needs_postgres
def test_an_error_has_no_key(history):
    run = RunHistory(history, "12-a", lambda text: text.replace("sk-secret", "[hidden]"))
    attempt(run, "code", ServiceError("the key sk-secret is wrong"))
    assert rows(history)[0][3] == "the key [hidden] is wrong"


@needs_postgres
def test_a_configuration_is_recorded_once(history):
    run_id = f"1-{uuid4().hex[:8]}"
    for hash_ in ("aaa", "aaa", "bbb"):
        history.save_configuration(run_id, f"{run_id}{hash_}", {"flow": hash_})
    assert history.configurations_of(run_id) == [f"{run_id}aaa", f"{run_id}bbb"]
    assert history.configuration(f"{run_id}bbb") == {"flow": "bbb"}
    assert history.configuration("missing") is None
