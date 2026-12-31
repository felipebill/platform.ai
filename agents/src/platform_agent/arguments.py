"""The commands of the command line, and their options."""

import argparse
from importlib.metadata import version

from . import api
from .status import _ORDER

DEFAULT_REPO = "felipebill/platform.ai"
# Without a run or a pull request.
WRITES_SHOWN = 20


def read_arguments() -> argparse.Namespace:
    """The command that the person typed. A mistake in it ends the program."""
    parser = argparse.ArgumentParser(prog="platform-agent", description="Coding agent of platform.ai")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('platform-agent')}")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="work on an issue and open a pull request")
    run_parser.add_argument("--issue", type=int, required=True, help="number of the issue")
    run_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    run_parser.add_argument("--agent", help="who writes the change (default: the one of the pipeline)")
    which = run_parser.add_mutually_exclusive_group()
    which.add_argument("--pipeline", metavar="NAME", help="file in pipelines/ (default: as in flow.yaml)")
    which.add_argument(
        "--plan",
        dest="pipeline",
        action="store_const",
        const="with-plan",
        help="wait for the approval of a plan first: the same as --pipeline with-plan",
    )
    which.add_argument(
        "--no-plan",
        dest="pipeline",
        action="store_const",
        const="simple",
        help="the same as --pipeline simple",
    )
    run_parser.add_argument("--dry-run", action="store_true", help="write nothing to GitHub")
    continue_parser = commands.add_parser("continue", help="continue a run that stopped or waits for you")
    continue_parser.add_argument("run", help="id of the run, printed when it started")
    approve_parser = commands.add_parser("approve", help="approve the plan or the change that waits for you")
    approve_parser.add_argument("code", help="code of the plan or change, printed when the run waits")
    approve_parser.add_argument("text", nargs="?", default="", help="a note, which is optional")
    reject_parser = commands.add_parser("reject", help="send a plan or a change back to the agent")
    reject_parser.add_argument("code", help="code of the plan or change, printed when the run waits")
    reject_parser.add_argument("text", help="the reason, between quotes")
    source_parser = commands.add_parser("source", help="put the approved issues in the queue of the workers")
    source_parser.add_argument("--repo", default=DEFAULT_REPO, help="default: %(default)s")
    source_parser.add_argument("--agent", help="who writes the change (default: the one of the pipeline)")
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
    graph_parser = commands.add_parser("graph", help="print a pipeline as Mermaid, with our own steps")
    graph_parser.add_argument("--pipeline", metavar="NAME", help="default: as in flow.yaml")
    args = parser.parse_args()
    if args.command == "writes" and args.last is not None and args.of is not None:
        writes_parser.error("--last cannot be used with a run ID or pull request number")
    return args


def _seconds(value: str) -> int:
    if not value.isdecimal() or int(value) < 10:
        raise argparse.ArgumentTypeError("must be a number of seconds, at least 10")
    return int(value)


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


def _port(value: str) -> int:
    if not value.isdecimal() or not 1024 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("must be a number from 1024 to 65535")
    return int(value)
