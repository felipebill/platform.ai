"""Continue from the pages a run that stopped, and the worker that takes it.

The tests need TEST_DATABASE_URL and TEST_REDIS_URL. The CI sets them.
"""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from platform_agent import cli, continuing, worker
from platform_agent.answers import open_answers
from platform_agent.attempts import open_requests
from platform_agent.continuing import continue_from_page, read_stop
from platform_agent.errors import NotWaitingError, TemporaryError
from platform_agent.runs import open_runs
from platform_agent.status import read_queue
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_locks import REDIS_URL, client  # noqa: F401 - a fixture
from test_run import gateway  # noqa: F401 - a fixture
from test_source import requests  # noqa: F401 - a fixture
from test_worker import work  # noqa: F401 - a fixture

pytestmark = [
    pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set"),
    pytest.mark.parametrize("saved", ["postgres"], indirect=True),
]
TABLES = (
    "requests", "cancellations", "runs", "step_visits", "run_times", "model_calls", "conversation_events",
    "github_writes", "checkpoints", "checkpoint_blobs", "checkpoint_writes",
)  # fmt: skip


class Page:
    """The page of one run, with a list in the place of Kafka."""

    def __init__(self):
        self.run_id = None
        self.queue = []
        self.is_down = False

    def publish_waiting(self, answers):
        if self.is_down:
            raise TemporaryError("Kafka does not answer")
        while answers.requests.publish_next(self.queue.append):
            pass

    def read(self):
        """The state of the run and its stop."""
        with open_runs(DATABASE_URL, lambda keys: ()) as runs:
            run = runs.find(self.run_id)[0]
            return run.state, read_stop(runs, run)

    def click(self, code=None):
        code = code or self.read()[1].code
        with open_runs(DATABASE_URL, lambda keys: ()) as runs, open_answers(DATABASE_URL) as answers:
            return continue_from_page(runs, answers, self.publish_waiting, self.run_id, code).is_new


@pytest.fixture(autouse=True)
def without_waiting(monkeypatch):
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.05)


@pytest.fixture
def page(saved, work):  # noqa: F811
    """Another test can have left the same run."""
    env = {"PLATFORM_DATABASE_URL": DATABASE_URL}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli.api, "serve", lambda *_: None)
        # Creates the tables.
        cli.serve_ui(env, 4100)
    with psycopg.connect(DATABASE_URL) as connection:
        for table in TABLES:
            connection.execute(f"DELETE FROM {table}")  # noqa: S608
    with open_requests(DATABASE_URL) as found:
        found.add(work, "12-a")
        found.publish_next(lambda _: None)
    page = Page()
    page.run_id = "12-a"
    return page


@pytest.fixture
def failed(page, gateway):  # noqa: F811
    """A task that the workers gave up on, when they had to publish."""
    gateway.failing_tool = "create_branch"
    cli.main()
    gateway.failing_tool = None
    return page


@pytest.fixture
def in_terminal(page, gateway, capsys, monkeypatch):  # noqa: F811
    """A run that a person started, and that failed in the same step."""
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute("DELETE FROM requests")
    monkeypatch.setattr("sys.argv", ["platform-agent", "run", "--repo", "me/app", "--issue", "12"])
    gateway.failing_tool = "create_branch"
    page.run_id = stop(capsys, "GitHub is down")
    gateway.failing_tool = None
    return page


def test_a_click_continues_from_the_step_that_failed(failed, gateway, work):  # noqa: F811
    prompts = len(gateway.prompts)
    state, found = failed.read()
    assert (state, found.step, found.problem) == ("failed", "publish", "")
    assert failed.click()
    assert failed.queue == [work]
    assert failed.read() == ("waiting", None)
    cli.main()
    assert failed.read() == ("finished", None)
    assert len(gateway.pulls) == 1
    # The steps that ended did not run, nor pay, again.
    assert len(gateway.prompts) == prompts


def test_the_page_of_the_queue_has_the_same_code(failed):
    with open_runs(DATABASE_URL, lambda keys: ()) as runs:
        [task] = read_queue(runs.connection, runs.find_held, 10).tasks
    assert (task.state, task.stop, task.step) == ("failed", failed.read()[1].code, "publish")
    assert failed.click(task.stop)


def test_two_clicks_continue_it_once(failed):
    code = failed.read()[1].code
    with ThreadPoolExecutor() as threads:
        clicks = list(threads.map(lambda _: failed.click(code), range(6)))
    assert sorted(clicks) == [*[False] * 5, True]
    assert len(failed.queue) == 1


def test_an_old_page_does_not_continue_another_stop(failed, gateway):  # noqa: F811
    old = failed.read()[1].code
    assert failed.click()
    gateway.failing_tool = "create_branch"
    cli.main()
    state, found = failed.read()
    assert state == "failed"
    assert found.code != old
    assert not failed.click(old)
    assert failed.read()[0] == "failed"
    assert failed.click()


def test_a_click_is_kept_when_kafka_is_down(failed):
    failed.is_down = True
    assert failed.click()
    assert failed.queue == []
    # The source publishes it later.
    assert failed.read()[0] == "waiting"


def test_a_run_of_a_terminal_continues_in_a_worker(in_terminal, gateway, monkeypatch):  # noqa: F811
    prompts = len(gateway.prompts)
    code = in_terminal.read()[1].code
    with ThreadPoolExecutor() as threads:
        assert sorted(threads.map(lambda _: in_terminal.click(code), range(6))) == [*[False] * 5, True]
    [event] = in_terminal.queue

    class OneTask:
        def __init__(self, run, reject, stop, **_):
            self.run = run

        def work(self):
            assert self.run(event)

    monkeypatch.setattr(cli, "Worker", OneTask)
    monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
    cli.main()
    assert in_terminal.read() == ("finished", None)
    assert len(gateway.pulls) == 1
    assert len(gateway.prompts) == prompts


def test_a_run_that_continued_in_the_terminal_needs_nothing(in_terminal, monkeypatch):
    code = in_terminal.read()[1].code
    continue_run(monkeypatch, in_terminal.run_id)
    assert not in_terminal.click(code)
    assert in_terminal.queue == []


def test_a_refused_run_has_no_button(page, gateway):  # noqa: F811
    gateway.issue["labels"] = []
    cli.main()
    state, found = page.read()
    assert state == "failed"
    assert found.problem.startswith("The guardrails refused it.")
    assert found.command == "platform-agent send-back 12-a"
    with pytest.raises(NotWaitingError, match="guardrails refused it"):
        page.click()
    assert page.queue == []


@pytest.mark.parametrize(
    ("change", "problem", "command"),
    [
        ("UPDATE step_visits SET cause = 'no budget' WHERE step = 'publish'", "no budget", "send-back"),
        (
            "UPDATE step_visits SET step = 'check' WHERE step = 'publish'",
            "guardrails refused it",
            "send-back",
        ),
        ("UPDATE run_times SET seconds = 1800", "used all its time", ""),
        ("UPDATE runs SET dry_run = true", "dry run", "continue"),
        ("UPDATE requests SET state = 'running'", "goes on by itself", ""),
    ],
)
def test_the_page_says_why_it_cannot_continue(failed, change, problem, command):
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(change)
    _, found = failed.read()
    assert problem in found.problem
    assert found.command == (f"platform-agent {command} 12-a" if command else "")
    with pytest.raises(NotWaitingError):
        failed.click()
    assert failed.queue == []


def test_the_cost_does_not_stop_what_only_has_to_be_published(failed, monkeypatch):
    monkeypatch.setattr(continuing, "MAX_RUN_COST", 0)
    monkeypatch.setattr(continuing, "MAX_RUN_MODEL_CALLS", 1)
    _, found = failed.read()
    assert (found.problem, found.max_cost, found.max_calls) == ("", 0, 1)


@pytest.mark.parametrize(("name", "problem"), [("COST", "all its money"), ("MODEL_CALLS", "all its calls")])
def test_a_run_without_budget_has_no_button(page, gateway, monkeypatch, name, problem):  # noqa: F811
    # The model does not answer, so the step `code` has to run again.
    gateway.model_errors = [(400, {"message": "No", "type": "invalid"})] * 20
    cli.main()
    assert page.read()[1].step == "code"
    assert page.read()[1].problem == ""
    monkeypatch.setattr(continuing, f"MAX_RUN_{name}", 0)
    assert problem in page.read()[1].problem


def test_a_run_that_is_not_known(page):
    page.run_id = "99-z"
    with pytest.raises(NotWaitingError, match="there is no run"):
        page.click("0-0-0")
