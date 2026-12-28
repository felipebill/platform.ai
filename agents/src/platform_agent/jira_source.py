"""Jira as a source of requests: a ticket with the label `agent`, copied to an issue on GitHub.

The workers only know issues of GitHub, so the copy is what they work on. The text of a ticket
becomes as public as the repository.
"""

import json
import re
from collections.abc import Callable, Iterator

from .errors import AgentError
from .events import RequestEvent, make_request_id
from .github import Issue, Repository, task_key
from .guardrails import AGENT_LABEL, is_from_owner
from .hiding import hide_secrets
from .jira import Jira, JiraError, JiraTemporaryError, Ticket
from .log import warn
from .writes import Write

SOURCE = "jira"

# In the text and not in an HTML comment, because the MCP server of GitHub takes those away.
_MARK = "Copied by platform.ai from the Jira ticket"
_PERSON = re.compile(r"\[~[^\]\s]*\]")
MAX_TITLE = 200


class JiraSource:
    def __init__(
        self,
        jira: Jira,
        repository: Repository,
        agent: str,
        writer: Callable[[], Repository],
        is_known: Callable[[str], bool],
    ) -> None:
        """`writer` gives a repository whose token can write to issues.

        `is_known` says whether the request with this id was already recorded.
        """
        self.jira = jira
        self.repository = repository
        self.agent = agent
        self.writer = writer
        self.is_known = is_known
        # Why a ticket was left out, by its key.
        self.refused: dict[str, str] = {}

    def approved(self) -> Iterator[Ticket]:
        """The new tickets that only the person of the token wrote and approved.

        Anybody in the project can edit a ticket or add a label, so its history is checked too.
        """
        self.refused = {}
        me = ""
        for ticket in self.jira.open_tickets(AGENT_LABEL):
            if self.is_known(self._request_id(ticket)):
                continue
            me = me or self.jira.me()
            if self.jira.writers(ticket) != {me}:
                self.refused[ticket.key] = f"ticket {ticket.key} was written or changed by another person"
                continue
            yield ticket

    def read_requests(self) -> Iterator[RequestEvent]:
        for ticket in self.approved():
            number = self._copy(ticket)
            title, body = _texts(ticket)
            event = RequestEvent(
                version=1,
                source=SOURCE,
                request_id=self._request_id(ticket),
                task_key=task_key(f"{self.repository.owner}/{self.repository.name}", number),
                author=ticket.creator,
                text=f"# {title}\n\n{body}",
                agent=self.agent,
            )
            try:
                self.reply(event, f"The agent will work on this ticket in {self._url(number)}")
            except AgentError as problem:
                warn(f"the link was not commented on the ticket {ticket.key}: {problem}")
            yield event

    def reply(self, event: RequestEvent, text: str) -> None:
        """Comment on the ticket."""
        source, project, ticket_id = json.loads(event.request_id)
        if (source, project) != (SOURCE, self._scope):
            raise AgentError(f"the request {event.request_id} is not from {self._scope}")
        self.jira.comment(ticket_id, text)

    def reply_end(self, event: RequestEvent, state: str, run_id: str) -> None:
        """Say how the work ended, with the link to the pull request."""
        number = int(json.loads(event.task_key)[2])
        issue = self._url(number)
        if state == "failed":
            text = f"The agent could not do this. See {issue}"
        elif state == "cancelled":
            text = f"The work on this was cancelled. See {issue}"
        elif pull := self._pull_request(number, run_id):
            text = f"The agent finished. Its pull request waits for a review: {pull}"
        else:
            text = f"The agent finished, and found nothing to change. See {issue}"
        try:
            self.reply(event, text)
        except JiraTemporaryError:
            raise
        except JiraError as problem:
            # Such as a ticket that was deleted. It must not keep the others without an answer.
            warn(f"the end was not commented on a ticket: {problem}")

    def _pull_request(self, number: int, run_id: str) -> str | None:
        # A run can also update the pull request that another one opened.
        found = self.repository.pull_request_from(
            f"agent/issue-{run_id}"
        ) or self.repository.open_pull_request(f"agent/issue-{number}-")
        return found.url if found else None

    def _copy(self, ticket: Ticket) -> int:
        """The number of the issue. It can exist, if the process stopped before the request was recorded."""
        mark = _mark(ticket)
        for issue in self.repository.open_issues(AGENT_LABEL):
            if is_copy(issue, self.repository.owner) and issue.body.rstrip().endswith(mark):
                self.repository.confirm(Write("issue", _texts(ticket)[0]), self._url(issue.number))
                return issue.number
        title, body = _texts(ticket)
        return self.writer().create_issue(title, f"{body}\n\n{mark}".strip(), [AGENT_LABEL])

    def _request_id(self, ticket: Ticket) -> str:
        return make_request_id(SOURCE, self._scope, ticket.id)

    @property
    def _scope(self) -> str:
        return self.jira.url.partition("://")[2].lower()

    def _url(self, number: int) -> str:
        return f"https://github.com/{self.repository.owner}/{self.repository.name}/issues/{number}"


def is_copy(issue: Issue, owner: str) -> bool:
    """Whether the issue came from here. The source of GitHub leaves it to this one."""
    return _MARK in issue.body and not is_from_owner(issue.author, owner)


def _mark(ticket: Ticket) -> str:
    return f"_{_MARK} {ticket.key} ({ticket.id})._"


def _texts(ticket: Ticket) -> tuple[str, str]:
    """What can be public. The name of an account of Jira says nothing on GitHub."""
    title, body = (_PERSON.sub("(a person)", hide_secrets(text)) for text in (ticket.title, ticket.body))
    return title[:MAX_TITLE], body
