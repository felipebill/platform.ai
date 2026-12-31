"""The supervisor of a team: what it is told, what it answers and how the answer is checked (ADR 0008).

It only chooses. Our code calls the agent, applies the guardrails, and comes back with the result.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field

from .errors import AgentError
from .github import Comment, Issue
from .guardrails import check_text
from .pipeline import DONE
from .reviewer import bullet
from .runtime import Answer

MAX_TASK = 4_000
MAX_REASON = 500


class Choice(Answer):
    agent: str = Field(description=f"The name of one agent of the team, or `{DONE}` when the work is ready")
    task: str = Field(description=f"What this agent has to do now, and what it does not. Empty with `{DONE}`")
    reason: str = Field(description="Why this is the next one, or why the work is ready, in one sentence")


def supervisor_task(
    issue: Issue,
    *,
    team: Mapping[str, str],
    calls_left: int,
    is_update: bool,
    review: Sequence[Comment] = (),
    plan: str = "",
    files: Mapping[str, str] | None = None,
    problems: str = "",
    rejection: str = "",
    assignment: str = "",
    calls: Sequence[Mapping[str, Any]] = (),
) -> str:
    """`team` has the description of each agent. `files` are the ones that the run changed until now.

    `assignment` is from the supervisor above, when there is one.
    `calls` has the results of the team, and never the conversations of its agents.
    """
    task = f"calls_left: {calls_left}\nis_update: {str(is_update).lower()}\n\n{issue.as_prompt()}"
    if review:
        comments = "\n".join(comment.as_prompt() for comment in review)
        task += f"\n\n<review>\n{comments}\n</review>"
    if plan:
        task += f"\n\n<plan>\n{plan}\n</plan>"
    members = "\n".join(f"- {name}: {' '.join(text.split())}" for name, text in team.items())
    task += f"\n\n<team>\n{members}\n</team>"
    if files:
        changed = "\n".join(bullet(path, reason) for path, reason in files.items())
        task += f"\n\n<changed_files>\n{changed}\n</changed_files>"
    if problems:
        task += f"\n\n<problems>\n{problems}\n</problems>"
    if rejection:
        task += f"\n\n<rejection>\n{rejection}\n</rejection>"
    if assignment:
        task += (
            "\n\nYour team is inside another one, and its supervisor gave you the <assignment> below. Your "
            f"team does only this part, and answers `{DONE}` when it is ready.\n\n"
            f"<assignment>\n{assignment}\n</assignment>"
        )
    for call in calls:
        text = f"Task: {call['task']}\n\n{describe_result(call)}"
        task += f'\n\n<result agent="{call["agent"]}">\n{text}\n</result>'
    return task


def check_choice(choice: Choice, team: Sequence[str], *, may_end: bool) -> None:
    """The reason goes to the pull request, so it follows the rules of its text."""
    if choice.agent != DONE and choice.agent not in team:
        raise AgentError(f"{choice.agent!r} is not in the team. Choose {', '.join(team)} or {DONE}")
    if choice.agent == DONE and not may_end:
        raise AgentError("nobody worked yet, so the work cannot be ready")
    if choice.agent != DONE and not choice.task.strip():
        raise AgentError("the task is empty")
    if not choice.reason.strip():
        raise AgentError("the reason is empty")
    for name, text, most in (("task", choice.task, MAX_TASK), ("reason", choice.reason, MAX_REASON)):
        if len(text) > most:
            raise AgentError(f"the {name} has {len(text)} characters, and the limit is {most}")
    check_text(choice.reason)


def new_call(step: str, agent: str, task: str, reason: str) -> dict[str, Any]:
    """For the state of the run. Without an agent, it is the end of the work of the team."""
    return {
        "step": step, "agent": agent, "task": task, "reason": reason,
        # From the agent, when it ends.
        "answer": "", "files": [], "problem": "",
    }  # fmt: skip


def open_calls(state: Mapping[str, Any], step: str) -> list[dict[str, Any]]:
    """The calls of a team since the last time that it ended its work."""
    own = [call for call in state.get("calls", []) if call["step"] == step]
    ends = [number for number, call in enumerate(own) if not call["agent"]]
    return own[ends[-1] + 1 :] if ends else own


def describe_result(call: Mapping[str, Any]) -> str:
    if call["problem"]:
        return f"It did not finish: {call['problem']}"
    files = ", ".join(call["files"]) or "none"
    return f"{call['answer']}\n\nChanged files: {files}"
