"""Turn an issue into a plan: which files to change, and why."""

from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field

from .errors import AgentError
from .github import Issue, Repository
from .guardrails import MAX_CHANGES, MAX_FILE_BYTES, MAX_FILES_READ, check_paths
from .model import Answer, Model


class Selection(Answer):
    paths: list[str] = Field(description="Existing files to read before planning, most relevant first")


class Change(Answer):
    path: str = Field(description="Path from the root of the repository")
    action: Literal["create", "modify"]
    reason: str = Field(description="What changes in this file, in one sentence")


class Plan(Answer):
    summary: str = Field(description="The approach, in two or three sentences")
    changes: list[Change]


def make_plan(model: Model, repository: Repository, issue: Issue) -> tuple[Plan, dict[str, str]]:
    """Return the plan and the contents of the files it is based on."""
    sizes = repository.files()
    context = f"{issue.as_prompt()}\n\nFiles in the repository:\n" + "\n".join(sorted(sizes))

    selection = model.ask(
        f"{context}\n\nChoose up to {MAX_FILES_READ} files you need to read to plan this change.", Selection
    )
    # Paths that do not exist are dropped: the model may guess a name.
    known = [path for path in dict.fromkeys(selection.paths) if path in sizes]
    readable = [path for path in known if sizes[path] <= MAX_FILE_BYTES]
    files = {path: repository.read(path) for path in readable[:MAX_FILES_READ]}

    plan = model.ask(
        f"{context}\n\n{files_as_prompt(files)}\n\n"
        f"Plan the change. List every file to create or modify, {MAX_CHANGES} at most.",
        Plan,
        lambda answer: check_plan(answer, sizes),
    )
    return plan, files


def check_plan(plan: Plan, sizes: dict[str, int]) -> None:
    """Check the plan against the repository instead of trusting the model."""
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
