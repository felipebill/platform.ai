"""The steps of a run (ADR 0004). Each one is plain Python and can be tested without a graph.

A step receives the state and returns what it adds. The state has only text, numbers, lists
and dictionaries, because it is saved after each step. Tokens and keys stay in `Steps`, never in the state.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, TypedDict

from .answers import Answer
from .coder import Proposal, check_proposal, check_write_limits, diff, task_for
from .conversation import AgentRecorder, Recorder
from .errors import AgentError, Cancelled, NoTimeError, Paused, Refused, ServiceError
from .flow import Flow
from .formatting import SETTINGS_FILE, PythonFormatter
from .github import Comment, File, Issue, IssueComment, PullRequest, Repository, comment_on, label_of
from .guardrails import check_contents, check_issue, check_text
from .history import RunHistory
from .locks import TaskLost
from .log import say, warn
from .markdown import has_heading
from .pipeline import Node, Pipeline
from .planner import (
    Decision,
    Plan,
    answer_comment,
    answer_mark,
    check_plan,
    describe_plan,
    find_decision,
    plan_code,
    plan_comment,
    plan_mark,
    plan_task,
)
from .publisher import LABEL, branch_prefix, describe, publish
from .reviewer import Review, check_review, list_problems, review_task
from .runtime import Agent, Gateway, Usage, run_agent
from .spending import RunBudget
from .tools import ReadTools

# Changes with the state, because a run that was saved with another one cannot continue.
STATE_VERSION = 4
# The pages still understand these ones, which had the same texts in other steps.
READABLE_VERSIONS = (3, STATE_VERSION)


class RunState(TypedDict, total=False):
    # From the command line.
    version: int
    run_id: str
    repo: str
    agent: str
    number: int
    dry_run: bool
    # From the files, when the run started. The runs from before them have none.
    flow: dict[str, Any]
    pipeline: dict[str, Any]
    # From `read`.
    issue: dict[str, Any]
    pull_request: dict[str, Any] | None
    review: list[dict[str, Any]]
    files: dict[str, dict[str, Any]]
    format_settings: str
    # From `plan`: each plan with its code. `approve` adds the answer of the person to the last one.
    plans: list[dict[str, Any]]
    approved: bool
    # From `code`: the last answer, and the files that the agent read before it.
    answer: dict[str, Any]
    contents: dict[str, str]
    # From `plan`, `code` and `review`: what each agent spent, in order.
    usages: list[dict[str, Any]]
    # From `check`: the whole change, with the corrections. `publish` accepts only the files in `after`.
    proposal: dict[str, Any]
    originals: dict[str, str]
    after: dict[str, str]
    # Whether the last answer has changes, and whether it was a correction.
    has_changes: bool
    was_correction: bool
    # From `review`: the problems of each round, and what the coder answered.
    rounds: list[dict[str, Any]]
    needs_correction: bool
    # From `publish`.
    url: str


class Steps:
    """What the steps need and must not be saved."""

    def __init__(
        self,
        repository: Repository,
        pipeline: Pipeline,
        agents: Mapping[str, Agent],
        gateway: Gateway,
        budget: RunBudget,
        recorder: Recorder,
        history: RunHistory,
        *,
        comments: Repository | None = None,
        before_step: Callable[[], None] | None = None,
        on_start: Callable[[], None] | None = None,
        app_login: Callable[[], str] | None = None,
        open_reader: Callable[[str], Repository] | None = None,
        find_answer: Callable[[str], Answer | None] | None = None,
        flow: Flow | None = None,
    ) -> None:
        """`agents` has the ones of the pipeline, by name.

        `comments` has a token that writes to issues, and only a run that asks for approval needs it.

        `before_step` raises an error when the run has to stop. The steps before it are already saved.
        `on_start` is called once the issue is known to be approved, and must not raise an error.
        `app_login` gives the author of the issues that a source copied from another service.
        `open_reader` gives the repository for the tools of an agent, which can only read.
        `find_answer` gives the answer to a plan that a person gave in the pages.
        """
        self.repository = repository
        self.flow = flow or Flow()
        self.open_reader = open_reader
        self.find_answer = find_answer
        self.pipeline = pipeline
        self.agents = agents
        self.comments = comments
        self.before_step = before_step
        self.on_start = on_start
        self.app_login = app_login
        self.gateway = gateway
        self.budget = budget
        self.recorder = recorder
        self.history = history

    def read(self, state: RunState, node: Node) -> RunState:
        """Read the issue and its open pull request, and refuse what the owner did not approve."""
        issue = self._approved_issue(state["number"])
        say(f"Issue #{issue.number}: {issue.title}")
        self.history.save_title(issue.title)

        pull_request = self.repository.open_pull_request(branch_prefix(issue))
        if pull_request:
            say(f"Updating the open pull request: {pull_request.url}")
        self._read_from(pull_request)
        files = self.repository.files()
        review = self.repository.review(pull_request, files) if pull_request else []
        for comment in review:
            say(f"  review of {comment.place}")
        if self.on_start:
            # At the end, so that a step that is tried again does not call it twice.
            self.on_start()
        return {
            "issue": _plain(issue),
            "pull_request": _plain(pull_request) if pull_request else None,
            "review": [_plain(comment) for comment in review],
            "files": {path: _plain(file) for path, file in files.items()},
            "format_settings": self.repository.read(SETTINGS_FILE) if SETTINGS_FILE in files else "",
        }

    def plan(self, state: RunState, node: Node) -> RunState:
        """An agent proposes what to change, before anybody pays for the change."""
        planner = self.agents[node.step.agent]
        limits = self.agents[self.pipeline.author].limits
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        tools = ReadTools(self._reader(planner), _files(state), limits=planner.limits)
        plans = state.get("plans", [])
        answer, usage = run_agent(
            planner,
            plan_task(
                _issue(state),
                is_update=pull_request is not None,
                review=_review(state),
                rejected=plans,
                limits=limits,
            ),
            tools=tools.by_name(),
            answer=Plan,
            check=lambda plan: check_plan(plan, may_be_empty=pull_request is not None, limits=limits),
            gateway=self.gateway,
            budget=self.budget,
            record=AgentRecorder(self.recorder, node.name, planner.name),
            harness=self.flow.harness,
        )
        _print_usage(usage)
        plan = answer.model_dump()
        plan["code"] = plan_code(state["run_id"], len(plans), plan)
        return {
            "plans": [*plans, {**plan, "answer": "", "url": ""}],
            "approved": False,
            "usages": [*state.get("usages", []), asdict(usage)],
        }

    def ask(self, state: RunState, node: Node) -> RunState:
        """Show the plan to the person, on the issue."""
        plan = state["plans"][-1]
        say(f"\n{describe_plan(plan)}\n")
        if state["dry_run"]:
            say("Dry run: nothing was written to GitHub.")
            return {"approved": False}
        if self.comments is None:
            raise AgentError("this run cannot comment on the issue")
        # This step can run again after the comment was written.
        written = self.repository.issue_comments(state["number"])
        text = plan_comment(plan, state["run_id"])
        links = [comment.url for comment in written if has_heading(comment.text, plan_mark(plan["code"]))]
        if links:
            self.comments.confirm(comment_on(state["number"], text), links[0])
        else:
            self.comments.comment(state["number"], text)
        say(f"The plan was commented on issue #{state['number']}.")
        return {"approved": False}

    def approve(self, state: RunState, node: Node) -> RunState | None:
        """Read the answer of the owner, in the pages or on the issue. Without one, the run has to wait."""
        # It can be days later. A change now would make the approval mean something else.
        self._check_issue_is_the_same(state)
        plan = state["plans"][-1]
        comments = self.repository.issue_comments(state["number"])
        answer = self.find_answer(plan["code"]) if self.find_answer else None
        if answer:
            decision = Decision(answer.approved, answer.text, self._keep_on_issue(state, answer, comments))
        else:
            decision = find_decision(comments, plan["code"], self.repository.owner)
        if decision is None:
            return None
        say(f"The plan was {'approved' if decision.approved else 'rejected'}: {decision.url}")
        self.recorder.add(
            "decision",
            {
                "author": answer.by if answer else self.repository.owner,
                "place": answer.place if answer else "GitHub",
                "plan": plan["code"],
                "approved": decision.approved,
                "text": decision.text,
                "url": decision.url,
            },
            step=node.name,
            # This step runs again if the process stops before the checkpoint.
            same_as=f"decision/{plan['code']}/{decision}",
        )
        if not decision.approved and len(state["plans"]) >= node.step.max_rounds:
            say(f"This was the last of {node.step.max_rounds} plans, so the run ends without a change.")
        plan = {**plan, "answer": decision.text, "url": decision.url}
        return {"plans": [*state["plans"][:-1], plan], "approved": decision.approved}

    def _keep_on_issue(self, state: RunState, answer: Answer, comments: list[IssueComment]) -> str:
        """GitHub has the whole history, also of an answer from the pages. Returns the link."""
        if self.comments is None:
            raise AgentError("this run cannot comment on the issue")
        text = self.recorder.clean(answer_comment(answer.plan, approved=answer.approved, text=answer.text))
        # This step can run again after the comment was written.
        for comment in comments:
            if has_heading(comment.text, answer_mark(answer.plan)):
                self.comments.confirm(comment_on(state["number"], text), comment.url)
                return comment.url
        return self.comments.comment(state["number"], text)

    def code(self, state: RunState, node: Node) -> RunState:
        """An agent writes the change, or corrects it. It gets the guardrails, to fix its own answer."""
        agent = self.agents[node.step.agent]
        # First, because wrong settings must stop the run before it pays for the model.
        formatter = PythonFormatter(state["format_settings"])
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        changed = state.get("after", {})
        tools = ReadTools(self._reader(agent), _files(state), limits=agent.limits, changed=changed)
        is_correction = state.get("needs_correction", False)
        task = task_for(
            _issue(state),
            is_update=pull_request is not None,
            review=_review(state),
            plan=_approved_plan(state),
            problems=list_problems(state["rounds"][-1]["problems"]) if is_correction else "",
            # Also the ones of the agents before this one.
            changes=diff(state["originals"], changed) if changed else "",
            limits=agent.limits,
        )
        try:
            answer, usage = run_agent(
                agent,
                task,
                tools=tools.by_name(),
                answer=Proposal,
                check=lambda answer: self._apply_guardrails(answer, state, tools.contents, formatter, agent),
                gateway=self.gateway,
                budget=self.budget,
                record=AgentRecorder(self.recorder, node.name, agent.name),
                harness=self.flow.harness,
            )
        except (Refused, Cancelled, Paused, ServiceError, NoTimeError):
            raise
        except AgentError as error:
            if not is_correction:
                raise
            # The change from before it passed the guardrails, so it is not lost.
            say(f"The correction did not finish: {error}")
            summary = "The correction did not finish, so nothing was changed after this review."
            answer = Proposal(title=state["proposal"]["title"], summary=summary, changes=[])
            return {"answer": answer.model_dump(), "contents": {}}
        say(f"\n{answer.title}\n\n{answer.summary}\n")
        _print_usage(usage)
        return {
            "answer": answer.model_dump(),
            "contents": dict(tools.contents),
            "usages": [*state.get("usages", []), asdict(usage)],
        }

    def check(self, state: RunState, node: Node) -> RunState:
        """Apply the guardrails to the whole change, whatever happened inside the agent."""
        answer = Proposal.model_validate(state["answer"])
        contents = state["contents"]
        after = self._apply_guardrails(
            answer,
            state,
            contents,
            PythonFormatter(state["format_settings"]),
            self.agents[node.step.agent],
        )
        before = state.get("after", {})
        for change in answer.changes:
            say(f"  {change.action:<6}  {change.path}\n          {change.reason}")
        # A correction shows only what is new in it.
        new = {path: text for path, text in after.items() if before.get(path) != text}
        if new:
            say(f"\n{diff({**contents, **before}, new)}\n")
        elif after:
            say("The change stays as it was.")
        else:
            say("Nothing is missing, so nothing is published.")
        was_correction = state.get("needs_correction", False)
        rounds = state.get("rounds", [])
        if was_correction:
            rounds = [*rounds[:-1], {**rounds[-1], "answer": answer.summary}]
        done: RunState = {
            "proposal": _join(state.get("proposal"), answer, after),
            "originals": _originals(state, answer),
            "after": after,
            "has_changes": bool(answer.changes),
            "was_correction": was_correction,
            "rounds": rounds,
            "needs_correction": False,
        }
        if state["dry_run"] and after_check(self.pipeline, node, {**state, **done}).target is None:
            say("Dry run: nothing was written to GitHub.")
        return done

    def review(self, state: RunState, node: Node) -> RunState:
        """Another agent compares the change with the issue. A person still reviews the pull request."""
        reviewer = self.agents[node.step.agent]
        self._read_from(_pull_request(state))
        tools = ReadTools(
            self._reader(reviewer), _files(state), limits=reviewer.limits, changed=state["after"]
        )
        proposal = state["proposal"]
        changes = diff(state["originals"], state["after"])
        rounds, usages = state["rounds"], state["usages"]
        say(f"Review {len(rounds) + 1} of up to {node.step.max_rounds}")
        problems, failure = [], ""
        try:
            verdict, usage = run_agent(
                reviewer,
                review_task(
                    _issue(state),
                    title=proposal["title"],
                    summary=proposal["summary"],
                    changes=changes,
                    is_update=state["pull_request"] is not None,
                    review=_review(state),
                    plan=_approved_plan(state),
                    rounds=rounds,
                ),
                tools=tools.by_name(),
                answer=Review,
                check=check_review,
                gateway=self.gateway,
                budget=self.budget,
                record=AgentRecorder(self.recorder, node.name, reviewer.name),
                harness=self.flow.harness,
            )
        except (Refused, Cancelled, Paused, ServiceError, NoTimeError):
            raise
        except AgentError as error:
            # The change already passed the guardrails, and a person reviews it anyway.
            failure = str(error)
            say(f"The review did not finish: {failure}")
        else:
            problems = [problem.model_dump() for problem in verdict.problems]
            usages = [*usages, asdict(usage)]
            say(f"\n{list_problems(problems)}\n" if problems else "\nApproved, without problems.\n")
            _print_usage(usage)

        rounds = [*rounds, {"problems": problems, "failure": failure, "answer": ""}]
        # A correction only starts if it can end, because the change that exists must not be lost.
        needs_correction = (
            bool(problems)
            and len(rounds) < node.step.max_rounds
            and self.budget.has_room_for(*(agent.limits for agent in self._between(node)))
        )
        if state["dry_run"] and not needs_correction:
            say("Dry run: nothing was written to GitHub.")
        return {"rounds": rounds, "usages": usages, "needs_correction": needs_correction}

    def publish(self, state: RunState, node: Node) -> RunState:
        """Write to GitHub, if the issue is still the one that was approved."""
        issue = _issue(state)
        self._check_issue_is_the_same(state)
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        published = publish(
            self.repository,
            issue,
            state["proposal"]["title"],
            describe(
                state["proposal"],
                [Usage(**usage) for usage in state["usages"]],
                self.budget,
                author=self.agents[self.pipeline.author].name,
                pipeline=self.pipeline,
                approval=state["plans"][-1]["url"] if state.get("approved") else "",
                review=_review(state) if pull_request else (),
                rounds=state["rounds"],
            ),
            state["after"],
            run_id=state["run_id"],
            seen=_files(state),
            current=pull_request,
        )
        say(f"Pull request {'updated' if pull_request else 'opened'}: {published.url}")
        if LABEL not in published.labels:
            try:
                self.repository.add_label(published, LABEL)
            except (TaskLost, Cancelled, Paused):
                raise
            except AgentError as error:
                # The pull request is complete without it.
                warn(f"the label '{LABEL}' was not added: {error}")
        else:
            self.repository.confirm(label_of(published, LABEL), published.url)
        return {"url": published.url}

    def _between(self, gate: Node) -> list[Agent]:
        """Who works again when a gate sends the work back, with the agent of the gate."""
        names = [step.name for step in self.pipeline.steps]
        steps = self.pipeline.steps[names.index(gate.step.back_to) : names.index(gate.name) + 1]
        return [self.agents[step.agent] for step in steps if step.agent]

    def _check_issue_is_the_same(self, state: RunState) -> None:
        issue = _issue(state)
        latest = self._approved_issue(issue.number)
        if (latest.title, latest.body) != (issue.title, issue.body):
            raise AgentError("the issue changed during the run. No branch was written, so run it again")

    def _approved_issue(self, number: int) -> Issue:
        issue = self.repository.issue(number)
        # Asked only when it matters. No person has a name that ends like this.
        is_app = issue.author.endswith("[bot]")
        check_issue(
            number=issue.number,
            author=issue.author,
            labels=issue.labels,
            state=issue.state,
            owner=self.repository.owner,
            app=self.app_login() if is_app and self.app_login else "",
        )
        return issue

    def _read_from(self, pull_request: PullRequest | None) -> None:
        """Each step sets it, because an earlier step may have run in another process."""
        self.repository.commit = pull_request.commit if pull_request else None

    def _reader(self, agent: Agent) -> Repository:
        """What the model asks for goes with the key of its agent, at the same commit."""
        if self.open_reader is None or not agent.tools:
            return self.repository
        reader = self.open_reader(agent.name)
        reader.commit = self.repository.commit
        return reader

    def _apply_guardrails(
        self,
        answer: Proposal,
        state: RunState,
        contents: dict[str, str],
        formatter: PythonFormatter,
        agent: Agent,
    ) -> dict[str, str]:
        """Return the whole change: the files of the rounds before, with this answer on top."""
        before = state.get("after", {})
        check_proposal(
            answer,
            state["files"].keys() | before.keys(),
            contents,
            formatter,
            may_be_empty=state["pull_request"] is not None or bool(before),
            limits=agent.limits,
        )
        if not answer.changes:
            # It goes to the pull request, as the answer to the review.
            check_text(answer.summary)
            return before
        originals = _originals(state, answer, contents)
        after = {**before, **answer.contents(contents, formatter)}
        # A correction can put a file back as it was.
        after = {path: text for path, text in after.items() if originals.get(path) != text}
        if after:
            check_contents(after)
        if len(self.pipeline.writers) == 1:
            # With more agents, the limits of each one are only for its own answer, checked above.
            check_write_limits(after, agent.limits)
        return after


@dataclass(frozen=True)
class Way:
    """One way out of a step. Without a target, the run ends."""

    label: str
    target: str | None


NO_CHANGE = Way("nothing to change", None)
DRY_RUN = Way("dry run", None)


def after_ask(pipeline: Pipeline, node: Node, state: RunState) -> Way:
    return DRY_RUN if state["dry_run"] else Way("wait for the answer", _next(pipeline, node).name)


def after_approve(pipeline: Pipeline, node: Node, state: RunState) -> Way:
    if state["approved"]:
        return Way("approved", _next(pipeline, node).name)
    if len(state["plans"]) >= node.step.max_rounds:
        return Way("rejected too many times", None)
    return Way("rejected", node.step.back_to)


def after_check(pipeline: Pipeline, node: Node, state: RunState) -> Way:
    following = _next(pipeline, node)
    if not state["after"] and following.action != "code":
        return NO_CHANGE
    if state["was_correction"] and not state["has_changes"]:
        # Nothing is new since the review that asked for the correction, so it goes on after it.
        following = _next(pipeline, _gate(pipeline))
    return _forward(following, state)


def after_review(pipeline: Pipeline, node: Node, state: RunState) -> Way:
    if state["needs_correction"]:
        return Way("problems to correct", node.step.back_to)
    return _forward(_next(pipeline, node), state)


def _forward(following: Node, state: RunState) -> Way:
    if following.action == "publish":
        return DRY_RUN if state["dry_run"] else Way("ready to publish", following.name)
    label = "changes to review" if following.action == "review" else "next agent"
    return Way(label, following.name)


def ways(pipeline: Pipeline, node: Node) -> list[Way]:
    """All the ways out of a step, for the graph. A step with only one has no label."""
    # Only the step where the review sends the work back can have a correction.
    is_corrected = node.step is not None and node.step.name == _gate(pipeline).step.back_to
    states: dict[str, list[RunState]] = {
        "ask": [{"dry_run": dry_run} for dry_run in (False, True)],
        "approve": [
            {"approved": approved, "plans": [{}] * count}
            for approved, count in ((True, 1), (False, 0), (False, node.step.max_rounds if node.step else 0))
        ],
        "check": [
            {"after": after, "has_changes": changed, "was_correction": corrected, "dry_run": dry_run}
            for after in ({"file": ""}, {})
            for changed in (True, False)
            for corrected in {False, is_corrected}
            for dry_run in (False, True)
        ],
        "review": [
            {"needs_correction": corrects, "dry_run": dry_run}
            for corrects in (True, False)
            for dry_run in (False, True)
        ],
    }
    if node.action not in AFTER:
        return [Way("", _next(pipeline, node).name if node.action != "publish" else None)]
    return list(dict.fromkeys(AFTER[node.action](pipeline, node, state) for state in states[node.action]))


AFTER: dict[str, Callable[[Pipeline, Node, RunState], Way]] = {
    "ask": after_ask,
    "approve": after_approve,
    "check": after_check,
    "review": after_review,
}


def _next(pipeline: Pipeline, node: Node) -> Node:
    nodes = pipeline.nodes
    return nodes[nodes.index(node) + 1]


def _gate(pipeline: Pipeline) -> Node:
    """The review, which is the only one that asks for a correction."""
    return next(node for node in pipeline.nodes if node.action == "review")


def _approved_plan(state: RunState) -> str:
    if not state.get("approved"):
        return ""
    plan = state["plans"][-1]
    note = f"\n\nNote of the person who approved it: {plan['answer']}" if plan["answer"] else ""
    return describe_plan(plan) + note


def _originals(state: RunState, answer: Proposal, contents: dict[str, str] | None = None) -> dict[str, str]:
    """The files of the repository that the run changed, as they were."""
    contents = state["contents"] if contents is None else contents
    before = state.get("after", {})
    modified = {
        change.path: contents[change.path]
        for change in answer.changes
        if change.path in state["files"] and change.path not in before
    }
    return {**state.get("originals", {}), **modified}


def _join(proposal: dict[str, Any] | None, answer: Proposal, after: dict[str, str]) -> dict[str, Any]:
    """The text of the first answer describes the change. A correction only adds the files that are new."""
    new = answer.model_dump()
    if proposal is None or not proposal["changes"]:
        return new
    known = {change["path"] for change in proposal["changes"]}
    changes = [*proposal["changes"], *(change for change in new["changes"] if change["path"] not in known)]
    return {**proposal, "changes": [change for change in changes if change["path"] in after]}


def _print_usage(usage: Usage) -> None:
    say(
        f"Model: {usage.model}. Calls: {usage.calls}, and {usage.tool_calls} to tools. "
        f"Tokens: {usage.tokens}. Cost: {usage.cost_text}.",
    )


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
