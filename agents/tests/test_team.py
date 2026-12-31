"""A supervisor and its team: who it can call, when it stops, and what a run does with the results."""

import pytest
from platform_agent import cli
from platform_agent.errors import AgentError
from platform_agent.github import Issue
from platform_agent.guardrails import ALLOWED_TOOLS
from platform_agent.pipeline import as_saved, load_pipeline, read_pipeline
from platform_agent.supervisor import Choice, check_choice, supervisor_task
from test_checkpoints import continue_run, saved, stop  # noqa: F401 - a fixture
from test_gates import APPROVE, HIERARCHY, INSIDE, NOTES, REVIEW, SMALL, TEAM, code_of, make
from test_pipeline import NOTHING, changed, names, pipelines  # noqa: F401 - a fixture
from test_review import CORRECTION, REJECTED
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture

WITH_TEAM = make(TEAM, {**REVIEW, "back_to": "build"})
DOCUMENTED = {"title": "docs: add notes", "summary": "Add notes.", "changes": [NOTES]}
DONE = {"agent": "done", "task": "", "reason": "The criteria are met."}
CALL_CODER = ["build", "build/coder", "check"]
CALL_WRITER = ["build", "build/docs-writer", "check"]


def call(agent, task="Do your part."):
    return {"agent": agent, "task": task, "reason": f"It is for {agent}."}


def asked(gateway, number):  # noqa: F811
    """What the supervisor received in one of its calls."""
    return gateway.choice_requests[number]["messages"][-1]["content"]


def test_the_supervisor_chooses_who_works(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder", "Write the command."), call("docs-writer", "Write notes."), DONE]
    gateway.answers = [read("README.md"), PROPOSAL, DOCUMENTED]
    cli.main()
    assert names(gateway) == ["read", *CALL_CODER, *CALL_WRITER, "build", "review", "publish"]

    assert "calls_left: 3" in asked(gateway, 0)
    assert "- docs-writer: Improves repository documentation" in asked(gateway, 0)
    assert "calls_left: 1" in asked(gateway, 2)
    assert '<result agent="coder">\nTask: Write the command.\n\nAdd a section.' in asked(gateway, 2)
    assert "Changed files: notes.md" in asked(gateway, 2)
    # Only the result, and never what the agent read or wrote.
    assert "python src/app.py" not in asked(gateway, 2)
    prompts = [prompt for prompt in gateway.prompts if "<issue" in prompt]
    assert "<assignment>\nWrite the command.\n</assignment>" in prompts[0]
    assert "<assignment>\nWrite notes.\n</assignment>" in prompts[1]
    assert "<changes>" in prompts[1]

    [pull] = gateway.pulls
    assert {"notes.md"} <= gateway.commits[gateway.branches[pull["branch"]]].keys()
    assert "👥 Team `build`" in pull["body"]
    assert "- `coder`, 1 changed file: It is for coder.\n- `docs-writer`, 1 changed file: " in pull["body"]
    assert "- End: The criteria are met." in pull["body"]
    # The cost of each one is apart.
    spent = [agent for _, agent, *_ in gateway.model_calls.rows]
    assert spent == ["lead", "coder", "coder", "lead", "docs-writer", "lead", "reviewer"]
    assert all(f"| {name} | " in pull["body"] for name in ("lead", "coder", "docs-writer"))


def test_the_supervisor_has_its_own_key_and_only_reads(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [read("README.md"), call("coder"), DONE]
    cli.main()
    for request in gateway.choice_requests:
        assert {tool["function"]["name"] for tool in request["tools"]} <= ALLOWED_TOOLS
    keys = {key for key, body in gateway.keys_seen if body in gateway.choice_requests}
    others = {key for key, body in gateway.keys_seen if body in gateway.requests}
    assert len(keys) == 1
    assert not keys & others


def test_a_name_that_is_not_in_the_team_is_refused(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("reviewer"), call("coder"), DONE]
    cli.main()
    assert "'reviewer' is not in the team. Choose coder, docs-writer or done" in asked(gateway, 1)
    assert names(gateway) == ["read", *CALL_CODER, "build", "review", "publish"]


def test_the_supervisor_is_not_asked_after_its_last_call(gateway, pipelines):  # noqa: F811
    pipelines(changed(WITH_TEAM, build={"max_calls": 2}))
    gateway.choices = [call("coder"), call("coder")]
    gateway.answers = [read("README.md"), PROPOSAL, NOTHING]
    cli.main()
    assert names(gateway) == ["read", *CALL_CODER, *CALL_CODER, "review", "publish"]
    assert "- End: The team used all its 2 calls." in gateway.pulls[0]["body"]


def test_an_agent_that_does_not_finish_is_a_result(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder"), call("docs-writer"), DONE]
    # Without a change, and nobody made one before it.
    gateway.answers = [NOTHING] * 3 + [DOCUMENTED]
    cli.main()
    assert "It did not finish: the model gave no valid answer in 3 attempts" in asked(gateway, 1)
    [pull] = gateway.pulls
    assert pull["title"] == DOCUMENTED["title"]
    assert "- `coder`, did not finish: It is for coder." in pull["body"]


def test_a_team_that_made_nothing_stops_the_run(gateway, pipelines):  # noqa: F811
    pipelines(changed(WITH_TEAM, build={"max_calls": 1}))
    gateway.choices = [call("coder")]
    gateway.answers = [NOTHING] * 3
    with pytest.raises(SystemExit, match="`build`: the team made no change. The team used its only call."):
        cli.main()
    assert names(gateway) == ["read", *CALL_CODER, "stop"]
    assert gateway.writes == gateway.review_requests == []


def test_a_supervisor_that_does_not_finish_keeps_the_change(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder"), call("nobody"), call("nobody")]
    cli.main()
    assert names(gateway) == ["read", *CALL_CODER, "build", "review", "publish"]
    assert "- End: The supervisor did not finish: " in gateway.pulls[0]["body"]


def test_a_supervisor_that_does_not_finish_and_has_no_change(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [DONE, DONE]
    with pytest.raises(SystemExit, match="nobody worked yet"):
        cli.main()
    assert gateway.writes == []


def test_the_problems_of_a_review_go_to_the_supervisor(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder"), DONE, call("coder", "Correct the command."), DONE]
    gateway.answers = [read("README.md"), PROPOSAL, read("README.md"), CORRECTION]
    gateway.review_answers = [REJECTED]
    cli.main()
    assert names(gateway) == ["read", *[*CALL_CODER, "build", "review"] * 2, "publish"]
    assert "<problems>" in asked(gateway, 2)
    # It starts to count again, and what happened before the review is not there.
    assert "calls_left: 3" in asked(gateway, 2)
    assert "<result" not in asked(gateway, 2)
    # Also while the team is at work, so that the second agent of a correction knows them.
    assert "<problems>" in asked(gateway, 3)
    correction = [prompt for prompt in gateway.prompts if "<issue" in prompt][1]
    assert "<problems>" in correction
    assert "<assignment>\nCorrect the command.\n</assignment>" in correction
    assert f"<answer>\n{CORRECTION['summary']}" in gateway.review_requests[1]["messages"][-1]["content"]


def test_a_supervisor_that_does_not_agree_goes_on_after_the_review(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder"), DONE, {**DONE, "reason": "Nothing to install."}]
    gateway.review_answers = [REJECTED]
    cli.main()
    assert names(gateway)[-3:] == ["review", "build", "publish"]
    assert "**Answer of the agent:** Nothing to install." in gateway.pulls[0]["body"]


def test_a_supervisor_cannot_skip_a_rule_or_a_person(gateway, pipelines):  # noqa: F811
    steps = [{**step, "back_to": "build"} for step in (SMALL, REVIEW, APPROVE)]
    pipelines(make(TEAM, *steps))
    gateway.choices = [call("coder"), call("docs-writer"), DONE, DONE]
    gateway.answers = [read("README.md"), PROPOSAL, DOCUMENTED]
    with pytest.raises(SystemExit, match="`small`: the change was not accepted, after 2 rounds"):
        cli.main()
    assert names(gateway)[-4:] == ["small", "build", "small", "stop"]
    assert gateway.writes == []


def test_a_rejection_of_a_person_goes_to_the_supervisor(gateway, saved, pipelines, capsys, monkeypatch):  # noqa: F811
    pipelines(make(TEAM, {**REVIEW, "back_to": "build"}, {**APPROVE, "back_to": "build"}))
    gateway.choices = [call("coder"), DONE, DONE]
    cli.main()
    run_id = capsys.readouterr().out.split("Run ")[1].split(".")[0]
    gateway.say("me", f"/reject {code_of(gateway)} Use uv.")
    continue_run(monkeypatch, run_id)
    assert "<rejection>\nUse uv.\n</rejection>" in asked(gateway, 2)
    assert gateway.writes == []


def test_a_run_that_stops_does_not_pay_again(gateway, saved, pipelines, capsys, monkeypatch):  # noqa: F811
    pipelines(WITH_TEAM)
    gateway.choices = [call("coder"), call("docs-writer"), DONE]
    # The file of the first agent arrives, and the one of the second does not.
    gateway.answers = [read("README.md"), PROPOSAL, read("src/app.py")]
    gateway.failing_tool = "get_file_contents"
    gateway.tool_errors = [None, "GitHub is down"]
    run_id = stop(capsys, "GitHub is down")
    before = len(gateway.requests), len(gateway.choice_requests)
    assert before[1] == 2

    gateway.failing_tool = None
    gateway.answers = [DOCUMENTED]
    continue_run(monkeypatch, run_id)
    assert "from the step 'build/docs-writer'" in capsys.readouterr().out
    # Only the agent that had not ended, and the last choice.
    assert (len(gateway.requests) - before[0], len(gateway.choice_requests) - before[1]) == (1, 1)
    assert {"notes.md"} <= gateway.commits[gateway.branches[gateway.pulls[0]["branch"]]].keys()


def test_a_dry_run_ends_after_the_team(gateway, pipelines, capsys):  # noqa: F811
    pipelines(WITH_TEAM, "--dry-run")
    gateway.choices = [call("coder"), DONE]
    cli.main()
    assert "Next: coder. It is for coder." in capsys.readouterr().out
    assert gateway.writes == []


def test_the_command_cannot_choose_who_writes_in_a_team(gateway, pipelines):  # noqa: F811
    pipelines(WITH_TEAM, "--agent", "coder")
    with pytest.raises(SystemExit, match="choose them in its file"):
        cli.main()


WITH_HIERARCHY = make(HIERARCHY, {**REVIEW, "back_to": "build"})
TESTED = {"title": "test: check it", "summary": "Add a test.", "changes": [{**NOTES, "path": "tests/a.py"}]}
LEAD, INNER = "build", "build/code-lead"


def test_a_supervisor_calls_another_one(gateway, pipelines):  # noqa: F811
    pipelines(WITH_HIERARCHY)
    gateway.choices = [
        call("code-lead", "The command and its test."), call("coder", "Write the command."),
        call("test-writer", "Write the test."), call("docs-writer", "Write notes."), DONE,
    ]  # fmt: skip
    gateway.answers = [read("README.md"), PROPOSAL, TESTED, DOCUMENTED]
    cli.main()
    # The second call of the inner team is its last one, so its supervisor is not asked again.
    assert names(gateway) == [
        "read", LEAD, INNER, f"{INNER}/coder", "check", INNER, f"{INNER}/test-writer", "check",
        LEAD, "build/docs-writer", "check", LEAD, "review", "publish",
    ]  # fmt: skip
    assert "- code-lead: Leads the code and its tests" in asked(gateway, 0)
    assert "It leads a team: coder, test-writer" in asked(gateway, 0)
    assert "<assignment>\nThe command and its test.\n</assignment>" in asked(gateway, 1)
    assert "<assignment>" not in asked(gateway, 0)
    # The one above sees one result, and not who worked below.
    above = asked(gateway, 3)
    assert above.count("<result") == 1
    assert "Add a section.\n\nAdd a test.\n\nChanged files: README.md, tests/a.py" in above
    assert "calls_left: 2" in above
    assert (
        "- `code-lead`, 2 changed files: It is for code-lead.\n"
        "  - `coder`, 1 changed file: It is for coder.\n"
        "  - `test-writer`, 1 changed file: It is for test-writer.\n"
        "  - End: The team used all its 2 calls.\n"
        "- `docs-writer`, 1 changed file: It is for docs-writer.\n"
        "- End: The criteria are met."
    ) in gateway.pulls[0]["body"]


def test_the_last_calls_of_two_teams_end_together(gateway, pipelines):  # noqa: F811
    inside = {**INSIDE, "max_calls": 1}
    pipelines(changed(WITH_HIERARCHY, build={"team": [inside, "docs-writer"], "max_calls": 1}))
    gateway.choices = [call("code-lead"), call("coder")]
    cli.main()
    assert names(gateway) == ["read", LEAD, INNER, f"{INNER}/coder", "check", "review", "publish"]


def test_a_team_inside_that_made_nothing_is_a_result(gateway, pipelines):  # noqa: F811
    pipelines(WITH_HIERARCHY)
    gateway.choices = [
        call("code-lead"), call("nobody"), call("nobody"), call("docs-writer"), DONE,
    ]  # fmt: skip
    gateway.answers = [DOCUMENTED]
    cli.main()
    assert names(gateway)[1:4] == [LEAD, INNER, LEAD]
    assert "It did not finish: The supervisor did not finish: " in asked(gateway, 3)
    assert "- `code-lead`, did not finish: " in gateway.pulls[0]["body"]


def test_the_problems_of_the_agents_reach_the_supervisor_above(gateway, pipelines):  # noqa: F811
    pipelines(changed(WITH_HIERARCHY, build={"team": [{**INSIDE, "max_calls": 1}], "max_calls": 1}))
    gateway.choices = [call("code-lead"), call("coder")]
    gateway.answers = [NOTHING] * 3
    with pytest.raises(SystemExit, match="coder: the model gave no valid answer in 3 attempts"):
        cli.main()
    assert names(gateway)[-2:] == ["check", "stop"]


def test_a_stop_in_the_inner_team_is_not_paid_again(gateway, saved, pipelines, capsys, monkeypatch):  # noqa: F811
    pipelines(WITH_HIERARCHY)
    gateway.choices = [call("code-lead"), call("coder"), call("test-writer"), DONE]
    gateway.answers = [read("README.md"), PROPOSAL, read("src/app.py")]
    gateway.failing_tool = "get_file_contents"
    gateway.tool_errors = [None, "GitHub is down"]
    run_id = stop(capsys, "GitHub is down")
    gateway.failing_tool = None
    gateway.answers = [TESTED]
    choices = len(gateway.choice_requests)
    continue_run(monkeypatch, run_id)
    assert f"from the step '{INNER}/test-writer'" in capsys.readouterr().out
    assert len(gateway.choice_requests) == choices + 1


def test_the_steps_of_a_hierarchy():
    pipeline = read_pipeline(WITH_HIERARCHY)
    assert {node.name: node.called_by for node in pipeline.nodes if node.called_by} == {
        INNER: LEAD, f"{INNER}/coder": INNER, f"{INNER}/test-writer": INNER, "build/docs-writer": LEAD,
        "check": LEAD,
    }  # fmt: skip
    assert pipeline.agents == ("lead", "code-lead", "coder", "test-writer", "docs-writer", "reviewer")
    assert read_pipeline(pipeline.saved()) == as_saved(pipeline.saved()) == pipeline
    assert pipeline.saved()["steps"][0] == HIERARCHY


@pytest.mark.parametrize(
    ("inside", "message"),
    [
        ({"team": ["coder", "lead"]}, "'lead' cannot be in its own team"),
        ({"team": ["code-lead"]}, "'code-lead' cannot be in its own team"),
        ({"team": [{"agent": "third", "team": ["coder"], "max_calls": 1}]}, "more than 2 supervisors"),
        ({"team": []}, "code-lead: team: expected a list of agents"),
        ({"max_calls": 9}, "code-lead: max_calls: must be between 1 and 8"),
        ({"tools": []}, "'tools': unknown field"),
        ({"agent": "docs-writer"}, "'docs-writer' is repeated"),
        ({"agent": "done"}, "is what a supervisor answers"),
    ],
)
def test_a_hierarchy_that_is_not_valid(inside, message):
    with pytest.raises(AgentError, match=message):
        read_pipeline(changed(WITH_HIERARCHY, build={"team": [{**INSIDE, **inside}, "docs-writer"]}))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"team": None}, "team: required field is missing"),
        ({"team": []}, "team: expected a list of agents"),
        ({"team": "coder"}, "team: expected a list of agents"),
        ({"team": [1]}, "team: expected up to 40 lowercase"),
        ({"team": ["coder", "coder"]}, "'coder' is repeated"),
        ({"team": ["coder", "lead"]}, "'lead' cannot be in its own team"),
        ({"team": ["done"]}, "is what a supervisor answers"),
        ({"max_calls": None}, "max_calls: required field is missing"),
        ({"max_calls": True}, "max_calls: expected an integer"),
        ({"max_calls": 0}, "max_calls: must be between 1 and 8"),
        ({"max_calls": 9}, "max_calls: must be between 1 and 8"),
        ({"writes": "plan"}, "a team can only write a change"),
    ],
)
def test_a_team_that_is_not_valid(fields, message):
    with pytest.raises(AgentError, match=message):
        read_pipeline(changed(WITH_TEAM, build=fields))


def test_a_saved_team_is_the_same():
    pipeline = read_pipeline(WITH_TEAM)
    assert read_pipeline(pipeline.saved()) == as_saved(pipeline.saved()) == pipeline
    assert pipeline.saved()["steps"][0] == TEAM


def test_the_pages_know_who_called_each_agent():
    nodes = {node.name: node.called_by for node in read_pipeline(WITH_TEAM).nodes}
    assert nodes == {
        "read": None, "build": None, "build/coder": "build", "build/docs-writer": "build", "check": "build",
        "review": None, "publish": None, "stop": None,
    }  # fmt: skip


def test_the_file_of_the_repository():
    pipeline = load_pipeline(cli.PIPELINES_DIR, "with-team")
    assert pipeline.agents == ("lead", "coder", "docs-writer", "reviewer")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"task": " "}, "the task is empty"),
        ({"reason": ""}, "the reason is empty"),
        ({"reason": "Ask @somebody."}, "mentions a user"),
        ({"reason": "x" * 501}, "the reason has 501 characters"),
        ({"task": "x" * 4001}, "the task has 4001 characters"),
    ],
)
def test_a_choice_that_is_not_valid(fields, message):
    with pytest.raises(AgentError, match=message):
        check_choice(Choice(**{**call("coder"), **fields}), ("coder",), may_end=True)


def test_the_text_of_the_supervisor_on_an_update():
    issue = Issue(12, "Title", "Body", "open", "me", frozenset({"agent"}))
    task = supervisor_task(issue, team={"coder": "Writes\ncode"}, calls_left=1, is_update=True)
    assert "is_update: true" in task
    assert "- coder: Writes code" in task
    assert "<changed_files>" not in task
