"""Write the files of a plan. The result stays in memory and is never executed."""

import difflib

from pydantic import Field

from .errors import AgentError
from .github import Issue, Repository
from .guardrails import check_contents
from .model import Answer, Model
from .planner import Plan, files_as_prompt


class File(Answer):
    path: str
    content: str = Field(description="The complete new content of the file, not a fragment or a diff")


class Changeset(Answer):
    files: list[File]


def write_changes(
    model: Model, repository: Repository, issue: Issue, plan: Plan, files: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Return the current and the new contents of the files in the plan."""
    for change in plan.changes:
        # The plan may modify a file that was only seen in the list.
        if change.action == "modify" and change.path not in files:
            files = {**files, change.path: repository.read(change.path)}
    before = {change.path: files.get(change.path, "") for change in plan.changes}

    steps = "\n".join(f"- {change.action} {change.path}: {change.reason}" for change in plan.changes)
    changeset = model.ask(
        f"{issue.as_prompt()}\n\n{files_as_prompt(files)}\n\n<plan>\n{plan.summary}\n{steps}\n</plan>\n\n"
        "Carry out the plan. Return the complete content of every file in it, and no other files. "
        "Keep the parts you do not need to change exactly as they are.",
        Changeset,
        lambda answer: check_changeset(answer, before),
    )
    return before, contents_of(changeset)


def contents_of(changeset: Changeset) -> dict[str, str]:
    return {file.path: file.content.rstrip("\n") + "\n" for file in changeset.files}


def check_changeset(changeset: Changeset, before: dict[str, str]) -> None:
    if len({file.path for file in changeset.files}) != len(changeset.files):
        raise AgentError("the same file appears twice")
    after = contents_of(changeset)
    check_contents(after)
    if unplanned := sorted(set(after) - set(before)):
        raise AgentError(f"files outside the plan: {', '.join(unplanned)}")
    if missing := sorted(set(before) - set(after)):
        raise AgentError(f"files of the plan are missing: {', '.join(missing)}")
    if unchanged := sorted(path for path in after if after[path] == before[path]):
        raise AgentError(f"files without any change: {', '.join(unchanged)}")


def diff(before: dict[str, str], after: dict[str, str]) -> str:
    lines: list[str] = []
    for path in after:
        old = f"a/{path}" if before[path] else "/dev/null"
        lines += difflib.unified_diff(
            before[path].splitlines(), after[path].splitlines(), old, f"b/{path}", lineterm=""
        )
    return "\n".join(lines)
