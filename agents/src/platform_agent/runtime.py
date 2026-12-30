"""Run an agent in a loop: the model asks for tools until it has an answer.

This is the only module that knows LangChain (ADR 0003). The rest of the code calls
`run_agent`, so another library would only change this file.
"""

import json
import threading
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from typing import TypeVar

import openai
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRetryMiddleware, ToolRetryMiddleware
from langchain.agents.structured_output import ProviderStrategy, StructuredOutputValidationError
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict

from .conversation import AgentRecorder
from .errors import AgentError, NoBudgetError, ServiceError, TemporaryError, is_temporary
from .guardrails import (
    MAX_ATTEMPTS,
    MAX_CALL_RETRIES,
    MAX_COST,
    MAX_MODEL_CALLS,
    MAX_OUTPUT_TOKENS,
    MAX_TOOL_CALLS,
    check_tools,
)
from .spending import RunBudget
from .tokens import Tokens

# The virtual key in LiteLLM, and the account in OpenAI.
_NO_BUDGET = (
    "budget_exceeded",
    "budget has been exceeded",
    "insufficient_quota",
    "exceeded your current quota",
)
# Trying one call again is cheaper than starting the agent again.
CALL_RETRIES = MAX_CALL_RETRIES


@dataclass(frozen=True)
class Agent:
    name: str
    prompt: str
    tools: tuple[str, ...]
    model: str = "default"
    description: str = ""
    limits: Mapping[str, int | float] = field(default_factory=dict, hash=False)

    @property
    def content(self) -> dict[str, object]:
        """All that the definition says, with the text of the prompt."""
        return {
            "name": self.name,
            "description": self.description,
            "model": self.model,
            "tools": list(self.tools),
            "limits": dict(self.limits),
            "prompt": self.prompt,
        }

    @property
    def version(self) -> str:
        """The same content always has the same one, wherever it was read."""
        text = json.dumps(self.content, sort_keys=True)
        return sha256(text.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Harness:
    """What a person can change in the loop. The values come from `flow.py`, which checks them."""

    call_retries: int = MAX_CALL_RETRIES
    rejection: str = "Rejected: {problem}. Answer again, in full, without this problem."

    def reject(self, problem: str) -> str:
        # Not `format`, because the text of a person can have other braces.
        return self.rejection.replace("{problem}", problem)


@dataclass(frozen=True)
class Gateway:
    url: str
    # By the name of the agent.
    keys: Mapping[str, str]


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
    agent: str = ""
    # Empty in a run that started before the versions were recorded.
    version: str = ""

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
    budget: RunBudget,
    record: AgentRecorder,
    harness: Harness = Harness(),  # noqa: B008 - it never changes
) -> tuple[AnswerType, Usage]:
    """Return an answer that passes `check`, giving the model a few attempts to fix it."""
    try:
        return _run(agent, task, tools, answer, check, gateway, budget, record, harness)
    except AgentError as error:
        record.error(error)
        raise


def _run(
    agent: Agent,
    task: str,
    tools: Mapping[str, Callable[..., str]],
    answer: type[AnswerType],
    check: Callable[[AnswerType], None],
    gateway: Gateway,
    budget: RunBudget,
    record: AgentRecorder,
    harness: Harness,
) -> tuple[AnswerType, Usage]:
    check_tools(agent.tools)
    retries = min(harness.call_retries, CALL_RETRIES)
    max_attempts = int(agent.limits.get("max_attempts", MAX_ATTEMPTS))
    max_output_tokens = int(agent.limits.get("max_output_tokens", MAX_OUTPUT_TOKENS))
    if not max_attempts:
        raise AgentError("the model gave no valid answer in 0 attempts")
    if not max_output_tokens:
        raise AgentError("the run reached the limit of 0 output tokens per model call")
    usage = Usage(agent.model, agent=agent.name, version=agent.version)
    budget.save_version(agent.name, agent.version, agent.content)
    graph = create_agent(
        ChatOpenAI(
            model=agent.model,
            base_url=f"{gateway.url}/v1",
            api_key=gateway.keys[agent.name],
            use_responses_api=False,
            max_completion_tokens=max_output_tokens,
            timeout=300,
            # Done below, because this one also tries again when the budget ended.
            max_retries=0,
            # The gateway reports the real model and the cost there.
            include_response_headers=True,
        ),
        tools=[tools[name] for name in agent.tools],
        system_prompt=agent.prompt,
        response_format=ProviderStrategy(answer, strict=True),
        middleware=[
            _Limits(usage, agent.limits, budget),
            ModelRetryMiddleware(max_retries=retries, retry_on=(TemporaryError,), on_failure="error"),
            ToolRetryMiddleware(max_retries=retries, retry_on=(TemporaryError,), on_failure="error"),
            # After the retries, so that each attempt is there.
            _Conversation(record),
            _EachCall(budget),
        ],
        # The run saves the answer. The limits count in memory, so the agent cannot stop halfway (ADR 0004).
        checkpointer=False,
    )

    messages: list = [{"role": "user", "content": task}]
    problem = ""
    for _ in range(max_attempts):
        state: dict = {}
        try:
            # LangSmith would send prompts and code to another service.
            with tracing_context(enabled=False), warnings.catch_warnings():
                # Without its own value, it takes "sync" from the graph of the run, and LangGraph 1.3.6
                # then fails because there is no checkpoint to wait for. The warning says only that.
                warnings.filterwarnings("ignore", message="`durability` has no effect")
                stream = graph.stream({"messages": messages}, stream_mode="values", durability="exit")
                for state in stream:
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
        messages = [*messages, {"role": "user", "content": harness.reject(problem)}]
    raise AgentError(f"the model gave no valid answer in {max_attempts} attempts: {problem}")


class _Limits(AgentMiddleware):
    """Count the whole run. The limits of LangChain start again at each attempt."""

    def __init__(self, usage: Usage, limits: Mapping[str, int | float], budget: RunBudget) -> None:
        super().__init__()
        self.usage = usage
        self.budget = budget
        self.max_model_calls = limits.get("max_model_calls", MAX_MODEL_CALLS)
        self.max_tool_calls = limits.get("max_tool_calls", MAX_TOOL_CALLS)
        self.max_cost = limits.get("max_cost", MAX_COST)
        # Tools requested together run in parallel.
        self.lock = threading.Lock()

    def wrap_model_call(self, request, handler):
        if self.usage.calls >= self.max_model_calls:
            raise AgentError(f"the run reached the limit of {self.max_model_calls} calls to the model")
        if self.usage.cost is not None and self.usage.cost >= self.max_cost:
            raise AgentError(f"the run reached the limit of US$ {self.max_cost:.2f}")
        self.budget.check()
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
            if self.usage.tool_calls >= self.max_tool_calls:
                raise AgentError(f"the run reached the limit of {self.max_tool_calls} calls to tools")
            self.usage.tool_calls += 1
        return handler(request)

    def _add(self, message) -> None:
        headers = message.response_metadata.get("headers", {})
        self.usage.model = headers.get("x-litellm-model-name", self.usage.model)
        tokens, cost = _spent(message)
        known = cost is not None and self.usage.cost is not None
        self.usage.cost = self.usage.cost + cost if known else None
        self.usage.tokens += tokens.total
        self.budget.add(self.usage.agent, self.usage.model, tokens, cost, self.usage.version)


class _Conversation(AgentMiddleware):
    """Record what the model and the tools receive and answer.

    The model receives the whole conversation in each call, so only what is new in it is recorded.
    Its own answers and the results of the tools are recorded when they happen.
    """

    def __init__(self, record: AgentRecorder) -> None:
        super().__init__()
        self.record = record
        self.sent = 0

    def wrap_model_call(self, request, handler):
        if not self.sent and request.system_message:
            self.record.add("message", {"role": "system", "text": request.system_message.text})
        written = [message.text for message in request.messages if message.type == "human"]
        for text in written[self.sent :]:
            self.record.add("message", {"role": "user", "text": text})
        self.sent = len(written)
        try:
            response = handler(request)
        except StructuredOutputValidationError as error:
            self._add(error.ai_message)
            raise
        except AgentError as error:
            self.record.error(error)
            raise
        self._add(response.result[0])
        return response

    def wrap_tool_call(self, request, handler):
        call = {key: request.tool_call[key] for key in ("id", "name", "args")}
        self.record.add("tool_call", call)
        try:
            result = handler(request)
        except AgentError as error:
            self.record.error(error)
            raise
        # Tools that were asked for together finish in any order.
        self.record.add("tool_result", {"id": call["id"], "name": call["name"], "text": result.text})
        return result

    def _add(self, message) -> None:
        content = {"role": "assistant", "text": message.text}
        if message.tool_calls:
            content["tool_calls"] = [
                {key: call[key] for key in ("id", "name", "args")} for call in message.tool_calls
            ]
        if refusal := message.additional_kwargs.get("refusal"):
            content["refusal"] = refusal
        self.record.add("message", content, *_spent(message))


def _spent(message) -> tuple[Tokens, float | None]:
    """The tokens and the cost of an answer. The gateway does not always know the cost."""
    cost = message.response_metadata.get("headers", {}).get("x-litellm-response-cost")
    tokens = Tokens.from_usage(message.response_metadata.get("token_usage") or {})
    return tokens, float(cost) if cost is not None else None


class _EachCall(AgentMiddleware):
    """The last of the list, so that it sees each attempt and the others receive our errors."""

    def __init__(self, budget: RunBudget) -> None:
        super().__init__()
        self.budget = budget

    def wrap_model_call(self, request, handler):
        self.budget.check_can_go_on()
        try:
            return handler(request)
        except openai.OpenAIError as error:
            raise _explain(error) from error


def _explain(error: openai.OpenAIError) -> ServiceError:
    """Tell apart a model that is busy from a budget that ended, which can have the same HTTP status."""
    text = f"the model did not answer: {error}"
    if isinstance(error, openai.APIConnectionError):
        return TemporaryError(text)
    if isinstance(error, openai.APIStatusError):
        details = f"{error.body} {error}".lower()
        if any(reason in details for reason in _NO_BUDGET):
            return NoBudgetError(text)
        if is_temporary(error.status_code):
            return TemporaryError(text)
    return ServiceError(text)
