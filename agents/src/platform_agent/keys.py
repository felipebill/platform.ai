"""Which virtual key of the gateway is for whom.

The key of an agent only reaches its model and its tools, so the gateway refuses the rest even if
our code allows it. No agent uses the key of the platform, which is the one that writes.
"""

import re
from collections.abc import Mapping

from .errors import AgentError

PLATFORM = "platform"
PREFIX = "LITELLM_KEY_"


def key_variable(name: str) -> str:
    """The setting with the key of an agent, such as LITELLM_KEY_DOCS_WRITER."""
    return PREFIX + re.sub(r"[^A-Z0-9]", "_", name.upper())


def find_key(env: Mapping[str, str | None], name: str) -> str:
    variable = key_variable(name)
    if key := env.get(variable):
        return key
    raise AgentError(
        f"{variable} is not set in agents/.env. To create the keys that are missing: "
        "python gateway/scripts/create_key.py"
    )


def all_keys(env: Mapping[str, str | None]) -> tuple[str, ...]:
    """To hide them in what is shown and saved."""
    return tuple(key for name, key in env.items() if name.startswith(PREFIX) and key)
