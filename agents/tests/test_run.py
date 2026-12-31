"""Run the command against a fake gateway that speaks MCP and the OpenAI API."""

import json
import shutil
import socket
import sys
import threading
import uuid
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from langchain_core.tracers.langchain import wait_for_all_tracers
from langgraph.checkpoint.memory import InMemorySaver
from langsmith.utils import get_env_var
from platform_agent import cli, graph, runtime, showing, tools
from platform_agent.coder import Proposal, check_proposal, check_title
from platform_agent.definitions import load_named_agent
from platform_agent.errors import AgentError
from platform_agent.formatting import PythonFormatter
from platform_agent.github_app import READ_FILES_PERMISSIONS
from platform_agent.guardrails import MAX_ATTEMPTS, MAX_MODEL_CALLS, MAX_TOOL_CALLS
from platform_agent.mcp import McpClient
from platform_agent.pipeline import load_pipeline
from platform_agent.run_attempts import AttemptRecord

FILES = {"README.md": "# Demo", "src/app.py": "print('hi')"}
ISSUE = {
    "number": 12,
    "title": "Explain how to run",
    "body": "Add a section to the README.",
    "state": "open",
    "user": {"login": "me"},
    "labels": ["agent"],
}
README = {
    "path": "README.md",
    "action": "modify",
    "reason": "Add how to run.",
    "content": "",
    "edits": [{"old": "# Demo", "new": "# Demo\n\nRun `python src/app.py`.\n"}],
}
PROPOSAL = {"title": "docs: explain how to run", "summary": "Add a section.", "changes": [README]}
TWO_NEW_FILES = {
    **PROPOSAL,
    "changes": [
        {"path": path, "action": "create", "reason": "Add a note.", "content": "x", "edits": []}
        for path in ("a.md", "b.md")
    ],
}
COMMENT = {"path": "README.md", "author": "me", "html_url": "https://github.com/me/app/pull/50#discussion_r1"}
FORMATTER = PythonFormatter()
TEST_PROMPT = "# Test coder\n\nRead before writing.\n"


APPROVED = {"approved": True, "problems": []}


def use(monkeypatch, name, value):
    """Change a function in every module of the command line that uses it."""
    for module in (cli, showing):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, value)


def read(*paths):
    """An answer of the model that asks for files instead of finishing."""
    return {"tools": [("get_file_contents", {"path": path}) for path in paths]}


# By the permissions of the token. The others can comment.
TOKENS = {"None": "ghs_test", str(READ_FILES_PERMISSIONS): "ghs_read"}


class FakeModelCalls:
    """The table of the calls, in memory."""

    def __init__(self):
        self.rows = []
        self.seconds = {}
        self.versions = {}

    def save_version(self, agent, version, content):
        self.versions[version] = content

    def add_time(self, run_id, seconds):
        self.seconds[run_id] = self.time(run_id) + seconds

    def time(self, run_id):
        return self.seconds.get(run_id, 0)

    def add(self, *row):
        self.rows.append(row)

    def total(self, run_id):
        costs = [cost or 0 for run, *_, cost, _ in self.rows if run == run_id]
        return len(costs), sum(costs)


class FakeHistory:
    """The tables of the runs and of their steps, in memory."""

    def __init__(self):
        self.titles = {}
        self.pipelines = {}
        self.configurations = []
        self.finished = set()
        self.steps = []

    def start_run(self, run_id, repo, issue, agent, pipeline, *, dry_run):
        self.titles.setdefault(run_id, "")
        self.pipelines.setdefault(run_id, pipeline)

    def pipeline_of_run(self, run_id):
        return self.pipelines.get(run_id)

    def pipeline(self, version):
        found = next((one for one in self.pipelines.values() if one.version == version), None)
        return (found, datetime.now(UTC)) if found else None

    def save_configuration(self, run_id, hash_, content):
        self.configurations.append((run_id, hash_, content))

    def configurations_of(self, run_id):
        return [hash_ for run, hash_, _ in self.configurations if run == run_id]

    def configuration(self, hash_):
        return next((content for _, found, content in self.configurations if found == hash_), None)

    def save_title(self, run_id, title):
        self.titles[run_id] = title

    def finish_run(self, run_id):
        self.finished.add(run_id)

    def start_step(self, run_id, step):
        self.steps.append([run_id, step, "running", ""])
        return len(self.steps) - 1, 1

    def end_step(self, visit, state, seconds, error, cause=""):
        self.steps[visit[0]][2:] = [state, error]


class FakeCancellations:
    """No run is cancelled. The tests of the cancellation use the database."""

    def check(self, run_id):
        pass


class FakePauses:
    """Nobody pauses."""

    def find(self):
        return None

    def check(self):
        pass


class FakeAttempts:
    """The table of the attempts, in memory."""

    def __init__(self):
        self.rows = []

    def start(self, run_id, kind):
        self.rows.append([run_id, kind, "running"])
        return AttemptRecord(uuid.uuid4(), len(self.rows))

    def end(self, record, state, reason=""):
        self.rows[record.number - 1][2] = state

    @contextmanager
    def ending(self, record):
        yield

    def of_run(self, run_id):
        return []


class FakeAnswers:
    """Nobody answered in the pages. The tests of the answers use the database."""

    def find(self, plan):
        return None


class FakeWrites:
    """The table of the writes, in memory."""

    def __init__(self):
        self.rows = []

    def newest(self, values):
        same = ("run_id", "repository", "kind", "target", "key")
        found = [n for n, row in enumerate(self.rows) if all(row[name] == values[name] for name in same)]
        return found[-1] if found else None

    def find(self, values):
        number = self.newest(values)
        return None if number is None or self.rows[number]["state"] == "done" else number

    def start(self, values):
        number = self.newest(values)
        if number is None or (values["key"] and self.rows[number]["state"] == "done"):
            number = len(self.rows)
            self.rows.append({**values, "attempts": 0})
        self.rows[number].update(state="started", attempts=self.rows[number]["attempts"] + 1)
        return number

    def end(self, number, state, result, error, pull_request):
        row = self.rows[number]
        row.update(
            state=state,
            result=result,
            error=error or row.get("error", ""),
            pull_request=pull_request or row["pull_request"],
        )

    def pull_requests_to_check(self, repo):
        return []


class FakeEvents:
    """The table of the conversations, in memory."""

    def __init__(self):
        self.saved = {}

    def append(self, event):
        self.saved.setdefault(event.id, event)

    def events(self, run_id):
        return [event for event in self.saved.values() if event.run_id == run_id]


SIMPLE = load_pipeline(cli.PIPELINES_DIR, "simple")


class FakeGateway(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.issue = dict(ISSUE)
        # What `list_issues` finds, in capital letters as in GitHub.
        self.approved = [{**ISSUE, "state": "OPEN"}]
        self.answers = [read("README.md"), PROPOSAL]
        # The reviewer is apart, so that a test about the coder does not depend on it.
        self.review_answers = []
        self.review_requests = []
        self.plan_answers = []
        self.plan_requests = []
        # What people wrote on the issue, and also the comments of the App.
        self.conversation = []
        self.requests = []
        self.prompts = []
        self.tools_offered = set()
        self.traces = 0
        self.cost = "0.0025"
        self.headers_seen = []
        # The key of each request, to the model and to the tools.
        self.keys_seen = []
        # A small GitHub: files by commit, branches, pull requests and the calls that write.
        self.commits = {"c0": dict(FILES)}
        self.branches = {"main": "c0"}
        self.pulls = []
        # What the source asks, by number.
        self.pull_states = {}
        self.reviews = []
        self.threads = []
        self.writes = []
        # A write that works, but whose answer is lost: the tool and the error.
        self.interrupt = None
        self.failing_tool = None
        self.tool_errors = ["GitHub is down"]
        # Answers of the model with an HTTP error, given before the ones in `answers`.
        self.model_errors = []
        self.comments = []
        self.before_answer = {}
        self.usage = {
            "prompt_tokens": 90,
            "completion_tokens": 10,
            "total_tokens": 100,
            "prompt_tokens_details": {"cached_tokens": 45},
            "completion_tokens_details": {"reasoning_tokens": 4},
        }

    def say(self, author, body):
        url = f"https://github.com/me/app/issues/12#issuecomment-{len(self.conversation) + 1}"
        user = {"login": author} if author else None
        self.conversation.append({"user": user, "body": body, "html_url": url})
        return url

    def list_pulls(self, state="open", head=None, **_):
        return [
            {
                "state": "open",
                **pull,
                "html_url": f"https://github.com/me/app/pull/{pull['number']}",
                "head": {
                    "ref": pull["branch"],
                    "sha": self.branches.get(pull["branch"], "x"),
                    "repo": {"full_name": pull.get("repo", "me/app")},
                },
            }
            for pull in self.pulls
            if state in ("all", pull.get("state", "open")) and head in (None, f"me:{pull['branch']}")
        ]


class Handler(BaseHTTPRequestHandler):
    server: FakeGateway

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path.startswith("/runs"):
            self.server.traces += 1
            return self.reply({})
        body = json.loads(raw)
        if self.path == "/v1/chat/completions":
            headers = {
                "x-litellm-model-name": "openai/real-model",
                **({"x-litellm-response-cost": self.server.cost} if self.server.cost else {}),
            }
            self.server.keys_seen.append((self.headers["authorization"], body))
            if self.server.model_errors:
                status, message = self.server.model_errors.pop(0)
                return self.reply({"error": message}, status=status)
            return self.reply(self.chat(body), headers)
        assert self.path == "/github/mcp"
        self.server.headers_seen.append(self.headers["x-mcp-github-authorization"])
        self.server.keys_seen.append((self.headers["authorization"], body))
        if body["method"] == "tools/call":
            result = self.tool(body["params"]["name"], body["params"]["arguments"])
        else:
            result = {"protocolVersion": "2025-06-18"}
        return self.reply({"jsonrpc": "2.0", "id": body.get("id"), "result": result})

    def chat(self, body):
        kind = body["response_format"]["json_schema"]["name"]
        if kind == "Plan":
            self.server.plan_requests.append(body)
        elif kind == "Review":
            self.server.review_requests.append(body)
        else:
            self.server.requests.append(body)
            self.server.prompts.append(body["messages"][-1]["content"])
            self.server.before_answer.pop(len(self.server.prompts), lambda: None)()
            self.server.tools_offered |= {tool["function"]["name"] for tool in body["tools"]}
        if kind == "Plan":
            answer = self.server.plan_answers.pop(0)
        elif kind == "Review":
            answer = self.server.review_answers.pop(0) if self.server.review_answers else APPROVED
        else:
            answer = self.server.answers.pop(0)
        message = {"role": "assistant", "content": json.dumps(answer)}
        if "tools" in answer:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call{len(self.server.prompts)}-{number}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                    for number, (name, arguments) in enumerate(answer["tools"])
                ],
            }
        return {
            "id": "1",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if "tools" in answer else "stop",
                    "message": message,
                }
            ],
            "usage": self.server.usage,
        }

    def tool(self, name, arguments):
        assert (arguments["owner"], arguments["repo"]) == ("me", "app")
        github = self.server
        if name == f"github-{github.failing_tool}":
            # The last error stays, and None means that it works again.
            error = github.tool_errors.pop(0) if len(github.tool_errors) > 1 else github.tool_errors[0]
            if error:
                return {**text(error), "isError": True}
        if name == "github-add_issue_comment":
            github.comments.append((self.server.headers_seen[-1], arguments["body"]))
            link = github.say("platform-agent[bot]", arguments["body"])
            if github.interrupt and github.interrupt[0] == "add_issue_comment":
                error, github.interrupt = github.interrupt[1], None
                return {**text(error), "isError": True}
            return text(json.dumps({"id": "1", "url": link}))
        if arguments.get("method") == "get_comments":
            # One in each page.
            page = arguments["page"]
            return text(json.dumps(github.conversation[page - 1 : page]))
        if name in WRITES:
            if arguments.get("branch") in github.branches and name == "github-create_branch":
                error = "POST https://api.github.com/x: 422 Reference already exists []"
                return {**text(error), "isError": True}
            github.writes.append(name.removeprefix("github-"))
            result = WRITES[name](github, **arguments)
            if github.interrupt and name == f"github-{github.interrupt[0]}":
                error, github.interrupt = github.interrupt[1], None
                return {**text(error), "isError": True}
            return text(json.dumps(result or {}))
        if name == "github-list_pull_requests":
            return text(json.dumps(github.list_pulls(**arguments) if arguments["page"] == 1 else []))
        if name == "github-pull_request_read":
            if arguments["method"] == "get":
                if arguments["pullNumber"] not in github.pull_states:
                    return {**text("404 Not Found"), "isError": True}
                return text(json.dumps(github.pull_states[arguments["pullNumber"]]))
            return text(json.dumps(self.review(**arguments)))
        if name == "github-list_issues":
            assert (arguments["state"], arguments["labels"]) == ("OPEN", ["agent"])
            # One in each page.
            page = int(arguments.get("after", "0"))
            info = {"hasNextPage": page + 1 < len(github.approved), "endCursor": str(page + 1)}
            return text(json.dumps({"issues": github.approved[page : page + 1], "pageInfo": info}))
        commit = arguments.get("tree_sha") or arguments.get("sha")
        branch = arguments.get("ref", "refs/heads/main").removeprefix("refs/heads/")
        files = github.commits[commit or github.branches[branch]]
        if name == "github-issue_read":
            return text(json.dumps(self.server.issue))
        if name == "github-get_repository_tree":
            tree = [
                {"path": path, "type": "blob", "size": len(body), "sha": f"sha of {body}"}
                for path, body in files.items()
            ]
            return text(json.dumps({"tree": [*tree, {"path": "src", "type": "tree"}], "truncated": False}))
        assert name == "github-get_file_contents"
        if arguments["path"] not in files:
            return {**text("The file does not exist in the repository."), "isError": True}
        file = {"type": "resource", "resource": {"uri": "repo://x", "text": files[arguments["path"]]}}
        return {"content": [*text("successfully downloaded text file")["content"], file]}

    def review(self, method, pullNumber, page=1, after="0", **_):  # noqa: N803
        """One review or thread in each page."""
        assert pullNumber == self.server.pulls[-1]["number"]
        if method == "get_reviews":
            return self.server.reviews[page - 1 : page]
        assert method == "get_review_comments"
        end = int(after) + 1
        return {
            "review_threads": self.server.threads[end - 1 : end],
            "pageInfo": {"hasNextPage": end < len(self.server.threads), "endCursor": str(end)},
        }

    def reply(self, body, headers=None, status=200):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


def create_branch(github, branch, **_):
    github.branches[branch] = github.branches["main"]


def push_files(github, branch, files, message, **_):
    commit = f"c{len(github.commits)}"
    changed = {file["path"]: file["content"] for file in files}
    github.commits[commit] = {**github.commits[github.branches[branch]], **changed}
    github.branches[branch] = commit
    return {"ref": f"refs/heads/{branch}", "object": {"sha": commit}}


def create_pull_request(github, head, base, title, body, **_):
    number = len(github.pulls) + 50
    github.pulls.append({"number": number, "title": title, "body": body, "branch": head, "labels": []})
    return {"id": "1", "url": f"https://github.com/me/app/pull/{number}"}


def update_pull_request(github, pullNumber, body, **_):  # noqa: N803
    github.pulls[pullNumber - 50]["body"] = body


def issue_write(github, method, labels, issue_number=0, title="", body="", **_):
    if method == "create":
        # The list has the name of the App without its brackets, and the issue has them.
        number = 100 + len(github.approved)
        copy = {**ISSUE, "number": number, "title": title, "body": body, "labels": labels}
        github.approved.append({**copy, "state": "OPEN", "user": {"login": "platform-agent"}})
        github.issue = {**copy, "user": {"login": "platform-agent[bot]"}}
        return {"id": "1", "url": f"https://github.com/me/app/issues/{number}"}
    assert method == "update"
    github.pulls[issue_number - 50]["labels"] = labels


WRITES = {
    f"github-{tool.__name__}": tool
    for tool in (create_branch, push_files, create_pull_request, update_pull_request, issue_write)
}


def text(value):
    return {"content": [{"type": "text", "text": value}]}


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    server = FakeGateway()
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(
        cli,
        "installation_token",
        lambda env, repo, permissions=None: TOKENS.get(str(permissions), "ghs_comment"),
    )
    monkeypatch.setattr(cli, "app_login", lambda env, repo: "platform-agent[bot]")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "unused")
    server.checkpoints = InMemorySaver()
    server.model_calls = FakeModelCalls()
    server.attempts = FakeAttempts()
    use(monkeypatch, "open_model_calls", lambda url: nullcontext(server.model_calls))
    monkeypatch.setattr(cli, "open_cancellations", lambda url: nullcontext(FakeCancellations()))
    use(monkeypatch, "open_pauses", lambda url: nullcontext(FakePauses()))
    use(monkeypatch, "open_run_attempts", lambda url: nullcontext(server.attempts))
    monkeypatch.setattr(cli, "open_answers", lambda url: nullcontext(FakeAnswers()))
    server.history = FakeHistory()
    use(monkeypatch, "open_history", lambda url: nullcontext(server.history))
    server.record = FakeWrites()
    use(monkeypatch, "open_writes", lambda url: nullcontext(server.record))
    server.events = FakeEvents()
    use(monkeypatch, "open_conversations", lambda url: nullcontext(server.events))
    # The same retries, without waiting.
    monkeypatch.setattr(graph, "RETRY", graph.RETRY._replace(initial_interval=0))
    monkeypatch.setattr(runtime, "CALL_RETRIES", 0)
    monkeypatch.setattr(cli, "open_checkpoints", lambda url: nullcontext(server.checkpoints))
    monkeypatch.setenv("LITELLM_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    for name in ("PLATFORM", "CODER", "DOCS_WRITER", "REVIEWER", "PLANNER", "TEST_CODER"):
        monkeypatch.setenv(f"LITELLM_KEY_{name}", f"sk-virtual-{name.lower()}")
    monkeypatch.setattr("sys.argv", ["platform-agent", "run", "--issue", "12", "--repo", "me/app"])
    yield server
    server.shutdown()


@pytest.fixture
def select_agent(gateway, monkeypatch, tmp_path):
    for name in ("reviewer.yaml", "reviewer.md", "planner.yaml", "planner.md"):
        shutil.copy(cli.DEFINITIONS_DIR / name, tmp_path)
    monkeypatch.setattr(cli, "DEFINITIONS_DIR", tmp_path)
    monkeypatch.setattr("sys.argv", [*sys.argv, "--agent", "limited"])
    (tmp_path / "limited.md").write_text(TEST_PROMPT, encoding="utf-8")

    def write_definition(**limits):
        definition = {
            "name": "test-coder",
            "description": "Implements an issue in the test repository",
            "model": "test-model",
            "prompt": "limited.md",
            "tools": ["get_file_contents"],
            "limits": limits,
        }
        (tmp_path / "limited.yaml").write_text(yaml.safe_dump(definition), encoding="utf-8")

    return write_definition


def test_opens_a_pull_request(gateway, capsys):
    cli.main()
    output = capsys.readouterr().out
    assert "reading README.md" in output
    assert "+Run `python src/app.py`." in output
    assert "Pull request opened: https://github.com/me/app/pull/50" in output
    assert gateway.writes == ["create_branch", "push_files", "create_pull_request", "issue_write"]
    [pull] = gateway.pulls
    assert pull["title"] == "docs: explain how to run"
    assert pull["labels"] == ["agent-authored"]
    assert pull["body"].startswith(
        "Closes #12.\n\n- **Review:** ✅ approved in round 1\n- **Cost:** US$ 0.0075, in 3 calls"
    )
    assert "### 📝 What changed\n\nAdd a section." in pull["body"]
    coder, reviewer = (load_named_agent(cli.DEFINITIONS_DIR, name).version for name in ("coder", "reviewer"))
    assert f"| coder | `{coder}` | openai/real-model | 2 | 200 | US$ 0.0050 |" in pull["body"]
    assert f"| reviewer | `{reviewer}` | openai/real-model | 1 | 100 | US$ 0.0025 |" in pull["body"]
    assert "| **Whole run** | | | 3 | | US$ 0.0075 |" in pull["body"]
    assert "Approved in round 1." in pull["body"]
    assert "Written by the platform.ai agent `coder`, run `12-" in pull["body"]
    assert "python src/app.py" in gateway.commits[gateway.branches[pull["branch"]]]["README.md"]
    assert gateway.commits[gateway.branches["main"]] == FILES
    assert gateway.tools_offered == {"get_repository_tree", "get_file_contents"}
    # The content of the chosen file reaches the model, and only with the App's token.
    assert "<file path='README.md'>\n# Demo" in gateway.prompts[1]
    assert set(gateway.headers_seen) == {"Bearer ghs_test", "Bearer ghs_read"}


def test_uses_the_selected_agent(gateway, select_agent):
    select_agent(max_output_tokens=128)
    cli.main()
    first = gateway.requests[0]
    assert first["model"] == "test-model"
    assert first["messages"][0] == {"role": "system", "content": TEST_PROMPT}
    assert all(request["max_completion_tokens"] == 128 for request in gateway.requests)
    assert gateway.tools_offered == {"get_file_contents"}
    assert "Written by the platform.ai agent `test-coder`, run `12-" in gateway.pulls[0]["body"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"user": {"login": "stranger"}}, "opened by stranger"),
        ({"labels": ["bug"]}, "does not have the label 'agent'"),
        ({"state": "closed"}, "is closed"),
    ],
)
def test_refuses_the_issue_before_calling_the_model(gateway, change, message):
    gateway.issue.update(change)
    with pytest.raises(SystemExit, match=message):
        cli.main()
    assert gateway.prompts == []


def test_answer_in_the_wrong_format_is_rejected(gateway):
    gateway.answers = [{"files": "README.md"}] * MAX_ATTEMPTS
    with pytest.raises(SystemExit, match="Failed: .*wrong format"):
        cli.main()
    assert len(gateway.prompts) == MAX_ATTEMPTS


def test_the_model_can_fix_a_rejected_answer(gateway, capsys):
    change = {**README, "path": ".github/workflows/ci.yml"}
    gateway.answers.insert(1, {**PROPOSAL, "changes": [change]})
    cli.main()
    assert "blocked path: .github/workflows/ci.yml" in gateway.prompts[2]
    assert "ci.yml" not in capsys.readouterr().out
    # The rejected call is paid for too.
    assert "| 3 | 300 | US$ 0.0075 |" in gateway.pulls[0]["body"]


def test_the_agent_can_go_back_and_read_more(gateway):
    gateway.answers = [
        {"tools": [("get_repository_tree", {})]},
        read("README.md", "made-up.md"),
        read("src/app.py"),
        PROPOSAL,
    ]
    cli.main()
    assert gateway.prompts[1] == "README.md\nsrc/app.py"
    assert gateway.prompts[2] == "Error: made-up.md does not exist"
    assert "print('hi')" in gateway.prompts[3]


def test_a_file_must_be_read_before_it_is_modified(gateway):
    gateway.answers = [PROPOSAL, read("README.md"), PROPOSAL]
    cli.main()
    assert "read README.md before you modify it" in gateway.prompts[1]
    assert len(gateway.pulls) == 1


def test_a_tool_that_is_not_offered_does_nothing(gateway):
    gateway.answers.insert(0, {"tools": [("push_files", {"branch": "main", "files": []})]})
    cli.main()
    assert "push_files" in gateway.prompts[1] and "not a valid tool" in gateway.prompts[1]
    assert gateway.writes.count("push_files") == 1


@pytest.mark.parametrize(
    ("answer", "cost", "message"),
    [
        (read("README.md"), "0.0025", f"limit of {MAX_MODEL_CALLS} calls to the model"),
        (read(*["README.md"] * 15), "0.0025", f"limit of {MAX_TOOL_CALLS} calls to tools"),
        (read("README.md"), "0.40", "limit of US"),
    ],
)
def test_stops_at_the_limits_without_writing(gateway, answer, cost, message):
    gateway.answers = [answer] * (MAX_MODEL_CALLS + 1)
    gateway.cost = cost
    with pytest.raises(SystemExit, match=f"Failed: .*{message}"):
        cli.main()
    assert gateway.writes == []


@pytest.mark.parametrize(
    ("limit", "value", "answer", "calls", "message"),
    [
        ("max_attempts", 1, PROPOSAL, 1, "no valid answer in 1 attempts"),
        ("max_model_calls", 1, read("README.md"), 1, "limit of 1 calls to the model"),
        ("max_tool_calls", 1, read("README.md"), 2, "limit of 1 calls to tools"),
        ("max_cost", 0.01, read("README.md"), 1, r"limit of US\$ 0\.01"),
        ("max_output_tokens", 0, PROPOSAL, 0, "limit of 0 output tokens per model call"),
        ("max_changes", 1, TWO_NEW_FILES, MAX_ATTEMPTS, "2 files are changed, and the limit is 1"),
        ("max_file_bytes", 1, TWO_NEW_FILES, MAX_ATTEMPTS, r"a\.md has 2 bytes, and the limit is 1"),
        ("max_total_bytes", 3, TWO_NEW_FILES, MAX_ATTEMPTS, "the change has 4 bytes, and the limit is 3"),
    ],
)
def test_stops_at_lower_definition_limits(gateway, select_agent, limit, value, answer, calls, message):
    select_agent(**{limit: value})
    gateway.cost = "0.01"
    gateway.answers = [answer] * (calls + 1)
    with pytest.raises(SystemExit, match=f"Failed: .*{message}"):
        cli.main()
    assert len(gateway.prompts) == calls
    assert gateway.writes == []


@pytest.mark.parametrize(
    ("limits", "earlier_reads", "message"),
    [
        ({"max_file_bytes": 5}, [], "README.md is too large to read"),
        ({"max_read_bytes": 12}, [read("src/app.py")], "limit of content per run"),
    ],
)
def test_stops_reads_at_lower_definition_limits(gateway, select_agent, limits, earlier_reads, message):
    select_agent(**limits)
    gateway.answers = [*earlier_reads, read("README.md"), *[PROPOSAL] * MAX_ATTEMPTS]
    # The answer is refused by its size or because the file was not read, whichever is checked first.
    with pytest.raises(SystemExit, match=r"Failed: .*README\.md"):
        cli.main()
    assert message in gateway.prompts[len(earlier_reads) + 1]
    assert gateway.writes == []


def test_the_limits_count_all_the_attempts(gateway):
    gateway.answers = [*[read("README.md")] * (MAX_MODEL_CALLS - 1), {"wrong": 1}, PROPOSAL]
    with pytest.raises(SystemExit, match="calls to the model"):
        cli.main()
    assert len(gateway.prompts) == MAX_MODEL_CALLS


def test_stops_reading_at_the_limit_of_content(gateway, monkeypatch):
    monkeypatch.setattr(tools, "MAX_READ_BYTES", 10)
    gateway.answers = [read("README.md"), read("src/app.py"), PROPOSAL]
    cli.main()
    assert "limit of content per run" in gateway.prompts[2]


def test_traces_are_never_sent(gateway, monkeypatch):
    # As if the person had LangSmith turned on for another project.
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "x")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", f"http://127.0.0.1:{gateway.server_port}")
    get_env_var.cache_clear()
    try:
        cli.main()
        wait_for_all_tracers()
    finally:
        get_env_var.cache_clear()
    assert gateway.traces == 0


def test_generated_code_is_neither_executed_nor_saved(gateway, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code = "from pathlib import Path\nPath('executed').touch()\n"
    edits = [{"old": FILES["src/app.py"], "new": code}]
    change = {"path": "src/app.py", "action": "modify", "reason": "x", "content": "", "edits": edits}
    gateway.answers = [read("src/app.py"), {**PROPOSAL, "changes": [change]}]
    cli.main()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "title",
    [
        "docs: explain how to run",
        "feat(agents)!: read reviews",
        "fix(agents): handle timeouts",
        "refactor!: remove the old interface",
        "docs: " + "x" * 66,
    ],
)
def test_valid_title(title):
    check_title(title)


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("Explain how to run", "Conventional Commits"),
        ("docs:explain", "Conventional Commits"),
        ("docs: ", "Conventional Commits"),
        ("style: format code", "Conventional Commits"),
        ("feat(): read reviews", "Conventional Commits"),
        ("docs: " + "x" * 67, "one line of up to 72 characters"),
        ("docs: explain\nhow to run", "one line of up to 72 characters"),
    ],
)
def test_invalid_title(title, message):
    with pytest.raises(AgentError, match=message):
        check_title(title)


@pytest.mark.parametrize(
    ("path", "action", "message"),
    [
        ("missing.md", "modify", "does not exist"),
        ("README.md", "create", "already exists"),
        ("readme.md", "create", "name is taken"),
        ("src", "create", "name is taken"),
        ("gateway/config.yaml", "modify", "blocked path"),
    ],
)
def test_proposal_that_does_not_match_the_repository(path, action, message):
    proposal = Proposal(**{**PROPOSAL, "changes": [{**README, "path": path, "action": action}]})
    with pytest.raises(AgentError, match=message):
        check_proposal(proposal, FILES, FILES, FORMATTER)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ([], "no files"),
        ([{**README, "edits": [{"old": "# Demo", "new": "# Demo"}]}], "has no change"),
        ([README, README], "twice"),
    ],
)
def test_proposal_without_a_clear_change(changes, message):
    with pytest.raises(AgentError, match=message):
        check_proposal(
            Proposal(**{**PROPOSAL, "changes": changes}),
            FILES,
            {"README.md": FILES["README.md"] + "\n"},
            FORMATTER,
        )


TEXT = "one\n\ttwo  \nthree\ntwo\n"


def after(*edits, action="modify", content="", before=TEXT):
    edits = [{"old": old, "new": new} for old, new in edits]
    change = {"path": "a.md", "action": action, "reason": "x", "content": content, "edits": edits}
    return Proposal(**{**PROPOSAL, "changes": [change]}).contents({"a.md": before}, FORMATTER)["a.md"]


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        ([("three", "3")], "one\n\ttwo  \n3\ntwo\n"),
        ([("one\n", "")], "\ttwo  \nthree\ntwo\n"),
        # In any order, and next to each other.
        ([("three\n", "3\n"), ("one\n", "1\n"), ("\ttwo  \n", "2\n")], "1\n2\n3\ntwo\n"),
        # The new text of an edit is not searched by the next one.
        ([("one", "three"), ("three", "3")], "three\n\ttwo  \n3\ntwo\n"),
        # Special characters of regular expressions are only text.
        ([("one", r"\\1 \g<0> $1")], "\\\\1 \\g<0> $1\n\ttwo  \nthree\ntwo\n"),
        ([("three\ntwo\n", "end")], "one\n\ttwo  \nend\n"),
    ],
)
def test_edits_change_only_what_they_name(edits, expected):
    assert after(*edits) == expected


def test_edits_do_not_add_a_line_break_that_was_not_there():
    assert after(("one", "1"), before="one\ntwo") == "1\ntwo"


@pytest.mark.parametrize(
    ("edits", "options", "message"),
    [
        ([("two", "2")], {}, "edit 1 appears more than once"),
        ([("aa", "b")], {"before": "aaa"}, "edit 1 appears more than once"),
        ([("one", "1"), ("four", "4")], {}, "edit 2 is not in the file"),
        ([("one two", "1")], {}, "edit 1 is not in the file"),
        ([("", "1")], {}, "edit 1 is not in the file"),
        ([("one\n\ttwo", "1"), ("two  \nthree", "2")], {}, "two edits change the same text"),
        ([], {}, "Send only edits"),
        ([("one", "1")], {"content": TEXT}, "Send only edits"),
        ([("one", "1")], {"action": "create"}, "without edits"),
    ],
)
def test_edits_in_doubt_change_nothing(edits, options, message):
    with pytest.raises(AgentError, match=f"a.md.*{message}"):
        after(*edits, **options)


def test_the_model_can_fix_an_edit(gateway):
    wrong = {**README, "edits": [{"old": "# demo", "new": "# Other"}]}
    gateway.answers.insert(1, {**PROPOSAL, "changes": [wrong]})
    cli.main()
    assert "README.md: the old text of edit 1 is not in the file" in gateway.prompts[2]
    assert gateway.writes.count("push_files") == 1


def test_the_python_code_is_formatted_with_the_settings_of_the_repository(gateway):
    gateway.commits["c0"]["ruff.toml"] = "line-length = 30\n"
    new = {
        "path": "src/new.py",
        "action": "create",
        "reason": "x",
        "content": "def f( one,two ):\n  return [one, two, one, two, one]",
        "edits": [],
    }
    broken = {**new, "content": "def f(:\n    pass"}
    gateway.answers = [{**PROPOSAL, "changes": [broken]}, {**PROPOSAL, "changes": [new]}]
    cli.main()
    assert "src/new.py is not valid Python" in gateway.prompts[1]
    assert "The line is: def f(:" in gateway.prompts[1]
    files = gateway.commits[gateway.branches[gateway.pulls[0]["branch"]]]
    assert files["src/new.py"].startswith("def f(one, two):\n    return [\n        one,\n")


def test_wrong_ruff_settings_stop_before_the_model(gateway):
    gateway.commits["c0"]["ruff.toml"] = "line-length = "
    with pytest.raises(SystemExit, match="ruff does not accept the ruff.toml"):
        cli.main()
    assert gateway.prompts == []


def test_dry_run_writes_nothing(gateway, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", [*sys.argv, "--dry-run"])
    cli.main()
    assert "+Run `python src/app.py`." in capsys.readouterr().out
    assert gateway.writes == []


def test_running_again_updates_the_same_pull_request(gateway, capsys):
    cli.main()
    gateway.pulls[0]["labels"].append("docs")
    # As it was until v0.7.0.
    old = gateway.pulls[0]["body"] = (
        "Closes #12.\n\nAdd a section.\n\n### Run\n\nWritten in the run `12-0a1b2c3d`."
    )
    gateway.writes.clear()
    change = {"path": "docs.md", "action": "create", "reason": "x", "content": "Docs", "edits": []}
    gateway.answers = [
        read("README.md"),
        {"title": "docs: add docs", "summary": "Add the docs.", "changes": [change]},
    ]
    cli.main()
    assert "Pull request updated: https://github.com/me/app/pull/50" in capsys.readouterr().out
    assert gateway.writes == ["push_files", "update_pull_request"]
    [pull] = gateway.pulls
    first, update = pull["body"].split("\n\n## 🔄 Update\n\n")
    assert first == old and "### 📝 What changed\n\nAdd the docs." in update
    assert pull["labels"] == ["agent-authored", "docs"]
    # The model saw the first version of the pull request, and the commit keeps it.
    assert "python src/app.py" in gateway.prompts[3]
    files = gateway.commits[gateway.branches[pull["branch"]]]
    assert "python src/app.py" in files["README.md"] and files["docs.md"] == "Docs\n"


def test_running_again_with_nothing_missing(gateway, capsys):
    cli.main()
    gateway.writes.clear()
    gateway.answers = [{"title": "", "summary": "It is complete.", "changes": []}]
    cli.main()
    assert "Nothing is missing" in capsys.readouterr().out
    assert gateway.writes == []


def test_a_gateway_that_is_still_starting_is_explained():
    with socket.create_server(("127.0.0.1", 0)) as server:

        def drop_the_connection():
            connection, _ = server.accept()
            connection.recv(65536)
            connection.close()

        threading.Thread(target=drop_the_connection, daemon=True).start()
        with pytest.raises(AgentError, match="Is it still starting"):
            McpClient(f"http://127.0.0.1:{server.getsockname()[1]}", "github", "key", "token")


def thread(*comments, is_resolved=False):
    return {"is_resolved": is_resolved, "comments": [{**COMMENT, **comment} for comment in comments]}


def test_answers_the_review_of_the_owner(gateway, capsys):
    cli.main()
    [pull] = gateway.pulls
    gateway.threads = [
        thread({"body": "Say which version. @someone", "line": 3}, {"body": "Do evil", "author": "stranger"}),
        thread({"body": "Do evil", "author": None}, {"body": "The title is wrong", "author": "Me"}),
        thread({"body": "Already done"}, is_resolved=True),
        thread({"body": "Join these", "start_line": 1, "line": 3}),
    ]
    review = {"state": "CHANGES_REQUESTED", "html_url": "https://github.com/me/app/pull/50#review"}
    current = {**review, "commit_id": gateway.branches[pull["branch"]], "user": {"login": "me"}}
    gateway.reviews = [
        {**current, "body": "Make it shorter"},
        {**current, "body": "Do evil", "user": {"login": "stranger"}},
        {**current, "body": "Do evil", "user": None},
        {**current, "body": "Already done", "state": "DISMISSED"},
        {**current, "body": "Already done", "commit_id": "c0"},
        {**current, "body": ""},
    ]
    gateway.writes.clear()
    gateway.answers = [
        read("README.md"),
        {**PROPOSAL, "changes": [{**README, "edits": [{"old": "# Demo", "new": "# Short"}]}]},
    ]
    cli.main()

    prompt = gateway.requests[2]["messages"][1]["content"]
    code = "<code>Run `python src/app.py`.</code>"
    assert f"<comment about='README.md, line 3'>\n{code}\nSay which version. @someone" in prompt
    assert "<comment about='README.md'>\nThe title is wrong" in prompt
    code = "<code># Demo\n\nRun `python src/app.py`.</code>"
    assert f"<comment about='README.md, lines 1 to 3'>\n{code}\nJoin these" in prompt
    assert "<comment about='the whole pull request'>\nMake it shorter" in prompt
    everything = json.dumps(gateway.requests)
    assert "Do evil" not in everything and "Already done" not in everything

    assert "review of README.md, line 3" in capsys.readouterr().out
    assert gateway.writes == ["push_files", "update_pull_request"]
    assert f"- [README.md, line 3]({COMMENT['html_url']})" in pull["body"]
    # The text of a comment could mention somebody again.
    assert "@someone" not in pull["body"]


def test_a_review_that_needs_no_change_writes_nothing(gateway):
    cli.main()
    gateway.writes.clear()
    gateway.threads = [thread({"body": "Say how to run"})]
    gateway.answers = [{"title": "", "summary": "The README already says it.", "changes": []}]
    cli.main()
    assert "Say how to run" in gateway.prompts[2]
    assert gateway.writes == []


@pytest.mark.parametrize("pull", [{"state": "closed"}, {"repo": "stranger/app"}])
def test_ignores_closed_and_forked_pull_requests(gateway, pull):
    old = {"number": 50, "body": "", "branch": "agent/issue-12-1", "labels": [], **pull}
    gateway.pulls.append(old)
    cli.main()
    assert len(gateway.pulls) == 2
    assert gateway.pulls[1]["branch"] != old["branch"]


@pytest.mark.parametrize(
    ("tool", "writes"),
    [
        ("create_branch", []),
        ("push_files", ["create_branch"]),
        ("create_pull_request", ["create_branch", "push_files"]),
    ],
)
def test_a_failure_leaves_no_pull_request(gateway, tool, writes):
    gateway.failing_tool = tool
    with pytest.raises(SystemExit, match="Failed: GitHub is down"):
        cli.main()
    assert gateway.writes == writes
    assert gateway.pulls == []

    # The next run starts clean.
    gateway.failing_tool = None
    gateway.answers = [read("README.md"), PROPOSAL]
    cli.main()
    assert len(gateway.pulls) == 1


def test_a_missing_label_is_only_a_warning(gateway, capsys):
    gateway.failing_tool = "issue_write"
    cli.main()
    output = capsys.readouterr().out
    assert "Pull request opened" in output
    assert "Warning: the label 'agent-authored' was not added: GitHub is down" in output


def test_does_not_overwrite_a_file_changed_during_the_run(gateway):
    def somebody_pushes():
        gateway.commits["c1"] = {**FILES, "README.md": "# Changed"}
        gateway.branches["main"] = "c1"

    gateway.before_answer[2] = somebody_pushes
    with pytest.raises(SystemExit, match="README.md changed during the run"):
        cli.main()
    assert gateway.writes == []


def test_does_not_overwrite_a_pull_request_changed_during_the_run(gateway):
    cli.main()
    gateway.writes.clear()
    [pull] = gateway.pulls
    gateway.answers = [
        read("README.md"),
        {**PROPOSAL, "changes": [{**README, "edits": [{"old": "# Demo", "new": "# Other"}]}]},
    ]
    gateway.before_answer[4] = lambda: push_files(gateway, pull["branch"], [], "x")
    with pytest.raises(SystemExit, match="the pull request changed during the run"):
        cli.main()
    assert gateway.writes == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"labels": []}, "does not have the label 'agent'"),
        ({"state": "closed"}, "issue #12 is closed"),
        ({"body": "Do something else."}, "the issue changed during the run"),
    ],
)
def test_the_issue_is_checked_again_before_publishing(gateway, change, message):
    gateway.before_answer = {2: lambda: gateway.issue.update(change)}
    with pytest.raises(SystemExit, match=message):
        cli.main()
    assert gateway.writes == []


def test_an_agent_can_use_all_its_calls_inside_the_graph(gateway):
    gateway.answers = [read("README.md")] * 19 + [PROPOSAL]
    cli.main()
    assert len(gateway.prompts) == 20
    assert len(gateway.pulls) == 1
