"""The tools an agent can use. All of them only read."""

import threading
from collections.abc import Callable, Mapping

from .github import File, Repository
from .guardrails import MAX_FILE_BYTES, MAX_READ_BYTES
from .log import say


class ReadTools:
    """Read one version of the repository, and remember what the model has seen.

    The files in `changed` are the ones that the run changed and did not publish yet.

    A problem is returned as text, so the model can choose something else.
    """

    def __init__(
        self,
        repository: Repository,
        files: dict[str, File],
        *,
        limits: Mapping[str, int | float] | None = None,
        changed: Mapping[str, str] | None = None,
    ) -> None:
        self.repository = repository
        self.files = files
        limits = limits or {}
        self.max_file_bytes = limits.get("max_file_bytes", MAX_FILE_BYTES)
        self.max_read_bytes = limits.get("max_read_bytes", MAX_READ_BYTES)
        self.changed = changed or {}
        self.contents: dict[str, str] = {}
        # Tools requested together run in parallel, and the MCP client is not made for it.
        self.lock = threading.Lock()

    def by_name(self) -> dict[str, Callable[..., str]]:
        return {tool.__name__: tool for tool in (self.get_repository_tree, self.get_file_contents)}

    def get_repository_tree(self) -> str:
        """List the path of every file in the repository."""
        return "\n".join(sorted(self.files.keys() | self.changed.keys()))

    def get_file_contents(self, path: str) -> str:
        """Read one file. The path starts at the root of the repository, without a slash."""
        with self.lock:
            if path in self.changed:
                self.contents[path] = self.changed[path]
            if path not in self.contents:
                if path not in self.files:
                    return f"Error: {path} does not exist"
                size = self.files[path].size
                if size > self.max_file_bytes:
                    return f"Error: {path} is too large to read"
                already_read = sum(self.files[p].size for p in self.contents if p not in self.changed)
                if size + already_read > self.max_read_bytes:
                    return "Error: the limit of content per run was reached. Answer with what you have read"
                say(f"  reading {path}")
                self.contents[path] = self.repository.read(path)
            return f"<file path='{path}'>\n{self.contents[path]}\n</file>"
