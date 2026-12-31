"""The fake GitHub and the fake model of the end-to-end tests, as a service.

The platform sees the gateway. The tests use the addresses under /e2e to add an issue, to say what goes
wrong, and to read what the platform wrote.
"""

import json
import threading
from itertools import count

from fake_gateway import ISSUE, PROPOSAL, FakeGateway, Handler, read

PORT = 4000
PLAN = {
    "summary": "Add a section with the command.",
    "files": [{"path": "README.md", "change": "Add how to run."}],
}
# What the planner answers after a person asks for it. Another reason would not change the plan.
REASON = "Use one line"
SHORTER_PLAN = {**PLAN, "summary": "Add one line."}


class Service(Handler):
    def do_GET(self):
        if self.path != "/e2e/state":
            return self.reply({}, status=404)
        github = self.server
        return self.reply(
            {
                "writes": github.writes,
                "pull_requests": github.list_pulls("all"),
                "calls_of_the_coder": len(github.prompts),
                "is_reviewing": github.is_reviewing.is_set(),
            }
        )

    def do_POST(self):
        actions = {
            "/e2e/reset": self.server.reset,
            "/e2e/issues": self.server.add_issue,
            "/e2e/refuse-branches": self.server.refuse_branches,
            "/e2e/accept-branches": self.server.accept_branches,
            "/e2e/hold-review": self.server.hold_review,
            "/e2e/release-review": self.server.release_review,
        }
        if action := actions.get(self.path):
            return self.reply(action() or {})
        return super().do_POST()

    def chat(self, body):
        kind = body["response_format"]["json_schema"]["name"]
        if kind == "Plan":
            has_read = any(message["role"] == "tool" for message in body["messages"])
            plan = SHORTER_PLAN if REASON in json.dumps(body["messages"]) else PLAN
            self.server.plan_answers = [plan if has_read else read("README.md")]
        elif kind == "Review" and self.server.is_held:
            # Only the first one. The worker that continues gets its answer at once.
            self.server.is_held = False
            self.server.is_reviewing.set()
            self.server.can_review.wait(60)
        return super().chat(body)


class Fake(FakeGateway):
    def __init__(self):
        super().__init__(("0.0.0.0", PORT), Service)  # noqa: S104 - only the containers of the tests reach it
        self.numbers = count(1)
        self.reset()

    def reset(self):
        """A GitHub without issues, where nothing was written yet and nothing goes wrong."""
        self.approved = []
        self.commits = {"c0": self.commits["c0"]}
        self.branches = {"main": "c0"}
        self.pulls, self.writes, self.conversation, self.prompts = [], [], [], []
        self.answers = [read("README.md"), PROPOSAL]
        self.failing_tool = None
        self.is_held = False
        self.is_reviewing, self.can_review = threading.Event(), threading.Event()

    def add_issue(self):
        """An issue that the owner approved."""
        number = next(self.numbers)
        # The platform remembers the issues of the other scenarios, so each one has its own.
        self.issue = {**ISSUE, "number": number, "title": f"{ISSUE['title']} ({number})"}
        # The last one, because the source can read it at any time.
        self.approved = [{**self.issue, "state": "OPEN"}]
        return {"number": number, "title": self.issue["title"]}

    def refuse_branches(self):
        self.tool_errors = ["GitHub refuses the branch"]
        self.failing_tool = "create_branch"

    def accept_branches(self):
        self.failing_tool = None

    def hold_review(self):
        self.is_held = True

    def release_review(self):
        self.can_review.set()


if __name__ == "__main__":
    Fake().serve_forever()
