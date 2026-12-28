"""Open a test pull request through the gateway, as the agent's GitHub App.

Running it again reuses the branch, the commit and the pull request.
"""

import argparse
import json

from _gateway import DEFAULT_BASE_URL, ROOT, load_env, require
from platform_agent.github_app import GitHubAppError, installation_token
from platform_agent.mcp import McpClient, McpError

ENV_FILE = ROOT / "agents" / ".env"
BRANCH = "test/gateway-pr"
FILE_PATH = "gateway-pr-test.md"
FILE_CONTENT = """# Gateway test

This file was committed through the LiteLLM gateway by `gateway/scripts/pr_test.py`.
"""
PR_TITLE = "test: pull request through the gateway"
PR_BODY = """Opened by `gateway/scripts/pr_test.py` to prove the write path of the gateway (#6).

**Do not merge.** Close this pull request and delete the branch.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="felipebill/platform.ai", help="default: %(default)s")
    args = parser.parse_args()
    owner, _, repo = args.repo.partition("/")

    env = load_env(ENV_FILE)
    base_url = env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL)
    key = require(env, "LITELLM_KEY_PLATFORM", ENV_FILE)
    client = McpClient(base_url, "github", key, installation_token(env, args.repo))

    def github(tool: str, **arguments: object) -> str:
        return client.call_tool(f"github-{tool}", {"owner": owner, "repo": repo, **arguments})

    try:
        github("create_branch", branch=BRANCH, from_branch="main")
        print(f"[ok] branch created: {BRANCH}")
    except McpError as error:
        if "already exists" not in str(error):
            raise
        print(f"[ok] branch already exists: {BRANCH}")

    if FILE_PATH in list_root(github):
        print(f"[ok] file already committed: {FILE_PATH}")
    else:
        github(
            "push_files",
            branch=BRANCH,
            message="test: commit through the gateway",
            files=[{"path": FILE_PATH, "content": FILE_CONTENT}],
        )
        print(f"[ok] file committed: {FILE_PATH}")

    def open_pull_requests() -> list[dict]:
        return json.loads(github("list_pull_requests", head=f"{owner}:{BRANCH}", state="open"))

    pull_requests = open_pull_requests()
    result = "already open"
    if not pull_requests:
        github("create_pull_request", head=BRANCH, base="main", title=PR_TITLE, body=PR_BODY)
        pull_requests = open_pull_requests()
        result = "opened"
    print(f"[ok] pull request {result}: {pull_requests[0]['html_url']}")

    author = pull_requests[0]["user"]["login"]
    if not author.endswith("[bot]"):
        raise SystemExit(f"[FAILED] the author should be the GitHub App, not {author}")
    print(f"[ok] the author is the GitHub App: {author}")

    print("\nThe write path works. Close the pull request without merging.")


def list_root(github) -> set[str]:
    """Names of the files at the root of the test branch."""
    entries = json.loads(github("get_file_contents", path="/", ref=f"refs/heads/{BRANCH}"))
    return {entry["name"] for entry in entries}


if __name__ == "__main__":
    try:
        main()
    except (GitHubAppError, McpError) as error:
        raise SystemExit(f"[FAILED] {error}") from error
