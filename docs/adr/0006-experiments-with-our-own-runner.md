# 0006: Compare agents with our own experiment runner

- **Status:** Accepted
- **Date:** 2026-12-27

## Context

Today we change a prompt or a limit and cannot tell if it helped. Each version worked on different issues, so the history does not answer it. v0.6.0 runs every version on the same tasks and compares the results.

Three things make this harder than running the agents twice:

- **The same agent gives a different answer each time.** One run of each version says almost nothing.
- **To know if a solution works, its tests have to run.** Until now the platform has never executed generated code.
- **Each run costs money**, so an experiment has a price that we have to know before it starts.

## The terms

| Term | Meaning |
|---|---|
| **Task** | A closed issue of this repository: its text, the commit before the solution, and the tests that say if a solution works |
| **Variant** | One complete configuration of the platform. The first one is the base, and the others say only what is different |
| **Repetition** | One more run of the same variant on the same task |
| **Score** | What is measured in one solution. The main one is whether the task was solved: yes or no |
| **Experiment** | A question, with its tasks, variants, repetitions and spending limit, in one file |

## Decision

**We write a small runner of our own.** It starts the same graph, through the same queue and workers, that work on real issues.

```mermaid
flowchart LR
    file[Experiment file] --> runner[Runner]
    runner -->|task, variant and repetition| queue[[Kafka]]
    queue --> worker[Workers<br/>the same graph, without publishing]
    worker -->|the change, its cost and its rounds| postgres[(Postgres)]
    postgres -->|the change| scorer[Scorer]
    scorer -->|starts| box[Container<br/>no network, no keys]
    box -->|result of the tests| scorer
    scorer -->|score| postgres
    postgres --> report[Report in Markdown]
```

What we want to compare is our platform: the graph, the rounds of review, the limits and the prompts together. The parts of a runner that are hard to write already exist here: the queue, the parallel workers, the retries, the limits of spending and a run that continues after a stop. What is missing is the set of tasks, the container and the statistics. The first two are ours with any tool, because they depend on this repository.

### What can vary

| Can vary | Cannot vary |
|---|---|
| Prompt, model, tools and limits of an agent | `guardrails.py` and its maximums |
| Which agents work, and how many rounds of review | The tools that only read |
| Parameters of the harness, such as the attempts and the text sent when an answer is rejected | The commit, the text and the tests of a task |

A variant should change **one thing**. With two changes, the result does not say which one mattered.

### The tasks

15 of our 30 pull requests with code and tests added fewer than 135 lines of code, so 10 tasks are possible. But the tests that came with a solution cannot be used as they are. We looked at nine of them, and **in at least four the tests use names that the issue never says**, such as `make_request_id` in [#44](https://github.com/felipebill/platform.ai/issues/44). A correct solution with another name would fail.

So each task has one of these, and [#97](https://github.com/felipebill/platform.ai/issues/97) chooses which:

- Tests that use only what the text of the task says, such as a command and what it prints.
- The names that the tests need, added to the text of the task. All the variants receive the same text.

The agent must not reach the solution. The platform chooses the commit that it reads, and its tools accept no other.

### How to run the generated code

Each solution runs in a new container, which is removed at the end. The dependencies are in an image built before, from the commit of the task. Only the result of the tests and a limited part of the output come back.

We tried it with Docker and the code of [#113](https://github.com/felipebill/platform.ai/pull/113):

| What the code tried | What happened |
|---|---|
| Open a connection to the internet, to a name or to this machine | No network |
| Write to the system or to the code of the task | Read-only |
| Find the Docker socket, or a key in the environment | Neither is there |
| Fill the disk | Stopped at the size of `/tmp`, which is in memory |
| Start processes without end | Stopped at the limit |
| Use more memory than allowed | Killed |
| Run 205 normal tests of the repository | They passed, in less than a minute |

- The settings are `--network none`, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, a user without privileges, no folder of the machine that can be written, and limits of memory, processes and CPU.
- **Docker does not limit the time.** The runner has to stop the container.
- Tests that need Postgres, Redis or Kafka do not run there, so tasks that depend on them are left out for now.
- The workers never receive the Docker socket, because it gives control of the whole machine. A separate process on this machine, the scorer, starts these containers.

A container shares the kernel with the machine, so this is protection against mistakes of a model and not against a skilled attacker. It is enough while every task comes from our own issues.

### How many repetitions

We simulated experiments with two variants, where the tasks go from very easy to very hard and the change helps all of them equally. The table has the **smallest difference in tasks solved that an experiment finds 8 times in 10**:

| Tasks | 1 repetition | 3 repetitions | 5 repetitions | 10 repetitions |
|---|---|---|---|---|
| 10 | 65 points | 40 points | 30 points | 20 points |
| 20 | 45 points | 25 points | 20 points | 15 points |
| 30 | 35 points | 20 points | 15 points | 15 points |

For example, 40 points is going from 5 to 9 tasks solved in 10. The difference between two prompts is usually smaller than that.

- **The default is 3 repetitions.** With the same number of runs, more tasks help a little more than more repetitions, and they represent the real work better. So the set of tasks should grow.
- **The comparison is made task by task.** For each task we take the difference between the variants, and then the average with an interval of 95%. This is the paired analysis of [Adding Error Bars to Evals](https://arxiv.org/abs/2411.00640). The number of samples is the number of tasks, and not of runs.
- **If the interval includes zero, the report says "no difference found"**, and not "they are equal".
- **The number of runs is fixed before the start.** Stopping when the result looks good finds differences that do not exist.
- Cost and tokens are amounts and not yes or no, so we expect to see smaller differences in them.

### What it costs

Our four runs with a review took from US$ 0.09 to US$ 0.40, without counting the plans, with an average of **US$ 0.20**. The first work of the coder alone was US$ 0.09.

| Experiment with 2 variants | Runs | With the review | Only the coder |
|---|---|---|---|
| 10 tasks, 3 repetitions | 60 | US$ 12 | US$ 5 |
| 20 tasks, 3 repetitions | 120 | US$ 24 | US$ 10 |
| 20 tasks, 5 repetitions | 200 | US$ 40 | US$ 17 |

These are estimates from four runs, so the real cost can easily be twice as much. The file shows the estimate again before it starts, from the runs that exist by then.

- **A question about one agent runs only that agent.** It is cheaper, and the reviewer cannot hide a mistake of the coder.
- **Experiments have their own virtual key**, with its own budget. An experiment can never use the money of the real issues, and the gateway refuses calls after the limit.
- **A run only starts if its own limit still fits in what is left** of the limit of the experiment.
- **The cache of the provider changes the price, not the answer.** The order of the variants is mixed, and the report shows the tokens as well as the cost.

## What an experiment cannot say

- **That a small improvement is real.** With 10 tasks, nothing below about 40 points is visible.
- **That a variant is better in other repositories.** All the tasks come from this one, in Python, with the same author.
- **That the code is good.** Passing the tests does not mean that it is clear or safe. The opinion of a model about this is shown apart, and does not decide.
- **That two variants are equal.** Not finding a difference is not the same.
- **Anything about security.** The guardrails are never relaxed because of a result.
- **What a new model will do.** A result is valid for the model, the prompt and the code that were recorded with it.

## Alternatives considered

We read the documentation of each tool, and did not run our agents in them.

| Alternative | What it gives | Why not now |
|---|---|---|
| [Inspect](https://inspect.aisi.org.uk/), MIT, by the UK AI Security Institute | **The best fit.** Repetitions, a container without network for each sample, limits, retries and a page to see the results | It wants to be what runs the agent, with [the calls to the model](https://inspect.aisi.org.uk/agent-bridge.html) going through it. We would keep two places for the state, the cost and the conversations of a run. Its [cost limit](https://inspect.aisi.org.uk/setting-limits.html) is for one sample, and we need one for the whole experiment |
| [promptfoo](https://www.promptfoo.dev/docs/guides/evaluate-coding-agents/), MIT | Many ready checks, a file in YAML, repetitions and a limit of cost for each test | Its own guide says that its workspaces are not sandboxes, and it shows no intervals for the difference between variants. It is one more language, Node. OpenAI [agreed to buy it](https://promptfoo.dev/blog/promptfoo-joining-openai) in March 2026, and it says it stays open source |
| [MLflow](https://docs.databricks.com/aws/mlflow3/genai/eval-monitor/concepts/eval-harness), Apache 2.0 | A place to keep and compare the results | It is one more server. Its page on evaluation does not mention repetitions, a spending limit or the isolation of code |
| [Harbor](https://github.com/harbor-framework/harbor), Apache 2.0, by the creators of Terminal-Bench | Tasks in containers, made to evaluate coding agents | It is made to compare agents that work inside a container. Ours only read, and propose a change |
| A public benchmark, such as SWE-bench | Results that can be compared with others | It does not say how the agents work in this repository, and costs much more |
| Only looking at the pull requests | Nothing to build | It is what we do today |

## Risks

- **More code of our own to maintain.** The statistics are a few lines, but a mistake there gives wrong decisions. The report is tested with data whose answer is known.
- **Improving only for these tasks.** After many experiments, a prompt can fit the 10 tasks and nothing else. Some tasks stay out of the daily use, and are only run to confirm a decision.
- **The model may know the solution.** This repository is public, so a future model can have read it during its training. The date of the task and the model are recorded.
- **A bad task counts as a bad agent.** Each task is checked first: its tests fail before the solution and pass after it.
- **The cost grows with the number of variants.** An experiment has two by default.

## When to revisit

- We need a page to explore the results, or tasks from other repositories: look at Inspect again, before writing ours.
- Issues of other people become tasks, or the code needs a network: use stronger isolation than a container, such as gVisor or a virtual machine.
- The statistics need more than two variants or more than one measure to decide.

## Consequences

- The order of the work is [#97](https://github.com/felipebill/platform.ai/issues/97) to [#104](https://github.com/felipebill/platform.ai/issues/104).
- The runs of an experiment use a token of GitHub that can only read, and the graph ends before the step that publishes.
- The code of a normal run is still never executed. If experiments show that the container is reliable, running the tests before a pull request is a separate decision.
- The first experiment, in [#104](https://github.com/felipebill/platform.ai/issues/104), needs about US$ 5 to US$ 12, and a new virtual key for it.
