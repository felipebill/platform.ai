"""A pipeline from a file: what is refused, the graph that comes from it, and what a run does with it."""

import copy
import json

import pytest
import yaml
from langgraph.graph import END
from platform_agent import cli, steps
from platform_agent.errors import AgentError, Refused
from platform_agent.graph import build
from platform_agent.pipeline import (
    BEFORE_THE_FILES,
    as_saved,
    load_pipeline,
    parse_pipeline,
    pipeline_of,
    read_pipeline,
)
from test_review import REJECTED
from test_run import PROPOSAL, SIMPLE, gateway, read  # noqa: F401 - a fixture

WITH_PLAN = load_pipeline(cli.PIPELINES_DIR, "with-plan")
# The coder, then the writer of the documentation, and the review sends the work back to the first one.
TWO_WRITERS = {
    "name": "two",
    "description": "Code and documentation",
    "steps": [
        {"name": "build", "type": "agent", "agent": "coder", "writes": "change"},
        {"name": "document", "type": "agent", "agent": "docs-writer", "writes": "change"},
        {
            "name": "inspect",
            "type": "review",
            "agent": "reviewer",
            "back_to": "build",
            "max_rounds": 2,
            "after_last": "continue",
        },
    ],
}
NOTHING = {**PROPOSAL, "summary": "Nothing is missing.", "changes": []}


@pytest.fixture
def pipelines(tmp_path, monkeypatch):
    """Write a file and use it in the next run."""
    monkeypatch.setattr(cli, "PIPELINES_DIR", tmp_path)

    def write(content, *options):
        (tmp_path / f"{content['name']}.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")
        argv = ["platform-agent", "run", "--issue", "12", "--repo", "me/app"]
        monkeypatch.setattr("sys.argv", [*argv, "--pipeline", content["name"], *options])

    return write


def names(gateway):  # noqa: F811
    return [step for _, step, *_ in gateway.history.steps]


def changed(base, **steps_by_name):
    """A copy of a pipeline with other values in some steps. None removes a field."""
    content = copy.deepcopy(base)
    for step in content["steps"]:
        for field, value in steps_by_name.get(step["name"], {}).items():
            if value is None:
                del step[field]
            else:
                step[field] = value
    return content


def test_the_files_of_the_repository_are_valid():
    for path in cli.PIPELINES_DIR.glob("*.yaml"):
        for agent in load_pipeline(cli.PIPELINES_DIR, path.stem).agents:
            assert cli.load_named_agent(cli.DEFINITIONS_DIR, agent)


def test_the_steps_of_the_default():
    assert [node.name for node in SIMPLE.nodes] == ["read", "code", "check", "review", "publish"]
    planning = ["plan", "ask", "approve"]
    assert [node.name for node in WITH_PLAN.nodes] == [
        "read", *planning, "code", "check", "review", "publish",
    ]  # fmt: skip
    # The records of the older runs have these names.
    assert BEFORE_THE_FILES.nodes == tuple(WITH_PLAN.nodes)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ([], "the pipeline: expected a mapping"),
        ({**TWO_WRITERS, "when": "x"}, "'when': unknown field"),
        ({"name": "two", "steps": []}, "description: required field is missing"),
        ({**TWO_WRITERS, "name": "Two"}, "name: expected"),
        ({**TWO_WRITERS, "steps": []}, "steps: expected a list"),
        ({**TWO_WRITERS, "steps": ["build"]}, "step 1: expected a mapping"),
        ({**TWO_WRITERS, "steps": TWO_WRITERS["steps"] * 4}, "steps: there are 12, and the maximum is 10"),
        (changed(TWO_WRITERS, build={"type": "shell"}), "step 1: unknown type 'shell'"),
        (changed(TWO_WRITERS, build={"run": "rm"}), "step 1: 'run': unknown field"),
        (changed(TWO_WRITERS, build={"agent": ""}), "agent: expected the name"),
        (changed(TWO_WRITERS, build={"writes": "branch"}), "writes: expected plan or change"),
        (changed(TWO_WRITERS, document={"name": "build"}), "'build': the name is repeated"),
        (changed(TWO_WRITERS, build={"name": "a:b"}), "step 1: name: expected"),
        (changed(TWO_WRITERS, inspect={"max_rounds": None}), "max_rounds: required field is missing"),
        (changed(TWO_WRITERS, inspect={"max_rounds": True}), "max_rounds: expected an integer"),
        (changed(TWO_WRITERS, inspect={"max_rounds": 4}), "max_rounds: must be between 1 and 3"),
        (changed(TWO_WRITERS, inspect={"max_rounds": 0}), "max_rounds: must be between 1 and 3"),
        (changed(TWO_WRITERS, inspect={"after_last": "ignore"}), "after_last: only 'continue'"),
        (changed(TWO_WRITERS, inspect={"back_to": "inspect"}), "back_to: expected an earlier step"),
        (changed(TWO_WRITERS, inspect={"back_to": "read"}), "back_to: expected an earlier step"),
        ({**TWO_WRITERS, "steps": TWO_WRITERS["steps"][:2]}, "expected one review"),
        (
            {**TWO_WRITERS, "steps": [TWO_WRITERS["steps"][n] for n in (0, 2, 1)]},
            "expected one review, after everything",
        ),
        ({**WITH_PLAN.saved(), "steps": WITH_PLAN.saved()["steps"][:2]}, "no step writes the change"),
        (
            {**WITH_PLAN.saved(), "steps": [WITH_PLAN.saved()["steps"][n] for n in (0, 2, 3)]},
            "its approval right after it",
        ),
    ],
)
def test_a_file_that_is_not_valid(content, message):
    with pytest.raises(AgentError, match=message):
        read_pipeline(content)


@pytest.mark.parametrize("name", ["read", "ask", "check", "publish", "check-build"])
def test_a_file_cannot_have_a_step_of_the_platform(name):
    with pytest.raises(Refused, match="is a step of the platform"):
        read_pipeline(changed(TWO_WRITERS, document={"name": name}))


def test_a_key_that_is_there_twice():
    text = yaml.safe_dump(TWO_WRITERS).replace("max_rounds: 2", "max_rounds: 2\n  max_rounds: 3")
    with pytest.raises(AgentError, match="line 16: 'max_rounds' is there twice"):
        parse_pipeline(text)


@pytest.mark.parametrize("text", ["steps: [", "? [a, b]\n: 1", "!!python/object/apply:os.getcwd []", ""])
def test_a_text_that_is_not_a_pipeline(text):
    with pytest.raises(AgentError):
        parse_pipeline(text)


def test_the_name_is_the_one_of_the_file(tmp_path):
    (tmp_path / "other.yaml").write_text(yaml.safe_dump(TWO_WRITERS))
    with pytest.raises(AgentError, match=r"other\.yaml: name: expected 'other'"):
        load_pipeline(tmp_path, "other")
    with pytest.raises(AgentError, match="unknown pipeline 'two'; available pipelines: other"):
        load_pipeline(tmp_path, "two")


def test_the_version_is_of_the_content():
    pipeline = read_pipeline(TWO_WRITERS)
    text = "# A comment\n" + yaml.safe_dump(TWO_WRITERS, sort_keys=False, default_flow_style=True)
    assert parse_pipeline(text).version == pipeline.version
    others = [
        {**TWO_WRITERS, "description": "Other"},
        {**TWO_WRITERS, "steps": [TWO_WRITERS["steps"][n] for n in (1, 0, 2)]},
        changed(TWO_WRITERS, build={"agent": "docs-writer"}),
        changed(TWO_WRITERS, inspect={"max_rounds": 1}),
        changed(TWO_WRITERS, inspect={"back_to": "document"}),
    ]
    assert len({pipeline.version, *(read_pipeline(other).version for other in others)}) == 6


def test_a_saved_pipeline_is_the_same_and_is_checked_again(monkeypatch):
    saved = json.loads(json.dumps(SIMPLE.saved()))
    assert pipeline_of({"pipeline": saved}) == as_saved(saved) == SIMPLE
    # Before the first step, LangGraph has the state in another place.
    assert pipeline_of({"__start__": {"pipeline": saved}}) == SIMPLE
    assert pipeline_of({"version": 3}) is pipeline_of(None) is None
    monkeypatch.setitem(read_pipeline.__globals__["_MAX_ROUNDS"], "review", 1)
    with pytest.raises(Refused, match="must be between 1 and 1"):
        pipeline_of({"pipeline": saved})


@pytest.mark.parametrize("pipeline", [SIMPLE, WITH_PLAN, read_pipeline(TWO_WRITERS)])
def test_no_change_is_published_without_the_guardrails(pipeline):
    edges = build(pipeline).get_graph().edges
    for writer in pipeline.writers:
        [after] = [edge.target for edge in edges if edge.source == writer.name]
        assert pipeline.action(after) == "check"
    writers = {writer.name for writer in pipeline.writers}
    assert not writers & {edge.source for edge in edges if edge.target == "publish"}
    # All the ways out of the last step end the run.
    assert {edge.target for edge in edges if edge.source == "publish"} == {END}


def test_two_agents_write_and_the_work_goes_back_through_both(gateway, pipelines):  # noqa: F811
    pipelines(TWO_WRITERS)
    notes = {"path": "notes.md", "action": "create", "reason": "Explain.", "content": "Notes\n", "edits": []}
    documented = {"title": "docs: add notes", "summary": "Add notes.", "changes": [notes]}
    gateway.answers = [read("README.md"), PROPOSAL, documented, NOTHING]
    fixed = {**documented, "changes": [{**notes, "path": "more.md"}]}
    gateway.answers = [read("README.md"), PROPOSAL, documented, fixed, NOTHING]
    gateway.review_answers = [REJECTED]
    cli.main()
    once = ["build", "check-build", "document", "check-document", "inspect"]
    assert names(gateway) == ["read", *once, *once, "publish"]
    # The second agent knows what the first one did, and only the first one receives the problems.
    asked = [prompt for prompt in gateway.prompts if "<issue" in prompt]
    assert "Another agent of this run already made" not in asked[0]
    assert "Another agent of this run already made" in asked[1]
    assert "<problems>" in asked[2]
    assert "<problems>" not in asked[3]
    [pull] = gateway.pulls
    assert pull["title"] == PROPOSAL["title"]
    files = gateway.commits[gateway.branches[pull["branch"]]]
    assert {"notes.md", "more.md"} <= files.keys()
    pipeline = read_pipeline(TWO_WRITERS)
    assert f"**Pipeline:** `two`, version `{pipeline.version}`" in pull["body"]


def test_a_correction_without_changes_goes_on_after_the_review(gateway, pipelines):  # noqa: F811
    pipelines(TWO_WRITERS)
    gateway.answers = [read("README.md"), PROPOSAL, NOTHING, NOTHING]
    gateway.review_answers = [REJECTED]
    cli.main()
    once = ["build", "check-build", "document", "check-document", "inspect"]
    assert names(gateway) == ["read", *once, "build", "check-build", "publish"]


def test_the_number_of_reviews(gateway, pipelines, capsys):  # noqa: F811
    pipelines(changed(SIMPLE.saved(), review={"max_rounds": 1}))
    gateway.review_answers = [REJECTED]
    cli.main()
    assert len(gateway.review_requests) == 1
    assert "Review 1 of up to 1" in capsys.readouterr().out
    # The change is published with what is open.
    assert "create_pull_request" in gateway.writes


def test_the_command_chooses_who_writes(gateway, pipelines):  # noqa: F811
    pipelines(SIMPLE.saved(), "--agent", "docs-writer")
    cli.main()
    [(_, _, content)] = gateway.history.configurations
    assert set(content["agents"]) == {"docs-writer", "reviewer"}


def test_the_command_cannot_choose_one_of_two_agents(gateway, pipelines):  # noqa: F811
    pipelines(TWO_WRITERS, "--agent", "planner")
    with pytest.raises(SystemExit, match="more than one agent that writes the change"):
        cli.main()


@pytest.mark.parametrize(
    "content",
    [
        changed(SIMPLE.saved(), review={"agent": "nobody"}),
        changed(SIMPLE.saved(), code={"name": "publish"}),
        changed(SIMPLE.saved(), review={"max_rounds": 99}),
    ],
)
def test_a_wrong_file_stops_before_the_run(gateway, pipelines, content):  # noqa: F811
    pipelines(content)
    with pytest.raises(SystemExit):
        cli.main()
    assert gateway.prompts == gateway.writes == gateway.keys_seen == []


def test_a_run_goes_on_with_the_pipeline_that_it_had(gateway, pipelines, monkeypatch):  # noqa: F811
    pipelines(SIMPLE.saved())
    gateway.failing_tool = "create_branch"
    with pytest.raises(SystemExit):
        cli.main()
    gateway.failing_tool = None
    pipelines(changed(SIMPLE.saved(), code={"name": "other"}, review={"back_to": "other"}))
    [(run_id, _, _)] = gateway.history.configurations
    monkeypatch.setattr("sys.argv", ["platform-agent", "continue", run_id])
    cli.main()
    assert "create_pull_request" in gateway.writes
    assert gateway.history.pipelines == {run_id: SIMPLE}


def test_the_last_plan_that_is_rejected_ends_the_run():
    node = WITH_PLAN.node("approve")
    way = steps.after_approve(WITH_PLAN, node, {"approved": False, "plans": [{}] * 9})
    assert way.target == "plan"
    way = steps.after_approve(WITH_PLAN, node, {"approved": False, "plans": [{}] * 10})
    assert way.target is None


def test_the_command_shows_a_pipeline(gateway, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions"])
    cli.main()
    assert f"{SIMPLE.version}  pipeline simple: {SIMPLE.description}" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["platform-agent", "graph", "--pipeline", "with-plan"])
    cli.main()
    assert "approve -.->|rejected| plan" in capsys.readouterr().out
