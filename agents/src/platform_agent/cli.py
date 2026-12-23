"""Command line of the agent: platform-agent run --issue N"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from openai import OpenAIError

from .coder import Proposal, check_proposal, diff, task_for
from .definitions import load_named_agent
from .errors import AgentError, Refused
from .formatting import SETTINGS_FILE, PythonFormatter
from .github import Repository
from .github_app import installation_token
from .guardrails import check_issue
from .mcp import McpClient
from .publisher import LABEL, branch_prefix, publish
from .runtime import Gateway, run_agent
from .tools import ReadTools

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

    is_update = pull_request is not None
    review = repository.review(pull_request, seen) if pull_request else []
    for comment in review:
        print(f"  review of {comment.place}", flush=True)
    formatter = PythonFormatter(repository.read(SETTINGS_FILE) if SETTINGS_FILE in seen else "")
    tools = ReadTools(repository, seen, limits=agent.limits)
    proposal, usage = run_agent(
        agent,
        task_for(issue, is_update=is_update, review=review, limits=agent.limits),
        tools=tools.by_name(),
        answer=Proposal,
        check=lambda answer: check_proposal(
            answer, seen, tools.contents, formatter, may_be_empty=is_update, limits=agent.limits
        ),
        gateway=Gateway(base_url, key),
    )
    print(f"\n{proposal.title}\n\n{proposal.summary}\n")
    print(
        f"Model: {usage.model}. Calls: {usage.calls}, and {usage.tool_calls} to tools. "
        f"Tokens: {usage.tokens}. Cost: {usage.cost_text}."
    )
    if not proposal.changes:
        print("Nothing is missing. The pull request was not changed.")
        return
    after = proposal.contents(tools.contents, formatter)
    for change in proposal.changes:
        print(f"  {change.action:<6}  {change.path}\n          {change.reason}")
    print(f"\n{diff(tools.contents, after)}\n")
    if dry_run:
        print("Dry run: nothing was written to GitHub.")
        return

    published = publish(
        repository, issue, proposal, after, usage, seen=seen, current=pull_request, review=review
    )
    print(f"Pull request {'updated' if pull_request else 'opened'}: {published.url}")
    if LABEL not in published.labels:
        try:
            repository.add_label(published, LABEL)
        except AgentError as error:
            # The pull request is complete without it.
            print(f"Warning: the label '{LABEL}' was not added: {error}")
