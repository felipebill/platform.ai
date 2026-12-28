"""Explain on the issue why a run failed. The issue is public, so not every detail can go there."""

import unicodedata

from .errors import NoBudgetError, RunLimitError, ServiceError, TemporaryError

MAX_REASON = 500


def failure_comment(
    error: Exception, *, run_id: str, step: str, calls: int, cost: float, attempts: int = 0
) -> str:
    """With `attempts`, a worker gave up. Without, a person was running the agent."""
    stopped = f"The run `{run_id}` stopped in the step `{step}`."
    command = f"To continue it: `platform-agent continue {run_id}`"
    if attempts:
        times = "1 attempt" if attempts == 1 else f"{attempts} attempts"
        stopped = f"The agent gave up on this issue after {times}. {stopped}"
        command = f"To put it in the queue again: `platform-agent send-back {run_id}`"
    if isinstance(error, RunLimitError):
        # The id of a run starts with the number of its issue.
        issue = run_id.partition("-")[0]
        command = (
            "It cannot continue, because the limit is for all its attempts. "
            f"To start over, with a new limit: `platform-agent run --issue {issue}`"
        )
    return (
        f"{stopped}\n\n"
        # In a block of code, a name does not notify anybody and a link is not a link.
        f"```text\n{_reason(error)}\n```\n\n"
        f"It made {calls} calls to the model, which cost US$ {cost:.4f}.\n\n"
        f"{command}"
    )


def started_comment(*, run_id: str, agent: str) -> str:
    return (
        f"The agent `{agent}` started to work on this issue, in the run `{run_id}`.\n\n"
        "If something has to change, the result is a pull request with the same run in its text.\n\n"
        f"To follow it: `platform-agent status`, and `platform-agent log {run_id}` for the details."
    )


def cancelled_comment(*, run_id: str, calls: int, cost: float, left: str) -> str:
    issue = run_id.partition("-")[0]
    return (
        f"The run `{run_id}` was cancelled by a person, and will not continue.\n\n"
        f"{left}\n\n"
        f"It made {calls} calls to the model, which cost US$ {cost:.4f}.\n\n"
        f"To start over: `platform-agent run --issue {issue}`"
    )


def _reason(error: Exception) -> str:
    if isinstance(error, TemporaryError):
        return "A service did not answer, also after waiting. The details are in the output of the run."
    if isinstance(error, NoBudgetError):
        return "The budget of the key or of the account of the model ended."
    if isinstance(error, ServiceError):
        return "A service refused a request. The details are in the output of the run."
    text = "".join(c if c == "\n" or unicodedata.category(c)[0] != "C" else "?" for c in str(error))
    text = text.replace("`", "'")
    return text if len(text) <= MAX_REASON else f"{text[:MAX_REASON]}..."
