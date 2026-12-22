"""What the agent reads from GitHub, always through the gateway."""

import json
from dataclasses import dataclass

from .mcp import McpClient

AGENT_LABEL = "agent"


class IssueRefused(Exception):
    """The agent must not work on this issue."""


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    state: str
    author: str
    labels: frozenset[str]


class Repository:
    def __init__(self, client: McpClient, repo: str) -> None:
        self.client = client
        self.owner, _, self.name = repo.partition("/")

    def _call(self, tool: str, **arguments: object) -> str:
        return self.client.call_tool(f"github-{tool}", {"owner": self.owner, "repo": self.name, **arguments})

    def issue(self, number: int) -> Issue:
        data = json.loads(self._call("issue_read", method="get", issue_number=number))
        return Issue(
            number=data["number"],
            title=data["title"],
            body=data.get("body") or "",
            state=data["state"],
            author=data["user"]["login"],
            labels=frozenset(data.get("labels") or []),
        )

    def files(self) -> dict[str, int]:
        """Path and size of every file on the default branch."""
        tree = json.loads(self._call("get_repository_tree", recursive=True))
        if tree.get("truncated"):
            raise IssueRefused("the repository has too many files to list")
        return {item["path"]: item.get("size", 0) for item in tree["tree"] if item["type"] == "blob"}

    def read(self, path: str) -> str:
        return self._call("get_file_contents", path=path)


def check_allowed(issue: Issue, owner: str) -> None:
    """Refuse anything the owner of the repository did not write and approve.

    The repository is public: anyone can open an issue, and its text is given to
    the model. Only people with write access can add a label.
    """
    if issue.author.lower() != owner.lower():
        raise IssueRefused(f"issue #{issue.number} was opened by {issue.author}, not by {owner}")
    if AGENT_LABEL not in issue.labels:
        raise IssueRefused(f"issue #{issue.number} does not have the label '{AGENT_LABEL}'")
    if issue.state.lower() != "open":
        raise IssueRefused(f"issue #{issue.number} is {issue.state}")
