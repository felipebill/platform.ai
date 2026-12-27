"""Take the keys and tokens out of a text before it is saved or shown."""

import re
from collections.abc import Iterable

HIDDEN = "[hidden]"

# The keys and tokens that we know by their shape. The ones that we use are also hidden by their value.
_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)"
    r"|\bsk-[\w-]{16,}"
    r"|\bgh[opsur]_[\w.-]{16,}"
    r"|\bgithub_pat_\w{16,}"
    r"|\bxox[a-z]-[\w-]{10,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|(?<=://)[^\s:/@]*:[^\s/@]+(?=@)",
    re.DOTALL,
)


def hide_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    # The longest first, because one can be a part of another.
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        text = text.replace(secret, HIDDEN)
    return _SECRETS.sub(HIDDEN, text)
