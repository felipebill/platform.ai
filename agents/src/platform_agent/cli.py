"""Command line of the agent: platform-agent run --issue N"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values

from .definitions import load_named_agent
from .errors import AgentError, Refused
from .github import Repository
from .github_app import COMMENT_PERMISSIONS, installation_token
from .graph import (
    BaseCheckpointSaver,
    mermaid,
    new_run_id,
    next_step,
    open_checkpoints,
    run_graph,
    saved_state,
)
from .mcp import McpClient
from .reporting import failure_comment
from .runtime import Gateway
from .spending import RunBudget, open_model_calls
from .steps import STATE_VERSION, RunState, Steps

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFINITIONS_DIR = Path(__file__).resolve().parents[2] / "definitions"
REVIEWER = "reviewer"
PLANNER = "planner"
DEFAULT_REPO = "felipebill/platform.ai"
DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue and open a pull request")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    run_parser.add_argument("--agent", default="coder", help="agent definition (default: %(default)s)")
    run_parser.add_argument("--plan", action="store_true", help="wait for the approval of a plan first")
    run_parser.add_argument("--dry-run", action="store_true", help="write nothing to GitHub")
    continue_parser = commands.add_parser("continue", help="continue a run that stopped or waits for you")
    continue_parser.add_argument("run", help="id of the run, printed when it started")
    commands.add_parser("graph", help="print the workflow as Mermaid")
    args = parser.parse_args()

    try:
        if args.command == "graph":
            print(mermaid())
            return

        # Windows consoles may not use UTF-8, and the model may answer with any character.
        sys.stdout.reconfigure(errors="replace")
        env = {**dotenv_values(ENV_FILE), **os.environ}
        if args.command == "continue":
            continue_run(env, args.run)
        else:
            run(
                env,
                args.repo,
                args.issue,
                dry_run=args.dry_run,
                plan_first=args.plan,
                agent_name=args.agent,
            )
    except Refused as error:
        raise SystemExit(f"Refused: {error}") from error
    except AgentError as error:
        raise SystemExit(f"Failed: {error}") from error


def run(
    env: dict[str, str | None],
    repo: str,
    number: int,
    *,
    dry_run: bool,
    plan_first: bool = False,
    agent_name: str = "coder",
) -> None:
    run_id = new_run_id(number)
    state: RunState = {
        "version": STATE_VERSION,
        "run_id": run_id,
        "repo": repo,
        "agent": agent_name,
        "number": number,
        "dry_run": dry_run,
        "plan_first": plan_first,
    }
    # First, because a wrong name must not need a database.
    load_named_agent(DEFINITIONS_DIR, agent_name)
    database_url = _require(env, "PLATFORM_DATABASE_URL")
    with open_checkpoints(database_url) as checkpoints, open_model_calls(database_url) as calls:
        steps = _steps(env, state, RunBudget(calls, run_id))
        print(f"Run {run_id}. If it stops: platform-agent continue {run_id}", flush=True)
        _run_and_explain(env, steps, checkpoints, run_id, state)


def continue_run(env: dict[str, str | None], run_id: str) -> None:
    database_url = _require(env, "PLATFORM_DATABASE_URL")
    with open_checkpoints(database_url) as checkpoints, open_model_calls(database_url) as calls:
        state = saved_state(checkpoints, run_id)
        if state.get("version") != STATE_VERSION:
            raise AgentError(f"run {run_id} is from another version, which cannot be continued")
        steps = _steps(env, state, RunBudget(calls, run_id))
        step = next_step(steps, checkpoints, run_id)
        if step is None:
            print(f"Run {run_id} already finished.")
            return
        print(f"Continuing run {run_id} from the step '{step}'", flush=True)
        _run_and_explain(env, steps, checkpoints, run_id)


def _run_and_explain(
    env: dict[str, str | None],
    steps: Steps,
    checkpoints: BaseCheckpointSaver,
    run_id: str,
    state: RunState | None = None,
) -> None:
    try:
        run_graph(steps, checkpoints, run_id, state)
        # A run that ended without an error and has a next step waits for a person.
        if next_step(steps, checkpoints, run_id):
            print(f"Waiting for your answer on the issue. After it: platform-agent continue {run_id}")
    except Refused:
        # The owner did not approve this issue, or took the approval back. Nothing is written there.
        raise
    except AgentError as error:
        try:
            _comment_failure(env, steps, checkpoints, run_id, error)
        except AgentError as problem:
            print(f"Warning: the reason was not commented on the issue: {problem}")
        raise


def _comment_failure(
    env: dict[str, str | None],
    steps: Steps,
    checkpoints: BaseCheckpointSaver,
    run_id: str,
    error: AgentError,
) -> None:
    state = saved_state(checkpoints, run_id)
    # Before the first step ends, nobody checked who wrote the issue.
    if state["dry_run"] or "issue" not in state:
        return
    step = next_step(steps, checkpoints, run_id) or "publish"
    text = failure_comment(error, run_id=run_id, step=step, calls=steps.budget.calls, cost=steps.budget.cost)
    # The token of the run cannot write to issues, and this one can do nothing else.
    token = installation_token(env, state["repo"], permissions=COMMENT_PERMISSIONS)
    _repository(env, state["repo"], token).comment(state["number"], text)
    print(f"The reason was commented on issue #{state['number']}.")


def _steps(env: dict[str, str | None], state: RunState, budget: RunBudget) -> Steps:
    """What a run needs and is never saved, so it is created again to continue."""
    agent = load_named_agent(DEFINITIONS_DIR, state["agent"])
    gateway = Gateway(_base_url(env), _require(env, "LITELLM_API_KEY"))
    repo = state["repo"]
    comments = None
    if state["plan_first"] and not state["dry_run"]:
        # Now, because an App without this permission must stop the run before it pays for the plan.
        comments = _repository(env, repo, installation_token(env, repo, permissions=COMMENT_PERMISSIONS))
    return Steps(
        _repository(env, repo, installation_token(env, repo)),
        agent,
        gateway,
        budget,
        reviewer=load_named_agent(DEFINITIONS_DIR, REVIEWER),
        planner=load_named_agent(DEFINITIONS_DIR, PLANNER),
        comments=comments,
    )


def _repository(env: dict[str, str | None], repo: str, token: str) -> Repository:
    return Repository(McpClient(_base_url(env), "github", _require(env, "LITELLM_API_KEY"), token), repo)


def _base_url(env: dict[str, str | None]) -> str:
    return (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _require(env: dict[str, str | None], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SystemExit(f"{name} is not set. Add it to agents/.env")
    return value
