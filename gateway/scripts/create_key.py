"""Create the virtual key that agents use to reach the gateway.

If a key with the same alias exists, its permissions and budget are updated and
the key itself stays the same.
"""

import argparse
import urllib.parse

from _gateway import DEFAULT_BASE_URL, ROOT, call, load_env, require

ENV_FILE = ROOT / "gateway" / ".env"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alias", default="agent", help="name of the key (default: %(default)s)")
    parser.add_argument(
        "--budget", type=float, default=5, help="total spend in US$, never reset (default: %(default)s)"
    )
    args = parser.parse_args()

    env = load_env(ENV_FILE)
    base_url = env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL)
    master_key = require(env, "LITELLM_MASTER_KEY", ENV_FILE)

    def admin(path: str, body: dict | None = None) -> dict:
        status, reply = call(base_url, path, master_key, body)
        if status != 200:
            raise SystemExit(f"The gateway refused {path} (HTTP {status}): {reply}")
        return reply

    settings = {
        "models": ["default"],
        "max_budget": args.budget,
        # Model and tool calls, plus reading its own spend. No admin routes.
        "allowed_routes": ["llm_api_routes", "/key/info"],
        "object_permission": {"mcp_servers": ["github"]},
    }

    # The gateway stores only a hash of each key, which is enough to update it.
    existing = admin(f"/key/list?key_alias={urllib.parse.quote(args.alias)}")["keys"]
    if existing:
        admin("/key/update", {"key": existing[0], **settings})
        print(f"Virtual key '{args.alias}' already existed. Permissions updated, key unchanged.")
        return

    created = admin("/key/generate", {"key_alias": args.alias, **settings})
    print(f"Virtual key '{args.alias}', limited to US$ {args.budget:g}. It is shown only once:\n")
    print(f"LITELLM_API_KEY={created['key']}\n")
    print("Paste this line into agents/.env")


if __name__ == "__main__":
    main()
