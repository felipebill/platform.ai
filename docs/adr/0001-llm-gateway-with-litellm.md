# 0001: Use an LLM gateway, with LiteLLM

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Agents on this platform need two kinds of external access: language models (OpenAI first) and tools (GitHub first, through MCP). If each agent called them directly, every agent would hold real credentials, and limits and cost tracking would be reimplemented each time.

This matters more here than in most projects, because agents will eventually change the platform's own code.

## Decision

All model and tool calls go through one self-hosted gateway, and that gateway is [LiteLLM](https://github.com/BerriAI/litellm).

### Why a gateway

- **Credentials stay in one place.** Agents receive a virtual key that can be restricted and revoked without touching the real ones.
- **Limits are enforced outside the agent.** An agent cannot raise its own budget.
- **Cost is tracked per key.**
- **Providers can be swapped** behind a model alias, with little or no change to agent code.

### Why LiteLLM

- It covers both needs, models and an [MCP gateway](https://docs.litellm.ai/docs/mcp), in one service.
- It exposes an OpenAI-compatible API, so common SDKs and LangGraph can use it by changing the base URL.
- It is open source and self-hosted, and virtual keys and budgets do not require the paid edition.

### Alternatives considered

| Alternative | Why not |
|---|---|
| Call providers directly | Every agent would hold real credentials, with no shared limits or cost tracking |
| Write our own gateway | Large effort on a solved problem, away from the goal of the POC |

Other gateway products were not evaluated in depth. This choice is good enough for a POC, not the result of a full comparison.

## Risks

**Supply chain.** The gateway concentrates every credential, and LiteLLM releases were compromised twice in 2026:

| Date | Affected | Impact |
|---|---|---|
| [March 24](https://docs.litellm.ai/blog/security-update-march-2026) | 1.82.7 and 1.82.8 on PyPI | Credential stealer. The official Docker image was not affected |
| [October 21](https://www.helpnetsecurity.com/2026/10/22/litellm-compromised-supply-chain-attack-pypi-docker/) | 1.107.0 on PyPI and Docker, including the `latest` and `main-stable` tags | Credential stealer and remote code execution tools |

Mitigations:

- Pin the Docker image by digest, never by a moving tag, and never use an affected version.
- Verify the image signature before adopting a version. A signature alone is not proof of safety if the release pipeline itself is compromised, so also check for advisories first.
- Give each credential the least access and a short lifetime: a GitHub token for this repository only and a spending limit on the OpenAI side.
- If an adopted version turns out to be compromised, rotate every credential the gateway held. Updating is not enough.

**Single point of failure.** If the gateway is down, no agent works. This is acceptable for a POC.

**Coupling.** Agents should depend on the OpenAI-compatible API and on MCP, not on LiteLLM-specific features, so that the gateway can be replaced.

## Consequences

- The gateway has to run before any agent does.
- It needs a database to store keys and spend.
- Upgrading LiteLLM is a deliberate, reviewed change, never automatic.
