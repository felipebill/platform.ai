"""Command line of the agent: platform-agent run --issue N"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from openai import OpenAI, OpenAIError

from .errors import AgentError, Refused
from .github import Repository
from .github_app import installation_token
from .guardrails import check_issue
from .mcp import McpClient
from .model import Model
from .planner import make_plan
from .publisher import LABEL, branch_prefix, publish
from .writer import diff, write_changes

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFAULT_REPO = "felipebill/platform.ai"
DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue and open a pull request")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    run_parser.add_argument("--dry-run", action="store_true", help="write nothing to GitHub")
    args = parser.parse_args()

    # Windows consoles may not use UTF-8, and the model may answer with any character.
    sys.stdout.reconfigure(errors="replace")
    env = {**dotenv_values(ENV_FILE), **os.environ}
    try:
        run(env, args.repo, args.issue, dry_run=args.dry_run)
    except Refused as error:
        raise SystemExit(f"Refused: {error}") from error
    except (AgentError, OpenAIError) as error:
        raise SystemExit(f"Failed: {error}") from error


def run(env: dict[str, str | None], repo: str, number: int, *, dry_run: bool) -> None:
    key = env.get("LITELLM_API_KEY")
    if not key:
        raise SystemExit("LITELLM_API_KEY is not set. Add it to agents/.env")
    base_url = (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

    repository = Repository(McpClient(base_url, "github", key, installation_token(env, repo)), repo)
    issue = repository.issue(number)
    # Before anything from the issue reaches the model.
    check_issue(
        number=issue.number,
        author=issue.author,
        labels=issue.labels,
        state=issue.state,
        owner=repository.owner,
    )
    print(f"Issue #{issue.number}: {issue.title}", flush=True)

    pull_request = repository.open_pull_request(branch_prefix(issue))
    if pull_request:
        print(f"Updating the open pull request: {pull_request.url}", flush=True)
        repository.commit = pull_request.commit
    seen = repository.files()

    model = Model(OpenAI(base_url=f"{base_url}/v1", api_key=key, timeout=300))
    plan, files = make_plan(model, repository, issue, seen, is_update=bool(pull_request))
    print(f"Files read: {', '.join(files) or 'none'}\n")
    print(f"Plan: {plan.summary}\n")
    if not plan.changes:
        print("Nothing is missing. The pull request was not changed.")
        return
    for change in plan.changes:
        print(f"  {change.action:<6}  {change.path}\n          {change.reason}")

    print("\nWriting the changes...\n", flush=True)
    before, after = write_changes(model, repository, issue, plan, files)
    print(diff(before, after))
    print(f"\nModel: {model.name}. Calls: {model.calls}. Tokens: {model.tokens}. Cost: {model.cost_text}.")
    if dry_run:
        print("Dry run: nothing was written to GitHub.")
        return

    published = publish(repository, issue, plan, after, model, seen=seen, current=pull_request)
    print(f"\nPull request {'updated' if pull_request else 'opened'}: {published.url}")
    if LABEL not in published.labels:
        try:
            repository.add_label(published, LABEL)
        except AgentError as error:
            # The pull request is complete without it.
            print(f"Warning: the label '{LABEL}' was not added: {error}")
