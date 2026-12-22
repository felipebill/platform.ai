"""What the agent reads from and writes to GitHub, always through the gateway."""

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


@dataclass(frozen=True)
class File:
    size: int
    sha: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    body: str
    branch: str
    commit: str
    labels: frozenset[str]


class Repository:
    """The default branch, or the commit in `commit` once it is set."""

    def __init__(self, client: McpClient, repo: str) -> None:
        self.client = client
        self.owner, _, self.name = repo.partition("/")
        self.commit: str | None = None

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

    def files(self) -> dict[str, File]:
        """Every file, by path."""
        at_commit = {"tree_sha": self.commit} if self.commit else {}
        tree = json.loads(self._call("get_repository_tree", recursive=True, **at_commit))
        if tree.get("truncated"):
            raise AgentError("the repository has too many files to list")
        blobs = [item for item in tree["tree"] if item["type"] == "blob"]
        return {item["path"]: File(item.get("size", 0), item["sha"]) for item in blobs}

    def read(self, path: str) -> str:
        at_commit = {"sha": self.commit} if self.commit else {}
        return self._call("get_file_contents", path=path, **at_commit)

    def open_pull_request(self, branch_prefix: str) -> PullRequest | None:
        """The open pull request from a branch of this repository, never from a fork."""
        full_name = f"{self.owner}/{self.name}".lower()
        page = 1
        while pulls := json.loads(self._call("list_pull_requests", state="open", perPage=100, page=page)):
            for pull in pulls:
                head = pull["head"]
                source = (head.get("repo") or {}).get("full_name", "").lower()
                if source == full_name and head["ref"].startswith(branch_prefix):
                    return PullRequest(
                        number=pull["number"],
                        url=pull["html_url"],
                        body=pull.get("body") or "",
                        branch=head["ref"],
                        commit=head["sha"],
                        labels=frozenset(pull.get("labels") or []),
                    )
            page += 1
        return None

    def create_branch(self, branch: str) -> None:
        self._call("create_branch", branch=branch)

    def commit_files(self, branch: str, message: str, files: dict[str, str]) -> None:
        """Commit all the files at once: either all of them arrive, or none."""
        contents = [{"path": path, "content": content} for path, content in files.items()]
        self._call("push_files", branch=branch, message=message, files=contents)

    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        reply = json.loads(self._call("create_pull_request", head=branch, base=base, title=title, body=body))
        number = int(reply["url"].rsplit("/", 1)[1])
        return PullRequest(number, reply["url"], body, branch, commit="", labels=frozenset())

    def update_body(self, pull_request: PullRequest, body: str) -> None:
        self._call("update_pull_request", pullNumber=pull_request.number, body=body)

    def add_label(self, pull_request: PullRequest, label: str) -> None:
        # The tool replaces the whole list, so the existing labels are sent again.
        labels = sorted(pull_request.labels | {label})
        self._call("issue_write", method="update", issue_number=pull_request.number, labels=labels)
