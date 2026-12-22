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


class McpError(Exception):
    """The MCP server, or the gateway in front of it, refused a request."""


class McpClient:
    """Minimal MCP client (Streamable HTTP) for one server behind the gateway."""

    def __init__(self, base_url: str, server: str, key: str, server_token: str) -> None:
        self.url = f"{base_url.rstrip('/')}/{server}/mcp"
        self.headers = {
            "Authorization": f"Bearer {key}",
            # Passed on to the MCP server by the gateway.
            f"x-mcp-{server}-authorization": f"Bearer {server_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.next_id = 0
        result = self._request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "platform-ai-scripts", "version": "0.1.0"},
            },
        )
        self.headers["MCP-Protocol-Version"] = result["protocolVersion"]
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> list[str]:
        return [tool["name"] for tool in self._request("tools/list", {})["tools"]]

    def call_tool(self, name: str, arguments: dict) -> str:
        """Return the text of the result, or raise if the tool reports an error."""
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(item["text"] for item in result["content"] if item["type"] == "text")
        if result.get("isError"):
            raise McpError(text)
        return text

    def _request(self, method: str, params: dict) -> dict:
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        for reply in self._post(message):
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise McpError(reply["error"].get("message", reply["error"]))
                return reply["result"]
        raise McpError(f"No reply to {method}")

    def _post(self, message: dict) -> list[dict]:
        request = urllib.request.Request(self.url, json.dumps(message).encode(), self.headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                if session := response.headers.get("Mcp-Session-Id"):
                    self.headers["Mcp-Session-Id"] = session
                text = response.read().decode()
                is_stream = "text/event-stream" in response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            raise McpError(f"HTTP {error.code}: {error.read().decode(errors='replace')}") from error
        except urllib.error.URLError as error:
            raise SystemExit(f"Cannot reach the gateway at {self.url}: {error.reason}") from error
        if is_stream:
            lines = [line[5:] for line in text.splitlines() if line.startswith("data:")]
            return [json.loads(line) for line in lines if line.strip()]
        return [json.loads(text)] if text.strip() else []
