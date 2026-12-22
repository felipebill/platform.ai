"""Run the command against a fake gateway that speaks MCP and the OpenAI API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from platform_agent import cli
from platform_agent.errors import AgentError
from platform_agent.guardrails import MAX_ATTEMPTS
from platform_agent.planner import Change, Plan, check_plan

FILES = {"README.md": "# Demo", "src/app.py": "print('hi')"}
ISSUE = {
    "number": 12,
    "title": "Explain how to run",
    "body": "Add a section to the README.",
    "state": "open",
    "user": {"login": "me"},
    "labels": ["agent"],
}
PLAN = {
    "summary": "Add a section.",
    "changes": [{"path": "README.md", "action": "modify", "reason": "Add how to run."}],
}
NEW_README = {"files": [{"path": "README.md", "content": "# Demo\n\nRun `python src/app.py`.\n"}]}


class FakeGateway(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.issue = dict(ISSUE)
        self.answers = [{"paths": ["README.md", "made-up.md"]}, PLAN, NEW_README]
        self.prompts = []
        self.headers_seen = []


class Handler(BaseHTTPRequestHandler):
    server: FakeGateway

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/chat/completions":
            return self.reply(self.chat(body))
        assert self.path == "/github/mcp"
        self.server.headers_seen.append(self.headers["x-mcp-github-authorization"])
        if body["method"] == "tools/call":
            result = self.tool(body["params"]["name"], body["params"]["arguments"])
        else:
            result = {"protocolVersion": "2025-06-18"}
        return self.reply({"jsonrpc": "2.0", "id": body.get("id"), "result": result})

    def chat(self, body):
        self.server.prompts.append(body["messages"][-1]["content"])
        message = {"role": "assistant", "content": json.dumps(self.server.answers.pop(0))}
        return {
            "id": "1",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100},
        }

    def tool(self, name, arguments):
        assert (arguments["owner"], arguments["repo"]) == ("me", "app")
        if name == "github-issue_read":
            return text(json.dumps(self.server.issue))
        if name == "github-get_repository_tree":
            tree = [{"path": path, "type": "blob", "size": len(body)} for path, body in FILES.items()]
            return text(json.dumps({"tree": [*tree, {"path": "src", "type": "tree"}], "truncated": False}))
        assert name == "github-get_file_contents"
        file = {"type": "resource", "resource": {"uri": "repo://x", "text": FILES[arguments["path"]]}}
        return {"content": [*text("successfully downloaded text file")["content"], file]}

    def reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


def text(value):
    return {"content": [{"type": "text", "text": value}]}


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    server = FakeGateway()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(cli, "installation_token", lambda env, repo: "ghs_test")
    monkeypatch.setenv("LITELLM_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LITELLM_API_KEY", "sk-virtual")
    monkeypatch.setattr("sys.argv", ["platform-agent", "run", "--issue", "12", "--repo", "me/app"])
    yield server
    server.shutdown()


def test_prints_the_plan_and_the_diff(gateway, capsys):
    cli.main()
    output = capsys.readouterr().out
    assert "modify  README.md" in output
    assert "Files read: README.md\n" in output
    assert "+Run `python src/app.py`." in output
    assert "Calls to the model: 3. Tokens used: 300." in output
    # The content of the chosen file reaches the model, and only with the App's token.
    assert "<file path='README.md'>\n# Demo" in gateway.prompts[1]
    assert set(gateway.headers_seen) == {"Bearer ghs_test"}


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
    gateway.answers.insert(2, {"files": [{"path": ".github/workflows/ci.yml", "content": "on: push"}]})
    cli.main()
    assert "blocked path: .github/workflows/ci.yml" in gateway.prompts[3]
    assert "ci.yml" not in capsys.readouterr().out


def test_generated_code_is_neither_executed_nor_saved(gateway, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    code = "from pathlib import Path\nPath('executed').touch()\n"
    gateway.answers = [
        {"paths": []},
        {"summary": "x", "changes": [{"path": "src/app.py", "action": "modify", "reason": "x"}]},
        {"files": [{"path": "src/app.py", "content": code}]},
    ]
    cli.main()
    assert list(tmp_path.iterdir()) == []
    # A file of the plan is read even when the model did not ask for it.
    assert "print('hi')" in gateway.prompts[2]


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
def test_plan_that_does_not_match_the_repository(path, action, message):
    plan = Plan(summary="x", changes=[Change(path=path, action=action, reason="x")])
    with pytest.raises(AgentError, match=message):
        check_plan(plan, {path: 10 for path in FILES})
