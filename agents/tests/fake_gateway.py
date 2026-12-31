"""A fake gateway that speaks MCP and the OpenAI API, with a small GitHub behind it.

Only the standard library is here, because the end-to-end tests run it in a container (e2e/fake.py).
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
APPROVED = {"approved": True, "problems": []}


def read(*paths):
    """An answer of the model that asks for files instead of finishing."""
    return {"tools": [("get_file_contents", {"path": path}) for path in paths]}


class FakeGateway(ThreadingHTTPServer):
    def __init__(self, address=("127.0.0.1", 0), handler=None):
        super().__init__(address, handler or Handler)
        self.issue = dict(ISSUE)
        # What `list_issues` finds, in capital letters as in GitHub.
        self.approved = [{**ISSUE, "state": "OPEN"}]
        self.answers = [read("README.md"), PROPOSAL]
        # The reviewer is apart, so that a test about the coder does not depend on it.
        self.review_answers = []
        self.review_requests = []
        # The supervisor of a team.
        self.choices = []
        self.choice_requests = []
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
        elif kind == "Choice":
            self.server.choice_requests.append(body)
        else:
            self.server.requests.append(body)
            self.server.prompts.append(body["messages"][-1]["content"])
            self.server.before_answer.pop(len(self.server.prompts), lambda: None)()
            self.server.tools_offered |= {tool["function"]["name"] for tool in body["tools"]}
        if kind == "Plan":
            answer = self.server.plan_answers.pop(0)
        elif kind == "Review":
            answer = self.server.review_answers.pop(0) if self.server.review_answers else APPROVED
        elif kind == "Choice":
            answer = self.server.choices.pop(0)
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
