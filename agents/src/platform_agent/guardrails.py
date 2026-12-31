"""The rules the model cannot change.

Everything here is plain code that runs on the model's output, never a request in a
prompt. This file is itself a blocked path. The rules narrow what reaches a pull request;
the review by a person and the ruleset on `main` are what protect the repository.
"""

import re
import unicodedata
from collections.abc import Collection
from pathlib import PurePosixPath

from .errors import AgentError, Refused

AGENT_LABEL = "agent"

# Limits of a run with all its attempts, also after `platform-agent continue`.
MAX_RUN_COST = 2.00  # US$
MAX_RUN_MODEL_CALLS = 60
# Only the time that its steps work, and not the time that it waits for a person or a worker.
MAX_RUN_SECONDS = 30 * 60
# How many times the workers try a request. All of them share the limits of the run.
MAX_TASK_ATTEMPTS = 3
# How many times a run can review its change. After the last one, it is published as it is.
MAX_REVIEWS = 3
# How many plans a person can reject, and how many steps a file can have.
MAX_APPROVALS = 10
MAX_PIPELINE_STEPS = 10
# How many times a supervisor can call the agents of its team, each time that the work comes to it.
MAX_TEAM_CALLS = 8
# A supervisor can have another one in its team, and that one only agents that work.
MAX_TEAM_DEPTH = 2
# How many times a call that failed is tried again, to the model or to a tool.
MAX_CALL_RETRIES = 3

# Limits each time an agent works.
MAX_MODEL_CALLS = 20
MAX_TOOL_CALLS = 40
MAX_COST = 1.00  # US$
MAX_ATTEMPTS = 3
MAX_OUTPUT_TOKENS = 32_000
MAX_CHANGES = 10
MAX_FILE_BYTES = 60_000
MAX_TOTAL_BYTES = 150_000
MAX_READ_BYTES = 300_000

# What an agent may ask for. Every tool here only reads.
ALLOWED_TOOLS = frozenset({"get_repository_tree", "get_file_contents"})

# Files and directories. Compared without case, because Windows and macOS ignore it.
BLOCKED_PATHS = (
    ".git",
    ".github",
    "gateway",
    "agents/src/platform_agent/guardrails.py",
    "agents/src/platform_agent/github_app.py",
    "agents/src/platform_agent/keys.py",
    "agents/tests/test_guardrails.py",
)


def check_issue(
    *, number: int, author: str, labels: Collection[str], state: str, owner: str, app: str = ""
) -> None:
    """Refuse anything the owner of the repository did not write and approve.

    The repository is public: anyone can open an issue, and its text is given to the
    model. Only people with write access can add a label.

    `app` is our own App. It only opens an issue to copy a request that a source already
    checked, and the token of a run cannot open one.
    """
    if not is_from_owner(author, owner) and not (app and author == app):
        raise Refused(f"issue #{number} was opened by {author}, not by {owner}")
    if AGENT_LABEL not in labels:
        raise Refused(f"issue #{number} does not have the label '{AGENT_LABEL}'")
    if state.lower() != "open":
        raise Refused(f"issue #{number} is {state}")


def is_from_owner(author: str | None, owner: str) -> bool:
    """Whether a text can reach the model. GitHub gives no author when the account was deleted."""
    return (author or "").lower() == owner.lower()


def check_tools(names: Collection[str]) -> None:
    if refused := sorted(set(names) - ALLOWED_TOOLS):
        raise Refused(f"an agent cannot have these tools: {', '.join(refused)}")


def check_path(value: str) -> None:
    """Accept only a plain relative path outside the blocked ones."""
    path = PurePosixPath(value)
    is_plain = value.isprintable() and not any(character in value for character in '\\:*?"<>|~')
    if not is_plain or str(path) != value or path.is_absolute() or value == "." or ".." in path.parts:
        raise AgentError(f"invalid path: {value!r}")
    # Windows drops trailing dots and spaces, so ".github./x" would become ".github/x".
    if any(part != part.rstrip(". ") for part in path.parts):
        raise AgentError(f"invalid path: {value!r}")

    lowered = PurePosixPath(value.lower())
    if any(part.startswith(".env") for part in lowered.parts):
        raise AgentError(f"blocked path: {value}")
    for blocked in map(PurePosixPath, BLOCKED_PATHS):
        # Also the parents: in Git, a file named "agents" would replace the whole directory.
        if lowered.is_relative_to(blocked) or blocked.is_relative_to(lowered):
            raise AgentError(f"blocked path: {value}")


def check_paths(paths: list[str]) -> None:
    if not paths:
        raise AgentError("no files are changed")
    if len(paths) > MAX_CHANGES:
        raise AgentError(f"{len(paths)} files are changed, and the limit is {MAX_CHANGES}")
    if len({path.lower() for path in paths}) != len(paths):
        raise AgentError("the same file appears twice")
    for path in paths:
        check_path(path)


def check_contents(contents: dict[str, str]) -> None:
    check_paths(list(contents))
    total = 0
    for path, content in contents.items():
        # They could hide part of the change from the person who reviews it.
        _check_hidden(path, content)
        size = len(content.encode())
        if size > MAX_FILE_BYTES:
            raise AgentError(f"{path} has {size} bytes, and the limit is {MAX_FILE_BYTES}")
        total += size
    if total > MAX_TOTAL_BYTES:
        raise AgentError(f"the change has {total} bytes, and the limit is {MAX_TOTAL_BYTES}")


def check_text(*texts: str) -> None:
    """Check the text of the pull request, which GitHub reads for commands."""
    for text in texts:
        _check_hidden("the plan", text)
        if re.search(r"(?<!`)@\w", text):
            raise AgentError("the plan mentions a user. Write names with @ inside backticks")
        if re.search(r"\b(close[sd]?|fix(es|ed)?|resolve[sd]?)\b:?\s+\S*(#|/issues/)\d", text, re.IGNORECASE):
            raise AgentError("the plan closes an issue. The pull request already does it")


def _check_hidden(name: str, text: str) -> None:
    if hidden := {character for character in text if _is_hidden(character)}:
        codes = ", ".join(sorted(f"U+{ord(character):04X}" for character in hidden))
        raise AgentError(f"{name} has control characters: {codes}")


def _is_hidden(character: str) -> bool:
    """Control characters, and the ones that change the direction of the text."""
    if character in "\n\r\t":
        return False
    is_bidirectional = "\u202a" <= character <= "\u202e" or "\u2066" <= character <= "\u2069"
    return is_bidirectional or unicodedata.category(character) == "Cc"
