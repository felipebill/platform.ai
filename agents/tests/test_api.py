"""The local API, with a real server, because the rules are about what a browser sends.

They need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import http.client
import json
import shutil
import threading
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
import uvicorn
from platform_agent import api, cli
from platform_agent.answers import Answer
from platform_agent.cancellations import open_cancellations
from platform_agent.continuing import Continued
from platform_agent.conversation import Event, open_conversations
from platform_agent.definitions import load_named_agent
from platform_agent.errors import AgentError, NotWaitingError, ServiceError
from platform_agent.github import task_key
from platform_agent.graph import open_checkpoints
from platform_agent.guardrails import MAX_COST
from platform_agent.hiding import hide_secrets
from platform_agent.history import open_history
from platform_agent.log import context
from platform_agent.pauses import open_pauses
from platform_agent.run_attempts import open_run_attempts, worker_name
from platform_agent.runs import open_runs
from platform_agent.spending import open_model_calls
from platform_agent.tokens import Tokens
from platform_agent.writes import open_writes
from test_checkpoints import DATABASE_URL
from test_locks import event
from test_run import SIMPLE

pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")

KEY = "sk-virtual-coder"
PLAN = "1f3a9c07"
TABLES = (
    "runs", "pipeline_versions", "step_visits", "requests", "model_calls", "cancellations", "github_writes",
    "run_times", "conversation_events", "pull_request_states", "pauses", "run_attempts",
)  # fmt: skip


class Server:
    """The API on a free port, and the records that it reads."""

    def __init__(self, history, calls, cancellations, writes, events):
        self.history = history
        self.calls = calls
        self.cancellations = cancellations
        self.requests = cancellations.requests
        self.writes = writes
        self.events = events
        # The tasks that somebody is working on. None when nobody knows.
        self.held = set()
        self.database_url = DATABASE_URL
        # What the page sent, without the plans of a run.
        self.answers = []

    def save_answer(self, run_id, code, *, approved, text):
        if code != PLAN:
            raise NotWaitingError("there is a newer plan")
        self.answers.append((run_id, approved, text))
        return Answer(code, run_id, approved, text, "me", "here", datetime.now(UTC))

    def set_pause(self, is_paused):
        with open_pauses(self.database_url) as pauses:
            (pauses.start if is_paused else pauses.end)(f"ana {KEY}")
            return pauses.find()

    def continue_run(self, run_id, stop):
        if self.answers:
            raise NotWaitingError(f"the key {KEY} has no budget")
        self.answers.append((run_id, stop))
        return Continued(True)

    def send(self, body, path="/api/runs/12-a/answer", **headers):
        """What the page does when the person presses the button."""
        headers = {"Sec_Fetch_Site": "same-origin", "Content_Type": "application/json", **headers}
        sent = {name: value for name, value in headers.items() if value is not None}
        return self.ask(path, "POST", body if isinstance(body, str) else json.dumps(body), **sent)

    def ask(self, path, method="GET", body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        connection.request(method, path, body, headers=headers)
        answer = connection.getresponse()
        self.headers = answer.headers
        self.text = answer.read().decode()
        connection.close()
        return answer.status

    def get(self, path):
        assert self.ask(path) == 200, self.text
        return json.loads(self.text)

    def add(self, number, *steps, dry_run=False, finished=False):
        """A run that a person started, with the state of each step."""
        run_id = f"{number}-a"
        self.history.start_run(run_id, "me/app", number, "coder", SIMPLE, dry_run=dry_run)
        for step, state in steps:
            visit = self.history.start_step(run_id, step)
            if state != "running":
                self.history.end_step(visit, state, 1, "GitHub is down" if state == "failed" else "")
        if finished:
            self.history.finish_run(run_id)
        return run_id

    def add_request(self, number, state="waiting", reason=""):
        """A run of the workers."""
        found = event(f"r{number}", task_key("me/app", number))
        self.requests.add(found, f"{number}-a")
        if state != "waiting":
            attempt = self.attempt = self.requests.start(found.request_id, found.task_key, "unused")
            if state != "running":
                self.requests.end(attempt, state, reason)
        return f"{number}-a"

    def say(self, kind, cost=None, **content):
        """One event of the conversation of the run 12-a."""
        self.events.append(Event("12-a", "code", "coder", "me", "me/app", kind, content, cost=cost))

    def messages(self, **query):
        return self.get(f"/api/runs/12-a/messages?{urllib.parse.urlencode(query)}")

    def state(self, run_id):
        return self.get(f"/api/runs/{run_id}")["run"]["state"]


@pytest.fixture
def pages(tmp_path):
    """What the build of `ui/` leaves, and a file next to it that nobody can read."""
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<title>platform.ai</title>")
    (folder / "assets" / "index.js").write_text("start()")
    (tmp_path / "secret.txt").write_text("a secret")
    return folder


@pytest.fixture
def server(pages, tmp_path):
    with (
        open_history(DATABASE_URL) as history,
        open_model_calls(DATABASE_URL) as calls,
        open_cancellations(DATABASE_URL) as cancellations,
        open_writes(DATABASE_URL) as writes,
        open_checkpoints(DATABASE_URL),
        open_pauses(DATABASE_URL),
        open_run_attempts(DATABASE_URL),
        open_conversations(DATABASE_URL) as events,
    ):
        for table in TABLES:
            history.connection.execute(f"DELETE FROM {table}")  # noqa: S608
        found = Server(history, calls, cancellations, writes, events)
        # A copy of the real ones, so that a test can change them.
        found.definitions = Path(shutil.copytree(cli.DEFINITIONS_DIR, tmp_path / "definitions"))

        def find_held(keys):
            return None if found.held is None else found.held & set(keys)

        with api.listen(0) as listener:
            found.port = listener.getsockname()[1]
            app = api.create_app(
                lambda: open_runs(found.database_url, find_held),
                lambda text: hide_secrets(text, [KEY]),
                found.port,
                pages,
                found.save_answer,
                found.continue_run,
                found.definitions,
                found.set_pause,
            )
            running = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
            thread = threading.Thread(target=running.run, args=([listener],))
            thread.start()
            while not running.started:
                time.sleep(0.01)
            yield found
            running.should_exit = True
            thread.join()


def test_a_run_is_read_while_it_works_and_after_it_ended(server):
    server.held = {task_key("me/app", 12)}
    run_id = server.add(12, ("read", "done"), ("code", "running"))
    server.history.save_title(run_id, "Fix the login")
    found = server.get(f"/api/runs/{run_id}")
    assert found["run"].items() >= {
        "id": run_id, "repository": "me/app", "issue": 12, "title": "Fix the login", "agent": "coder",
        "state": "running", "step": "code", "finished_at": None, "pull_request": None,
    }.items()  # fmt: skip
    assert [(step["step"], step["state"]) for step in found["steps"]] == [
        ("read", "done"),
        ("code", "running"),
    ]
    assert found["steps"][0]["ended_at"]
    assert found["steps"][1]["ended_at"] is None

    server.held = set()
    server.history.end_step(server.history.start_step(run_id, "code"), "done", 1, "")
    server.history.finish_run(run_id)
    found = server.get(f"/api/runs/{run_id}")
    assert found["run"]["state"] == "finished"
    assert found["run"]["finished_at"]
    assert found["steps"][1]["attempts"] == 2


def test_each_step_has_only_its_own_calls(server):
    run_id = "12-a"
    server.history.start_run(run_id, "me/app", 12, "coder", SIMPLE, dry_run=False)
    used = {
        "read": [],
        "code": [("coder", Tokens(110, 100, 10, 50, 0), 0.25), ("coder", Tokens(220, 200, 20, 0, 0), 0.5)],
        "review": [("reviewer", Tokens(30), None)],
    }
    for step, calls in used.items():
        visit = server.history.start_step(run_id, step)
        for agent, tokens, cost in calls:
            server.calls.add(run_id, agent, "model", tokens, cost, f"version of {agent}")
        server.history.end_step(visit, "done", 1, "")
    found = server.get(f"/api/runs/{run_id}")
    names = ("agent", "version", "calls", "tokens", "input_tokens", "output_tokens", "cached_tokens", "cost")
    assert [tuple(step[name] for name in names) for step in found["steps"]] == [
        (None, None, 0, 0, None, None, None, 0),
        ("coder", "version of coder", 2, 330, 300, 30, 50, 0.75),
        # The gateway did not say more, and a zero would be wrong.
        ("reviewer", "version of reviewer", 1, 30, None, None, None, 0),
    ]
    assert (found["run"]["calls"], found["run"]["cost"]) == (3, 0.75)


@pytest.mark.parametrize(
    ("steps", "held", "state"),
    [
        ([], True, "running"),
        ([], False, "stopped"),
        ([("code", "running")], False, "stopped"),
        # Nobody knows without Redis.
        ([("code", "running")], None, "running"),
        ([("read", "done")], True, "running"),
        ([("read", "done")], False, "stopped"),
        ([("code", "failed")], False, "failed"),
        # It waits some seconds to try again.
        ([("code", "failed")], True, "running"),
        ([("code", "stopped")], False, "stopped"),
        ([("approve", "waiting")], False, "waiting for a person"),
    ],
)
def test_the_state_of_a_run_that_a_person_started(server, steps, held, state):
    server.held = {task_key("me/app", 12)} if held else held if held is None else set()
    run_id = server.add(12, *steps)
    found = server.get(f"/api/runs/{run_id}")
    assert found["run"]["state"] == state
    assert found["run"]["reason"] == ("GitHub is down" if state == "failed" else "")
    if steps:
        # Never a step that works in a run that does not, nor the contrary.
        assert (found["steps"][-1]["state"] == "running") <= (state == "running")
        assert (found["steps"][-1]["state"] == "failed") <= (state == "failed")


def test_nobody_knows_if_a_dry_run_stopped(server):
    """It takes no lock."""
    assert server.state(server.add(12, ("code", "running"), dry_run=True)) == "running"


@pytest.mark.parametrize("state", ["waiting", "running", "finished", "failed", "waiting for a person"])
def test_the_state_of_a_run_of_the_workers(server, state):
    server.held = {task_key("me/app", 12)} if state == "running" else set()
    run = server.get(f"/api/runs/{server.add_request(12, state, 'no budget')}")["run"]
    assert (run["state"], run["repository"], run["issue"]) == (state, "me/app", 12)
    assert run["title"]
    assert bool(run["finished_at"]) == (state == "finished")
    assert run["reason"] == ("no budget" if state == "failed" else "")


def test_a_worker_that_disappeared_left_its_run_stopped(server):
    assert server.state(server.add_request(12, "running")) == "stopped"


def wait_for_the_next_attempt(server, number, ago=0):
    """The first attempt failed, and the worker released the lock."""
    run_id = server.add_request(number, "running")
    visit = server.history.start_step(run_id, "code")
    server.history.end_step(visit, "failed", 1, "GitHub is down")
    attempt = server.attempt
    server.requests.try_again(attempt, 30 - ago, "GitHub is down")
    return run_id, attempt


def test_a_run_between_two_attempts_does_not_need_a_person(server):
    run_id, attempt = wait_for_the_next_attempt(server, 12)
    found = server.get(f"/api/runs/{run_id}")
    run = found["run"]
    assert (run["state"], run["reason"]) == ("trying again", "GitHub is down")
    assert (run["retry"]["attempt"], run["retry"]["max_attempts"]) == (2, 3)
    assert 0 < (datetime.fromisoformat(run["retry"]["at"]) - datetime.now(UTC)).total_seconds() <= 30
    assert found["stop"] is None
    assert server.get("/api/runs?state=trying%20again")["counts"]["trying again"] == 1

    server.held = {attempt.task_key}
    server.requests.start(attempt.request_id, attempt.task_key, "unused")
    run = server.get(f"/api/runs/{run_id}")["run"]
    assert (run["state"], run["reason"], run["retry"]) == ("running", "", None)


def test_a_worker_that_disappeared_between_two_attempts_left_its_run_stopped(server):
    run_id, _ = wait_for_the_next_attempt(server, 12, ago=50)
    assert server.state(run_id) == "stopped"


def test_the_end_of_the_run_comes_before_the_next_attempt(server):
    run_id, attempt = wait_for_the_next_attempt(server, 12)
    server.requests.end(attempt, "failed", "no budget")
    run = server.get(f"/api/runs/{run_id}")["run"]
    assert (run["state"], run["reason"], run["retry"]) == ("failed", "no budget", None)


def test_a_person_continues_what_the_workers_left(server):
    run_id = server.add_request(12, "failed", "no budget")
    server.add(12, ("code", "running"))
    server.held = {task_key("me/app", 12)}
    assert server.state(run_id) == "running"
    server.history.finish_run(run_id)
    assert server.state(run_id) == "finished"


def test_a_cancelled_run_has_no_step_that_works(server):
    run_id = server.add(12, ("code", "running"))
    server.cancellations.add(run_id, "maria")
    found = server.get(f"/api/runs/{run_id}")
    assert (found["run"]["state"], found["steps"][0]["state"]) == ("cancelled", "cancelled")
    # It is a user of the computer.
    assert "maria" not in server.text


def test_the_list_starts_with_what_needs_a_person(server):
    server.add(1, finished=True)
    server.add(2, ("approve", "waiting"))
    server.add_request(3)
    server.add(4, ("code", "failed"))
    server.add(5, ("approve", "waiting"))
    found = server.get("/api/runs")
    assert [run["id"] for run in found["runs"]] == ["5-a", "2-a", "4-a", "3-a", "1-a"]
    assert found["counts"] == {
        "waiting for a person": 2, "failed": 1, "stopped": 0, "trying again": 0, "running": 0, "waiting": 1,
        "finished": 1, "cancelled": 0,
    }  # fmt: skip
    found = server.get("/api/runs?state=waiting%20for%20a%20person&limit=1")
    assert [run["id"] for run in found["runs"]] == ["5-a"]
    assert found["counts"]["finished"] == 1


def test_a_run_has_its_pull_request(server):
    run_id = server.add(12, finished=True)
    values = {"run_id": run_id, "step": "publish", "agent": "coder", "repository": "me/app", "key": ""}
    values["attempt_id"] = None
    number = server.writes.start({**values, "kind": "pull request", "target": "b", "pull_request": None})
    server.writes.end(number, "done", "https://github.com/me/app/pull/50", "", 50)
    assert server.get(f"/api/runs/{run_id}")["run"]["pull_request"] == 50


def test_a_run_has_the_steps_of_its_pipeline(server):
    run_id = server.add(12, ("read", "done"))
    found = server.get(f"/api/runs/{run_id}")["pipeline"]
    assert (found["name"], found["version"]) == ("simple", SIMPLE.version)
    kinds = {step["name"]: step["kind"] for step in found["steps"]}
    assert kinds == {
        "read": "code",
        "code": "model",
        "check": "code",
        "review": "model",
        "publish": "code",
    }


def test_an_older_run_has_the_steps_of_before_the_files(server):
    run_id = server.add(12, ("read", "done"))
    server.history.connection.execute("UPDATE runs SET pipeline_version = NULL WHERE run_id = %s", (run_id,))
    found = server.get(f"/api/runs/{run_id}")["pipeline"]
    assert (found["name"], found["version"]) == (None, None)
    assert "approve" in [step["name"] for step in found["steps"]]


def test_no_key_or_token_appears(server):
    run_id = server.add(12, ("read", "done"))
    server.history.save_title(run_id, f"Use {KEY}")
    server.history.end_step(server.history.start_step(run_id, "code"), "failed", 1, "ghp_" + "a" * 36)
    for path in ("/api/runs", f"/api/runs/{run_id}"):
        server.get(path)
        assert "[hidden]" in server.text
        assert KEY not in server.text
        assert "ghp_" not in server.text


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "evil.example:{port}"},
        {"Host": "127.0.0.1"},
        {"Host": "127.0.0.1.evil.example:{port}"},
        {"Sec_Fetch_Site": "cross-site"},
        # Another port of this machine.
        {"Sec_Fetch_Site": "same-site"},
        {"Sec_Fetch_Site": "same-site", "Origin": "http://127.0.0.1:{port}"},
        {"Origin": "https://evil.example"},
        {"Origin": "http://127.0.0.1:1"},
        {"Origin": "null"},
    ],
)
def test_a_request_of_another_site_is_refused(server, headers):
    run_id = server.add(12)
    headers = {name: value.format(port=server.port) for name, value in headers.items()}
    for path in ("/api/runs", f"/api/runs/{run_id}", "/api/openapi.json", "/nothing"):
        assert server.ask(path, **headers) == 403
        assert run_id not in server.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Host": "localhost:{port}"},
        {"Sec_Fetch_Site": "same-origin"},
        {"Sec_Fetch_Site": "none"},
        {"Origin": "http://127.0.0.1:{port}"},
        {"Host": "localhost:{port}", "Origin": "http://localhost:{port}"},
    ],
)
def test_our_own_address_is_accepted(server, headers):
    assert server.ask("/api/runs", **{k: v.format(port=server.port) for k, v in headers.items()}) == 200
    # Another site cannot read the answer or show it in a frame, and nothing keeps it.
    assert server.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "frame-ancestors 'none'" in server.headers["Content-Security-Policy"]
    assert server.headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in server.headers


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_no_method_changes_a_run(server, method):
    run_id = server.add(12)
    headers = {"Sec_Fetch_Site": "same-origin", "Content_Type": "application/json"}
    for path in ("/api/runs", f"/api/runs/{run_id}", "/api/plans"):
        assert server.ask(path, method, "{}", **headers) == 405


def test_the_database_refuses_a_change():
    with open_runs(DATABASE_URL, lambda keys: None) as runs:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            runs.connection.execute("DELETE FROM runs")
        runs.connection.rollback()


def test_what_does_not_exist_is_explained(server):
    assert server.ask("/api/runs/12-nothing") == 404
    assert "there is no run 12-nothing" in server.text
    assert server.ask("/api/runs/12%00") == 422
    assert server.ask("/api/runs?state=lost") == 422
    assert server.ask("/api/nothing") == 404


def test_the_queue_shows_what_needs_a_worker(server):
    states = ["running", "running", "waiting", "failed", "finished", "waiting for a person"]
    for number, state in enumerate(states, 1):
        server.add_request(number, state, f"the key {KEY} is wrong" if state == "failed" else "")
    server.history.start_step("1-a", "code")
    server.held = {task_key("me/app", 1)}
    found = server.get("/api/queue")
    assert [(task["issue"], task["state"]) for task in found["tasks"]] == [
        (1, "running"), (2, "stopped"), (3, "waiting"), (4, "failed"),
    ]  # fmt: skip
    running, stopped, waiting, failed = found["tasks"]
    assert (running["worker"], running["step"], running["attempts"]) == (worker_name(), "code", 1)
    assert stopped["worker"] == worker_name()
    assert (waiting["worker"], waiting["attempts"], waiting["is_published"]) == (None, 0, False)
    assert failed["reason"]
    assert KEY not in failed["reason"]
    assert [task["stop"] for task in found["tasks"]] == [None, None, None, "0-0-1"]
    assert found["knows_workers"] is True
    assert {state: count for state, count in found["counts"].items() if count} == {
        "running": 1, "stopped": 1, "waiting": 1, "failed": 1, "finished": 1, "waiting for a person": 1,
    }  # fmt: skip
    # The counts are of all of them.
    assert len(server.get("/api/queue?limit=2")["tasks"]) == 2
    assert server.get("/api/queue?limit=2")["counts"] == found["counts"]


def test_the_queue_opens_without_redis(server):
    server.add_request(1, "running")
    server.held = None
    found = server.get("/api/queue")
    assert found["knows_workers"] is False
    assert found["tasks"][0]["state"] == "running"


def test_a_task_waits_since_it_was_asked_and_not_since_kafka_has_it(server):
    server.add_request(1)
    [before] = server.get("/api/queue")["tasks"]
    server.requests.publish_next(lambda _: None)
    [after] = server.get("/api/queue")["tasks"]
    assert after["is_published"] is True
    assert after["since"] == before["since"]


def test_the_attempts_of_a_run_say_their_worker(server):
    run_id = server.add_request(12, "running")
    server.requests.try_again(server.attempt, 0, f"the key {KEY} is wrong")
    second = server.requests.start("r12", task_key("me/app", 12), "unused").record
    with context(attempt_id=str(second.id)):
        server.calls.add(run_id, "coder", "model", Tokens(10), 0.5)
    server.held = {task_key("me/app", 12)}
    names = ("number", "kind", "state", "calls", "cost")
    found = server.get(f"/api/runs/{run_id}")["attempts"]
    assert [tuple(one[name] for name in names) for one in found] == [
        (1, "worker", "failed", 0, 0),
        (2, "worker", "running", 1, 0.5),
    ]
    assert found[1]["worker"] == worker_name()
    assert found[0]["ended_at"]
    assert KEY not in found[0]["reason"]

    server.held = set()
    assert server.get(f"/api/runs/{run_id}")["attempts"][1]["state"] == "disappeared"
    # A run from before the attempts were recorded.
    assert server.get(f"/api/runs/{server.add(13)}")["attempts"] == []


def test_the_pages_are_served(server):
    for path in ("/", "/runs/12-a", "/index.html"):
        assert server.ask(path) == 200
        assert server.text == "<title>platform.ai</title>"
        assert "script-src 'self';" in server.headers["Content-Security-Policy"]
    assert server.ask("/assets/index.js") == 200
    assert "javascript" in server.headers["Content-Type"]
    # After an update, an open page can ask for a file that is gone.
    assert server.ask("/assets/old.js") == 404


@pytest.mark.parametrize("path", ["/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt"])
def test_only_the_files_of_the_pages_are_served(server, path):
    server.ask(path)
    assert "a secret" not in server.text


def test_a_link_of_another_site_opens_a_page_and_not_the_api(server):
    link = {"Sec_Fetch_Site": "cross-site", "Sec_Fetch_Mode": "navigate", "Sec_Fetch_Dest": "document"}
    assert server.ask("/runs/12-a", **link) == 200
    assert server.ask("/api/runs", **link) == 403
    assert server.ask("/", **{**link, "Sec_Fetch_Dest": "iframe"}) == 403
    assert server.ask("/", **{**link, "Host": "evil.example"}) == 403


def test_our_page_can_answer(server):
    assert server.send({"plan": PLAN, "approved": True}) == 200
    assert server.send({"plan": PLAN, "approved": False, "text": f"  Not with {KEY}  "}) == 200
    assert server.answers == [("12-a", True, ""), ("12-a", False, f"Not with {KEY}")]
    assert KEY not in server.text
    # A browser that does not send where the request comes from.
    origin = f"http://127.0.0.1:{server.port}"
    assert server.send({"plan": PLAN, "approved": True}, Sec_Fetch_Site=None, Origin=origin) == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec_Fetch_Site": "cross-site"},
        # Another port of this machine.
        {"Sec_Fetch_Site": "same-site"},
        {"Sec_Fetch_Site": "none"},
        {"Sec_Fetch_Site": "cross-site", "Sec_Fetch_Mode": "navigate", "Sec_Fetch_Dest": "document"},
        {"Sec_Fetch_Site": None, "Origin": "https://evil.example"},
        {"Sec_Fetch_Site": None, "Origin": "null"},
        {"Sec_Fetch_Site": None},
        {"Host": "evil.example"},
        # What a form can send.
        {"Content_Type": "text/plain"},
        {"Content_Type": "application/x-www-form-urlencoded"},
        {"Content_Type": None},
    ],
)
def test_another_site_cannot_answer(server, headers):
    assert server.send({"plan": PLAN, "approved": True}, **headers) == 403
    assert server.send({"stop": "1-1-0"}, "/api/runs/12-a/continue", **headers) == 403
    assert server.send({"paused": True}, "/api/pause", **headers) == 403
    assert server.answers == []
    assert server.get("/api/pause") == {"pause": None}
    assert "Access-Control-Allow-Origin" not in server.headers


@pytest.mark.parametrize(
    "body",
    [
        {"plan": PLAN},
        {"plan": PLAN, "approved": "no"},
        {"plan": PLAN, "approved": 1},
        {"plan": PLAN, "approved": False},
        {"plan": PLAN, "approved": False, "text": "  "},
        {"plan": PLAN, "approved": True, "text": "x" * 4001},
        {"plan": PLAN, "approved": True, "by": "somebody"},
        {"plan": "' OR 1=1", "approved": True},
        "not json",
    ],
)
def test_an_answer_that_is_not_clear_is_refused(server, body):
    assert server.send(body) == 422
    assert server.answers == []


def test_a_run_that_stopped_says_how_it_can_continue(server):
    server.add(12, ("read", "done"), ("publish", "failed"))
    stop = server.get("/api/runs/12-a")["stop"]
    assert stop["code"].endswith("-1-0")
    # Nothing of it was saved.
    assert "before it read the issue" in stop["problem"]
    assert (stop["max_cost"], stop["max_calls"], stop["max_seconds"]) == (2, 60, 1800)
    server.add(13, ("read", "done"), finished=True)
    assert server.get("/api/runs/13-a")["stop"] is None


def test_our_page_can_continue_a_run(server):
    path = "/api/runs/12-a/continue"
    assert server.send({"stop": "7-1-0"}, path) == 200
    assert json.loads(server.text) == {"is_new": True}
    assert server.answers == [("12-a", "7-1-0")]
    assert server.send({"stop": "7-1-0"}, path) == 409
    assert json.loads(server.text) == {"detail": "the key [hidden] has no budget"}
    for body in ({}, {"stop": ""}, {"stop": "x"}, {"stop": 1}, {"stop": "7-1-0", "more": 1}):
        assert server.send(body, path) == 422


def test_our_page_can_pause_all_the_agents(server):
    for _ in range(2):
        # The second click changes nothing.
        assert server.send({"paused": True}, "/api/pause") == 200
        found = json.loads(server.text)
        assert found["pause"]["by"] == "ana [hidden]"
        assert datetime.fromisoformat(found["pause"]["at"]).tzinfo
        assert server.get("/api/pause") == found
    for body in ({}, {"paused": "yes"}, {"paused": 1}, {"paused": True, "by": "somebody"}):
        assert server.send(body, "/api/pause") == 422
    assert server.send({"paused": False}, "/api/pause") == 200
    assert json.loads(server.text) == server.get("/api/pause") == {"pause": None}


def test_an_answer_to_an_older_plan_is_refused(server):
    assert server.send({"plan": "00000000", "approved": True}) == 409
    assert "there is a newer plan" in server.text


def test_a_conversation_is_read_in_order(server):
    server.add(12, ("read", "done"), ("code", "failed"))
    server.say("message", role="system", text="You are a coder.")
    asked = [{"id": name, "name": "read_file", "args": {"path": name}} for name in ("a", "b")]
    server.say("message", 0.25, role="assistant", text="", tool_calls=asked)
    # Tools that were asked for together finish in any order.
    server.say("tool_call", **asked[0])
    server.say("tool_call", **asked[1])
    server.say("tool_result", id="b", name="read_file", text="the text of b")
    server.say("message", 0.5, role="assistant", text="Done", tool_calls=[
        {"id": "c", "name": "Change", "args": {"title": "Fix it"}}
    ])  # fmt: skip
    server.say("error", type="AgentError", text="GitHub is down")
    found = server.messages()
    assert (found["count"], found["is_recorded"]) == (6, True)
    assert not found["has_earlier"]
    assert not found["has_later"]
    messages = found["messages"]
    # The result is inside its call.
    assert [message["number"] for message in messages] == [1, 2, 3, 4, 6, 7]
    assert [message["total_cost"] for message in messages] == [None, 0.25, 0.25, 0.25, 0.75, 0.75]
    assert [message["asked"] for message in messages] == [0, 2, 0, 0, 1, 0]
    # The run stopped before the first tool answered.
    assert [message["tools"] for message in messages[1:5]] == [
        [],
        [{"name": "read_file", "input": '{\n  "path": "a"\n}', "output": None}],
        [{"name": "read_file", "input": '{\n  "path": "b"\n}', "output": "the text of b"}],
        # The final answer has no event of its own.
        [{"name": "Change", "input": '{\n  "title": "Fix it"\n}', "output": None}],
    ]
    assert messages[-1].items() >= {"kind": "error", "text": "GitHub is down", "step": "code"}.items()


def test_a_decision_is_in_the_conversation(server):
    server.add(12, ("approve", "done"))
    url = "https://github.com/me/app/issues/12#issuecomment-1"
    server.say("decision", author="me", plan=PLAN, approved=False, text="Smaller", url=url)
    [message] = server.messages()["messages"]
    assert message["text"] == "Smaller"
    # The ones from before the pages have no place.
    decision = {"author": "me", "place": "GitHub", "of": "plan", "approved": False, "url": url}
    assert message["decision"] == decision


def test_a_long_conversation_comes_in_parts(server):
    server.add(12, ("code", "running"))
    for number in range(1, 8):
        server.say("message", role="user", text=f"text {number}")

    def part(**query):
        found = server.messages(limit=3, **query)
        assert found["count"] == 7
        numbers = [message["number"] for message in found["messages"]]
        return numbers, found["has_earlier"], found["has_later"]

    assert part() == ([1, 2, 3], False, True)
    assert part(after=3) == ([4, 5, 6], True, True)
    assert part(after=6) == ([7], True, False)
    assert part(after=7) == ([], False, False)
    assert part(before=5) == ([2, 3, 4], True, True)
    assert part(before=2) == ([1], False, True)


@pytest.mark.parametrize(
    ("search", "numbers"),
    [
        ("login", [1, 2]),  # in the text, and in the result of a tool
        ("LOGIN", [1, 2]),
        ("app.py", [2]),  # in the input of a tool, and not in the answer that asked for it
        ("100%", [5]),
        ("%", [5]),  # not a pattern
        ("_", [2]),
        ("call-1", []),  # an id is not in the page
        ("assistant", []),
        ("  a form ", [5]),
    ],
)
def test_a_conversation_is_searched(server, search, numbers):
    server.add(12, ("code", "done"))
    asked = {"id": "call-1", "name": "read_file", "args": {"path": "src/app.py"}}
    server.say("message", role="user", text="Fix the Login")
    server.say("tool_call", **asked)
    server.say("message", role="assistant", text="", tool_calls=[asked])
    server.say("tool_result", id="call-1", name="read_file", text="def login(): ...")
    final = {"id": "call-2", "name": "Change", "args": {"files": [{"text": "100% of a form"}]}}
    server.say("message", role="assistant", text="", tool_calls=[final])
    found = server.messages(search=search)
    assert [message["number"] for message in found["messages"]] == numbers
    assert found["count"] == len(numbers)
    assert found["is_recorded"]


def test_a_conversation_that_is_not_there(server):
    run_id = server.add(12, ("code", "done"), finished=True)
    found = server.messages()
    assert (found["messages"], found["count"], found["is_recorded"]) == ([], 0, False)
    assert server.ask("/api/runs/99-z/messages") == 404
    for query in (
        "limit=0",
        "limit=9999",
        "after=-1",
        "after=99999999999",
        "search=%00",
        "search=" + "a" * 201,
    ):
        assert server.ask(f"/api/runs/{run_id}/messages?{query}") == 422, query


def test_a_conversation_shows_no_key(server):
    server.add(12, ("code", "done"))
    # As if it had been saved before the program knew the key.
    server.say("tool_call", id="a", name="read_file", args={"path": KEY})
    server.say("tool_result", id="a", name="read_file", text=f"key={KEY}")
    server.messages()
    assert KEY not in server.text
    assert server.text.count("[hidden]") == 2


def test_the_types_of_the_pages_come_from_this_api():
    file = Path(__file__).resolve().parents[2] / "ui" / "openapi.json"
    assert json.loads(file.read_text(encoding="utf-8")) == json.loads(api.openapi()), (
        "Run in agents: python -c 'from platform_agent.api import openapi; print(openapi(), end=str())' "
        "> ../ui/openapi.json, and then `npm run types` in ui"
    )


def test_a_problem_in_the_database_is_only_in_the_terminal(server, capsys):
    server.database_url = "postgresql://nobody:secret@127.0.0.1:1/x"
    assert server.ask("/api/runs") == 503
    assert "127.0.0.1" not in server.text
    assert "cannot read the runs in the database" in capsys.readouterr().out


@pytest.fixture
def command(monkeypatch, tmp_path):
    """`platform-agent ui`, until the moment when it would listen. Returns its API."""
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.delenv("PLATFORM_REDIS_URL", raising=False)
    monkeypatch.setattr(cli.api, "create_app", lambda *settings: settings)
    served = []
    monkeypatch.setattr(cli.api, "serve", lambda app, port, address: served.append((*app, address)))

    def start(*options):
        monkeypatch.setattr("sys.argv", ["platform-agent", "ui", *options])
        cli.main()
        return served[-1]

    return start


def test_the_agents_come_from_their_files(server):
    found = {agent["name"]: agent for agent in server.get("/api/agents")}
    assert list(found) == ["code-lead", "coder", "docs-writer", "lead", "planner", "reviewer", "test-writer"]
    planner = found["planner"]["definition"]
    agent = load_named_agent(server.definitions, "planner")
    assert (planner["version"], planner["prompt"]) == (agent.version, agent.prompt)
    assert planner["tools"] == ["get_repository_tree", "get_file_contents"]
    limits = {limit["name"]: (limit["value"], limit["is_own"]) for limit in planner["limits"]}
    assert (limits["max_cost"], limits["max_changes"]) == ((0.25, True), (0, True))
    limits = {limit["name"]: limit for limit in found["coder"]["definition"]["limits"]}
    assert limits["max_cost"] == {"name": "max_cost", "value": MAX_COST, "is_own": False}

    coder = (server.definitions / "coder.yaml").read_text(encoding="utf-8")
    text = coder.replace("an issue", f"a test {KEY}")
    (server.definitions / "tester.yaml").write_text(text, encoding="utf-8")
    assert server.get("/api/agents")[-1]["definition"]["description"] == "Implements a test [hidden]"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("name: broken", "description: required field is missing"),
        ("name: [", "cannot read YAML definition"),
        ("name: 2026-99-99", "cannot read YAML definition"),
        (b"name: \xff", "cannot read YAML definition"),
    ],
)
def test_an_agent_that_is_not_valid_does_not_hide_the_others(server, text, problem):
    (server.definitions / "broken.yaml").write_bytes(text if isinstance(text, bytes) else text.encode())
    broken, *others = server.get("/api/agents")
    assert (broken["name"], broken["definition"]) == ("broken", None)
    assert broken["problem"].startswith(problem)
    assert len(others) == 7 and all(agent["definition"] for agent in others)


def test_the_results_of_each_version(server):
    def work(number, version, *costs, pull=None, agent="coder"):
        for cost in costs:
            server.calls.add(f"{number}-a", agent, "model", Tokens(10), cost, version)
        if pull:
            server.writes.save_pull_request("Me/App", *pull)
            write = server.writes.start({
                "run_id": f"{number}-a", "step": "publish", "agent": agent, "repository": "me/app",
                "kind": "pull request", "target": "b", "key": "", "pull_request": pull[0], "attempt_id": None,
            })  # fmt: skip
            server.writes.end(write, "done", "", "", pull[0])

    server.add(1, ("code", "done"), ("review", "done"), ("code", "done"), ("review", "done"), finished=True)
    work(1, "old", 0.25, 0.5, pull=(50, "merged"))
    work(1, "other", 3, agent="reviewer")
    server.add(2, ("code", "failed"))
    work(2, "new", 0.125, None)
    server.add(3, ("code", "done"), dry_run=True, finished=True)
    work(3, "new", 1)
    # From before the runs and the versions were recorded.
    work(4, None, 0.5)

    found = server.get("/api/agents/coder/results")
    assert found["current"] == load_named_agent(server.definitions, "coder").version
    versions = {one["version"]: one["runs"] for one in found["versions"]}
    # The one that worked last comes first, and the dry run is not there.
    assert list(versions) == [None, "new", "old"]
    names = ("id", "state", "issue", "cost", "pull_request", "pull_request_state", "reviews")
    rows = {version: [[run[name] for name in names] for run in runs] for version, runs in versions.items()}
    assert rows == {
        None: [["4-a", None, None, 0.5, None, None, None]],
        # One of its calls did not say the cost.
        "new": [["2-a", "failed", 2, None, None, None, None]],
        "old": [["1-a", "finished", 1, 0.75, 50, "merged", 2]],
    }


def test_an_agent_without_runs_or_without_a_file(server):
    assert server.get("/api/agents/planner/results")["versions"] == []
    assert server.get("/api/agents/gone/results") == {"agent": "gone", "current": None, "versions": []}
    assert server.ask("/api/agents/not%20a%20name/results") == 422


def test_the_writes_are_the_ones_of_the_command(server, monkeypatch, capsys):
    server.add(1, ("publish", "done"), finished=True)
    server.add_request(2, "failed")
    for run_id, agent, state, text in (
        ("1-a", "coder", "failed", f"403 with {KEY}"),
        ("1-a", "coder", "done", "https://github.com/me/app/pull/50"),
        ("2-a", "writer", "started", ""),
        ("", "", "done", "https://github.com/me/app/issues/9"),
        # From before the runs were recorded.
        ("3-a", "coder", "done", ""),
    ):
        number = server.writes.start({
            "run_id": run_id, "step": "publish", "agent": agent, "repository": "me/app", "kind": "comment",
            "target": f"{state} {run_id}", "key": "", "pull_request": None, "attempt_id": None,
        })  # fmt: skip
        if state != "started":
            is_done = state == "done"
            server.writes.end(number, state, text if is_done else "", "" if is_done else text, None)

    found = server.get("/api/writes")
    # What needs a look comes first.
    rows = [(one["run_id"], one["state"], one["has_page"]) for one in found["writes"]]
    assert rows == [
        ("2-a", "started", True),
        ("1-a", "failed", True),
        ("3-a", "done", False),
        ("", "done", False),
        ("1-a", "done", True),
    ]
    assert found["writes"][1]["error"] == "403 with [hidden]"
    assert found["counts"] == {"started": 1, "failed": 1, "done": 3}
    assert found["agents"] == ["", "coder", "writer"]

    monkeypatch.setenv("PLATFORM_DATABASE_URL", DATABASE_URL)
    monkeypatch.setattr("sys.argv", ["platform-agent", "writes"])
    capsys.readouterr()
    cli.main()
    printed = capsys.readouterr().out
    assert printed.count("  comment ") == len(found["writes"])
    assert all(f"comment {one['target']} (" in printed for one in found["writes"])

    # The counts are for the other results of the same filter.
    found = server.get("/api/writes?run=1-a&state=failed")
    assert (len(found["writes"]), found["counts"]) == (1, {"failed": 1, "done": 1})
    assert [one["target"] for one in server.get("/api/writes?agent=")["writes"]] == ["done "]
    assert len(server.get("/api/writes?agent=coder&limit=2")["writes"]) == 2


@pytest.mark.parametrize("query", ["state=other", "limit=501", "run=a%20b", "agent=a%27b"])
def test_a_wrong_filter_of_the_writes_is_refused(server, query):
    assert server.ask(f"/api/writes?{query}") == 422


def test_nobody_changes_a_write_from_the_page(server):
    assert server.send({}, "/api/writes") == 405


def test_an_agent_only_changes_through_its_editor(server):
    """The tests of the editor are in `test_editing.py`. This server has none."""
    assert server.send({"model": "other"}, "/api/agents") == 422
    texts = dict.fromkeys(("name", "description", "model", "prompt", "base"), "")
    assert server.send({**texts, "tools": [], "limits": {}}, "/api/agents") == 405
    assert server.send({"model": "other"}, "/api/agents/coder") == 405


def test_the_command_reads_the_runs_without_redis(server, command, monkeypatch):
    run_id = server.add(12, ("code", "running"))
    monkeypatch.setenv("LITELLM_KEY_CODER", "a-key-of-the-settings")
    open_them, clean, port, *_, address = command()
    assert (port, address) == (4100, "127.0.0.1")
    assert clean("with a-key-of-the-settings") == "with [hidden]"
    with open_them() as runs:
        assert runs.find(run_id)[0].state == "running"


def test_the_runs_are_still_shown_when_redis_does_not_answer(server, command, monkeypatch, capsys):
    run_id = server.add(12, ("code", "running"))

    def fail(url):
        raise ServiceError("Redis does not answer")

    monkeypatch.setenv("PLATFORM_REDIS_URL", "redis://unused")
    monkeypatch.setattr(cli, "open_locks", fail)
    open_them, *_ = command()
    with open_them() as runs:
        assert runs.find(run_id)[0].state == "running"
    assert "nobody knows which runs stopped" in capsys.readouterr().out


def test_the_pages_are_optional(command, monkeypatch, tmp_path, pages, capsys):
    monkeypatch.setattr(cli.api, "PAGES", tmp_path / "nothing")
    assert command()[3] is None
    assert "the pages are not built" in capsys.readouterr().out
    monkeypatch.setattr(cli.api, "PAGES", pages)
    *_, address = served = command("--in-container")
    assert (served[3], address) == (pages, "0.0.0.0")  # noqa: S104
    assert "not built" not in capsys.readouterr().out


@pytest.mark.parametrize("port", ["80", "65536", "x"])
def test_a_wrong_port_is_refused(command, port):
    with pytest.raises(SystemExit):
        command("--port", port)


def test_a_port_that_is_used_is_explained():
    with api.listen(0) as listener:
        port = listener.getsockname()[1]
        with pytest.raises(AgentError, match=f"cannot listen on 127.0.0.1:{port}"), api.listen(port):
            pass
