import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from platform_agent.github_app import GitHubAppError, app_login, installation_token


@pytest.fixture(scope="module")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def env(tmp_path, private_key):
    path = tmp_path / "app.pem"
    path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return {"GITHUB_APP_ID": "123", "GITHUB_APP_PRIVATE_KEY_PATH": str(path)}


@pytest.fixture
def github(private_key):
    """A fake GitHub API that checks the App's signature like the real one."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            found = self.path == "/repos/me/app/installation"
            self.answer(200 if found else 404, {"id": 42, "app_slug": "my-agent"})

        def do_POST(self):
            server.requested = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.answer(201, {"token": "ghs_test"})

        def answer(self, status, body):
            token = self.headers["Authorization"].removeprefix("Bearer ")
            try:
                claims = jwt.decode(token, private_key.public_key(), algorithms=["RS256"])
                status = status if claims["iss"] == "123" else 401
            except jwt.PyJWTError:
                status = 401
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()


def test_token_is_limited_to_the_repository_and_permissions(env, github):
    assert installation_token(env, "me/app", github.url) == "ghs_test"
    assert github.requested == {
        "repositories": ["app"],
        "permissions": {"contents": "write", "pull_requests": "write", "issues": "read"},
    }


def test_the_name_of_the_app(env, github):
    assert app_login(env, "me/app", github.url) == "my-agent[bot]"


def test_app_not_installed(env, github):
    with pytest.raises(GitHubAppError, match="installed on the repository"):
        installation_token(env, "me/other", github.url)


def test_wrong_app_id(env, github):
    with pytest.raises(GitHubAppError, match="check GITHUB_APP_ID"):
        installation_token({**env, "GITHUB_APP_ID": "999"}, "me/app", github.url)


def test_missing_setting(env):
    with pytest.raises(GitHubAppError, match="GITHUB_APP_ID is not set"):
        installation_token({**env, "GITHUB_APP_ID": ""}, "me/app")


def test_missing_key_file(env):
    with pytest.raises(GitHubAppError, match="Cannot read the private key"):
        installation_token({**env, "GITHUB_APP_PRIVATE_KEY_PATH": "/nowhere/app.pem"}, "me/app")


def test_invalid_key_file(env, tmp_path):
    (tmp_path / "bad.pem").write_text("not a key")
    with pytest.raises(GitHubAppError, match="not a valid private key"):
        installation_token({**env, "GITHUB_APP_PRIVATE_KEY_PATH": str(tmp_path / "bad.pem")}, "me/app")
