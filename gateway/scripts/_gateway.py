"""Helpers shared by the gateway scripts. Standard library only."""

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def load_env(path: Path) -> dict[str, str]:
    """Read KEY=value lines. Real environment variables take precedence."""
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    return {**values, **os.environ}


def require(env: dict[str, str], name: str, path: Path) -> str:
    value = env.get(name)
    if not value:
        raise SystemExit(f"{name} is not set. Add it to {path.relative_to(ROOT)}")
    return value


def call(base_url: str, path: str, key: str, body: dict | None = None) -> tuple[int, dict]:
    """Send a request and return the status and the JSON body, errors included."""
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        text = error.read().decode(errors="replace")
        try:
            return error.code, json.loads(text)
        except json.JSONDecodeError:
            return error.code, {"error": text}
    except urllib.error.URLError as error:
        raise SystemExit(f"Cannot reach the gateway at {base_url}: {error.reason}") from error
