"""The conversation of a run in parts, for the pages.

A run can read many files, so only the texts of one part leave the database. The rest is a short
line for each event: enough to join a tool call with its result, and to add the costs.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import class_row

from .conversation import Kind

MAX_MESSAGES = 200

# The search looks only at what the page shows: not at ids, nor at a tool call twice, because it is
# in the answer of the model and in its own event.
_LINES = """
SELECT position, step, agent, kind, content->>'id' AS call_id, input_tokens, output_tokens, cached_tokens,
    reasoning_tokens, cost, created_at,
    sum(cost) OVER (ORDER BY position) AS total_cost,
    %(search)s = '' OR EXISTS (
        SELECT FROM jsonb_path_query(jsonb_build_array(content - '{id,role,type,tool_calls}'::text[], (
            SELECT jsonb_agg(asked - 'id') FROM jsonb_array_elements(content->'tool_calls') AS asked
            WHERE NOT EXISTS (
                SELECT FROM conversation_events AS called WHERE called.run_id = %(run_id)s
                    AND called.kind = 'tool_call' AND called.content->>'id' = asked->>'id'
            )
        )), 'strict $.**') AS value
        WHERE jsonb_typeof(value) = 'string' AND strpos(lower(value #>> '{}'), lower(%(search)s)) > 0
    ) AS is_found
FROM conversation_events WHERE run_id = %(run_id)s ORDER BY position
"""
_CONTENTS = "SELECT position, content FROM conversation_events WHERE run_id = %s AND position = ANY(%s)"


@dataclass(frozen=True)
class ToolUse:
    name: str
    # In JSON.
    input: str
    # Empty while the tool works, and when the run stopped before the answer.
    output: str | None


@dataclass(frozen=True)
class DecisionMade:
    author: str
    place: str
    # `plan` or `change`.
    of: str
    approved: bool
    url: str


@dataclass(frozen=True)
class RunMessage:
    # The same number as in `platform-agent log`.
    number: int
    step: str
    agent: str
    kind: Kind
    # system, user or assistant. Empty in what is not a message.
    role: str
    text: str
    # What a tool call used. In an answer of the model, only what did not become a tool call, such as
    # the final answer with its fields.
    tools: list[ToolUse]
    # How many tools an answer asked for, also the ones that are messages of their own.
    asked: int
    decision: DecisionMade | None
    at: datetime
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    reasoning_tokens: int | None
    cost: float | None
    # Of the run until here. Empty before the first cost.
    total_cost: float | None


@dataclass(frozen=True)
class Conversation:
    messages: list[RunMessage]
    # That the search found, or all of them.
    count: int
    has_earlier: bool
    has_later: bool
    # False when it was deleted, or when nothing happened yet.
    is_recorded: bool


@dataclass(frozen=True)
class _Line:
    position: int
    step: str
    agent: str
    kind: Kind
    call_id: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    reasoning_tokens: int | None
    cost: float | None
    created_at: datetime
    total_cost: float | None
    is_found: bool


def read_messages(
    connection: psycopg.Connection,
    run_id: str,
    *,
    after: int = 0,
    before: int | None = None,
    search: str = "",
    limit: int = 50,
) -> Conversation:
    """The first ones after a number. With `before`, the last ones before it."""
    with connection.cursor(row_factory=class_row(_Line)) as cursor:
        lines = cursor.execute(_LINES, {"run_id": run_id, "search": search.strip()}).fetchall()
    results = _pair(lines)
    paired = {result.position for result in results.values()}
    found = [
        line
        for line in lines
        if line.position not in paired
        and (line.is_found or (line.position in results and results[line.position].is_found))
    ]
    if before is not None:
        part = [line for line in found if line.position < before][-limit:]
    else:
        part = [line for line in found if line.position > after][:limit]

    wanted = [line.position for line in part]
    wanted += [results[number].position for number in wanted if number in results]
    contents = dict(connection.execute(_CONTENTS, (run_id, wanted)).fetchall())
    called = {line.call_id for line in lines if line.kind == "tool_call"}
    messages = [
        _message(line, contents[line.position], _result(results.get(line.position), contents), called)
        for line in part
        # `platform-agent clean` can delete them between the two questions.
        if line.position in contents
    ]
    return Conversation(
        messages=messages,
        count=len(found),
        has_earlier=bool(part) and found[0].position < part[0].position,
        has_later=bool(part) and found[-1].position > part[-1].position,
        is_recorded=bool(lines),
    )


def _pair(lines: Sequence[_Line]) -> dict[int, _Line]:
    """The result of each tool call, by the position of the call. They can arrive in any order."""
    waiting: dict[str | None, int] = {}
    results = {}
    for line in lines:
        if line.kind == "tool_call":
            waiting[line.call_id] = line.position
        elif line.kind == "tool_result" and line.call_id in waiting:
            results[waiting.pop(line.call_id)] = line
    return results


def _result(line: _Line | None, contents: dict[int, dict[str, Any]]) -> str | None:
    return contents.get(line.position, {}).get("text") if line else None


def _message(line: _Line, content: dict[str, Any], output: str | None, called: set[str | None]) -> RunMessage:
    asked = content.get("tool_calls", [])
    tools = [_tool(call, None) for call in asked if call.get("id") not in called]
    decision = None
    if line.kind == "tool_call":
        tools = [_tool(content, output)]
    elif line.kind == "decision":
        decision = DecisionMade(
            author=content.get("author", ""),
            # The ones from before the pages have no place.
            place=content.get("place", "GitHub"),
            of=content.get("of", "plan"),
            approved=bool(content.get("approved")),
            url=content.get("url", ""),
        )
    return RunMessage(
        number=line.position,
        step=line.step,
        agent=line.agent,
        kind=line.kind,
        role=content.get("role", ""),
        text=content.get("text") or content.get("refusal") or "",
        tools=tools,
        asked=len(asked),
        decision=decision,
        at=line.created_at,
        input_tokens=line.input_tokens,
        output_tokens=line.output_tokens,
        cached_tokens=line.cached_tokens,
        reasoning_tokens=line.reasoning_tokens,
        cost=line.cost,
        total_cost=line.total_cost,
    )


def _tool(call: dict[str, Any], output: str | None) -> ToolUse:
    return ToolUse(
        str(call.get("name", "")), json.dumps(call.get("args", {}), indent=2, ensure_ascii=False), output
    )
