"""The commands that only show something: the tasks, the conversations, the writes and the versions."""

import json
from collections.abc import Collection, Iterator
from contextlib import nullcontext
from pathlib import Path

import yaml

from .arguments import WRITES_SHOWN
from .attempts import Failure, open_requests
from .conversation import Event, open_conversations
from .definitions import load_named_agent
from .errors import AgentError
from .events import RequestEvent
from .github import SOURCE, task_key
from .history import open_history
from .locks import open_locks
from .pauses import Pause, open_pauses
from .pipeline import Pipeline, load_pipeline
from .run_attempts import RunAttempt, open_run_attempts
from .settings import database_url_of
from .spending import AgentUse, open_model_calls
from .status import describe_tasks, read_tasks
from .writes import describe_writes, open_writes


def print_status(env: dict[str, str | None], *, show_all: bool, state: str | None = None) -> None:
    database_url = database_url_of(env)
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
        print(f"All the agents are PAUSED {describe_pause(found)}. To go on: platform-agent unpause\n")
    print(
        describe_tasks(
            tasks, lambda event: printable(describe_request(event)), show_all=show_all, state=state
        )
    )


def print_failed(env: dict[str, str | None], *, last: int | None = None) -> None:
    with open_requests(database_url_of(env)) as requests:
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
        f"  {printable(describe_request(failure.event))}\n"
        f"  Reason: {printable(failure.reason)}\n"
    )


def print_conversation(
    env: dict[str, str | None], run_id: str, *, short: bool = False, step: str | None = None
) -> None:
    with open_conversations(database_url_of(env)) as conversations:
        events = conversations.events(run_id)
    if not events:
        raise AgentError(f"there is no conversation of run {run_id}")
    shown = [event for event in events if step is None or event.step == step]
    if not shown:
        # In the order in which the run reached them.
        steps = ", ".join(printable(name) for name in dict.fromkeys(event.step for event in events))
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


def print_writes(env: dict[str, str | None], repo: str, of: str | None, *, last: int | None = None) -> None:
    with open_writes(database_url_of(env)) as store:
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
        print(printable(line))


def print_versions(env: dict[str, str | None], definitions: Path, pipelines: Path, of: str | None) -> None:
    """The ones in the folders, the versions that a run used, or all that one version says."""
    if of is None:
        for path in sorted(definitions.glob("*.yaml")):
            agent = load_named_agent(definitions, path.stem)
            print(printable(f"{agent.version}  {path.stem}: {agent.description}"))
        for path in sorted(pipelines.glob("*.yaml")):
            pipeline = load_pipeline(pipelines, path.stem)
            print(printable(f"{pipeline.version}  pipeline {path.stem}: {pipeline.description}"))
        return
    database_url = database_url_of(env)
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
            for line in _describe_attempts(records, uses, history.pipeline_of_run(of)):
                print(line)
            for hash_ in history.configurations_of(of):
                print(f"{hash_}  the whole configuration")
            return
        found = calls.version(of)
        used = None if found else history.pipeline(of)
        whole = None if found or used else history.configuration(of)
    if used is not None:
        pipeline, first_used_at = used
        print(f"Pipeline {of}, first used at {first_used_at.astimezone():%Y-%m-%d %H:%M}\n")
        print(yaml.safe_dump(pipeline.saved(), sort_keys=False, allow_unicode=True), end="")
        return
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
        print(printable(line))


def _describe_attempts(
    attempts: list[RunAttempt], uses: list[AgentUse], pipeline: Pipeline | None
) -> Iterator[str]:
    """Each attempt with its agents. First the calls that did not say their attempt."""
    if unknown := [use for use in uses if use.attempt_id is None]:
        yield "Before the attempts were recorded, so the worker and the commit are unknown:"
        yield from map(_describe_use, unknown)
    steps = f"pipeline {pipeline.name} {pipeline.version}" if pipeline else "pipeline unknown"
    for attempt in attempts:
        # Nobody knows whether the last one still works: the lock says it, and `status` reads it.
        end = "without an end yet" if attempt.state == "running" else attempt.state
        reason = f": {attempt.reason}" if attempt.reason else ""
        yield printable(
            f"Attempt {attempt.number}, {attempt.started_at.astimezone():%Y-%m-%d %H:%M:%S}, "
            f"{attempt.kind} {attempt.worker}, {describe_commit(attempt.commit, attempt.has_changes)}, "
            f"{steps}, {end}{reason}"
        )
        yield from (_describe_use(use) for use in uses if use.attempt_id == attempt.id)


def _describe_use(use: AgentUse) -> str:
    platform = f"platform {use.platform}" if use.platform else "unknown platform"
    return (
        f"  {use.version or 'unknown':<12}  {printable(use.agent)}, {platform}, "
        f"{printable(use.model)}: {use.calls} calls, US$ {use.cost:.4f}"
    )


def describe_commit(commit: str | None, has_changes: bool) -> str:
    if commit is None:
        return "commit unknown"
    return f"commit {commit[:12]}{' with changes that are not in it' if has_changes else ''}"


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
    return printable(f"#{number} {when:%Y-%m-%d %H:%M:%S} {event.kind} ({who}{spent}){details}")


def describe_request(event: RequestEvent) -> str:
    title = event.text.partition("\n")[0].removeprefix("# ")
    try:
        task = " ".join(json.loads(event.task_key))
    except (ValueError, TypeError):
        # One strange record must not hide the others.
        task = event.task_key
    return f"{task} for '{event.agent}': {title}"


def describe_pause(found: Pause) -> str:
    return printable(str(found))


def printable(text: str) -> str:
    """In one line, and without characters that could change the terminal."""
    return "".join(char if char.isprintable() and char != "\\" else repr(char)[1:-1] for char in text)


def issue_of_request(event: RequestEvent) -> tuple[str, int]:
    """The repository and the number of the issue. GitHub is the only source with a worker for now."""
    try:
        source, repo, number = json.loads(event.task_key)
        if source == SOURCE and task_key(repo, int(number)) == event.task_key:
            return repo, int(number)
    except (ValueError, TypeError, AttributeError):
        pass
    raise AgentError("its task is not an issue of GitHub")
