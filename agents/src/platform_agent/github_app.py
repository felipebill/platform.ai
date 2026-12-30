"""Act on GitHub as the agent's own GitHub App, with a token that lasts one hour."""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

import jwt

from .errors import ServiceError

GITHUB_API = "https://api.github.com"
# Asked for on every token, so extra permissions given to the App are not passed on.
PERMISSIONS = {"contents": "write", "pull_requests": "write", "issues": "read"}
# For the tools of the agents. Only our own code publishes.
READ_FILES_PERMISSIONS = {"contents": "read"}
# For a change in an agent, which a person makes in the pages.
EDIT_PERMISSIONS = {"contents": "write", "pull_requests": "write"}
# For the source of the queue, which only looks for approved issues.
READ_ISSUES_PERMISSIONS = {"issues": "read"}
# For the results of the agents, which say how each pull request ended.
READ_PULL_REQUESTS_PERMISSIONS = {"pull_requests": "read"}
# For a token that can only explain on the issue why a run failed.
COMMENT_PERMISSIONS = {"issues": "write"}
# For a token that also says what a cancelled run left there.
EXPLAIN_PERMISSIONS = {"issues": "write", "pull_requests": "read"}
# For a source that also says where the pull request is.
READ_PERMISSIONS = {"issues": "read", "pull_requests": "read"}


class GitHubAppError(ServiceError):
    """The App is misconfigured, or GitHub refused to issue a token."""


def installation_token(
    env: Mapping[str, str],
    repo: str,
    api: str = GITHUB_API,
    permissions: Mapping[str, str] = PERMISSIONS,
) -> str:
    """Return a token for `repo` ("owner/name") only, issued to the App."""
    app_jwt, installation = _installation(env, repo, api)
    body = {"repositories": [repo.partition("/")[2]], "permissions": dict(permissions)}
    return _request(f"{api}/app/installations/{installation['id']}/access_tokens", app_jwt, body)["token"]


def app_login(env: Mapping[str, str], repo: str, api: str = GITHUB_API) -> str:
    """The author of what the App writes. No person can have a name with these brackets."""
    _, installation = _installation(env, repo, api)
    return f"{installation['app_slug']}[bot]"


def _installation(env: Mapping[str, str], repo: str, api: str) -> tuple[str, dict]:
    """The key to act as the App, and its installation on the repository."""
    app_id = _setting(env, "GITHUB_APP_ID")
    key_path = Path(_setting(env, "GITHUB_APP_PRIVATE_KEY_PATH")).expanduser()
    try:
        private_key = key_path.read_text(encoding="utf-8")
    except OSError as error:
        raise GitHubAppError(f"Cannot read the private key at {key_path}: {error.strerror}") from error

    now = int(time.time())
    try:
        # A minute in the past tolerates a clock that is slightly ahead of GitHub's.
        app_jwt = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": app_id}, private_key, "RS256")
    except (ValueError, jwt.PyJWTError) as error:
        raise GitHubAppError(f"{key_path} is not a valid private key: {error}") from error

    return app_jwt, _request(f"{api}/repos/{repo}/installation", app_jwt)


def _setting(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value:
        raise GitHubAppError(f"{name} is not set. Add it to agents/.env")
    return value


def _request(url: str, token: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "platform-agent",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        hint = {
            401: "check GITHUB_APP_ID and the private key",
            404: "is the App installed on the repository?",
        }
        detail = hint.get(error.code, error.read().decode(errors="replace"))
        raise GitHubAppError(f"GitHub refused the App (HTTP {error.code}): {detail}") from error
    except urllib.error.URLError as error:
        raise GitHubAppError(f"Cannot reach GitHub: {error.reason}") from error
