"""Tests for the platform-agent command line."""

from contextlib import nullcontext
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
from platform_agent import cli
from platform_agent.attempts import Failure
from platform_agent.events import RequestEvent, make_task_key
from platform_agent.guardrails import MAX_FILE_BYTES
from test_run import use


def test_version_without_gateway(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("sys.argv", ["platform-agent", "--version"])
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("LITELLM_KEY_PLATFORM", raising=False)
    monkeypatch.delenv("LITELLM_BASE_URL", raising=False)

    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == 0
    output = capsys.readouterr()
    assert output.out == f"platform-agent {version('platform-agent')}\n"
    assert output.err == ""


@pytest.mark.parametrize(
    ("arguments", "runs", "footer"),
    [
        ([], ["1-a", "2-a", "3-a"], "3 failed tasks."),
        (["--last", "2"], ["2-a", "3-a"], "3 failed tasks (showing 2)."),
        (["--last", "10"], ["1-a", "2-a", "3-a"], "3 failed tasks."),
    ],
)
def test_failed_lists_the_requested_tasks(monkeypatch, tmp_path, capsys, arguments, runs, footer):
    failures = [
        Failure(
            event=RequestEvent(
                version=1,
                source="github",
                request_id=str(number),
                task_key=make_task_key("github", "me/app", str(number)),
                author="me",
                text=f"# Issue {number}",
                agent="coder",
            ),
            run_id=f"{number}-a",
            attempts=3,
            reason="The model stopped",
            at=datetime(2026, 1, number, tzinfo=timezone.utc),
        )
        for number in range(1, 4)
    ]
    monkeypatch.setattr("sys.argv", ["platform-agent", "failed", *arguments])
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_LOG", "text")
    use(monkeypatch, "database_url_of", lambda _: "unused")
    use(monkeypatch, "open_requests", lambda _: nullcontext(SimpleNamespace(failed=lambda: failures)))

    cli.main()

    output = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in output[:-1] if line and not line.startswith(" ")] == runs
    assert output[-1] == footer


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_failed_rejects_invalid_last_before_database_access(monkeypatch, capsys, value):
    monkeypatch.setattr("sys.argv", ["platform-agent", "failed", "--last", value])
    use(monkeypatch, "database_url_of", lambda _: pytest.fail("should not need a database"))

    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == 2
    assert "error: argument --last: must be a positive integer" in capsys.readouterr().err


def test_the_agents_can_read_all_the_code():
    """A file that is too large made the coder deliver only the tests of an issue."""
    folder = Path(cli.__file__).parents[2]
    files = [path for name in ("src", "tests", "definitions") for path in (folder / name).rglob("*.*")]
    large = [path.name for path in files if path.suffix != ".pyc" and path.stat().st_size > MAX_FILE_BYTES]
    assert large == []
