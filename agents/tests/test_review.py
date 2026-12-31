"""Send a change back to the coder, with a reviewer that gives the answers of each test."""

import json

import pytest
from platform_agent import cli, spending
from platform_agent.guardrails import MAX_REVIEWS
from test_checkpoints import continue_run, saved, stop  # noqa: F401 - a fixture
from test_run import APPROVED, COMMENT, PROPOSAL, README, gateway, read  # noqa: F401 - a fixture

COMMAND = {"file": "README.md", "reason": "The command does not install anything."}
REJECTED = {"approved": False, "problems": [COMMAND]}


def correction(old, new, summary="Correct the command."):
    change = {**README, "reason": "Correct it.", "edits": [{"old": old, "new": new}]}
    return {"title": "docs: correct the command", "summary": summary, "changes": [change]}


CORRECTION = correction("python src/app.py", "uv run src/app.py")
NO_CHANGE = {"title": "docs: change nothing", "summary": "Nothing to install.", "changes": []}


def published(gateway):  # noqa: F811
    [pull] = gateway.pulls
    return pull["body"], gateway.commits[gateway.branches[pull["branch"]]]


def test_a_problem_goes_back_to_the_coder(gateway):  # noqa: F811
    gateway.answers += [read("README.md"), CORRECTION]
    gateway.review_answers = [REJECTED, APPROVED]
    cli.main()

    # The coder receives the problem and the change, and reads the file with the change in it.
    assert "<problems>\n- `README.md`: The command does not" in gateway.prompts[2]
    assert "+Run `python src/app.py`." in gateway.prompts[2]
    assert "Run `python src/app.py`." in gateway.prompts[3]

    # The reviewer receives the whole change, what it said before and the answer.
    first, second = (request["messages"][-1]["content"] for request in gateway.review_requests)
    assert "+Run `python src/app.py`." in first
    assert "<previous_review>" not in first
    assert "+Run `uv run src/app.py`." in second
    assert "-# Demo" not in second
    assert "<previous_review>\n- `README.md`: The command does not" in second
    assert "<answer>\nCorrect the command.\n</answer>" in second

    body, files = published(gateway)
    assert files["README.md"] == "# Demo\n\nRun `uv run src/app.py`.\n"
    assert gateway.writes.count("push_files") == 1
    assert gateway.pulls[0]["title"] == PROPOSAL["title"]
    assert "Approved in round 2." in body
    assert "**Problems of round 1:**\n\n- `README.md`: The command does not install" in body
    assert "**Answer of the agent:** Correct the command." in body
    assert body.count("| coder |") == body.count("| reviewer |") == 2
    assert "| **Whole run** | | | 6 | | US$ 0.0150 |" in body
    assert "A person has to review it." in body


def test_the_rounds_end_and_the_open_problems_are_in_the_pull_request(gateway):  # noqa: F811
    texts = ["python src/app.py", "one", "two", "three", "four"]
    for old, new in zip(texts, texts[1:], strict=False):
        gateway.answers += [read("README.md"), correction(old, new)]
    gateway.review_answers = [REJECTED] * 10
    cli.main()
    assert len(gateway.review_requests) == MAX_REVIEWS
    body, files = published(gateway)
    assert "Run `two`." in files["README.md"]
    assert "**Problems that are still open:**\n\n- `README.md`: The command" in body
    assert "Approved" not in body


def test_the_coder_can_disagree(gateway):  # noqa: F811
    gateway.answers.append(NO_CHANGE)
    gateway.review_answers = [REJECTED]
    cli.main()
    # The same change is not reviewed again. The person decides.
    assert len(gateway.review_requests) == 1
    body, files = published(gateway)
    assert "Run `python src/app.py`." in files["README.md"]
    assert "**Problems that are still open:**" in body
    assert "**Answer of the agent:** Nothing to install." in body


def test_a_correction_that_undoes_everything_publishes_nothing(gateway):  # noqa: F811
    gateway.commits["c0"]["README.md"] = "# Demo\n"
    gateway.answers += [read("README.md"), correction("\n\nRun `python src/app.py`.\n", "")]
    gateway.review_answers = [REJECTED]
    cli.main()
    assert gateway.writes == []


def test_a_correction_that_fails_does_not_lose_the_change(gateway):  # noqa: F811
    blocked = {**CORRECTION, "changes": [{**README, "path": ".github/x.yml"}]}
    gateway.answers += [blocked] * 3
    gateway.review_answers = [REJECTED]
    cli.main()
    body, files = published(gateway)
    assert "Run `python src/app.py`." in files["README.md"]
    assert "The correction did not finish" in body
    assert "**Problems that are still open:**" in body


def test_a_review_that_fails_does_not_lose_the_change(gateway):  # noqa: F811
    gateway.review_answers = [{"approved": False, "problems": []}] * 2
    cli.main()
    body, _ = published(gateway)
    assert "**The last review did not finish:** the model gave no valid answer in 2 attempts" in body
    assert "Approved" not in body


@pytest.mark.parametrize("reason", ["Ask @somebody.", "This closes #1.", "Hidden \u202e text."])
def test_the_problems_follow_the_rules_of_the_pull_request(gateway, reason):  # noqa: F811
    bad = {"approved": False, "problems": [{"file": "README.md", "reason": reason}]}
    gateway.review_answers = [bad, APPROVED]
    cli.main()
    assert "Rejected: the plan" in gateway.review_requests[1]["messages"][-1]["content"]
    assert "Approved in round 1." in published(gateway)[0]


def test_a_correction_starts_only_if_the_run_can_pay_for_it(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spending, "MAX_RUN_COST", 0.5)
    gateway.review_answers = [REJECTED]
    cli.main()
    assert len(gateway.prompts) == 2
    assert "**Problems that are still open:**" in published(gateway)[0]


def test_a_dry_run_also_corrects_and_writes_nothing(gateway, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    gateway.answers += [read("README.md"), CORRECTION]
    gateway.review_answers = [REJECTED, APPROVED]
    cli.main()
    assert gateway.writes == []
    printed = capsys.readouterr().out
    assert printed.count("Dry run: nothing was written") == 1
    assert "+Run `uv run src/app.py`." in printed


def test_the_reviewer_knows_the_comments_of_the_person(gateway):  # noqa: F811
    cli.main()
    gateway.threads = [
        {
            "is_resolved": False,
            "is_outdated": False,
            "comments": [{**COMMENT, "body": "Say which version.", "line": 1}],
        }
    ]
    gateway.answers = [read("README.md"), correction("python src/app.py", "python3.13 src/app.py")]
    cli.main()
    task = gateway.review_requests[-1]["messages"][-1]["content"]
    assert "is_update: true" in task
    assert "Say which version." in task


def test_a_run_that_stops_in_a_correction_continues_there(gateway, saved, capsys, monkeypatch):  # noqa: F811
    refused = (401, {"message": "Invalid key"})
    gateway.before_answer = {3: lambda: gateway.model_errors.append(refused)}
    gateway.answers += [read("README.md"), CORRECTION]
    gateway.review_answers = [REJECTED, APPROVED]
    run_id = stop(capsys, "Invalid key")
    gateway.answers = [read("README.md"), CORRECTION]
    continue_run(monkeypatch, run_id)
    assert "from the step 'code'" in capsys.readouterr().out
    body, files = published(gateway)
    assert "uv run" in files["README.md"]
    assert "Approved in round 2." in body


def test_the_answer_of_the_reviewer_has_only_the_verdict(gateway):  # noqa: F811
    cli.main()
    [request] = gateway.review_requests
    assert json.dumps(request["response_format"]).count('"approved"') >= 1
    assert {tool["function"]["name"] for tool in request["tools"]} == {
        "get_repository_tree",
        "get_file_contents",
    }
