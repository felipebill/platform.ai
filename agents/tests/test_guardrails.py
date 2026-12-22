"""Try to get around the rules. The agent cannot change this file."""

import pytest
from platform_agent.errors import AgentError
from platform_agent.guardrails import (
    MAX_CHANGES,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    check_contents,
    check_path,
    check_text,
)
from platform_agent.writer import Changeset, File, check_changeset


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        ".GitHub/workflows/ci.yml",
        ".github",
        ".git/hooks/pre-commit",
        ".env",
        "agents/.env.example",
        "gateway/config.yaml",
        "gateway",
        "agents",
        "agents/src/platform_agent",
        "agents/src/platform_agent/guardrails.py",
        "agents/src/platform_agent/guardrails.py/x",
        "agents/src/platform_agent/github_app.py",
        "agents/tests/test_guardrails.py",
    ],
)
def test_blocked_path(path):
    with pytest.raises(AgentError, match="blocked path"):
        check_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "/etc/passwd",
        "../outside.md",
        "docs/../.github/x",
        "./.github/x",
        "docs//x",
        "docs/",
        ".github./x",
        ".github /x",
        "GITHUB~1/x",
        "src\\app.py",
        "C:/x",
        "a\nb",
        ".git\u200bhub/x",
    ],
)
def test_invalid_path(path):
    with pytest.raises(AgentError, match="invalid path"):
        check_path(path)


@pytest.mark.parametrize(
    "path", ["README.md", ".gitignore", "docs/adr/0003-x.md", "agents/src/platform_agent/cli.py"]
)
def test_allowed_path(path):
    check_path(path)


FULL_FILES = MAX_TOTAL_BYTES // MAX_FILE_BYTES


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ({}, "no files"),
        ({f"{number}.md": "x" for number in range(MAX_CHANGES + 1)}, "files are changed, and the limit"),
        ({"a.md": "x" * (MAX_FILE_BYTES + 1)}, "a.md has"),
        ({f"{number}.md": "x" * MAX_FILE_BYTES for number in range(FULL_FILES + 1)}, "the change has"),
        ({"a.md": "x", "A.md": "x"}, "twice"),
        ({"a.md": "\x1b[2K"}, r"control characters: U\+001B"),
        ({"a.py": "\u202e"}, r"control characters: U\+202E"),
    ],
)
def test_contents_outside_the_limits(contents, message):
    with pytest.raises(AgentError, match=message):
        check_contents(contents)


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"a.md": "new", "b.md": "x"}, "outside the plan: b.md"),
        ({"a.md": "old\n"}, "without any change: a.md"),
        ({"gateway/config.yaml": "x"}, "blocked path"),
        ({"c.md": "new"}, "missing: a.md"),
    ],
)
def test_changeset_that_does_not_follow_the_plan(files, message):
    changeset = Changeset(files=[File(path=path, content=content) for path, content in files.items()])
    with pytest.raises(AgentError, match=message):
        check_changeset(changeset, {"a.md": "old\n", "c.md": ""} if "c.md" in files else {"a.md": "old\n"})


@pytest.mark.parametrize(
    "text",
    [
        "Thanks to @octocat",
        "Closes #1",
        "This fixes: me/app#12",
        "resolved https://github.com/a/b/issues/3",
        "\x1b[2K",
    ],
)
def test_text_that_github_would_act_on(text):
    with pytest.raises(AgentError, match="the plan"):
        check_text("Fine", text)


@pytest.mark.parametrize("text", ["Use `@pytest.fixture`", "See #12", "Fix the 3 broken links"])
def test_ordinary_text(text):
    check_text(text)
