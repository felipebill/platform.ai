"""Turn the changes into a pull request, or update the one that is already open."""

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
    run_id: str,
    seen: dict[str, File],
    current: PullRequest | None,
    review: Sequence[Comment] = (),
) -> PullRequest:
    """Publish the files in `after`. `seen` and `current` are what the run was based on.

    This can run again after a failure at any point. So each write first checks if the run
    already did it, and the result is one branch, one commit and one pull request.
    """
    message = f"{proposal.title}\n\nRefs #{issue.number}"
    latest = repository.open_pull_request(branch_prefix(issue))
    if current:
        text = f"## Update\n\n{describe(proposal, usage, run_id, review)}"
        return _update(repository, message, text, after, run_id, seen=seen, current=current, latest=latest)

    # The id of the run starts with the number of the issue.
    branch = f"agent/issue-{run_id}"
    if published := repository.pull_request_from(branch):
        if not published.is_open:
            raise AgentError(f"{published.url} was closed. To start over, use `platform-agent run`")
        return published
    if latest:
        raise AgentError(f"{latest.url} was opened during the run. Nothing was written, so run it again")
    _check_files(repository, after, seen)
    is_new = repository.create_branch(branch)
    if is_new or not repository.has_files(branch, after):
        repository.commit_files(branch, message, after)
    body = f"Closes #{issue.number}.\n\n{describe(proposal, usage, run_id)}"
    return repository.create_pull_request(branch, BASE_BRANCH, proposal.title, body)


def _update(
    repository: Repository,
    message: str,
    text: str,
    after: dict[str, str],
    run_id: str,
    *,
    seen: dict[str, File],
    current: PullRequest,
    latest: PullRequest | None,
) -> PullRequest:
    is_ours = latest and latest.number == current.number
    if is_ours and latest.commit != current.commit:
        is_ours = _is_our_commit(repository, latest, after, seen)
    if not is_ours:
        raise AgentError("the pull request changed during the run. Nothing was written, so run it again")
    # The branch and not `latest`, because the list of GitHub can take a moment to show a commit.
    if not repository.has_files(current.branch, after):
        repository.commit_files(current.branch, message, after)
    if _mark(run_id) not in latest.body:
        repository.update_body(current, f"{latest.body}\n\n{text}")
    return latest


def _is_our_commit(
    repository: Repository, latest: PullRequest, after: dict[str, str], seen: dict[str, File]
) -> bool:
    """Whether the only difference is what this run wants to write."""
    repository.commit = latest.commit
    files = repository.files()
    changed = {path for path in files.keys() | seen.keys() if files.get(path) != seen.get(path)}
    return changed == after.keys() and repository.has_files(latest.branch, after)


def _check_files(repository: Repository, after: dict[str, str], seen: dict[str, File]) -> None:
    """Refuse to overwrite what somebody else changed while the model was working."""
    files = repository.files()
    if moved := sorted(path for path in after if files.get(path) != seen.get(path)):
        raise AgentError(f"{', '.join(moved)} changed during the run. Nothing was written, so run it again")


def _mark(run_id: str) -> str:
    """Goes in the text of the pull request, and says that this run already wrote it."""
    return f"run `{run_id}`"


def describe(proposal: Proposal, usage: Usage, run_id: str, review: Sequence[Comment] = ()) -> str:
    changes = "\n".join(f"- `{change.path}`: {change.reason}" for change in proposal.changes)
    author = f" `{usage.agent}`" if usage.agent else ""
    # Links instead of the text, which could mention a user or close an issue.
    answered = "\n".join(f"- [{comment.place}]({comment.url})" for comment in review)
    answered = f"### Review comments given to the agent\n\n{answered}\n\n" if review else ""
    return (
        f"{proposal.summary}\n\n{answered}### Files\n\n{changes}\n\n### Run\n\n"
        "| Model | Calls | Tokens | Cost |\n|---|---|---|---|\n"
        f"| {usage.model} | {usage.calls} | {usage.tokens:,} | {usage.cost_text} |\n\n"
        f"Written by the platform.ai agent{author}, {_mark(run_id)}. A person has to review it."
    )
