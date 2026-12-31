# 0008: Describe a pipeline in a file, as a list of steps between fixed ones

- **Status:** Accepted
- **Date:** 2026-12-30

## Context

The order of the steps is code in `graph.py`. [`flow.yaml`](../../agents/flow.yaml) chooses who does each step and how many rounds there are, but it cannot add an agent, a gate or an approval. v0.9.0 lets a person build that in the pages, so the pipeline has to become a file.

That file can also weaken the platform: publish without a check, repeat without an end, or spend without a limit. So this record decides first what the file cannot say.

## Decision

A pipeline is **a list of steps, in the order in which they run**. A step can send the work back to an earlier one, a limited number of times. There are no conditions, no expressions and no code in the file.

```yaml
# agents/pipelines/with-team.yaml
name: with-team
description: For an issue that needs code and documentation
steps:
  - name: plan
    type: agent
    agent: planner
    writes: plan
  - name: approve-plan
    type: approval
    back_to: plan
    max_rounds: 3
  - name: build
    type: supervisor
    agent: lead
    writes: change
    team: [coder, docs-writer]
    max_calls: 4
  - name: small
    type: rule
    rule: max_files
    value: 5
    back_to: build
    max_rounds: 2
    after_last: stop
  - name: review
    type: review
    agent: reviewer
    back_to: build
    max_rounds: 3
    after_last: continue
```

The definitions of the agents stay as they are ([ADR 0003](0003-agent-loop-and-definitions.md)). The pipeline only has their names.

### The types of step

| Type | Who does it | Deterministic | In the file |
|---|---|---|---|
| `agent` | One agent writes a plan or a change | No | Yes |
| `supervisor` | An agent chooses who of its team works next | No | Yes |
| `review` | An agent looks for problems in the change | No | Yes |
| `rule` | Our code checks the change, with a rule from a list of the platform | Yes | Yes |
| `approval` | A person approves the last plan or change | No. It waits for a person | Yes |
| Action by code | Our code reads, checks the guardrails, comments and publishes | Yes | **Never** |

`review`, `rule` and `approval` are the gates. Each one says to which earlier step the work goes back, and how many times. After the last round, `after_last` says if the run stops or continues with the problem shown in the pull request. A rejected approval has no such option: it always stops.

When the work goes back, all the steps after that point run again, also the gates that had passed. So a person never approves one change and publishes another. The rounds of a gate count for the whole run and never start again. A correction that changes nothing goes to the step after a review with `after_last: continue`, as today. Any other gate looks at the work again, because an agent that disagrees must not go around a person or a `stop`.

### What the file cannot say

The fixed steps are not in the file, so nobody can remove or move them. Our code adds them:

| Fixed step | Where |
|---|---|
| `read`: the issue, and whether the owner approved it | Before the first step |
| `check`: the guardrails, on the whole change | After each step that writes a change, and after each member of a team |
| `ask`: the question to the person | Before each approval |
| `publish`: checks the issue again, then writes the branch and the pull request | After the last step |
| `stop`: ends the run with the reason of the gate | Where a gate sends the work after its last round |

The review by a person on GitHub is outside the pipeline, and the ruleset of `main` requires it.

The rest is refused by one function, before the first call to a model. The run, the CI and the pages use the same one:

- A step with the name of a fixed one, a repeated name or a repeated key. YAML accepts a repeated key, and silently uses the last one.
- A pipeline where no step writes a change, or where no `review` comes after the last one that does.
- A `back_to` that is not an earlier step that writes what the gate looks at.
- A gate without `max_rounds`, or a supervisor without `max_calls`.
- Any number over its maximum in `guardrails.py`, which the agents cannot change: 10 steps, 3 rounds of a review or a rule, 10 of an approval, 8 calls in a team and a depth of 2.
- An agent that does not exist, or a team that contains itself.

### How a team works

A supervisor is a step of our graph, and so is each member of its team. It answers with one name of its team, or with "done", the task for that member, and the reason. Our code checks the name, runs the member, applies the guardrails to its change, and shows the supervisor the result. The supervisor sees a summary and the list of files, never the whole conversation. It has only tools that read.

A member that does not finish is a result too, so the supervisor can choose again with the calls that are left. When a gate sends the work back, it goes to the supervisor, which starts to count again: a person who rejects a change does not have to find a team without calls. If the supervisor itself does not finish, the run goes on with the change that passed the guardrails.

A member can be another supervisor, with its own team and its own `max_calls`. That is the hierarchy, and it stops at two levels.

**A supervisor that does not end is stopped by four limits**, and none of them depends on the model:

1. **`max_calls`** of its step, each time that the work comes to it. When it ends, the supervisor is not asked again. If there is a change that passed the guardrails, the run goes to the next step, and the pull request says that the limit was reached. Without one, the run ends in the step `stop`, with the reason.
2. **The limits of the agent** in its definition.
3. **The limits of the run**, which all the agents share: US$ 2.00, 60 calls to the model and 30 minutes of work.
4. **The number of steps of the graph**, calculated from the file. It is only for a mistake in our code. The default of LangGraph is 10,007, which is too high to protect anything.

### The pipeline of today stays as the default

`simple.yaml` is what runs today: `coder`, then `reviewer`, with up to 3 rounds. A run uses it when nobody chooses another one.

- **It costs less.** In a small issue the supervisor has only one agent to choose, and is paid to choose it.
- **It is predictable.** The number of agents is known before the run.
- **It is what we know.** Its deliveries are [recorded](../deliveries.md), and a new pipeline needs something to be compared with.

A small issue does not *have* to use it, but a pipeline with a team has to show in a real run that it is worth its price.

### Relation with `flow.yaml`

| Today | After [#150](https://github.com/felipebill/platform.ai/issues/150) |
|---|---|
| `coder`, `reviewer`, `planner`, `max_reviews` | In the steps of each pipeline |
| `plan_first`, `--plan` | A second file, `with-plan.yaml`. `--plan` still chooses it. A plan can be rejected up to 10 times, and today there is no number |
| `harness` | Stays in `flow.yaml`, because it is not about the order |
| Nothing | `pipeline: simple` in `flow.yaml`, and `--pipeline NAME` for one run |

An option that moved is refused, and the error says where it is now. Two places for the same choice would hide which one is used.

### A run keeps its pipeline

The whole pipeline is saved in the state of the run, as the options are today, and a hash of its content identifies it. A run that continues, also days later, builds its graph from what it saved and not from the file. Only `guardrails.py` is the one of now: if a maximum became lower, a pipeline over it is refused.

A run that was saved before this change starts again, as in every change of the state ([ADR 0004](0004-orchestration-with-langgraph.md)).

## What we tested

We used LangGraph 1.3.6 with fake agents. No model was called.

### Another file in the middle of a run

A run waited in `approve`. Then we continued it with a graph made from another file:

| What changed in the file | What LangGraph did |
|---|---|
| `check` was removed | Published without it |
| A new gate was added before `approve` | Never ran it |
| `approve` was removed, or got another name | Ended at once as finished, with no error and nothing done |

LangGraph does not notice any of them. That is why a run keeps its pipeline.

### Supervisor, hierarchy and swarm

Each fake agent has the number of calls and a size of conversation close to the ones of our real runs, and the prices of [`gpt-6.2-sol`](https://developers.openai.com/api/docs/pricing) on 2026-12-30. So the costs below are **estimates**, good to compare the forms and not to predict a bill. They say nothing about the quality.

| Form | Issue with only code | Issue with code and documentation |
|---|---|---|
| Fixed steps | US$ 0.23, 15 calls | US$ 0.29, 20 calls |
| Supervisor | US$ 0.25, 17 calls | US$ 0.33, 23 calls |
| Hierarchy, two levels | Not tested | US$ 0.36, 27 calls |
| Swarm, which passes the whole conversation | Not tested | US$ 0.56, 20 calls |

| Case | Supervisor | Hierarchy | Swarm |
|---|---|---|---|
| Who chooses the next agent | One agent, from a list | One agent in each level | Any agent |
| It never ends | Stopped by `max_calls` | The same, in each level | Two agents passed the work to each other, and spent US$ 3.42 in 8 steps |
| The process stops in the middle | The agents that ended were not paid again | The same | The same |

Two more things became rules:

- **Each member is a step of a graph with checkpoints.** We also ran the team inside one step without them, as the tools of an agent run today. After a stop, the agent that had ended was paid again: US$ 0.48 instead of US$ 0.28.
- **`recursion_limit` is not a budget.** It stops one execution, and starts again in the next. A second attempt continued the same loop.

## Alternatives considered

| Alternative | Why not |
|---|---|
| A graph in the file, with nodes and edges | It can describe anything, also a path around the guardrails, so each file would need a proof that there is none. It is also hard to edit on a phone. All that v0.9.0 needs fits in a list |
| Conditions and expressions in the file | It becomes a programming language, which is hard to check and to show in a page. A rule is written in Python once, with tests, and the file uses its name |
| Fixed steps written in the file, and refused when they are missing | More to write and to check, for the same result. The pages show them anyway, as locked |
| **Swarm** | The path is chosen by any agent, so it is the hardest to predict and to limit. By default, [`langgraph-swarm`](https://reference.langchain.com/python/langgraph-swarm) passes the full history to the next agent, which is what made it the most expensive here. In a [benchmark of LangChain](https://www.langchain.com/blog/benchmarking-multi-agent-architectures) it used fewer tokens than a supervisor, because there the agents answered directly to a user. Ours deliver one change |
| [`langgraph-supervisor`](https://docs.langchain.com/oss/python/migrate/langgraph-supervisor) | No longer actively maintained. Its documentation recommends agents as tools of another agent |
| Agents as tools of another agent | Less code. But our agents run without checkpoints, so all the team would be inside one step: paid again after a stop, and invisible in the page of the run |
| [Open Agent Specification](https://github.com/oracle/agent-spec) | It describes agents and flows in an open format. We would still need all the rules above, and to refuse most of what it accepts |

## Risks

- **A pipeline can be valid and bad.** The rules limit the damage, not the waste. [#154](https://github.com/felipebill/platform.ai/issues/154) shows the path and the highest cost before the pull request.
- **More agents reach the limits sooner.** Two agents with a review already use about a third of the 60 calls. The limits stay as they are until real runs show a reason to change them.
- **The supervisor reads what the members wrote**, and they read the repository. A text there can try to give it orders. It can only choose from its team, and nothing of what it says skips a gate.
- **An agent can propose a change in a pipeline**, as in its own definition. A person reviews every pull request, and `guardrails.py` stays blocked.

## When to revisit

- Steps that run at the same time. A list cannot say it, and [#100](https://github.com/felipebill/platform.ai/issues/100) needs it: probably a new type of step, with its branches inside.
- A pipeline that people need and a list cannot describe.
- The first real runs with a supervisor, if they are not better than `simple` in any type of issue.

## Open question: when a merged change is used

Today the workers use the definitions of their image, so a merged change waits for a `git pull` and `bash up.sh`. By the [principles of GitOps](https://opengitops.dev/), it would be applied without a person.

**Proposal, not decided here:** at the start of a run, the worker reads the agents and the pipeline from `main`, and saves the commit. The run uses that commit until its end. If the files are not valid, it uses the last valid ones, and the pages say so. The code of the platform still needs the script. The format above does not depend on the answer.

## Consequences

- [#150](https://github.com/felipebill/platform.ai/issues/150) creates `agents/pipelines/` with `simple.yaml` and `with-plan.yaml`, the function that validates them, and the graph made from them. Its criteria about a fixed step that is removed or moved become: a file that names a fixed step is refused.
- [#151](https://github.com/felipebill/platform.ai/issues/151) adds `rule`, and an approval of a change. [#152](https://github.com/felipebill/platform.ai/issues/152) adds the supervisor, and [#153](https://github.com/felipebill/platform.ai/issues/153) the second level.
- [#89](https://github.com/felipebill/platform.ai/issues/89) edits a list, with the fixed steps shown as locked.
- The name of a step is in the file, so the pages and the records cannot depend on names such as `code` or `review`. They use the type.
