"""The tests of the tables need TEST_DATABASE_URL, an empty database. The CI sets it."""

import uuid

import pytest
from platform_agent import cli
from platform_agent.conversation import Event, open_conversations
from platform_agent.spending import open_model_calls
from platform_agent.tokens import Tokens
from test_checkpoints import DATABASE_URL
from test_run import gateway  # noqa: F401 - a fixture

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
COLUMNS = ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens")


def test_each_call_has_its_input_and_output(gateway):  # noqa: F811
    cli.main()
    calls = [tokens for *_, tokens, _, _ in gateway.model_calls.rows]
    assert calls == [Tokens(100, 90, 10, 45, 4)] * 3
    assert all(call.input + call.output == call.total for call in calls)
    # The conversation has the same numbers, and the pull request still has the total.
    assert [event.used for event in gateway.events.saved.values() if event.tokens] == calls
    assert "| 200 | US$ 0.0050 |" in gateway.pulls[0]["body"]


def test_what_the_gateway_did_not_send_is_not_zero(gateway):  # noqa: F811
    gateway.usage = {"prompt_tokens": 90, "completion_tokens": 0, "total_tokens": 90}
    cli.main()
    assert {tokens for *_, tokens, _, _ in gateway.model_calls.rows} == {Tokens(90, 90, 0)}


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({}, Tokens()),
        ({"total_tokens": 5}, Tokens(5)),
        ({"prompt_tokens": 3, "completion_tokens": 2}, Tokens(5, 3, 2)),
        ({"total_tokens": 5, "prompt_tokens_details": None}, Tokens(5)),
        ({"total_tokens": 5, "prompt_tokens_details": {"cached_tokens": 0}}, Tokens(5, cached=0)),
    ],
)
def test_reads_what_is_there(usage, expected):
    assert Tokens.from_usage(usage) == expected


def test_shows_only_what_is_known():
    assert str(Tokens(1500)) == "1,500 tokens"
    assert str(Tokens(1500, 1400, 100, 0)) == "1,500 tokens: 1,400 in, 0 of them from the cache, 100 out"


@needs_postgres
def test_the_rows_from_before_are_kept():
    run_id = f"1-{uuid.uuid4().hex}"
    old = Event(run_id, "code", "coder", "me", "app", "message", {"text": "x"}, tokens=7)
    with open_model_calls(DATABASE_URL) as calls, open_conversations(DATABASE_URL) as events:
        calls.add(run_id, "coder", "model", Tokens(7), 0.1)
        events.append(old)
        drop = ", ".join(f"DROP COLUMN {name}" for name in COLUMNS)
        for table in ("model_calls", "conversation_events"):
            calls.connection.execute(f"ALTER TABLE {table} {drop}")
    with open_model_calls(DATABASE_URL) as calls, open_conversations(DATABASE_URL) as events:
        calls.add(run_id, "coder", "model", Tokens(100, 90, 10, 45, 4), 0.1)
        query = f"SELECT tokens, {', '.join(COLUMNS)} FROM model_calls WHERE run_id = %s ORDER BY id"  # noqa: S608
        rows = calls.connection.execute(query, (run_id,)).fetchall()
        assert rows == [(7, None, None, None, None), (100, 90, 10, 45, 4)]
        assert events.events(run_id) == [old]
