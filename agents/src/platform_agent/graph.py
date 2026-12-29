"""The order of the steps of a run, as a graph that is saved after each step.

This is the only module that knows LangGraph (ADR 0004). What each step does is in `steps.py`.
"""

import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy, interrupt
from langsmith import tracing_context
from psycopg.rows import dict_row

from .errors import AgentError, ServiceError, TemporaryError
from .log import context, say
from .steps import RunState, Steps, after_approve, after_ask, after_check, after_read, after_review

# Who does the work of a step.
MODEL = {"kind": "model"}
CODE = {"kind": "code"}
PERSON = {"kind": "person"}

STEP_STYLES = {
    "model": ("LLM", "#dbeafe", "#2563eb"),
    "code": ("Deterministic", "#dcfce7", "#15803d"),
    "person": ("Human approval", "#fef3c7", "#b45309"),
}


def _should_retry(error: Exception) -> bool:
    if not isinstance(error, TemporaryError):
        return False
    say(f"Temporary failure: {error}")
    return True


# Waits 5, 15 and 45 seconds. Together they pass the one minute of most limits of requests.
RETRY = RetryPolicy(
    initial_interval=5, backoff_factor=3, max_attempts=4, jitter=False, retry_on=_should_retry
)


def build(steps: Steps | None, checkpoints: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    graph = StateGraph(RunState)

    def add_step(name: str, metadata: dict[str, str], retry: RetryPolicy | None = None) -> None:
        action = getattr(steps, name) if steps is not None else _diagram_only
        if metadata is PERSON:
            action = _wait_for_person(action)
        if steps is not None:
            action = _recorded(steps, name, _with_time(steps, action))
            if steps.before_step:
                action = _after(steps.before_step, action)
            action = _with_name(name, action)
        graph.add_node(name, action, metadata=metadata, retry_policy=retry)

    add_step("read", CODE, RETRY)
    add_step("plan", MODEL, RETRY)
    add_step("ask", CODE, RETRY)
    add_step("approve", PERSON, RETRY)
    add_step("code", MODEL, RETRY)
    add_step("check", CODE)
    add_step("review", MODEL, RETRY)
    add_step("publish", CODE, RETRY)

    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", after_read, {"plan first": "plan", "no plan": "code"})
    graph.add_edge("plan", "ask")
    graph.add_conditional_edges("ask", after_ask, {"wait for the answer": "approve", "dry run": END})
    graph.add_conditional_edges("approve", after_approve, {"approved": "code", "rejected": "plan"})
    graph.add_edge("code", "check")
    # The only way out of `code` is through `check`, so nothing is published without it.
    graph.add_conditional_edges(
        "check",
        after_check,
        {
            "changes to review": "review",
            "ready to publish": "publish",
            "dry run": END,
            "nothing to change": END,
        },
    )
    graph.add_conditional_edges(
        "review",
        after_review,
        {"problems to correct": "code", "ready to publish": "publish", "dry run": END},
    )
    graph.add_edge("publish", END)
    return graph.compile(checkpointer=checkpoints)


def _after(check: Callable[[], None], step: Callable[[RunState], RunState]) -> Callable[[RunState], RunState]:
    def action(state: RunState) -> RunState:
        check()
        return step(state)

    return action


def _with_time(steps: Steps, step: Callable[[RunState], RunState]) -> Callable[[RunState], RunState]:
    """Only the steps use the time of the run, so waiting between them is free."""

    def action(state: RunState) -> RunState:
        with steps.budget.working():
            return step(state)

    return action


def _recorded(
    steps: Steps, name: str, step: Callable[[RunState], RunState]
) -> Callable[[RunState], RunState]:
    """When each attempt of a step started and how it ended."""

    def action(state: RunState) -> RunState:
        with steps.history.step(name, pause=GraphInterrupt):
            return step(state)

    return action


def _with_name(name: str, step: Callable[[RunState], RunState]) -> Callable[[RunState], RunState]:
    """Each line of the log says its step."""

    def action(state: RunState) -> RunState:
        with context(step=name):
            return step(state)

    return action


def _wait_for_person(step: Callable[[RunState], RunState | None]) -> Callable[[RunState], RunState]:
    """Pause the run while the step has no answer. The process ends, and the step runs again to continue."""

    def action(state: RunState) -> RunState:
        answer = step(state)
        # `interrupt` does not return, because the answer comes from GitHub and not from who continues.
        return interrupt("waiting for a person") if answer is None else answer

    return action


def _diagram_only(state: RunState) -> RunState:
    raise AgentError("the diagram graph cannot run steps")


def describe() -> dict[str, list[dict[str, str | None]]]:
    """The steps in the order of `build`, and where each one can go. Nothing is the start or the end."""
    graph = build(None).get_graph()
    ends = (START, END)
    steps = [
        {"name": name, "kind": _kind(name, node.metadata)}
        for name, node in graph.nodes.items()
        if name not in ends
    ]
    edges = [
        {
            "source": None if edge.source == START else edge.source,
            "target": None if edge.target == END else edge.target,
            "label": str(edge.data or ""),
        }
        for edge in graph.edges
    ]
    return {"steps": steps, "edges": edges}


def _kind(name: str, metadata: dict[str, str] | None) -> str:
    kind = (metadata or {}).get("kind")
    if kind not in STEP_STYLES:
        raise AgentError(f"graph step '{name}' must declare a supported type")
    return kind


def mermaid() -> str:
    """Draw the compiled workflow locally, without creating the services a run needs."""
    graph = build(None).get_graph()
    lines = ["flowchart TD"]
    for name, node in sorted(graph.nodes.items()):
        if name == START:
            lines.append(f"    {name}([Start])")
        elif name == END:
            lines.append(f"    {name}([End])")
        else:
            lines.append(f'    {name}["{name}"]:::{_kind(name, node.metadata)}')

    for edge in sorted(graph.edges, key=lambda edge: (edge.source, edge.target, str(edge.data))):
        arrow = "-.->" if edge.conditional else "-->"
        label = f"|{edge.data}|" if edge.data is not None else ""
        lines.append(f"    {edge.source} {arrow}{label} {edge.target}")

    lines.extend(["", "    subgraph legend [Legend]"])
    for kind, (label, _, _) in STEP_STYLES.items():
        lines.append(f'        legend_{kind}["{label}"]:::{kind}')
    lines.append("    end")
    for kind, (_, fill, stroke) in STEP_STYLES.items():
        lines.append(f"    classDef {kind} fill:{fill},stroke:{stroke},color:#111827")
    return "\n".join(lines)


@contextmanager
def open_checkpoints(database_url: str) -> Iterator[BaseCheckpointSaver]:
    """The saved runs. The tables are created the first time."""
    try:
        with psycopg.connect(
            database_url, autocommit=True, prepare_threshold=0, row_factory=dict_row, connect_timeout=10
        ) as connection:
            checkpoints = _checkpoints(connection)
            checkpoints.setup()
            yield checkpoints
    except psycopg.Error as error:
        raise ServiceError(f"cannot save the run in the database: {error}") from error


def _checkpoints(connection: psycopg.Connection) -> PostgresSaver:
    # Refuse to rebuild Python objects from the database. The state has only plain data.
    return PostgresSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None))


@dataclass(frozen=True)
class Moment:
    """The state between two steps."""

    # Nothing when the run ended here.
    next_step: str | None
    state: RunState


def read_moments(connection: psycopg.Connection, run_id: str) -> list[Moment]:
    """All that was saved of a run, in order. It only reads, and the tables must exist."""
    saved = build(None, _checkpoints(connection)).get_state_history(_config(run_id))
    moments = [Moment(one.next[0] if one.next else None, one.values) for one in saved]
    # The first one is from before LangGraph has the state.
    return [moment for moment in reversed(moments) if moment.next_step != START]


def read_last_moment(connection: psycopg.Connection, run_id: str) -> Moment | None:
    """Where the run is. Nothing when it stopped before it saved anything."""
    saved = build(None, _checkpoints(connection)).get_state(_config(run_id))
    return Moment(saved.next[0] if saved.next else None, saved.values) if saved.values else None


def new_run_id(number: int) -> str:
    return f"{number}-{secrets.token_hex(4)}"


def saved_state(checkpoints: BaseCheckpointSaver, run_id: str) -> RunState:
    state = find_saved_state(checkpoints, run_id)
    if state is None:
        raise AgentError(f"there is no saved run {run_id}")
    return state


def find_saved_state(checkpoints: BaseCheckpointSaver, run_id: str) -> RunState | None:
    """Nothing when the run stopped before it saved anything."""
    saved = checkpoints.get_tuple(_config(run_id))
    return saved.checkpoint["channel_values"] if saved else None


def next_step(steps: Steps | None, checkpoints: BaseCheckpointSaver, run_id: str) -> str | None:
    """The step where the run stopped, or nothing when it finished."""
    waiting = build(steps, checkpoints).get_state(_config(run_id)).next
    return waiting[0] if waiting else None


def run_graph(
    steps: Steps, checkpoints: BaseCheckpointSaver, run_id: str, state: RunState | None = None
) -> RunState:
    """Run the steps and return the final state. Without a state, continue a saved run."""
    # LangSmith would send the state, with code and issues, to another service.
    with tracing_context(enabled=False):
        # "sync" saves each step before the next one starts.
        return build(steps, checkpoints).invoke(state, _config(run_id), durability="sync")


def _config(run_id: str) -> dict:
    """Saved with the checkpoints too, so it must never have a token or key."""
    return {"configurable": {"thread_id": run_id}}
