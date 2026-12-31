"""Which version of each agent a run used.

The tests with Postgres need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import json
import shutil
from dataclasses import replace

import pytest
from platform_agent import cli
from platform_agent.definitions import load_agent, load_named_agent
from platform_agent.run_attempts import open_run_attempts
from platform_agent.runtime import Agent
from platform_agent.spending import open_model_calls
from platform_agent.tokens import Tokens
from test_checkpoints import DATABASE_URL, continue_run, stop
from test_definitions import DEFINITION, PROMPT, write_definition
from test_run import PROPOSAL, gateway, read, use  # noqa: F401 - a fixture

AGENT = Agent("coder", "Prompt", ("get_file_contents",), "default", "Writes.", {"max_cost": 0.5})
needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def definitions(monkeypatch, tmp_path):
    """A copy of the definitions, to change."""
    folder = tmp_path / "definitions"
    shutil.copytree(cli.DEFINITIONS_DIR, folder)
    monkeypatch.setattr(cli, "DEFINITIONS_DIR", folder)
    return folder


def show(monkeypatch, capsys, *arguments):
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", *arguments])
    cli.main()
    return capsys.readouterr().out


@pytest.mark.parametrize(
    "change",
    [
        {"name": "other"},
        {"prompt": "Prompt."},
        {"tools": ()},
        {"model": "other"},
        {"description": "Other."},
        {"limits": {}},
    ],
)
def test_any_change_is_another_version(change):
    assert replace(AGENT).version == AGENT.version
    assert replace(AGENT, **change).version != AGENT.version


def test_the_version_does_not_depend_on_the_computer(tmp_path):
    """Git on Windows changes the ends of the lines, and the order of the fields says nothing."""
    versions = set()
    for name, data, prompt in [
        ("linux", DEFINITION, PROMPT),
        ("windows", dict(reversed(DEFINITION.items())), PROMPT.replace("\n", "\r\n")),
    ]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "coder.md").write_bytes(prompt.encode())
        write_definition(tmp_path / name / "coder.yaml", data)
        versions.add(load_agent(tmp_path / name / "coder.yaml").version)
    assert len(versions) == 1


def test_a_run_that_continues_with_another_version_has_both(
    gateway,  # noqa: F811
    definitions,
    monkeypatch,
    capsys,
):
    gateway.answers = [read("README.md"), {**PROPOSAL, "title": "no"}] * 3
    gateway.failing_tool = "get_file_contents"
    before = load_named_agent(definitions, "coder")
    run_id = stop(capsys, "GitHub is down")
    with (definitions / "coder.md").open("a", encoding="utf-8") as prompt:
        prompt.write("\nWrite less.\n")
    after = load_named_agent(definitions, "coder")
    gateway.failing_tool = None
    gateway.answers = [read("README.md"), PROPOSAL]
    continue_run(monkeypatch, run_id)
    used = [row[-1] for row in gateway.model_calls.rows if row[1] == "coder"]
    assert list(dict.fromkeys(used)) == [before.version, after.version]
    assert gateway.model_calls.versions[before.version]["prompt"] == before.prompt
    # The change in the pull request is of the second one.
    assert f"| coder | `{after.version}` |" in gateway.pulls[0]["body"]


def test_lists_the_definitions_of_the_checkout(definitions, monkeypatch, capsys):
    output = show(monkeypatch, capsys)
    for name in ("code-lead", "coder", "docs-writer", "lead", "planner", "reviewer", "test-writer"):
        assert f"{load_named_agent(definitions, name).version}  {name}: " in output


@needs_postgres
def test_shows_a_run_and_the_content_of_a_version(gateway, monkeypatch, capsys):  # noqa: F811
    use(monkeypatch, "open_model_calls", lambda _: open_model_calls(DATABASE_URL))
    use(monkeypatch, "open_run_attempts", lambda _: open_run_attempts(DATABASE_URL))
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id = '1-versions'")
        calls.add("1-versions", "coder", "model", Tokens(1), 0.1)
        # As in a row from before the column.
        calls.connection.execute("UPDATE model_calls SET platform_version = NULL WHERE run_id = '1-versions'")
        for _ in range(2):
            calls.save_version(AGENT.name, AGENT.version, AGENT.content)
            calls.add("1-versions", "coder", "model", Tokens(1), 0.1, AGENT.version)
    title, old, new = show(monkeypatch, capsys, "1-versions").splitlines()
    assert title == "Before the attempts were recorded, so the worker and the commit are unknown:"
    assert old == "  unknown       coder, unknown platform, model: 1 calls, US$ 0.1000"
    assert new.startswith(f"  {AGENT.version}  coder, platform ")
    assert new.endswith(", model: 2 calls, US$ 0.2000")

    output = show(monkeypatch, capsys, AGENT.version)
    assert json.loads(output[output.index("{") : output.rindex("}") + 1])["limits"] == {"max_cost": 0.5}
    assert output.endswith("\nPrompt\n")
    for unknown, message in [
        ("2-x", "no attempt and no call to the model in the run 2-x"),
        ("abc", "no run used the version"),
    ]:
        with pytest.raises(SystemExit, match=message):
            show(monkeypatch, capsys, unknown)


@needs_postgres
def test_the_table_of_the_version_before_gets_the_new_columns():
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute(
            "ALTER TABLE model_calls DROP COLUMN agent_version, DROP COLUMN platform_version"
        )
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id = '1-old'")
        calls.add("1-old", "coder", "model", Tokens(1), None, "abc")
        assert [use.version for use in calls.uses("1-old")] == ["abc"]
