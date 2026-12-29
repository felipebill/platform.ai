"""Requests that come from Jira.

The tests need TEST_DATABASE_URL, an empty database. The CI sets it.
"""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from platform_agent import cli
from platform_agent.errors import AgentError, Refused, TemporaryError
from platform_agent.github import task_key
from platform_agent.guardrails import check_issue
from platform_agent.jira import Jira, JiraError
from test_checkpoints import DATABASE_URL
from test_run import gateway  # noqa: F401 - a fixture
from test_source import published, requests  # noqa: F401 - fixtures

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")


def ticket(number, **fields):
    return {
        "id": f"100{number}",
        "key": f"PLAT-{number}",
        "fields": {
            "summary": "Explain how to run",
            "description": "Add a section.",
            "creator": {"accountId": "me"},
            **fields,
        },
    }


def change(author, field="labels"):
    return {"author": author and {"accountId": author}, "items": [{"field": "status"}, {"field": field}]}


class FakeJira(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.tickets = []
        self.changes = {}
        self.comments = []
        self.error = None
        self.queries = []


class Handler(BaseHTTPRequestHandler):
    server: FakeJira

    def do_GET(self):
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query).items()}
        path = url.path.removeprefix("/rest/api/2")
        if path == "/myself":
            return self.reply({"accountId": "me"})
        if path == "/search/jql":
            self.server.queries.append(query["jql"])
            # One in each page.
            page = int(query.get("nextPageToken", "0"))
            more = {"nextPageToken": str(page + 1)} if page + 1 < len(self.server.tickets) else {}
            return self.reply({"issues": self.server.tickets[page : page + 1], **more})
        ticket_id = path.removeprefix("/issue/").removesuffix("/changelog")
        changes, start = self.server.changes.get(ticket_id, []), int(query["startAt"])
        return self.reply({"values": changes[start : start + 1], "isLast": start + 1 >= len(changes)})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ticket_id = self.path.removeprefix("/rest/api/2/issue/").removesuffix("/comment")
        if not self.server.error:
            self.server.comments.append((ticket_id, body["body"]))
        self.reply({"id": "1"})

    def reply(self, body):
        expected = base64.b64encode(b"me@example.com:jira-token").decode()
        status = 200 if self.headers["Authorization"] == f"Basic {expected}" else 401
        self.send_response(self.server.error or status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def jira(gateway, monkeypatch):  # noqa: F811
    server = FakeJira()
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("JIRA_URL", server.url)
    monkeypatch.setenv("JIRA_EMAIL", "me@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "jira-token")
    monkeypatch.setenv("JIRA_PROJECT", "PLAT")
    gateway.approved = []
    server.tickets = [ticket(1)]
    yield server
    server.shutdown()


@needs_postgres
def test_a_ticket_becomes_an_issue_and_a_request_once(jira, gateway, requests, published):  # noqa: F811
    events, _ = published
    for _ in range(3):
        cli.main()
    [event] = events
    assert event.source == "jira"
    assert event.task_key == task_key("me/app", 100)
    assert event.text == "# Explain how to run\n\nAdd a section."
    [issue] = gateway.approved
    assert issue["title"] == "Explain how to run"
    assert issue["labels"] == ["agent"]
    mark = "_Copied by platform.ai from the Jira ticket PLAT-1 (1001)._"
    assert issue["body"] == f"Add a section.\n\n{mark}"
    link = "https://github.com/me/app/issues/100"
    assert jira.comments == [("1001", f"The agent will work on this ticket in {link}")]
    assert jira.queries[0] == (
        'project = "PLAT" AND labels = "agent" AND statusCategory != Done ORDER BY created ASC'
    )
    # The token that creates the issue is not the one that reads.
    assert "Bearer ghs_comment" in gateway.headers_seen


@needs_postgres
def test_a_stop_after_the_copy_does_not_make_another_one(jira, gateway, requests, published):  # noqa: F811
    events, _ = published
    cli.main()
    requests.connection.execute("DELETE FROM requests")
    cli.main()
    assert len(gateway.approved) == 1
    assert [event.task_key for event in events] == [task_key("me/app", 100)] * 2


@needs_postgres
@pytest.mark.parametrize(
    ("creator", "changes"),
    [
        ("stranger", []),
        ("me", [change("me"), change("stranger")]),
        ("me", [change("stranger", "description")]),
        ("me", [change("stranger", "summary")]),
        ("me", [change(None)]),
        (None, []),
    ],
)
def test_a_request_of_another_person_is_never_published(
    jira,
    gateway,  # noqa: F811
    requests,  # noqa: F811
    published,  # noqa: F811
    capsys,
    creator,
    changes,
):
    events, _ = published
    jira.tickets = [ticket(1, creator=creator and {"accountId": creator}), ticket(2)]
    jira.changes = {"1001": changes}
    cli.main()
    assert len(events) == len(gateway.approved) == 1
    assert "PLAT-2" in gateway.approved[0]["body"]
    assert "Refused: ticket PLAT-1 was written or changed by another person" in capsys.readouterr().out
    assert [ticket_id for ticket_id, _ in jira.comments] == ["1002"]


@needs_postgres
def test_other_people_can_change_what_the_agent_does_not_read(jira, requests, published):  # noqa: F811
    jira.changes = {"1001": [change("stranger", "priority"), change("me")]}
    cli.main()
    assert len(published[0]) == 1


@needs_postgres
def test_what_is_private_does_not_go_to_github(jira, gateway, requests, published):  # noqa: F811
    token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    jira.tickets = [ticket(1, summary="x" * 300, description=f"Ask [~accountid:5b1:0a] for {token}")]
    cli.main()
    [issue] = gateway.approved
    assert issue["body"].startswith("Ask (a person) for [hidden]\n")
    assert len(issue["title"]) == 200


@needs_postgres
def test_the_end_is_told_once_with_the_pull_request(jira, gateway, requests, published):  # noqa: F811
    events, _ = published
    cli.main()
    attempt = requests.start(events[0].request_id, events[0].task_key, "100-a")
    cli.main()
    assert len(jira.comments) == 1
    gateway.branches["agent/issue-100-a"] = "c0"
    gateway.pulls.append({"number": 50, "branch": "agent/issue-100-a", "title": "", "body": "", "labels": []})
    requests.end(attempt, "finished")
    cli.main()
    cli.main()
    text = "The agent finished. Its pull request waits for a review: https://github.com/me/app/pull/50"
    assert jira.comments[1:] == [("1001", text)]


@needs_postgres
def test_a_failure_is_told_again_after_the_task_was_sent_back(jira, gateway, requests, published):  # noqa: F811
    events, _ = published
    cli.main()
    for _ in range(2):
        attempt = requests.start(events[0].request_id, events[0].task_key, "100-a")
        requests.end(attempt, "failed", "no")
        cli.main()
        cli.main()
        requests.send_back(attempt.run_id)
    requests.end(requests.start(events[0].request_id, events[0].task_key, "100-a"), "finished")
    cli.main()
    link = "See https://github.com/me/app/issues/100"
    assert [text for _, text in jira.comments[1:]] == [
        f"The agent could not do this. {link}",
        f"The agent could not do this. {link}",
        f"The agent finished, and found nothing to change. {link}",
    ]


@needs_postgres
def test_a_cancelled_request_is_told_on_the_ticket(jira, gateway, requests, published):  # noqa: F811
    events, _ = published
    cli.main()
    requests.start(events[0].request_id, events[0].task_key, "100-a")
    query = "SELECT run_id FROM requests WHERE request_id = %s"
    [run_id] = requests.connection.execute(query, (events[0].request_id,)).fetchone()
    # It had an id before it started.
    assert run_id != "100-a"
    assert requests.cancel(run_id) is None
    cli.main()
    cli.main()
    text = "The work on this was cancelled. See https://github.com/me/app/issues/100"
    assert [text for _, text in jira.comments[1:]] == [text]


@needs_postgres
def test_a_ticket_that_was_deleted_does_not_stop_the_others(jira, requests, published, capsys):  # noqa: F811
    events, _ = published
    cli.main()
    requests.end(requests.start(events[0].request_id, events[0].task_key, "100-a"), "failed", "no")
    source = cli._jira_source(dict(cli.os.environ), "me/app", "coder", cli._jira(dict(cli.os.environ)), bool)
    jira.error = 404
    requests.answer_ends("jira", source.reply_end)
    assert "the end was not commented on a ticket" in capsys.readouterr().out
    requests.answer_ends("jira", lambda *_: pytest.fail("it was told again"))


@needs_postgres
def test_the_issues_of_github_do_not_wait_for_jira(jira, gateway, requests, published, capsys):  # noqa: F811
    gateway.approved = [{**gateway.issue, "state": "OPEN"}]
    jira.error = 503
    with pytest.raises(SystemExit, match="HTTP 503"):
        cli.main()
    assert [event.source for event in published[0]] == ["github"]


@needs_postgres
def test_the_source_of_github_leaves_the_copies(jira, gateway, requests, published, capsys):  # noqa: F811
    cli.main()
    cli.main()
    assert "Refused" not in capsys.readouterr().out


def test_a_dry_run_writes_nothing(jira, gateway, published, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    jira.tickets = [ticket(1), ticket(2, creator={"accountId": "stranger"})]
    cli.main()
    output = capsys.readouterr().out
    assert "Approved: ticket PLAT-1 for 'coder': Explain how to run" in output
    assert "Refused: ticket PLAT-2" in output
    assert (gateway.approved, jira.comments, published[0]) == ([], [], [])


def test_the_agent_works_on_a_copy(jira, gateway, monkeypatch):  # noqa: F811
    source = cli._jira_source(
        dict(cli.os.environ), "me/app", "coder", cli._jira(dict(cli.os.environ)), lambda _: False
    )
    [_] = source.read_requests()
    gateway.issue["number"] = 12
    cli.main()
    assert len(gateway.pulls) == 1
    # An issue of another bot, or of a person with the name of the App.
    for login in ("other[bot]", "platform-agent"):
        gateway.issue["user"] = {"login": login}
        with pytest.raises(SystemExit, match="was opened by"):
            cli.main()


def test_the_app_is_only_accepted_with_its_whole_name():
    fields = {"number": 1, "labels": ["agent"], "state": "open", "owner": "me"}
    check_issue(author="my-agent[bot]", app="my-agent[bot]", **fields)
    for author, app in [("my-agent[bot]", ""), ("", ""), ("my-agent", "my-agent[bot]")]:
        with pytest.raises(Refused):
            check_issue(author=author, app=app, **fields)
    with pytest.raises(Refused, match="does not have the label"):
        check_issue(author="x[bot]", app="x[bot]", **{**fields, "labels": []})


@pytest.mark.parametrize(
    ("status", "kind", "text"),
    [(401, JiraError, "check JIRA_EMAIL"), (503, TemporaryError, "HTTP 503"), (400, JiraError, "HTTP 400")],
)
def test_explains_the_errors(jira, status, kind, text):
    jira.error = status
    with pytest.raises(kind, match=text):
        Jira(jira.url, "me@example.com", "jira-token", "PLAT").me()


@pytest.mark.parametrize(
    ("url", "project"),
    [
        ("http://you.atlassian.net", "PLAT"),
        ("you.atlassian.net", "PLAT"),
        ("https://you.atlassian.net/jira/projects", "PLAT"),
        ("https://you.atlassian.net", 'PLAT" OR project = "X'),
        ("https://you.atlassian.net", "plat"),
    ],
)
def test_refuses_wrong_settings(url, project):
    with pytest.raises(AgentError, match="JIRA_"):
        Jira(url, "me@example.com", "x", project)


def test_a_missing_setting_is_explained(jira, published, monkeypatch):  # noqa: F811
    monkeypatch.delenv("JIRA_API_TOKEN")
    monkeypatch.setattr("sys.argv", [*cli.sys.argv, "--dry-run"])
    with pytest.raises(SystemExit, match="JIRA_API_TOKEN is not set"):
        cli.main()
