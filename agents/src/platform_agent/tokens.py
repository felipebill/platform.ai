"""How many tokens a call to the model used, by kind, because each kind has another price."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Tokens:
    """What the gateway did not send is None, and not zero."""

    total: int = 0
    input: int | None = None
    output: int | None = None
    # A part of the input, which costs less because the provider had it from another call.
    cached: int | None = None
    # A part of the output, which nobody sees.
    reasoning: int | None = None

    @classmethod
    def from_usage(cls, usage: Mapping[str, Any]) -> "Tokens":
        """From the format of OpenAI. LangChain also reads it, but writes zero for what is missing."""
        sent, answered = usage.get("prompt_tokens"), usage.get("completion_tokens")
        total = usage.get("total_tokens")
        return cls(
            total=(sent or 0) + (answered or 0) if total is None else total,
            input=sent,
            output=answered,
            cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            reasoning=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        )

    def __str__(self) -> str:
        parts = [
            f"{number:,} {name}"
            for number, name in (
                (self.input, "in"),
                (self.cached, "of them from the cache"),
                (self.output, "out"),
                (self.reasoning, "of them reasoning"),
            )
            if number is not None
        ]
        return f"{self.total:,} tokens{': ' if parts else ''}{', '.join(parts)}"
