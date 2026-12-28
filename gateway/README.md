# Gateway

The LiteLLM gateway, the single entry point to models and tools, with a Postgres database for keys and spend. See [ADR 0001](../docs/adr/0001-llm-gateway-with-litellm.md) for why it exists.

## Start from scratch

You need Docker with Compose. Run the commands in this folder; on Windows, use Git Bash.

1. Create the `.env` file and fill in the blank secrets with random values:

   ```bash
   [ -f .env ] || cp .env.example .env
   sed -i -e 's/\r$//' \
     -e "s/^LITELLM_MASTER_KEY=$/&sk-$(openssl rand -hex 24)/" \
     -e "s/^LITELLM_SALT_KEY=$/&sk-$(openssl rand -hex 24)/" \
     -e "s/^POSTGRES_PASSWORD=$/&$(openssl rand -hex 24)/" \
     -e 's/^POSTGRES_USER=$/&litellm/' \
     -e 's/^POSTGRES_DB=$/&litellm/' .env
   ```

   Running it again is safe: it never changes a value that is already set.

2. Open `.env` and set `OPENAI_API_KEY` to a key from the [OpenAI dashboard](https://platform.openai.com/api-keys), from a project with a spending limit.

3. Start the services and wait until they are healthy. The first run downloads a few gigabytes.

   ```bash
   docker compose up -d --wait
   ```

4. Check the gateway. The answer should include `"db":"connected"`.

   ```bash
   curl http://127.0.0.1:4000/health/readiness
   ```

The admin UI is at <http://127.0.0.1:4000/ui>, with user `admin` and the master key as the password. The gateway is published on `127.0.0.1` only, so other machines cannot reach it.

## Create the virtual keys and test them

Clients never use the OpenAI key. Each agent has a virtual key of its own, and our code has another one. The gateway refuses everything else, even if our code has a mistake:

| Key | Setting in `agents/.env` | Models | GitHub tools |
|---|---|---|---|
| `agent-coder`, and one for each other agent | `LITELLM_KEY_CODER`, … | The one in its definition | The ones in its definition, which only read |
| `platform` | `LITELLM_KEY_PLATFORM` | None | All, to read and publish |

1. Copy `../agents/.env.example` to `../agents/.env`, and [install the package of the agents](../agents/README.md#set-up), because the script reads their definitions.

2. Create the keys. They go directly to `../agents/.env` and are not shown:

   ```bash
   python scripts/create_key.py
   ```

3. Run the smoke test. It makes one real call to OpenAI, which costs a fraction of a cent:

   ```bash
   python scripts/smoke_test.py
   ```

It checks that the model answers, that the spend is recorded on the key, and that an invalid key and a model outside the key's list are refused.

**Run `create_key.py` again after a change in the definitions.** It creates the keys that are missing, updates the permissions of the others, and shows what each one spent. The admin UI shows the spend too, in **Virtual Keys**.

- **The budget** is US$ 3 for each key, never reset. To change it: `--only coder --budget 10`.
- **The limit of requests** is 120 per minute for each key, to the model and to the tools. Above it, the agents wait and try again.
- **A key that was lost or shown to somebody** is changed with `--only coder --replace`, which revokes the old one.

### Change from the single key

In v0.5.0 and before, one key called `agent` did everything. To change:

1. Run `python scripts/create_key.py`.
2. In `../agents`, run `docker compose up -d --build`, so that the workers use the new keys.
3. Check them with `python scripts/mcp_test.py`.
4. Delete the old key with `python scripts/create_key.py --revoke agent`, and the line `LITELLM_API_KEY` from `../agents/.env`.

To change the model behind `default`, edit `config.yaml` and run `docker compose up -d --wait --force-recreate litellm`.

## Create the database of the agents

The agents save each step of a run, to continue it after a failure. They use the same Postgres, with a database and a user of their own. That user cannot read the data of LiteLLM.

1. Apply the current settings. Postgres is published on `127.0.0.1:5433`, so other machines cannot reach it:

   ```bash
   docker compose up -d --wait
   ```

2. Create the database. The password is shown only once. Running the script again keeps it, and `--new-password` replaces it:

   ```bash
   python scripts/create_database.py
   ```

3. Paste the line in `../agents/.env`.

The opposite is not true: the user of LiteLLM is the administrator of this Postgres, so it can read both databases.

## GitHub tools

The gateway connects to GitHub's [remote MCP server](https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md) and holds no GitHub credential. Clients reach it at `http://127.0.0.1:4000/github/mcp` with two headers: a virtual key, and a short-lived token of the agent's GitHub App. See [ADR 0002](../docs/adr/0002-agent-identity-with-a-github-app.md) for why.

| Tool | Use |
|---|---|
| `issue_read` | Read an issue |
| `list_issues` | Find the approved issues |
| `get_file_contents` | Read files and folders |
| `get_repository_tree` | List all the files |
| `list_pull_requests` | Find open pull requests |
| `pull_request_read` | Read the review of a pull request |
| `create_branch` | Create a branch |
| `push_files` | Commit files to a branch |
| `create_pull_request` | Open a pull request |
| `update_pull_request` | Update the text of a pull request |
| `issue_write` | Label a pull request, or copy a ticket of Jira to an issue. The token of a run cannot write to issues |
| `add_issue_comment` | Show a plan on the issue, or explain why a run failed, with a token that can only write to issues |

There is no tool to merge, and the ruleset on `main` refuses direct commits, so a person always has the last word.

First [set up the GitHub App and the Python environment](../agents/README.md). Then test the connection. The command writes nothing to GitHub:

```bash
python scripts/mcp_test.py
```

It checks that the key of the platform is offered only these tools, that the key of each agent has only the ones of its definition and cannot write, that an issue can be read, and that other tools, invalid tokens and keys without permission are refused.

To test the whole write path, open a test pull request:

```bash
python scripts/pr_test.py
```

It creates the branch `test/gateway-pr`, commits one file and opens a pull request, and checks that its author is the App. Running it again reuses what already exists. Close the pull request without merging and delete the branch when you are done.

## Kafka and Redis

v0.5.0 starts the agents with events, and needs two more services. [ADR 0005](../docs/adr/0005-events-with-kafka-redis-and-postgres.md) says why. The [lock of the agents](../agents/README.md#keep-two-runs-away-from-the-same-issue) uses Redis, and the [queue of approved issues](../agents/README.md#put-the-approved-issues-in-the-queue) uses Kafka. The gateway and `platform-agent run` work without them.

They are in a profile of Compose, so they start only when you ask. You need Docker Compose 2.30 or later, and about 400 MB of memory:

```bash
docker compose --profile events up -d --wait
```

| Service | On this machine | In other containers | What it keeps |
|---|---|---|---|
| Kafka | `localhost:9092` | `kafka:19092` | Tasks for 30 days, in a volume |
| Redis | `localhost:6380` | `redis:6379` | Locks, in memory only |

Both are published on `127.0.0.1` only and have no password, so any program on this machine can use them.

The first start creates two topics: `agent.tasks`, with the tasks that wait, and `agent.tasks.failed`. `agent.tasks` has 60 partitions, because tasks in the same partition wait for each other. Check them with:

```bash
docker compose exec kafka ./kafka-topics.sh --bootstrap-server localhost:9092 --describe
```

`agent.tasks.failed` has the tasks that the agents [gave up on](../agents/README.md#look-at-the-failed-tasks). To read them with their reasons:

```bash
docker compose exec kafka ./kafka-console-consumer.sh --bootstrap-server localhost:9092 \
  --topic agent.tasks.failed --from-beginning --timeout-ms 10000 --formatter-property print.headers=true
```

It ends with a `TimeoutException` when there is nothing more to read.

## Everyday commands

These commands ignore Kafka and Redis, unless you write `--profile events` after `docker compose`.

| Command | What it does |
|---|---|
| `docker compose ps` | Shows the state of the services |
| `docker compose logs -f litellm` | Follows the gateway logs |
| `docker compose down` | Stops everything and keeps the data |
| `docker compose down --volumes` | Stops everything and **deletes the databases**, with the keys and the saved runs. With the profile, it also deletes the tasks in Kafka |

## Upgrading LiteLLM

LiteLLM releases were compromised twice in 2026, so an upgrade is always a deliberate change:

1. Check the [security advisories](https://github.com/BerriAI/litellm/security/advisories) and the [LiteLLM blog](https://docs.litellm.ai/blog). Never use 1.82.7, 1.82.8 or 1.107.0, nor a moving tag such as `latest`.
2. Get the digest of the new version:

   ```bash
   docker buildx imagetools inspect ghcr.io/berriai/litellm:vX.Y.Z
   ```

3. Change both the tag and the digest in `docker-compose.yml`. CI verifies the signature with cosign, following the [official instructions](https://docs.litellm.ai/docs/proxy/docker_image_security), and fails if it does not match.

Stay at 1.114.1 or later: [five flaws disclosed in December 2026](https://www.ox.security/blog/litellm-proxy-vulnerabilities-admin-takeover-key-theft/) affect 1.114.0 and many earlier versions, and the worst ones expose provider keys or admin access.
