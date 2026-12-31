"""The steps of a pipeline as a graph, which is saved after each step.

This is the only module that knows LangGraph (ADR 0004). What each step does, and
where it can go, is in `steps.py`.
"""

import secrets
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.errors import GraphInterrupt, GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import RetryPolicy, interrupt
from langsmith import tracing_context
from psycopg.rows import dict_row

from .errors import AgentError, ServiceError, TemporaryError
from .log import context, say
from .pipeline import BEFORE_THE_FILES, Node, Pipeline, pipeline_of
from .routing import AFTER, Way, ways
from .steps import RunState, Steps

# By who does the work of a step.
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


def build(
    pipeline: Pipeline, steps: Steps | None = None, checkpoints: BaseCheckpointSaver | None = None
) -> CompiledStateGraph:
    """Without `steps`, the graph can only be drawn or used to read a saved run."""
    graph = StateGraph(RunState)
    graph.add_edge(START, pipeline.nodes[0].name)
    for node in pipeline.nodes:
        # These ones never fail for a reason that ends by itself.
        retry = None if node.action in ("check", "rule", "stop") else RETRY
        graph.add_node(node.name, _action(node, steps), metadata={"kind": node.kind}, retry_policy=retry)
        found = ways(pipeline, node)
        if node.action in AFTER:
            targets = {_key(way, found): way.target or END for way in found}
            graph.add_conditional_edges(node.name, _way_out(pipeline, node, found), targets)
        else:
            graph.add_edge(node.name, found[0].target or END)
    return graph.compile(checkpointer=checkpoints)


def _way_out(pipeline: Pipeline, node: Node, found: Sequence[Way]) -> Callable[[RunState], str]:
    return lambda state: _key(AFTER[node.action](pipeline, node, state), found)


def _key(way: Way, found: Sequence[Way]) -> str:
    """LangGraph keeps one target for each label, and two gates of the same type have the same label."""
    is_alone = sum(one.label == way.label for one in found) == 1
    return way.label if is_alone else f"{way.label}: {way.target}"


def _action(node: Node, steps: Steps | None) -> Callable[[RunState], RunState]:
    if steps is None:
        return _diagram_only
    action = partial(getattr(steps, node.action), node=node)
    if node.kind == "person":
        action = _wait_for_person(action)
    action = _recorded(steps, node.name, _with_time(steps, action))
    if steps.before_step:
        action = _after(steps.before_step, action)
    return _with_name(node.name, action)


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


def mermaid(pipeline: Pipeline) -> str:
    """Draw the compiled workflow locally, without creating the services a run needs."""
    graph = build(pipeline).get_graph()

    def key(name: str) -> str:
        # Mermaid does not accept the slash of the agents of a team outside a label.
        return name.replace("/", "__")

    lines = ["flowchart TD"]
    for name, node in sorted(graph.nodes.items()):
        if name == START:
            lines.append(f"    {name}([Start])")
        elif name == END:
            lines.append(f"    {name}([End])")
        else:
            lines.append(f'    {key(name)}["{name}"]:::{node.metadata["kind"]}')

    for edge in sorted(graph.edges, key=lambda edge: (edge.source, edge.target, str(edge.data))):
        arrow = "-.->" if edge.conditional else "-->"
        label = f"|{edge.data}|" if edge.data is not None else ""
        lines.append(f"    {key(edge.source)} {arrow}{label} {key(edge.target)}")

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
    # The one that the run started with.
    pipeline: Pipeline = BEFORE_THE_FILES

    @property
    def action(self) -> str | None:
        """What the next step does, whatever its name is."""
        return self.pipeline.action(self.next_step)


def read_moments(connection: psycopg.Connection, run_id: str) -> list[Moment]:
    """All that was saved of a run, in order. It only reads, and the tables must exist."""
    checkpoints = _checkpoints(connection)
    pipeline = _saved_pipeline(checkpoints, run_id)
    saved = build(pipeline, None, checkpoints).get_state_history(_config(run_id))
    moments = [Moment(one.next[0] if one.next else None, one.values, pipeline) for one in saved]
    # The first one is from before LangGraph has the state.
    return [moment for moment in reversed(moments) if moment.next_step != START]


def read_last_moment(connection: psycopg.Connection, run_id: str) -> Moment | None:
    """Where the run is. Nothing when it stopped before it saved anything."""
    checkpoints = _checkpoints(connection)
    pipeline = _saved_pipeline(checkpoints, run_id)
    saved = build(pipeline, None, checkpoints).get_state(_config(run_id))
    return Moment(saved.next[0] if saved.next else None, saved.values, pipeline) if saved.values else None


def _saved_pipeline(checkpoints: BaseCheckpointSaver, run_id: str) -> Pipeline:
    return pipeline_of(find_saved_state(checkpoints, run_id)) or BEFORE_THE_FILES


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


def next_step(checkpoints: BaseCheckpointSaver, run_id: str) -> str | None:
    """The step where the run stopped, or nothing when it finished."""
    pipeline = _saved_pipeline(checkpoints, run_id)
    waiting = build(pipeline, None, checkpoints).get_state(_config(run_id)).next
    return waiting[0] if waiting else None


def run_graph(
    steps: Steps, checkpoints: BaseCheckpointSaver, run_id: str, state: RunState | None = None
) -> RunState:
    """Run the steps and return the final state. Without a state, continue a saved run."""
    # LangSmith would send the state, with code and issues, to another service.
    with tracing_context(enabled=False):
        config = {**_config(run_id), "recursion_limit": steps.pipeline.max_steps}
        try:
            # "sync" saves each step before the next one starts.
            return build(steps.pipeline, steps, checkpoints).invoke(state, config, durability="sync")
        except GraphRecursionError as error:
            raise AgentError("the run did more steps than its pipeline can have") from error


def _config(run_id: str) -> dict[str, Any]:
    """Saved with the checkpoints too, so it must never have a token or key."""
    return {"configurable": {"thread_id": run_id}}
