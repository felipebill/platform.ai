# Agents

An agent reads an issue and the repository and writes the change. Another agent reviews it, and then a pull request is opened for a person to review.

## Set up

Start the [gateway](../gateway/README.md) first. On Windows, use Git Bash.

1. [Create a GitHub App](https://github.com/settings/apps/new) in your account:

   - Webhook: turn off **Active**
   - Repository permissions: Contents and Pull requests (read and write), Issues (read and write)
   - Where can it be installed: only on this account

2. In the App's settings, generate a **private key** and keep the `.pem` file outside the repository. Then open **Install App** and install it on this repository only.

3. Copy `.env.example` to `.env`, if you have not done it yet, and fill in the App ID and the path to the private key.

4. Create the database where the runs are saved, as described in the [gateway](../gateway/README.md#create-the-database-of-the-agents), and paste the line it prints in `.env`.

5. Install the package in a virtual environment, from the root of the repository:

   ```bash
   python -m venv .venv
   source .venv/Scripts/activate   # on Linux and macOS: source .venv/bin/activate
   pip install -e "agents[dev]"
   ```

6. Create the [virtual keys](../gateway/README.md#create-the-virtual-keys-and-test-them), one for each agent.

7. Check everything with the [GitHub tools tests](../gateway/README.md#github-tools).

## Run

Run `platform-agent --version` to see the installed version without a `.env` file or the gateway.

With the gateway running and the virtual environment active:

```bash
platform-agent run --issue 12
```

The agent only works on an issue that is open, was written by the owner of the repository and has the label `agent`. The repository is public, so anyone can open an issue, and its text is given to the model. Anything else is refused before the model is called.

The agent runs in a loop: the model asks for the files it needs, as many times as it needs, and answers with the change. It only has tools that read. A new file comes complete. For a file that exists, the model sends only the texts to replace, and the command applies them, so it cannot alter another line by accident.

The command checks the answer against the repository. A file to modify must exist and must have been read, each text to replace must appear exactly once in it, and a file to create must not exist. It also formats the Python code with ruff, using the `ruff.toml` of the repository. A file that was not formatted before stays as the agent wrote it, so that no other line changes. Then it prints the diff, and the App opens a pull request with the label `agent-authored`. The generated code is never executed or saved on your machine.

- **To approve a plan before the change**, add `--plan`. See [approve a plan first](#approve-a-plan-first).
- **To see the changes first**, add `--dry-run`. Nothing is written to GitHub.
- **To ask for a correction**, review the pull request on GitHub and run it again. The agent adds a commit to the open pull request, based on its current files. If nothing is missing, nothing changes.
- **To start over**, close the pull request and run it again.
- **If it fails**, you can [continue it](#continue-a-run). No unfinished pull request is left. At worst there is an unused branch named `agent/issue-N-…`, safe to delete if you do not continue.
- **If somebody changes the same files during the run**, it stops instead of overwriting them. The same happens if the text of the issue changes, or if it is closed or loses the label `agent`.

### The steps of a run

See the [current agent graph](../README.md#current-agent-graph), or run `platform-agent graph` to print the Mermaid source locally.

| Step | What it does |
|---|---|
| `read` | Reads the issue and its open pull request, and refuses what the owner did not approve |
| `plan` | Only in the pipeline `with-plan`: another agent proposes what to change |
| `ask` | Before each approval: comments the plan or the change on the issue |
| `approve` | Only with an approval: waits for the answer of the owner |
| `code` | The agent writes the change |
| `check` | Applies the guardrails to the change. It is the only way out of `code` |
| `build`, `build/coder`, … | Only in the pipelines with a team: the [supervisor](#supervisor-of-a-team) chooses who works, and that agent works |
| `review` | Another agent compares the change with the issue, and sends its problems back to `code` |
| `publish` | Checks that the issue and the files are still the same, then writes to GitHub |
| `stop` | Only when a gate did not accept the work in its last round, or a team made no change: ends the run with the reason, without a pull request |

Only `plan`, `code`, `review` and the steps of a team use a model. The order comes from a file, the [pipeline](#pipelines). What each step does is in [`steps.py`](src/platform_agent/steps.py), and [`graph.py`](src/platform_agent/graph.py) builds a LangGraph graph from the file. See [ADR 0004](../docs/adr/0004-orchestration-with-langgraph.md) and [ADR 0008](../docs/adr/0008-pipelines-in-a-file.md).

### Approve a plan first

For a larger change, it is cheaper to correct the plan than the code:

```bash
platform-agent run --issue 12 --plan
```

The [`planner`](definitions/planner.yaml) reads the repository and comments a plan on the issue. Then the command ends, and nothing was written to a branch. There are three places to answer:

- **In the browser**, on the page [Approvals](http://127.0.0.1:4100/approvals). The run goes to the queue and [a worker](#run-the-workers) continues it.
- **In a terminal**, with `platform-agent approve 1f3a9c07`, or `platform-agent reject 1f3a9c07 "The reason"`. It does the same as the page.
- **On the issue**, with one of the commands in that comment, where `1f3a9c07` is the code of the plan. Then run `platform-agent continue RUN`:

```text
/approve 1f3a9c07
/reject 1f3a9c07 Keep the old command working too.
```

Your answer can come days later.

- **An approval** starts the change. Text after the code reaches the agent as a note.
- **A rejection** needs a reason, and makes a new plan with a new code. When the 10th plan is rejected, the run ends in the step `stop`, without a change.
- **Only the owner of the repository counts.** Answers of other people are ignored, and so is an approval of an older plan.
- **If the issue changes while the run waits**, the run stops, because you approved a plan for another text. Use `run` to start again.
- **An answer in the browser is also commented on the issue**, when the run goes on, with your text and without your name. It counts before a command on the issue. The database keeps who answered, when and where.
- **Without a worker**, `platform-agent continue RUN` also uses the answer of the browser.
- **With `--dry-run`**, the plan is only shown in the terminal.

The App needs the permission **Issues: Read and write**. Without it, the run stops before it pays for anything.

### Approve the change before the pull request

With the pipeline [`with-approval`](pipelines/with-approval.yaml), a person sees the finished change before anything is written to a branch:

```bash
platform-agent run --issue 12 --pipeline with-approval
```

It works as the approval of a plan, with the same three places to answer. While it waits, the run costs nothing and has no process. You see the diff, and the problems that the reviewer left open.

- **A rejection** needs a reason. It goes to the agent that wrote the change, and to the reviewer. All the steps after that agent run again, and then you are asked again.
- **An agent that changes nothing** does not go around you. You receive its reason, and the question again.
- **After the last rejection**, the run ends in the step `stop`, without a pull request.
- **The pull request has links** to your approval and to each rejection.

### The review by another agent

The [`reviewer`](#reviewer) reads the change before the pull request is opened. It sees the repository with the change in it.

- **If it finds problems**, the agent that wrote the change receives them and corrects it, or explains why not. The guardrails check the whole change again.
- **It always ends.** There are at most 3 reviews, or fewer with `max_rounds` in the [pipeline](#pipelines). A correction starts only if the run has enough money left to finish it, and a change that stayed the same is not reviewed again.
- **A change that is ready is not lost.** If a correction or a review does not finish, the last change that passed the guardrails is published. A failure of the model or of GitHub stops the run instead, so that you can continue it.
- **The pull request shows** the problems of each round, the answers, what is still open and the cost of each agent.

Its approval does not merge anything. A person still has to review the pull request.

### Continue a run

Each step is saved in Postgres when it finishes. A run that stops because of an error, or because the computer was turned off, continues from the step where it stopped:

```bash
platform-agent continue 12-1f3a9c07
```

The id is in the first line that `run` prints. The finished steps do not run again, so their model calls are not paid again.

- **If the agent was the one that stopped**, it starts again from its beginning, because the checkpoint does not have its conversation. What it already spent still counts for the [limit of the run](#guardrails).
- **If the issue or the files changed since then**, nothing is written. Use `run` to start again.
- **If it stopped while writing to GitHub**, each write is done only if it is missing. The result is one branch, one commit and one pull request.
- **If its pull request was closed**, the run stops. Use `run` to start over.
- **A refusal is not worth continuing.** The same step would refuse it again.

What is saved is the issue, the reviews, the files that the agent read, the change and the cost. Tokens and keys are never saved, and continuing a run creates a new token.

### Keep two runs away from the same issue

Two runs on the same issue would pay twice and could write over each other. With Redis, the second one stops at once and says why.

1. Start Redis, with the [profile `events`](../gateway/README.md#kafka-and-redis) of the gateway.
2. Set `PLATFORM_REDIS_URL=redis://127.0.0.1:6380` in `agents/.env`.

- **The lock ends by itself.** A run renews it every 20 seconds, and it lasts 60 seconds. So after a run is killed, wait up to a minute to continue it.
- **It is checked before each write to GitHub.** A run that lost the lock stops without writing, also without a comment, because another run may be working on the issue. You can continue it later.
- **It is optional.** Without `PLATFORM_REDIS_URL` there is no lock, and a dry run never needs it.

The workers also record each request and its attempts in the table `requests` of Postgres. [ADR 0005](../docs/adr/0005-events-with-kafka-redis-and-postgres.md) explains why a lock is not enough.

### Put the approved issues in the queue

This is the first part of the runs without a person at the terminal. It finds the approved issues and puts them in Kafka, and [the workers](#run-the-workers) take them from there.

```bash
platform-agent source --dry-run
platform-agent source
```

The first command only shows the issues. The second one reads them every 60 seconds until you press Ctrl+C. It needs Kafka, from the [profile `events`](../gateway/README.md#kafka-and-redis) of the gateway.

- **An issue is approved** when it is open, was written by the owner of the repository and has the label `agent`. So add the label only when the work can start. Any other issue is left out, with the reason. The worker will check it again before it starts.
- **Each issue is published once**, also after a restart. The table `requests` of Postgres remembers it, so removing the label and adding it again does not start the issue again. For that, [send it back](#look-at-the-failed-tasks) if it failed, or use `run`.
- **If GitHub, Postgres or Kafka stops**, the process says so and tries again in the next read. What was not published waits in Postgres.
- **It needs no public address**, because it asks GitHub. The token for the issues can only read them, and also pull requests when it reads [Jira](#take-requests-from-jira).
- **It also asks how the pull requests of the agents ended**, for the [results of each agent](#see-the-runs-in-the-browser), with another token that only reads them. It asks again every 10 minutes while one is open, every day after it was closed, and never after a merge.
- **If the data of Kafka is lost**, start it once with `--publish-again`. It publishes again every request that did not end.

### Take requests from Jira

The same `source` can also read a project of Jira Cloud. It copies each approved ticket to an issue on GitHub, and from there everything is the same as for any other issue.

> **The title and the description of an approved ticket become as public as the repository.** Keys and tokens with a known format and mentions of people are hidden, but nothing else is.

1. Create an [API token](https://id.atlassian.com/manage-profile/security/api-tokens) **without scopes**.
2. Set `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` and `JIRA_PROJECT` in `agents/.env`.
3. Run `platform-agent source --dry-run`. It shows the approved tickets and writes nothing.

- **A ticket is approved** when it is not done, has the label `agent`, and only the account of the token created it and changed its title, its description or its labels. Anybody in the project can edit a ticket, so its history is read too. If another person changed any of these, it is left out for good: create a new ticket.
- **The answers go to the ticket**: first a link to the issue, and at the end a link to the pull request, or to the issue if the agent failed.
- **Each ticket is copied once.** A later change in the ticket does not reach the issue. To stop the work, remove the label `agent` from the issue on GitHub.
- **If Jira stops**, the issues of GitHub are still read.

### Run the workers

A worker takes the tasks from Kafka and does the same as `platform-agent run`, without anybody at the terminal. In this folder, with the [services of the gateway](../gateway/README.md#kafka-and-redis) and their profile `events` running:

```bash
bash up.sh
platform-agent status
```

This builds the image and starts one source, two workers and the pages, with the settings of `agents/.env`. From then on, **an issue starts by itself when it receives the label `agent`**. The agent comments there when it starts, and the result is a pull request. To stop everything, run `docker compose down`.

| Setting in `agents/.env` | Default | What it changes |
|---|---|---|
| `PLATFORM_WORKERS` | 2 | How many workers start |
| `PLATFORM_PARALLEL_RUNS` | 2 | How many runs each worker has at the same time, up to 4 |

- **The cost adds up.** Each run has its own [limit](#guardrails), and four can run at once. The budget of the virtual key of each agent limits all its runs together.
- **There is no plan to approve.** The label is the approval, and you review the pull request. To have a plan in every task, set `pipeline: with-plan` in the [options of the flow](#options-of-the-flow). For a plan in only one, use `run --plan`, which needs the label too. Run `docker compose stop source` before you add it, or the source starts another run without a plan. The workers can stay on. Start the source again when the issue is closed.
- **A run that fails is tried again**, up to 3 times, from the step where it stopped. All the attempts share the limit of the run. After the last one, the task [waits for you](#look-at-the-failed-tasks). A refusal, or a run that reached its [limit](#guardrails), is not tried again.
- **A worker that disappears is replaced.** Another one continues its runs after about a minute.
- **When you stop a worker**, it ends the current step, for up to 2 minutes, and saves it. The next start continues from there, and this does not count as an attempt.
- **An issue is never worked on twice at the same time**, because of the [lock](#keep-two-runs-away-from-the-same-issue).

After a change in the code or in the definitions, run `bash up.sh` again. It is `docker compose up --detach --build` with the commit of the code, which each [attempt](#see-which-worker-and-code-a-run-used) records. Without the script, the image says that its commit is unknown. To run one worker without Docker, use `platform-agent worker`, with `PLATFORM_REDIS_URL` set.

### See which worker and code a run used

A run keeps its id in all its attempts, and each attempt can run in another worker, from another image. The page of the run shows them in "Attempts of the run", and so does the terminal, with the pipeline and the versions of the agents in each one:

```bash
platform-agent versions 12-1f3a9c07
```

```text
Attempt 1, 2026-12-30 10:02:11, worker 3f2a9b1c0d2e, commit eb69d8a6cbb6, pipeline simple d3dc950e299d, disappeared
  18dd4a74f974  coder, platform 0.7.0, openai/gpt-5: 5 calls, US$ 0.0913
Attempt 2, 2026-12-30 10:04:30, worker 9e8d7c6b5a40, commit eb69d8a6cbb6, pipeline simple d3dc950e299d, finished
  4be1c07d92aa  reviewer, platform 0.7.0, openai/gpt-5: 2 calls, US$ 0.0196
```

- **The worker** is the id of its container, so `docker logs 3f2a9b1c0d2e` finds it while it exists. Outside a container, it is the name of the computer and the number of the process.
- **The commit** is the one of the code when the process started. It also says when the folder `agents` had changes that were not in a commit. If nobody knows it, it says `unknown`, and never a guess.
- **`disappeared`** is an attempt whose process ended without a word, such as after a power cut. The page says it as soon as the lock of the run ends, and the terminal when the next attempt starts.
- **An attempt in a terminal** is recorded too, also of a dry run. The number counts all of them, so it can be higher than the one in `platform-agent status`, which only counts the ones of the workers.
- **The records are in the table `run_attempts`.** Each call to the model and each write to GitHub has the `attempt_id` of its attempt. Nothing is known about the attempts from before this table.

### Follow the workers

```bash
platform-agent status
```

```text
STATE                 RUN               TRIES        COST  SINCE             WORKER        TASK
running               12-1f3a9c07           1  US$ 0.0412  2026-12-27 10:02  3f2a9b1c0d2e  github me/app 12 for 'coder': Explain how to run
waiting               14-5be20d11           0  US$ 0.0000  2026-12-27 10:03  -             github me/app 14 for 'coder': Add a license
finished              9-77c01b2e            1  US$ 0.0935  2026-12-27 09:40  -             github me/app 9 for 'coder': Correct the links

1 running, 1 waiting, 1 finished. Cost of all: US$ 0.1347
```

- **`trying again`** is a task whose last attempt failed. The worker waits 30 seconds and starts the next one by itself.
- **`stopped`** is a task whose worker disappeared. It continues when a worker is running again. This needs `PLATFORM_REDIS_URL`.
- **The worker** is the one of the [last attempt](#see-which-worker-and-code-a-run-used), for a task that one has now. `docker logs` accepts it.
- Use `--state STATE` to show only tasks in that state, for example `--state failed`.
- **The last 10 finished tasks** are shown. Use `--all` for the others.
- **The cost** is of the whole run, with all its attempts. Runs that you start with `platform-agent run` are not here.

**The id of the run follows a request from the issue to the pull request.** It is in the comment that announces the start, in each line of the log, in the text of the pull request and in the comment of a failure. `platform-agent log RUN` shows [the conversation](#see-what-the-agents-did) of the same run.

In the containers, the log has one JSON object per line, with the time, the level, the message and the ids: `request_id`, `task_key`, `run_id`, `attempt`, `attempt_id` and `step`. To see one run:

```bash
docker compose logs --no-log-prefix worker | grep 12-1f3a9c07
```

Keys, tokens and passwords are replaced by `[hidden]`, and long messages are cut. For text instead of JSON, change `PLATFORM_LOG` in `docker-compose.yml`.

### Cancel a run

```bash
platform-agent cancel 12-1f3a9c07
```

This stops a run for good, whoever is running it: a worker, another terminal, or nobody yet. The id is in `platform-agent status`, also for a task that waits in the queue. The other runs go on.

- **A run that is working** stops before its next step, its next call to the model or its next write to GitHub. A call that already started ends first, and is paid.
- **A run that waits**, for a worker or for the answer to its plan, never goes on.
- **A comment on the issue** says that the run was cancelled, what it cost, and what it left on GitHub if it was already publishing. The run writes it when it stops, or the command does if nobody is running it. If the comment fails, cancel the run again. For a task of the workers, the command only comments when `PLATFORM_REDIS_URL` is set. Without it, a worker always does.
- **It is not a failure.** The state is `cancelled`, and neither `send-back` nor `continue` starts it again. To start over, use `run`.
- **A run that already ended does not change**, also if it failed.

The user of the computer and the time are recorded in the table `cancellations`. The comment does not show the user. Removing the label `agent` also stops a run, but only when it is about to publish, after it paid for the work.

### Pause all the agents

```bash
platform-agent pause
platform-agent unpause
```

This stops every agent at once, for example when something looks wrong or you need the budget for something else. The button in every page of the [browser](#see-the-runs-in-the-browser) does the same.

- **No new run starts.** The workers leave the tasks in the queue, the source stops reading the issues, and `platform-agent run` waits.
- **A run that is working** stops before its next step, its next call to the model or its next write to GitHub. A call that already started ends first, and is paid.
- **Nothing is cancelled**, and the pause does not use an attempt. After it, each run goes on by itself from its last step. The steps that ended do not run, or cost, again. The step that was in the middle starts again.
- **A run in a terminal** waits there. You can also stop it with `Ctrl+C`, and go on later with the `continue` command that it shows.
- **The pause stays** after a restart of the workers or of the computer, until somebody ends it. `platform-agent status` says since when and by whom.

The table `pauses` keeps who started and ended each pause.

### See what was written to GitHub

GitHub shows every change in the name of the App. This shows which run, step and agent made it:

```bash
platform-agent writes 12-1f3a9c07   # by a run
platform-agent writes 15            # by all the runs of a pull request
platform-agent writes               # the last 20
```

Use `--last N` to show the last N writes instead of 20 when no run ID or pull request number is given.

```text
2026-12-27 10:04:11  pull request agent/issue-12-1f3a9c07 (12-1f3a9c07, publish, coder)
  done: https://github.com/me/app/pull/15
```

The page **Writes** of the [UI](#see-the-runs-in-the-browser) has the same records, first the ones that failed or are `unknown`, with filters by run, agent and result. Nothing can be changed there.

- **Every write is there**: branches, commits, pull requests and changes to their text, labels, comments, and the issues copied from Jira. What people do on GitHub is not.
- **The record starts before the write**, in the table `github_writes` of Postgres. If it cannot be saved, nothing is written.
- **`unknown`** is a write whose process stopped before the answer. When the run continues, it looks on GitHub first, and completes the record without writing twice.
- **A write that GitHub refused** has its error. Keys and tokens are replaced by `[hidden]`.
- **Older runs have no records**, and `platform-agent clean` does not delete them.

### See the runs in the browser

The pages show the runs, and first the ones that need you ([ADR 0007](../docs/adr/0007-local-ui-with-vue.md)). `bash up.sh` starts them with the workers. Open <http://127.0.0.1:4100>.

To use them without Docker, build them once, and again after each update. It needs [Node](https://nodejs.org) 22.22 or newer:

```bash
cd ../ui
npm ci
npm run build
platform-agent ui
```

Only one of the two can use the port. For the second one, choose another port with `platform-agent ui --port 4200`.

- **What needs you** is a plan that waits for your answer, or a run that failed or stopped in the last 7 days. A failure leaves this place when the same issue has a newer run.
- **The list updates by itself**, every 2 seconds while a run is going and every 10 seconds otherwise. A page in a hidden tab asks nothing.
- **Click on a run** to see its steps in a line, in the order in which they ran, with the time and the state of each one. When a step sends the work back, such as a review that found problems, the next ones appear again as **Round 2**. The shape shows who does the step: the model, our code or you.
- **A long run moves sideways.** When its steps do not fit, drag them, use the round buttons, or go from step to step with the arrow keys. The strip below shows which ones are on the screen, and a click on it goes there.
- **Click on a step** to see what it received, its result, the files that the agent read, what it changed, and its attempts, tokens and cost. A correction shows only what is new in it. Each section closes with a click on its title, and stays that way in the other runs. After `platform-agent clean`, the task and the files that it read are gone, and the rest stays.
- **Read the whole conversation** of a run, or go to it from one of its steps: what each agent received and answered, with the time and the cost so far. A tool shows its input and output when you open it. The search looks at all of it, and stays in the address. The number of a message is a link to it. While the run works, new messages appear by themselves.
- **Answer the plans and the changes in Approvals.** It has all the ones that wait, and the ones that you answered in the last 7 days. Only the first answer to each one counts, also when you click twice or have two tabs open. See [approve a plan first](#approve-a-plan-first).
- **Continue a run that stopped** with the button on its page, which also shows what is left of [its limits](#guardrails). A worker goes on from the step that failed, and the steps that ended do not run again. Two clicks continue it once. There is no button when the guardrails refused the run, when it has no budget left, or in a dry run. The page then says why, and shows the command to use after you solve it, if there is one.
- **See the queue**: what each worker does now, what waits for one and what failed, with the same numbers as `platform-agent status`. A task whose worker disappeared has a warning, which can take up to a minute. A task that waits and is not in Kafka yet says so. Without Redis the page still opens, and says that it does not know if the workers are alive. The page reads Postgres and Redis, and never takes a task or a lock.
- **Run a failed task again** from the queue. It is the same as to continue its run: from the step where it stopped, in the same limits, and only once for each failure. It never opens a second pull request.
- **See the agents** with their description, model, version, prompt, tools and limits. A limit that a definition does not have is the maximum of the [guardrails](#guardrails). A file that is not valid appears with its error. With Docker, these are the files in the image, which the workers use too, so a change appears after `bash up.sh`.
- **Create or edit an agent** with a form. It starts from the files that are on GitHub now, checks every field, and shows the change in each file. Then it opens a pull request, and nothing changes before you merge it. See [agent definitions](#agent-definitions).
- **See the results of an agent**, from its card: the runs of each version, with the cost, the failures, the rounds of review, and how many pull requests were merged or closed. Two versions appear side by side, and each average says how many runs it has. The versions worked on different issues, so the numbers do not say which one is better. The `source` finds out how a pull request ended, so it says "not checked yet" until the source runs.
- **Pause all the agents** with the button in every page. During the pause, a bar at the top says since when and by whom, and has the button to go on. See [what a pause does](#pause-all-the-agents).
- **A filter stays in the address**, such as <http://127.0.0.1:4100/?state=failed>, so you can keep it as a bookmark.

### Read the runs from the local API

The pages read everything from an API, and you can read it too:

```bash
curl http://127.0.0.1:4100/api/runs
```

| Address | What it answers |
|---|---|
| `/api/runs` | The runs, with their state, cost and pull request. What needs you comes first. `?state=failed` shows only one state, and `?limit=20` a shorter list |
| `/api/queue` | The tasks that a worker has, that wait and that failed, and how many there are in each state |
| `/api/runs/12-1f3a9c07` | One run and its steps: state, start, end, attempts, tokens, cost and error. Also its pipeline, and each attempt of the run, with its worker and commit |
| `/api/runs/12-1f3a9c07/steps/2` | What the second step of the run received and did: texts, files read and changes. A step that ran again has another number |
| `/api/runs/12-1f3a9c07/messages` | The conversation of the run, 50 messages at a time. `?after=50` shows the ones after message 50, `?before=50` the last ones before it, `?search=login` only the ones with a text, and `?limit=200` up to 200 of them |
| `/api/pause` | Whether all the agents are paused, since when and by whom |
| `/api/plans` | The plans and changes that wait for your answer, and the ones answered in the last 7 days |

- **It only changes four things**, and only for our own page: it saves the answer to a plan or a change, puts a run that stopped in the queue again, pauses all the agents, and opens a pull request that creates or changes an agent. Another website, another port or a program without the headers of a browser gets a refusal. Everything else is read with read-only connections, so the database refuses any change.
- **It listens only on this computer**, and refuses the requests of other websites. There is no login, because a program that runs as you can read `agents/.env` anyway.
- **A step appears again** each time that the run comes back to it. Another attempt after an error is the same one, with a higher number in `attempts`.
- **`trying again`** is a run between two attempts. `reason` has the error of the last one, and `retry` the number and the time of the next one.
- **`stopped`** is a run whose process disappeared. Only Redis knows it, so without `PLATFORM_REDIS_URL` it appears as `running`. A dry run always does, because it takes no lock.
- **Older runs have no steps**, because they are recorded since v0.7.0. The older ones that you started in the terminal are not in the list.

### Look at the failed tasks

After 3 attempts, the agent gives up on a task, so that it does not spend more or delay the others. It comments the reason on the issue. To see all of them, and to try one again:

```bash
platform-agent failed
platform-agent failed --last 10
platform-agent send-back 12-1f3a9c07
```

[The page of the queue and the page of the run](#see-the-runs-in-the-browser) have a button for the same.

`platform-agent failed` shows the run, the issue and the reason of each failed task. Add `--last 10` to show only the newest ten failures, with the newest at the end. `platform-agent send-back` puts a task in the queue again, with 3 new attempts.

- **Correct the cause first.** The same run continues from the step where it stopped, so the same problem would stop it again.
- **The limit of the cost is still the same.** It counts all the attempts, also the ones before you sent the task back. For a run that reached its limit, or whose issue changed, use `run` to start over.
- **A refusal is in the list too**, such as an issue that lost its label. Nothing is commented on the issue. If you approve it again, send it back.
- **Other programs can read the failures** in the topic `agent.tasks.failed` of Kafka. Each message is the original task, and its headers have the reason, the run and the number of attempts. A message that is not a valid task is only there, because it has no run. See [how to read them](../gateway/README.md#kafka-and-redis).

### See what the agents did

Everything that an agent received and answered is recorded in Postgres, also in a dry run or in a run that failed: messages, tool calls and their results, errors, and your answer to a plan.

```bash
platform-agent log 12-1f3a9c07
```

The default prints a headline and the JSON content of each event. For a summary, use `--short` to print one headline per event. In both modes, tool calls and results show the tool name and file path when available. Each answer of the model shows its input and output tokens, and how many came from the cache of the provider, which cost less. The last line has the sum of the run.

```bash
platform-agent log RUN --short
```

Use `--step` to see only one step, including all its rounds. The messages keep their numbers from the full log, and the last line counts only the calls shown. Add `--short` to see only the headlines:

```bash
platform-agent log RUN --step review --short
```

- **Each event is one row** of the table `conversation_events`, with the run, its position in the run, the step, the agent, the repository, the tokens of each kind, the cost and the time. What the gateway did not send is empty. The database refuses to change a row.
- **Keys and tokens are replaced by `[hidden]`** before they are saved: the ones of the run, and any other with a known format, such as `sk-…`, `ghp_…` or a private key. A secret with another format is not recognized, so never put one in an issue or in a file.
- **If an event cannot be saved, the run stops**, so a conversation never has a gap that nobody noticed.
- **To delete the old ones**, run `platform-agent clean`. It deletes the runs without activity in the last 90 days, or in the number of days in `PLATFORM_CONVERSATION_DAYS`. Nothing is deleted by itself, and the checkpoints stay. The pages then say that the conversation was deleted, and still show the steps, the cost and the result.

The conversations have your code and the text of your issues. The checkpoints have them too, and keep the files as they are, without hiding anything. So treat the database as private.

### When something fails

| Failure | What happens |
|---|---|
| Temporary: no connection, too many requests (HTTP 429) or a server error (5xx) | The call is tried again, and then the step, after 5, 15 and 45 seconds |
| Final: a guardrail, a budget that ended, a key or token that was refused | The run stops at once |

When a run stops, the App comments the reason on the issue. The issue is public, so an error of another service appears there without its text, which stays in your terminal. A dry run and a refused issue get no comment. Only this comment and the plan are written to issues, with a token that can do nothing else. The token of the run can only read them. Every message has the same format: a title with the state, the main facts, and what you can do.

### What the agent reads from a review

- **Comments on the code**, until you resolve the conversation. Resolve it when you are happy with the answer, or the agent sees it again in the next run.
- **The text of the review itself**, until the next commit in the pull request.
- **Only what the owner of the repository wrote.** Anyone can comment on a public pull request, so the other comments never reach the model.

The comments in the **Conversation** tab are not read. The text of the pull request links to each comment that the agent received.

## Agent definitions

The command loads [`definitions/coder.yaml`](definitions/coder.yaml) by default. Use `--agent NAME` to select `definitions/NAME.yaml` in the checkout. An unknown name reports the available definitions.

```yaml
name: coder
description: Implements an issue
model: default
prompt: coder.md
tools: [get_repository_tree, get_file_contents]
limits:
  max_model_calls: 10
```

All six fields are required. `name` is shown in the pull request, `description` explains what the agent does, and `model` is an alias in the gateway. `prompt` names a non-empty UTF-8 Markdown file next to the YAML file. `tools` can contain only the read tools shown above. After adding an agent, or changing its name, model or tools, [create or update its key](../gateway/README.md#create-the-virtual-keys-and-test-them). Unknown fields are refused.

You can write these files by hand, or with the form in [the pages](#see-the-runs-in-the-browser). The form uses the same checks, and it also:

- **Never writes to `main`**, or only on this machine. It opens a pull request with the App, so it needs `GITHUB_APP_ID` and `GITHUB_APP_PRIVATE_KEY_PATH`.
- **Does not overwrite a newer version.** If the files changed on GitHub after you opened the form, nothing is written.
- **Refuses a prompt with one of your keys**, because the repository is public.

The `limits` mapping can be empty (`limits: {}`). Each omitted limit keeps its default from [`guardrails.py`](src/platform_agent/guardrails.py). Values are non-negative integers except for `max_cost`, which can also be fractional. No value can exceed the corresponding guardrail default.

| Limit | What it controls |
|---|---|
| `max_attempts` | Attempts to produce a valid answer |
| `max_model_calls` | Model calls across all attempts |
| `max_tool_calls` | Tool calls across all attempts |
| `max_cost` | Reported cost in US dollars at which no new model call is made |
| `max_output_tokens` | Output tokens per model call |
| `max_changes` | Files in the proposed change |
| `max_file_bytes` | Bytes per file read or written |
| `max_total_bytes` | Total bytes in the proposed change |
| `max_read_bytes` | Total bytes of distinct files read in a run |

### Documentation writer

[`docs-writer`](definitions/docs-writer.yaml) uses `get_repository_tree` to find documents and check relative link targets, and `get_file_contents` to read files. It runs with lower limits than `coder`. Its [prompt](definitions/docs-writer.md) limits proposals to Markdown documentation. That scope is a prompt instruction, not a path guardrail, so check the changed files before merging.

To run it on a documentation issue, replace `N` with the issue number:

```bash
platform-agent run --issue N --agent docs-writer
```

### Reviewer

[`reviewer`](definitions/reviewer.yaml) uses only read tools and runs with lower limits than `coder`. Its [prompt](definitions/reviewer.md) checks proposed changes against the issue's acceptance criteria and the root README conventions. It returns an approval decision and a list of problems with a file and reason for each.

Every run uses it, whichever agent writes the change. See [the review by another agent](#the-review-by-another-agent).

### Pipelines

A pipeline is the list of steps of a run, in the order in which they happen. Each one is a file in [`pipelines`](pipelines):

| Pipeline | Steps |
|---|---|
| [`simple`](pipelines/simple.yaml) | One agent writes the change and another one reviews it. This is the default |
| [`with-plan`](pipelines/with-plan.yaml) | The same, after a person [approves a plan](#approve-a-plan-first) |
| [`with-approval`](pipelines/with-approval.yaml) | The same as `simple`, and then a person [approves the change](#approve-the-change-before-the-pull-request) |
| [`with-team`](pipelines/with-team.yaml) | A [supervisor](#a-team-with-a-supervisor) divides the work between the coder and the writer of the documentation, and another agent reviews it |
| [`with-hierarchy`](pipelines/with-hierarchy.yaml) | The same, with a [second supervisor](#a-team-inside-another-one) in the team, for the code and its tests |

To make another one, write a file with these fields. All of them are required:

```yaml
# pipelines/with-docs.yaml
name: with-docs
description: The coder writes the change, and another agent updates the documentation
steps:
  - name: code
    type: agent
    agent: coder
    writes: change
  - name: document
    type: agent
    agent: docs-writer
    writes: change
  - name: review
    type: review
    agent: reviewer
    back_to: code
    max_rounds: 2
    after_last: continue
```

| Type | What it does | Its fields |
|---|---|---|
| `agent` | An agent works | `agent`: a file in [`definitions`](#agent-definitions). `writes`: `plan` or `change` |
| `supervisor` | An agent chooses who works, from its [team](#a-team-with-a-supervisor) | `agent`, `writes: change`, `team`: a list of agents, and `max_calls` |
| `approval` | A person approves the last plan or change before it | `back_to` and `max_rounds`. After the last rejection, the run always ends |
| `review` | An agent looks for problems in the change | `agent`, `back_to`, `max_rounds` and `after_last` |
| `rule` | Our code checks the change, without a model | `rule`, `value`, `back_to`, `max_rounds` and `after_last` |

The last three are gates. `back_to` is the earlier step where the work starts again when it is not accepted, and all the steps after that one run again too. `max_rounds` is how many times the gate can look at the work, in the whole run. After the last one, `after_last` says what happens:

- **`continue`**: the run goes on, and the pull request shows the problems that are left.
- **`stop`**: the run ends without a pull request, and the reason is on the issue and in the page of the run.

A rule is one of these, with the maximum in `value`:

| Rule | What it counts |
|---|---|
| `max_files` | The changed files |
| `max_lines` | The added and removed lines |

For example, a small change that never goes to the reviewer when it is too big:

```yaml
  - name: small
    type: rule
    rule: max_files
    value: 5
    back_to: code
    max_rounds: 2
    after_last: stop
```

Look at the result before you use it, and then try it without writing to GitHub:

```bash
platform-agent graph --pipeline with-docs
platform-agent run --issue 12 --pipeline with-docs --dry-run
```

- **The file cannot remove a guardrail.** The steps `read`, `ask`, `check`, `publish` and `stop` are ours: the code adds them, with a `check` after each agent that changes files, also in a team. A file that names one is refused.
- **A mistake stops the run before it pays for anything**, and the message says which step and which field. The tests check all the files in this folder.
- **It always ends.** `max_rounds` is up to 3 in a review or a rule and 10 in an approval, `max_calls` is up to 8, and a pipeline has up to 10 steps. The [limits of the run](#guardrails) are for all its agents together.
- **A run keeps the pipeline that it started with**, also when the file changes while it waits for you.
- **The order is free, with two exceptions.** At least one review comes after the last step that changes files. And a plan can only be the first step, with its approval right after it.
- **An agent can disagree with a review** that has `after_last: continue`: when its correction changes nothing, the run goes on. The other gates look at the work again, so nobody goes around a person or a `stop`.
- **When another gate sends the work back**, a gate that used all its rounds still looks at the new change, but no longer sends it back.
- **The workers use the files of their image**, so a change needs `bash up.sh`.

### A team with a supervisor

A supervisor helps when the parts of an issue need different agents. For a small issue, `simple` is cheaper, because nobody is paid to choose. With [`with-team`](pipelines/with-team.yaml):

```bash
platform-agent run --issue 12 --pipeline with-team --dry-run
```

The supervisor answers with the name of one agent of its team, a task and the reason, or says that the work is ready. Our code runs that agent, applies the guardrails to its change, and shows the result to the supervisor.

- **It needs its own key.** Run [`create_key.py`](../gateway/README.md#create-the-virtual-keys-and-test-them) once to create the ones of `lead`, `code-lead` and `test-writer`.
- **It can only call its team**, and our code checks the name. It writes nothing, and it cannot skip a gate that comes after it.
- **It sees the result of each agent**: what it said and the files that it changed, and never its conversation.
- **It always ends.** `max_calls` is for each time that the work comes to the team, so it starts to count again when a gate sends the work back. After the last call the supervisor is not asked again. The limits of the run are for all of them together.
- **An agent that does not finish is a result too**, and the supervisor can give a smaller task or choose another one. If the supervisor itself does not finish, the run goes on with the change that already passed the guardrails.
- **Without any change, the run ends** in the step `stop`, with the reason.
- **A run that stopped goes on from the agent that had not ended.** The others are not paid again.
- **Each choice is recorded**, with its reason, in the page of the run, in its conversation and in the pull request. The cost of the supervisor and the one of each agent are apart.

#### A team inside another one

A member of a team can be another supervisor. In the file, it has its own `team` and `max_calls` instead of only a name:

```yaml
    team:
      - agent: code-lead
        team: [coder, test-writer]
        max_calls: 3
      - docs-writer
    max_calls: 3
```

- **The supervisor above sees only one result**, with what the whole inner team said and changed. The inner one receives its task, and divides only that part.
- **There are at most two levels**, and an agent cannot be in its own team. A file that does it is refused.
- **Each level counts its own calls.** The limits of the run are for all of them together.
- **It costs more**, because two supervisors are paid to choose. Use it when one supervisor would need a large team. The page of the run draws one box inside the other, with the cost of each.

### Options of the flow

[`flow.yaml`](flow.yaml) chooses the pipeline and how the agents are called. Without the file, or without an option in it, the default is used:

| Option | Default | What it does |
|---|---|---|
| `pipeline` | `simple` | The steps of every run, also in the workers: a file in [`pipelines`](#pipelines) |
| `harness.call_retries` | `3` | How many times a call that failed is tried again, to the model or to a tool, from 0 to 3 |
| `harness.rejection` | `Rejected: {problem}. …` | What the agent receives when its answer does not pass the checks. It must have `{problem}` once |

- **For only one run**, use `--pipeline NAME` or `--agent NAME`. `--plan` is the same as `--pipeline with-plan`, and `--no-plan` as `--pipeline simple`.
- **The agents, the plan and the number of reviews moved** to the pipelines. An older file with `coder`, `reviewer`, `planner`, `plan_first` or `max_reviews` is refused, and the message says where each one is now.
- **No option turns off a check**, the review or the publishing step, or goes over a maximum of [`guardrails.py`](src/platform_agent/guardrails.py). An unknown option, or an agent that does not exist, stops the run before it pays for anything.
- **The attempts to give a valid answer** are not here, because each agent has its own: `max_attempts` in its [limits](#agent-definitions).
- **A run keeps the options that it started with**, also if you change the file and then use `continue`.
- **The workers use the file of their image**, so a change needs `bash up.sh`.

### Versions

A definition changes by pull request, so git has its history. Each version also has an identifier, calculated from all its fields and the text of its prompt, and each call to the model records it:

```bash
platform-agent versions                 # of the definitions and pipelines in this checkout
platform-agent versions 12-1f3a9c07     # that a run used
platform-agent versions 4be1c07d92aa    # all that a version says
```

- **A pipeline has one too**, calculated from all its fields. The pull request, the page of the run and `platform-agent versions RUN` show it. Its content is kept in the table `pipeline_versions`. A run from before the pipelines says `unknown`.
- **The pull request shows the one of each agent**, so you can tell which prompt wrote a change.
- **The content of each version is kept** in the table `agent_versions`, also after the files change. The workers use the files of their image, so a change in a definition needs a new build.
- **A run can have two versions of an agent**, when it continues after a change. Both are recorded, with their calls and cost.
- **`unknown`** in the place of a version is a call from before the versions were recorded.
- **The whole configuration of a run** has an identifier too, in the last line of `platform-agent versions RUN`. It covers the [options of the flow](#options-of-the-flow), the pipeline, the version of each agent, the maximums and the version of the platform. Two runs with the same one used the same configuration. `platform-agent versions` with that identifier shows it. It does not say which model is behind an alias such as `default`: the lines above it do. A run that continued after a change has more than one.

### Supervisor of a team

[`lead`](definitions/lead.yaml) chooses which agent of a team works next, in the pipelines with a step of the type [`supervisor`](#pipelines). It has only read tools and low limits. It receives the issue, the description of each agent of its team, and the result of each call. Its [prompt](definitions/lead.md) asks for as few calls as possible.

[`code-lead`](definitions/code-lead.yaml) does the same for a team inside another one. It uses the same prompt, so a change there is for both. [`test-writer`](definitions/test-writer.yaml) writes only tests.

## Guardrails

The rules are plain code in [`guardrails.py`](src/platform_agent/guardrails.py) that checks everything the model answers. The model gets up to 3 attempts to give a valid answer, and then the run stops. After the agent finishes, a separate step checks the final change again, so an agent cannot skip the rules.

| Rule | Limit |
|---|---|
| Blocked paths | `.git`, `.github/`, `.env*`, `gateway/`, the guardrails and their tests, and the App's authentication |
| Tools of the model | List and read files. Nothing that writes |
| Changed files | 10 |
| Size | 60 KB per file and 150 KB per run to write, 300 KB per run to read |
| Calls | 20 to the model, with up to 32,000 output tokens each, and 40 to tools |
| Cost | No new call to the model after US$ 1.00 each time an agent works |
| Whole run | US$ 2.00, 60 calls to the model and 30 minutes of work, with all the attempts, also after `continue` |
| Pull request text | No mentions of users, and no closing of other issues |
| Content | Text only, without control characters that could hide a change |

**The 30 minutes are of work.** They count only while a step runs, so waiting for your approval, for a worker or for the next attempt is free. The time is checked before each step and before each call to the model. A call that already started is not interrupted, so a run can pass the limit by about 5 minutes. After the limit nothing is published, even if the change is ready. After half of the time, problems found by the reviewer go to the pull request instead of to a new correction. A run that reached a limit cannot continue: use `run` to start over.

**The gateway has its own limits, outside this code.** Each agent uses a [virtual key](../gateway/README.md#create-the-virtual-keys-and-test-them) that reaches only its model and its tools, and a token of GitHub that can only read files. Publishing uses another key, which no agent has. Without its key, a run stops before the first call to a model.

The loop comes from LangChain, called only by [`runtime.py`](src/platform_agent/runtime.py). See [ADR 0003](../docs/adr/0003-agent-loop-and-definitions.md). LangSmith, which comes with it, is always turned off, because it would send code and prompts to another service.

The agent can change the rest of its own code, including the code that calls the guardrails. That is on purpose, because the platform builds itself, and it is why every pull request needs the review of a person.

## Request events and sources

[`platform_agent.events`](src/platform_agent/events.py) defines the common request format from [ADR 0005](../docs/adr/0005-events-with-kafka-redis-and-postgres.md). Version 1 has seven required fields:

| Field | Meaning |
|---|---|
| `version` | The integer `1` |
| `source` | A stable name for the source, such as `github` |
| `request_id` | The stable identifier of one request |
| `task_key` | The stable identifier of the work item, shared by all requests on that item |
| `author` | The source's identifier for the person who made the request |
| `text` | The text of the request |
| `agent` | The name of the agent to run, such as `coder` |

All fields except `version` are strings. `RequestEvent.to_json()` returns JSON text, and `RequestEvent.from_json()` accepts JSON text or bytes. Unsupported versions and missing fields raise a validation error that names the problem.

A `Source` adapter implements `read_requests()` to yield new requests that pass the source's authorization rules. A reread may yield the same request again. `reply(event, text)` sends text back to the original issue, thread, or other location. The adapter must be able to route a reply from the event even after it has been serialized and read back.

- Use `make_request_id(source, scope, native_request_id)` with an immutable native ID that identifies one request within the scope. For example, use a repository's stable ID as the scope and a comment's native ID as the request ID. If native IDs overlap across request types, include the type in the native ID. Do not derive request IDs from mutable text or the time of the read.
- Use `make_task_key(source, scope, native_task_id)` with a stable scope and the work item's native ID. For example, use the same repository ID and issue number for the original request and every follow-up on that issue. Do not use the comment ID as the task ID.

The helpers keep identifier components separate even when they contain punctuation. Adapters must choose stable scopes, such as a repository or workspace ID, that distinguish places where native IDs can repeat. The module does not connect to any source or queue.

A source outside GitHub copies the request to an issue first, as [`jira_source.py`](src/platform_agent/jira_source.py) does, and uses the task key of the issue. So the workers do not change.

## Develop

| Command, from `agents/` | What it does |
|---|---|
| `pytest` | Runs the tests, without network access. The ones that need Postgres, Redis or Kafka are skipped, and run in the CI |
| `ruff check .. && ruff format ..` | Checks and formats all the Python code |
