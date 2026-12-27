# 0005: Start the agents with events, using Kafka, Redis and Postgres

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

Today a person types a command to start each run, and stays at the terminal. v0.5.0 needs more than that:

- An issue that the owner approves starts the agent by itself.
- Several issues are worked on at the same time.
- A process that stops in the middle does not lose or repeat work.
- Another source of requests, such as Notion or Slack, can come later without a change in the workers.

A run takes minutes, costs money and writes to GitHub. So the hard part is not the volume, which is a few tasks a day. It is to never do the same task twice at the same time, and to never lose one.

## Decision

```mermaid
flowchart LR
    source[Source adapter] -->|1. records the request| postgres[(Postgres)]
    source -->|2. publishes it| tasks[[agent.tasks]]
    tasks -->|3. delivers| worker[Worker]
    worker -->|4. locks the issue| redis[(Redis)]
    worker -->|5. starts a new attempt| postgres
    worker -->|6. runs the graph| graph_[LangGraph]
    worker -->|7. records the end| postgres
    worker -.->|after 3 attempts| failed[[agent.tasks.failed]]
```

Each service has one job:

| Service | What it holds | What it does not do |
|---|---|---|
| Kafka | The tasks that wait for a worker | It does not say if a task is finished |
| Redis | Who is working on each issue now | It keeps nothing that we cannot lose |
| Postgres | Each request, its state and its attempts, with the checkpoints and the conversations | It does not deliver tasks |

**When they disagree, Postgres is right.** The other two can be deleted, and the platform recovers from Postgres.

### The request

A source adapter turns what a person asked for into an event. The adapter applies the authorization rules of the source before it publishes, and the graph checks them again.

- The **request id** identifies one request. The adapter derives it from what it saw in the source, so reading the source twice gives the same id.
- The **task key** identifies the work, such as one issue. All the requests of an issue have the same one. It is the key of the message in Kafka and of the lock in Redis.

Two writes cannot be done at once in Postgres and in Kafka. So the adapter first records the request as `waiting`, then publishes it, and only then marks it as published. If it stops in between, it publishes again when it starts, and the worker ignores the copy.

A source outside GitHub, such as Jira, first copies the request to an issue on GitHub, and the task key is the one of that issue. So the workers, the lock and the pull request are the same for every source. The graph accepts an issue of our own App, because only a source can open one.

### The worker

1. Take a message, and stop taking others from the same partition. Keep calling Kafka during the run, so that it knows the worker is alive.
2. Lock the task key in Redis for 60 seconds, and renew the lock every 20 seconds. If another worker has it, wait. This happens after a crash, because Kafka can deliver the task again before the old lock ends, and it does not count as an attempt.
3. Read the request in Postgres. If it is finished, confirm the message and do nothing else.
4. Start a new attempt: add 1 to its number in Postgres. A worker with an older number is no longer valid.
5. Run the graph, or continue it from its checkpoint.
6. Before each write to GitHub, check that the lock is still ours and that the attempt is still the current one. If not, stop without writing.
7. Record the end in Postgres, and only then confirm the message.

A run that waits for a person is recorded as `waiting for a person`, and its message is confirmed. It would be wrong to keep a worker busy for days. The answer of the person is a new request, which continues the same run.

### What is guaranteed

- **Delivery:** at least once. A task can be delivered twice, so the worker has to notice it. Nobody can promise exactly once here, because GitHub is not part of a transaction with Kafka.
- **Order:** the requests of one issue are delivered in order, because they have the same key. There is no order between issues.
- **Attempts:** the calls and the steps already try again after a temporary failure ([#37](https://github.com/felipebill/platform.ai/issues/37)). If the run still stops, the worker tries the task again after a pause, for at most 3 attempts, without confirming the message. This keeps the order. A worker that disappears also uses an attempt.
- **Spending:** all the attempts of a request are the same run, so they share its limit of US$ 2.00.
- **Failed tasks:** after the last attempt, or at once for a message that cannot be read, the task goes to `agent.tasks.failed` with the reason. A person can send it back, which gives it 3 new attempts in the same run, with the same limit. A refusal by our guardrails is not published there. Postgres has the list of what failed, and the topic is a copy for other programs. If Kafka is down at that moment, the copy is missing.

### What we tested

We ran Kafka 4.4.0, Redis 8.8.6 and the Python client `confluent-kafka` 2.16.2, with small workers and fake tasks:

| What we did | What happened | What it means |
|---|---|---|
| Worked for 20 seconds with a limit of 10 seconds between calls to Kafka, pausing the partition and still calling | The worker kept its task and confirmed it | Long runs work, whatever they take |
| Added a second worker during a task | Kafka gave the same task to the new worker. **Both did it, and Kafka accepted both confirmations** | Kafka alone does not avoid double work. The lock is needed even when nothing fails |
| Killed a worker | Another one received its task after 47 seconds | Recovery takes about a minute |
| Put two tasks in one partition | The second one waited, with another worker free | One worker has to run more than one task, from different partitions |
| Stopped Redis by force while a lock was held | The lock was gone, and another worker could take it | The number of the attempt in Postgres is needed too |

### The settings

- **Kafka** 4.4 with one node, in KRaft mode. The topic `agent.tasks` has 6 partitions (60 since [#48](https://github.com/felipebill/platform.ai/issues/48), where two issues in the same partition waited for each other), and `agent.tasks.failed` has 1. The messages have no secrets, but they have the text of the issue.
- **Consumer group** with the new protocol of Kafka, and confirmation by hand. When a request is read for the first time, the oldest messages come first, so nothing published before the first worker is lost.
- **Redis** 8.8 with one node. A lock has a random value, and only the worker that knows it can renew or remove it.
- **Workers** run up to 2 tasks each, from different partitions.
- Everything is reachable only from this machine, and in a profile of Docker Compose, so that `platform-agent run` works without these services.

## When a service stops

| Service | What happens now | When it returns |
|---|---|---|
| Source adapter | New requests are not seen. The tasks in the queue go on | It reads the source again, and the ids avoid duplicates |
| Kafka | No new task starts. The current runs finish and are recorded in Postgres | The adapter publishes what is still waiting. A task that finished without its confirmation is delivered again, and ignored |
| Redis | No new task starts. A current run stops before its next write to GitHub, because it cannot renew the lock | The worker tries the task again, and it continues from its checkpoint |
| Postgres | Everything stops, because no step can be saved. The gateway also needs it | The runs continue from the last checkpoint |
| LiteLLM, OpenAI or GitHub | The calls are tried again, then the step, then the task, up to 3 attempts | A task that already failed has to be sent back by a person |
| A worker | Its lock ends after 60 seconds, and Kafka gives its tasks to another one | It joins the group and takes new tasks |
| The computer | Everything stops | All of the above, from Postgres |

If the data of Kafka is lost, the adapter publishes again every request that is not finished in Postgres. If the data of Postgres is lost, the history is lost, and that is the one that needs a backup.

## Alternatives considered

| Alternative | Why not now |
|---|---|
| **A queue in Postgres**, with `SELECT … FOR UPDATE SKIP LOCKED` | **It is enough for this volume, and it would need no other service.** Kafka is more than a few tasks a day need. We use it because this project is also a place to learn and show how such a platform is built, and because more than one program will read the same events later. The interface of the queue is small, so changing it stays possible |
| Locks in Postgres | Also enough. Redis is here for the same reason, and its locks end by themselves when a worker disappears |
| [Share groups](https://kafka.apache.org/blog/2026/02/17/apache-kafka-4.2.0-release-announcement/) of Kafka, made for queues | The best fit in theory. In our test, two workers shared one partition, a task of a killed worker was delivered again in less than a second, and Kafka counts the attempts. But the Python client says that its support is a preview and "not recommended for production use", and it cannot renew the time of a long task |
| Redis Streams as the queue | One service less. Then Redis would hold something that we cannot lose, and it would need its own persistence and care |
| Temporal | Discussed in [ADR 0004](0004-orchestration-with-langgraph.md). It would replace the queue, the locks and the checkpoints with one more server |
| GitHub webhooks | Faster than asking GitHub again and again, but they need a public address. The adapter can change later without a change in the workers |
| GitHub Actions | It would start runs without a queue of our own, but the gateway and its keys are on a local machine, and it only works for GitHub |

## Risks

- **A small window of double writes.** A worker can lose its lock between the check and the write, because GitHub does not know our attempts. The branch, the commit and the pull request are written only if they are missing ([#38](https://github.com/felipebill/platform.ai/issues/38)), so the result is still one pull request.
- **Three more kinds of processes to run and watch.** `platform-agent status` ([#50](https://github.com/felipebill/platform.ai/issues/50)) has to show the state without opening three services.
- **More runs without a person looking.** The limit of US$ 2.00 is for one run, and nothing limits the number of runs. The budget of the virtual key is what bounds the total.
- **One node of each service.** A failure of the disk stops everything. That is fine for one machine, and not for production.
- **An issue can change while it waits.** The graph reads it again when it starts, and checks the approval again before it writes.

## When to revisit

- Share groups leave the preview in the Python client and can renew a task: they would remove the partitions, the pause and the count of attempts from our code.
- Kafka or Redis cost more attention than they teach: the queue and the locks go to Postgres.
- Workers on more than one machine: more than one node of each service, and backups.
- A public address: webhooks instead of asking GitHub.

## Consequences

- The order of the work is [#44](https://github.com/felipebill/platform.ai/issues/44) to [#52](https://github.com/felipebill/platform.ai/issues/52). The table of requests in Postgres comes with the adapter ([#46](https://github.com/felipebill/platform.ai/issues/46)), and the attempts with the lock ([#47](https://github.com/felipebill/platform.ai/issues/47)).
- `platform-agent run` keeps working without the queue. It also has to take the lock when Redis is there, so that a person and a worker do not work on the same issue.
- The tests of the workers need the real services, because what we found in our tests does not appear with fakes.
