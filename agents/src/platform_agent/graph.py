"""The order of the steps of a run, as a graph.

This is the only module that knows LangGraph (ADR 0004). What each step does is in `steps.py`.
"""

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from .steps import RunState, Steps, has_something_to_publish

# Who does the work of a step.
MODEL = {"kind": "model"}
CODE = {"kind": "code"}


def build(steps: Steps) -> CompiledStateGraph:
    graph = StateGraph(RunState)
    graph.add_node("read", steps.read, metadata=CODE)
    graph.add_node("code", steps.code, metadata=MODEL)
    graph.add_node("check", steps.check, metadata=CODE)
    graph.add_node("publish", steps.publish, metadata=CODE)

    graph.add_edge(START, "read")
    graph.add_edge("read", "code")
    graph.add_edge("code", "check")
    # The only way to `publish` is through `check`.
    graph.add_conditional_edges("check", has_something_to_publish, {True: "publish", False: END})
    graph.add_edge("publish", END)
    return graph.compile()


def run_graph(steps: Steps, *, number: int, dry_run: bool) -> RunState:
    """Run every step, and return the final state."""
    # LangSmith would send the state, with code and issues, to another service.
    with tracing_context(enabled=False):
        return build(steps).invoke({"number": number, "dry_run": dry_run})
