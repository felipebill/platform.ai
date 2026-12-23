"""Explain on the issue why a run failed. The issue is public, so not every detail can go there."""

import unicodedata

from .errors import NoBudgetError, ServiceError, TemporaryError

MAX_REASON = 500


def failure_comment(error: Exception, *, run_id: str, step: str, calls: int, cost: float) -> str:
    return (
        f"The run `{run_id}` stopped in the step `{step}`.\n\n"
        # In a block of code, a name does not notify anybody and a link is not a link.
        f"```text\n{_reason(error)}\n```\n\n"
        f"It made {calls} calls to the model, which cost US$ {cost:.4f}.\n\n"
        f"To continue it: `platform-agent continue {run_id}`"
    )


def _reason(error: Exception) -> str:
    if isinstance(error, TemporaryError):
        return "A service did not answer, also after waiting. The details are in the terminal of the run."
    if isinstance(error, NoBudgetError):
        return "The budget of the key or of the account of the model ended."
    if isinstance(error, ServiceError):
        return "A service refused a request. The details are in the terminal of the run."
    text = "".join(c if c == "\n" or unicodedata.category(c)[0] != "C" else "?" for c in str(error))
    text = text.replace("`", "'")
    return text if len(text) <= MAX_REASON else f"{text[:MAX_REASON]}..."
