"""The style of what the platform writes to GitHub: a heading, the facts and what to do.

An emoji is never the only sign of a state, because not everybody sees or hears it. The texts of
Jira are not here, because it shows them as they are.
"""

import re


def heading(emoji: str, words: str, *, level: int = 3) -> str:
    return f"{'#' * level} {emoji} {words}"


def has_heading(text: str, words: str) -> bool:
    """Whether a comment starts with this heading. Until v0.7.0 it had no emoji."""
    first = text.partition("\n")[0].rstrip()
    return re.fullmatch(rf"#+ (?:\S+ )?{re.escape(words)}", first) is not None


def facts(**values: str) -> str:
    """One line for each value that is not empty. It is a list, because GitHub can join simple lines."""
    return "\n".join(f"- **{name.replace('_', ' ')}:** {value}" for name, value in values.items() if value)


def cost_text(calls: int, cost: float) -> str:
    return f"US$ {cost:.4f}, in {calls} {'call' if calls == 1 else 'calls'} to the model"


def command(text: str) -> str:
    return f"```bash\n{text}\n```"


def closed(title: str, text: str) -> str:
    """A part that opens with a click. Without the empty lines, GitHub shows a table as text."""
    return f"<details>\n<summary>{title}</summary>\n\n{text}\n\n</details>"
