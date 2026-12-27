"""Run the requests of the queue in workers.

The tests need TEST_DATABASE_URL, an empty database, TEST_REDIS_URL and TEST_KAFKA_SERVERS. The CI sets them.
"""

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
from platform_agent.errors import AgentError, Refused, TemporaryError
from platform_agent.events import RequestEvent
from platform_agent.github import task_key
from platform_agent.locks import Lock, open_locks
from platform_agent.task_queue import TaskQueue
from platform_agent.worker import StopRequested, Worker, run_until_it_ends
from test_checkpoints import DATABASE_URL, saved  # noqa: F401 - a fixture
from test_locks import REDIS_URL, client, event, lose  # noqa: F401 - a fixture
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture
from test_source import KAFKA, requests, topic  # noqa: F401 - fixtures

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


def run(found, execute, stop=None):
    return run_until_it_ends(found, open_claim, execute, stop or threading.Event())


@needs_services
def test_a_request_runs_once_and_is_confirmed(requests, request_event):  # noqa: F811
    ran = []

    def execute(found, current, is_last):
        ran.append(found)
        return "finished"

    assert run(request_event, execute)
    # The same message again.
    assert run(request_event, execute)
    assert ran == [request_event]
    assert requests.state(request_event.request_id) == ("finished", 1)


@needs_services
@pytest.mark.parametrize("error", [AgentError("no"), TemporaryError("GitHub is down"), KeyError("a bug")])
def test_a_failure_is_tried_three_times_in_the_same_run(requests, request_event, error, capsys):  # noqa: F811
    seen = []

    def execute(found, current, is_last):
        seen.append((current.attempt.run_id, is_last))
        raise error

    assert run(request_event, execute)
    assert len({run_id for run_id, _ in seen}) == 1
    assert [is_last for _, is_last in seen] == [False, False, True]
    assert requests.state(request_event.request_id) == ("failed", 3)
    assert "failed after 3 attempts" in capsys.readouterr().out


@needs_services
def test_a_refusal_is_not_tried_again(requests, request_event):  # noqa: F811
    def execute(found, current, is_last):
        raise Refused("issue #1 is closed")

    assert run(request_event, execute)
    assert requests.state(request_event.request_id) == ("failed", 1)


@needs_services
def test_a_request_that_kills_its_workers_does_not_run_forever(requests, request_event):  # noqa: F811
    for _ in range(3):
        requests.start(request_event.request_id, request_event.task_key, "1-a")
    assert run(request_event, lambda *_: pytest.fail("it ran again"))
    assert requests.state(request_event.request_id)[0] == "failed"


@needs_services
def test_a_stop_does_not_use_an_attempt(requests, request_event):  # noqa: F811
    for _ in range(5):
        stop = threading.Event()

        def execute(found, current, is_last, stop=stop):
            assert not is_last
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
    def execute(found, current, is_last):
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

    assert not run_until_it_ends(event("1", "k"), no_service, lambda *_: pytest.fail("it ran"), stop)
    assert len(tries) == 5
    assert "Redis is down. Trying again" in capsys.readouterr().out


@needs_services
def test_a_request_that_nobody_recorded_is_ignored(requests, capsys):  # noqa: F811
    assert run(event("unknown", "test:unknown"), lambda *_: pytest.fail("it ran"))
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

    def __init__(self, topic, work, parallel=2, **settings):  # noqa: F811
        self.done = []
        self.stop = threading.Event()

        def run(found):
            result = work(found)
            self.done.append(found.request_id)
            return result is not False

        settings = {name.replace("_", "."): value for name, value in settings.items()}
        self.worker = Worker(
            run, self.stop, parallel=parallel, servers=KAFKA, topic=topic, group=topic, settings=settings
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
    consumer = Consumer({"bootstrap.servers": KAFKA, "group.id": topic})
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
    producer = Producer({"bootstrap.servers": KAFKA})
    for value in (b"not json", b'{"version": 2}', None):
        producer.produce(topic, value, key="same")
    producer.flush(10)
    ids = publish(topic, "same")
    running = Running(topic, lambda found: True)
    wait_for(lambda: running.done == ids)
    running.end()
    assert capsys.readouterr().out.count("is not a request") == 3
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
    requests.add(found)
    client.delete(f"platform:lock:{task_key('me/app', 12)}")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    results = []

    class OneTask:
        def __init__(self, run, stop, **_):
            self.run, self.stop = run, stop

        def work(self):
            OneTask.stop = self.stop
            results.append(self.run(found))

    monkeypatch.setattr(cli, "Worker", OneTask)
    monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
    cli.results, cli.one_task = results, OneTask
    yield found
    del cli.results, cli.one_task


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
    assert gateway.comments == []
    assert len(gateway.pulls) == 1


@needs_services
def test_the_last_failure_is_explained_on_the_issue(gateway, work, requests):  # noqa: F811
    gateway.failing_tool = "create_branch"
    cli.main()
    assert requests.state(work.request_id) == ("failed", 3)
    [(_, comment)] = gateway.comments
    assert "stopped in the step `publish`" in comment
    assert len(gateway.prompts) == 2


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
