"""Minimal MCP client for the servers behind the gateway."""

import http.client
import json
import re
import urllib.error
import urllib.request

from .errors import ServiceError, TemporaryError, is_temporary

# How the GitHub MCP server shows the answer of GitHub: "GET https://api.github.com/x: 502 Bad Gateway []".
_STATUS = re.compile(r"https?://\S+: (\d{3})\b")
# And how it shows a lost connection: 'Get "https://api.github.com/x": EOF'.
_NO_CONNECTION = re.compile(r'\b[A-Z][a-z]+ "https?://[^"]+": ')


class McpError(ServiceError):
    """The MCP server, or the gateway in front of it, refused a request."""


class McpTemporaryError(McpError, TemporaryError):
    """The same, but it may work in a moment."""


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
            status = _STATUS.search(text)
            is_busy = status and is_temporary(int(status[1]))
            raise (McpTemporaryError if is_busy or _NO_CONNECTION.search(text) else McpError)(text)
        # Files come as an embedded resource, after a line of text about the download.
        files = [item["resource"] for item in result["content"] if item["type"] == "resource"]
        if files:
            if "text" not in files[0]:
                raise McpError(f"{files[0].get('uri', 'The file')} is not a text file")
            return files[0]["text"]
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
            kind = McpTemporaryError if is_temporary(error.code) else McpError
            raise kind(f"HTTP {error.code}: {error.read().decode(errors='replace')}") from error
        except (OSError, http.client.HTTPException) as error:
            # Docker opens the port before the gateway is ready, and then drops the connection.
            raise McpTemporaryError(
                f"Cannot reach the gateway at {self.url}. Is it still starting? {error}"
            ) from error
        if is_stream:
            lines = [line[5:] for line in text.splitlines() if line.startswith("data:")]
            return [json.loads(line) for line in lines if line.strip()]
        return [json.loads(text)] if text.strip() else []
