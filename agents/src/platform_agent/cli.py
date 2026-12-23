"""Command line of the agent: platform-agent run --issue N"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from openai import OpenAIError

from .definitions import load_named_agent
from .errors import AgentError, Refused
from .github import Repository
from .github_app import installation_token
from .graph import mermaid, new_run_id, next_step, open_checkpoints, run_graph, saved_state
from .mcp import McpClient
from .runtime import Gateway
from .steps import RunState, Steps

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFINITIONS_DIR = Path(__file__).resolve().parents[2] / "definitions"
DEFAULT_REPO = "felipebill/platform.ai"
DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue and open a pull request")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    run_parser.add_argument("--agent", default="coder", help="agent definition (default: %(default)s)")
    run_parser.add_argument("--dry-run", action="store_true", help="write nothing to GitHub")
    continue_parser = commands.add_parser("continue", help="continue a run that stopped with an error")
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
            run(env, args.repo, args.issue, dry_run=args.dry_run, agent_name=args.agent)
    except Refused as error:
        raise SystemExit(f"Refused: {error}") from error
    except (AgentError, OpenAIError) as error:
        raise SystemExit(f"Failed: {error}") from error


def run(
    env: dict[str, str | None], repo: str, number: int, *, dry_run: bool, agent_name: str = "coder"
) -> None:
    state: RunState = {"repo": repo, "agent": agent_name, "number": number, "dry_run": dry_run}
    # First, because a wrong name must not need a database.
    load_named_agent(DEFINITIONS_DIR, agent_name)
    with open_checkpoints(_require(env, "PLATFORM_DATABASE_URL")) as checkpoints:
        steps = _steps(env, state)
        run_id = new_run_id(number)
        print(f"Run {run_id}. If it stops: platform-agent continue {run_id}", flush=True)
        run_graph(steps, checkpoints, run_id, state)


def continue_run(env: dict[str, str | None], run_id: str) -> None:
    with open_checkpoints(_require(env, "PLATFORM_DATABASE_URL")) as checkpoints:
        steps = _steps(env, saved_state(checkpoints, run_id))
        step = next_step(steps, checkpoints, run_id)
        if step is None:
            print(f"Run {run_id} already finished.")
            return
        print(f"Continuing run {run_id} from the step '{step}'", flush=True)
        run_graph(steps, checkpoints, run_id)


def _steps(env: dict[str, str | None], state: RunState) -> Steps:
    """What a run needs and is never saved, so it is created again to continue."""
    agent = load_named_agent(DEFINITIONS_DIR, state["agent"])
    key = _require(env, "LITELLM_API_KEY")
    base_url = (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    repo = state["repo"]
    repository = Repository(McpClient(base_url, "github", key, installation_token(env, repo)), repo)
    return Steps(repository, agent, Gateway(base_url, key))


def _require(env: dict[str, str | None], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SystemExit(f"{name} is not set. Add it to agents/.env")
    return value
