"""What the agent reads from and writes to GitHub, always through the gateway."""

import json
from collections.abc import Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from .errors import AgentError, ServiceError
from .events import make_task_key
from .guardrails import is_from_owner
from .mcp import McpClient, McpError
from .writes import PullRequestState, Write, WriteRecorder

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

    def __init__(
        self,
        client: McpClient,
        repo: str,
        before_write: Callable[[], None] | None = None,
        *,
        record: WriteRecorder,
    ) -> None:
        """`before_write` raises an error when this run is not allowed to write any more."""
        self.client = client
        self.before_write = before_write
        self.record = record
        self.owner, _, self.name = repo.partition("/")
        self.commit: str | None = None

    def _call(self, tool: str, **arguments: object) -> str:
        return self.client.call_tool(f"github-{tool}", {"owner": self.owner, "repo": self.name, **arguments})

    def _write(self, write: Write, tool: str, *, result: str = "", **arguments: object) -> str:
        """Every call that changes something on GitHub comes through here, and is recorded.

        `result` is for a tool whose answer has no link.
        """
        if self.before_write:
            self.before_write()
        number = self.record.start(write)
        try:
            reply = self._call(tool, **arguments)
        except AgentError as error:
            # The error of GitHub is the one to show.
            with suppress(ServiceError):
                self.record.failed(number, error)
            raise
        link = self._link(reply) or result
        last = link.rpartition("/")[2]
        is_opened = write.kind == "pull request" and last.isdecimal()
        self.record.done(number, link, int(last) if is_opened else None)
        return reply

    def _link(self, reply: str) -> str:
        """The page of what was written. Most tools say it, and the one that commits says the commit."""
        try:
            data = json.loads(reply)
        except ValueError:
            return ""
        if not isinstance(data, dict):
            return ""
        commit = data.get("object")
        if data.get("ref") and isinstance(commit, dict) and commit.get("sha"):
            return f"{self._url}/commit/{commit['sha']}"
        link = data.get("url")
        return link if isinstance(link, str) and link.startswith("https://github.com/") else ""

    @property
    def _url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"

    def confirm(self, write: Write, link: str) -> None:
        """What a run wanted to write is already there. If it does not know that it did it, now it does."""
        self.record.confirm(write, link)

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

    def pull_request_state(self, number: int) -> PullRequestState:
        pull = json.loads(self._call("pull_request_read", method="get", pullNumber=number))
        if pull["merged"]:
            return "merged"
        return "open" if pull["state"] == "open" else "closed"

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
        write, link = Write("branch", branch), f"{self._url}/tree/{branch}"
        try:
            self._write(write, "create_branch", result=link, branch=branch)
        except McpError as error:
            if "Reference already exists" not in str(error):
                raise
            self.confirm(write, link)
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
        self._write(commit_to(branch), "push_files", branch=branch, message=message, files=contents)

    def confirm_commit(self, branch: str) -> None:
        self.confirm(commit_to(branch), f"{self._url}/commits/{branch}")

    def create_pull_request(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        write = Write("pull request", branch)
        reply = json.loads(
            self._write(write, "create_pull_request", head=branch, base=base, title=title, body=body)
        )
        number = int(reply["url"].rsplit("/", 1)[1])
        return PullRequest(number, reply["url"], body, branch, commit="", labels=frozenset())

    def update_body(self, pull_request: PullRequest, body: str) -> None:
        self._write(
            text_of(pull_request),
            "update_pull_request",
            result=pull_request.url,
            pullNumber=pull_request.number,
            body=body,
        )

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

    def comment(self, issue_number: int, text: str) -> str:
        """Returns the link of the comment, or nothing when GitHub did not say it."""
        write = comment_on(issue_number, text)
        # When the answer of an attempt before got lost, only the issue can say if it is there.
        if self.record.is_open(write):
            for comment in self.issue_comments(issue_number):
                if _lines(comment.text) == _lines(text):
                    self.confirm(write, comment.url)
                    return comment.url
        return self._link(self._write(write, "add_issue_comment", issue_number=issue_number, body=text))

    def create_issue(self, title: str, body: str, labels: Collection[str]) -> int:
        """Returns its number."""
        reply = json.loads(
            self._write(
                Write("issue", title),
                "issue_write",
                method="create",
                title=title,
                body=body,
                labels=sorted(labels),
            )
        )
        return int(reply["url"].rsplit("/", 1)[1])

    def add_label(self, pull_request: PullRequest, label: str) -> None:
        # The tool replaces the whole list, so the existing labels are sent again.
        labels = sorted(pull_request.labels | {label})
        self._write(
            label_of(pull_request, label),
            "issue_write",
            result=pull_request.url,
            method="update",
            issue_number=pull_request.number,
            labels=labels,
        )


def commit_to(branch: str) -> Write:
    return Write("commit", branch)


def text_of(pull_request: PullRequest) -> Write:
    return Write("text of the pull request", f"#{pull_request.number}", pull_request.number)


def label_of(pull_request: PullRequest, label: str) -> Write:
    return Write("label", f"{label} on #{pull_request.number}", pull_request.number)


def comment_on(issue_number: int, text: str) -> Write:
    return Write("comment", f"on #{issue_number}", key=sha256(text.encode()).hexdigest())


def _lines(text: str) -> list[str]:
    """GitHub can change the ends of the lines."""
    return text.strip().splitlines()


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
