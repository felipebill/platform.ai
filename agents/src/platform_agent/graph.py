"""The order of the steps of a run, as a graph that is saved after each step.

This is the only module that knows LangGraph (ADR 0004). What each step does is in `steps.py`.
"""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy
from langsmith import tracing_context
from psycopg.rows import dict_row

from .errors import AgentError, ServiceError, TemporaryError
from .steps import RunState, Steps, has_something_to_publish

# Who does the work of a step.
MODEL = {"kind": "model"}
CODE = {"kind": "code"}


def _should_retry(error: Exception) -> bool:
    if not isinstance(error, TemporaryError):
        return False
    print(f"Temporary failure: {error}", flush=True)
    return True


# Waits 5, 15 and 45 seconds. Together they pass the one minute of most limits of requests.
RETRY = RetryPolicy(
    initial_interval=5, backoff_factor=3, max_attempts=4, jitter=False, retry_on=_should_retry
)


def build(steps: Steps, checkpoints: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    graph = StateGraph(RunState)
    graph.add_node("read", steps.read, metadata=CODE, retry_policy=RETRY)
    graph.add_node("code", steps.code, metadata=MODEL, retry_policy=RETRY)
    graph.add_node("check", steps.check, metadata=CODE)
    # Not tried again: it may have written something before the failure.
    graph.add_node("publish", steps.publish, metadata=CODE)

    graph.add_edge(START, "read")
    graph.add_edge("read", "code")
    graph.add_edge("code", "check")
    # The only way to `publish` is through `check`.
    graph.add_conditional_edges("check", has_something_to_publish, {True: "publish", False: END})
    graph.add_edge("publish", END)
    return graph.compile(checkpointer=checkpoints)


@contextmanager
def open_checkpoints(database_url: str) -> Iterator[BaseCheckpointSaver]:
    """The saved runs. The tables are created the first time."""
    try:
        with psycopg.connect(
            database_url, autocommit=True, prepare_threshold=0, row_factory=dict_row, connect_timeout=10
        ) as connection:
            # Refuse to rebuild Python objects from the database. The state has only plain data.
            checkpoints = PostgresSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
            checkpoints.setup()
            yield checkpoints
    except psycopg.Error as error:
        raise ServiceError(f"cannot save the run in the database: {error}") from error


def new_run_id(number: int) -> str:
    return f"{number}-{secrets.token_hex(4)}"


def saved_state(checkpoints: BaseCheckpointSaver, run_id: str) -> RunState:
    saved = checkpoints.get_tuple(_config(run_id))
    if saved is None:
        raise AgentError(f"there is no saved run {run_id}")
    return saved.checkpoint["channel_values"]


def next_step(steps: Steps, checkpoints: BaseCheckpointSaver, run_id: str) -> str | None:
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
