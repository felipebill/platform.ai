"""Turn an issue into a plan: which files to change, and why."""

import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field

from .errors import AgentError
from .github import File, Issue, Repository
from .guardrails import MAX_CHANGES, MAX_FILE_BYTES, MAX_FILES_READ, check_paths, check_text
from .model import Answer, Model


class Selection(Answer):
    paths: list[str] = Field(description="Existing files to read before planning, most relevant first")


class Change(Answer):
    path: str = Field(description="Path from the root of the repository")
    action: Literal["create", "modify"]
    reason: str = Field(description="What changes in this file, in one sentence")


class Plan(Answer):
    title: str = Field(
        description="Conventional Commit title for the commit and pull request, in the imperative, "
        "on one line of up to 72 characters. Use feat, fix, docs, test, refactor, ci, build, perf, or chore, "
        "then an optional scope in parentheses and an optional !, followed by a colon, a space, "
        "and a description. Example: docs: explain how to run"
    )
    summary: str = Field(description="The approach, in two or three sentences")
    changes: list[Change]


def make_plan(
    model: Model, repository: Repository, issue: Issue, known: dict[str, File], *, is_update: bool
) -> tuple[Plan, dict[str, str]]:
    """Return the plan and the contents of the files it is based on."""
    sizes = {path: file.size for path, file in known.items()}
    context = f"{issue.as_prompt()}\n\nFiles in the repository:\n" + "\n".join(sorted(sizes))

    selection = model.ask(
        f"{context}\n\nChoose up to {MAX_FILES_READ} files you need to read to plan this change.", Selection
    )
    # Paths that do not exist are dropped: the model may guess a name.
    existing = [path for path in dict.fromkeys(selection.paths) if path in sizes]
    readable = [path for path in existing if sizes[path] <= MAX_FILE_BYTES]
    files = {path: repository.read(path) for path in readable[:MAX_FILES_READ]}

    update = ""
    if is_update:
        update = (
            " An open pull request already works on this issue, and the files above include its changes. "
            "Plan only what is still missing, and list no files if nothing is."
        )
    plan = model.ask(
        f"{context}\n\n{files_as_prompt(files)}\n\n"
        f"Plan the change. List every file to create or modify, {MAX_CHANGES} at most.{update}",
        Plan,
        lambda answer: check_plan(answer, sizes, may_be_empty=is_update),
    )
    return plan, files


def check_plan(plan: Plan, sizes: dict[str, int], *, may_be_empty: bool = False) -> None:
    """Check the plan against the repository instead of trusting the model."""
    if may_be_empty and not plan.changes:
        return
    check_text(plan.title, plan.summary, *(change.reason for change in plan.changes))
    if not plan.title.strip() or len(plan.title) > 72 or plan.title.splitlines() != [plan.title]:
        raise AgentError("the title must be one line of up to 72 characters")
    if not re.fullmatch(
        r"(?:feat|fix|docs|test|refactor|ci|build|perf|chore)(?:\([^()]+\))?!?: \s*\S.*", plan.title
    ):
        raise AgentError("the title must follow Conventional Commits, for example: docs: explain how to run")
    check_paths([change.path for change in plan.changes])
    # A new file must not take the place of a directory, or of a file with another case.
    taken = {str(item).lower() for path in sizes for item in (path, *PurePosixPath(path).parents)}
    for change in plan.changes:
        if (change.action == "modify") != (change.path in sizes):
            state = "already exists" if change.path in sizes else "does not exist"
            raise AgentError(f"cannot {change.action} {change.path}: it {state}")
        if change.action == "create" and change.path.lower() in taken:
            raise AgentError(f"cannot create {change.path}: the name is taken")
        if sizes.get(change.path, 0) > MAX_FILE_BYTES:
            raise AgentError(f"{change.path} is too large to modify")


def files_as_prompt(files: dict[str, str]) -> str:
    return "\n\n".join(f"<file path='{path}'>\n{content}\n</file>" for path, content in files.items())
