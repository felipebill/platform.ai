"""Tests for the platform-agent command line."""

from importlib.metadata import version

import pytest
from platform_agent import cli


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
