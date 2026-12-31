"""The fake GitHub and the fake model of the end-to-end tests, as a service.

The platform sees the gateway. The tests use the addresses under /e2e to add an issue, and to read what
the platform wrote.
"""

from itertools import count

from fake_gateway import ISSUE, PROPOSAL, FakeGateway, Handler, read

PORT = 4000


class Service(Handler):
    def do_GET(self):
        if self.path != "/e2e/state":
            return self.reply({}, status=404)
        github = self.server
        return self.reply({"writes": github.writes, "pull_requests": github.list_pulls("all")})

    def do_POST(self):
        if self.path == "/e2e/issues":
            return self.reply(self.server.add_issue())
        return super().do_POST()


class Fake(FakeGateway):
    def __init__(self):
        super().__init__(("0.0.0.0", PORT), Service)  # noqa: S104 - only the containers of the tests reach it
        self.numbers = count(1)
        self.approved = []

    def add_issue(self):
        """An approved issue, in a GitHub where nothing was written yet."""
        number = next(self.numbers)
        # The platform remembers the issues of the other scenarios, so each one has its own.
        self.issue = {**ISSUE, "number": number, "title": f"{ISSUE['title']} ({number})"}
        self.commits = {"c0": self.commits["c0"]}
        self.branches = {"main": "c0"}
        self.pulls, self.writes, self.conversation = [], [], []
        self.answers = [read("README.md"), PROPOSAL]
        # The last one, because the source can read it at any time.
        self.approved = [{**self.issue, "state": "OPEN"}]
        return {"number": number, "title": self.issue["title"]}


if __name__ == "__main__":
    Fake().serve_forever()
