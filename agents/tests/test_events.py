"""Exercise the common request contract without a real source or queue."""

import json
from collections.abc import Iterable

import pytest
from platform_agent.events import RequestEvent, Source, make_request_id, make_task_key
from pydantic import ValidationError

EVENT = {
    "version": 1,
    "source": "memory",
    "request_id": make_request_id("memory", "workspace", "comment-1"),
    "task_key": make_task_key("memory", "workspace", "issue-1"),
    "author": "Ada",
    "text": "Please update the café example.\nThanks!",
    "agent": "coder",
}


def test_event_round_trips_as_json():
    event = RequestEvent.model_validate(EVENT)

    assert json.loads(event.to_json()) == EVENT
    assert RequestEvent.from_json(event.to_json()) == event
    assert RequestEvent.from_json(event.to_json().encode()) == event


def test_unknown_version_is_refused():
    with pytest.raises(ValidationError, match="unsupported event version 2; expected 1"):
        RequestEvent.from_json(json.dumps({**EVENT, "version": 2}))


@pytest.mark.parametrize("field", EVENT)
def test_missing_field_is_named(field):
    data = dict(EVENT)
    del data[field]

    with pytest.raises(ValidationError, match=rf"(?m)^{field}\n\s+Field required"):
        RequestEvent.from_json(json.dumps(data))


@pytest.mark.parametrize("version", ["1", True, 1.0])
def test_version_must_be_an_integer(version):
    with pytest.raises(ValidationError, match="Input should be a valid integer"):
        RequestEvent.from_json(json.dumps({**EVENT, "version": version}))


def test_text_must_be_a_string():
    with pytest.raises(ValidationError, match=r"text\n\s+Input should be a valid string"):
        RequestEvent.from_json(json.dumps({**EVENT, "text": 12}))


def test_id_components_cannot_be_confused_with_separators():
    assert make_request_id("memory", "a:b", "c") != make_request_id("memory", "a", "b:c")
    assert make_task_key("a:b", "c", "d") != make_task_key("a", "b:c", "d")


class MemorySource:
    def __init__(self, source: str = "memory", scope: str = "workspace") -> None:
        self.source = source
        self.scope = scope
        self.requests = [("comment-1", "issue-1"), ("comment-2", "issue-1"), ("comment-3", "issue-2")]
        self.locations = {make_task_key(source, scope, issue): issue for issue in ("issue-1", "issue-2")}
        self.replies: list[tuple[str, str]] = []

    def read_requests(self) -> Iterable[RequestEvent]:
        for request, issue in self.requests:
            yield RequestEvent(
                version=1,
                source=self.source,
                request_id=make_request_id(self.source, self.scope, request),
                task_key=make_task_key(self.source, self.scope, issue),
                author="Ada",
                text="Please update the example.",
                agent="coder",
            )

    def reply(self, event: RequestEvent, text: str) -> None:
        self.replies.append((self.locations[event.task_key], text))


def test_source_preserves_request_ids_and_groups_requests_by_issue():
    source: Source = MemorySource()
    first, follow_up, other_issue = source.read_requests()
    reread = list(source.read_requests())

    assert [event.request_id for event in reread] == [
        first.request_id,
        follow_up.request_id,
        other_issue.request_id,
    ]
    assert len({first.request_id, follow_up.request_id, other_issue.request_id}) == 3
    assert first.task_key == follow_up.task_key
    assert first.task_key != other_issue.task_key


def test_ids_distinguish_sources_and_scopes():
    events = [
        next(iter(source.read_requests()))
        for source in (MemorySource(), MemorySource(scope="other"), MemorySource(source="other"))
    ]

    assert len({event.request_id for event in events}) == len(events)
    assert len({event.task_key for event in events}) == len(events)


def test_source_replies_to_the_original_location_after_a_json_round_trip():
    adapter = MemorySource()
    source: Source = adapter
    _, follow_up, other_issue = source.read_requests()

    source.reply(RequestEvent.from_json(other_issue.to_json()), "Updated.")
    source.reply(RequestEvent.from_json(follow_up.to_json()), "Please confirm.")

    assert adapter.replies == [("issue-2", "Updated."), ("issue-1", "Please confirm.")]
