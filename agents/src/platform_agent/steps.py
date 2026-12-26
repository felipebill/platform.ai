"""The steps of a run (ADR 0004). Each one is plain Python and can be tested without a graph.

A step receives the state and returns what it adds. The state has only text, numbers, lists
and dictionaries, because it is saved after each step. Tokens and keys stay in `Steps`, never in the state.
"""

import json
from dataclasses import asdict
from typing import Any, TypedDict

from .coder import Proposal, check_proposal, diff, task_for
from .errors import AgentError
from .formatting import SETTINGS_FILE, PythonFormatter
from .github import Comment, File, Issue, PullRequest, Repository
from .guardrails import check_issue
from .publisher import LABEL, branch_prefix, publish
from .runtime import Agent, Gateway, Usage, run_agent
from .spending import RunBudget
from .tools import ReadTools


class RunState(TypedDict, total=False):
    # From the command line.
    run_id: str
    repo: str
    agent: str
    number: int
    dry_run: bool
    # From `read`.
    issue: dict[str, Any]
    pull_request: dict[str, Any] | None
    review: list[dict[str, Any]]
    files: dict[str, dict[str, Any]]
    format_settings: str
    # From `code`.
    proposal: dict[str, Any]
    contents: dict[str, str]
    usage: dict[str, Any]
    # From `check`: the only files that `publish` accepts.
    after: dict[str, str]
    # From `publish`.
    url: str


class Steps:
    """What the steps need and must not be saved."""

    def __init__(self, repository: Repository, agent: Agent, gateway: Gateway, budget: RunBudget) -> None:
        self.repository = repository
        self.agent = agent
        self.gateway = gateway
        self.budget = budget

    def read(self, state: RunState) -> RunState:
        """Read the issue and its open pull request, and refuse what the owner did not approve."""
        issue = self._approved_issue(state["number"])
        print(f"Issue #{issue.number}: {issue.title}", flush=True)

        pull_request = self.repository.open_pull_request(branch_prefix(issue))
        if pull_request:
            print(f"Updating the open pull request: {pull_request.url}", flush=True)
        self._read_from(pull_request)
        files = self.repository.files()
        review = self.repository.review(pull_request, files) if pull_request else []
        for comment in review:
            print(f"  review of {comment.place}", flush=True)
        return {
            "issue": _plain(issue),
            "pull_request": _plain(pull_request) if pull_request else None,
            "review": [_plain(comment) for comment in review],
            "files": {path: _plain(file) for path, file in files.items()},
            "format_settings": self.repository.read(SETTINGS_FILE) if SETTINGS_FILE in files else "",
        }

    def code(self, state: RunState) -> RunState:
        """An agent writes the change. It already gets the guardrails, to correct its own answer."""
        # First, because wrong settings must stop the run before it pays for the model.
        formatter = PythonFormatter(state["format_settings"])
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        tools = ReadTools(self.repository, _files(state), limits=self.agent.limits)
        task = task_for(
            _issue(state),
            is_update=pull_request is not None,
            review=_review(state),
            limits=self.agent.limits,
        )
        proposal, usage = run_agent(
            self.agent,
            task,
            tools=tools.by_name(),
            answer=Proposal,
            check=lambda answer: self._apply_guardrails(answer, state, tools.contents, formatter),
            gateway=self.gateway,
            budget=self.budget,
        )
        print(f"\n{proposal.title}\n\n{proposal.summary}\n")
        print(
            f"Model: {usage.model}. Calls: {usage.calls}, and {usage.tool_calls} to tools. "
            f"Tokens: {usage.tokens}. Cost: {usage.cost_text}."
        )
        return {"proposal": proposal.model_dump(), "contents": dict(tools.contents), "usage": asdict(usage)}

    def check(self, state: RunState) -> RunState:
        """Apply the guardrails to the change, whatever happened inside the agent."""
        proposal = Proposal.model_validate(state["proposal"])
        contents = state["contents"]
        formatter = PythonFormatter(state["format_settings"])
        self._apply_guardrails(proposal, state, contents, formatter)
        if not proposal.changes:
            print("Nothing is missing. The pull request was not changed.")
            return {"after": {}}
        after = proposal.contents(contents, formatter)
        for change in proposal.changes:
            print(f"  {change.action:<6}  {change.path}\n          {change.reason}")
        print(f"\n{diff(contents, after)}\n")
        if state["dry_run"]:
            print("Dry run: nothing was written to GitHub.")
        return {"after": after}

    def publish(self, state: RunState) -> RunState:
        """Write to GitHub, if the issue is still the one that was approved."""
        issue = _issue(state)
        latest = self._approved_issue(issue.number)
        if (latest.title, latest.body) != (issue.title, issue.body):
            raise AgentError("the issue changed during the run. Nothing was written, so run it again")

        pull_request = _pull_request(state)
        self._read_from(pull_request)
        published = publish(
            self.repository,
            issue,
            Proposal.model_validate(state["proposal"]),
            state["after"],
            Usage(**state["usage"]),
            run_id=state["run_id"],
            seen=_files(state),
            current=pull_request,
            review=_review(state),
        )
        print(f"Pull request {'updated' if pull_request else 'opened'}: {published.url}")
        if LABEL not in published.labels:
            try:
                self.repository.add_label(published, LABEL)
            except AgentError as error:
                # The pull request is complete without it.
                print(f"Warning: the label '{LABEL}' was not added: {error}")
        return {"url": published.url}

    def _approved_issue(self, number: int) -> Issue:
        issue = self.repository.issue(number)
        check_issue(
            number=issue.number,
            author=issue.author,
            labels=issue.labels,
            state=issue.state,
            owner=self.repository.owner,
        )
        return issue

    def _read_from(self, pull_request: PullRequest | None) -> None:
        """Each step sets it, because an earlier step may have run in another process."""
        self.repository.commit = pull_request.commit if pull_request else None

    def _apply_guardrails(
        self, proposal: Proposal, state: RunState, contents: dict[str, str], formatter: PythonFormatter
    ) -> None:
        check_proposal(
            proposal,
            state["files"],
            contents,
            formatter,
            may_be_empty=state["pull_request"] is not None,
            limits=self.agent.limits,
        )


def has_something_to_publish(state: RunState) -> bool:
    return bool(state["after"]) and not state["dry_run"]


def _plain(item: Issue | PullRequest | Comment | File) -> dict[str, Any]:
    """The same data without Python types: sets and tuples become lists."""
    return json.loads(json.dumps(asdict(item), default=sorted))


def _issue(state: RunState) -> Issue:
    data = state["issue"]
    return Issue(**{**data, "labels": frozenset(data["labels"])})


def _pull_request(state: RunState) -> PullRequest | None:
    data = state["pull_request"]
    return PullRequest(**{**data, "labels": frozenset(data["labels"])}) if data else None


def _review(state: RunState) -> list[Comment]:
    return [
        Comment(**{**data, "lines": tuple(data["lines"]) if data["lines"] else None})
        for data in state["review"]
    ]


def _files(state: RunState) -> dict[str, File]:
    return {path: File(**data) for path, data in state["files"].items()}
