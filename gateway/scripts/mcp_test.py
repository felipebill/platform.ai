"""Check the GitHub tools through the gateway. Nothing is written to GitHub.

The master key is only used to create, and then delete, a key without permission.
"""

import argparse

from _gateway import DEFAULT_BASE_URL, ROOT, call, load_env, require
from platform_agent.definitions import load_agent
from platform_agent.errors import AgentError
from platform_agent.github_app import installation_token
from platform_agent.keys import find_key
from platform_agent.mcp import McpClient, McpError

AGENT_ENV = ROOT / "agents" / ".env"
GATEWAY_ENV = ROOT / "gateway" / ".env"
DEFINITIONS = ROOT / "agents" / "definitions"
EXPECTED_TOOLS = {
    "issue_read",
    "list_issues",
    "get_file_contents",
    "get_repository_tree",
    "list_pull_requests",
    "pull_request_read",
    "create_branch",
    "push_files",
    "create_pull_request",
    "update_pull_request",
    "issue_write",
    "add_issue_comment",
}


def check(name: str, passed: bool, detail: object) -> None:
    print(f"[{'ok' if passed else 'FAILED'}] {name}: {detail}", flush=True)
    if not passed:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="felipebill/platform.ai", help="default: %(default)s")
    parser.add_argument("--issue", type=int, default=5, help="issue to read (default: %(default)s)")
    args = parser.parse_args()
    owner, _, repo = args.repo.partition("/")

    env = load_env(AGENT_ENV)
    base_url = env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL)

    key = require(env, "LITELLM_KEY_PLATFORM", AGENT_ENV)
    token = installation_token(env, args.repo)
    print("[ok] the GitHub App issued a token")
    github = McpClient(base_url, "github", key, token)
    # The gateway prefixes each tool with the name of its server.
    tools = {name.removeprefix("github-"): name for name in github.list_tools()}
    check("only the expected tools are offered", set(tools) == EXPECTED_TOOLS, ", ".join(sorted(tools)))

    issue = github.call_tool(
        tools["issue_read"],
        {"method": "get", "owner": owner, "repo": repo, "issue_number": args.issue},
    )
    check(f"issue #{args.issue} is readable", '"title"' in issue, issue[:100] + "...")

    try:
        # Pull request 0 does not exist, so nothing happens even if this gets through.
        github.call_tool("github-merge_pull_request", {"owner": owner, "repo": repo, "pullNumber": 0})
        check("other tools are refused", False, "the gateway accepted merge_pull_request")
    except McpError as error:
        check("other tools are refused", True, str(error)[:100])

    try:
        McpClient(base_url, "github", key, "invalid").list_tools()
        check("an invalid GitHub token is refused", False, "the tools were listed")
    except McpError as error:
        check("an invalid GitHub token is refused", True, str(error)[:100])

    for path in sorted(DEFINITIONS.glob("*.yaml")):
        agent = load_agent(path)
        with_its_key = McpClient(base_url, "github", find_key(env, agent.name), token)
        offered = {name.removeprefix("github-") for name in with_its_key.list_tools()}
        check(f"{agent.name} only has its tools", offered == set(agent.tools), ", ".join(sorted(offered)))
        try:
            # Issue 0 does not exist, so nothing happens even if this gets through.
            arguments = {"owner": owner, "repo": repo, "issue_number": 0, "body": "test"}
            with_its_key.call_tool("github-add_issue_comment", arguments)
            check(f"{agent.name} cannot write", False, "the gateway accepted add_issue_comment")
        except McpError as error:
            # An error of GitHub would mean that the gateway let it pass.
            check(f"{agent.name} cannot write", "not allowed" in str(error), str(error)[:100])

    master_key = require(load_env(GATEWAY_ENV), "LITELLM_MASTER_KEY", GATEWAY_ENV)
    status, created = call(base_url, "/key/generate", master_key, {"models": ["default"], "duration": "5m"})
    if status != 200:
        raise SystemExit(f"Could not create the key without permission (HTTP {status}): {created}")
    try:
        try:
            visible = McpClient(base_url, "github", created["key"], token).list_tools()
            check("a key without permission sees no tools", not visible, visible or "none")
        except McpError as error:
            check("a key without permission is refused", True, str(error)[:100])
    finally:
        call(base_url, "/key/delete", master_key, {"keys": [created["key"]]})

    print("\nThe GitHub tools work.")


if __name__ == "__main__":
    try:
        main()
    except AgentError as error:
        raise SystemExit(f"[FAILED] {error}") from error
