"""What the agent reads from GitHub, always through the gateway."""

import json
from dataclasses import dataclass

from .errors import AgentError
from .mcp import McpClient


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    state: str
    author: str
    labels: frozenset[str]

    def as_prompt(self) -> str:
        return f"<issue number='{self.number}'>\n# {self.title}\n\n{self.body}\n</issue>"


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
            raise AgentError("the repository has too many files to list")
        return {item["path"]: item.get("size", 0) for item in tree["tree"] if item["type"] == "blob"}

    def read(self, path: str) -> str:
        return self._call("get_file_contents", path=path)
