"""The style of what the platform writes to GitHub."""

import pytest
from platform_agent.errors import AgentError, RunLimitError
from platform_agent.markdown import closed, facts, has_heading
from platform_agent.planner import answer_comment, answer_mark, plan_comment, plan_mark
from platform_agent.reporting import cancelled_comment, failure_comment, started_comment

CODE = "1f3a9c07"
PLAN = {"code": CODE, "summary": "Add a page.", "files": []}


def failure(error, attempts=0):
    return failure_comment(error, run_id="12-a", step="code", calls=1, cost=0.5, attempts=attempts)


@pytest.mark.parametrize(
    ("text", "title"),
    [
        (started_comment(run_id="12-a", agent="coder"), "### 🚀 Run started"),
        (plan_comment(PLAN, "12-a"), f"## 📋 Plan `{CODE}`"),
        (answer_comment(CODE, approved=True, text=""), f"## ✅ Answer to the plan `{CODE}`\n\n**Approved**"),
        (
            answer_comment(CODE, approved=False, text="No"),
            f"## ↩️ Answer to the plan `{CODE}`\n\n**Rejected**",
        ),
        (failure(AgentError("no")), "### ❌ Run failed"),
        (cancelled_comment(run_id="12-a", calls=0, cost=0, left="Nothing."), "### 🛑 Run cancelled"),
    ],
)
def test_each_comment_starts_with_its_state(text, title):
    assert text.startswith(title)


@pytest.mark.parametrize("emoji", ["", "📋 ", "↩️ "])
def test_a_plan_and_its_answer_are_found_with_and_without_the_emoji(emoji):
    plan, answer = f"## {emoji}Plan `{CODE}`\n\nText", f"## {emoji}Answer to the plan `{CODE}`\r\n\r\nText"
    assert has_heading(plan, plan_mark(CODE)) and has_heading(answer, answer_mark(CODE))
    # One is never taken for the other, nor for the one of another plan.
    assert not has_heading(plan, answer_mark(CODE)) and not has_heading(answer, plan_mark(CODE))
    assert not has_heading(plan, plan_mark("00000000"))
    assert not has_heading(f"See:\n{plan}", plan_mark(CODE))


def test_a_failure_says_how_to_continue():
    assert "\nplatform-agent continue 12-a\n" in failure(AgentError("no"))
    assert "Attempts" not in failure(AgentError("no"))
    worker = failure(AgentError("no"), attempts=3)
    assert "- **Attempts:** 3\n" in worker and "\nplatform-agent send-back 12-a\n" in worker
    limit = failure(RunLimitError("no"), attempts=1)
    assert "\nplatform-agent run --issue 12\n" in limit and "12-a\n```" not in limit


def test_an_empty_fact_is_not_shown():
    assert (
        facts(Run="`12-a`", Plan="", What_is_left="nothing")
        == "- **Run:** `12-a`\n- **What is left:** nothing"
    )


def test_a_table_in_a_closed_part_has_empty_lines_around_it():
    assert "</summary>\n\n| A |\n\n</details>" in closed("Cost", "| A |")
