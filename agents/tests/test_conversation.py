"""Record what the agents receive and answer.

The tests with Postgres need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import json
import re
import uuid
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from platform_agent import cli
from platform_agent.conversation import Event, Recorder, open_conversations
from platform_agent.errors import ServiceError
from platform_agent.hiding import HIDDEN
from platform_agent.tokens import Tokens
from test_checkpoints import DATABASE_URL, KEY, TOKEN, continue_run, saved, stop  # noqa: F401 - a fixture
from test_run import PROPOSAL, FakeEvents, gateway, read, use  # noqa: F401 - a fixture

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
PRIVATE_KEY = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\ndef==\n-----END RSA PRIVATE KEY-----"


def event(run_id, **fields):
    return Event(run_id, "code", "coder", "me", "app", "message", {"text": "x"}, **fields)


def conversation(gateway, run_id):  # noqa: F811
    """From where the run saved it."""
    with cli.open_conversations(DATABASE_URL) as conversations:
        return conversations.events(run_id)


def test_the_conversation_can_be_rebuilt_in_order(gateway, saved, capsys):  # noqa: F811
    cli.main()
    run_id = re.search(r"^Run (12-[0-9a-f]{8})\.", capsys.readouterr().out, re.MULTILINE)[1]
    events = conversation(gateway, run_id)
    coder = [event for event in events if event.agent == "coder"]
    assert [event.kind for event in coder] == [
        "message",
        "message",
        "message",
        "tool_call",
        "tool_result",
        "message",
    ]
    system, task, question, call, result, answer = (event.content for event in coder)
    assert (system["role"], task["role"]) == ("system", "user")
    assert "Explain how to run" in task["text"]
    assert question["tool_calls"] == [call]
    assert call["args"] == {"path": "README.md"}
    assert result["id"] == call["id"]
    assert "# Demo" in result["text"]
    assert PROPOSAL["title"] in answer["text"]
    assert [(event.tokens, event.cost) for event in coder if event.tokens] == [(100, 0.0025)] * 2
    assert {(event.organization, event.repository, event.step) for event in coder} == {("me", "app", "code")}
    # The reviewer comes after it, in its own conversation.
    assert events[: len(coder)] == coder
    assert {(event.step, event.agent) for event in events[len(coder) :]} == {("review", "reviewer")}


def test_a_failed_run_has_its_attempts_and_its_error(gateway, saved, capsys, monkeypatch):  # noqa: F811
    bad = {**PROPOSAL, "changes": [{**PROPOSAL["changes"][0], "path": ".github/x.yml"}]}
    gateway.answers = [bad] * 3
    run_id = stop(capsys, "blocked path")
    events = conversation(gateway, run_id)
    assert sum("Rejected: blocked path" in event.content["text"] for event in events) == 2
    assert [event.kind for event in events].count("error") == 1
    assert events[-1].kind == "error"
    assert "blocked path" in events[-1].content["text"]

    # What happens later comes after it.
    gateway.answers = [read("README.md"), PROPOSAL]
    continue_run(monkeypatch, run_id)
    longer = conversation(gateway, run_id)
    assert longer[: len(events)] == events
    assert longer[-1].agent == "reviewer"


def test_an_error_outside_the_agents_is_there_too(gateway, saved, capsys):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    last = conversation(gateway, run_id)[-1]
    assert (last.kind, last.step, last.agent) == ("error", "publish", "")
    assert last.content == {"type": "McpError", "text": last.content["text"]}


def test_each_attempt_with_a_temporary_failure_is_there(gateway, capsys):  # noqa: F811
    gateway.model_errors = [(503, {"message": "The model is busy"})] * 2
    cli.main()
    errors = [event for event in gateway.events.saved.values() if event.kind == "error"]
    assert ["The model is busy" in event.content["text"] for event in errors] == [True, True]


def test_the_decision_of_the_person_is_there_once(gateway, saved, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--plan"])
    gateway.plan_answers = [{"summary": "Add it.", "files": [{"path": "README.md", "change": "Add it."}]}]
    cli.main()
    run_id = re.search(r"^Run (12-[0-9a-f]{8})\.", capsys.readouterr().out, re.MULTILINE)[1]
    code = re.match(r"## 📋 Plan `(\w+)`", gateway.comments[0][1])[1]
    gateway.say("me", f"/approve {code} Be short.")
    # The process stops after the step records it, and before the checkpoint.
    approve = cli.Steps.approve

    def stopped(steps, state, node):
        approve(steps, state, node)
        raise ServiceError("the process stopped")

    monkeypatch.setattr(cli.Steps, "approve", stopped)
    with pytest.raises(SystemExit, match="the process stopped"):
        continue_run(monkeypatch, run_id)
    monkeypatch.setattr(cli.Steps, "approve", approve)
    continue_run(monkeypatch, run_id)
    [decision] = [event for event in conversation(gateway, run_id) if event.kind == "decision"]
    assert decision.content == {
        "author": "me",
        "place": "GitHub",
        "of": "plan",
        "plan": code,
        "approved": True,
        "text": "Be short.",
        "url": "https://github.com/me/app/issues/12#issuecomment-2",
    }


def test_a_key_in_a_file_or_in_an_error_is_never_saved(gateway, capsys):  # noqa: F811
    """In memory, because the checkpoint keeps the files as they are."""
    secrets = [KEY, TOKEN, "sk-proj-abcdefghijklmnopqrstuvwxyz", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"]
    gateway.commits["c0"]["README.md"] = "\n".join(["# Demo", *secrets, PRIVATE_KEY])
    gateway.failing_tool = "create_branch"
    gateway.tool_errors = [f"refused: {' '.join(secrets)}"]
    run_id = stop(capsys, "refused")
    events = conversation(gateway, run_id)
    everything = repr(events)
    for secret in [*secrets, "MIIabc"]:
        assert secret not in everything
    [result] = [event for event in events if event.kind == "tool_result" and event.agent == "coder"]
    assert "# Demo" in result.content["text"]
    assert result.content["text"].count(HIDDEN) == 5
    assert events[-1].content["text"].count(HIDDEN) == 4


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("sk-ab", "sk-ab"),
        ("task-management-with-many-words", "task-management-with-many-words"),
        ("ghs_123456_abc.def-ghijklmnop end", f"{HIDDEN} end"),
        ("github_pat_11ABCDEFG0abcdefghijkl", HIDDEN),
        ("postgresql://user:p4ss@host/db", f"postgresql://{HIDDEN}@host/db"),
        ("redis://:p4ss@host/0", f"redis://{HIDDEN}@host/0"),
        ("https://example.com/a:b", "https://example.com/a:b"),
        (PRIVATE_KEY.replace("\n", "\\n") + " end", f"{HIDDEN} end"),
        ("-----BEGIN PRIVATE KEY-----\nMIIcut", HIDDEN),
        ("the exact value: hunter2!", f"the exact value: {HIDDEN}"),
        ("a\0b\ud800", "a\ufffdb?"),
    ],
)
def test_hides_what_looks_like_a_key(text, expected):
    store = FakeEvents()
    recorder = Recorder(store, "1", "me/app", ["hunter2!", ""])
    recorder.add("message", {"list": [{text: text}]}, step="code")
    [saved_event] = store.saved.values()
    assert saved_event.content == {"list": [{expected: expected}]}


def test_a_failure_to_record_stops_the_run(gateway, capsys, monkeypatch):  # noqa: F811
    def fail(event):
        raise ServiceError("cannot record the conversation")

    monkeypatch.setattr(gateway.events, "append", fail)
    stop(capsys, "cannot record the conversation")
    assert gateway.prompts == []
    assert gateway.writes == []


@needs_postgres
def test_the_same_event_is_saved_once():
    first, second = event(f"1-{uuid.uuid4().hex}"), None
    second = event(first.run_id)
    with open_conversations(DATABASE_URL) as conversations:
        for item in (first, first, second, first):
            conversations.append(item)
        assert conversations.events(first.run_id) == [first, second]


@needs_postgres
def test_an_event_never_changes():
    item = event(f"1-{uuid.uuid4().hex}")
    with open_conversations(DATABASE_URL) as conversations:
        conversations.append(item)
        with pytest.raises(psycopg.errors.RaiseException, match="never changes"):
            conversations.connection.execute("UPDATE conversation_events SET step = 'x'")


@needs_postgres
def test_deletes_whole_runs_after_the_time_in_the_settings(monkeypatch, capsys, tmp_path):
    old, active = (f"1-{uuid.uuid4().hex}" for _ in range(2))
    long_ago = datetime.now(UTC) - timedelta(days=31)
    with open_conversations(DATABASE_URL) as conversations:
        for item in (event(old), event(active)):
            conversations.append(replace(item, created_at=long_ago))
        conversations.append(event(active))
        monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
        monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
        monkeypatch.setattr("sys.argv", ["platform-agent", "clean"])
        cli.main()
        assert "of 0 runs" in capsys.readouterr().out
        monkeypatch.setenv("PLATFORM_CONVERSATION_DAYS", "30")
        cli.main()
        assert "of 1 runs" in capsys.readouterr().out
        assert conversations.events(old) == []
        assert len(conversations.events(active)) == 2


@pytest.mark.parametrize("days", ["0", "-1", "soon", "1.5"])
def test_a_wrong_time_deletes_nothing(monkeypatch, days):
    monkeypatch.setenv("PLATFORM_CONVERSATION_DAYS", days)
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "unused")
    monkeypatch.setattr("sys.argv", ["platform-agent", "clean"])
    with pytest.raises(SystemExit, match="must be a number of days"):
        cli.main()


def test_prints_the_conversation(gateway, saved, capsys, monkeypatch):  # noqa: F811
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    monkeypatch.setattr("sys.argv", ["platform-agent", "log", run_id])
    cli.main()
    printed = capsys.readouterr().out
    tokens = "100 tokens: 90 in, 45 of them from the cache, 10 out, 4 of them reasoning"
    assert re.search(rf"^#3 .* message \(code, coder, {tokens}, US\$ 0\.0025\)$", printed, re.MULTILINE)
    assert "3 calls to the model, with 300 tokens. From the cache: 135 of 270 input tokens (50%)." in printed
    assert re.search(r"^#\d+ .* error \(publish\)$", printed, re.MULTILINE)
    monkeypatch.setattr("sys.argv", ["platform-agent", "log", "12-nothing"])
    with pytest.raises(SystemExit, match="there is no conversation of run 12-nothing"):
        cli.main()


@pytest.fixture
def log_command(monkeypatch, tmp_path):
    run_id = "12-log"
    store = FakeEvents()
    recorder = Recorder(store, run_id, "me/app")
    for step, agent, text, tokens in (
        ("review", "reviewer", "First review", Tokens(100, 90, 10, 45)),
        ("code", "coder", "Correction", Tokens(200, 180, 20, 0)),
        ("review", "reviewer", "Second review", Tokens(40, 30, 10, 15)),
    ):
        recorder.add("message", {"text": text}, step=step, agent=agent, tokens=tokens)
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "unused")
    use(monkeypatch, "open_conversations", lambda url: nullcontext(store))

    def show(*options):
        monkeypatch.setattr("sys.argv", ["platform-agent", "log", run_id, *options])
        cli.main()

    return show


@pytest.mark.parametrize("options", [(), ("--short",)])
def test_log_shows_only_the_chosen_step_with_original_numbers(log_command, capsys, options):
    log_command(*options)
    full = capsys.readouterr().out
    log_command(*options, "--step", "review")
    filtered = capsys.readouterr().out
    headers = [line for line in full.splitlines() if line.startswith(("#1 ", "#3 "))]
    assert len(headers) == 2
    assert [line for line in filtered.splitlines() if line.startswith("#")] == headers
    assert "Correction" not in filtered
    assert ('"text": "First review"' in filtered) == (not options)
    assert ('"text": "Second review"' in filtered) == (not options)
    assert filtered.splitlines()[-1] == (
        "2 calls to the model, with 140 tokens. From the cache: 60 of 120 input tokens (50%)."
    )


def test_log_lists_recorded_steps_when_the_chosen_step_has_no_messages(log_command, capsys):
    with pytest.raises(SystemExit) as stopped:
        log_command("--step", "plan")
    assert stopped.value.code not in (None, 0)
    message = str(stopped.value)
    for step in ("plan", "code", "review"):
        assert step in message
    assert capsys.readouterr().out == ""


def test_log_tool_headlines_and_short_mode(monkeypatch, capsys, tmp_path):
    run_id = "12-log"
    store = FakeEvents()
    recorder = Recorder(store, run_id, "me/app")
    recorder.add("message", {"text": "Read these files."}, step="code", agent="coder")
    for call_id, name, args in (
        ("first", "get_file_contents", {"path": "README.md"}),
        ("second", "get_file_contents", {"path": "docs/line\nbreak.md"}),
        ("third", "get_repository_tree", {}),
        ("fourth", "get_file_contents", {"path": r"docs/line\nbreak.md"}),
    ):
        recorder.add("tool_call", {"id": call_id, "name": name, "args": args}, step="code", agent="coder")
    for call_id, name in (
        ("fourth", "get_file_contents"),
        ("third", "get_repository_tree"),
        ("second", "get_file_contents"),
        ("first", "get_file_contents"),
    ):
        recorder.add(
            "tool_result", {"id": call_id, "name": name, "text": "the result"}, step="code", agent="coder"
        )
    recorder.add(
        "tool_result",
        {"id": "first", "name": "get_file_contents", "text": "no matching call in this step"},
        step="review",
        agent="reviewer",
    )
    events = store.events(run_id)
    expected = [
        "message (code, coder)",
        "tool_call (code, coder): get_file_contents README.md",
        r"tool_call (code, coder): get_file_contents docs/line\nbreak.md",
        "tool_call (code, coder): get_repository_tree",
        r"tool_call (code, coder): get_file_contents docs/line\\nbreak.md",
        r"tool_result (code, coder): get_file_contents docs/line\\nbreak.md",
        "tool_result (code, coder): get_repository_tree",
        r"tool_result (code, coder): get_file_contents docs/line\nbreak.md",
        "tool_result (code, coder): get_file_contents README.md",
        "tool_result (review, reviewer): get_file_contents",
    ]
    headlines = [
        f"#{number} {item.created_at.astimezone():%Y-%m-%d %H:%M:%S} {suffix}"
        for number, (item, suffix) in enumerate(zip(events, expected, strict=True), 1)
    ]
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "unused")
    use(monkeypatch, "open_conversations", lambda url: nullcontext(store))
    argv = ["platform-agent", "log", run_id]

    monkeypatch.setattr("sys.argv", [*argv, "--short"])
    cli.main()
    assert capsys.readouterr().out.splitlines() == headlines

    monkeypatch.setattr("sys.argv", argv)
    cli.main()
    assert capsys.readouterr().out == "".join(
        f"{headline}\n{json.dumps(item.content, indent=2, ensure_ascii=False)}\n\n"
        for headline, item in zip(headlines, events, strict=True)
    )
