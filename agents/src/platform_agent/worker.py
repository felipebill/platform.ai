"""Take the tasks from Kafka and run each one until it ends (ADR 0005).

Kafka only delivers. The lock and the record in Postgres decide who runs a request and whether
it still has to run, so a message that arrives twice, or in two workers, does no harm.
"""

import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from typing import Any

from confluent_kafka import Consumer, KafkaException, Message, TopicPartition
from pydantic import ValidationError

from .attempts import Claim, End
from .errors import (
    AgentError,
    Cancelled,
    GateStopped,
    Paused,
    Refused,
    RunLimitError,
    ServiceError,
    TemporaryError,
)
from .events import RequestEvent
from .guardrails import MAX_TASK_ATTEMPTS
from .locks import TaskBusy, TaskLost
from .log import context, say, warn
from .pauses import WAIT_SECONDS
from .task_queue import DEFAULT_SERVERS, TASKS

GROUP = "agent.workers"
# How long to wait for another worker to end, and for a service or a new attempt.
BUSY_SECONDS = 5
RETRY_SECONDS = 30
POLL_SECONDS = 0.5


class StopRequested(Exception):  # noqa: N818 - it is not an error
    """The worker has to stop. What the run did is saved, and another worker continues it."""


# Runs a request, or continues it.
Execute = Callable[[RequestEvent, Claim], End]
# Tells people that a request will not be tried again. Without a claim, the request is not valid.
GiveUp = Callable[[RequestEvent, Claim | None, AgentError], None]
OpenClaim = Callable[[RequestEvent], AbstractContextManager[Claim | None]]


def run_until_it_ends(
    event: RequestEvent,
    open_claim: OpenClaim,
    execute: Execute,
    give_up: GiveUp,
    stop: threading.Event,
    check_pause: Callable[[], None] = lambda: None,
) -> bool:
    """Whether the message can be confirmed. If not, Kafka delivers it again.

    `check_pause` raises an error while all the agents are paused.
    """
    with context(request_id=event.request_id, task_key=event.task_key):
        return _run_until_it_ends(event, open_claim, execute, give_up, stop, check_pause)


def _run_until_it_ends(
    event: RequestEvent,
    open_claim: OpenClaim,
    execute: Execute,
    give_up: GiveUp,
    stop: threading.Event,
    check_pause: Callable[[], None],
) -> bool:
    is_waiting = is_paused = False
    while not stop.is_set():
        seconds = RETRY_SECONDS
        try:
            # Before the claim, so that a pause never starts an attempt.
            check_pause()
            if is_paused:
                say("the pause ended")
                is_paused = False
            with open_claim(event) as claim:
                if claim is None:
                    say("already ended, so there is nothing to do")
                    return True
                if _work(event, claim, execute, give_up):
                    return True
        except StopRequested:
            say("stopped. Another worker continues it")
            return False
        except Cancelled as error:
            say(str(error))
            # The next claim gives nothing, and explains it on the issue.
            continue
        except Paused as error:
            # Its lock is free, and the request waits.
            if not is_paused:
                say(f"{error}. Waiting for the end of the pause")
            is_paused = True
            seconds = WAIT_SECONDS
        except TaskBusy:
            # Its worker is alive, or stopped a moment ago and its lock did not end yet.
            if not is_waiting:
                say("another run is working on the same issue. Waiting for it")
            is_waiting = True
            seconds = BUSY_SECONDS
        except TaskLost as error:
            say(str(error))
            seconds = BUSY_SECONDS
        except ServiceError as error:
            # Before the attempt started, or when it could not be recorded.
            say(f"{error}. Trying again in {seconds} seconds")
        except AgentError as error:
            try:
                give_up(event, None, error)
                say(f"ignored: {error}")
                return True
            except ServiceError as problem:
                say(f"{problem}. Trying again in {seconds} seconds")
        stop.wait(seconds)
    return False


def _work(event: RequestEvent, claim: Claim, execute: Execute, give_up: GiveUp) -> bool:
    """One attempt. Returns whether the request ended."""
    record = claim.attempt.record
    with context(run_id=claim.attempt.run_id, attempt=record.number, attempt_id=str(record.id)):
        try:
            return _try(event, claim, execute, give_up)
        except Paused:
            # Also when it was about to give up, which writes on the issue.
            claim.give_back("all the agents were paused")
            raise


def _try(event: RequestEvent, claim: Claim, execute: Execute, give_up: GiveUp) -> bool:
    tries = claim.attempt.tries
    if tries > MAX_TASK_ATTEMPTS:
        # Every worker that tried it disappeared, and this one could be the next.
        _fail(event, claim, give_up, AgentError(f"it did not end in {MAX_TASK_ATTEMPTS} attempts"))
        say("failed, because no worker could finish it", "error")
        return True
    say(f"attempt {tries} of {MAX_TASK_ATTEMPTS}")
    try:
        end = execute(event, claim)
    except StopRequested:
        claim.give_back("the worker was asked to stop")
        raise
    except (TaskLost, Cancelled, Paused):
        raise
    except Refused as error:
        # The same rule would refuse it again.
        claim.end("failed", str(error))
        say(f"refused: {error}")
        return True
    except Exception as error:
        if not isinstance(error, AgentError):
            # A mistake in our code must not stop the other runs of this worker.
            details = traceback.format_exc()
            # Its text can have anything, and the reason is shown to people.
            error = AgentError(f"unexpected {type(error).__name__}. The details are in the log of the worker")
            say(str(error), "error", details=details)
        # All the attempts share the limits and the rounds of the run, so another one would stop in the
        # same place.
        if tries < MAX_TASK_ATTEMPTS and not isinstance(error, (RunLimitError, GateStopped)):
            warn(f"attempt {tries} failed: {error}. Trying again in {RETRY_SECONDS} seconds")
            # It is only for who looks at the run.
            with suppress(ServiceError):
                claim.try_again(RETRY_SECONDS, str(error))
            return False
        _fail(event, claim, give_up, error)
        say(f"failed in attempt {tries}: {error}", "error")
        return True
    claim.end(end)
    say(end)
    return True


def _fail(event: RequestEvent, claim: Claim, give_up: GiveUp, error: AgentError) -> None:
    # Only the current attempt can speak for the request.
    claim.check()
    # Before the record, because a request that ended is never looked at again.
    give_up(event, claim, error)
    claim.end("failed", str(error))


@dataclass
class _Job:
    message: Message
    result: Future[bool]
    # Whether Kafka gave its partition to another worker, which gets the message too.
    is_moved: bool = False


class Worker:
    """Runs up to `parallel` tasks, each one from a different partition."""

    def __init__(
        self,
        run: Callable[[RequestEvent], bool],
        reject: Callable[[Message, str], None],
        stop: threading.Event,
        *,
        parallel: int,
        servers: str = DEFAULT_SERVERS,
        topic: str = TASKS,
        group: str = GROUP,
        settings: dict[str, Any] | None = None,
    ) -> None:
        """`reject` keeps a message that is not a request, with the reason."""
        self.run = run
        self.reject = reject
        self.stop = stop
        self.parallel = parallel
        self.topic = topic
        self.jobs: list[_Job] = []
        self.paused: set[int] = set()
        # Only the thread of `work` may ask the client of Kafka. Others can read this.
        self.partitions: set[int] = set()
        self.consumer = Consumer(
            {
                "bootstrap.servers": servers,
                "broker.address.family": "v4",
                "group.id": group,
                "group.protocol": "consumer",
                # A message is confirmed only when its request ended.
                "enable.auto.commit": False,
                "enable.auto.offset.store": False,
                "auto.offset.reset": "earliest",
                "log_level": 0,
                **(settings or {}),
            }
        )

    def work(self) -> None:
        """Until `stop` is set. Then the current steps end, and nothing new starts."""
        self.consumer.subscribe([self.topic], on_assign=self._changed, on_revoke=self._revoked)
        try:
            with ThreadPoolExecutor(self.parallel) as threads:
                try:
                    self._loop(threads)
                finally:
                    # After an error too. The runs must not go on when nobody answers to Kafka.
                    self.stop.set()
        finally:
            self.consumer.close()

    def _loop(self, threads: ThreadPoolExecutor) -> None:
        said = ""
        while not self.stop.is_set() or self.jobs:
            self._confirm()
            self._pause()
            # Also when nothing can start: Kafka removes a worker that stays silent.
            message = self.consumer.poll(POLL_SECONDS)
            if message is None:
                continue
            if error := message.error():
                if str(error) != said:
                    said = str(error)
                    warn(f"Kafka says: {said}")
                time.sleep(POLL_SECONDS)
            elif not self.stop.is_set():
                self._start(threads, message)

    def _start(self, threads: ThreadPoolExecutor, message: Message) -> None:
        place = f"message {message.offset()} of partition {message.partition()}"
        try:
            event = RequestEvent.from_json(message.value() or b"")
        except ValidationError as error:
            # Its text is not shown, because nobody knows what it is.
            reason = f"{place} is not a request, with {error.error_count()} errors"
            try:
                self.reject(message, reason)
            except TemporaryError as problem:
                warn(f"{problem}. {reason}")
                self._read_again(message)
                return
            say(f"Ignored: {reason}")
            self._commit(message)
            return
        self.jobs.append(_Job(message, threads.submit(self.run, event)))

    def _confirm(self) -> None:
        for job in [job for job in self.jobs if job.result.done()]:
            self.jobs.remove(job)
            if job.result.result() and not job.is_moved:
                self._commit(job.message)

    def _commit(self, message: Message) -> None:
        try:
            self.consumer.commit(message, asynchronous=False)
        except KafkaException as error:
            # It is delivered again, and the record in Postgres says that it ended.
            warn(f"Kafka did not take a confirmation: {error}")

    def _read_again(self, message: Message) -> None:
        """Without this, the confirmation of the next message would skip this one."""
        # The partition may already belong to another worker, which reads it anyway.
        with suppress(KafkaException):
            self.consumer.seek(TopicPartition(self.topic, message.partition(), message.offset()))

    def _pause(self) -> None:
        """A partition waits while it has a task here, and all of them wait when there is no free place."""
        mine = self.partitions = {place.partition for place in self.consumer.assignment()}
        busy = {job.message.partition() for job in self.jobs if not job.is_moved}
        is_full = len(self.jobs) >= self.parallel or self.stop.is_set()
        paused = mine if is_full else mine & busy
        if new := paused - self.paused:
            self.consumer.pause(self._places(new))
        if free := (self.paused & mine) - paused:
            self.consumer.resume(self._places(free))
        self.paused = paused

    def _places(self, partitions: set[int]) -> list[TopicPartition]:
        return [TopicPartition(self.topic, partition) for partition in partitions]

    def _changed(self, _: Consumer, places: list[TopicPartition]) -> None:
        # A partition that arrives is never paused.
        self.paused -= {place.partition for place in places}

    def _revoked(self, consumer: Consumer, places: list[TopicPartition]) -> None:
        """The run goes on, because it has the lock. The other worker waits for it."""
        self._changed(consumer, places)
        moved = {place.partition for place in places}
        for job in self.jobs:
            job.is_moved = job.is_moved or job.message.partition() in moved
