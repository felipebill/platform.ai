"""The question about a change that is ready, and what goes with it on the issue."""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .markdown import closed, heading
from .planner import how_to_answer
from .reviewer import list_problems

# A comment of GitHub has up to 65,536 characters, and the other parts need some of them.
MAX_DIFF = 40_000


def change_code(run_id: str, step: str, number: int, after: Mapping[str, str]) -> str:
    """Belongs to one question of one run. The same change that is asked again gets another code."""
    content = json.dumps([run_id, step, number, after], sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:8]


def change_mark(code: str) -> str:
    """The words of the heading, which find the comment again."""
    return f"Change `{code}`"


def open_problems(rounds: Sequence[Mapping[str, Any]], step: str) -> list[dict[str, str]]:
    """What the last round of each other gate left open, for who approves in `step`."""
    last = {round_["gate"]: round_ for round_ in rounds if round_["gate"] != step}
    return [problem for round_ in last.values() for problem in round_["problems"]]


def change_comment(
    code: str,
    run_id: str,
    proposal: Mapping[str, Any],
    changes: str,
    *,
    answer: str = "",
    problems: Sequence[Mapping[str, str]] = (),
) -> str:
    """`answer` is what the agent did about the last rejection."""
    sections = [
        heading("🔎", change_mark(code), level=2),
        f"**{proposal['title']}**\n\n{proposal['summary']}",
        f"**Answer to your rejection:** {answer}" if answer else "",
        f"**Problems that are still open:**\n\n{list_problems(problems)}" if problems else "",
        closed("The change", _block(changes)),
        heading("✍️", "Your answer"),
        how_to_answer(code, run_id, "To send it back to the agent"),
    ]
    return "\n\n".join(section for section in sections if section)


def _block(changes: str) -> str:
    note = ""
    if len(changes) > MAX_DIFF:
        changes = changes[:MAX_DIFF].rpartition("\n")[0]
        note = "\n\nThis is only the first part. The page Approvals has all of it."
    # Longer than any one in the text, so that nothing in it can close the block.
    fence = "`" * max(3, *(len(found) + 1 for found in re.findall(r"`{3,}", changes)), 3)
    return f"{fence}diff\n{changes}\n{fence}{note}"
