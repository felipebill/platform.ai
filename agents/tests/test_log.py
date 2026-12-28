import json
import re

import pytest
from platform_agent import cli, log


@pytest.fixture(autouse=True)
def reset():
    yield
    log.configure(as_json=False)


def written(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_each_line_is_an_object_with_the_ids_of_its_place(capsys):
    log.configure(as_json=True)
    with log.context(run_id="1-a"):
        with log.context(step="read"):
            log.say("\nção\nin two lines\n")
        log.warn("slow")
    log.say("broken", "error", details="Traceback")
    first, second, third = written(capsys)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", first.pop("time"))
    assert first == {"level": "info", "message": "ção\nin two lines", "run_id": "1-a", "step": "read"}
    assert (second["level"], second["message"], "step" in second) == ("warning", "slow", False)
    assert (third["level"], third["details"], "run_id" in third) == ("error", "Traceback", False)


def test_a_person_reads_text(capsys):
    log.say("Hello")
    with log.context(request_id="7", run_id="1-a"):
        log.warn("slow")
    assert capsys.readouterr().out == "Hello\n[1-a] Warning: slow\n"


@pytest.mark.parametrize("as_json", [True, False])
def test_no_line_has_a_secret(capsys, as_json):
    log.configure(as_json=as_json, secrets=["hunter22", ""])
    log.say("hunter22 and postgresql://me:p4ss@host/db", details="sk-0123456789abcdefgh hunter22")
    output = capsys.readouterr().out
    assert output.count("[hidden]") == 4
    for secret in ("hunter22", "p4ss", "sk-0"):
        assert secret not in output


def test_a_long_text_is_cut_after_its_secrets_are_hidden(capsys):
    log.configure(as_json=True, secrets=["hunter22"])
    log.say("x" * (log.MAX_MESSAGE - 4) + "hunter22" + "y" * 100)
    [line] = written(capsys)
    assert "hunt" not in line["message"]
    assert line["message"].endswith("more characters)")


def test_the_passwords_of_the_settings_are_hidden(capsys):
    env = {"LITELLM_KEY_CODER": "sk-short", "PLATFORM_DATABASE_URL": "postgresql://me:p%40ssword@host/db"}
    cli._configure_log(env, "worker")
    log.say("sk-short p%40ssword p@ssword")
    assert capsys.readouterr().out == "[hidden] [hidden] [hidden]\n"


def test_only_the_processes_without_a_terminal_write_json(capsys):
    for command, expected in [("worker", True), ("source", True), ("run", False), ("status", False)]:
        cli._configure_log({"PLATFORM_LOG": "json"}, command)
        assert log.is_json() is expected


def test_the_last_error_of_a_process_is_json_too(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_LOG", "json")
    monkeypatch.setattr("sys.argv", ["platform-agent", "source", "--agent", "nobody"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    [line] = written(capsys)
    assert line["level"] == "error"
    assert line["message"].startswith("Failed: ")


def test_another_format_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_LOG", "xml")
    monkeypatch.setattr("sys.argv", ["platform-agent", "source"])
    with pytest.raises(SystemExit, match="must be text or json"):
        cli.main()
