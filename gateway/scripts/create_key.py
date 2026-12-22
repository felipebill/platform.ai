"""Create the virtual key that agents use to reach the gateway."""

import argparse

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
    status, body = call(
        env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL),
        "/key/generate",
        require(env, "LITELLM_MASTER_KEY", ENV_FILE),
        {
            "key_alias": args.alias,
            "models": ["default"],
            "max_budget": args.budget,
            # Model and tool calls, plus reading its own spend. No admin routes.
            "allowed_routes": ["llm_api_routes", "/key/info"],
        },
    )
    if status != 200:
        raise SystemExit(f"The gateway refused to create the key (HTTP {status}): {body}")

    print(f"Virtual key '{args.alias}', limited to US$ {args.budget:g}. It is shown only once:\n")
    print(f"LITELLM_API_KEY={body['key']}\n")
    print("Paste this line into agents/.env")


if __name__ == "__main__":
    main()
