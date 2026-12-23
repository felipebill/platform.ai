"""Format Python with the real ruff."""

import re
from pathlib import Path

import pytest
from platform_agent.errors import AgentError
from platform_agent.formatting import PythonFormatter

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def formatter():
    return PythonFormatter()


@pytest.mark.parametrize(
    ("path", "text", "before", "expected"),
    [
        ("a.py", "x=1", None, "x = 1\n"),
        ("a.py", "x=1\n", "x = 0\n", "x = 1\n"),
        # The rest of this file would change too.
        ("a.py", "x=1\ny=2\n", "x=0\ny=2\n", "x=1\ny=2\n"),
        ("a.py", "x=1\n", "x = (\n", "x=1\n"),
        ("a.md", "x=1", None, "x=1"),
        ("a.py", "x='é'\n", None, 'x = "é"\n'),
    ],
)
def test_formats_only_python_that_was_formatted_before(formatter, path, text, before, expected):
    assert formatter.format(path, text, before) == expected


def test_a_syntax_error_shows_the_line(formatter):
    with pytest.raises(AgentError, match=r"a\.py is not valid Python.*The line is: y = = 2"):
        formatter.format("a.py", "x = 1\ny = = 2\n", "x = 1\n")


def test_the_code_is_not_executed(formatter, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # A file with this name could take the place of the real ruff.
    Path("ruff.py").write_text("raise SystemExit(3)", encoding="utf-8")
    text = "from pathlib import Path\n\nPath('executed').touch()\n"
    assert '"executed"' in formatter.format("a.py", text)
    assert [path.name for path in tmp_path.iterdir()] == ["ruff.py"]


def test_the_version_is_the_same_as_in_the_ci():
    pinned = re.search(r'"ruff==([\d.]+)"', (ROOT / "agents/pyproject.toml").read_text(encoding="utf-8"))
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"ruff==([\d.]+)", workflow)) == {pinned[1]}
