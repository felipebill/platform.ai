# 0003: Run agents with LangChain and define them in our own YAML

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

The seed agent follows fixed steps: choose files, plan, write. If it finds out halfway that it missed a file, it cannot go back. It is also written in Python, so a second agent would mean more code.

Two decisions are needed:

1. **What runs the loop.** The model only answers "read this file" or "I am done". A program around it runs the tool, returns the result and asks again. This is a solved problem, so we do not want to write it from scratch.
2. **How an agent is described**, so that a new one is a file and not code.

## Decision

### The loop: LangChain `create_agent`

- It reaches the model through the gateway by changing the base URL.
- Its [middleware](https://docs.langchain.com/oss/python/langchain/middleware/overview) lets us count calls and cost, and stop the run. The ready-made limits start again at each attempt, so ours count the whole run. It also returns a structured answer that we can check.
- What it returns is a LangGraph graph, so v0.4.0 can use it as a step without rewriting it.

We tried it with LangChain 1.7.1, our gateway and a fake model. It read two files before answering, returned a validated plan, stopped at the limit when the model never finished, and gave access to the cost and the real model name that the gateway reports.

### One function around it

The rest of the code calls the loop through **one function**: it receives the definition of the agent, the task and the tools, and returns the plan, the files and the usage. Only that module imports LangChain, so replacing it changes one file.

### What stays outside the loop

| Part | Where | Why |
|---|---|---|
| Authorization of the issue | Before the loop | A refused issue never reaches the model |
| List of tools an agent may have | `guardrails.py` | Only tools that read. A definition can choose from it, never add to it |
| Checks on paths, sizes and text | After the loop, in `guardrails.py` | They must run whatever the model decides |
| Branch, commit and pull request | After the checks, in `publisher.py` | The model never holds a tool that writes |

### The definition: a small YAML format of our own

```yaml
name: coder
description: Implements an issue
model: default            # alias in the gateway
prompt: coder.md          # file next to this one
tools: [get_file_contents, get_repository_tree]
limits:
  max_model_calls: 20
```

- It is validated when it is loaded, and unknown fields are refused.
- A limit in the file can only be lower than the one in `guardrails.py`. An agent that edits its own definition does not gain power.
- It has no code, no credentials and no address of any service.

## Alternatives considered

### For the loop

| Alternative | Why not now |
|---|---|
| Write our own | Tool calls, retries, limits and structured answers are already solved, and are not the goal of the POC |
| [OpenAI Agents SDK](https://github.com/openai/openai-agents-python) | Simple, open and works with the gateway. LangGraph is planned for the orchestration, so it would be a second ecosystem beside it |
| [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview) | Very capable for code, but it is built around Claude, and comes with tools that edit files and run commands, which this platform avoids. LiteLLM [can route it to other models](https://docs.litellm.ai/docs/tutorials/claude_agent_sdk), but we found no assurance about the quality |
| [`litellm.agent()`](https://docs.litellm.ai/docs/harness) | One API for many agents is close to what we want, but it is in beta. It would also install the `litellm` package beside the agent, and that package was compromised twice in 2026 ([ADR 0001](0001-llm-gateway-with-litellm.md)) |

### For the definition

| Alternative | Why not now |
|---|---|
| [Open Agent Specification](https://github.com/oracle/agent-spec) | Open, by Oracle, and it runs on LangGraph. It describes much more than one agent with a prompt and a list of tools, and our rule that a file only lowers limits would still need our own code. A small file is cheap to convert later |
| `langgraph.json` | It says where the code of a graph is, not what an agent does |
| `agents` in the LiteLLM configuration | It registers agents that are already running, by their address |

## Risks

- **More dependencies.** LangChain brings LangGraph, LangSmith and others into a process that can read the App's private key. Versions are pinned, and updates are reviewed like code.
- **Traces sent outside.** The LangSmith client is installed with LangChain and sends traces when it is turned on by environment variables. We saw it try during the tests of #28. The agent keeps it off, whatever the environment says, because traces contain code and prompts.
- **Less predictable cost.** Each turn of the loop sends the whole conversation again. The limits on calls stop a loop, and the budget of the virtual key stays as the last barrier.
- **Changes in the library.** LangChain has changed its API before. The single function limits the damage.
- **Text read by the agent can try to give it orders.** In a loop it can also influence what is read next. The model has no tool that writes, and the checks and the review by a person come after it.

## When to revisit

- `litellm.agent()` leaves beta, or another standard for running agents gains adoption.
- We need agents in other languages or outside this repository, which would favour Open Agent Specification.
- Upgrading LangChain costs more than the loop saves.

## Consequences

- The fixed steps of the seed agent are replaced in [#28](https://github.com/felipebill/platform.ai/issues/28), and the definitions arrive in [#29](https://github.com/felipebill/platform.ai/issues/29) and [#30](https://github.com/felipebill/platform.ai/issues/30).
- Agents still cannot run code or tests. CI does it, after the pull request is open.
