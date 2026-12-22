# 0002: Give the agent its own identity with a GitHub App

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Until v0.1.0 the gateway held a personal token, so everything it did on GitHub appeared under the owner's name. That hides who wrote the code, and it blocks review: GitHub does not let anyone approve their own pull request, so every merge needed the admin bypass.

## Decision

The agent acts as a **GitHub App** installed on this repository only.

- The App can write contents and pull requests and read issues. It has no access to workflows, so it cannot change CI.
- The agent exchanges the App's private key for an installation token, limited to this repository and to those permissions. The token expires in one hour.
- The agent sends the token with each request in the `x-mcp-github-authorization` header, and the gateway passes it on to GitHub.
- The gateway holds **no GitHub credential**. If the header is missing, the call fails instead of falling back to a person's identity.

### Alternatives considered

| Alternative | Why not |
|---|---|
| Keep the personal token | Commits and pull requests appear under the owner's name |
| A separate user account | One more account to maintain, with a long-lived token |
| Let the gateway create the tokens | LiteLLM would need custom code, and the key would sit beside every other credential |

## Risks

- **The agent process can read the App's private key.** With it, the agent could call GitHub directly and skip the gateway's tool list. What protects `main` is therefore not the gateway but the App's permissions and the ruleset: the App is not an admin, cannot bypass the rules, and cannot approve its own pull requests.
- **The App could merge a pull request that a person has already approved**, because merging needs only write access to contents. The gateway offers no tool for it.
- **Remote MCP support.** GitHub [documents](https://github.com/github/github-mcp-server/blob/main/docs/policies-and-governance.md) installation tokens for its remote server, and they worked in our test on 2026-12-22, but [reports have been mixed](https://github.com/github/github-mcp-server/issues/696). If that changes, the alternative is to run the official MCP server as a container beside the gateway. Only the URL in `gateway/config.yaml` changes.

## Consequences

- People can approve the agent's pull requests, so the bypass is no longer needed for them.
- Whoever runs the agent needs the private key, kept outside the repository. If it leaks, delete it in the App's settings.
- The personal token used in v0.1.0 is no longer needed and should be revoked.
