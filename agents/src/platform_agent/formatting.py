"""Format the Python that the model wrote. Ruff only reads the text, and never runs it."""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .errors import AgentError

SETTINGS_FILE = "ruff.toml"


class PythonFormatter:
    """Ruff with the settings of the repository, or with the default ones if it has none."""

    def __init__(self, settings: str = "") -> None:
        self.settings = settings
        # Fail here if the settings are wrong, because the model cannot fix them.
        code, _, error = self._ruff("settings.py", "")
        if code:
            raise AgentError(f"ruff does not accept the {SETTINGS_FILE} of the repository: {error}")

    def format(self, path: str, text: str, before: str | None = None) -> str:
        """Return the formatted text. `before` is the current file, if there is one."""
        if not path.endswith((".py", ".pyi")):
            return text
        # Formatting this file would also change lines that the agent did not touch.
        if before is not None and not self._is_formatted(path, before):
            return text
        code, formatted, error = self._ruff(path, text)
        if code:
            raise AgentError(f"{path} is not valid Python. {error}{_line(error, text)}")
        return formatted

    def _is_formatted(self, path: str, text: str) -> bool:
        code, formatted, _ = self._ruff(path, text)
        return code == 0 and formatted == text

    def _ruff(self, path: str, text: str) -> tuple[int, str, str]:
        # The text goes through the standard input, so the generated code is never saved.
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder, SETTINGS_FILE)
            settings.write_text(self.settings, encoding="utf-8")
            command = [sys.executable, "-I", "-m", "ruff", "format", "--no-cache"]
            command += ["--config", str(settings), "--stdin-filename", path, "-"]
            try:
                result = subprocess.run(command, input=text.encode(), capture_output=True, timeout=30)  # noqa: S603
            except subprocess.TimeoutExpired as error:
                raise AgentError(f"ruff took too long to format {path}") from error
        return result.returncode, result.stdout.decode(), result.stderr.decode(errors="replace").strip()


def _line(error: str, text: str) -> str:
    """The text of the line with the error, because the model does not see the numbers."""
    lines = text.splitlines()
    place = re.search(r":(\d+):\d+:", error)
    number = int(place[1]) if place else 0
    return f". The line is: {lines[number - 1].strip()}" if 0 < number <= len(lines) else ""
