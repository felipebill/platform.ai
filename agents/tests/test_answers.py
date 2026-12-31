"""The answer to a plan in the pages, and the run that goes on in a worker.

The tests need TEST_DATABASE_URL and TEST_REDIS_URL. The CI sets them.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from platform_agent import cli, worker
from platform_agent.approvals import read_plans
from platform_agent.cancellations import open_cancellations
from platform_agent.errors import NotWaitingError, TemporaryError
from platform_agent.github import task_key
from platform_agent.graph import new_run_id
from platform_agent.runs import open_runs
from test_approval import PLAN, code, waiting  # noqa: F401 - a fixture
from test_checkpoints import DATABASE_URL, continue_run, saved  # noqa: F401 - a fixture
from test_gates import APPROVE, CODE, REVIEW, code_of, make
from test_locks import REDIS_URL, client  # noqa: F401 - a fixture
from test_pipeline import NOTHING, pipelines  # noqa: F401 - a fixture
from test_review import CORRECTION, REJECTED
from test_run import PROPOSAL, gateway, read  # noqa: F401 - a fixture
from test_source import requests  # noqa: F401 - a fixture
from test_worker import without_waiting, work  # noqa: F401 - fixtures

pytestmark = [
    pytest.mark.skipif(not (DATABASE_URL and REDIS_URL), reason="a service is not set"),
    pytest.mark.parametrize("saved", ["postgres"], indirect=True),
]


class Pages:
    """What the pages and one worker do, with a list in the place of Kafka."""

    def __init__(self, run_id, save_answer, monkeypatch):
        self.run_id = run_id
        self.save_answer = save_answer
        self.monkeypatch = monkeypatch
        self.queue = []
        self.is_down = False

    def publish(self, event):
        if self.is_down:
            raise TemporaryError("Kafka does not answer")
        self.queue.append(event)

    def answer(self, plan, *, approved=True, text=""):
        return self.save_answer(self.run_id, plan, approved=approved, text=text)

    def work(self):
        """A worker takes the next task. It is another process, so it only knows the saved state."""
        event = self.queue.pop(0)
        results = []

        class OneTask:
            def __init__(self, run, reject, stop, **_):
                self.run = run

            def work(self):
                results.append(self.run(event))

        self.monkeypatch.setattr(cli, "Worker", OneTask)
        self.monkeypatch.setattr("sys.argv", ["platform-agent", "worker"])
        cli.main()
        assert results == [True]

    def plans(self):
        with open_runs(DATABASE_URL, lambda keys: ()) as runs:
            return [plan for plan in read_plans(runs) if plan.run.id == self.run_id]

    def state(self):
        with open_runs(DATABASE_URL, lambda keys: ()) as runs:
            return runs.find(self.run_id)[0].state


@pytest.fixture
def page(waiting, client, monkeypatch):  # noqa: F811
    return open_pages(waiting, client, monkeypatch)


def open_pages(waiting, client, monkeypatch):  # noqa: F811
    client.delete(f"platform:lock:{task_key('me/app', 12)}")
    monkeypatch.setenv("PLATFORM_REDIS_URL", REDIS_URL)
    monkeypatch.setenv("PLATFORM_USER", "ana")
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    monkeypatch.setattr(worker, "RETRY_SECONDS", 0.05)
    with psycopg.connect(DATABASE_URL) as connection:
        # What another test left would be published before.
        connection.execute("DELETE FROM requests")
    served = []
    monkeypatch.setattr(cli.api, "create_app", lambda *settings: settings)
    monkeypatch.setattr(cli.api, "serve", lambda app, port, address: served.append(app))
    cli.serve_ui(dict(os.environ), 4100)
    found = Pages(waiting, served[0][4], monkeypatch)

    class FakeQueue:
        def __init__(self, servers, topic="agent.tasks"):
            pass

        def publish(self, event):
            found.publish(event)

        def publish_failed(self, *_, **__):
            pass

    monkeypatch.setattr(cli, "TaskQueue", FakeQueue)
    return found


def decision(run_id):
    with psycopg.connect(DATABASE_URL) as connection:
        query = "SELECT content FROM conversation_events WHERE run_id = %s AND kind = 'decision'"
        return [content for (content,) in connection.execute(query, (run_id,))]


def test_an_approval_continues_in_a_worker(gateway, page):  # noqa: F811
    [plan] = page.plans()
    assert (plan.code, plan.summary, plan.answer) == (code(gateway), PLAN["summary"], None)
    assert [file.path for file in plan.files] == ["README.md"]

    page.answer(plan.code, text="Keep it short.")
    assert page.state() == "waiting"
    page.work()
    assert page.state() == "finished"
    assert len(gateway.pulls) == 1
    assert "Note of the person who approved it: Keep it short." in gateway.prompts[0]

    # The issue has the answer, but not the name of the user of the computer.
    comment = gateway.conversation[1]
    assert comment["body"].startswith(f"## ✅ Answer to the plan `{plan.code}`\n\n**Approved** in")
    assert "> Keep it short." in comment["body"]
    assert "ana" not in comment["body"]
    assert f"[approved by the owner of the repository]({comment['html_url']})" in gateway.pulls[0]["body"]
    [saved_decision] = decision(page.run_id)
    assert (saved_decision["author"], saved_decision["place"]) == ("ana", "127.0.0.1:4100")

    [answered] = page.plans()
    assert (answered.answer.approved, answered.answer.by) == (True, "ana")


def test_a_rejection_asks_for_another_plan(gateway, page):  # noqa: F811
    first = code(gateway)
    gateway.plan_answers = [read("README.md"), PLAN]
    page.answer(first, approved=False, text="Use another title.")
    page.work()
    assert page.state() == "waiting for a person"
    second = code(gateway)
    assert second != first
    assert "Use another title." in gateway.plan_requests[-1]["messages"][-3]["content"]
    # The one that waits comes first.
    assert [(plan.code, bool(plan.answer)) for plan in page.plans()] == [(second, False), (first, True)]
    # The same request goes to the queue again.
    page.answer(second)
    page.work()
    assert page.state() == "finished"


def test_many_answers_have_the_effect_of_one(gateway, page):  # noqa: F811
    plan = code(gateway)
    with ThreadPoolExecutor(8) as threads:
        answers = list(threads.map(lambda n: page.answer(plan, approved=n % 2 == 0, text=str(n)), range(8)))
    assert len(set(answers)) == 1
    assert len(page.queue) == 1
    page.work()
    # Also after the run ended.
    assert page.answer(plan, approved=False, text="Too late") == answers[0]
    assert page.queue == []


def test_an_answer_needs_a_run_that_waits_for_it(gateway, page):  # noqa: F811
    with pytest.raises(NotWaitingError, match="newer plan"):
        page.answer("00000000")
    with open_cancellations(DATABASE_URL) as cancellations:
        cancellations.add(page.run_id, "ana")
    with pytest.raises(NotWaitingError, match="does not wait"):
        page.answer(code(gateway))
    assert page.queue == []
    assert page.plans() == []


def test_without_kafka_the_answer_is_saved(gateway, page, monkeypatch):  # noqa: F811
    page.is_down = True
    page.answer(code(gateway))
    assert page.state() == "waiting"
    # The terminal continues it too, with the same answer.
    continue_run(monkeypatch, page.run_id)
    assert page.state() == "finished"
    assert len(gateway.pulls) == 1


def test_the_answer_is_commented_once(gateway, page):  # noqa: F811
    # The comment was written, but the answer of GitHub got lost.
    gateway.interrupt = ("add_issue_comment", "502 Bad gateway")
    page.answer(code(gateway))
    page.work()
    assert page.state() == "finished"
    assert sum("Answer to the plan" in comment["body"] for comment in gateway.conversation) == 1


def test_an_issue_that_changed_stops_the_run(gateway, page):  # noqa: F811
    gateway.issue["body"] = "Something else"
    page.answer(code(gateway))
    page.work()
    assert page.state() == "failed"
    assert gateway.writes == []


def test_a_task_of_the_queue_waits_for_its_plan(
    gateway,  # noqa: F811
    saved,  # noqa: F811
    work,  # noqa: F811
    requests,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """With another pipeline in the file of options, as the workers have no `--plan`."""
    (tmp_path / "flow.yaml").write_text("pipeline: with-plan")
    monkeypatch.setattr(cli, "FLOW_FILE", tmp_path / "flow.yaml")
    # Its own id, because its checkpoints stay in the database.
    run_id = new_run_id(12)
    requests.connection.execute("UPDATE requests SET run_id = %s", (run_id,))
    gateway.plan_answers = [read("README.md"), PLAN]
    cli.main()
    assert cli.results == [True]
    assert requests.state(work.request_id) == ("waiting for a person", 1)
    assert gateway.prompts == gateway.writes == []

    served = []
    monkeypatch.setattr(cli.api, "create_app", lambda *settings: settings)
    monkeypatch.setattr(cli.api, "serve", lambda app, port, address: served.append(app))
    cli.serve_ui(dict(os.environ), 4100)
    # What the source published is not another run.
    cli.queue.sent.clear()
    served[0][4](run_id, code(gateway), approved=True, text="")
    assert [event.request_id for event in cli.queue.sent] == [work.request_id]
    cli.main()
    assert requests.state(work.request_id)[0] == "finished"
    assert len(gateway.pulls) == 1


@pytest.fixture
def change(gateway, saved, client, monkeypatch, pipelines, capsys):  # noqa: F811
    """A change that waits for a person, with the pages open."""
    pipelines(make(CODE, REVIEW, APPROVE))
    gateway.review_answers = [REJECTED]
    gateway.answers = [read("README.md"), PROPOSAL, NOTHING]
    cli.main()
    run_id = re.search(r"^Run (12-[0-9a-f]{8})\.", capsys.readouterr().out, re.MULTILINE)[1]
    return open_pages(run_id, client, monkeypatch)


def test_a_change_is_rejected_and_then_approved_in_the_pages(gateway, change):  # noqa: F811
    [question] = change.plans()
    assert (question.kind, question.code, question.title) == ("change", code_of(gateway), PROPOSAL["title"])
    assert [file.path for file in question.files] == ["README.md"]
    assert "+Run `python src/app.py`." in question.changes[0].diff
    # The person decides with what the review left open.
    assert "does not install" in question.problems[0].reason

    gateway.answers = [read("README.md"), CORRECTION]
    change.answer(question.code, approved=False, text="Use uv.")
    change.work()
    assert change.state() == "waiting for a person"
    newer, answered = change.plans()
    assert newer.reply == "Correct the command."
    assert "+Run `uv run src/app.py`." in newer.changes[0].diff
    assert (answered.code, answered.title, answered.changes) == (question.code, PROPOSAL["title"], [])
    with pytest.raises(NotWaitingError, match="newer change"):
        change.answer("00000000")

    change.answer(newer.code)
    change.work()
    assert change.state() == "finished"
    assert len(gateway.pulls) == 1
    assert "Answer to the change" in gateway.conversation[-1]["body"]


def test_the_terminal_gives_the_same_answers(gateway, change, monkeypatch, capsys):  # noqa: F811
    def command(*words):
        monkeypatch.setattr("sys.argv", ["platform-agent", *words])
        cli.main()
        return capsys.readouterr().out

    first = code_of(gateway)
    with pytest.raises(SystemExit, match="nothing with the code 00000000 waits"):
        command("approve", "00000000")
    with pytest.raises(SystemExit, match="needs a reason"):
        command("reject", first, " ")
    gateway.answers = [read("README.md"), CORRECTION]
    said = command("reject", first, "Use uv.")
    assert f"The change {first} is rejected." in said
    assert "a worker continues it" in said
    # The first answer is the one that counts.
    assert "already had an answer" in command("approve", first)
    change.work()

    change.is_down = True
    said = command("approve", code_of(gateway))
    assert "is in the queue" not in said
    assert f"platform-agent continue {change.run_id}" in said
    continue_run(monkeypatch, change.run_id)
    assert len(gateway.pulls) == 1
    [_, last] = decision(change.run_id)
    assert (last["place"], last["of"], last["approved"]) == ("a terminal", "change", True)
