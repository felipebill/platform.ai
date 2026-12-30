"""What the agents are doing: text for a person at the terminal, or one JSON object per line.

The ids of `context` go in every line, so that the lines of runs that work at the same time can
be told apart. No line has a key or a token.
"""

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Literal

from .hiding import hide_secrets

Level = Literal["info", "warning", "error"]

# A diff can be long, and `platform-agent log RUN` has all of it.
MAX_MESSAGE = 2000

_context: ContextVar[dict[str, object]] = ContextVar("log_context", default={})  # noqa: B039 - never changed
_secrets: set[str] = set()
_as_json = False


def configure(*, as_json: bool, secrets: Iterable[str] = ()) -> None:
    global _as_json
    _as_json = as_json
    _secrets.clear()
    _secrets.update(secrets)


def is_json() -> bool:
    return _as_json


@contextmanager
def context(**ids: object) -> Iterator[None]:
    """Add these to every line that is written inside, also in the threads of the graph."""
    token = _context.set({**_context.get(), **ids})
    try:
        yield
    finally:
        _context.reset(token)


def current(name: str) -> str:
    """What `context` says now, or nothing."""
    return str(_context.get().get(name, ""))


def say(text: str, level: Level = "info", *, details: str = "") -> None:
    """`details` is a longer text for who has to correct a problem, such as a traceback."""
    ids = _context.get()
    if _as_json:
        line = {
            "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": level,
            "message": _short(without_secrets(text.strip())),
            **ids,
        }
        if details:
            line["details"] = without_secrets(details)
        print(json.dumps(line, ensure_ascii=False), flush=True)
        return
    name = ids.get("run_id") or ids.get("request_id")
    prefix = f"[{name}] " if name else ""
    warning = "Warning: " if level == "warning" else ""
    print(without_secrets(f"{prefix}{warning}{text}"), flush=True)
    if details:
        print(without_secrets(details), flush=True)


def warn(text: str) -> None:
    say(text, "warning")


def without_secrets(text: str) -> str:
    return hide_secrets(text, _secrets)


def _short(text: str) -> str:
    left_out = len(text) - MAX_MESSAGE
    return f"{text[:MAX_MESSAGE]}... ({left_out} more characters)" if left_out > 0 else text
