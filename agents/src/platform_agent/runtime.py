"""Run an agent in a loop: the model asks for tools until it has an answer.

This is the only module that knows LangChain (ADR 0003). The rest of the code calls
`run_agent`, so another library would only change this file.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TypeVar

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ProviderStrategy, StructuredOutputValidationError
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict

from .errors import AgentError
from .guardrails import (
    MAX_ATTEMPTS,
    MAX_COST,
    MAX_MODEL_CALLS,
    MAX_OUTPUT_TOKENS,
    MAX_TOOL_CALLS,
    check_tools,
)


@dataclass(frozen=True)
class Agent:
    name: str
    prompt: str
    tools: tuple[str, ...]
    model: str = "default"
    description: str = ""
    limits: Mapping[str, int | float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Gateway:
    url: str
    key: str


class Answer(BaseModel):
    """Base of the structured answers. The API requires every field and no others."""

    model_config = ConfigDict(extra="forbid")


AnswerType = TypeVar("AnswerType", bound=Answer)


@dataclass
class Usage:
    model: str
    calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost: float | None = 0.0

    @property
    def cost_text(self) -> str:
        return "unknown" if self.cost is None else f"US$ {self.cost:.4f}"


def run_agent(
    agent: Agent,
    task: str,
    *,
    tools: Mapping[str, Callable[..., str]],
    answer: type[AnswerType],
    check: Callable[[AnswerType], None],
    gateway: Gateway,
) -> tuple[AnswerType, Usage]:
    """Return an answer that passes `check`, giving the model a few attempts to fix it."""
    check_tools(agent.tools)
    usage = Usage(agent.model)
    graph = create_agent(
        ChatOpenAI(
            model=agent.model,
            base_url=f"{gateway.url}/v1",
            api_key=gateway.key,
            use_responses_api=False,
            max_completion_tokens=MAX_OUTPUT_TOKENS,
            timeout=300,
            # The gateway reports the real model and the cost there.
            include_response_headers=True,
        ),
        tools=[tools[name] for name in agent.tools],
        system_prompt=agent.prompt,
        response_format=ProviderStrategy(answer, strict=True),
        middleware=[_Limits(usage)],
    )

    messages: list = [{"role": "user", "content": task}]
    problem = ""
    for _ in range(MAX_ATTEMPTS):
        state: dict = {}
        try:
            # LangSmith would send prompts and code to another service.
            with tracing_context(enabled=False):
                for state in graph.stream({"messages": messages}, stream_mode="values"):
                    messages = state["messages"]
        except StructuredOutputValidationError as error:
            messages = [*messages, error.ai_message]
            problem = "wrong format"
        else:
            result = state.get("structured_response")
            if result is None:
                raise AgentError("the model refused or gave an empty answer")
            try:
                check(result)
                return result, usage
            except AgentError as error:
                problem = str(error)
        feedback = f"Rejected: {problem}. Answer again, in full, without this problem."
        messages = [*messages, {"role": "user", "content": feedback}]
    raise AgentError(f"the model gave no valid answer in {MAX_ATTEMPTS} attempts: {problem}")


class _Limits(AgentMiddleware):
    """Count the whole run. The limits of LangChain start again at each attempt."""

    def __init__(self, usage: Usage) -> None:
        super().__init__()
        self.usage = usage
        # Tools requested together run in parallel.
        self.lock = threading.Lock()

    def wrap_model_call(self, request, handler):
        if self.usage.calls >= MAX_MODEL_CALLS:
            raise AgentError(f"the run reached the limit of {MAX_MODEL_CALLS} calls to the model")
        if self.usage.cost is not None and self.usage.cost >= MAX_COST:
            raise AgentError(f"the run reached the limit of US$ {MAX_COST:.2f}")
        self.usage.calls += 1
        try:
            response = handler(request)
        except StructuredOutputValidationError as error:
            self._add(error.ai_message)
            raise
        self._add(response.result[0])
        return response

    def wrap_tool_call(self, request, handler):
        with self.lock:
            if self.usage.tool_calls >= MAX_TOOL_CALLS:
                raise AgentError(f"the run reached the limit of {MAX_TOOL_CALLS} calls to tools")
            self.usage.tool_calls += 1
        return handler(request)

    def _add(self, message) -> None:
        headers = message.response_metadata.get("headers", {})
        self.usage.model = headers.get("x-litellm-model-name", self.usage.model)
        cost = headers.get("x-litellm-response-cost")
        known = cost is not None and self.usage.cost is not None
        self.usage.cost = self.usage.cost + float(cost) if known else None
        self.usage.tokens += (message.usage_metadata or {}).get("total_tokens", 0)
