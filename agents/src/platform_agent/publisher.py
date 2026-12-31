"""Turn the changes into a pull request, or update the one that is already open."""

from collections.abc import Mapping, Sequence
from typing import Any

from .errors import AgentError
from .github import Comment, File, Issue, PullRequest, Repository, text_of
from .markdown import closed, cost_text, facts, heading
from .pipeline import Pipeline
from .reviewer import list_problems
from .runtime import Usage
from .spending import RunBudget
from .writes import Write

BASE_BRANCH = "main"
LABEL = "agent-authored"


def branch_prefix(issue: Issue) -> str:
    return f"agent/issue-{issue.number}-"


def publish(
    repository: Repository,
    issue: Issue,
    title: str,
    text: str,
    after: dict[str, str],
    *,
    run_id: str,
    seen: dict[str, File],
    current: PullRequest | None,
) -> PullRequest:
    """Publish the files in `after`. `seen` and `current` are what the run was based on.

    This can run again after a failure at any point. So each write first checks if the run
    already did it, and the result is one branch, one commit and one pull request.
    """
    message = f"{title}\n\nRefs #{issue.number}"
    latest = repository.open_pull_request(branch_prefix(issue))
    if current:
        return _update(
            repository,
            message,
            f"{heading('🔄', 'Update', level=2)}\n\n{text}",
            after,
            run_id,
            seen=seen,
            current=current,
            latest=latest,
        )

    # The id of the run starts with the number of the issue.
    branch = f"agent/issue-{run_id}"
    if published := repository.pull_request_from(branch):
        if not published.is_open:
            raise AgentError(f"{published.url} was closed. To start over, use `platform-agent run`")
        repository.confirm(Write("pull request", branch, published.number), published.url)
        return published
    if latest:
        raise AgentError(f"{latest.url} was opened during the run. Nothing was written, so run it again")
    _check_files(repository, after, seen)
    is_new = repository.create_branch(branch)
    if is_new or not repository.has_files(branch, after):
        repository.commit_files(branch, message, after)
    else:
        repository.confirm_commit(branch)
    body = f"Closes #{issue.number}.\n\n{text}"
    return repository.create_pull_request(branch, BASE_BRANCH, title, body)


def what_is_left(
    repository: Repository, state: Mapping[str, Any] | None, run_id: str, step: str | None
) -> str:
    """What a run that was cancelled in `step` wrote. Without a step, its last one had ended."""
    if not state or not state.get("after") or step not in (None, "publish"):
        return "It wrote nothing to the repository."
    if current := state["pull_request"]:
        return (
            f"It was publishing a change to {current['url']}, which may have a new commit from this run. "
            "Check it before you merge."
        )
    branch = f"agent/issue-{run_id}"
    if opened := repository.pull_request_from(branch):
        return f"It had already opened {opened.url}. Close it if you do not want the change."
    return (
        "It was publishing the change, and opened no pull request. "
        f"If there is a branch `{branch}`, you can delete it."
    )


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
    else:
        repository.confirm_commit(current.branch)
    if _mark(run_id) not in latest.body:
        repository.update_body(current, f"{latest.body}\n\n{text}")
    else:
        repository.confirm(text_of(current), current.url)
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


def describe(
    proposal: Mapping[str, Any],
    usages: Sequence[Usage],
    budget: RunBudget,
    *,
    author: str,
    pipeline: Pipeline,
    approval: str = "",
    review: Sequence[Comment] = (),
    rounds: Sequence[Mapping[str, Any]] = (),
) -> str:
    """The text of the pull request.

    `approval` is the link to the approval of the plan. `review` is from the person, and
    `rounds` from the other agent.
    """
    sections = [
        facts(
            Review=_describe_result(rounds),
            Plan=f"✅ [approved by the owner of the repository]({approval})" if approval else "",
            Cost=cost_text(budget.calls, budget.cost),
            Pipeline=f"`{pipeline.name}`, version `{pipeline.version}`",
            Run=f"`{budget.run_id}`",
        ),
        f"{heading('📝', 'What changed')}\n\n{proposal['summary']}",
        _describe_rounds(rounds),
    ]
    if review:
        # Links instead of the text, which could mention a user or close an issue.
        links = "\n".join(f"- [{comment.place}]({comment.url})" for comment in review)
        sections.append(f"{heading('💬', 'Review comments given to the agent')}\n\n{links}")
    changes = "\n".join(f"- `{change['path']}`: {change['reason']}" for change in proposal["changes"])
    sections.append(f"{heading('📁', 'Files')}\n\n{changes}")
    sections.append(closed("Agents, tokens and cost of the run", _describe_usages(usages, budget)))
    sections.append(
        f"Written by the platform.ai agent `{author}`, {_mark(budget.run_id)}. A person has to review it."
    )
    return "\n\n".join(section for section in sections if section)


def _describe_result(rounds: Sequence[Mapping[str, Any]]) -> str:
    if not rounds:
        return ""
    last = rounds[-1]
    if last["problems"]:
        return f"⚠️ {len(last['problems'])} open problems" if len(last["problems"]) > 1 else "⚠️ 1 open problem"
    return "⚠️ did not finish" if last["failure"] else f"✅ approved in round {len(rounds)}"


def _describe_rounds(rounds: Sequence[Mapping[str, Any]]) -> str:
    if not rounds:
        return ""
    lines = []
    last = rounds[-1]
    if last["problems"]:
        lines.append(f"**Problems that are still open:**\n\n{list_problems(last['problems'])}")
        if last["answer"]:
            lines.append(f"**Answer of the coder:** {last['answer']}")
    elif last["failure"]:
        lines.append(f"**The last review did not finish:** {last['failure']}")
    else:
        lines.append(f"Approved in round {len(rounds)}.")
    for number, round_ in enumerate(rounds[:-1], 1):
        lines.append(f"**Problems of round {number}:**\n\n{list_problems(round_['problems'])}")
        lines.append(f"**Answer of the coder:** {round_['answer']}")
    return heading("🔍", "Review by another agent") + "\n\n" + "\n\n".join(lines)


def _describe_usages(usages: Sequence[Usage], budget: RunBudget) -> str:
    rows = ["| Agent | Version | Model | Calls | Tokens | Cost |", "|---|---|---|---|---|---|"]
    rows += [
        f"| {usage.agent} | {f'`{usage.version}`' if usage.version else 'unknown'} | {usage.model} "
        f"| {usage.calls} | {usage.tokens:,} | {usage.cost_text} |"
        for usage in usages
    ]
    # Also what failed and was tried again.
    rows.append(f"| **Whole run** | | | {budget.calls} | | US$ {budget.cost:.4f} |")
    return "\n".join(rows)
