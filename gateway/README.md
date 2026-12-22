# Gateway

The LiteLLM gateway, the single entry point to models and tools, with a Postgres database for keys and spend. See [ADR 0001](../docs/adr/0001-llm-gateway-with-litellm.md) for why it exists.

## Start from scratch

You need Docker with Compose. Run the commands in this folder; on Windows, use Git Bash.

1. Create the `.env` file:

   ```bash
   cp .env.example .env
   ```

2. Fill in these variables. `OPENAI_API_KEY` and `GITHUB_MCP_TOKEN` can stay empty for now.

   | Variable | Value |
   |---|---|
   | `LITELLM_MASTER_KEY` | `sk-` followed by the output of `openssl rand -hex 24` |
   | `LITELLM_SALT_KEY` | `sk-` followed by the output of another `openssl rand -hex 24` |
   | `POSTGRES_USER` | `litellm` |
   | `POSTGRES_PASSWORD` | The output of `openssl rand -hex 24` |
   | `POSTGRES_DB` | `litellm` |

3. Start the services and wait until they are healthy. The first run downloads a few gigabytes.

   ```bash
   docker compose up -d --wait
   ```

4. Check the gateway. The answer should include `"db":"connected"`.

   ```bash
   curl http://127.0.0.1:4000/health/readiness
   ```

The admin UI is at <http://127.0.0.1:4000/ui>, with user `admin` and the master key as the password. The gateway is published on `127.0.0.1` only, so other machines cannot reach it.

## Everyday commands

| Command | What it does |
|---|---|
| `docker compose ps` | Shows the state of the services |
| `docker compose logs -f litellm` | Follows the gateway logs |
| `docker compose down` | Stops everything and keeps the data |
| `docker compose down --volumes` | Stops everything and **deletes the database** |

## Upgrading LiteLLM

LiteLLM releases were compromised twice in 2026, so an upgrade is always a deliberate change:

1. Check the [security advisories](https://github.com/BerriAI/litellm/security/advisories) and the [LiteLLM blog](https://docs.litellm.ai/blog). Never use 1.82.7, 1.82.8 or 1.107.0, nor a moving tag such as `latest`.
2. Get the digest of the new version:

   ```bash
   docker buildx imagetools inspect ghcr.io/berriai/litellm:vX.Y.Z
   ```

3. Change both the tag and the digest in `docker-compose.yml`. CI verifies the signature with cosign, following the [official instructions](https://docs.litellm.ai/docs/proxy/docker_image_security), and fails if it does not match.

Stay at 1.114.1 or later: [five flaws disclosed in December 2026](https://www.ox.security/blog/litellm-proxy-vulnerabilities-admin-takeover-key-theft/) affect 1.114.0 and many earlier versions, and the worst ones expose provider keys or admin access.
