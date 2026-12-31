"""The gates of a change: a person, a rule and more than one review, in any place of a pipeline."""

import re

import pytest
from platform_agent import cli
from platform_agent.change_approval import MAX_DIFF, change_comment
from platform_agent.errors import AgentError, GateStopped
from platform_agent.pipeline import load_pipeline, read_pipeline
from platform_agent.reporting import failure_comment
from platform_agent.routing import AFTER, BACK, PASSED, STOPPED, after_check, ways
from platform_agent.rules import broken
from test_checkpoints import continue_run, saved, stop  # noqa: F401 - a fixture
from test_pipeline import NOTHING, changed, names, pipelines  # noqa: F401 - a fixture
from test_review import CORRECTION, REJECTED
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture

CODE = {"name": "code", "type": "agent", "agent": "coder", "writes": "change"}
REVIEW = {
    "name": "review", "type": "review", "agent": "reviewer",
    "back_to": "code", "max_rounds": 2, "after_last": "continue",
}  # fmt: skip
SMALL = {
    "name": "small", "type": "rule", "rule": "max_files", "value": 1,
    "back_to": "code", "max_rounds": 2, "after_last": "stop",
}  # fmt: skip
APPROVE = {"name": "accept", "type": "approval", "back_to": "code", "max_rounds": 2}
NOTES = {"path": "notes.md", "action": "create", "reason": "Explain.", "content": "Notes\n", "edits": []}
TWO_FILES = {**PROPOSAL, "changes": [*PROPOSAL["changes"], NOTES]}


TEAM = {
    "name": "build", "type": "supervisor", "agent": "lead", "writes": "change",
    "team": ["coder", "docs-writer"], "max_calls": 3,
}  # fmt: skip
INSIDE = {"agent": "code-lead", "team": ["coder", "test-writer"], "max_calls": 2}
HIERARCHY = {**TEAM, "team": [INSIDE, "docs-writer"]}


def make(*steps):
    return {"name": "gates", "description": "For a test", "steps": list(steps)}


def code_of(gateway):  # noqa: F811
    return re.match(r"## 🔎 Change `([0-9a-f]{8})`", gateway.comments[-1][1])[1]


@pytest.fixture
def waiting(gateway, saved, pipelines, capsys):  # noqa: F811
    """A run whose change waits for a person. Returns its id."""
    pipelines(make(CODE, REVIEW, APPROVE))
    cli.main()
    printed = capsys.readouterr().out
    assert "Waiting for your answer" in printed
    assert f"platform-agent approve {code_of(gateway)}" in printed
    return re.search(r"^Run (12-[0-9a-f]{8})\.", printed, re.MULTILINE)[1]


def test_a_change_waits_for_a_person_and_nothing_is_written(gateway, waiting):  # noqa: F811
    [(token, comment)] = gateway.comments
    assert token == "Bearer ghs_comment"  # noqa: S105
    assert PROPOSAL["title"] in comment
    assert "+Run `python src/app.py`." in comment
    assert f"/approve {code_of(gateway)}\n" in comment
    assert gateway.writes == []
    assert set(gateway.branches) == {"main"}


def test_an_approved_change_is_published(gateway, waiting, monkeypatch):  # noqa: F811
    calls = len(gateway.prompts) + len(gateway.review_requests)
    gateway.say("me", f"/approve {code_of(gateway)}")
    continue_run(monkeypatch, waiting)
    assert len(gateway.prompts) + len(gateway.review_requests) == calls
    [pull] = gateway.pulls
    assert "- **Approval `accept`:** ✅ [approved by the owner of the repository](https://" in pull["body"]
    assert "**Plan:**" not in pull["body"]


def test_a_rejected_change_goes_back_with_the_reason(gateway, waiting, monkeypatch):  # noqa: F811
    old = code_of(gateway)
    gateway.say("me", f"/reject {old} Use uv.\n\nNot pip.")
    gateway.answers = [read("README.md"), CORRECTION]
    continue_run(monkeypatch, waiting)
    assert "<rejection>\nUse uv.\n\nNot pip.\n</rejection>" in gateway.prompts[2]
    assert "<problems>" not in gateway.prompts[2]
    # The gates before it run again, and they know what the person asked for.
    assert "<rejection>\nUse uv." in gateway.review_requests[-1]["messages"][-1]["content"]
    assert gateway.writes == []
    assert code_of(gateway) != old
    assert "**Answer to your rejection:** Correct the command." in gateway.comments[-1][1]

    # The approval of the old change is not the approval of the new one.
    gateway.say("me", f"/approve {old}")
    continue_run(monkeypatch, waiting)
    assert gateway.writes == []
    gateway.say("me", f"/approve {code_of(gateway)}")
    continue_run(monkeypatch, waiting)
    [pull] = gateway.pulls
    assert re.search(r"✅ \[approved by .*\), after the rejections \[1\]\(https://", pull["body"])
    # Only a link, because the text of a person could mention somebody or close an issue.
    assert "Not pip" not in pull["body"]
    assert "uv run src/app.py" in gateway.commits[gateway.branches[pull["branch"]]]["README.md"]


def test_an_agent_that_does_not_agree_cannot_go_around_the_person(gateway, waiting, monkeypatch):  # noqa: F811
    old = code_of(gateway)
    gateway.say("me", f"/reject {old} Use uv.")
    gateway.answers = [NOTHING]
    continue_run(monkeypatch, waiting)
    assert gateway.writes == []
    # The change is the same, and it is still another question.
    assert code_of(gateway) != old
    assert "**Answer to your rejection:** Nothing is missing." in gateway.comments[-1][1]


def test_the_last_rejection_ends_the_run(gateway, waiting, capsys, monkeypatch):  # noqa: F811
    gateway.say("me", f"/reject {code_of(gateway)} Use uv.")
    gateway.answers = [NOTHING]
    continue_run(monkeypatch, waiting)
    gateway.say("me", f"/reject {code_of(gateway)} No.")
    for _ in range(2):
        # Also when somebody continues it.
        with pytest.raises(SystemExit, match="`accept`: a person rejected the change 2 rounds"):
            continue_run(monkeypatch, waiting)
    assert gateway.writes == []
    assert "Then start over:" in gateway.comments[-1][1]


def test_a_dry_run_shows_the_change_and_asks_nobody(gateway, pipelines, capsys):  # noqa: F811
    pipelines(make(CODE, REVIEW, APPROVE), "--dry-run")
    cli.main()
    assert "Waiting" not in capsys.readouterr().out
    assert gateway.comments == gateway.writes == []


def test_a_rule_sends_the_change_back_without_a_model(gateway, pipelines):  # noqa: F811
    pipelines(make(CODE, SMALL, REVIEW))
    undo = {**NOTES, "action": "modify", "content": "", "edits": [{"old": "Notes\n", "new": "Notes 2\n"}]}
    gateway.answers = [read("README.md"), TWO_FILES, read("notes.md"), {**PROPOSAL, "changes": [undo]}]
    with pytest.raises(SystemExit, match="the change was not accepted, after 2 rounds"):
        cli.main()
    assert "The change has 2 changed files, and the maximum is 1." in gateway.prompts[2]
    assert gateway.review_requests == gateway.writes == []
    assert names(gateway) == ["read", "code", "check", "small", "code", "check", "small", "stop"]


def test_a_rule_can_only_tell(gateway, pipelines):  # noqa: F811
    pipelines(make(CODE, {**SMALL, "max_rounds": 1, "after_last": "continue"}, REVIEW))
    gateway.answers = [read("README.md"), TWO_FILES]
    cli.main()
    [pull] = gateway.pulls
    assert "- **Rule `small`:** ⚠️ 1 open problem, up to 1 changed files" in pull["body"]
    assert "The change has 2 changed files, and the maximum is 1." in pull["body"]


def test_an_agent_that_does_not_agree_cannot_go_around_a_rule(gateway, pipelines):  # noqa: F811
    pipelines(make(CODE, SMALL, REVIEW))
    gateway.answers = [read("README.md"), TWO_FILES, NOTHING]
    with pytest.raises(SystemExit, match="the change was not accepted"):
        cli.main()
    assert names(gateway)[-4:] == ["code", "check", "small", "stop"]


def test_a_review_can_stop_the_run(gateway, pipelines):  # noqa: F811
    pipelines(make(CODE, {**REVIEW, "max_rounds": 1, "after_last": "stop"}))
    gateway.review_answers = [REJECTED]
    with pytest.raises(SystemExit, match="does not install anything"):
        cli.main()
    assert gateway.writes == []


def test_a_review_that_does_not_finish_approves_nothing(gateway, pipelines):  # noqa: F811
    pipelines(make(CODE, {**REVIEW, "after_last": "stop"}))
    gateway.review_answers = [{"approved": False, "problems": []}] * 2
    with pytest.raises(SystemExit, match="gave no valid answer"):
        cli.main()
    assert gateway.writes == []


def test_each_gate_counts_its_own_rounds(gateway, pipelines):  # noqa: F811
    second = {**REVIEW, "name": "second"}
    pipelines(make(CODE, REVIEW, second))
    gateway.answers = [read("README.md"), PROPOSAL, read("README.md"), CORRECTION, NOTHING]
    approved = {"approved": True, "problems": []}
    # The second one sends it back, and the first one runs again.
    gateway.review_answers = [approved, REJECTED, approved, approved]
    cli.main()
    assert names(gateway).count("review") == names(gateway).count("second") == 2
    # Each one knows only what it said itself.
    first_again, second_again = (one["messages"][-1]["content"] for one in gateway.review_requests[2:])
    assert "<previous_review>" not in first_again
    assert "<previous_review>" in second_again
    body = gateway.pulls[0]["body"]
    assert "**Review `review`:** ✅ approved in round 2" in body
    assert "Review by another agent: `second`" in body


ORDERS = [
    (CODE, REVIEW, APPROVE),
    (CODE, APPROVE, REVIEW),
    (CODE, SMALL, APPROVE, {**CODE, "name": "docs"}, REVIEW, {**APPROVE, "name": "again", "back_to": "docs"}),
    (CODE, {**REVIEW, "after_last": "stop"}, SMALL),
    (TEAM, {**SMALL, "back_to": "build"}, {**REVIEW, "back_to": "build"}, {**APPROVE, "back_to": "build"}),
    (HIERARCHY, {**SMALL, "back_to": "build"}, {**REVIEW, "back_to": "build", "after_last": "stop"}),
    (CODE, {**APPROVE, "name": "first"}, TEAM, {**REVIEW, "back_to": "build", "after_last": "stop"}),
]


def next_states(pipeline, node, state):
    """Each way in which a step can end. `said_yes` has the gates that accepted the change as it is now."""
    if node.step and node.step.team:
        ended = {
            "calls": [{"step": "build", "agent": ""}],
            "corrected_for": state["asked_by"],
            "asked_by": "",
        }
        ended |= {"has_changes": state.get("team_wrote", False), "team_wrote": False}
        if node.action == "code":
            now = {**state, "calls": [{"step": node.called_by, "agent": node.agent}]}
            yield now
            yield {**now, "team_wrote": True, "said_yes": ()}
            return
        if node.action == "check":
            yield state
        elif node.called_by:
            yield {**state, "calls": [{"step": node.name, "agent": ""}]}
        # After the guardrails, the calls can have ended.
        yield {**state, **ended, "outcome": PASSED}
        yield {**state, **ended, "outcome": STOPPED}
        yield from ({**state, "calls": [{"step": node.name, "agent": one.agent}]} for one in node.team)
    elif node.action == "code":
        for has_changes in (True, False):
            yes = () if has_changes else state["said_yes"]
            new = {"has_changes": has_changes, "corrected_for": state["asked_by"], "asked_by": ""}
            yield {**state, **new, "said_yes": yes}
    elif node.step and node.step.back_to and node.action != "ask":
        yield {**state, "outcome": PASSED, "said_yes": tuple(sorted({*state["said_yes"], node.name}))}
        yield {**state, "outcome": BACK, "asked_by": node.name}
        if node.step.can_stop:
            yield {**state, "outcome": STOPPED}
    else:
        yield state


@pytest.mark.parametrize("steps", ORDERS)
def test_nothing_is_published_without_all_the_gates(steps):
    """Follow every path of the run, and look at who accepted the change that is published."""
    pipeline = read_pipeline(make(*steps))
    first = {"after": {"a": ""}, "dry_run": False, "asked_by": "", "corrected_for": "", "said_yes": ()}
    left, seen, published = [("read", first)], set(), 0
    while left:
        name, state = left.pop()
        if (key := (name, repr(sorted(state.items())))) in seen or name is None:
            continue
        seen.add(key)
        node = pipeline.node(name)
        if node.action == "publish":
            published += 1
            writers = [step.name for step in pipeline.writers]
            order = [step.name for step in pipeline.steps]
            last = order.index(writers[-1])
            needed = {step.name for step in pipeline.steps[last:] if step.back_to and step.can_stop}
            assert needed <= set(state["said_yes"])
        for new in next_states(pipeline, node, state):
            ways_out = AFTER[node.action](pipeline, node, new) if node.action in AFTER else None
            assert ways_out is None or ways_out in ways(pipeline, node)
            target = ways_out.target if ways_out else ways(pipeline, node)[0].target
            left.append((target, new))
    assert published


def test_a_correction_without_changes_comes_back_to_who_has_to_say_yes():
    pipeline = read_pipeline(make(CODE, SMALL, REVIEW, APPROVE))
    state = {"after": {"a": ""}, "has_changes": False, "dry_run": False}
    targets = {
        gate: after_check(pipeline, pipeline.node("check"), {**state, "corrected_for": gate}).target
        for gate in ("small", "review", "accept")
    }
    assert targets == {"small": "small", "review": "ask", "accept": "ask"}


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ((CODE, APPROVE), "a review after the last step"),
        ((CODE, REVIEW, {**CODE, "name": "docs"}, SMALL), "a review after the last step"),
        ((APPROVE, CODE, REVIEW), "only a plan, and its approval"),
        (
            (CODE, REVIEW, {**SMALL, "rule": "tests"}),
            "unknown rule 'tests'",
        ),
        ((CODE, REVIEW, {**SMALL, "value": 0}), "value: expected an integer"),
        ((CODE, REVIEW, {**SMALL, "value": True}), "value: expected an integer"),
        ((CODE, REVIEW, {**SMALL, "max_rounds": 4}), "between 1 and 3"),
        ((CODE, REVIEW, {**APPROVE, "after_last": "continue"}), "'after_last': unknown field"),
        ((CODE, REVIEW, {**APPROVE, "max_rounds": 11}), "between 1 and 10"),
    ],
)
def test_a_gate_that_is_not_valid(steps, message):
    with pytest.raises(AgentError, match=message):
        read_pipeline(make(*steps))


def test_the_rules():
    before = {"a.md": "one\ntwo\n"}
    after = {"a.md": "one\nthree\n", "b.md": "-- new\n"}
    assert broken("max_lines", 3, before, after) == ""
    assert "3 added and removed lines, and the maximum is 2" in broken("max_lines", 2, before, after)
    assert "2 changed files, and the maximum is 1" in broken("max_files", 1, before, after)


def test_the_comment_of_a_long_change_has_only_a_part():
    text = change_comment("1f3a9c07", "12-a", PROPOSAL, "+````\n" + "+line\n" * MAX_DIFF)
    assert len(text) < 65_536
    # Nothing in the change can close the block.
    assert "`````diff\n+````\n" in text
    assert "only the first part" in text


def test_the_comment_about_a_run_that_a_gate_stopped():
    text = failure_comment(GateStopped("`small`: too big"), run_id="12-a", step="stop", calls=1, cost=0.1)
    assert "platform-agent run --issue 12" in text
    assert "continue" not in text


def test_the_file_of_the_repository_asks_after_the_review():
    pipeline = load_pipeline(cli.PIPELINES_DIR, "with-approval")
    assert [node.name for node in pipeline.nodes][-5:] == ["review", "ask", "approve", "publish", "stop"]
