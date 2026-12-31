"""Command line of the agent: platform-agent run --issue N"""

import argparse
import getpass
import json
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from urllib.parse import unquote, urlsplit

from confluent_kafka import Message
from dotenv import dotenv_values

from . import api, log
from .answers import Answer, Answers, open_answers
from .approvals import answer_plan
from .attempts import Claim, End, Failure, claim, open_requests
from .cancellations import Cancellations, open_cancellations
from .continuing import Continued, continue_from_page
from .conversation import Event, EventStore, Recorder, open_conversations
from .definitions import load_named_agent
from .editing import AgentChange, AgentForm, OpenedPullRequest, check_change, open_pull_request, read_form
from .errors import AgentError, Cancelled, Paused, Refused, ServiceError
from .events import RequestEvent
from .flow import Flow, configuration, flow_of, hash_of, load_flow
from .github import SOURCE, Repository, task_key
from .github_app import (
    COMMENT_PERMISSIONS,
    EDIT_PERMISSIONS,
    EXPLAIN_PERMISSIONS,
    READ_FILES_PERMISSIONS,
    READ_ISSUES_PERMISSIONS,
    READ_PERMISSIONS,
    READ_PULL_REQUESTS_PERMISSIONS,
    app_login,
    installation_token,
)
from .github_source import GitHubSource
from .graph import (
    BaseCheckpointSaver,
    find_saved_state,
    mermaid,
    new_run_id,
    next_step,
    open_checkpoints,
    run_graph,
    saved_state,
)
from .guardrails import AGENT_LABEL, MAX_TASK_ATTEMPTS
from .hiding import hide_secrets
from .history import History, RunHistory, open_history
from .intake import take_requests
from .jira import Jira
from .jira_source import SOURCE as JIRA
from .jira_source import JiraSource
from .keys import PLATFORM, all_keys, find_key
from .locks import TaskBusy, TaskLost, open_locks
from .log import say, warn
from .mcp import McpClient, McpError, McpTemporaryError
from .pauses import WAIT_SECONDS, Pause, Pauses, open_pauses
from .publisher import what_is_left
from .reporting import cancelled_comment, failure_comment, started_comment
from .run_attempts import RunAttempt, RunAttempts, code_version, open_run_attempts, worker_name
from .runs import open_runs
from .runtime import Gateway
from .spending import AgentUse, ModelCalls, RunBudget, open_model_calls
from .status import _ORDER, describe_tasks, read_tasks
from .steps import STATE_VERSION, RunState, Steps
from .task_queue import DEFAULT_SERVERS, FAILED_TASKS, TaskQueue
from .worker import StopRequested, Worker, run_until_it_ends
from .writes import WriteRecorder, describe_writes, open_writes

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DEFINITIONS_DIR = Path(__file__).resolve().parents[2] / "definitions"
FLOW_FILE = Path(__file__).resolve().parents[2] / "flow.yaml"
DEFAULT_REPO = "felipebill/platform.ai"
DEFAULT_BASE_URL = "http://127.0.0.1:4000"
DEFAULT_CONVERSATION_DAYS = "90"
# Without a run or a pull request.
WRITES_SHOWN = 20


def main() -> None:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('platform-agent')}")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue and open a pull request")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    run_parser.add_argument("--agent", help="agent definition (default: the one in flow.yaml)")
    run_parser.add_argument(
        "--plan",
        action=argparse.BooleanOptionalAction,
        help="wait for the approval of a plan first, or not (default: as in flow.yaml)",
    )
    run_parser.add_argument("--dry-run", action="store_true", help="write nothing to GitHub")
    continue_parser = commands.add_parser("continue", help="continue a run that stopped or waits for you")
    continue_parser.add_argument("run", help="id of the run, printed when it started")
    source_parser = commands.add_parser("source", help="put the approved issues in the queue of the workers")
    source_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    source_parser.add_argument("--agent", help="agent definition (default: the one in flow.yaml)")
    source_parser.add_argument(
        "--every", type=_seconds, default=60, metavar="SECONDS", help="time between two reads (default: 60)"
    )
    source_parser.add_argument("--once", action="store_true", help="read the issues once and stop")
    source_parser.add_argument("--dry-run", action="store_true", help="only show the approved issues")
    source_parser.add_argument(
        "--publish-again", action="store_true", help="after Kafka lost its data, publish what did not end"
    )
    worker_parser = commands.add_parser("worker", help="run the agents for the issues in the queue")
    worker_parser.add_argument(
        "--parallel", type=int, choices=range(1, 5), default=2, help="runs at the same time (default: 2)"
    )
    status_parser = commands.add_parser("status", help="show the tasks of the workers and their cost")
    status_parser.add_argument("--all", action="store_true", help="show all the finished tasks")
    status_parser.add_argument(
        "--state", choices=_ORDER, metavar="STATE", help="show only tasks in this state"
    )
    failed_parser = commands.add_parser("failed", help="list the tasks that the workers gave up on")
    failed_parser.add_argument("--last", type=_last_count, metavar="N", help="show the last N failed tasks")
    send_back_parser = commands.add_parser("send-back", help="put a failed task in the queue again")
    send_back_parser.add_argument("run", help="id of the run, shown by `platform-agent failed`")
    cancel_parser = commands.add_parser("cancel", help="stop a run for good, wherever it is")
    cancel_parser.add_argument("run", help="id of the run, shown by `platform-agent status`")
    commands.add_parser("pause", help="stop all the agents, until `unpause`")
    commands.add_parser("unpause", help="let all the agents go on from where they stopped")
    log_parser = commands.add_parser("log", help="print the conversation of a run")
    log_parser.add_argument("run", help="id of the run")
    log_parser.add_argument("--short", action="store_true", help="print only one headline per event")
    log_parser.add_argument("--step", metavar="STEP", help="print only one step, such as `review`")
    writes_parser = commands.add_parser("writes", help="show what the runs wrote to GitHub")
    writes_parser.add_argument(
        "of", nargs="?", metavar="RUN|PULL_REQUEST", help="id of a run or number of a pull request"
    )
    writes_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    writes_parser.add_argument(
        "--last",
        type=_last_count,
        metavar="N",
        help=f"show the last N writes (default: {WRITES_SHOWN})",
    )
    versions_parser = commands.add_parser("versions", help="show the versions of the agents")
    versions_parser.add_argument(
        "of", nargs="?", metavar="RUN|VERSION", help="what a run used, or the content of a version"
    )
    commands.add_parser("clean", help="delete the conversations older than PLATFORM_CONVERSATION_DAYS")
    ui_parser = commands.add_parser("ui", help="open the pages that show the runs, only on this computer")
    ui_parser.add_argument("--port", type=_port, default=api.PORT, help="default: %(default)s")
    ui_parser.add_argument(
        "--in-container",
        action="store_true",
        help="accept connections from outside the container, whose port must be only of this computer",
    )
    commands.add_parser("graph", help="print the workflow as Mermaid")
    args = parser.parse_args()
    if args.command == "writes" and args.last is not None and args.of is not None:
        writes_parser.error("--last cannot be used with a run ID or pull request number")

    try:
        if args.command == "graph":
            print(mermaid())
            return

        # Windows consoles may not use UTF-8, and the model may answer with any character.
        sys.stdout.reconfigure(errors="replace")
        env = {**dotenv_values(ENV_FILE), **os.environ}
        _configure_log(env, args.command)
        if args.command == "continue":
            continue_run(env, args.run)
        elif args.command == "source":
            watch_issues(
                env,
                args.repo,
                args.agent,
                every=args.every,
                once=args.once,
                dry_run=args.dry_run,
                publish_again=args.publish_again,
            )
        elif args.command == "worker":
            work(env, args.parallel)
        elif args.command == "status":
            print_status(env, show_all=args.all, state=args.state)
        elif args.command == "failed":
            print_failed(env, last=args.last)
        elif args.command == "send-back":
            send_back(env, args.run)
        elif args.command == "cancel":
            cancel(env, args.run)
        elif args.command == "pause":
            pause(env)
        elif args.command == "unpause":
            unpause(env)
        elif args.command == "log":
            print_conversation(env, args.run, short=args.short, step=args.step)
        elif args.command == "writes":
            print_writes(env, args.repo, args.of, last=args.last)
        elif args.command == "versions":
            print_versions(env, args.of)
        elif args.command == "ui":
            serve_ui(env, args.port, in_container=args.in_container)
        elif args.command == "clean":
            clean(env)
        else:
            run(
                env,
                args.repo,
                args.issue,
                dry_run=args.dry_run,
                plan_first=args.plan,
                agent_name=args.agent,
            )
    except Refused as error:
        raise _exit(f"Refused: {error}") from error
    except Cancelled as error:
        raise _exit(f"Cancelled: {error}") from error
    except AgentError as error:
        raise _exit(f"Failed: {error}") from error


def _configure_log(env: dict[str, str | None], command: str) -> None:
    """Without a terminal, programs read the output. The other commands are always for a person."""
    kind = env.get("PLATFORM_LOG") or "text"
    if kind not in ("text", "json"):
        raise AgentError(f"PLATFORM_LOG must be text or json, not {kind!r}")
    log.configure(as_json=kind == "json" and command in ("source", "worker"), secrets=_secrets(env))


def _secrets(env: dict[str, str | None]) -> list[str]:
    """The ones of our settings, which no text can have."""
    secrets = [*all_keys(env), env.get("JIRA_API_TOKEN") or ""]
    for name in ("PLATFORM_DATABASE_URL", "PLATFORM_REDIS_URL"):
        password = urlsplit(env.get(name) or "").password or ""
        # In a URL, a password can be written in another way.
        secrets += [password, unquote(password)]
    # A very short one would hide parts of other words, and it protects nothing.
    return [secret for secret in secrets if len(secret) >= 6]


def _exit(message: str) -> SystemExit:
    if not log.is_json():
        return SystemExit(message)
    say(message, "error")
    return SystemExit(1)


def run(
    env: dict[str, str | None],
    repo: str,
    number: int,
    *,
    dry_run: bool,
    plan_first: bool | None = None,
    agent_name: str | None = None,
) -> None:
    """Without `plan_first` or `agent_name`, they come from the file with the options of the flow."""
    # First, because a wrong name or option must not need a database.
    flow = _flow(agent_name, plan_first)
    agent_name = flow.coder
    run_id = new_run_id(number)
    state: RunState = {
        "version": STATE_VERSION,
        "run_id": run_id,
        "repo": repo,
        "agent": agent_name,
        "number": number,
        "dry_run": dry_run,
        "plan_first": flow.plan_first,
        "flow": flow.saved(),
    }
    _wait_for_the_agents(env, None)
    try:
        _start_run(env, state)
    except Paused:
        _continue_after_pause(env, run_id)


def _start_run(env: dict[str, str | None], state: RunState) -> None:
    run_id, repo, number, agent_name = (state[name] for name in ("run_id", "repo", "number", "agent"))
    dry_run = state["dry_run"]
    database_url = _database_url(env)
    with (
        open_checkpoints(database_url) as checkpoints,
        open_model_calls(database_url) as calls,
        open_conversations(database_url) as events,
        open_history(database_url) as history,
        open_answers(database_url) as answers,
        open_cancellations(database_url) as cancellations,
        open_pauses(database_url) as pauses,
        open_run_attempts(database_url) as attempts,
        _lock(env, state) as check_lock,
    ):
        budget, before_write = _with_checks(cancellations, pauses, calls, run_id, check_lock)
        steps = _steps(env, state, budget, events, history, answers, before_write, pauses.check)
        history.start_run(run_id, repo, number, agent_name, dry_run=dry_run)
        say(f"Run {run_id}. If it stops: platform-agent continue {run_id}")
        with _attempt(attempts, run_id) as end:
            end(_run_and_explain(env, steps, checkpoints, run_id, state))


def continue_run(env: dict[str, str | None], run_id: str) -> None:
    _wait_for_the_agents(env, run_id)
    try:
        _continue_run(env, run_id)
    except Paused:
        _continue_after_pause(env, run_id)


def _continue_after_pause(env: dict[str, str | None], run_id: str) -> None:
    """The process waits without the lock and without a token, which would end in the meantime."""
    while True:
        _wait_for_the_agents(env, run_id)
        # It can be paused again.
        with suppress(Paused):
            return _continue_run(env, run_id)


def _wait_for_the_agents(env: dict[str, str | None], run_id: str | None) -> None:
    """While they are paused. Without `run_id`, nothing started yet."""
    with open_pauses(_database_url(env)) as pauses:
        found = pauses.find()
        if found is None:
            return
        say(f"All the agents are paused {_describe_pause(found)}. Waiting for `platform-agent unpause`.")
        try:
            while pauses.find():
                time.sleep(WAIT_SECONDS)
        except KeyboardInterrupt:
            after = f"To go on after the pause: platform-agent continue {run_id}"
            raise _exit(f"Stopped. {after}" if run_id else "Stopped. The run did not start.") from None
    say("The pause ended.")


def _continue_run(env: dict[str, str | None], run_id: str) -> None:
    database_url = _database_url(env)
    with (
        open_checkpoints(database_url) as checkpoints,
        open_model_calls(database_url) as calls,
        open_conversations(database_url) as events,
        open_history(database_url) as history,
        open_answers(database_url) as answers,
        open_cancellations(database_url) as cancellations,
        open_pauses(database_url) as pauses,
        open_run_attempts(database_url) as attempts,
    ):
        state = saved_state(checkpoints, run_id)
        cancellations.check(run_id)
        if state.get("version") != STATE_VERSION:
            raise AgentError(f"run {run_id} is from another version, which cannot be continued")
        with _lock(env, state) as check_lock:
            budget, before_write = _with_checks(cancellations, pauses, calls, run_id, check_lock)
            steps = _steps(env, state, budget, events, history, answers, before_write, pauses.check)
            step = next_step(steps, checkpoints, run_id)
            history.start_run(
                run_id, state["repo"], state["number"], state["agent"], dry_run=state["dry_run"]
            )
            if step is None:
                history.finish_run(run_id)
                say(f"Run {run_id} already finished.")
                return
            say(f"Continuing run {run_id} from the step '{step}'")
            with _attempt(attempts, run_id) as end:
                end(_run_and_explain(env, steps, checkpoints, run_id))


@contextmanager
def _attempt(attempts: RunAttempts, run_id: str) -> Iterator[Callable[[End], None]]:
    """Record an attempt in this terminal. Gives how to say its end, when there is no error."""
    record = attempts.start(run_id, "terminal")
    with attempts.ending(record), log.context(attempt=record.number, attempt_id=str(record.id)):
        yield lambda end: attempts.end(record, end)


def _with_checks(
    cancellations: Cancellations,
    pauses: Pauses,
    calls: ModelCalls,
    run_id: str,
    check_lock: Callable[[], None] | None,
) -> tuple[RunBudget, Callable[[], None]]:
    """The limits of the run and the check to do before each write. Both see a cancellation and a pause."""

    def check() -> None:
        cancellations.check(run_id)
        pauses.check()

    def before_write() -> None:
        check()
        if check_lock:
            check_lock()

    return RunBudget(calls, run_id, check), before_write


@contextmanager
def _lock(env: dict[str, str | None], state: RunState) -> Iterator[Callable[[], None] | None]:
    """Keep other runs away from the issue. Gives the check to do before each write."""
    url = env.get("PLATFORM_REDIS_URL")
    # Without Redis there are no workers, and a dry run writes nothing.
    if not url or state["dry_run"]:
        yield None
        return
    with open_locks(url) as locks, locks.hold(task_key(state["repo"], state["number"])) as lock:
        yield lock.check


def watch_issues(
    env: dict[str, str | None],
    repo: str,
    agent_name: str | None,
    *,
    every: int = 60,
    once: bool = False,
    dry_run: bool = False,
    publish_again: bool = False,
) -> None:
    agent_name = _flow(agent_name).coder
    if dry_run:
        source = _github_source(env, repo, agent_name)
        for event in source.read_requests():
            say(f"Approved: {_describe(event)}")
        refused = list(source.refused.values())
        if jira := _jira(env):
            tickets = _jira_source(env, repo, agent_name, jira, lambda request_id: False)
            for ticket in tickets.approved():
                say(f"Approved: ticket {ticket.key} for '{agent_name}': {_printable(ticket.title)}")
            refused += tickets.refused.values()
        for reason in refused:
            say(f"Refused: {reason}")
        say("Dry run: nothing was published.")
        return
    database_url = _database_url(env)
    if publish_again:
        with open_requests(database_url) as requests:
            say(f"{requests.publish_again()} requests will be published again.")
    said: set[str] = set()
    is_paused = False
    say(f"Reading the issues of {repo} with the label '{AGENT_LABEL}'.")
    if jira := _jira(env):
        say(f"Reading the tickets of the project {jira.project} of Jira with the same label.")
    try:
        while True:
            try:
                with log.context(step="source"):
                    # It also writes to GitHub, when it copies a ticket of Jira.
                    with open_pauses(database_url) as pauses:
                        pauses.check()
                    _take_issues(env, repo, agent_name, database_url, said)
                    _check_pull_requests(env, repo, database_url)
                is_paused = False
            except Paused as error:
                if not is_paused:
                    say(f"{error}. The issues are read again after the pause.")
                is_paused = True
            except ServiceError as error:
                if once:
                    raise
                # Everything is created again the next time, so it does not matter which service stopped.
                warn(f"{error}. Trying again in {every} seconds.")
            if once:
                return
            time.sleep(every)
    except KeyboardInterrupt:
        say("Stopped. The next start goes on from here.")


def _take_issues(
    env: dict[str, str | None], repo: str, agent_name: str, database_url: str, said: set[str]
) -> None:
    source = _github_source(env, repo, agent_name)
    queue = TaskQueue(env.get("PLATFORM_KAFKA_SERVERS") or DEFAULT_SERVERS)

    def publish(event: RequestEvent) -> None:
        queue.publish(event)
        say(f"Published: {_describe(event)}")

    def explain(reasons: Iterable[str]) -> None:
        for reason in reasons:
            # Each reason once, and not in every read.
            if reason not in said:
                say(f"Refused: {reason}")
                said.add(reason)

    with open_requests(database_url) as requests:
        take_requests(source, requests, publish, _new_run_id)
        explain(source.refused.values())
        # The last one, so that a problem in Jira does not stop the issues of GitHub.
        if jira := _jira(env):
            tickets = _jira_source(env, repo, agent_name, jira, requests.is_known)
            take_requests(tickets, requests, publish, _new_run_id)
            explain(tickets.refused.values())
            requests.answer_ends(JIRA, tickets.reply_end)


def _check_pull_requests(env: dict[str, str | None], repo: str, database_url: str) -> None:
    """How the pull requests of the agents ended, for the page of the results."""
    try:
        with open_writes(database_url) as writes:
            numbers = writes.pull_requests_to_check(repo)
            if not numbers:
                return
            token = installation_token(env, repo, permissions=READ_PULL_REQUESTS_PERMISSIONS)
            repository = _repository(env, repo, token, None)
            for number in numbers:
                try:
                    state = repository.pull_request_state(number)
                except McpTemporaryError:
                    raise
                except McpError as error:
                    # One that GitHub does not give must not hide the others.
                    warn(f"nobody knows how the pull request #{number} ended: {error}")
                    state = "unknown"
                writes.save_pull_request(repo, number, state)
    except ServiceError as error:
        # The issues are worth more than the numbers. The next read tries again.
        warn(f"the pull requests were not checked: {error}")


def _jira(env: dict[str, str | None]) -> Jira | None:
    """Nothing when Jira is not used."""
    if not env.get("JIRA_URL"):
        return None
    names = ("JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT")
    return Jira(*(_require(env, name) for name in names))


def _jira_source(
    env: dict[str, str | None], repo: str, agent_name: str, jira: Jira, is_known: Callable[[str], bool]
) -> JiraSource:
    token = installation_token(env, repo, permissions=READ_PERMISSIONS)

    def writer() -> Repository:
        return _repository(env, repo, installation_token(env, repo, permissions=COMMENT_PERMISSIONS), None)

    return JiraSource(jira, _repository(env, repo, token, None), agent_name, writer, is_known)


def _github_source(env: dict[str, str | None], repo: str, agent_name: str) -> GitHubSource:
    # A token lasts one hour, so each read asks for its own.
    token = installation_token(env, repo, permissions=READ_ISSUES_PERMISSIONS)

    def comments() -> Repository:
        return _repository(env, repo, installation_token(env, repo, permissions=COMMENT_PERMISSIONS), None)

    return GitHubSource(_repository(env, repo, token, None), agent_name, comments)


def work(env: dict[str, str | None], parallel: int) -> None:
    database_url = _database_url(env)
    redis_url = _require(env, "PLATFORM_REDIS_URL")
    stop = threading.Event()

    def ask_to_stop(*_: object) -> None:
        if stop.is_set():
            # The second time, the person does not want to wait. The steps that ended are saved.
            say("Stopped without waiting. Another worker continues in about a minute.")
            os._exit(1)
        say("Stopping after the current steps. Press Ctrl+C again to stop now.")
        stop.set()

    signal.signal(signal.SIGINT, ask_to_stop)
    signal.signal(signal.SIGTERM, ask_to_stop)

    @contextmanager
    def open_claim(event: RequestEvent) -> Iterator[Claim | None]:
        with (
            open_locks(redis_url) as locks,
            open_requests(database_url) as requests,
            claim(locks, requests, event.request_id, event.task_key, _new_run_id(event)) as current,
        ):
            if current is None:
                # Here nobody else is working on the issue, so what the run left there is final.
                _tell_cancelled_request(env, event)
            yield current

    def execute(event: RequestEvent, current: Claim) -> End:
        def before_step() -> None:
            if stop.is_set():
                raise StopRequested
            # Without the lock, the rest of the run would be paid for nothing.
            current.check()

        return _run_request(env, event, current, before_step)

    def check_pause() -> None:
        with open_pauses(database_url) as pauses:
            pauses.check()

    servers = env.get("PLATFORM_KAFKA_SERVERS") or DEFAULT_SERVERS
    failed_tasks = TaskQueue(servers, FAILED_TASKS)

    def give_up(event: RequestEvent, current: Claim | None, error: AgentError) -> None:
        value, key = event.to_json().encode(), event.task_key.encode()
        if current is None:
            # Nothing else remembers this one, so an error here must reach the worker.
            failed_tasks.publish_failed(value, key, str(error))
            return
        check_pause()
        _try_to_comment_giving_up(env, event, current, error)
        try:
            run_id, attempts = current.attempt.run_id, current.attempt.number
            failed_tasks.publish_failed(value, key, str(error), run_id=run_id, attempts=attempts)
        except ServiceError as problem:
            # `platform-agent failed` still shows it, because Postgres has the record.
            warn(f"{problem}")

    def reject(message: Message, reason: str) -> None:
        failed_tasks.publish_failed(message.value(), message.key(), reason)

    def run_event(event: RequestEvent) -> bool:
        return run_until_it_ends(event, open_claim, execute, give_up, stop, check_pause)

    # Now, because in a repository the files can change after this process read them.
    code = code_version()
    say(f"This is the worker {worker_name()}, with the {_describe_commit(code.commit, code.has_changes)}.")
    say(f"Waiting for tasks, up to {parallel} at the same time.")
    Worker(run_event, reject, stop, parallel=parallel, servers=servers).work()
    say("Stopped.")


def _run_request(
    env: dict[str, str | None], event: RequestEvent, current: Claim, before_step: Callable[[], None]
) -> End:
    """Start the run of a request, or continue it from where the attempt before stopped."""
    run_id = current.attempt.run_id
    database_url = _database_url(env)
    with (
        open_checkpoints(database_url) as checkpoints,
        open_model_calls(database_url) as calls,
        open_conversations(database_url) as events,
        open_history(database_url) as history,
        open_answers(database_url) as answers,
        open_cancellations(database_url) as cancellations,
        open_pauses(database_url) as pauses,
    ):
        repo, number = _issue(event)
        saved = find_saved_state(checkpoints, run_id)
        flow = flow_of(saved.get("flow")) if saved else _flow(event.agent)
        state: RunState = saved or {
            "version": STATE_VERSION,
            "run_id": run_id,
            "repo": repo,
            "agent": event.agent,
            "number": number,
            "dry_run": False,
            # Without a plan, the label is the approval. A person always reviews the pull request.
            "plan_first": flow.plan_first,
            "flow": flow.saved(),
        }
        if state.get("version") != STATE_VERSION:
            raise Refused(f"run {run_id} is from another version, which cannot be continued")
        budget, before_write = _with_checks(cancellations, pauses, calls, run_id, current.check)

        def check_step() -> None:
            before_step()
            pauses.check()

        steps = _steps(env, state, budget, events, history, answers, before_write, check_step)
        history.start_run(run_id, repo, number, event.agent, dry_run=False)
        steps.on_start = lambda: _try_to_comment_start(env, repo, number, event.agent, run_id, before_write)
        if saved and next_step(steps, checkpoints, run_id) is None:
            # The worker stopped after the last step, and before it could record the end.
            return "finished"
        try:
            _record_configuration(steps, run_id, plan_first=state["plan_first"])
            run_graph(steps, checkpoints, run_id, None if saved else state)
        except Paused:
            raise
        except AgentError as error:
            _record_error(steps, checkpoints, run_id, error)
            raise
        return "waiting for a person" if next_step(steps, checkpoints, run_id) else "finished"


def _try_to_comment_start(
    env: dict[str, str | None],
    repo: str,
    number: int,
    agent: str,
    run_id: str,
    before_write: Callable[[], None],
) -> None:
    text = started_comment(run_id=run_id, agent=agent)
    try:
        token = installation_token(env, repo, permissions=COMMENT_PERMISSIONS)
        _repository(env, repo, token, before_write, run_id=run_id, agent=agent).comment(number, text)
    except Paused:
        raise
    except AgentError as problem:
        # The work is worth more than its announcement.
        warn(f"the start was not commented on the issue: {problem}")


def _try_to_comment_giving_up(
    env: dict[str, str | None], event: RequestEvent, current: Claim, error: AgentError
) -> None:
    """The source only publishes issues that the owner approved, so a comment is welcome there."""
    run_id = current.attempt.run_id
    database_url = _database_url(env)
    try:
        repo, number = _issue(event)
        with open_checkpoints(database_url) as checkpoints, open_model_calls(database_url) as calls:
            is_saved = find_saved_state(checkpoints, run_id) is not None
            step = (next_step(None, checkpoints, run_id) or "publish") if is_saved else "read"
            budget = RunBudget(calls, run_id)
        # A worker that disappeared used an attempt too, and the check of the next one is not an attempt.
        attempts = min(current.attempt.tries, MAX_TASK_ATTEMPTS)
        text = failure_comment(
            error, run_id=run_id, step=step, calls=budget.calls, cost=budget.cost, attempts=attempts
        )
        token = installation_token(env, repo, permissions=COMMENT_PERMISSIONS)
        repository = _repository(env, repo, token, current.check, run_id=run_id, agent=event.agent)
        with log.context(step=step):
            repository.comment(number, text)
    except AgentError as problem:
        warn(f"the reason was not commented on the issue: {problem}")


def print_status(env: dict[str, str | None], *, show_all: bool, state: str | None = None) -> None:
    database_url = _database_url(env)
    redis_url = env.get("PLATFORM_REDIS_URL")
    with (
        open_requests(database_url) as requests,
        # Create the tables of the costs and of the steps, when nothing ran yet.
        open_model_calls(database_url),
        open_history(database_url),
        open_locks(redis_url) if redis_url else nullcontext() as locks,
    ):

        def find_held(keys: Collection[str]) -> Collection[str]:
            return {key for key in keys if locks.is_held(key)}

        tasks = read_tasks(requests.connection, find_held if locks else None)
    with open_pauses(database_url) as pauses:
        found = pauses.find()
    if found:
        print(f"All the agents are PAUSED {_describe_pause(found)}. To go on: platform-agent unpause\n")
    print(describe_tasks(tasks, lambda event: _printable(_describe(event)), show_all=show_all, state=state))


def print_failed(env: dict[str, str | None], *, last: int | None = None) -> None:
    with open_requests(_database_url(env)) as requests:
        failures = requests.failed()
    shown = failures if last is None else failures[-last:]
    for failure in shown:
        print(_describe_failure(failure))
    if len(shown) < len(failures):
        print(f"{len(failures)} failed tasks (showing {len(shown)}).")
    else:
        print(f"{len(failures)} failed tasks." if failures else "No task failed.")


def _describe_failure(failure: Failure) -> str:
    return (
        f"{failure.run_id}  {failure.at.astimezone():%Y-%m-%d %H:%M}, attempts: {failure.attempts}\n"
        f"  {_printable(_describe(failure.event))}\n"
        f"  Reason: {_printable(failure.reason)}\n"
    )


def send_back(env: dict[str, str | None], run_id: str) -> None:
    queue = TaskQueue(env.get("PLATFORM_KAFKA_SERVERS") or DEFAULT_SERVERS)
    with open_requests(_database_url(env)) as requests:
        requests.send_back(run_id)
        try:
            # Also what the source could not publish before.
            while requests.publish_next(queue.publish):
                pass
        except ServiceError as error:
            print(f"Warning: {error}")
            print(f"Run {run_id} is recorded, and `platform-agent source` will put it in the queue.")
            return
    print(f"Run {run_id} is in the queue again. A worker continues it from where it stopped.")


def cancel(env: dict[str, str | None], run_id: str) -> None:
    database_url = _database_url(env)
    with (
        open_checkpoints(database_url) as checkpoints,
        open_cancellations(database_url) as cancellations,
    ):
        state = find_saved_state(checkpoints, run_id)
        event = cancellations.requests.find(run_id)
        if state is None and event is None:
            raise AgentError(f"there is no run {run_id}")
        if before := cancellations.find(run_id):
            when = f"{before.at.astimezone():%Y-%m-%d %H:%M}"
            print(f"Run {run_id} was already cancelled by {_printable(before.by)} on {when}.")
        else:
            # The record of the request says it, and only a run that a person started has none.
            has_ended = event is None and next_step(None, checkpoints, run_id) is None
            ended = "finished" if has_ended else cancellations.add(run_id, _user())
            if ended:
                print(f"Run {run_id} already ended, as '{ended}'. Nothing changed.")
                return
            print(f"Run {run_id} is cancelled. It will not run again.")
    if event and not env.get("PLATFORM_REDIS_URL"):
        # Without the lock, a worker could still be paying for a call that the comment would not count.
        print("The worker comments on the issue when it stops, or when it takes the task from the queue.")
        return
    repo, number = _issue(event) if event else (state["repo"], state["number"])
    try:
        with _lock(env, {"repo": repo, "number": number, "dry_run": False}) as check_lock:
            _tell_cancelled(env, run_id, repo, number, check_lock, is_approved=event is not None)
    except TaskBusy:
        print("If it is running now, it stops before its next call to the model or its next write,")
        print("and then comments on the issue.")


def pause(env: dict[str, str | None]) -> None:
    with open_pauses(_database_url(env)) as pauses:
        is_new = pauses.start(_user())
        found = pauses.find()
    if found and not is_new:
        print(f"The agents were already paused {_describe_pause(found)}.")
        return
    print("All the agents are paused. No run starts, and the ones that work stop before their next step,")
    print("call to the model or write to GitHub. To go on: platform-agent unpause")


def unpause(env: dict[str, str | None]) -> None:
    with open_pauses(_database_url(env)) as pauses:
        ended = pauses.end(_user())
    print("The agents go on in a few seconds, from where they stopped." if ended else "They were not paused.")


def _describe_pause(found: Pause) -> str:
    return _printable(str(found))


def _user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError, ImportError):
        # A container can have a user without a name.
        return "unknown"


def _tell_cancelled_request(env: dict[str, str | None], event: RequestEvent) -> None:
    with open_cancellations(_database_url(env)) as cancellations:
        run_id = cancellations.not_told(event.request_id)
    if run_id:
        _tell_cancelled(env, run_id, *_issue(event), None, is_approved=True)


def _tell_cancelled(
    env: dict[str, str | None],
    run_id: str,
    repo: str,
    number: int,
    check_lock: Callable[[], None] | None,
    *,
    is_approved: bool,
) -> None:
    """Comment on the issue once, when the run stopped. Call it while no other run has the issue."""
    database_url = _database_url(env)
    try:
        with (
            open_checkpoints(database_url) as checkpoints,
            open_model_calls(database_url) as calls,
            open_cancellations(database_url) as cancellations,
        ):
            state = find_saved_state(checkpoints, run_id)
            # The source checked who wrote the issue, and a run that a person started does it in a step.
            if cancellations.find(run_id).told or not (is_approved or "issue" in state):
                return
            if state and state["dry_run"]:
                return
            step = next_step(None, checkpoints, run_id) if state else "read"
            event = cancellations.requests.find(run_id)
            agent = event.agent if event else state["agent"]
            budget = RunBudget(calls, run_id)
            token = installation_token(env, repo, permissions=EXPLAIN_PERMISSIONS)
            repository = _repository(env, repo, token, check_lock, run_id=run_id, agent=agent)
            left = what_is_left(repository, state, run_id, step)
            text = cancelled_comment(run_id=run_id, calls=budget.calls, cost=budget.cost, left=left)
            with log.context(step=step or "publish"):
                repository.comment(number, text)
            cancellations.mark_told(run_id)
        say(f"It was commented on issue #{number}.")
    except AgentError as problem:
        warn(f"the cancellation was not commented on the issue: {problem}. To try again, cancel it again")


def _new_run_id(event: RequestEvent) -> str:
    return new_run_id(_issue(event)[1])


def _issue(event: RequestEvent) -> tuple[str, int]:
    """The repository and the number of the issue. GitHub is the only source with a worker for now."""
    try:
        source, repo, number = json.loads(event.task_key)
        if source == SOURCE and task_key(repo, int(number)) == event.task_key:
            return repo, int(number)
    except (ValueError, TypeError, AttributeError):
        pass
    raise AgentError("its task is not an issue of GitHub")


def _describe(event: RequestEvent) -> str:
    title = event.text.partition("\n")[0].removeprefix("# ")
    try:
        task = " ".join(json.loads(event.task_key))
    except (ValueError, TypeError):
        # One strange record must not hide the others.
        task = event.task_key
    return f"{task} for '{event.agent}': {title}"


def _seconds(value: str) -> int:
    if not value.isdecimal() or int(value) < 10:
        raise argparse.ArgumentTypeError("must be a number of seconds, at least 10")
    return int(value)


def print_conversation(
    env: dict[str, str | None], run_id: str, *, short: bool = False, step: str | None = None
) -> None:
    with open_conversations(_database_url(env)) as conversations:
        events = conversations.events(run_id)
    if not events:
        raise AgentError(f"there is no conversation of run {run_id}")
    shown = [event for event in events if step is None or event.step == step]
    if not shown:
        # In the order in which the run reached them.
        steps = ", ".join(_printable(name) for name in dict.fromkeys(event.step for event in events))
        raise AgentError(f"the step {step!r} has no messages in the run {run_id}. These have: {steps}")
    calls: dict[tuple[str, str, str], str] = {}
    # All of them, so that each one keeps its number.
    for number, event in enumerate(events, 1):
        if step is not None and event.step != step:
            continue
        tool = ""
        if event.kind in ("tool_call", "tool_result"):
            tool = _tool_details(event)
            call_id = event.content.get("id")
            if isinstance(call_id, str):
                key = (event.step, event.agent, call_id)
                if event.kind == "tool_call":
                    calls[key] = tool
                else:
                    tool = calls.get(key, tool)
        print(_headline(number, event, tool))
        if not short:
            print(f"{json.dumps(event.content, indent=2, ensure_ascii=False)}\n")
    if calls := [event for event in shown if event.tokens]:
        print(_describe_tokens(calls))


def _last_count(value: str) -> int:
    if not value.isdecimal():
        raise argparse.ArgumentTypeError("must be a positive integer")
    # PostgreSQL's largest LIMIT is enough to show the entire write history.
    max_limit = 2**63 - 1
    count = 0
    for digit in value:
        count = count * 10 + int(digit)
        if count >= max_limit:
            return max_limit
    if count == 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return count


def print_writes(env: dict[str, str | None], repo: str, of: str | None, *, last: int | None = None) -> None:
    with open_writes(_database_url(env)) as store:
        if of is None:
            writes = store.last(WRITES_SHOWN if last is None else last)
        elif of.removeprefix("#").isdecimal():
            # The id of a run always has more than its number.
            writes = store.of_pull_request(repo, int(of.removeprefix("#")))
        else:
            writes = store.of_run(of)
    if not writes:
        raise AgentError(f"there is no record of a write of {of}" if of else "nothing was written yet")
    for line in describe_writes(writes).splitlines():
        print(_printable(line))


def print_versions(env: dict[str, str | None], of: str | None) -> None:
    """The definitions in this checkout, the versions that a run used, or all that one version says."""
    if of is None:
        for path in sorted(DEFINITIONS_DIR.glob("*.yaml")):
            agent = load_named_agent(DEFINITIONS_DIR, path.stem)
            print(_printable(f"{agent.version}  {path.stem}: {agent.description}"))
        return
    database_url = _database_url(env)
    with (
        open_model_calls(database_url) as calls,
        open_history(database_url) as history,
        open_run_attempts(database_url) as attempts,
    ):
        if "-" in of:
            # Only the id of a run has it.
            uses, records = calls.uses(of), attempts.of_run(of)
            if not uses and not records:
                raise AgentError(f"there is no attempt and no call to the model in the run {of}")
            for line in _describe_attempts(records, uses):
                print(line)
            for hash_ in history.configurations_of(of):
                print(f"{hash_}  the whole configuration")
            return
        found = calls.version(of)
        whole = None if found else history.configuration(of)
    if whole is not None:
        print(f"Configuration {of}\n")
        print(json.dumps(whole, indent=2))
        return
    if found is None:
        raise AgentError(f"no run used the version {of}")
    content = {**found.content}
    prompt = content.pop("prompt")
    print(f"Version {found.version}, first used at {found.first_used_at.astimezone():%Y-%m-%d %H:%M}\n")
    print(json.dumps(content, indent=2, ensure_ascii=False))
    print()
    for line in prompt.splitlines():
        print(_printable(line))


def _describe_attempts(attempts: list[RunAttempt], uses: list[AgentUse]) -> Iterator[str]:
    """Each attempt with its agents. First the calls that did not say their attempt."""
    if unknown := [use for use in uses if use.attempt_id is None]:
        yield "Before the attempts were recorded, so the worker and the commit are unknown:"
        yield from map(_describe_use, unknown)
    for attempt in attempts:
        # Nobody knows whether the last one still works: the lock says it, and `status` reads it.
        end = "without an end yet" if attempt.state == "running" else attempt.state
        reason = f": {attempt.reason}" if attempt.reason else ""
        yield _printable(
            f"Attempt {attempt.number}, {attempt.started_at.astimezone():%Y-%m-%d %H:%M:%S}, "
            f"{attempt.kind} {attempt.worker}, {_describe_commit(attempt.commit, attempt.has_changes)}, "
            f"{end}{reason}"
        )
        yield from (_describe_use(use) for use in uses if use.attempt_id == attempt.id)


def _describe_use(use: AgentUse) -> str:
    platform = f"platform {use.platform}" if use.platform else "unknown platform"
    return (
        f"  {use.version or 'unknown':<12}  {_printable(use.agent)}, {platform}, "
        f"{_printable(use.model)}: {use.calls} calls, US$ {use.cost:.4f}"
    )


def _describe_commit(commit: str | None, has_changes: bool) -> str:
    if commit is None:
        return "commit unknown"
    return f"commit {commit[:12]}{' with changes that are not in it' if has_changes else ''}"


def serve_ui(env: dict[str, str | None], port: int, *, in_container: bool = False) -> None:
    """The local pages and their API (ADR 0007). They change little, and an agent only by pull request."""
    database_url = _database_url(env)
    redis_url = env.get("PLATFORM_REDIS_URL")
    # Creates the tables that are missing, because the connections of the API cannot.
    with (
        open_history(database_url),
        open_model_calls(database_url),
        open_cancellations(database_url),
        open_answers(database_url),
        open_writes(database_url),
        open_conversations(database_url),
        open_checkpoints(database_url),
        open_pauses(database_url),
        open_run_attempts(database_url),
    ):
        pass

    def find_held(task_keys: Collection[str]) -> Collection[str] | None:
        if not redis_url:
            return None
        try:
            with open_locks(redis_url) as locks:
                return {key for key in task_keys if locks.is_held(key)}
        except ServiceError as error:
            # The records are still worth showing.
            warn(f"nobody knows which runs stopped: {error}")
            return None

    queue = None

    def publish_waiting(answers: Answers) -> None:
        nonlocal queue
        # Only now, because the pages also work without Kafka.
        queue = queue or TaskQueue(env.get("PLATFORM_KAFKA_SERVERS") or DEFAULT_SERVERS)
        while answers.requests.publish_next(queue.publish):
            pass

    def save_answer(run_id: str, code: str, *, approved: bool, text: str) -> Answer:
        with open_runs(database_url, find_held) as runs, open_answers(database_url) as answers:
            return answer_plan(
                runs,
                answers,
                publish_waiting,
                run_id,
                code,
                approved=approved,
                text=text,
                by=env.get("PLATFORM_USER") or _user(),
                place=f"{api.HOST}:{port}",
            )

    def continue_stopped(run_id: str, stop: str) -> Continued:
        with open_runs(database_url, find_held) as runs, open_answers(database_url) as answers:
            return continue_from_page(runs, answers, publish_waiting, run_id, stop)

    def set_pause(is_paused: bool) -> Pause | None:
        by = env.get("PLATFORM_USER") or _user()
        with open_pauses(database_url) as pauses:
            (pauses.start if is_paused else pauses.end)(by)
            return pauses.find()

    secrets = _secrets(env)
    has_pages = (api.PAGES / "index.html").is_file()
    if not has_pages:
        warn("the pages are not built, so only the API answers. agents/README.md says how to build them")
    app = api.create_app(
        lambda: open_runs(database_url, find_held),
        lambda text: hide_secrets(text, secrets),
        port,
        api.PAGES if has_pages else None,
        save_answer,
        continue_stopped,
        DEFINITIONS_DIR,
        set_pause,
        _Editor(env, secrets),
    )
    api.serve(app, port, "0.0.0.0" if in_container else api.HOST)  # noqa: S104 - only when it is asked


class _Editor:
    """Changes the agents of the platform on GitHub, with a token that can only do that."""

    def __init__(self, env: dict[str, str | None], secrets: Collection[str]) -> None:
        self.env = env
        self.secrets = secrets
        # Two tabs can send the same change at once.
        self.lock = threading.Lock()

    def read(self, name: str) -> AgentForm | None:
        return read_form(self._repository(READ_FILES_PERMISSIONS), name)

    def check(self, form: AgentForm) -> AgentChange:
        return check_change(self._repository(READ_FILES_PERMISSIONS), form, self._clean)

    def open(self, form: AgentForm) -> OpenedPullRequest:
        with self.lock, log.context(step="ui"):
            return open_pull_request(self._repository(EDIT_PERMISSIONS), form, self._clean)

    def _clean(self, text: str) -> str:
        return hide_secrets(text, self.secrets)

    def _repository(self, permissions: dict[str, str]) -> Repository:
        token = installation_token(self.env, DEFAULT_REPO, permissions=permissions)
        return _repository(self.env, DEFAULT_REPO, token, None)


def _port(value: str) -> int:
    if not value.isdecimal() or not 1024 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("must be a number from 1024 to 65535")
    return int(value)


def _describe_tokens(calls: list[Event]) -> str:
    """The sum of a run. The calls from before the numbers were recorded are only in the total."""
    text = f"{len(calls)} calls to the model, with {sum(call.tokens for call in calls):,} tokens."
    known = [call for call in calls if call.input_tokens and call.cached_tokens is not None]
    if known:
        sent = sum(call.input_tokens for call in known)
        cached = sum(call.cached_tokens for call in known)
        text += f" From the cache: {cached:,} of {sent:,} input tokens ({cached / sent:.0%})."
    return text


def _tool_details(event: Event) -> str:
    name = event.content.get("name")
    if not isinstance(name, str) or not name:
        return ""
    args = event.content.get("args") if event.kind == "tool_call" else None
    path = args.get("path") if isinstance(args, dict) else None
    return f"{name} {path}" if isinstance(path, str) and path else name


def _headline(number: int, event: Event, tool: str) -> str:
    who = f"{event.step}, {event.agent}" if event.agent else event.step
    spent = f", {event.used}" if event.tokens else ""
    spent += f", US$ {event.cost:.4f}" if event.cost is not None else ""
    details = f": {tool}" if tool else ""
    when = event.created_at.astimezone()
    return _printable(f"#{number} {when:%Y-%m-%d %H:%M:%S} {event.kind} ({who}{spent}){details}")


def _printable(text: str) -> str:
    """In one line, and without characters that could change the terminal."""
    return "".join(char if char.isprintable() and char != "\\" else repr(char)[1:-1] for char in text)


def clean(env: dict[str, str | None]) -> None:
    days = env.get("PLATFORM_CONVERSATION_DAYS") or DEFAULT_CONVERSATION_DAYS
    if not re.fullmatch(r"[1-9]\d{0,4}", days):
        raise AgentError(f"PLATFORM_CONVERSATION_DAYS must be a number of days from 1 to 99999, not {days!r}")
    with open_conversations(_database_url(env)) as conversations:
        deleted = conversations.delete_older(int(days))
    print(f"Deleted the conversations of {deleted} runs without activity in the last {days} days.")


def _run_and_explain(
    env: dict[str, str | None],
    steps: Steps,
    checkpoints: BaseCheckpointSaver,
    run_id: str,
    state: RunState | None = None,
) -> End:
    try:
        started = state or saved_state(checkpoints, run_id)
        _record_configuration(steps, run_id, plan_first=started["plan_first"])
        run_graph(steps, checkpoints, run_id, state)
        # It can arrive after the last check of the run. A pause can too, and then nothing is left to stop.
        with suppress(Paused):
            steps.budget.check_cancelled()
        # A run that ended without an error and has a next step waits for a person.
        if next_step(steps, checkpoints, run_id):
            say(f"Waiting for your answer on the issue. After it: platform-agent continue {run_id}")
            return "waiting for a person"
        steps.history.history.finish_run(run_id)
        return "finished"
    except Refused as error:
        _record_error(steps, checkpoints, run_id, error)
        # The owner did not approve this issue, or took the approval back. Nothing is written there.
        raise
    except Cancelled as error:
        _record_error(steps, checkpoints, run_id, error)
        saved = saved_state(checkpoints, run_id)
        _tell_cancelled(env, run_id, saved["repo"], saved["number"], None, is_approved=False)
        raise
    except Paused:
        say("Paused. The steps that ended are saved.")
        raise
    except TaskLost as error:
        _record_error(steps, checkpoints, run_id, error)
        # Another run may be working on the issue, and it is the one that writes there.
        raise
    except AgentError as error:
        _record_error(steps, checkpoints, run_id, error)
        _try_to_comment_failure(env, steps, checkpoints, run_id, error)
        raise


def _record_configuration(steps: Steps, run_id: str, *, plan_first: bool) -> None:
    """Now and not at the end, so that a run that failed has it too."""
    used = {"coder": steps.agent, "reviewer": steps.reviewer}
    if plan_first:
        used["planner"] = steps.planner
    content = configuration(steps.flow, used)
    steps.history.history.save_configuration(run_id, hash_of(content), content)


def _record_error(steps: Steps, checkpoints: BaseCheckpointSaver, run_id: str, error: AgentError) -> None:
    try:
        steps.recorder.error(error, step=next_step(steps, checkpoints, run_id) or "publish")
    except AgentError as problem:
        # The run already stopped, and its own error is the one to show.
        warn(f"the error is not in the conversation: {problem}")


def _try_to_comment_failure(
    env: dict[str, str | None],
    steps: Steps,
    checkpoints: BaseCheckpointSaver,
    run_id: str,
    error: AgentError,
) -> None:
    try:
        _comment_failure(env, steps, checkpoints, run_id, error)
    except AgentError as problem:
        warn(f"the reason was not commented on the issue: {problem}")


def _comment_failure(
    env: dict[str, str | None],
    steps: Steps,
    checkpoints: BaseCheckpointSaver,
    run_id: str,
    error: AgentError,
) -> None:
    state = saved_state(checkpoints, run_id)
    # Before the first step ends, nobody checked who wrote the issue.
    if state["dry_run"] or "issue" not in state:
        return
    step = next_step(steps, checkpoints, run_id) or "publish"
    text = failure_comment(error, run_id=run_id, step=step, calls=steps.budget.calls, cost=steps.budget.cost)
    # The token of the run cannot write to issues, and this one can do nothing else.
    token = installation_token(env, state["repo"], permissions=COMMENT_PERMISSIONS)
    steps.recorder.hide(token)
    repository = _repository(
        env, state["repo"], token, steps.repository.before_write, run_id=run_id, agent=state["agent"]
    )
    with log.context(step=step):
        repository.comment(state["number"], text)
    say(f"The reason was commented on issue #{state['number']}.")


def _flow(agent_name: str | None, plan_first: bool | None = None) -> Flow:
    """The options for a new run. A person can choose the agent and the plan for only one run."""
    flow = load_flow(FLOW_FILE)
    flow = replace(
        flow,
        coder=agent_name or flow.coder,
        plan_first=flow.plan_first if plan_first is None else plan_first,
    )
    # A name that is wrong must stop here, and not in the middle of a run.
    for name in (flow.coder, flow.reviewer, flow.planner):
        load_named_agent(DEFINITIONS_DIR, name)
    return flow


def _steps(
    env: dict[str, str | None],
    state: RunState,
    budget: RunBudget,
    events: EventStore,
    history: History,
    answers: Answers,
    before_write: Callable[[], None] | None = None,
    before_step: Callable[[], None] | None = None,
) -> Steps:
    """What a run needs and is never saved, so it is created again to continue."""
    # The ones of when it started, because the file can be another one now.
    flow = flow_of(state.get("flow"))
    agent = load_named_agent(DEFINITIONS_DIR, state["agent"])
    reviewer = load_named_agent(DEFINITIONS_DIR, flow.reviewer)
    planner = load_named_agent(DEFINITIONS_DIR, flow.planner)
    # All of them now, so that a key that is missing stops the run before it pays for anything.
    used = (agent, reviewer, planner) if state["plan_first"] else (agent, reviewer)
    gateway = Gateway(_base_url(env), {one.name: find_key(env, one.name) for one in used})
    repo = state["repo"]
    secrets = (*all_keys(env), _database_url(env))
    recorder = Recorder(events, state["run_id"], repo, secrets)
    comments = None
    if state["plan_first"] and not state["dry_run"]:
        # Now, because an App without this permission must stop the run before it pays for the plan.
        token = recorder.hide(installation_token(env, repo, permissions=COMMENT_PERMISSIONS))
        comments = _repository(env, repo, token, before_write, run_id=state["run_id"], agent=planner.name)

    def open_reader(name: str) -> Repository:
        token = recorder.hide(installation_token(env, repo, permissions=READ_FILES_PERMISSIONS))
        return _repository(env, repo, token, None, key_of=name)

    return Steps(
        _repository(
            env,
            repo,
            recorder.hide(installation_token(env, repo)),
            before_write,
            run_id=state["run_id"],
            agent=agent.name,
        ),
        agent,
        gateway,
        budget,
        recorder,
        RunHistory(history, state["run_id"], recorder.clean),
        reviewer=reviewer,
        planner=planner,
        comments=comments,
        before_step=before_step,
        app_login=lambda: app_login(env, repo),
        open_reader=open_reader,
        find_answer=answers.find,
        flow=flow,
    )


def _repository(
    env: dict[str, str | None],
    repo: str,
    token: str,
    before_write: Callable[[], None] | None,
    *,
    run_id: str = "",
    agent: str = "",
    key_of: str = PLATFORM,
) -> Repository:
    """`run_id` and `agent` are in the record of each write. The source has none.

    `key_of` says whose key goes to the gateway. The one of an agent can only read.
    """
    client = McpClient(_base_url(env), "github", find_key(env, key_of), token)
    record = WriteRecorder(
        lambda: open_writes(_database_url(env)),
        repo,
        run_id=run_id,
        agent=agent,
        secrets=(token, *all_keys(env)),
    )
    return Repository(client, repo, before_write, record=record)


def _base_url(env: dict[str, str | None]) -> str:
    return (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _database_url(env: dict[str, str | None]) -> str:
    url = _require(env, "PLATFORM_DATABASE_URL")
    # In a container the database has another address, and the same user and password.
    if address := env.get("PLATFORM_DATABASE_ADDRESS"):
        parts = urlsplit(url)
        user, at, _ = parts.netloc.rpartition("@")
        url = parts._replace(netloc=f"{user}{at}{address}").geturl()
    return url


def _require(env: dict[str, str | None], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SystemExit(f"{name} is not set. Add it to agents/.env")
    return value
