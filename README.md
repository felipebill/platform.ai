# platform.ai

POC of an AI agent platform whose end goal is to **build itself**: you write an issue, an agent implements it through the platform, and you review the pull request.

> **Status:** early stage. Everything runs locally. Add a label to an issue or to a ticket of Jira, and the agents write and review the change and open a pull request. You follow it in the browser.

![The page of a run: eleven steps in a line, with the plan approved by you, two rounds of code and review, and the details of the first review](docs/images/run.png)

## Architecture

You write an issue, an agent opens a pull request, and you review it. Every model and GitHub call goes through a single gateway, so agents never hold provider keys.

### Components

The source adapter reads approved requests from GitHub and Jira and puts them in Kafka.

```mermaid
flowchart TB
    person([You])

    subgraph github [GitHub]
        app[GitHub App<br/>identity of the agent]
        repo[Repository<br/>issues and pull requests]
    end

    jira[Jira<br/>tickets]

    subgraph events [Events]
        source[Source adapter]
        kafka[[Kafka<br/>waiting tasks]]
    end

    subgraph runtime [Agents]
        worker[Workers<br/>two tasks each by default]
        langgraph[LangGraph<br/>steps, retries and pauses]
        agent[Agents<br/>read, write and review]
    end

    redis[(Redis<br/>one worker per issue)]
    postgres[(Postgres<br/>keys and spend<br/>checkpoints and conversations)]
    pages[Pages<br/>what each run did]
    litellm{{LiteLLM gateway<br/>keys, budget, tools}}
    openai[OpenAI<br/>models]

    app -->|one-hour token| agent
    person -->|writes issues, reviews| repo
    person -->|writes tickets| jira
    repo -->|approved issue| source
    jira -->|approved ticket| source
    source -->|publishes| kafka
    kafka -->|delivers| worker
    worker -->|locks the issue| redis
    worker -->|starts| langgraph
    langgraph -->|runs| agent
    langgraph -->|saves each step| postgres
    agent -->|model and tool calls| litellm
    litellm -->|keys and spend| postgres
    litellm -->|prompts| openai
    litellm -->|MCP tools| repo
    postgres <-->|runs, and answers to plans| pages
    pages <-->|show the runs, approve a plan| person
```

| Component | Role | Status |
|---|---|---|
| GitHub repository | Where work is requested, delivered and reviewed | Works |
| GitHub App | Gives the agent its own identity, with short-lived tokens | Works |
| LiteLLM | Single entry point to models and tools, with a key and a budget for each agent and cost tracking | Works |
| OpenAI | Models, reached only by the gateway | Works |
| Agents | Plan, write and review the change. Our own code checks and publishes it | Works |
| Postgres | Gateway keys and spending, run checkpoints and conversations, and records of requests, attempts, writes to GitHub and versions of the agents | Works |
| LangGraph | Order of the steps, state, retries and human approval | Works |
| Source adapter | Reads approved requests from GitHub and Jira and publishes tasks to Kafka | Works |
| Kafka | Holds the tasks until a worker is free | Works |
| Workers | Take tasks from the queue and run the agents, several in parallel | Works |
| Redis | Lock that keeps two workers away from the same issue | Works |
| Pages | Show the runs in the browser and take your answer to a plan, only on this computer | Works |

### Current agent graph

This diagram shows the workflow that runs today. One agent writes the change and another reviews it, and the change goes back when there are problems. With `--plan`, the run first waits for a person to approve a plan.

After changing the workflow, run `platform-agent graph` in the agent's virtual environment and replace the Mermaid text between the markers below. The command needs no gateway or credentials, and the tests check that the diagram is up to date.

<!-- BEGIN AGENT GRAPH -->

```mermaid
flowchart TD
    __end__([End])
    __start__([Start])
    approve["approve"]:::person
    ask["ask"]:::code
    check["check"]:::code
    code["code"]:::model
    plan["plan"]:::model
    publish["publish"]:::code
    read["read"]:::code
    review["review"]:::model
    __start__ --> read
    approve -.->|approved| code
    approve -.->|rejected| plan
    ask -.->|dry run| __end__
    ask -.->|wait for the answer| approve
    check -.->|dry run| __end__
    check -.->|ready to publish| publish
    check -.->|changes to review| review
    code --> check
    plan --> ask
    publish --> __end__
    read -.->|no plan| code
    read -.->|plan first| plan
    review -.->|dry run| __end__
    review -.->|problems to correct| code
    review -.->|ready to publish| publish

    subgraph legend [Legend]
        legend_model["LLM"]:::model
        legend_code["Deterministic"]:::code
        legend_person["Human approval"]:::person
    end
    classDef model fill:#dbeafe,stroke:#2563eb,color:#111827
    classDef code fill:#dcfce7,stroke:#15803d,color:#111827
    classDef person fill:#fef3c7,stroke:#b45309,color:#111827
```

<!-- END AGENT GRAPH -->

### From an issue to a merge

This diagram shows the event-driven flow for a GitHub issue, from approval through the Kafka queue and Redis lock to a pull request you can review and merge.

```mermaid
sequenceDiagram
    actor You
    participant GitHub
    participant Source as Source adapter
    participant Kafka
    participant Worker
    participant Redis
    participant LangGraph as LangGraph<br/>and agents
    participant Postgres
    participant LiteLLM
    participant OpenAI

    You->>GitHub: Write an issue and add the label "agent"
    GitHub-->>Source: Approved issue
    Source->>Kafka: Publish the task
    Kafka->>Worker: Deliver the task
    Worker->>Redis: Lock the issue
    Redis-->>Worker: Locked
    Worker->>LangGraph: Start or continue the run
    LangGraph->>Postgres: Look for a checkpoint
    LangGraph->>GitHub: Ask for a token as the GitHub App
    GitHub-->>LangGraph: Token for one hour

    loop Until the change is ready or a limit is reached
        LangGraph->>LiteLLM: Ask the model
        LiteLLM->>OpenAI: Prompt, with the real key
        OpenAI-->>LiteLLM: Answer
        LiteLLM->>Postgres: Record the cost
        LiteLLM-->>LangGraph: Answer
        LangGraph->>LiteLLM: Read files with MCP tools
        LiteLLM->>GitHub: Read, with the token of the App
        GitHub-->>LiteLLM: Files
        LiteLLM-->>LangGraph: Files
        LangGraph->>Postgres: Save a checkpoint
    end

    LangGraph->>LangGraph: Check the guardrails
    LangGraph->>LiteLLM: Create the branch, commit and pull request
    LiteLLM->>GitHub: Write, with the token of the App
    GitHub-->>LiteLLM: Pull request
    LiteLLM-->>LangGraph: Pull request
    LangGraph-->>Worker: Finished
    Worker->>Postgres: Record the task as finished
    Worker->>Redis: Release the lock
    Worker->>Kafka: Confirm the task
    You->>GitHub: Review and merge
```

## Roadmap

| Version | Delivery | Built by |
|---|---|---|
| [v0.1.0](https://github.com/felipebill/platform.ai/milestone/1) | Gateway with OpenAI and GitHub MCP | Human, with Claude Code |
| [v0.2.0](https://github.com/felipebill/platform.ai/milestone/2) | Seed agent: reads an issue and opens a PR | Human, with Claude Code |
| [v0.3.0](https://github.com/felipebill/platform.ai/milestone/3) | Agents in YAML, with a loop and answers to the review | The agent, with human help |
| [v0.4.0](https://github.com/felipebill/platform.ai/milestone/4) | Agents that work together, with LangGraph and checkpoints | Human, with Claude Code, and the agent |
| [v0.5.0](https://github.com/felipebill/platform.ai/milestone/5) | Runs started by events, with Kafka, Redis and parallel workers | Human, with Claude Code, and the agent |
| [v0.6.0](https://github.com/felipebill/platform.ai/milestone/10) | Runs under control: cancel, limit of time, a key for each agent and a record of the writes | Human, with Claude Code, and the agent |
| [v0.7.0](https://github.com/felipebill/platform.ai/milestone/7) | Local pages to follow the runs, read the conversations, approve plans and continue a run that stopped | Human, with Claude Code, and the agent |
| [v0.8.0](https://github.com/felipebill/platform.ai/milestone/8) | The queue, the agents and their results in the pages, a form to change an agent, and a pause for everything | Human, with Claude Code, and the agent |
| [v0.9.0](https://github.com/felipebill/platform.ai/milestone/11) | Pipelines built in the UI, with supervisors, gates and approvals | Human, with Claude Code, and the agent |
| [v0.10.0](https://github.com/felipebill/platform.ai/milestone/6) | RAG over the repository itself | The agent, with human help |
| [v0.11.0](https://github.com/felipebill/platform.ai/milestone/9) | Experiments that compare agents, prompts and flows on the same tasks | The agent, with human help |

## Getting started

You need Docker with Compose. [`gateway/README.md`](gateway/README.md) explains how to start the gateway from scratch.

## How to use the agent

Follow the setup instructions in [`agents/README.md`](agents/README.md). With the gateway running and the virtual environment active, run:

```bash
platform-agent run --issue N
```

Replace `N` with the issue number. The agent accepts only open issues written by the repository owner, or copied from an approved ticket of Jira, and labeled `agent`.

To start an issue only by adding the label, without the terminal, [run the workers](agents/README.md#run-the-workers).

A recent delivery took 3 minutes from its plan to the pull request, with an approval in the browser and one correction asked for by the reviewer, and cost US$ 0.51. You can [cancel a run](agents/README.md#cancel-a-run) at any moment. See [what the agents delivered](docs/deliveries.md).

## Follow the runs in the browser

The pages open in <http://127.0.0.1:4100>, only on your computer. [`agents/README.md`](agents/README.md#see-the-runs-in-the-browser) explains how to start them. All the images of this README use sample data.

What needs you comes first, such as a plan that waits or a run that failed:

![The list of runs: two need you, and the others are running, finished or cancelled](docs/images/runs.png)

You read the plan and answer it there, before the agent changes any code:

![The page Approvals: a plan with the files that it will change, a message for the agent, and the buttons to approve or reject](docs/images/approvals.png)

The queue shows what each worker does now, what waits and what failed, with a button to run it again:

![The page Queue: three tasks with a worker, two that wait and two that failed. The button to pause all the agents is on the left](docs/images/queue.png)

You can also compare the versions of an agent, change it with a form that opens a pull request, and see everything that the agents wrote to GitHub.

## Repository layout

| Path | Contents |
|---|---|
| [`gateway/`](gateway/) | LLM gateway configuration, with Postgres, Kafka and Redis |
| [`agents/`](agents/) | Agent code and definitions |
| [`docs/adr/`](docs/adr/) | Architecture decision records |
| [`docs/deliveries.md`](docs/deliveries.md) | What the agents delivered |

## Conventions

- Everything in the repository is written in English.
- One pull request per issue, linked with `Closes #N`.
- `main` only changes through a pull request, with review and green CI (lint, secret scanning and gateway checks).
- The agent works as its own GitHub App, never under a person's name.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org/).
- Secrets live only in untracked `.env` files. Each `.env.example` lists the variables, without values.

## License

[MIT](LICENSE)
