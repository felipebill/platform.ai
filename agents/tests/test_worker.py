"""Run the requests of the queue in workers.

The tests need TEST_DATABASE_URL, an empty database, TEST_REDIS_URL and TEST_KAFKA_SERVERS. The CI sets them.
"""

import json
import os
import threading
import time
import uuid
import zlib
from contextlib import contextmanager

import pytest
from confluent_kafka import Consumer, Producer, TopicPartition
from platform_agent import cli, worker
from platform_agent.attempts import claim, open_requests
from platform_agent.cancellations import open_cancellations
from platform_agent.errors import AgentError, Refused, TemporaryError
from platform_agent.events import RequestEvent
from platform_agent.github import task_key
from platform_agent.locks import Lock, open_locks
from platform_agent.task_queue import TaskQueue
from platform_agent.worker import StopRequested, Worker, run_until_it_ends
from test_checkpoints import DATABASE_URL, saved  # noqa: F401 - a fixture
from test_locks import REDIS_URL, client, event, lose  # noqa: F401 - a fixture
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture
from test_source import CLIENT, KAFKA, messages, requests, topic  # noqa: F401 - fixtures

needs_services = pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set")
needs_kafka = pytest.mark.skipif(not KAFKA, reason="TEST_KAFKA_SERVERS is not set")


@pytest.fixture(autouse=True)
def without_waiting(monkeypatch):
    monkeypatch.setattr(worker, "BUSY_SECONDS", 0.05)
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.05)


@pytest.fixture
def request_event(requests):  # noqa: F811
    found = event(str(uuid.uuid4()), f"test:{uuid.uuid4()}")
    requests.add(found)
    return found


@contextmanager
def open_claim(found):
    with (
        open_locks(REDIS_URL) as locks,
        open_requests(DATABASE_URL) as mine,
        claim(locks, mine, found.request_id, found.task_key, f"1-{uuid.uuid4().hex[:8]}") as current,
    ):
        yield current


def run(found, execute, stop=None, give_up=lambda *_: None):
    return run_until_it_ends(found, open_claim, execute, give_up, stop or threading.Event())


@needs_services
def test_a_request_runs_once_and_is_confirmed(requests, request_event):  # noqa: F811
    ran = []

    def execute(found, current):
        ran.append(found)
        return "finished"

    assert run(request_event, execute)
    # The same message again.
    assert run(request_event, execute)
    assert ran == [request_event]
    assert requests.state(request_event.request_id) == ("finished", 1)


@needs_services
def test_the_wait_between_two_attempts_is_recorded(requests, request_event, monkeypatch):  # noqa: F811
    monkeypatch.setattr(worker, "RETRY_SECONDS", 20)
    query = "SELECT state, reason, retry_at > now() FROM requests WHERE request_id = %s"
    stop, seen = threading.Event(), []

    def look(seconds):
        seen.append(requests.connection.execute(query, (request_event.request_id,)).fetchone())
        stop.is_set = lambda: True

    def execute(found, current):
        raise TemporaryError("GitHub is down")

    stop.wait = look
    assert not run(request_event, execute, stop)
    assert seen == [("running", "GitHub is down", True)]


@needs_services
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (AgentError("no"), "no"),
        (TemporaryError("GitHub is down"), "GitHub is down"),
        (KeyError("a secret"), "unexpected KeyError. The details are in the log of the worker"),
    ],
)
def test_a_failure_is_tried_three_times_in_the_same_run(
    requests,  # noqa: F811
    request_event,
    error,
    reason,
    capsys,
):
    seen, given_up = [], []

    def give_up(found, current, why):
        # The request did not end yet, so another worker would do this if this one stopped here.
        assert requests.state(found.request_id) == ("running", 3)
        given_up.append((found, str(why)))

    def execute(found, current):
        seen.append(current.attempt.run_id)
        raise error

    assert run(request_event, execute, give_up=give_up)
    assert len(seen) == 3
    assert len(set(seen)) == 1
    assert given_up == [(request_event, reason)]
    [failure] = requests.failed()
    assert (failure.event, failure.run_id, failure.attempts) == (request_event, seen[0], 3)
    assert failure.reason == reason
    assert requests.state(request_event.request_id) == ("failed", 3)
    output = capsys.readouterr().out
    assert f"[{seen[0]}] failed in attempt 3" in output
    # Who corrects a mistake in our code needs all of it.
    assert output.count("Traceback") == (3 if isinstance(error, KeyError) else 0)


@needs_services
def test_a_refusal_is_not_tried_again(requests, request_event):  # noqa: F811
    def execute(found, current):
        raise Refused("issue #1 is closed")

    assert run(request_event, execute, give_up=lambda *_: pytest.fail("a refusal is not a failure"))
    assert requests.state(request_event.request_id) == ("failed", 1)


@needs_services
def test_a_request_that_kills_its_workers_does_not_run_forever(requests, request_event):  # noqa: F811
    for _ in range(3):
        requests.start(request_event.request_id, request_event.task_key, "1-a")
    reasons = []

    def give_up(found, current, error):
        reasons.append(str(error))

    assert run(request_event, lambda *_: pytest.fail("it ran again"), give_up=give_up)
    assert reasons == ["it did not end in 3 attempts"]
    assert requests.state(request_event.request_id)[0] == "failed"


@needs_services
def test_a_task_that_was_sent_back_gets_new_attempts_in_the_same_run(requests, request_event):  # noqa: F811
    runs = []

    def fail(found, current):
        runs.append((current.attempt.run_id, current.attempt.tries))
        raise AgentError("no")

    requests.publish_next(lambda _: None)
    assert run(request_event, fail)
    requests.send_back(runs[0][0])
    assert requests.failed() == []
    # It is published again, and only once.
    published = []
    while requests.publish_next(published.append):
        pass
    assert published == [request_event]
    assert run(request_event, fail)
    assert [tries for _, tries in runs] == [1, 2, 3, 1, 2, 3]
    assert len({run_id for run_id, _ in runs}) == 1
    assert requests.failed()[0].attempts == 6


@needs_services
def test_only_a_failed_task_can_be_sent_back(requests, request_event):  # noqa: F811
    attempt = requests.start(request_event.request_id, request_event.task_key, "1-a")
    for state in ("running", "finished"):
        assert requests.state(request_event.request_id)[0] == state
        with pytest.raises(AgentError, match="there is no failed task with the run 1-a"):
            requests.send_back("1-a")
        if state == "running":
            requests.end(attempt, "finished")


@needs_services
def test_a_stop_does_not_use_an_attempt(requests, request_event):  # noqa: F811
    for _ in range(5):
        stop = threading.Event()

        def execute(found, current, stop=stop):
            stop.set()
            raise StopRequested

        # Not confirmed, so another worker gets it.
        assert not run(request_event, execute, stop)
    assert requests.state(request_event.request_id) == ("waiting", 5)
    assert run(request_event, lambda *_: "finished")


@needs_services
def test_a_worker_waits_for_the_lock_of_another_one(requests, request_event, client):  # noqa: F811
    other = Lock(client, request_event.task_key, 0.5)
    assert other.acquire()
    start = time.time()
    assert run(request_event, lambda *_: "finished")
    assert time.time() - start >= 0.4
    # The time that it waited is not an attempt.
    assert requests.state(request_event.request_id) == ("finished", 1)


@needs_services
def test_a_lost_lock_starts_another_attempt(requests, request_event, client):  # noqa: F811
    def execute(found, current):
        if current.attempt.number == 1:
            lose(client, found.task_key)
        current.check()
        return "finished"

    assert run(request_event, execute)
    assert requests.state(request_event.request_id) == ("finished", 2)


def test_a_service_that_is_down_does_not_use_an_attempt(capsys):
    stop = threading.Event()
    tries = []

    @contextmanager
    def no_service(found):
        tries.append(found)
        if len(tries) == 5:
            stop.set()
        raise TemporaryError("Redis is down")
        yield

    assert not run_until_it_ends(
        event("1", "k"), no_service, lambda *_: pytest.fail("it ran"), lambda *_: None, stop
    )
    assert len(tries) == 5
    assert "Redis is down. Trying again" in capsys.readouterr().out


@needs_services
def test_a_request_that_nobody_recorded_is_ignored(requests, capsys):  # noqa: F811
    tries = []

    def give_up(found, current, error):
        assert current is None
        tries.append(str(error))
        if len(tries) == 1:
            raise TemporaryError("Kafka is down")

    assert run(event("unknown", "test:unknown"), lambda *_: pytest.fail("it ran"), give_up=give_up)
    # Nothing else remembers it, so it is not confirmed until Kafka has it.
    assert tries == ["the request unknown is not recorded"] * 2
    assert "ignored: the request unknown is not recorded" in capsys.readouterr().out


@needs_services
def test_the_table_of_the_version_before_gets_the_new_columns(requests, request_event):  # noqa: F811
    requests.connection.execute("ALTER TABLE requests DROP COLUMN run_id, DROP COLUMN given_back")
    with open_requests(DATABASE_URL) as after_the_update:
        attempt = after_the_update.start(request_event.request_id, request_event.task_key, "1-a")
    assert (attempt.run_id, attempt.tries) == ("1-a", 1)


@needs_services
def test_a_worker_can_start_while_another_process_uses_the_table(requests, request_event):  # noqa: F811
    """The source keeps a transaction open while it waits for Kafka."""
    with requests.connection.transaction():
        requests.start(request_event.request_id, request_event.task_key, "1-a")
        with open_requests(f"{DATABASE_URL}?options=-c%20lock_timeout%3D1000") as other:
            assert other.state(request_event.request_id) == ("waiting", 0)


# With Kafka.


class Running:
    """A worker in a thread, with what it did."""

    def __init__(self, topic, work, parallel=2, reject=None, **settings):  # noqa: F811
        self.done = []
        self.stop = threading.Event()

        def run(found):
            result = work(found)
            self.done.append(found.request_id)
            return result is not False

        settings = {name.replace("_", "."): value for name, value in settings.items()}
        self.worker = Worker(
            run,
            reject or (lambda *_: None),
            self.stop,
            parallel=parallel,
            servers=KAFKA,
            topic=topic,
            group=topic,
            settings=settings,
        )
        self.thread = threading.Thread(target=self.worker.work, daemon=True)
        self.thread.start()

    def end(self):
        self.stop.set()
        self.thread.join(20)
        assert not self.thread.is_alive()


def publish(topic, *keys):  # noqa: F811
    found = [event(f"{key}/{number}", key) for number, key in enumerate(keys)]
    queue = TaskQueue(KAFKA, topic)
    for one in found:
        queue.publish(one)
    return [one.request_id for one in found]


def different_partitions(count):
    """Keys that go to different partitions, with the same rule of the client of Kafka."""
    keys = {zlib.crc32(f"key-{number}".encode()) % 6: f"key-{number}" for number in range(100)}
    return list(keys.values())[:count]


def wait_for(condition, seconds=30):
    deadline = time.time() + seconds
    while not condition():
        assert time.time() < deadline, "it did not happen"
        time.sleep(0.05)


def confirmed(topic):  # noqa: F811
    """How many messages the group confirmed."""
    consumer = Consumer({**CLIENT, "group.id": topic})
    places = consumer.committed([TopicPartition(topic, partition) for partition in range(6)], timeout=10)
    consumer.close()
    return sum(max(place.offset, 0) for place in places)


@needs_kafka
def test_two_tasks_run_at_the_same_time_and_the_third_waits(topic):  # noqa: F811
    now, most, lock = [], [], threading.Lock()

    def work(found):
        with lock:
            now.append(found)
            most.append(len(now))
        time.sleep(1)
        with lock:
            now.remove(found)

    ids = publish(topic, *different_partitions(3))
    running = Running(topic, work)
    wait_for(lambda: set(running.done) == set(ids))
    running.end()
    assert max(most) == 2
    assert len(running.done) == 3


@needs_kafka
def test_the_requests_of_an_issue_run_one_after_the_other(topic):  # noqa: F811
    ids = publish(topic, "same", "same", "same")
    running = Running(topic, lambda found: time.sleep(0.2))
    wait_for(lambda: len(running.done) == 3)
    running.end()
    assert running.done == ids
    assert confirmed(topic) == 3


@needs_kafka
def test_a_long_run_is_not_delivered_to_another_worker(topic):  # noqa: F811
    """The run is longer than the time that Kafka waits for a silent worker, as 5 minutes are by default."""
    limit = {"max_poll_interval_ms": 3000}
    [request_id] = publish(topic, "one")
    started = []

    def work(found):
        started.append(found)
        time.sleep(8)

    first = Running(topic, work, **limit)
    wait_for(lambda: started)
    wait_for(lambda: first.done, 20)
    first.end()
    second = Running(topic, work, **limit)
    time.sleep(3)
    second.end()
    assert (first.done, second.done) == ([request_id], [])
    assert len(started) == 1


@needs_kafka
def test_what_was_not_confirmed_goes_to_the_next_worker(topic):  # noqa: F811
    [request_id] = publish(topic, "one")
    first = Running(topic, lambda found: False)
    wait_for(lambda: first.done)
    first.end()
    assert confirmed(topic) == 0
    second = Running(topic, lambda found: True)
    wait_for(lambda: second.done == [request_id])
    second.end()
    assert confirmed(topic) == 1


@needs_kafka
def test_an_invalid_message_does_not_stop_the_worker(topic, capsys):  # noqa: F811
    producer = Producer(CLIENT)
    values = [b"not json", b'{"version": 2}', None]
    rejected = []

    def reject(message, reason):
        rejected.append(message.value())
        if len(rejected) == 1:
            raise TemporaryError("Kafka is busy")
        assert "is not a request" in reason

    for value in values:
        producer.produce(topic, value, key="same")
    producer.flush(10)
    ids = publish(topic, "same")
    running = Running(topic, lambda found: True, reject=reject)
    wait_for(lambda: running.done == ids)
    running.end()
    # The first one is read again, because it was not kept the first time.
    assert rejected == [values[0], *values]
    assert capsys.readouterr().out.count("Ignored: message") == 3
    assert confirmed(topic) == 4


@needs_kafka
def test_two_workers_share_the_tasks(topic):  # noqa: F811
    first = Running(topic, lambda found: time.sleep(0.3))
    second = Running(topic, lambda found: time.sleep(0.3))
    both = (first, second)
    wait_for(lambda: all(len(running.worker.partitions) == 3 for running in both))
    ids = publish(topic, *(f"key-{number}" for number in range(12)))
    wait_for(lambda: len(first.done) + len(second.done) >= 12)
    for running in both:
        running.end()
    assert sorted(first.done + second.done) == sorted(ids)
    assert first.done
    assert second.done


# The whole run, with the fake gateway.


@pytest.fixture
def work(gateway, requests, client, monkeypatch, tmp_path):  # noqa: F811
    """`platform-agent worker`, with a list in the place of Kafka. Returns the event of the issue."""
    gateway.approved[0]["number"] = 12
    [found] = cli._github_source(dict(os.environ), "me/app", "coder").read_requests()
    requests.add(found, "12-a")
    monkeypatch.setattr(cli, "open_cancellations", open_cancellations)
    client.delete(f"platform:lock:{task_key('me/app', 12)}")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    results = []

    class FakeQueue:
        """The topic of the failed tasks, and the one of the tasks."""

        def __init__(self, servers, name="agent.tasks"):
            self.name = name

        def publish(self, event):
            FakeQueue.sent.append(event)

        def publish_failed(self, value, key, reason, **details):
            assert self.name == "agent.tasks.failed"
            FakeQueue.failed.append((RequestEvent.from_json(value), key.decode(), reason, details))

    FakeQueue.sent, FakeQueue.failed = [], []
    monkeypatch.setattr(cli, "TaskQueue", FakeQueue)
    cli.queue = FakeQueue

    class OneTask:
        def __init__(self, run, reject, stop, **_):
            self.run, self.stop = run, stop

        def work(self):
            OneTask.stop = self.stop
            results.append(self.run(found))

    monkeypatch.setattr(cli, "Worker", OneTask)
    monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
    cli.results, cli.one_task = results, OneTask
    yield found
    del cli.results, cli.one_task, cli.queue


def run_of(requests, found):  # noqa: F811
    query = "SELECT run_id FROM requests WHERE request_id = %s"
    return requests.connection.execute(query, (found.request_id,)).fetchone()[0]


@needs_services
def test_the_path_of_a_request_has_one_id_from_the_issue_to_the_pull_request(
    gateway,  # noqa: F811
    work,
    requests,  # noqa: F811
    monkeypatch,
    capsys,
):
    monkeypatch.setenv("PLATFORM_LOG", "json")
    monkeypatch.setenv("LITELLM_KEY_CODER", "sk-virtual-key")
    # An answer of the model with secrets in it.
    gateway.answers = [
        read("README.md"),
        {**PROPOSAL, "summary": "Use sk-virtual-key and ghs_0123456789abcdefgh."},
    ]
    cli.main()
    run_id = run_of(requests, work)
    output = capsys.readouterr().out
    lines = [json.loads(line) for line in output.splitlines()]
    steps = [line for line in lines if "step" in line]
    # Also the lines of the threads of the graph.
    assert {line["step"] for line in steps} >= {"read", "code", "check", "review", "publish"}
    ids = {"request_id": work.request_id, "task_key": work.task_key, "run_id": run_id, "attempt": 1}
    for line in steps:
        assert line.items() >= ids.items()
    assert "sk-virtual-key" not in output
    assert "ghs_0123456789abcdefgh" not in output
    assert "Use [hidden] and [hidden]" in output
    assert any(line["message"].startswith("Pull request opened: ") for line in lines)
    # The same id in the issue and in the pull request.
    assert f"`{run_id}`" in gateway.comments[0][1]
    assert f"run `{run_id}`" in gateway.pulls[0]["body"]


@needs_services
def test_a_start_that_cannot_be_announced_does_not_stop_the_work(gateway, work, requests, capsys):  # noqa: F811
    gateway.failing_tool = "add_issue_comment"
    cli.main()
    assert requests.state(work.request_id) == ("finished", 1)
    assert "Warning: the start was not commented on the issue" in capsys.readouterr().out


@needs_services
def test_a_worker_opens_the_pull_request(gateway, work, requests):  # noqa: F811
    cli.main()
    assert cli.results == [True]
    assert len(gateway.pulls) == 1
    assert requests.state(work.request_id) == ("finished", 1)
    # The message arrives again.
    calls = len(gateway.prompts)
    cli.main()
    assert len(gateway.prompts) == calls
    assert len(gateway.pulls) == 1


@needs_services
def test_the_next_attempt_continues_from_the_checkpoint(gateway, work, requests):  # noqa: F811
    gateway.failing_tool = "create_branch"
    gateway.tool_errors = ["GitHub refuses", None]
    cli.main()
    assert cli.results == [True]
    assert requests.state(work.request_id) == ("finished", 2)
    # The agent did not work again, and nothing was commented, because it was not the last attempt.
    assert len(gateway.prompts) == 2
    [(token, comment)] = gateway.comments
    assert token == "Bearer ghs_comment"
    assert f"`coder` started to work on this issue, in the run `{run_of(requests, work)}`" in comment
    assert len(gateway.pulls) == 1


@needs_services
def test_the_last_failure_is_explained_on_the_issue(gateway, work, requests):  # noqa: F811
    gateway.failing_tool = "create_branch"
    cli.main()
    assert requests.state(work.request_id) == ("failed", 3)
    [_, (_, comment)] = gateway.comments
    assert "gave up on this issue after 3 attempts" in comment
    assert "stopped in the step `publish`" in comment
    # The attempts share the cost, and none of them paid again.
    assert "It made 3 calls to the model" in comment
    assert len(gateway.prompts) == 2
    [failure] = requests.failed()
    assert f"`platform-agent send-back {failure.run_id}`" in comment
    details = {"run_id": failure.run_id, "attempts": 3}
    assert cli.queue.failed == [(work, work.task_key, failure.reason, details)]


@needs_services
def test_a_failed_task_is_listed_and_sent_back(gateway, work, requests, monkeypatch, capsys):  # noqa: F811
    requests.publish_next(lambda _: None)
    gateway.failing_tool = "create_branch"
    cli.main()
    [failure] = requests.failed()
    capsys.readouterr()

    monkeypatch.setattr("sys.argv", ["platform-agent", "failed"])
    cli.main()
    output = capsys.readouterr().out
    assert f"{failure.run_id}  " in output
    assert "github me/app 12 for 'coder'" in output
    assert "1 failed tasks." in output

    monkeypatch.setattr("sys.argv", ["platform-agent", "send-back", failure.run_id])
    cli.main()
    assert cli.queue.sent == [work]
    assert "is in the queue again" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="there is no failed task"):
        cli.main()

    gateway.failing_tool = None
    monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
    cli.main()
    assert requests.state(work.request_id) == ("finished", 4)
    assert len(gateway.pulls) == 1
    # It went on from the step that failed.
    assert len(gateway.prompts) == 2


@needs_services
def test_a_task_that_was_sent_back_has_the_same_limit_of_cost(gateway, work, requests, monkeypatch):  # noqa: F811
    monkeypatch.setattr("platform_agent.spending.MAX_RUN_MODEL_CALLS", 1)
    cli.main()
    assert "limit of 1 calls" in requests.failed()[0].reason
    calls = len(gateway.requests)
    # Another attempt would stop in the same place, so there was only one.
    assert requests.state(work.request_id) == ("failed", 1)
    _, comment = gateway.comments[-1]
    assert "gave up on this issue after 1 attempt." in comment
    assert "`platform-agent run --issue 12`" in comment
    assert "send-back" not in comment
    requests.send_back(requests.failed()[0].run_id)
    cli.main()
    assert requests.state(work.request_id) == ("failed", 2)
    assert len(gateway.requests) == calls


@needs_services
def test_a_task_waits_in_the_record_when_kafka_is_down(gateway, work, requests, monkeypatch, capsys):  # noqa: F811
    requests.publish_next(lambda _: None)
    attempt = requests.start(work.request_id, work.task_key, "12-a")
    requests.end(attempt, "failed", "no")

    def fail(*_):
        raise TemporaryError("Kafka is down")

    monkeypatch.setattr(cli.queue, "publish", fail)
    monkeypatch.setattr("sys.argv", ["platform-agent", "send-back", "12-a"])
    cli.main()
    assert "`platform-agent source` will put it in the queue" in capsys.readouterr().out
    published = []
    requests.publish_next(published.append)
    assert published == [work]


@needs_services
def test_a_crash_of_every_worker_is_explained_on_the_issue(gateway, work, requests):  # noqa: F811
    for _ in range(3):
        requests.start(work.request_id, work.task_key, "12-a")
    cli.main()
    [(_, comment)] = gateway.comments
    assert "gave up on this issue after 3 attempts" in comment
    assert "it did not end in 3 attempts" in comment
    assert "stopped in the step `read`" in comment


@needs_kafka
def test_a_failed_task_keeps_its_message_and_gets_a_reason(topic):  # noqa: F811
    queue = TaskQueue(KAFKA, topic)
    queue.publish_failed(b"\xff", b"key", "não", run_id="1-a", attempts=3)
    queue.publish_failed(None, None, "empty")
    found = sorted(messages(topic, 2), key=lambda message: message.value() is None)
    assert [(message.value(), message.key()) for message in found] == [(b"\xff", b"key"), (None, None)]
    assert dict(found[0].headers()) == {"reason": "não".encode(), "run_id": b"1-a", "attempts": b"3"}


@needs_services
def test_an_issue_that_lost_the_label_is_refused(gateway, work, requests):  # noqa: F811
    gateway.issue["labels"] = []
    cli.main()
    assert requests.state(work.request_id) == ("failed", 1)
    assert gateway.prompts == []
    assert gateway.comments == []


@needs_services
def test_a_stop_ends_the_step_and_the_next_worker_continues(gateway, work, requests):  # noqa: F811
    gateway.before_answer[2] = lambda: cli.one_task.stop.set()
    cli.main()
    assert cli.results == [False]
    assert gateway.writes == []
    assert requests.state(work.request_id) == ("waiting", 1)
    cli.main()
    assert cli.results == [False, True]
    assert len(gateway.pulls) == 1
    # The change that the agent wrote before the stop was saved.
    assert len(gateway.prompts) == 2


@needs_services
def test_a_run_without_the_lock_does_not_pay_for_the_next_step(gateway, work, client):  # noqa: F811
    gateway.answers = [read("README.md"), PROPOSAL]
    gateway.before_answer[2] = lambda: lose(client, work.task_key)
    cli.main()
    # The first attempt stopped before the review, and the second one did it once.
    assert len(gateway.review_requests) == 1
    assert len(gateway.prompts) == 2
    assert len(gateway.pulls) == 1


@needs_services
@pytest.mark.parametrize("key", ["x", '["slack","me/app","12"]', '["github","me/app","x"]', '["github"]'])
def test_a_task_that_is_not_an_issue_is_ignored(gateway, work, requests, key, capsys):  # noqa: F811
    with pytest.raises(AgentError, match="not an issue of GitHub"):
        cli._issue(work.model_copy(update={"task_key": key}))


def test_the_address_of_the_database_can_change_in_a_container():
    env = {"PLATFORM_DATABASE_URL": "postgresql://me:p%40ss@127.0.0.1:5433/platform?sslmode=disable"}
    assert cli._database_url(env) == env["PLATFORM_DATABASE_URL"]
    env["PLATFORM_DATABASE_ADDRESS"] = "postgres:5432"
    assert cli._database_url(env) == "postgresql://me:p%40ss@postgres:5432/platform?sslmode=disable"


def test_a_worker_needs_redis(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
    with pytest.raises(SystemExit, match="PLATFORM_REDIS_URL is not set"):
        cli.main()


def test_an_event_can_be_read_by_the_worker():
    text = event("1", task_key("me/app", 12)).to_json()
    assert cli._issue(RequestEvent.from_json(text)) == ("me/app", 12)
