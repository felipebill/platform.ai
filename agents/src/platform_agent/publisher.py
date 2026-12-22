"""Turn the changes into a pull request, or update the one that is already open."""

import time

from .errors import AgentError
from .github import File, Issue, PullRequest, Repository
from .model import Model
from .planner import Plan

BASE_BRANCH = "main"
LABEL = "agent-authored"


def branch_prefix(issue: Issue) -> str:
    return f"agent/issue-{issue.number}-"


def publish(
    repository: Repository,
    issue: Issue,
    plan: Plan,
    after: dict[str, str],
    model: Model,
    *,
    seen: dict[str, File],
    current: PullRequest | None,
) -> PullRequest:
    """Publish the changes. `seen` and `current` are what the run was based on.

    The pull request comes last, so a failure on the way never leaves one half finished. At
    worst it leaves a branch nobody uses, because each new pull request gets its own.
    """
    check_nothing_moved(repository, issue, after, seen, current)
    message = f"{plan.title}\n\nRefs #{issue.number}"

    if current:
        repository.commit_files(current.branch, message, after)
        try:
            repository.update_body(current, f"{current.body}\n\n## Update\n\n{describe(plan, model)}")
        except AgentError as error:
            raise AgentError(f"the commit is in {current.url}, but its text is outdated: {error}") from error
        return current

    branch = branch_prefix(issue) + time.strftime("%Y%m%d%H%M%S", time.gmtime())
    repository.create_branch(branch)
    repository.commit_files(branch, message, after)
    body = f"Closes #{issue.number}.\n\n{describe(plan, model)}"
    return repository.create_pull_request(branch, BASE_BRANCH, plan.title, body)


def check_nothing_moved(
    repository: Repository,
    issue: Issue,
    after: dict[str, str],
    seen: dict[str, File],
    current: PullRequest | None,
) -> None:
    """Refuse to overwrite what somebody else changed while the model was working."""
    latest = repository.open_pull_request(branch_prefix(issue))
    if (latest and latest.commit) != (current and current.commit):
        raise AgentError("the pull request changed during the run. Nothing was written, so run it again")
    files = repository.files()
    if moved := sorted(path for path in after if files.get(path) != seen.get(path)):
        raise AgentError(f"{', '.join(moved)} changed during the run. Nothing was written, so run it again")


def describe(plan: Plan, model: Model) -> str:
    changes = "\n".join(f"- `{change.path}`: {change.reason}" for change in plan.changes)
    return (
        f"{plan.summary}\n\n### Files\n\n{changes}\n\n### Run\n\n"
        "| Model | Calls | Tokens | Cost |\n|---|---|---|---|\n"
        f"| {model.name} | {model.calls} | {model.tokens:,} | {model.cost_text} |\n\n"
        "Written by the platform.ai agent. A person has to review it."
    )
