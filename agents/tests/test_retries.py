"""Fail in each way, and check what is tried again and what is not."""

import re
import uuid

import pytest
from platform_agent import cli, runtime, spending
from platform_agent.errors import AgentError, ServiceError
from platform_agent.graph import RETRY
from platform_agent.reporting import failure_comment
from platform_agent.tokens import Tokens
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_review import APPROVED, REJECTED
from test_run import PROPOSAL, FakeModelCalls, gateway, read  # noqa: F401 - a fixture

BUSY = (503, {"message": "The model is busy", "type": "server_error"})
LIMITED = (429, {"message": "Rate limit reached for requests", "type": "requests"})
UNAVAILABLE = "failed to get file: GET https://api.github.com/repos/me/app/x: 502 Bad Gateway []"


def test_waits_more_than_a_minute_in_total():
    waits = [RETRY.initial_interval * RETRY.backoff_factor**n for n in range(RETRY.max_attempts - 1)]
    assert waits == [5, 15, 45]


@pytest.mark.parametrize("error", [BUSY, LIMITED])
def test_only_the_step_with_a_temporary_failure_runs_again(gateway, capsys, error):  # noqa: F811
    gateway.model_errors = [error] * 3
    cli.main()
    printed = capsys.readouterr().out
    assert printed.count("Temporary failure") == 3
    assert printed.count("Issue #12") == 1
    assert len(gateway.pulls) == 1
    assert gateway.comments == []


@pytest.mark.parametrize("error", [UNAVAILABLE, 'Get "https://api.github.com/repos/me/app/x": EOF'])
def test_github_can_fail_for_a_moment(gateway, error):  # noqa: F811
    gateway.failing_tool = "issue_read"
    gateway.tool_errors = [error, None]
    cli.main()
    assert len(gateway.pulls) == 1


def test_a_tool_is_tried_again_without_a_new_call_to_the_model(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "CALL_RETRIES", 1)
    gateway.failing_tool = "get_file_contents"
    gateway.tool_errors = [UNAVAILABLE, None]
    cli.main()
    assert len(gateway.prompts) == 2


def test_a_call_to_the_model_is_tried_again_without_starting_over(gateway, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "CALL_RETRIES", 1)
    gateway.before_answer = {1: lambda: gateway.model_errors.append(BUSY)}
    cli.main()
    assert len(gateway.prompts) == 2
    assert "Temporary failure" not in capsys.readouterr().out


def test_gives_up_and_explains_it_on_the_issue(gateway, capsys):  # noqa: F811
    gateway.model_errors = [BUSY] * 4
    run_id = stop(capsys, "The model is busy")
    assert gateway.model_errors == []
    assert gateway.writes == []
    [(token, comment)] = gateway.comments
    # The token of the run cannot write to issues.
    assert token == "Bearer ghs_comment"  # noqa: S105
    assert f"platform-agent continue {run_id}" in comment
    assert "in the step `code`" in comment
    # The text of another service stays in the terminal.
    assert "The model is busy" not in comment


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (429, {"message": "Budget has been exceeded! Current cost: 5.1", "type": "budget_exceeded"}),
        (422, {"message": "Budget has been exceeded! Current cost: 5.1", "code": "422"}),
        (429, {"message": "You exceeded your current quota", "code": "insufficient_quota"}),
        (401, {"message": "Invalid key", "type": "auth_error"}),
        (400, {"message": "Unknown parameter", "type": "invalid_request_error"}),
    ],
)
def test_a_final_error_of_the_model_stops_at_once(gateway, capsys, monkeypatch, status, error):  # noqa: F811
    monkeypatch.setattr(runtime, "CALL_RETRIES", 1)
    gateway.model_errors = [(status, error)] * 4
    stop(capsys, re.escape(error["message"]))
    assert len(gateway.model_errors) == 3
    assert len(gateway.comments) == 1
    assert ("The budget" in gateway.comments[0][1]) == (status in (422, 429))


def test_a_guardrail_is_not_tried_again(gateway, capsys):  # noqa: F811
    bad = {**PROPOSAL, "changes": [{**PROPOSAL["changes"][0], "path": ".github/x.yml"}]}
    gateway.answers = [bad] * 6
    stop(capsys, "blocked path")
    assert len(gateway.prompts) == 3
    assert "blocked path: .github/x.yml" in gateway.comments[0][1]


def test_the_attempts_share_the_limit_of_the_run(gateway, saved, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spending, "MAX_RUN_COST", 0.01)
    gateway.cost = "0.004"
    # Each attempt makes one call that is paid, and then the model fails.
    fail = lambda: gateway.model_errors.append(BUSY)  # noqa: E731
    gateway.before_answer = dict.fromkeys(range(1, 10), fail)
    gateway.answers = [read("README.md")] * 9
    run_id = stop(capsys, r"the run reached the limit of US\$ 0.01, with all attempts")
    assert len(gateway.prompts) == 3
    assert "3 calls to the model, which cost US$ 0.0120" in gateway.comments[0][1]

    # Continuing does not give it more money.
    gateway.model_errors = []
    with pytest.raises(SystemExit, match="with all attempts"):
        continue_run(monkeypatch, run_id)
    assert len(gateway.prompts) == 3


def test_the_calls_are_limited_when_the_cost_is_unknown(gateway, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spending, "MAX_RUN_MODEL_CALLS", 2)
    monkeypatch.setattr(gateway, "cost", None)
    gateway.answers = [read("README.md")] * 3
    stop(capsys, "limit of 2 calls to the model, with all attempts")


@pytest.fixture
def clock(monkeypatch):
    """The time of the run only passes when a test says so."""
    now = [0.0]
    monkeypatch.setattr(spending, "monotonic", lambda: now[0])

    def wait(minutes):
        now[0] += minutes * 60

    return wait


def test_the_time_is_checked_before_each_call(gateway, saved, clock, capsys, monkeypatch):  # noqa: F811
    gateway.before_answer = {1: lambda: clock(20), 2: lambda: clock(11)}
    gateway.answers = [read("README.md")] * 3
    run_id = stop(capsys, "limit of 30 minutes of work, with all attempts")
    assert len(gateway.prompts) == 2
    [(_, comment)] = gateway.comments
    assert "limit of 30 minutes of work" in comment
    assert "`platform-agent run --issue 12`" in comment
    assert gateway.writes == []

    # Continuing does not give it more time.
    with pytest.raises(SystemExit, match="limit of 30 minutes of work"):
        continue_run(monkeypatch, run_id)
    assert len(gateway.prompts) == 2


@pytest.mark.parametrize("answer", [APPROVED, REJECTED])
def test_nothing_is_published_after_the_time_ended(gateway, clock, capsys, answer):  # noqa: F811
    class SlowReviewer(list):
        def pop(self, *_):
            clock(31)
            return super().pop()

    gateway.review_answers = SlowReviewer([answer])
    stop(capsys, "limit of 30 minutes of work")
    assert len(gateway.review_requests) == 1
    assert gateway.pulls == gateway.writes == []
    assert "stopped in the step `publish`" in gateway.comments[0][1]


def test_a_call_that_is_tried_again_also_uses_the_time(gateway, clock, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "CALL_RETRIES", 3)
    monkeypatch.setattr("langchain.agents.middleware.model_retry.time.sleep", lambda _: clock(16))
    gateway.model_errors = [BUSY] * 4
    stop(capsys, "limit of 30 minutes of work")
    assert len(gateway.model_errors) == 2


def test_a_correction_starts_only_with_half_of_the_time(gateway, clock):  # noqa: F811
    gateway.before_answer = {len(gateway.answers): lambda: clock(16)}
    gateway.review_answers = [REJECTED]
    cli.main()
    assert len(gateway.pulls) == 1
    assert len(gateway.review_requests) == 1


def test_waiting_between_the_steps_uses_no_time(clock):
    calls = FakeModelCalls()
    budget = spending.RunBudget(calls, "12-a")
    with budget.working():
        clock(10)
    clock(60 * 24 * 3)
    # As in another process, after the answer of the person.
    budget = spending.RunBudget(calls, "12-a")
    with budget.working():
        clock(5)
        budget.check()
        clock(1)
    assert budget.seconds == calls.time("12-a") == 16 * 60


def test_a_step_that_fails_keeps_its_time(clock):
    calls = FakeModelCalls()
    with pytest.raises(AgentError, match="no"), spending.RunBudget(calls, "12-a").working():
        clock(3)
        raise AgentError("no")
    assert calls.time("12-a") == 3 * 60


@pytest.mark.parametrize("change", [{"labels": []}, {"user": {"login": "stranger"}}])
def test_never_comments_on_an_issue_that_was_not_approved(gateway, change):  # noqa: F811
    gateway.issue.update(change)
    with pytest.raises(SystemExit, match="Refused"):
        cli.main()
    assert gateway.comments == []


def test_a_failure_before_the_issue_is_checked_gets_no_comment(gateway):  # noqa: F811
    gateway.failing_tool = "list_pull_requests"
    with pytest.raises(SystemExit, match="GitHub is down"):
        cli.main()
    assert gateway.comments == []


def test_a_dry_run_gets_no_comment(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    gateway.model_errors = [(401, {"message": "Invalid key"})]
    with pytest.raises(SystemExit, match="Invalid key"):
        cli.main()
    assert gateway.comments == []


def test_the_error_of_the_run_is_shown_even_without_the_comment(gateway, capsys):  # noqa: F811
    gateway.failing_tool = "add_issue_comment"
    gateway.model_errors = [(401, {"message": "Invalid key"})]
    with pytest.raises(SystemExit, match="Invalid key"):
        cli.main()
    assert "the reason was not commented on the issue: GitHub is down" in capsys.readouterr().out


def test_the_comment_cannot_mention_anybody_or_leave_its_block():
    text = failure_comment(
        AgentError("```\n@somebody \u202e" + "x" * 900), run_id="1", step="code", calls=1, cost=0
    )
    block = re.search(r"```text\n(.*?)\n```\n", text, re.DOTALL)[1]
    assert "@somebody" in block
    assert "\u202e" not in text
    assert text.count("```") == 2
    assert len(text) < 800


@pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
def test_the_time_is_added_in_the_database():
    run_id = f"test-{uuid.uuid4()}"
    with spending.open_model_calls(DATABASE_URL) as calls:
        assert calls.time(run_id) == 0
        calls.add_time(run_id, 2.5)
        calls.add_time(run_id, 1)
        assert calls.time(run_id) == 3.5


@pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
def test_a_database_that_stops_is_explained():
    with spending.open_model_calls(DATABASE_URL) as calls:
        calls.connection.close()
        with pytest.raises(ServiceError, match="cannot record the cost"):
            calls.add("1", "coder", "model", Tokens(1), 0.1)
