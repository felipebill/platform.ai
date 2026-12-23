"""Turn the changes into a pull request, or update the one that is already open."""

import time
from collections.abc import Sequence

from .coder import Proposal
from .errors import AgentError
from .github import Comment, File, Issue, PullRequest, Repository
from .runtime import Usage

BASE_BRANCH = "main"
LABEL = "agent-authored"


def branch_prefix(issue: Issue) -> str:
    return f"agent/issue-{issue.number}-"


def publish(
    repository: Repository,
    issue: Issue,
    proposal: Proposal,
    after: dict[str, str],
    usage: Usage,
    *,
    seen: dict[str, File],
    current: PullRequest | None,
    review: Sequence[Comment] = (),
) -> PullRequest:
    """Publish the files in `after`. `seen` and `current` are what the run was based on.

    The pull request comes last, so a failure on the way never leaves one half finished. At
    worst it leaves a branch nobody uses, because each new pull request gets its own.
    """
    check_nothing_moved(repository, issue, after, seen, current)
    message = f"{proposal.title}\n\nRefs #{issue.number}"

    if current:
        repository.commit_files(current.branch, message, after)
        text = f"{current.body}\n\n## Update\n\n{describe(proposal, usage, review)}"
        try:
            repository.update_body(current, text)
        except AgentError as error:
            raise AgentError(f"the commit is in {current.url}, but its text is outdated: {error}") from error
        return current

    branch = branch_prefix(issue) + time.strftime("%Y%m%d%H%M%S", time.gmtime())
    repository.create_branch(branch)
    repository.commit_files(branch, message, after)
    body = f"Closes #{issue.number}.\n\n{describe(proposal, usage)}"
    return repository.create_pull_request(branch, BASE_BRANCH, proposal.title, body)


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


def describe(proposal: Proposal, usage: Usage, review: Sequence[Comment] = ()) -> str:
    changes = "\n".join(f"- `{change.path}`: {change.reason}" for change in proposal.changes)
    author = f" `{usage.agent}`" if usage.agent else ""
    # Links instead of the text, which could mention a user or close an issue.
    answered = "\n".join(f"- [{comment.place}]({comment.url})" for comment in review)
    answered = f"### Review comments given to the agent\n\n{answered}\n\n" if review else ""
    return (
        f"{proposal.summary}\n\n{answered}### Files\n\n{changes}\n\n### Run\n\n"
        "| Model | Calls | Tokens | Cost |\n|---|---|---|---|\n"
        f"| {usage.model} | {usage.calls} | {usage.tokens:,} | {usage.cost_text} |\n\n"
        f"Written by the platform.ai agent{author}. A person has to review it."
    )
