"""The reviewer agent: what it is told, what it answers and how the answer is checked."""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field, model_validator

from .errors import AgentError
from .github import Comment, Issue
from .guardrails import check_text
from .runtime import Answer

MAX_PROBLEMS = 20
# In the place of a file, when a problem is not about only one.
WHOLE = "the whole pull request"


class Problem(Answer):
    file: str = Field(description=f"Repository-relative path, or '{WHOLE}' if not file-specific")
    reason: str = Field(description="What is wrong or missing and why it matters")


class Review(Answer):
    approved: bool
    problems: list[Problem]

    @model_validator(mode="after")
    def check_verdict(self) -> "Review":
        if self.approved == bool(self.problems):
            raise ValueError("an approved review must have no problems, and a rejected review must list them")
        return self


def review_task(
    issue: Issue,
    *,
    title: str,
    summary: str,
    changes: str,
    is_update: bool,
    review: Sequence[Comment] = (),
    plan: str = "",
    rejections: Sequence[str] = (),
    rounds: Sequence[Mapping[str, Any]] = (),
) -> str:
    """`review`, `plan` and `rejections` come from the person. `rounds` are the reviews already done here."""
    task = f"is_update: {str(is_update).lower()}\n\n{issue.as_prompt()}"
    if review:
        comments = "\n".join(comment.as_prompt() for comment in review)
        task += f"\n\n<review>\n{comments}\n</review>"
    if plan:
        task += f"\n\n<plan>\n{plan}\n</plan>"
    task += f"\n\n<changes>\n{title}\n\n{summary}\n\n{changes}\n</changes>"
    for rejection in rejections:
        task += (
            "\n\nThe owner of the repository rejected an earlier version of the changes. The reason is a "
            f"requirement too, and newer than the plan.\n\n<rejection>\n{rejection}\n</rejection>"
        )
    if rounds and rounds[-1]["problems"]:
        # Without it, the reviewer could ask to undo what it asked for before.
        last = rounds[-1]
        task += (
            f"\n\n<previous_review>\n{list_problems(last['problems'])}\n</previous_review>"
            f"\n\n<answer>\n{last['answer']}\n</answer>"
        )
    return task


def check_review(review: Review) -> None:
    """The problems go to the pull request, so they follow the rules of its text."""
    if len(review.problems) > MAX_PROBLEMS:
        raise AgentError(f"{len(review.problems)} problems were listed, and the limit is {MAX_PROBLEMS}")
    check_text(*(text for problem in review.problems for text in (problem.file, problem.reason)))


def list_problems(problems: Sequence[Mapping[str, str]]) -> str:
    return "\n".join(bullet(problem["file"], problem["reason"]) for problem in problems)


def bullet(file: str, text: str) -> str:
    """One line, so that the text of a model cannot add a heading or another section."""
    return f"- `{' '.join(file.replace('`', '').split())}`: {' '.join(text.split())}"
