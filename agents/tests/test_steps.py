"""Check the steps and their order without an agent or the gateway."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from platform_agent import cli
from platform_agent.conversation import Recorder
from platform_agent.errors import AgentError, Refused
from platform_agent.github import Comment, File, Issue, PullRequest
from platform_agent.graph import build, run_graph
from platform_agent.history import RunHistory
from platform_agent.pipeline import load_pipeline
from platform_agent.runtime import Agent, Gateway
from platform_agent.spending import RunBudget
from platform_agent.steps import Steps
from test_run import FakeEvents, FakeHistory, FakeModelCalls

ISSUE = Issue(12, "Explain how to run", "Add a section.", "open", "me", frozenset({"agent", "docs"}))
PULL_REQUEST = PullRequest(50, "https://github.com/me/app/pull/50", "", "agent/issue-12-1", "c1", frozenset())
COMMENT = Comment("Shorter.", f"{PULL_REQUEST.url}#discussion_r1", "README.md", (1, 2), "# Demo\n")

SIMPLE = load_pipeline(cli.PIPELINES_DIR, "simple")


class FakeRepository:
    owner = "me"

    def __init__(self, pull_request=None):
        self.commit = None
        self.pull_request = pull_request
        self.written = []

    def issue(self, number):
        return ISSUE

    def open_pull_request(self, branch_prefix):
        return self.pull_request

    def files(self):
        return {"README.md": File(6, "sha")}

    def review(self, pull_request, files):
        return [COMMENT]

    def __getattr__(self, name):
        return lambda *arguments: self.written.append(name)


def change(path, action="create", content="x", edits=()):
    changes = [
        {"path": path, "action": action, "reason": "Explain.", "content": content, "edits": list(edits)}
    ]
    return {"title": "docs: explain how to run", "summary": "Add a section.", "changes": changes}


class StepsWithoutAgent(Steps):
    """An agent that answers anything, without checking it."""

    def __init__(self, repository, proposal):
        super().__init__(
            repository,
            load_pipeline(cli.PIPELINES_DIR, "simple"),
            {name: Agent(name, "Prompt", ()) for name in ("coder", "reviewer", "planner")},
            Gateway("http://unused", {"coder": "sk-virtual"}),
            RunBudget(FakeModelCalls(), "12-test"),
            Recorder(FakeEvents(), "12-test", "me/app"),
            RunHistory(FakeHistory(), "12-test", str),
        )
        self.proposal = proposal

    def code(self, state, node):
        usage = {"model": "test", "calls": 1, "tool_calls": 0, "tokens": 1, "cost": 0.0, "agent": "coder"}
        return {"answer": self.proposal, "contents": {}, "usages": [usage]}

    def review(self, state, node):
        return {"rounds": [{"problems": [], "failure": "", "answer": ""}], "needs_correction": False}


def start(steps, dry_run=False):
    state = {"repo": "me/app", "agent": "coder", "number": 12, "dry_run": dry_run}
    return run_graph(steps, InMemorySaver(), "12-test", {**state, "run_id": "12-test"})


@pytest.mark.parametrize(
    ("proposal", "message"),
    [
        (change(".github/workflows/ci.yml"), "blocked path"),
        (change("notes.md", content="a\u202eb"), "control characters"),
        (
            change("README.md", "modify", "", [{"old": "# Demo", "new": "# App"}]),
            "read README.md before you modify it",
        ),
    ],
)
def test_the_guardrails_run_even_if_the_agent_did_not_use_them(proposal, message):
    repository = FakeRepository()
    with pytest.raises(AgentError, match=message):
        start(StepsWithoutAgent(repository, proposal))
    assert repository.written == []


def test_the_only_way_to_publish_is_through_the_guardrails():
    graph = build(load_pipeline(cli.PIPELINES_DIR, "simple")).get_graph()
    assert {edge.target for edge in graph.edges if edge.source == "code"} == {"check"}
    # `review` changes no file, and only `check` leads to it.
    assert {edge.source for edge in graph.edges if edge.target == "publish"} == {"check", "review"}
    assert {edge.source for edge in graph.edges if edge.target == "review"} == {"check"}


def test_a_plan_reaches_the_code_only_through_the_person():
    graph = build(load_pipeline(cli.PIPELINES_DIR, "with-plan")).get_graph()
    assert {edge.target for edge in graph.edges if edge.source == "plan"} == {"ask"}
    assert {edge.target for edge in graph.edges if edge.source == "ask"} == {"approve", "__end__"}
    assert {edge.source for edge in graph.edges if edge.target == "code"} == {"approve", "review"}


def test_each_step_says_who_does_the_work():
    nodes = build(load_pipeline(cli.PIPELINES_DIR, "with-plan")).get_graph().nodes
    kinds = {name: node.metadata["kind"] for name, node in nodes.items() if node.metadata}
    planning = {"plan": "model", "ask": "code", "approve": "person"}
    assert kinds == {
        **planning,
        "read": "code",
        "code": "model",
        "check": "code",
        "review": "model",
        "publish": "code",
    }


@pytest.mark.parametrize("pull_request", [None, PULL_REQUEST])
def test_the_state_has_only_plain_data_and_no_key(pull_request):
    steps = StepsWithoutAgent(FakeRepository(pull_request), change("notes.md"))
    state = start(steps, dry_run=True)
    saved = json.dumps(state)
    assert json.loads(saved) == state
    assert "sk-virtual" not in saved
    assert state["after"] == {"notes.md": "x\n"}
    assert state["review"] == ([] if pull_request is None else [{**state["review"][0], "lines": [1, 2]}])


def test_a_refused_issue_stops_at_the_first_step(monkeypatch):
    repository = FakeRepository()
    monkeypatch.setattr(repository, "owner", "somebody-else")
    steps = StepsWithoutAgent(repository, change("notes.md"))
    monkeypatch.setattr(steps, "code", lambda state: pytest.fail("the agent was called"))
    with pytest.raises(Refused, match="was opened by me"):
        start(steps)


def test_a_step_reads_from_the_pull_request_after_a_restart():
    """Another process has a new repository object, which starts at the default branch."""
    state = start(StepsWithoutAgent(FakeRepository(PULL_REQUEST), change("notes.md")), dry_run=True)
    repository = FakeRepository(PULL_REQUEST)
    StepsWithoutAgent(repository, {}).publish(state, SIMPLE.node("publish"))
    assert repository.commit == PULL_REQUEST.commit
    assert repository.written == ["has_files", "commit_files", "update_body", "add_label"]
