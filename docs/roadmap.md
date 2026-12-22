# Roadmap

What each version delivers and the design ideas behind it. Later versions are plans, not commitments: each one gets its issues when it starts, and its main decisions become [ADRs](adr/).

## v0.3.0: agents in YAML

**Goal:** create an agent with a YAML file and a prompt, without writing Python. [Issues](https://github.com/felipebill/platform.ai/milestone/3)

- An agent is a file with its prompt, model, tools and limits. It can lower the limits of the platform, never raise them.
- The agent runs in a loop and can go back to read a file it missed. The loop comes from an existing library, called through one function so it can be replaced.
- The agent reads the review of its pull request and answers it.

## v0.4.0: agents that work together

**Goal:** one agent writes and another reviews, and a run can stop and continue. [Milestone](https://github.com/felipebill/platform.ai/milestone/4)

- LangGraph connects the agents, in sequence or in parallel.
- Checkpoints in Postgres, in a database separate from LiteLLM's. A run that fails continues from the last completed step.
- A run can pause for the approval of a person and continue later, even after a restart.
- Only temporary failures are retried. A refusal by the guardrails or an exhausted budget is not.
- Every step that writes to GitHub can run twice without creating a duplicate.

## v0.5.0: runs started by events

**Goal:** an approved issue starts the agent, without anyone at the terminal. [Milestone](https://github.com/felipebill/platform.ai/milestone/5)

```text
GitHub -> adapter -> common event -> Kafka -> workers -> agent -> pull request
```

- **Sources behind an interface:** each adapter turns its input into the same event. GitHub comes first, by polling. Notion, Slack and Jira can follow without changes to the workers.
- **Authorization in every source:** each adapter decides who may ask for work, as the `agent` label does today.
- **Several workers in parallel**, with each service in one role:

  | Service | Holds |
  |---|---|
  | Kafka | The tasks waiting to be done |
  | Redis | A lock with a deadline, for who is working on each issue now |
  | Postgres | What is finished, the number of the attempt and the checkpoints |

- **No duplicated work:** the lock avoids it, and Postgres has the final word before anything is written, because a lock can be lost.
- **Failures:** after a few attempts, a task goes to a separate topic for a person to look at. The spending limit applies to the task, not to each attempt.

Kafka is more than this volume needs. It is here to practice an event-driven design, so the queue also stays behind an interface.

## v0.6.0: knowledge of the repository

**Goal:** agents find the right context as the repository grows. [Milestone](https://github.com/felipebill/platform.ai/milestone/6)

- Retrieval over the code and the documentation (RAG), with the index in Postgres through pgvector.
- Measure if it helps: compare the cost and the result of the same issues with and without it.

## Considered and left out for now

| Idea | Why not now |
|---|---|
| DynamoDB instead of Postgres | LiteLLM needs Postgres for keys and spend, so it would be one more database. Worth another look if the platform moves to AWS |
| A2A protocol between agents | It connects agents of different systems, and ours run in the same process |
| `litellm.agent()` for the loop | It is in beta. The comparison belongs to the ADR of [#27](https://github.com/felipebill/platform.ai/issues/27) |
