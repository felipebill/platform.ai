"""The request event and source adapter contract from ADR 0005."""

import json
from collections.abc import Iterable
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, field_validator


class RequestEvent(BaseModel):
    """A request from a source, ready to pass to a worker."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    version: int
    source: str
    request_id: str
    task_key: str
    author: str
    text: str
    agent: str

    @field_validator("version")
    @classmethod
    def check_version(cls, version: int) -> int:
        if version != 1:
            raise ValueError(f"unsupported event version {version}; expected 1")
        return version

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str | bytes) -> Self:
        """Decode an event or raise a Pydantic ValidationError."""
        return cls.model_validate_json(data)


def _scoped_id(source: str, scope: str, native_id: str) -> str:
    return json.dumps((source, scope, native_id), ensure_ascii=False, separators=(",", ":"))


def make_request_id(source: str, scope: str, native_request_id: str) -> str:
    """Qualify an immutable native request ID that is unique within its scope."""
    return _scoped_id(source, scope, native_request_id)


def make_task_key(source: str, scope: str, native_task_id: str) -> str:
    """Qualify the native work item ID shared by every request on that item."""
    return _scoped_id(source, scope, native_task_id)


class Source(Protocol):
    """Read requests and deliver replies without exposing source-specific types."""

    def read_requests(self) -> Iterable[RequestEvent]:
        """Read new, authorized requests; rereads may return the same request ID."""
        ...

    def reply(self, event: RequestEvent, text: str) -> None:
        """Send text back to the place this event came from."""
        ...
