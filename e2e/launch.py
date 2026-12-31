"""`platform-agent` in the containers of the end-to-end tests.

Only two things are not the real ones: the token of the GitHub App, because there is no GitHub, and
the time that a person would wait.
"""

from platform_agent import cli, locks, worker

cli.installation_token = lambda env, repo, permissions=None: "ghs_fake"
cli.app_login = lambda env, repo: "platform-agent[bot]"
worker.BUSY_SECONDS = 1
worker.RETRY_SECONDS = 2
# The defaults of the lock were already read, so they change in the function.
locks.Locks.__init__.__kwdefaults__.update(seconds=6, renew_every=2)

if __name__ == "__main__":
    cli.main()
