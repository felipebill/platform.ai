"""The rules that a pipeline can put on a change. A file chooses one by its name and gives it a number.

They only make a pipeline stricter. The guardrails apply to every change, with or without a rule.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .coder import diff_file

# Only a limit for a mistake in the file. No change can have as many lines or files.
MAX_VALUE = 10_000


@dataclass(frozen=True)
class Rule:
    # After "up to N", for people.
    counts: str
    count: Callable[[Mapping[str, str], Mapping[str, str]], int]


def _lines(originals: Mapping[str, str], after: Mapping[str, str]) -> int:
    """The ones that were added and removed, as in the pull request."""
    found = 0
    for path, text in after.items():
        # The first two lines have the names of the file.
        lines = list(diff_file(path, originals.get(path), text))[2:]
        found += sum(line.startswith(("+", "-")) for line in lines)
    return found


RULES = {
    "max_files": Rule("changed files", lambda originals, after: len(after)),
    "max_lines": Rule("added and removed lines", _lines),
}


def describe_rule(name: str, value: int) -> str:
    return f"up to {value} {RULES[name].counts}"


def broken(name: str, value: int, originals: Mapping[str, str], after: Mapping[str, str]) -> str:
    """What is wrong, or nothing when the change respects the rule."""
    found = RULES[name].count(originals, after)
    if found <= value:
        return ""
    return f"The change has {found} {RULES[name].counts}, and the maximum is {value}."
