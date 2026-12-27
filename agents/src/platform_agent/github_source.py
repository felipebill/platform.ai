"""GitHub as a source of requests: an open issue of the owner with the label `agent`."""

import json
from collections.abc import Callable, Iterator

from .errors import Refused
from .events import RequestEvent, make_request_id
from .github import SOURCE, Repository, task_key
from .guardrails import AGENT_LABEL, check_issue
from .jira_source import is_copy


class GitHubSource:
    def __init__(self, repository: Repository, agent: str, comments: Callable[[], Repository]) -> None:
        """`comments` gives a repository whose token can write to issues. Only an answer needs it."""
        self.repository = repository
        self.agent = agent
        self.comments = comments
        self.scope = f"{repository.owner}/{repository.name}".lower()
        # Why an issue was left out, by its number.
        self.refused: dict[int, str] = {}

    def read_requests(self) -> Iterator[RequestEvent]:
        """The approved issues. An issue is one request, so it gives the same id each time."""
        self.refused = {}
        for issue in self.repository.open_issues(AGENT_LABEL):
            if is_copy(issue, self.repository.owner):
                continue
            try:
                # The worker checks it again, because the issue can change while it waits.
                check_issue(
                    number=issue.number,
                    author=issue.author,
                    labels=issue.labels,
                    state=issue.state,
                    owner=self.repository.owner,
                )
            except Refused as reason:
                self.refused[issue.number] = str(reason)
                continue
            yield RequestEvent(
                version=1,
                source=SOURCE,
                request_id=make_request_id(SOURCE, self.scope, f"issue/{issue.number}"),
                task_key=task_key(self.scope, issue.number),
                author=issue.author,
                text=f"# {issue.title}\n\n{issue.body}",
                agent=self.agent,
            )

    def reply(self, event: RequestEvent, text: str) -> None:
        """Comment on the issue."""
        source, scope, number = json.loads(event.task_key)
        if (source, scope) != (SOURCE, self.scope):
            raise Refused(f"the request {event.request_id} is not from {self.scope}")
        self.comments().comment(int(number), text)
