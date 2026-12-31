"""The planner agent, and the conversation with the person who approves its plan."""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from .errors import AgentError
from .github import Comment, Issue, IssueComment
from .guardrails import MAX_CHANGES, check_paths, check_text, is_from_owner
from .log import say
from .markdown import command, heading
from .reviewer import bullet
from .runtime import Answer

MAX_PLAN_LENGTH = 10_000


class PlannedFile(Answer):
    path: str = Field(description="Repository-relative path of the file to create or modify")
    change: str = Field(description="What changes in the file, in one sentence")


class Plan(Answer):
    summary: str = Field(description="The approach and the decisions, in a few short sentences")
    files: list[PlannedFile]


@dataclass(frozen=True)
class Decision:
    """What the owner answered. `text` is the reason of a refusal, or a note with an approval."""

    approved: bool
    text: str
    url: str


def plan_task(
    issue: Issue,
    *,
    is_update: bool,
    review: Sequence[Comment] = (),
    rejected: Sequence[Mapping[str, Any]] = (),
    limits: Mapping[str, int | float],
) -> str:
    """`limits` are the ones of the agent that will write the change."""
    max_changes = limits.get("max_changes", MAX_CHANGES)
    task = f"max_changes: {max_changes}\nis_update: {str(is_update).lower()}\n\n{issue.as_prompt()}"
    if review:
        comments = "\n".join(comment.as_prompt() for comment in review)
        task += f"\n\n<review>\n{comments}\n</review>"
    for plan in rejected:
        task += f"\n\n<rejected_plan>\n{describe_plan(plan)}\n</rejected_plan>"
        task += f"\n\n<reason>\n{plan['answer']}\n</reason>"
    return task


def check_plan(plan: Plan, *, may_be_empty: bool, limits: Mapping[str, int | float]) -> None:
    """The person should not approve what the guardrails will refuse later."""
    check_text(plan.summary, *(text for file in plan.files for text in (file.path, file.change)))
    if plan.files or not may_be_empty:
        check_paths([file.path for file in plan.files])
    max_changes = limits.get("max_changes", MAX_CHANGES)
    if len(plan.files) > max_changes:
        raise AgentError(f"{len(plan.files)} files are planned, and the limit is {max_changes}")
    if len(describe_plan(plan.model_dump())) > MAX_PLAN_LENGTH:
        raise AgentError(f"the plan has more than {MAX_PLAN_LENGTH} characters")


def describe_plan(plan: Mapping[str, Any]) -> str:
    files = "\n".join(bullet(file["path"], file["change"]) for file in plan["files"])
    return f"{plan['summary']}\n\n{files or 'No file changes.'}"


def plan_code(run_id: str, number: int, plan: Mapping[str, Any]) -> str:
    """Belongs to one plan of one run, so an answer to an older plan never approves a new one."""
    return hashlib.sha256(json.dumps([run_id, number, plan]).encode()).hexdigest()[:8]


def plan_mark(code: str) -> str:
    """The words of the heading, which find the comment again."""
    return f"Plan `{code}`"


def plan_comment(plan: Mapping[str, Any], run_id: str) -> str:
    code = plan["code"]
    return (
        f"{heading('📋', plan_mark(code), level=2)}\n\n{describe_plan(plan)}\n\n"
        f"{heading('✍️', 'Your answer')}\n\n{how_to_answer(code, run_id, 'To ask for another plan')}"
    )


def how_to_answer(code: str, run_id: str, to_reject: str) -> str:
    return (
        "Nothing is written to a branch before the owner of the repository approves. "
        "Answer on the page Approvals of platform.ai, or here.\n\n"
        "**To approve**, comment:\n\n"
        f"```text\n/approve {code}\n```\n\n**{to_reject}**, comment with the reason:\n\n"
        f"```text\n/reject {code} The reason\n```\n\n"
        f"After a comment, continue the run:\n\n{command(f'platform-agent continue {run_id}')}"
    )


def answer_mark(code: str, of: str = "plan") -> str:
    """`of` is what the person answered about: `plan` or `change`."""
    return f"Answer to the {of} `{code}`"


def answer_comment(code: str, *, of: str = "plan", approved: bool, text: str) -> str:
    """Keeps on the issue an answer that was given in the pages. It is a quote, and not a command."""
    emoji, done = ("✅", "Approved") if approved else ("↩️", "Rejected")
    quote = "\n".join(f"> {line}".rstrip() for line in text.splitlines())
    title = heading(emoji, answer_mark(code, of), level=2)
    return f"{title}\n\n**{done}** in the UI of platform.ai.\n\n{quote}".strip()


def find_decision(comments: Iterable[IssueComment], code: str, owner: str) -> Decision | None:
    """The last answer of the owner to this plan or change. Anyone can comment, so the others do not count."""
    decision = None
    for comment in comments:
        if not is_from_owner(comment.author, owner):
            continue
        answer = re.fullmatch(rf"/(approve|reject)\s+`?{code}`?(?:\s+(.*))?", comment.text.strip(), re.DOTALL)
        if answer is None:
            continue
        approved, text = answer[1] == "approve", (answer[2] or "").strip()
        if approved or text:
            decision = Decision(approved, text, comment.url)
        else:
            say(f"This refusal needs a reason, so it does not count: {comment.url}")
    return decision
