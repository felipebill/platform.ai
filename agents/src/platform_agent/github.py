"""What the agent reads from and writes to GitHub, always through the gateway."""

import json
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from .errors import AgentError
from .events import make_task_key
from .guardrails import is_from_owner
from .mcp import McpClient, McpError

SOURCE = "github"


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
    is_open: bool = True


@dataclass(frozen=True)
class Comment:
    """What the owner wrote in a review. Without a path, it is about the whole pull request."""

    text: str
    url: str
    path: str = ""
    lines: tuple[int, int] | None = None
    # The text of the lines, because the model does not see their numbers.
    code: str = ""

    @property
    def place(self) -> str:
        if not self.path:
            return "the whole pull request"
        if not self.lines:
            return self.path
        first, last = self.lines
        return f"{self.path}, line {last}" if first == last else f"{self.path}, lines {first} to {last}"

    def as_prompt(self) -> str:
        code = f"<code>{self.code}</code>\n" if self.code else ""
        return f"<comment about='{self.place}'>\n{code}{self.text}\n</comment>"


@dataclass(frozen=True)
class IssueComment:
    """A comment in the conversation of an issue. Anyone can write one."""

    author: str | None
    text: str
    url: str


def task_key(repo: str, number: int) -> str:
    """The name of the work on an issue, for the lock. GitHub ignores the case of the repository."""
    return make_task_key(SOURCE, repo.lower(), str(number))


class Repository:
    """The default branch, or the commit in `commit` once it is set."""

    def __init__(self, client: McpClient, repo: str, before_write: Callable[[], None] | None = None) -> None:
        """`before_write` raises an error when this run is not allowed to write any more."""
        self.client = client
        self.before_write = before_write
        self.owner, _, self.name = repo.partition("/")
        self.commit: str | None = None

    def _call(self, tool: str, **arguments: object) -> str:
        return self.client.call_tool(f"github-{tool}", {"owner": self.owner, "repo": self.name, **arguments})

    def _write(self, tool: str, **arguments: object) -> str:
        """Every call that changes something on GitHub comes through here."""
        if self.before_write:
            self.before_write()
        return self._call(tool, **arguments)

    def issue(self, number: int) -> Issue:
        return _issue(json.loads(self._call("issue_read", method="get", issue_number=number)))

    def open_issues(self, label: str) -> list[Issue]:
        """From the oldest to the newest."""
        found = []
        cursor: dict[str, str] = {}
        while True:
            reply = json.loads(
                self._call(
                    "list_issues",
                    state="OPEN",
                    labels=[label],
                    orderBy="CREATED_AT",
                    direction="ASC",
                    perPage=100,
                    **cursor,
                )
            )
            found += map(_issue, reply["issues"])
            if not reply["pageInfo"]["hasNextPage"]:
                return found
            cursor = {"after": reply["pageInfo"]["endCursor"]}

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
        page = 1
        while pulls := json.loads(self._call("list_pull_requests", state="open", perPage=100, page=page)):
            for pull in pulls:
                if self._is_own(pull) and pull["head"]["ref"].startswith(branch_prefix):
                    return _pull_request(pull)
            page += 1
        return None

    def pull_request_from(self, branch: str) -> PullRequest | None:
        """The pull request of a branch, also when it was closed. The newest one, if there are more."""
        head = f"{self.owner}:{branch}"
        reply = self._call("list_pull_requests", state="all", head=head, perPage=100, page=1)
        # Compared again, because GitHub ignores a filter that it does not understand.
        found = [pull for pull in json.loads(reply) if self._is_own(pull) and pull["head"]["ref"] == branch]
        return _pull_request(max(found, key=lambda pull: pull["number"])) if found else None

    def _is_own(self, pull: dict[str, Any]) -> bool:
        """Whether the branch is in this repository, and not in a fork."""
        source = (pull["head"].get("repo") or {}).get("full_name", "")
        return source.lower() == f"{self.owner}/{self.name}".lower()

    def review(self, pull_request: PullRequest, files: Collection[str]) -> list[Comment]:
        """What the owner asked for and is still open. Anyone can comment, so the rest is left out."""
        return [*self._review_texts(pull_request), *self._review_threads(pull_request, files)]

    def _review_texts(self, pull_request: PullRequest) -> list[Comment]:
        """The text of the reviews of the current commit. It cannot be resolved, so a new commit ends it."""
        found = []
        page = 1
        while reviews := self._read_pull_request(pull_request, "get_reviews", page=page):
            for review in reviews:
                author = (review.get("user") or {}).get("login")
                is_current = review.get("commit_id") == pull_request.commit and review["state"] != "DISMISSED"
                if is_current and review.get("body") and is_from_owner(author, self.owner):
                    found.append(Comment(review["body"], review["html_url"]))
            page += 1
        return found

    def _review_threads(self, pull_request: PullRequest, files: Collection[str]) -> list[Comment]:
        """The comments on the code, without the conversations that were resolved."""
        found = []
        cursor: dict[str, str] = {}
        while True:
            reply = self._read_pull_request(pull_request, "get_review_comments", **cursor)
            for thread in reply["review_threads"]:
                if thread["is_resolved"]:
                    continue
                for comment in thread["comments"]:
                    if comment.get("body") and is_from_owner(comment.get("author"), self.owner):
                        path, last = comment["path"], comment.get("line")
                        # GitHub gives no line when a later commit changed it.
                        lines = (comment.get("start_line") or last, last) if last else None
                        code = self._lines(path, *lines) if lines and path in files else ""
                        found.append(Comment(comment["body"], comment["html_url"], path, lines, code))
            if not reply["pageInfo"]["hasNextPage"]:
                return found
            cursor = {"after": reply["pageInfo"]["endCursor"]}

    def _read_pull_request(self, pull_request: PullRequest, method: str, **arguments: object) -> Any:
        number = pull_request.number
        return json.loads(
            self._call("pull_request_read", method=method, pullNumber=number, perPage=100, **arguments)
        )

    def _lines(self, path: str, first: int, last: int) -> str:
        return "\n".join(self.read(path).splitlines()[first - 1 : last])

    def create_branch(self, branch: str) -> bool:
        """Whether it was created now. It is not an error if it was already there."""
        try:
            self._write("create_branch", branch=branch)
        except McpError as error:
            if "Reference already exists" not in str(error):
                raise
            return False
        return True

    def has_files(self, branch: str, files: Mapping[str, str]) -> bool:
        """Whether the branch has exactly these contents."""
        for path, content in files.items():
            try:
                found = self._call("get_file_contents", path=path, ref=f"refs/heads/{branch}")
            except McpError as error:
                # Any other error leaves the doubt, and a doubt must not end in a second commit.
                if "does not exist in the repository" not in str(error):
                    raise
                return False
            if found != content:
                return False
        return True

    def commit_files(self, branch: str, message: str, files: dict[str, str]) -> None:
        """Commit all the files at once: either all of them arrive, or none."""
        contents = [{"path": path, "content": content} for path, content in files.items()]
        self._write("push_files", branch=branch, message=message, files=contents)

    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        reply = json.loads(self._write("create_pull_request", head=branch, base=base, title=title, body=body))
        number = int(reply["url"].rsplit("/", 1)[1])
        return PullRequest(number, reply["url"], body, branch, commit="", labels=frozenset())

    def update_body(self, pull_request: PullRequest, body: str) -> None:
        self._write("update_pull_request", pullNumber=pull_request.number, body=body)

    def issue_comments(self, number: int) -> list[IssueComment]:
        """All of them, from the oldest to the newest."""
        found = []
        page = 1
        while comments := json.loads(
            self._call("issue_read", method="get_comments", issue_number=number, perPage=100, page=page)
        ):
            for comment in comments:
                author = (comment.get("user") or {}).get("login")
                found.append(IssueComment(author, comment.get("body") or "", comment["html_url"]))
            page += 1
        return found

    def comment(self, issue_number: int, text: str) -> None:
        self._write("add_issue_comment", issue_number=issue_number, body=text)

    def create_issue(self, title: str, body: str, labels: Collection[str]) -> int:
        """Returns its number."""
        reply = json.loads(
            self._write("issue_write", method="create", title=title, body=body, labels=sorted(labels))
        )
        return int(reply["url"].rsplit("/", 1)[1])

    def add_label(self, pull_request: PullRequest, label: str) -> None:
        # The tool replaces the whole list, so the existing labels are sent again.
        labels = sorted(pull_request.labels | {label})
        self._write("issue_write", method="update", issue_number=pull_request.number, labels=labels)


def _issue(data: dict[str, Any]) -> Issue:
    return Issue(
        number=data["number"],
        title=data["title"],
        body=data.get("body") or "",
        state=data["state"],
        # GitHub gives no author when the account was deleted.
        author=(data.get("user") or {}).get("login") or "",
        labels=frozenset(data.get("labels") or []),
    )


def _pull_request(data: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=data["number"],
        url=data["html_url"],
        body=data.get("body") or "",
        branch=data["head"]["ref"],
        commit=data["head"]["sha"],
        labels=frozenset(data.get("labels") or []),
        is_open=data["state"] == "open",
    )
