# 0007: Build the local UI with Vue, on top of a small API

- **Status:** Accepted
- **Date:** 2026-12-28

ADR 0006 is the number of the decision about experiments, which is still a draft in [#135](https://github.com/felipebill/platform.ai/pull/135).

## Context

The UI answers one question: what are the agents doing, and what needs me? Today the answer is in several commands of the terminal, and the approval of a plan is a comment on the issue. The page of LiteLLM only shows the calls that go through the gateway, and it does not know the steps of a run.

v0.7.0 follows the runs and approves plans. v0.8.0 adds the queue, the agents and their results. One person uses it, on the machine where the agents run.

## Decision

- **The pages** are a [Vue 3](https://vuejs.org) application in the folder `ui/`, written in TypeScript with single-file components, and built with Vite.
- **The API** is a small FastAPI application in the package `platform_agent`, because the code that reads the runs is there. The types of the pages are generated from its OpenAPI schema, so a change in the API that breaks a page fails in the CI.
- **One address for both.** `platform-agent ui` serves the API and the built pages on `127.0.0.1:4100`. The browser never talks to Postgres, LiteLLM or GitHub.
- **A change in an agent** ([#88](https://github.com/felipebill/platform.ai/issues/88)) goes from the API to a pull request, never to `main`. For this, the pages have the key of the GitHub App since v0.8.0. Each token that they ask for can only read the files, or write a branch and a pull request.

```mermaid
flowchart LR
    person([You]) --> pages[Vue pages]
    pages -->|"GET every 2 seconds, POST for an answer"| api[FastAPI<br/>127.0.0.1:4100]
    api -->|reads the runs, saves the answer| postgres[(Postgres)]
    api -->|a run that can go on| kafka[[Kafka]]
    kafka --> worker[Workers]
    worker -->|each step| postgres
```

### Where the data comes from

| What the page shows | Source |
|---|---|
| The steps, their type and their order | The compiled graph, never a copy made by hand |
| State, attempts and issue of a run | `requests`, and the checkpoints for a run that a person started |
| Input and result of a step | The checkpoints |
| Tokens, cost and version of each agent | `model_calls` and `agent_versions` |
| Messages, tools and files that were read | `conversation_events` |
| What was written to GitHub | `github_writes` |
| Start, end and attempts of each step | **Missing.** [#66](https://github.com/felipebill/platform.ai/issues/66) has to record it |

The pages ask again every 2 seconds while a run is going, and stop when the tab is hidden. That is enough for one person, and it needs no open connection to recover.

### The steps of a run

The page shows what ran, in order: one row of real buttons, where a step that ran twice appears twice, inside its round. A keyboard and a screen reader work without extra code, and on a phone the row scrolls. The type of a step is shown by its shape, its text and its color.

The first version was the whole graph in a column, with every arrow. After using it, two things were not clear: the order in which the steps ran, and why some had a "×2". The graph with all its paths is in the [README](../../README.md#current-agent-graph).

### The button that approves

Any page open in the browser can send a request to `127.0.0.1`, so being local is not a protection. Each request has to pass these rules:

| Rule | What it stops |
|---|---|
| The `Host` is `127.0.0.1:4100` or `localhost:4100` | A site whose name points to this machine (DNS rebinding) |
| A request that changes something has `Sec-Fetch-Site: same-origin`, or the right `Origin` when the browser does not send it | Another site, and another port of this machine |
| Its body is `application/json`, and the API never sends CORS headers | A form of another page |
| Its page cannot be shown inside a frame | A click that the person did not see |
| It has the code of the plan, and Postgres saves only one answer for each | Two clicks, or an answer to an older plan |
| To change an agent, it has the version of the files that the person started from | Overwriting a newer change |
| To continue a run, it has the code of the stop, which changes with each attempt | Two clicks, or a page that is open since an older error |

This is the defense that [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) describes with Fetch Metadata, with the origin as the fallback. There is no login in this version: a program that already runs on this machine as the person can read `agents/.env` and use the terminal anyway.

The answer is saved in Postgres, and the step `approve` reads it there or on the issue. The App also comments it on the issue, so that GitHub has the whole history. There is still one step that approves, and the checks that it does before going on do not change.

Texts from a model or from GitHub are always shown as text. `v-html` is forbidden by the lint, and the Content Security Policy only runs scripts of our own address.

### What we tested

We built the pages of v0.7.0 and v0.8.0 in Vue 3.5.47 with sample data, and a small API with these rules, and opened them in Chromium:

| What we did | What happened |
|---|---|
| Built all the pages | 62 KB compressed, with the styles |
| Opened them with a policy that forbids `eval` and other scripts | They work, because the templates are compiled by the build |
| Approved from our own page | Accepted |
| Sent the same request from another site, with and without CORS | Refused, and nothing was approved |
| Sent a form from another port of the same machine | Refused. `Sec-Fetch-Site` was `same-site`, so accepting that value would be a mistake |
| Opened the API with another name that points to this machine | Refused by the `Host` |

## What stays out

- **An editor of the pipeline, in v0.7.0.** Until now the order of the steps is code. A page to choose the agents, the supervisors, the gates and the approvals is wanted, and it first needs a decision about the pipeline as a file: which steps are fixed, how it is validated, and what happens to the runs that already started. That is the ADR of [#149](https://github.com/felipebill/platform.ai/issues/149), in v0.9.0.
- **Keys, models and budgets.** They stay in the page of LiteLLM, and we link to it.
- **The review of the final code and the merge.** They stay on GitHub.
- **A chat with the agents.** The work starts from an issue.
- **Access from other machines**, and more than one user.

## Alternatives considered

| Alternative | Why not now |
|---|---|
| Pages made by Python, with Jinja and [htmx](https://four.htmx.org/announcements/2026-08-28-htmx-4.0.0-is-released) | No Node and fewer moving parts, and enough for the lists. The graph that changes while it is open and the form of an agent with its diff need more code in the browser. The owner of the project also prefers Vue, and maintains it |
| React | The same architecture, with more libraries for graphs. Nothing in these pages needs them |
| Nuxt | Adds a server in Node. We already have one in Python, and there is nothing to index |
| [Vue Flow](https://github.com/bcakmakoglu/vue-flow) for the graph | Made for graphs that people move freely. Ours is read, and has 8 steps. The editor of the pipeline can also be a column, where a step is added between two others, and that works on a phone |
| Mermaid in the page | Good for the README. The steps are not buttons, and it is larger than the rest of the UI |
| [LangGraph Studio](https://docs.langchain.com/oss/python/langgraph/studio) | It shows the graph and the state. But it needs an account and a key of LangSmith, its page is on their site, and it connects to their development server instead of our workers. It knows nothing about the queue, the budget or the pull request |
| [LiteLLM Lens](https://docs.litellm.ai/docs/proxy/lens) | It shows the calls to models and tools of a run, and it is in beta. It does not know our steps, and cannot approve or continue a run |
| Server-sent events instead of asking every 2 seconds | Faster, and one more thing to reconnect and test. The API can add it later without changing the pages much |

## Risks

- **A second language and its packages.** The versions are fixed in the lock file, installed with `npm ci --ignore-scripts`, and few: Vue, its router and the tools of the build.
- **The agents cannot run the pages.** They only read and write files, so a mistake in the look is only seen by a person. The CI builds the UI and tests its components.
- **The lock file is larger than what an agent can write.** A person adds or updates packages.
- **The API shows code and issues without a login.** It never answers with a key or a token, and listens only on this machine.
- **The database is shared.** The pages can be open while a new version changes the tables, so the API reads them only with the code that already owns each one.

## When to revisit

- Somebody else uses it, or it leaves this machine: it needs a login, HTTPS and a record of who did what.
- A pipeline runs steps at the same time, which one row cannot show: a library for graphs.

## Consequences

- [#66](https://github.com/felipebill/platform.ai/issues/66) creates the API and records each step. It only reads. [#67](https://github.com/felipebill/platform.ai/issues/67) creates `ui/`, with its tests and its part of the CI.
- [#70](https://github.com/felipebill/platform.ai/issues/70) and [#87](https://github.com/felipebill/platform.ai/issues/87) add the answers. In the UI there is one button, "Continue", for what is `continue` or `send-back` in the terminal.
- Node becomes necessary to change the UI. The image of Docker builds it, so it is not necessary to use it.
