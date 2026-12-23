"""The coding agent: what it is told, what it answers and how the answer is checked."""

import difflib
import re
from collections.abc import Collection, Mapping
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field

from .errors import AgentError
from .github import Issue
from .guardrails import MAX_CHANGES, check_contents, check_text
from .runtime import Answer


class Change(Answer):
    path: str = Field(description="Path from the root of the repository")
    action: Literal["create", "modify"]
    reason: str = Field(description="What changes in this file, in one sentence")
    content: str = Field(description="The complete new content of the file, not a fragment or a diff")


class Proposal(Answer):
    title: str = Field(
        description="Conventional Commit title for the commit and pull request, in the imperative, "
        "on one line of up to 72 characters. Use feat, fix, docs, test, refactor, ci, build, perf, or chore, "
        "then an optional scope in parentheses and an optional !, followed by a colon, a space, "
        "and a description. Example: docs: explain how to run"
    )
    summary: str = Field(description="What was changed and why, in two or three sentences")
    changes: list[Change]

    def contents(self) -> dict[str, str]:
        return {change.path: change.content.rstrip("\n") + "\n" for change in self.changes}


def task_for(issue: Issue, *, is_update: bool, limits: Mapping[str, int | float] | None = None) -> str:
    max_changes = (limits or {}).get("max_changes", MAX_CHANGES)
    task = (
        f"{issue.as_prompt()}\n\nImplement this issue. Change {max_changes} files at most, and keep the "
        "parts you do not need to change exactly as they are."
    )
    if is_update:
        task += (
            "\n\nAn open pull request already works on this issue, and the repository you see includes its "
            "changes. Change only what is still missing, and return no changes if nothing is."
        )
    return task


def check_proposal(
    proposal: Proposal,
    existing: Collection[str],
    read: dict[str, str],
    *,
    may_be_empty: bool = False,
    limits: Mapping[str, int | float] | None = None,
) -> None:
    """Check the answer against the repository instead of trusting the model."""
    if may_be_empty and not proposal.changes:
        return
    check_text(proposal.title, proposal.summary, *(change.reason for change in proposal.changes))
    check_title(proposal.title)
    after = proposal.contents()
    if len(after) != len(proposal.changes):
        raise AgentError("the same file appears twice")
    check_contents(after)
    if limits:
        _check_write_limits(after, limits)
    # A new file must not take the place of a directory, or of a file with another case.
    taken = {str(item).lower() for path in existing for item in (path, *PurePosixPath(path).parents)}
    for change in proposal.changes:
        if (change.action == "modify") != (change.path in existing):
            state = "already exists" if change.path in existing else "does not exist"
            raise AgentError(f"cannot {change.action} {change.path}: it {state}")
        if change.action == "create" and change.path.lower() in taken:
            raise AgentError(f"cannot create {change.path}: the name is taken")
        # The whole file is replaced, so what the model has not seen would be lost.
        if change.action == "modify" and change.path not in read:
            raise AgentError(f"read {change.path} before you modify it")
        if after[change.path] == read.get(change.path):
            raise AgentError(f"{change.path} has no change")


def _check_write_limits(contents: dict[str, str], limits: Mapping[str, int | float]) -> None:
    max_changes = limits.get("max_changes")
    if max_changes is not None and len(contents) > max_changes:
        raise AgentError(f"{len(contents)} files are changed, and the limit is {max_changes}")

    max_file_bytes = limits.get("max_file_bytes")
    max_total_bytes = limits.get("max_total_bytes")
    if max_file_bytes is None and max_total_bytes is None:
        return
    total = 0
    for path, content in contents.items():
        size = len(content.encode())
        if max_file_bytes is not None and size > max_file_bytes:
            raise AgentError(f"{path} has {size} bytes, and the limit is {max_file_bytes}")
        total += size
    if max_total_bytes is not None and total > max_total_bytes:
        raise AgentError(f"the change has {total} bytes, and the limit is {max_total_bytes}")


def check_title(title: str) -> None:
    if not title.strip() or len(title) > 72 or title.splitlines() != [title]:
        raise AgentError("the title must be one line of up to 72 characters")
    if not re.fullmatch(
        r"(?:feat|fix|docs|test|refactor|ci|build|perf|chore)(?:\([^()]+\))?!?: \s*\S.*", title
    ):
        raise AgentError("the title must follow Conventional Commits, for example: docs: explain how to run")


def diff(before: dict[str, str], after: dict[str, str]) -> str:
    lines: list[str] = []
    for path in after:
        old = f"a/{path}" if path in before else "/dev/null"
        lines += difflib.unified_diff(
            before.get(path, "").splitlines(), after[path].splitlines(), old, f"b/{path}", lineterm=""
        )
    return "\n".join(lines)
