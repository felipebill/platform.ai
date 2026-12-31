"""`platform-agent` in the containers of the end-to-end tests.

Only the token of the GitHub App and the waits are not the real ones. The options of the flow come from
a file of the tests, so that a scenario can choose the pipeline. Each run reads it when it starts.
"""

from pathlib import Path

from platform_agent import cli, locks, worker

cli.installation_token = lambda env, repo, permissions=None: "ghs_fake"
cli.app_login = lambda env, repo: "platform-agent[bot]"
cli.FLOW_FILE = Path("/e2e/flow/flow.yaml")
worker.BUSY_SECONDS = 1
worker.RETRY_SECONDS = 2
# The defaults of the lock were already read, so they change in the function.
locks.Locks.__init__.__kwdefaults__.update(seconds=6, renew_every=2)

if __name__ == "__main__":
    cli.main()
