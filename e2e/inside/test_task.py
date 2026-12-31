"""Follow one task through Postgres and Kafka, while the platform runs in containers.

Only this scenario looks at tables and topics. The others check what a person sees, so that a change
inside the platform does not break them.
"""

import json
import subprocess
import time
import urllib.request
from pathlib import Path

import psycopg
import pytest
from confluent_kafka import Consumer, ConsumerGroupTopicPartitions, TopicPartition
from confluent_kafka.admin import AdminClient
from pytest_bdd import given, scenarios, then, when

E2E = Path(__file__).resolve().parents[1]
# The ports of the Compose files, and the password of settings.env.
FAKE = "http://127.0.0.1:14000/e2e"
DATABASE = "postgresql://platform:e2e@127.0.0.1:15433/platform"
KAFKA = {"bootstrap.servers": "127.0.0.1:19092", "broker.address.family": "v4", "log_level": 0}
TASKS, FAILED_TASKS, WORKERS = "agent.tasks", "agent.tasks.failed", "agent.workers"
# The source reads the issues every 10 seconds, and the rest takes less.
LIMIT_SECONDS = 45

scenarios("task.feature")


def run(*command):
    # A fixed command, without a shell.
    return subprocess.run(command, cwd=E2E, check=True, stdout=subprocess.PIPE, text=True).stdout


@pytest.fixture(scope="session")
def platform():
    """The same start and end as in the scenarios of the pages."""
    call = "import('./platform.ts').then((platform) => platform.{}())"
    run("node", "--eval", call.format("start"))
    yield
    run("node", "--eval", call.format("stop"))


@pytest.fixture
def database():
    with psycopg.connect(DATABASE, autocommit=True, row_factory=psycopg.rows.dict_row) as connection:
        yield connection


@pytest.fixture
def task():
    """What each step finds out about the task, for the next ones."""
    return {}


def wait_for(find, what):
    """The first answer of `find` that is not empty."""
    end = time.monotonic() + LIMIT_SECONDS
    while not (found := find()):
        assert time.monotonic() < end, f"{what}: not after {LIMIT_SECONDS} seconds"
        time.sleep(0.5)
    return found


def ask_fake(path, method="GET"):
    with urllib.request.urlopen(urllib.request.Request(f"{FAKE}/{path}", method=method)) as answer:
        return json.load(answer)


def ends_of(consumer, topic):
    """The first and the next offset of each partition."""
    partitions = consumer.list_topics(topic, timeout=10).topics[topic].partitions
    return {
        number: consumer.get_watermark_offsets(TopicPartition(topic, number), 10) for number in partitions
    }


def messages_of(request_id, topic):
    """The ones of this request, from the beginning of the topic. It takes no task from the workers."""
    consumer = Consumer({**KAFKA, "group.id": "e2e", "enable.auto.commit": False})
    try:
        ends = {number: end for number, end in ends_of(consumer, topic).items() if end[0] < end[1]}
        consumer.assign([TopicPartition(topic, number, first) for number, (first, _) in ends.items()])
        found = []
        for _ in range(sum(last - first for first, last in ends.values())):
            message = consumer.poll(10)
            assert message and not message.error(), f"Kafka did not give all the messages of {topic}"
            found.append(json.loads(message.value()))
        return [event for event in found if event["request_id"] == request_id]
    finally:
        consumer.close()


def count_waiting():
    """How many messages the workers did not confirm yet."""
    consumer = Consumer({**KAFKA, "group.id": "e2e"})
    try:
        ends = ends_of(consumer, TASKS)
    finally:
        consumer.close()
    asked = ConsumerGroupTopicPartitions(WORKERS, [TopicPartition(TASKS, number) for number in ends])
    # With a name, because the answer never comes when the client is gone.
    admin = AdminClient(KAFKA)
    [answer] = admin.list_consumer_group_offsets([asked]).values()
    # A partition where nothing was confirmed has a negative offset.
    confirmed = {place.partition: place.offset for place in answer.result(10).topic_partitions}
    return sum(last - max(first, confirmed[number]) for number, (first, last) in ends.items())


@given("the platform is running in containers")
def _(platform):
    ask_fake("reset", "POST")


@when("a new task arrives")
def _(task):
    task["issue"] = ask_fake("issues", "POST")["number"]


@then("the request is saved in Postgres")
def _(task, database):
    key = json.dumps(["github", "me/app", str(task["issue"])], separators=(",", ":"))
    query = "SELECT request_id FROM requests WHERE task_key = %s"
    [request] = wait_for(lambda: database.execute(query, (key,)).fetchall(), "the request in Postgres")
    task["request_id"] = request["request_id"]


@then("the task is published once in Kafka")
def _(task, database):
    messages = wait_for(lambda: messages_of(task["request_id"], TASKS), "the message in Kafka")
    assert len(messages) == 1
    query = "SELECT 1 FROM requests WHERE request_id = %s AND published_at IS NOT NULL"
    # Postgres knows it only after Kafka has it.
    wait_for(lambda: database.execute(query, (task["request_id"],)).fetchone(), "the record of the message")


@then("a worker takes the task and records the run in Postgres")
def _(task, database):
    query = """
        SELECT run_id, worker, kind FROM run_attempts JOIN requests USING (run_id) WHERE request_id = %s
    """
    [attempt] = wait_for(
        lambda: database.execute(query, (task["request_id"],)).fetchall(), "the attempt of a worker"
    )
    assert attempt["kind"] == "worker"
    # The name of a worker is the short id of its container.
    assert attempt["worker"] in [name[:12] for name in run("docker", "compose", "ps", "-q", "worker").split()]


@then("the run finishes with one pull request")
def _(task, database):
    query = "SELECT 1 FROM requests WHERE request_id = %s AND state = 'finished'"
    wait_for(lambda: database.execute(query, (task["request_id"],)).fetchone(), "the end of the run")
    github = ask_fake("state")
    assert github["writes"] == ["create_branch", "push_files", "create_pull_request", "issue_write"]
    assert len(github["pull_requests"]) == 1


@then("no task is left waiting in Kafka")
def _(task):
    wait_for(lambda: count_waiting() == 0, "the confirmation of the workers")
    assert messages_of(task["request_id"], FAILED_TASKS) == []
    # Again, because another one could arrive while the run worked.
    assert len(messages_of(task["request_id"], TASKS)) == 1
