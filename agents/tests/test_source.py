"""Publish the approved issues in Kafka.

They need TEST_DATABASE_URL, an empty database, and TEST_KAFKA_SERVERS. The CI sets both.
"""

import json
import os
import time
import uuid
from contextlib import nullcontext

import pytest
from confluent_kafka import Consumer
from confluent_kafka.admin import AdminClient, NewTopic
from platform_agent import cli
from platform_agent.attempts import open_requests
from platform_agent.errors import Refused, ServiceError, TemporaryError
from platform_agent.events import RequestEvent, make_task_key
from platform_agent.github import task_key
from platform_agent.intake import take_requests
from platform_agent.task_queue import TaskQueue
from platform_agent.writes import Write, WriteRecorder, open_writes
from test_checkpoints import DATABASE_URL
from test_run import ISSUE, gateway  # noqa: F401 - a fixture

KAFKA = os.environ.get("TEST_KAFKA_SERVERS")
# Docker publishes Kafka only in IPv4, and "localhost" can also be an IPv6 address.
CLIENT = {"bootstrap.servers": KAFKA, "broker.address.family": "v4"}
needs_kafka = pytest.mark.skipif(not KAFKA, reason="TEST_KAFKA_SERVERS is not set")
needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def requests():
    with open_requests(DATABASE_URL) as requests:
        requests.connection.execute("DELETE FROM requests")
        yield requests


@pytest.fixture
def topic():
    name = f"test.{uuid.uuid4()}"
    admin = AdminClient(CLIENT)
    admin.create_topics([NewTopic(name, 6, 1)])[name].result(10)
    yield name
    admin.delete_topics([name])[name].result(10)


def run_id(event):
    return f"1-{uuid.uuid4().hex[:8]}"


def messages(topic, count):
    """Waits for `count` messages, and a moment more for one that should not be there."""
    consumer = Consumer({**CLIENT, "group.id": topic, "auto.offset.reset": "earliest"})
    consumer.subscribe([topic])
    found, deadline = [], time.time() + 20
    while time.time() < deadline:
        message = consumer.poll(0.2)
        # A message without a value is false.
        if message is not None and not message.error():
            found.append(message)
            if len(found) == count:
                deadline = min(deadline, time.time() + 1)
    consumer.close()
    return found


@pytest.fixture
def published(gateway, monkeypatch):  # noqa: F811
    """The command, with a list in the place of Kafka."""
    found = []

    class FakeQueue:
        error = None

        def __init__(self, servers):
            pass

        def publish(self, event):
            if FakeQueue.error:
                raise FakeQueue.error
            found.append(event)

    monkeypatch.setattr(cli, "TaskQueue", FakeQueue)
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL or "unused")
    found_queue = FakeQueue
    monkeypatch.setattr("sys.argv", ["platform-agent", "source", "--repo", "me/app", "--once"])
    return found, found_queue


def issue(number, **fields):
    return {**ISSUE, "number": number, "state": "OPEN", **fields}


@needs_postgres
def test_an_approved_issue_is_published_once(gateway, requests, published, capsys):  # noqa: F811
    events, _ = published
    gateway.approved = [issue(12), issue(13, title="Another")]
    for _ in range(3):
        cli.main()
    assert [event.task_key for event in events] == [task_key("me/app", 12), task_key("me/app", 13)]
    assert events[0].author == "me"
    assert events[0].agent == "coder"
    assert events[0].text == "# Explain how to run\n\nAdd a section to the README."
    assert requests.state(events[0].request_id) == ("waiting", 0)
    assert capsys.readouterr().out.count("Published: github me/app 12 for 'coder': Explain how to run") == 1
    # Not even after it ended, while it is still open.
    requests.end(requests.start(events[0].request_id, events[0].task_key, "1-a"), "finished")
    cli.main()
    assert len(events) == 2


@needs_postgres
def test_an_issue_that_is_not_approved_is_never_published(gateway, requests, published, capsys):  # noqa: F811
    """The label is a filter of GitHub, and is checked again here."""
    events, _ = published
    gateway.approved = [
        issue(1, user={"login": "stranger"}),
        issue(2, user=None),
        issue(3, labels=["bug"]),
        issue(4, state="CLOSED"),
        issue(5),
    ]
    cli.main()
    assert [event.task_key for event in events] == [task_key("me/app", 5)]
    output = capsys.readouterr().out
    assert "Refused: issue #1 was opened by stranger, not by me" in output
    assert "Refused: issue #3 does not have the label 'agent'" in output
    assert requests.connection.execute("SELECT count(*) FROM requests").fetchone() == (1,)


@needs_postgres
def test_a_queue_that_is_not_running_does_not_lose_the_request(gateway, requests, published):  # noqa: F811
    events, queue = published
    queue.error = TemporaryError("Kafka is down")
    with pytest.raises(SystemExit, match="Kafka is down"):
        cli.main()
    # The label can be gone, but the request was approved. The worker checks the issue again.
    gateway.approved = []
    queue.error = None
    cli.main()
    assert len(events) == 1


@needs_postgres
def test_the_process_goes_on_after_a_service_fails(gateway, requests, published, monkeypatch, capsys):  # noqa: F811
    events, queue = published
    queue.error = TemporaryError("Kafka is down")
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        queue.error = None
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", sleep)
    monkeypatch.setattr("sys.argv", ["platform-agent", "source", "--repo", "me/app", "--every", "30"])
    cli.main()
    output = capsys.readouterr().out
    assert "Warning: Kafka is down. Trying again in 30 seconds." in output
    assert output.endswith("Stopped. The next start goes on from here.\n")
    assert sleeps == [30, 30, 30]
    assert len(events) == 1


@needs_postgres
def test_what_did_not_end_can_be_published_again(gateway, requests, published):  # noqa: F811
    """The volume of Kafka was deleted."""
    events, _ = published
    gateway.approved = [issue(1), issue(2), issue(3)]
    cli.main()
    first, second, _ = events
    requests.end(requests.start(first.request_id, first.task_key, "1-a"), "finished")
    requests.start(second.request_id, second.task_key, "1-a")
    cli.sys.argv.append("--publish-again")
    cli.main()
    assert events[3:] == events[1:3]


def test_a_dry_run_only_shows_the_issues(gateway, published, monkeypatch, capsys):  # noqa: F811
    events, _ = published
    monkeypatch.setattr(cli, "open_requests", lambda url: pytest.fail("it opened the database"))
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    gateway.approved = [issue(12), issue(1, user={"login": "stranger"})]
    cli.main()
    output = capsys.readouterr().out
    assert "Approved: github me/app 12 for 'coder': Explain how to run" in output
    assert "Refused: issue #1 was opened by stranger" in output
    assert events == []


def test_the_token_of_the_source_cannot_write(gateway, published, monkeypatch):  # noqa: F811
    asked = []

    def token(env, repo, permissions=None):
        asked.append(permissions)
        return "ghs_test"

    monkeypatch.setattr(cli, "installation_token", token)
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    cli.main()
    assert asked == [{"issues": "read"}]


@needs_postgres
def test_the_source_records_how_the_pull_requests_ended(gateway, requests, published, monkeypatch, capsys):  # noqa: F811
    asked = []
    token = cli.installation_token

    def remember(env, repo, permissions):
        asked.append(permissions)
        return token(env, repo, permissions=permissions)

    monkeypatch.setattr(cli, "installation_token", remember)
    monkeypatch.setattr(cli, "open_writes", open_writes)
    gateway.approved = []
    with open_writes(DATABASE_URL) as writes:
        writes.connection.execute("DELETE FROM github_writes")
        writes.connection.execute("DELETE FROM pull_request_states")
        record = WriteRecorder(lambda: nullcontext(writes), "me/app", run_id="1-a")
        for number in (50, 51, 52, 53):
            record.done(record.start(Write("pull request", f"b{number}")), "", number)

        def states():
            query = "SELECT number, state FROM pull_request_states"
            return dict(writes.connection.execute(query).fetchall())

        gateway.pull_states = {
            50: {"state": "closed", "merged": True},
            51: {"state": "closed", "merged": False},
            52: {"state": "open", "merged": False},
        }
        cli.main()
        assert states() == {50: "merged", 51: "closed", 52: "open", 53: "unknown"}
        assert "nobody knows how the pull request #53 ended" in capsys.readouterr().out
        # The token of the issues still cannot read them.
        assert asked == [{"issues": "read"}, {"pull_requests": "read"}]

        # Nothing is asked again so soon.
        assert writes.pull_requests_to_check("Me/App") == []
        writes.connection.execute("UPDATE pull_request_states SET checked_at = now() - interval '1 hour'")
        assert sorted(writes.pull_requests_to_check("me/app")) == [52, 53]
        writes.connection.execute("UPDATE pull_request_states SET checked_at = now() - interval '2 days'")
        assert sorted(writes.pull_requests_to_check("me/app")) == [51, 52, 53]

        # GitHub is down. The issues were read, and what was known stays.
        gateway.failing_tool, gateway.tool_errors = (
            "pull_request_read",
            ["GET https://api.github.com/x: 503 Down []"],
        )
        cli.main()
        assert "the pull requests were not checked" in capsys.readouterr().out
        assert states() == {50: "merged", 51: "closed", 52: "open", 53: "unknown"}


def test_a_wrong_time_is_refused(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["platform-agent", "source", "--every", "0"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "at least 10" in capsys.readouterr().err


def test_an_answer_goes_to_the_issue(gateway):  # noqa: F811
    source = cli._github_source(dict(os.environ), "me/app", "coder")
    (event,) = source.read_requests()
    source.reply(RequestEvent.from_json(event.to_json()), "Done.")
    assert gateway.comments == [("Bearer ghs_comment", "Done.")]
    other = event.model_copy(update={"task_key": make_task_key("github", "me/other", "12")})
    with pytest.raises(Refused, match="is not from me/app"):
        source.reply(other, "Done.")


class OneRequest:
    """A source, without GitHub."""

    def __init__(self, count=1):
        self.ids = [str(uuid.uuid4()) for _ in range(count)]

    def read_requests(self):
        for id_ in self.ids:
            yield RequestEvent(
                version=1,
                source="test",
                request_id=id_,
                task_key="same",
                author="me",
                text="ção",
                agent="coder",
            )

    def reply(self, event, text):
        pass


@needs_kafka
@needs_postgres
def test_kafka_has_the_requests_of_an_issue_in_order(requests, topic):
    source = OneRequest(5)
    take_requests(source, requests, TaskQueue(KAFKA, topic).publish, run_id)
    found = messages(topic, 5)
    assert [json.loads(message.value())["request_id"] for message in found] == source.ids
    assert {message.key() for message in found} == {b"same"}
    assert len({message.partition() for message in found}) == 1
    assert RequestEvent.from_json(found[0].value()).text == "ção"


@needs_kafka
@needs_postgres
def test_a_stop_in_the_middle_never_loses_the_request(requests, topic):
    """It stops after Kafka has the message and before Postgres knows it."""
    source, queue = OneRequest(), TaskQueue(KAFKA, topic)

    def publish_and_stop(event):
        queue.publish(event)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        take_requests(source, requests, publish_and_stop, run_id)
    with open_requests(DATABASE_URL) as after_a_restart:
        for _ in range(2):
            take_requests(source, after_a_restart, TaskQueue(KAFKA, topic).publish, run_id)
        # A copy, which the worker recognizes by its id.
        found = [RequestEvent.from_json(message.value()) for message in messages(topic, 2)]
        assert len(found) == 2
        assert found[0] == found[1]
        attempt = after_a_restart.start(found[0].request_id, found[0].task_key, "1-a")
        after_a_restart.end(attempt, "finished")
        assert after_a_restart.start(found[1].request_id, found[1].task_key, "1-a") is None


@needs_postgres
def test_two_processes_do_not_publish_the_same_request(requests):
    take_requests(OneRequest(2), requests, lambda event: None, run_id)
    requests.publish_again()
    published = []

    def publish(event):
        published.append(event)
        if len(published) == 1:
            with open_requests(DATABASE_URL) as other:
                assert other.publish_next(publish).request_id != event.request_id
                assert other.publish_next(publish) is None

    requests.publish_next(publish)
    assert len(published) == 2


def test_a_kafka_that_is_not_running_is_explained(monkeypatch):
    monkeypatch.setattr("platform_agent.task_queue.PUBLISH_SECONDS", 1)
    (event,) = OneRequest().read_requests()
    with pytest.raises(ServiceError, match="Is it running?"):
        TaskQueue("127.0.0.1:1").publish(event)
