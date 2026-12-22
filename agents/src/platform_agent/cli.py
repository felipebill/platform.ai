"""Command line of the agent: platform-agent run --issue N"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from openai import OpenAI, OpenAIError
from pydantic import ValidationError

from .github import IssueRefused, Repository, check_allowed
from .github_app import GitHubAppError, installation_token
from .mcp import McpClient, McpError
from .planner import Plan, PlanError, Planner

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_REPO = "felipebill/platform.ai"
DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue (for now, it only prints a plan)")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    args = parser.parse_args()

    # Windows consoles may not use UTF-8, and the model may answer with any character.
    sys.stdout.reconfigure(errors="replace")
    env = {**dotenv_values(ENV_FILE), **os.environ}
    try:
        run(env, args.repo, args.issue)
    except IssueRefused as error:
        raise SystemExit(f"Refused: {error}") from error
    except (GitHubAppError, McpError, OpenAIError, PlanError, ValidationError) as error:
        raise SystemExit(f"Failed: {error}") from error


def run(env: dict[str, str | None], repo: str, number: int) -> None:
    key = env.get("LITELLM_API_KEY")
    if not key:
        raise SystemExit("LITELLM_API_KEY is not set. Add it to agents/.env")
    base_url = (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

    repository = Repository(McpClient(base_url, "github", key, installation_token(env, repo)), repo)
    issue = repository.issue(number)
    # Before anything from the issue reaches the model.
    check_allowed(issue, repository.owner)
    print(f"Issue #{issue.number}: {issue.title}", flush=True)

    planner = Planner(OpenAI(base_url=f"{base_url}/v1", api_key=key, timeout=300), repository)
    plan = planner.plan(issue)
    show(plan, planner)


def show(plan: Plan, planner: Planner) -> None:
    print(f"Files read: {', '.join(planner.files_read) or 'none'}\n")
    print(f"Plan: {plan.summary}\n")
    for change in plan.changes:
        print(f"  {change.action:<6}  {change.path}\n          {change.reason}")
    print(f"\nTokens used: {planner.tokens}. Nothing was changed.")
