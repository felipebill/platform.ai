"""Open a test pull request through the gateway, using only the virtual key.

Running it again reuses the branch, the commit and the pull request.
"""

import argparse
import json

from _gateway import DEFAULT_BASE_URL, ROOT, McpClient, McpError, load_env, require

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
    client = McpClient(base_url, "github", require(env, "LITELLM_API_KEY", ENV_FILE))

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

    open_prs = json.loads(github("list_pull_requests", head=f"{owner}:{BRANCH}", state="open"))
    if open_prs:
        print(f"[ok] pull request already open: {open_prs[0]['html_url']}")
    else:
        created = json.loads(
            github("create_pull_request", head=BRANCH, base="main", title=PR_TITLE, body=PR_BODY)
        )
        print(f"[ok] pull request opened: {created.get('html_url') or created.get('url')}")

    print("\nThe write path works. Close the pull request without merging.")


def list_root(github) -> set[str]:
    """Names of the files at the root of the test branch."""
    entries = json.loads(github("get_file_contents", path="/", ref=f"refs/heads/{BRANCH}"))
    return {entry["name"] for entry in entries}


if __name__ == "__main__":
    try:
        main()
    except McpError as error:
        raise SystemExit(f"[FAILED] {error}") from error
