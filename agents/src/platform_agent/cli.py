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
from .graph import run_graph
from .mcp import McpClient
from .runtime import Gateway
from .steps import Steps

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
    args = parser.parse_args()

    # Windows consoles may not use UTF-8, and the model may answer with any character.
    sys.stdout.reconfigure(errors="replace")
    env = {**dotenv_values(ENV_FILE), **os.environ}
    try:
        run(env, args.repo, args.issue, dry_run=args.dry_run, agent_name=args.agent)
    except Refused as error:
        raise SystemExit(f"Refused: {error}") from error
    except (AgentError, OpenAIError) as error:
        raise SystemExit(f"Failed: {error}") from error


def run(
    env: dict[str, str | None], repo: str, number: int, *, dry_run: bool, agent_name: str = "coder"
) -> None:
    agent = load_named_agent(DEFINITIONS_DIR, agent_name)
    key = env.get("LITELLM_API_KEY")
    if not key:
        raise SystemExit("LITELLM_API_KEY is not set. Add it to agents/.env")
    base_url = (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

    repository = Repository(McpClient(base_url, "github", key, installation_token(env, repo)), repo)
    run_graph(Steps(repository, agent, Gateway(base_url, key)), number=number, dry_run=dry_run)
