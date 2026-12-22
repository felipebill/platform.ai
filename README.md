# platform.ai

POC of an AI agent platform whose end goal is to **build itself**: you write an issue, an agent implements it through the platform, and you review the pull request.

> **Status:** early stage. The gateway runs locally, and the seed agent turns an issue into a pull request.

## How it will work

```text
issue -> agent reads it (MCP) -> generates code (LLM) -> opens a PR -> human review -> merge
```

Every model and GitHub call goes through a single LLM gateway, so agents never hold provider keys.

| Layer | Responsibility | Technology |
|---|---|---|
| Agent definitions | Prompt, model and allowed tools of each agent | YAML (planned) |
| Triggers | Turn an event from GitHub or another source into a task | Kafka, Redis (planned) |
| Orchestration | Order of steps, state, errors and human approval | LangGraph (planned) |
| Gateway | Access to models and tools, with keys, budgets and cost tracking | LiteLLM |

## Roadmap

| Version | Delivery | Built by |
|---|---|---|
| [v0.1.0](https://github.com/felipebill/platform.ai/milestone/1) | Gateway with OpenAI and GitHub MCP | Human, with Claude Code |
| [v0.2.0](https://github.com/felipebill/platform.ai/milestone/2) | Seed agent: reads an issue and opens a PR | Human, with Claude Code |
| [v0.3.0](https://github.com/felipebill/platform.ai/milestone/3) | Agents in YAML, with a loop and answers to the review | The agent, with human help |
| [v0.4.0](https://github.com/felipebill/platform.ai/milestone/4) | Agents that work together, with LangGraph and checkpoints | The agent, with human help |
| [v0.5.0](https://github.com/felipebill/platform.ai/milestone/5) | Runs started by events, with Kafka and parallel workers | The agent, with human help |
| [v0.6.0](https://github.com/felipebill/platform.ai/milestone/6) | RAG over the repository itself | The platform |

[`docs/roadmap.md`](docs/roadmap.md) describes each version.

## Getting started

You need Docker with Compose. [`gateway/README.md`](gateway/README.md) explains how to start the gateway from scratch.

## How to use the agent

Follow the setup instructions in [`agents/README.md`](agents/README.md). With the gateway running and the virtual environment active, run:

```bash
platform-agent run --issue N
```

Replace `N` with the issue number. The agent accepts only open issues written by the repository owner and labeled `agent`.

## Repository layout

| Path | Contents |
|---|---|
| [`gateway/`](gateway/) | LLM gateway configuration |
| [`agents/`](agents/) | Agent code and definitions |
| [`docs/roadmap.md`](docs/roadmap.md) | What each version delivers |
| [`docs/adr/`](docs/adr/) | Architecture decision records |

## Conventions

- Everything in the repository is written in English.
- One pull request per issue, linked with `Closes #N`.
- `main` only changes through a pull request, with review and green CI (lint, secret scanning and gateway checks).
- The agent works as its own GitHub App, never under a person's name.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org/).
- Secrets live only in untracked `.env` files. Each `.env.example` lists the variables, without values.

## License

[MIT](LICENSE)
