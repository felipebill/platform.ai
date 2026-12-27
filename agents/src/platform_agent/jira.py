"""What the source reads from and writes to Jira Cloud, with the token of one person."""

import base64
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .errors import AgentError, ServiceError, TemporaryError, is_temporary

# Version 2 gives texts as text. Version 3 gives them as a tree.
_API = "/rest/api/2"
# What an agent receives, or what allows it to work.
_CHECKED_FIELDS = frozenset({"summary", "description", "labels"})


class JiraError(ServiceError):
    """Jira refused a request."""


class JiraTemporaryError(JiraError, TemporaryError):
    """The same, but it may work in a moment."""


@dataclass(frozen=True)
class Ticket:
    # The key changes when the ticket moves to another project, and the id never does.
    id: str
    key: str
    title: str
    body: str
    creator: str


class Jira:
    def __init__(self, url: str, email: str, token: str, project: str) -> None:
        # Without HTTPS, anybody on the way could read the token.
        if not re.fullmatch(r"(https://[^/\s?#@]+|http://127\.0\.0\.1:\d+)/?", url):
            raise AgentError("JIRA_URL must be an address such as https://you.atlassian.net")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", project):
            raise AgentError("JIRA_PROJECT must be the key of a project, such as PLAT")
        self.url = url.rstrip("/")
        self.project = project
        self.headers = {
            "Authorization": f"Basic {base64.b64encode(f'{email}:{token}'.encode()).decode()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "platform-agent",
        }

    def me(self) -> str:
        """The account of the token."""
        return self._request("/myself")["accountId"]

    def open_tickets(self, label: str) -> list[Ticket]:
        """From the oldest to the newest."""
        query = {
            "jql": f'project = "{self.project}" AND labels = "{label}" AND statusCategory != Done '
            "ORDER BY created ASC",
            "fields": "summary,description,creator",
            "maxResults": "100",
        }
        found: list[Ticket] = []
        while True:
            page = self._request("/search/jql", query)
            found += map(_ticket, page["issues"])
            if not page.get("nextPageToken"):
                return found
            query["nextPageToken"] = page["nextPageToken"]

    def writers(self, ticket: Ticket) -> set[str | None]:
        """The accounts that wrote its text or changed its labels. Nobody, for an account that was deleted."""
        found: set[str | None] = {ticket.creator}
        start = 0
        while True:
            page = self._request(
                f"/issue/{ticket.id}/changelog", {"startAt": str(start), "maxResults": "100"}
            )
            for change in page["values"]:
                if any(item["field"] in _CHECKED_FIELDS for item in change["items"]):
                    found.add((change.get("author") or {}).get("accountId"))
            start += len(page["values"])
            if page.get("isLast", True) or not page["values"]:
                return found

    def comment(self, ticket_id: str, text: str) -> None:
        self._request(f"/issue/{urllib.parse.quote(ticket_id, safe='')}/comment", body={"body": text})

    def _request(self, path: str, query: dict[str, str] | None = None, body: dict | None = None) -> Any:
        url = f"{self.url}{_API}{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, data, self.headers), timeout=30
            ) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            hint = {
                401: "check JIRA_EMAIL and JIRA_API_TOKEN, which can be too old",
                404: "check JIRA_URL, and that this account can see the ticket",
            }
            detail = hint.get(error.code) or error.read().decode(errors="replace")[:500]
            kind = JiraTemporaryError if is_temporary(error.code) else JiraError
            raise kind(f"Jira refused a request (HTTP {error.code}): {detail}") from error
        except (OSError, http.client.HTTPException) as error:
            raise JiraTemporaryError(f"cannot reach Jira: {error}") from error
        except ValueError as error:
            raise JiraError("the answer of Jira is not JSON. Check JIRA_URL") from error


def _ticket(data: dict[str, Any]) -> Ticket:
    fields = data["fields"]
    body = fields.get("description") or ""
    if not isinstance(body, str):
        raise JiraError(f"the description of {data['key']} is not a text")
    creator = (fields.get("creator") or {}).get("accountId", "")
    return Ticket(data["id"], data["key"], fields["summary"], body, creator)
