"""Two workers never do the same task.

They need TEST_DATABASE_URL, an empty database, and TEST_REDIS_URL. The CI sets both.
"""

import os
import threading
import time
import uuid

import pytest
from platform_agent import cli
from platform_agent.attempts import claim, open_requests
from platform_agent.errors import AgentError, ServiceError, TemporaryError
from platform_agent.events import RequestEvent
from platform_agent.github import task_key
from platform_agent.locks import Lock, Locks, TaskBusy, TaskLost, open_locks
from test_checkpoints import DATABASE_URL, continue_run, stop
from test_run import gateway  # noqa: F401 - a fixture

REDIS_URL = os.environ.get("TEST_REDIS_URL")
needs_redis = pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL is not set")
needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def client():
    with open_locks(REDIS_URL) as locks:
        yield locks.client


@pytest.fixture
def requests():
    with open_requests(DATABASE_URL) as requests:
        yield requests


@pytest.fixture
def key():
    return f"test:{uuid.uuid4()}"


@pytest.fixture
def request_id(requests, key):
    requests.add(event(f"{key}/1", key))
    return f"{key}/1"


def event(request_id, key):
    return RequestEvent(
        version=1, source="test", request_id=request_id, task_key=key, author="me", text="x", agent="coder"
    )


def lose(client, key):
    """What happens when Redis starts again, because it saves nothing."""
    assert client.delete(f"platform:lock:{key}") == 1


@needs_redis
def test_only_one_worker_has_the_lock(client, key):
    locks = Locks(client)
    with locks.hold(key) as lock:
        lock.check()
        with pytest.raises(TaskBusy, match="another run is working on the task test:"), locks.hold(key):
            pytest.fail("two workers have the lock")
        with locks.hold(f"{key}-other"):
            pass
    with locks.hold(key):
        pass


@needs_redis
def test_the_lock_of_a_live_worker_does_not_end(client, key):
    with Locks(client, seconds=0.6, renew_every=0.1).hold(key):
        time.sleep(1.2)
        assert not Lock(client, key, 1).acquire()


@needs_redis
def test_the_lock_of_a_worker_that_stopped_ends_by_itself(client, key):
    stopped = Lock(client, key, 0.3)
    assert stopped.acquire()
    other = Lock(client, key, 60)
    assert not other.acquire()
    time.sleep(0.4)
    assert other.acquire()
    # The first one comes back, and can neither write nor take the lock away.
    with pytest.raises(TaskLost):
        stopped.check()
    stopped.release()
    other.check()


@needs_redis
def test_an_answer_of_redis_that_got_lost_is_not_another_worker(client, key):
    lock = Lock(client, key, 60)
    assert lock.acquire()
    assert lock.acquire()


@needs_redis
def test_a_lock_that_disappears_is_not_taken_back(client, key):
    with Locks(client, renew_every=0.05).hold(key) as lock:
        lose(client, key)
        time.sleep(0.2)
        with pytest.raises(TaskLost, match="was lost"):
            lock.check()


def test_a_redis_that_is_not_running_is_explained():
    with (
        open_locks("redis://127.0.0.1:1") as locks,
        pytest.raises(TemporaryError, match="cannot use the lock in Redis"),
        locks.hold("x"),
    ):
        pytest.fail("the run started")
    with pytest.raises(AgentError, match="address of Redis is not valid"), open_locks("127.0.0.1:6380"):
        pytest.fail("the run started")


def test_the_name_of_the_task_ignores_the_case_of_the_repository():
    assert task_key("Me/App", 12) == task_key("me/app", 12) == '["github","me/app","12"]'


@needs_postgres
def test_a_request_is_recorded_once(requests, key):
    assert requests.add(event(f"{key}/1", key))
    assert not requests.add(event(f"{key}/1", key))
    assert requests.state(f"{key}/1") == ("waiting", 0)
    with pytest.raises(AgentError, match="is not recorded"):
        requests.start(f"{key}/2", key, "1-a")


@needs_postgres
def test_a_new_attempt_ends_the_one_before(requests, key, request_id):
    first = requests.start(request_id, key, "1-a")
    requests.check(first)
    second = requests.start(request_id, key, "1-a")
    assert (first.number, second.number) == (1, 2)
    requests.check(second)
    with pytest.raises(TaskLost, match="attempt 1 of .* is not the current one"):
        requests.check(first)
    with pytest.raises(TaskLost):
        requests.end(first, "finished")
    assert requests.state(request_id) == ("running", 2)


@needs_postgres
def test_another_request_of_the_same_issue_ends_the_attempt(requests, key, request_id):
    first = requests.start(request_id, key, "1-a")
    requests.add(event(f"{key}/2", key))
    second = requests.start(f"{key}/2", key, "1-a")
    with pytest.raises(TaskLost):
        requests.check(first)
    requests.end(second, "finished")
    # The first one was not done, so it runs later.
    assert requests.state(request_id) == ("waiting", 1)
    assert requests.start(request_id, key, "1-a").number == 2


@needs_postgres
@pytest.mark.parametrize("state", ["finished", "waiting for a person", "failed"])
def test_a_request_that_ended_never_runs_again(requests, key, request_id, state):
    requests.end(requests.start(request_id, key, "1-a"), state, "why")
    assert requests.start(request_id, key, "1-a") is None
    # A copy of the message does not change it.
    assert not requests.add(event(request_id, key))
    assert requests.state(request_id) == (state, 1)


@needs_postgres
def test_two_attempts_at_the_same_time_get_different_numbers(requests, key, request_id):
    numbers = []

    def start():
        with open_requests(DATABASE_URL) as mine:
            numbers.append(mine.start(request_id, key, "1-a").number)

    threads = [threading.Thread(target=start) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(numbers) == [1, 2, 3, 4, 5]


@needs_redis
@needs_postgres
def test_two_workers_with_the_same_task_run_it_once(key, request_id):
    """Kafka gave the same message to both."""
    ran = []

    def work(name):
        with open_locks(REDIS_URL) as locks, open_requests(DATABASE_URL) as mine:
            while True:
                try:
                    with claim(locks, mine, request_id, key, "1-a") as current:
                        if current:
                            ran.append(name)
                            time.sleep(0.3)
                            current.check()
                            current.end("finished")
                        return
                except TaskBusy:
                    time.sleep(0.05)

    threads = [threading.Thread(target=work, args=(name,)) for name in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(ran) == 1


@needs_redis
@needs_postgres
def test_a_worker_that_froze_cannot_write_after_another_one_started(client, requests, key, request_id):
    frozen = Locks(client, seconds=0.2, renew_every=60)
    with claim(frozen, requests, request_id, key, "1-a") as old:
        time.sleep(0.3)
        with claim(Locks(client), requests, request_id, key, "1-a") as new:
            assert new.attempt.number == 2
            with pytest.raises(TaskLost):
                old.check()
            with pytest.raises(TaskLost):
                old.end("finished")
            new.check()
            new.end("finished")
    assert requests.state(request_id) == ("finished", 2)


@needs_redis
@needs_postgres
def test_a_claim_needs_the_lock_and_the_attempt(client, requests, key, request_id):
    with claim(Locks(client), requests, request_id, key, "1-a") as current:
        current.check()
        lose(client, key)
        with pytest.raises(TaskLost, match="the lock of"):
            current.check()
    with claim(Locks(client), requests, request_id, key, "1-a") as current:
        requests.start(request_id, key, "1-a")
        with pytest.raises(TaskLost, match="attempt 2 of"):
            current.check()


@needs_postgres
def test_a_worker_that_fails_leaves_the_request_for_another_attempt(requests, key, request_id):
    requests.start(request_id, key, "1-a")
    with open_requests(DATABASE_URL) as after_a_restart:
        assert after_a_restart.start(request_id, key, "1-a").number == 2


def test_a_database_that_is_not_running_is_explained():
    with (
        pytest.raises(ServiceError, match="cannot record the request"),
        open_requests("postgresql://nobody@127.0.0.1:1/x"),
    ):
        pytest.fail("the worker started")


# The command that a person runs.


@pytest.fixture
def locked_run(gateway, monkeypatch, client):  # noqa: F811
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)
    name = f"platform:lock:{task_key('me/app', 12)}"
    client.delete(name)
    yield name
    client.delete(name)


@needs_redis
def test_a_command_does_not_work_on_an_issue_that_is_taken(gateway, locked_run, client):  # noqa: F811
    client.set(locked_run, "a worker")
    with pytest.raises(SystemExit, match='another run is working on the task ."github","me/app","12"'):
        cli.main()
    assert gateway.prompts == []
    client.delete(locked_run)
    cli.main()
    assert len(gateway.pulls) == 1
    assert not client.exists(locked_run)


@needs_redis
@pytest.mark.parametrize("wrong_value", [None, "another worker"])
def test_a_run_that_lost_the_lock_writes_nothing(
    gateway,  # noqa: F811
    locked_run,
    client,
    capsys,
    monkeypatch,
    wrong_value,
):
    def lose_it():
        client.delete(locked_run)
        if wrong_value:
            client.set(locked_run, wrong_value)

    gateway.before_answer[1] = lose_it
    run_id = stop(capsys, 'the lock of the task ."github","me/app","12". was lost')
    assert gateway.writes == []
    assert gateway.comments == []
    # It did not take the lock of the other worker away.
    assert client.get(locked_run) == (wrong_value.encode() if wrong_value else None)

    # The work is not lost.
    client.delete(locked_run)
    calls = len(gateway.prompts)
    continue_run(monkeypatch, run_id)
    assert len(gateway.pulls) == 1
    assert len(gateway.prompts) == calls


@needs_redis
@pytest.mark.parametrize("tool", ["create_branch", "push_files", "create_pull_request"])
def test_the_lock_is_checked_before_each_write(gateway, locked_run, client, capsys, monkeypatch, tool):  # noqa: F811
    """The lock is lost right after one of the writes, so the next one does not happen."""
    call_tool = cli.McpClient.call_tool

    def call_and_lose(self, name, arguments):
        result = call_tool(self, name, arguments)
        if name == f"github-{tool}":
            client.delete(locked_run)
        return result

    monkeypatch.setattr(cli.McpClient, "call_tool", call_and_lose)
    stop(capsys, "was lost")
    assert gateway.writes[-1] == tool


@needs_redis
def test_a_dry_run_does_not_need_the_lock(gateway, locked_run, client, monkeypatch):  # noqa: F811
    client.set(locked_run, "a worker")
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    cli.main()
    assert gateway.writes == []
