"""Explain on the issue why a run failed. The issue is public, so not every detail can go there."""

import unicodedata

from .errors import GateStopped, NoBudgetError, RunLimitError, ServiceError, TemporaryError
from .markdown import command, cost_text, facts, heading

MAX_REASON = 500


def failure_comment(
    error: Exception, *, run_id: str, step: str, calls: int, cost: float, attempts: int = 0
) -> str:
    """With `attempts`, a worker gave up. Without, a person was running the agent."""
    if isinstance(error, RunLimitError):
        next_action = (
            "it cannot continue, because the limit is for all its attempts. Start over, with a new limit:"
        )
        next_command = f"platform-agent run --issue {_issue(run_id)}"
    elif isinstance(error, GateStopped):
        next_action = "make the issue clearer or smaller, or change the pipeline. Then start over:"
        next_command = f"platform-agent run --issue {_issue(run_id)}"
    else:
        next_action = (
            f"correct the cause. Then continue from the step `{step}`, on the page of the run or with:"
        )
        next_command = f"platform-agent {'send-back' if attempts else 'continue'} {run_id}"
    return "\n\n".join(
        (
            heading("❌", "Run failed"),
            facts(
                Run=f"`{run_id}`",
                Step=f"`{step}`",
                Attempts=str(attempts or ""),
                Cost=cost_text(calls, cost),
            ),
            # In a block of code, a name does not notify anybody and a link is not a link.
            f"```text\n{_reason(error)}\n```",
            f"**What to do:** {next_action}",
            command(next_command),
        )
    )


def started_comment(*, run_id: str, agent: str) -> str:
    return "\n\n".join(
        (
            heading("🚀", "Run started"),
            facts(Run=f"`{run_id}`", Agent=f"`{agent}`"),
            "If something has to change, the result is a pull request with the same run in its text.",
            "**To follow it:** open the page of the run, or use:",
            command(f"platform-agent log {run_id}"),
        )
    )


def cancelled_comment(*, run_id: str, calls: int, cost: float, left: str) -> str:
    return "\n\n".join(
        (
            heading("🛑", "Run cancelled"),
            facts(Run=f"`{run_id}`", Cost=cost_text(calls, cost)),
            f"A person cancelled it, and it will not continue. {left}",
            "**To start over:**",
            command(f"platform-agent run --issue {_issue(run_id)}"),
        )
    )


def _issue(run_id: str) -> str:
    """The id of a run starts with the number of its issue."""
    return run_id.partition("-")[0]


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
