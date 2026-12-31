"""The steps of a run (ADR 0004). Each one is plain Python and can be tested without a graph.

A step receives the state and returns what it adds. The state has only text, numbers, lists
and dictionaries, because it is saved after each step. Tokens and keys stay in `Steps`, never in the state.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any, TypedDict

from .answers import Answer
from .change_approval import change_code, change_comment, change_mark, open_problems
from .coder import Proposal, check_proposal, check_write_limits, diff, task_for
from .conversation import AgentRecorder, Recorder
from .errors import AgentError, Cancelled, GateStopped, NoTimeError, Paused, Refused, ServiceError
from .flow import Flow
from .formatting import SETTINGS_FILE, PythonFormatter
from .github import Comment, File, Issue, IssueComment, PullRequest, Repository, comment_on, label_of
from .guardrails import MAX_COST, MAX_MODEL_CALLS, check_contents, check_issue, check_text
from .history import RunHistory
from .locks import TaskLost
from .log import say, warn
from .markdown import has_heading
from .pipeline import DONE, Member, Node, Pipeline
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
from .reviewer import WHOLE, Review, check_review, list_problems, review_task
from .routing import BACK, PASSED, STOPPED, after_check, after_choose, after_gate
from .rules import broken, describe_rule
from .runtime import Agent, Gateway, Usage, run_agent
from .spending import RunBudget
from .supervisor import Choice, check_choice, new_call, open_calls, supervisor_task
from .tools import ReadTools

# Changes with the state, because a run that was saved with another one cannot continue.
STATE_VERSION = 5
# The pages still understand these ones, which had the same texts in other steps.
READABLE_VERSIONS = (3, 4, STATE_VERSION)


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
    # `approved` is only about the plan. The answers about a change are in `rounds`.
    plans: list[dict[str, Any]]
    approved: bool
    # From `code`: the last answer, and the files that the agent read before it.
    answer: dict[str, Any]
    contents: dict[str, str]
    # From `choose`: each call of a supervisor to its team, with the reason. `code` and `check` add how
    # it ended. The one without an agent is the end of the work of the team.
    calls: list[dict[str, Any]]
    # From `plan`, `choose`, `code` and `review`: what each agent spent, in order.
    usages: list[dict[str, Any]]
    # From `check`: the whole change, with the corrections. `publish` accepts only the files in `after`.
    proposal: dict[str, Any]
    originals: dict[str, str]
    after: dict[str, str]
    # Whether the last answer has changes, and whether it was a correction.
    has_changes: bool
    # The gate that asked for the correction that was just made. Empty when it was not one.
    corrected_for: str
    # From `ask`: what waits for a person, with its code.
    question: dict[str, str]
    # From the gates of the change: the problems of each round, and what the agent answered.
    rounds: list[dict[str, Any]]
    # The gate that asks for a correction, until it is made.
    asked_by: str
    # How the last gate ended, which says where the run goes.
    outcome: str
    # Why a gate ended the run.
    stopped: str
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
        # In a team, nobody knows yet who will write.
        writer = self.pipeline.writers[0]
        limits = {} if writer.team else self.agents[writer.agent].limits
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
        """Show the plan or the change to the person, on the issue."""
        of = self.pipeline.approves(node.step)
        if of == "plan":
            plan = state["plans"][-1]
            code, text, mark = plan["code"], plan_comment(plan, state["run_id"]), plan_mark(plan["code"])
            say(f"\n{describe_plan(plan)}\n")
        else:
            code, text = self._question(state, node.step.name)
            mark = change_mark(code)
        question: RunState = {"question": {"code": code, "of": of, "step": node.step.name}}
        if state["dry_run"]:
            say("Dry run: nothing was written to GitHub.")
            return question
        comments = self._comments()
        # This step can run again after the comment was written.
        written = self.repository.issue_comments(state["number"])
        links = [comment.url for comment in written if has_heading(comment.text, mark)]
        if links:
            comments.confirm(comment_on(state["number"], text), links[0])
        else:
            comments.comment(state["number"], text)
        say(f"The {of} was commented on issue #{state['number']}. To answer: platform-agent approve {code}")
        return question

    def _question(self, state: RunState, step: str) -> tuple[str, str]:
        """The code of a change that waits for approval, and the comment about it."""
        before = _rounds_of(state, step)
        code = change_code(state["run_id"], step, len(before), state["after"])
        text = change_comment(
            code,
            state["run_id"],
            state["proposal"],
            diff(state["originals"], state["after"]),
            answer=before[-1]["answer"] if before else "",
            problems=open_problems(state.get("rounds", []), step),
        )
        return code, text

    def approve(self, state: RunState, node: Node) -> RunState | None:
        """Read the answer of the owner, in the pages or on the issue. Without one, the run has to wait."""
        # It can be days later. A change now would make the approval mean something else.
        self._check_issue_is_the_same(state)
        code, of = state["question"]["code"], state["question"]["of"]
        comments = self.repository.issue_comments(state["number"])
        answer = self.find_answer(code) if self.find_answer else None
        if answer:
            url = self._keep_on_issue(state, answer, of, comments)
            decision = Decision(answer.approved, answer.text, url)
        else:
            decision = find_decision(comments, code, self.repository.owner)
        if decision is None:
            return None
        say(f"The {of} was {'approved' if decision.approved else 'rejected'}: {decision.url}")
        self.recorder.add(
            "decision",
            {
                "author": answer.by if answer else self.repository.owner,
                "place": answer.place if answer else "GitHub",
                "of": of,
                # The name from when only a plan could wait.
                "plan": code,
                "approved": decision.approved,
                "text": decision.text,
                "url": decision.url,
            },
            step=node.name,
            # This step runs again if the process stops before the checkpoint.
            same_as=f"decision/{code}/{decision}",
        )
        done: RunState
        if of == "plan":
            plan = {**state["plans"][-1], "answer": decision.text, "url": decision.url}
            done = {"plans": [*state["plans"][:-1], plan], "approved": decision.approved}
            count = len(state["plans"])
        else:
            problems = [] if decision.approved else [{"file": WHOLE, "reason": decision.text}]
            proposal = state["proposal"]
            files = [{"path": one["path"], "change": one["reason"]} for one in proposal["changes"]]
            asked = {"code": code, "url": decision.url, "title": proposal["title"], "files": files}
            done = self._with_round(state, node, problems, **asked)
            count = len(_rounds_of(done, node.name))
        if decision.approved:
            return {**done, "outcome": PASSED}
        if count >= node.step.max_rounds:
            return {**done, **_stop(node, f"a person rejected the {of} {_times(count)}")}
        return {**done, **_back(node, of)}

    def rule(self, state: RunState, node: Node) -> RunState:
        """Our code checks the change with a rule that the pipeline chose."""
        step = node.step
        problem = broken(step.rule, step.value, state["originals"], state["after"])
        say(problem or f"The change respects the rule `{step.rule}`: {describe_rule(step.rule, step.value)}.")
        done = self._with_round(state, node, [{"file": WHOLE, "reason": problem}] if problem else [])
        return {**done, **self._outcome(done, node)}

    def stop(self, state: RunState, node: Node) -> RunState:
        """End the run with the reason that a gate gave. It is a step, so the reason is where people look."""
        raise GateStopped(state["stopped"])

    def _with_round(
        self, state: RunState, node: Node, problems: list[dict[str, str]], failure: str = "", **more: Any
    ) -> RunState:
        """Add what a gate said to the rounds of the run."""
        new = {"gate": node.name, "problems": problems, "failure": failure, "answer": "", **more}
        return {"rounds": [*state.get("rounds", []), new]}

    def _outcome(self, state: RunState, node: Node) -> RunState:
        """Where a gate of code or of an agent sends the change, after its round is in `state`."""
        rounds = _rounds_of(state, node.name)
        if not rounds[-1]["problems"] and not rounds[-1]["failure"]:
            return {"outcome": PASSED}
        # A correction only starts if it can end, because the change that exists must not be lost.
        if (
            rounds[-1]["problems"]
            and len(rounds) < node.step.max_rounds
            and self.budget.has_room_for(*self._between(node))
        ):
            return _back(node, "change")
        if node.step.after_last == "continue":
            return {"outcome": PASSED}
        reason = rounds[-1]["failure"] or list_problems(rounds[-1]["problems"])
        return _stop(node, f"the change was not accepted, after {_times(len(rounds))}:\n{reason}")

    def _comments(self) -> Repository:
        if self.comments is None:
            raise AgentError("this run cannot comment on the issue")
        return self.comments

    def _keep_on_issue(self, state: RunState, answer: Answer, of: str, comments: list[IssueComment]) -> str:
        """GitHub has the whole history, also of an answer from the pages. Returns the link."""
        text = self.recorder.clean(
            answer_comment(answer.plan, of=of, approved=answer.approved, text=answer.text)
        )
        # This step can run again after the comment was written.
        for comment in comments:
            if has_heading(comment.text, answer_mark(answer.plan, of)):
                self._comments().confirm(comment_on(state["number"], text), comment.url)
                return comment.url
        return self._comments().comment(state["number"], text)

    def choose(self, state: RunState, node: Node) -> RunState:
        """The supervisor of a team says who works now, or that the work is ready. It only reads."""
        supervisor = self.agents[node.agent]
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        after = state.get("after", {})
        tools = ReadTools(self._reader(supervisor), _files(state), limits=supervisor.limits, changed=after)
        calls = open_calls(state, node.name)
        problems, rejection = self._asked(state)
        reasons = {one["path"]: one["reason"] for one in state.get("proposal", {}).get("changes", [])}
        say(f"Call {len(calls) + 1} of up to {node.max_calls} to the team")
        usages = state.get("usages", [])
        try:
            choice, usage = run_agent(
                supervisor,
                supervisor_task(
                    _issue(state),
                    team={member.agent: self._describe(member) for member in node.team},
                    calls_left=node.max_calls - len(calls),
                    is_update=pull_request is not None,
                    review=_review(state),
                    plan=_approved_plan(state),
                    files={path: reasons.get(path, "Changed") for path in after},
                    problems=problems,
                    rejection=rejection,
                    assignment=open_calls(state, node.called_by)[-1]["task"] if node.called_by else "",
                    calls=calls,
                ),
                tools=tools.by_name(),
                answer=Choice,
                check=lambda choice: check_choice(
                    choice,
                    [member.agent for member in node.team],
                    may_end=bool(calls or after or pull_request),
                ),
                gateway=self.gateway,
                budget=self.budget,
                record=AgentRecorder(self.recorder, node.name, supervisor.name),
                harness=self.flow.harness,
            )
        except (Refused, Cancelled, Paused, ServiceError, NoTimeError):
            raise
        except AgentError as error:
            if not after and not node.called_by:
                raise
            # What the team made passed the guardrails, so it is not lost. A supervisor above can go on.
            say(f"The supervisor did not finish: {error}")
            return self._end_team(state, node.name, f"The supervisor did not finish: {error}", failed=True)
        _print_usage(usage)
        usages = [*usages, asdict(usage)]
        say(f"\nNext: {choice.agent}. {choice.reason}\n")
        if choice.agent != DONE:
            call = new_call(node.name, choice.agent, choice.task, choice.reason)
            return {"calls": [*state.get("calls", []), call], "usages": usages}
        done = {**self._end_team(state, node.name, choice.reason), "usages": usages}
        if state["dry_run"] and after_choose(self.pipeline, node, {**state, **done}).target is None:
            say("Dry run: nothing was written to GitHub.")
        return done

    def _describe(self, member: Member) -> str:
        description = self.agents[member.agent].description
        team = ", ".join(one.agent for one in member.team)
        return f"{description}. It leads a team: {team}" if team else description

    def _after_call(self, state: RunState, done: RunState, supervisor: str) -> RunState:
        """The supervisor is not paid to say that it cannot call anybody."""
        now = {**state, **done}
        count = len(open_calls(now, supervisor))
        if count < self.pipeline.node(supervisor).max_calls:
            return done
        times = "its only call" if count == 1 else f"all its {count} calls"
        return {**done, **self._end_team(now, supervisor, f"The team used {times}.")}

    def _end_team(self, state: RunState, name: str, reason: str, *, failed: bool = False) -> RunState:
        """The work goes on to the next step of the file, if there is a change, or to the supervisor above."""
        calls = open_calls(state, name)
        all_calls = [*state.get("calls", []), new_call(name, "", "", reason)]
        answers = [call["answer"] for call in calls if call["answer"]]
        if caller := self.pipeline.node(name).called_by:
            files = list(dict.fromkeys(path for call in calls for path in call["files"]))
            problems = [f"{call['agent']}: {call['problem']}" for call in calls if call["problem"]]
            if files or not (failed or problems):
                result = {"answer": "\n\n".join([*answers, reason] if failed else answers or [reason])}
            else:
                result = {"problem": "\n".join([reason, *problems])}
            done = {"calls": _with_result(all_calls, caller, files=files, **result)}
            return self._after_call(state, done, caller)
        done: RunState = {
            "calls": all_calls,
            # An update can need nothing. In the others, a team without a change did not do its work.
            "after": state.get("after", {}),
            "has_changes": any(call["files"] for call in calls),
            **_answered(state, "\n\n".join(answers) or reason),
            "outcome": PASSED,
        }
        is_missing = state["pull_request"] is None or any(call["problem"] for call in calls)
        if not done["after"] and is_missing:
            say("The team made no change, so the run ends without a pull request.")
            problems = [f"{call['agent']}: {call['problem']}" for call in calls if call["problem"]]
            stopped = "\n".join([f"`{name}`: the team made no change. {reason}", *problems])
            return {**done, "outcome": STOPPED, "stopped": stopped}
        return done

    def _asked(self, state: RunState) -> tuple[str, str]:
        """What a gate asks to correct: the problems of an agent or a rule, or the reason of a person."""
        gate = self.pipeline.node(state.get("asked_by"))
        if gate is None:
            return "", ""
        problems = state["rounds"][-1]["problems"]
        return ("", problems[0]["reason"]) if gate.action == "approve" else (list_problems(problems), "")

    def code(self, state: RunState, node: Node) -> RunState:
        """An agent writes the change, or corrects it. It gets the guardrails, to fix its own answer."""
        agent = self.agents[node.agent]
        # First, because wrong settings must stop the run before it pays for the model.
        formatter = PythonFormatter(state["format_settings"])
        pull_request = _pull_request(state)
        self._read_from(pull_request)
        changed = state.get("after", {})
        tools = ReadTools(self._reader(agent), _files(state), limits=agent.limits, changed=changed)
        problems, rejection = self._asked(state)
        task = task_for(
            _issue(state),
            is_update=pull_request is not None,
            review=_review(state),
            plan=_approved_plan(state),
            problems=problems,
            rejection=rejection,
            # Also the ones of the agents before this one.
            changes=diff(state["originals"], changed) if changed else "",
            assignment=state["calls"][-1]["task"] if node.member else "",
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
            if node.member:
                # The supervisor decides what to do, with the calls that are left.
                say(f"The agent did not finish: {error}")
                return {"calls": _with_result(state["calls"], node.called_by, problem=str(error))}
            if not state.get("asked_by"):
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
        done = self._check(state, node)
        if node.step.team:
            done = self._after_call(state, done, state["calls"][-1]["step"])
        else:
            done = {**done, "has_changes": bool(state["answer"]["changes"])}
            done = {**done, **_answered(state, state["answer"]["summary"])}
        if state["dry_run"] and after_check(self.pipeline, node, {**state, **done}).target is None:
            say("Dry run: nothing was written to GitHub.")
        return done

    def _check(self, state: RunState, node: Node) -> RunState:
        """The whole change, with the last answer on top."""
        worker = state["calls"][-1]["agent"] if node.step.team else node.step.agent
        if node.step.team and state["calls"][-1]["problem"]:
            # There is no answer, and what the team made before it was already checked.
            return {"after": state.get("after", {})}
        answer = Proposal.model_validate(state["answer"])
        contents = state["contents"]
        after = self._apply_guardrails(
            answer,
            state,
            contents,
            PythonFormatter(state["format_settings"]),
            self.agents[worker],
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
        done: RunState = {
            "proposal": _join(state.get("proposal"), answer, after),
            "originals": _originals(state, answer),
            "after": after,
        }
        if node.step.team:
            files = [change.path for change in answer.changes]
            done["calls"] = _with_result(
                state["calls"], state["calls"][-1]["step"], answer=answer.summary, files=files
            )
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
        rounds, usages = _rounds_of(state, node.name), state["usages"]
        number, most = len(rounds) + 1, node.step.max_rounds
        # Another gate can send the work back after the last round, and then the new change is still reviewed.
        say(f"Review {number} of up to {most}" if number <= most else f"Review {number}, only to know")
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
                    rejections=self._rejections(state),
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

        done = self._with_round(state, node, problems, failure)
        done = {**done, "usages": usages, **self._outcome(done, node)}
        if state["dry_run"] and after_gate(self.pipeline, node, {**state, **done}).target is None:
            say("Dry run: nothing was written to GitHub.")
        return done

    def _rejections(self, state: RunState) -> list[str]:
        """The reasons of the person who did not approve the change."""
        return [
            problem["reason"]
            for round_ in state["rounds"]
            if self.pipeline.action(round_["gate"]) == "approve"
            for problem in round_["problems"]
        ]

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
                calls=state.get("calls", []),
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

    def _between(self, gate: Node) -> list[Mapping[str, int | float]]:
        """The limits of who works again when a gate sends the work back, with the agent of the gate."""
        names = [step.name for step in self.pipeline.steps]
        steps = self.pipeline.steps[names.index(gate.step.back_to) : names.index(gate.name) + 1]
        agents = [self.agents[step.agent].limits for step in steps if step.agent]
        return agents + [self._most_expensive(step.team) for step in steps if step.team]

    def _most_expensive(self, team: tuple[Member, ...]) -> Mapping[str, int | float]:
        """At least one agent of a team works, with the supervisor over it if there is another one."""

        def most(name: str, default: float) -> float:
            return max(
                self.agents[one.agent].limits.get(name, default)
                + (self._most_expensive(one.team)[name] if one.team else 0)
                for one in team
            )

        return {
            "max_cost": most("max_cost", MAX_COST),
            "max_model_calls": most("max_model_calls", MAX_MODEL_CALLS),
        }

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
        if len(self.pipeline.writers) == 1 and not self.pipeline.writers[0].team:
            # With more agents, the limits of each one are only for its own answer, checked above.
            check_write_limits(after, agent.limits)
        return after


def _answered(state: RunState, answer: str) -> RunState:
    """The end of a correction, if it was one."""
    asked_by, rounds = state.get("asked_by", ""), state.get("rounds", [])
    if asked_by:
        rounds = [*rounds[:-1], {**rounds[-1], "answer": answer}]
    return {"corrected_for": asked_by, "asked_by": "", "rounds": rounds}


def _with_result(calls: list[dict[str, Any]], supervisor: str, **result: Any) -> list[dict[str, Any]]:
    """The calls of the teams, with how the last one of a supervisor ended."""
    last = max(number for number, call in enumerate(calls) if call["step"] == supervisor)
    return [*calls[:last], {**calls[last], **result}, *calls[last + 1 :]]


def _rounds_of(state: RunState, gate: str) -> list[dict[str, Any]]:
    """They count for the whole run, also when another gate sent the work back in the middle."""
    return [round_ for round_ in state.get("rounds", []) if round_["gate"] == gate]


def _back(node: Node, of: str) -> RunState:
    # The planner finds the reason with its plans.
    return {"outcome": BACK, "asked_by": node.name if of == "change" else ""}


def _stop(node: Node, reason: str) -> RunState:
    say(f"This was the last round of `{node.name}`, so the run ends without a pull request.")
    return {"outcome": STOPPED, "stopped": f"`{node.name}`: {reason}"}


def _times(count: int) -> str:
    return "1 round" if count == 1 else f"{count} rounds"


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
