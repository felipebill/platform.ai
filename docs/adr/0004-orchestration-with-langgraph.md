# 0004: Orchestrate the agents with LangGraph

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Today one command runs one agent from start to end, in memory. v0.4.0 needs more than that:

- One agent writes and another reviews, and the work goes back when there are problems.
- A run that fails continues from where it stopped, without paying again for finished work.
- A run can wait hours for a person, with no process running.

## Decision

We describe a run as a [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) graph. It is already installed, because it is what runs the loop of [ADR 0003](0003-agent-loop-and-definitions.md). A graph has steps, a state that the steps share, and a checkpoint saved after each step.

### The steps

```mermaid
flowchart LR
    read[read] --> code
    read -.->|only when asked| plan
    plan([plan]) --> ask[ask]
    ask --> approve{{approve}}
    approve -->|rejected, with a reason| plan
    approve -->|approved| code
    code([code]) --> check[check]
    check --> review([review])
    review -->|problems| code
    review -->|approved, or no rounds left| publish[publish]
```

Round boxes are steps with a model, square boxes are plain code, and the hexagon waits for a person.

| Step | What it does | What it may write |
|---|---|---|
| `read` | Reads the issue and the open pull request, and refuses what the owner did not approve | Nothing |
| `plan` | An agent proposes the plan | Nothing |
| `ask` | Shows the plan to the person | One comment on the issue |
| `approve` | Waits for the answer of the owner | Nothing |
| `code` | An agent writes the change | Nothing |
| `check` | Applies the guardrails to the change | Nothing |
| `review` | Another agent compares the change with the issue | Nothing |
| `publish` | Checks again that the issue is still approved and that nothing moved, then publishes | Branch, commit, pull request and label |

Only plain code writes to GitHub. When a run ends with a final error, plain code also comments the reason on the issue.

The `code` step already uses the guardrails, so that the model can correct its answer. `check` repeats them because it is on the only path to `publish`, whatever happens inside an agent.

### The rules

We tried the graph with LangGraph 1.3.6 and fake steps. It paused, continued in another compiled graph with the same checkpoints, and repeated only the step that failed. It also showed behaviours that need a rule:

| What we saw | Rule |
|---|---|
| Values in the `configurable` part of the configuration are saved in the checkpoint. A token there would go to the database | Tokens and keys stay in objects of the process. They never go in the state or in the configuration |
| A step that pauses runs again from its first line when it continues | A pause has its own step. The comment is in `ask`, before it |
| By default, a step is tried again after most errors, including a refusal by our guardrails | Each step with retries lists the errors that are temporary |
| A step that fails saves nothing, not even what it spent | The cost is recorded outside the state, before the error leaves the step |
| Python objects in the state give a warning, and will be blocked in a future version | The state has only text, numbers, lists and dictionaries |
| An agent inside a step saves its own checkpoints too, one for each call to the model | We turn that off. Its limits are counted in memory, and would start again after a restart |

The last rule has a price: when an agent stops in the middle, it starts again from its beginning. The limit of cost per run is what bounds it.

Checkpoints are saved before the next step starts (`durability="sync"`), in the Postgres that we already have. LangGraph is imported in one module, and each step is a normal function that can be tested without it.

## Alternatives considered

| Alternative | Why not now |
|---|---|
| Plain Python functions | Enough for the order of the steps and the cycle. We would still have to write the checkpoints, the pause and the continuation, which are the hard part |
| [Temporal](https://docs.temporal.io/ai) | Stronger guarantees for long work, and made for many workers. It needs one more server and its own workers, too much for a POC on one machine. It also [runs LangGraph graphs](https://docs.temporal.io/develop/python/integrations/langgraph), so choosing LangGraph now does not close this door |
| Agents that talk to each other with [A2A](https://docs.litellm.ai/docs/a2a) | A2A connects agents of different teams or systems over the network. Ours run in the same process and share a state, so it would only add a server, an authentication and more ways to fail |
| A graph where a model chooses the next step | More flexible, and harder to predict, limit and test. Our order is known, and only the result of the review changes the path |

## Risks

- **A step that writes can run twice**, when the process stops after the write and before the checkpoint. LangGraph cannot avoid it. `publish` and `ask` have to check what is already done.
- **Old approvals.** A run can continue days later, when the issue or the files changed. That is why `publish` checks both again.
- **Checkpoints have code and the text of issues.** They stay in our Postgres, in a separate database. Its user cannot read the data of LiteLLM, but the user of LiteLLM is the administrator and can read both.
- **Changes to the graph** can make a paused run impossible to continue. In that case it starts again. We do not migrate checkpoints.
- **More permission for the App.** Commenting on issues needs `Issues: write`, and today it can only read them ([ADR 0002](0002-agent-identity-with-a-github-app.md)). It is only needed for the pause and for the comment about a failure.

## When to revisit

- Workers on several machines, or runs that take days, which would favour Temporal.
- An agent of another team or in another language, which would favour A2A.
- An agent becomes so expensive that starting it again hurts more than keeping its checkpoints.

## Consequences

- The graph starts with the behaviour of today in [#35](https://github.com/felipebill/platform.ai/issues/35), and gains the checkpoints in [#36](https://github.com/felipebill/platform.ai/issues/36), the retries in [#37](https://github.com/felipebill/platform.ai/issues/37), the review in [#40](https://github.com/felipebill/platform.ai/issues/40) and the pause in [#41](https://github.com/felipebill/platform.ai/issues/41).
- The type of each step, model, code or person, is written in the graph. The diagram of [#64](https://github.com/felipebill/platform.ai/issues/64) and the UI of v0.8.0 use it.
