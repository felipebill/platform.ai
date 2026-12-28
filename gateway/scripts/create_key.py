"""Create the virtual keys of the gateway: one for each agent, and one for the platform.

The key of an agent only reaches the model and the tools of its definition. The key of the
platform is for our own code, which reads and writes on GitHub, and reaches no model.

Run it again after a change in agents/definitions. It creates what is missing and updates the
permissions of the others, which stay the same keys. New keys go directly to agents/.env.
"""

import argparse
import urllib.parse
from pathlib import Path

from _gateway import DEFAULT_BASE_URL, ROOT, call, load_env, require
from platform_agent.definitions import load_agent
from platform_agent.errors import AgentError
from platform_agent.keys import PLATFORM, key_variable
from platform_agent.runtime import Agent

GATEWAY_ENV = ROOT / "gateway" / ".env"
AGENTS_ENV = ROOT / "agents" / ".env"
DEFINITIONS = ROOT / "agents" / "definitions"
# To tell our keys apart from others in the gateway.
PREFIX = "agent-"
DEFAULT_BUDGET = 3.0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", metavar="NAME", help="only the key of this agent, or of the platform")
    parser.add_argument(
        "--budget",
        type=float,
        help=f"total spend of each key in US$, never reset (default: {DEFAULT_BUDGET:g} for a new key, "
        "and no change for the others)",
    )
    parser.add_argument(
        "--requests", type=int, default=120, help="requests per minute of each key (default: %(default)s)"
    )
    parser.add_argument("--replace", action="store_true", help="revoke each key and create another one")
    parser.add_argument("--revoke", metavar="ALIAS", help="only delete the key with this alias")
    args = parser.parse_args()

    env = load_env(GATEWAY_ENV)
    base_url = env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL)
    master_key = require(env, "LITELLM_MASTER_KEY", GATEWAY_ENV)

    def admin(path: str, body: dict | None = None) -> dict:
        status, reply = call(base_url, path, master_key, body)
        if status != 200:
            raise SystemExit(f"The gateway refused {path} (HTTP {status}): {reply}")
        return reply

    if args.revoke:
        if not find(admin, args.revoke):
            raise SystemExit(f"There is no key '{args.revoke}'.")
        admin("/key/delete", {"key_aliases": [args.revoke]})
        print(f"Key '{args.revoke}' revoked.")
        return

    wanted = settings_by_name()
    if args.only:
        if args.only not in wanted:
            raise SystemExit(f"There is no agent '{args.only}'. There are: {', '.join(wanted)}")
        wanted = {args.only: wanted[args.only]}
    if not AGENTS_ENV.exists():
        raise SystemExit("agents/.env does not exist. Copy agents/.env.example to it first.")

    saved = load_env(AGENTS_ENV)
    lost = []
    for name, settings in wanted.items():
        alias, variable = alias_of(name), key_variable(name)
        settings["rpm_limit"] = args.requests
        existing = find(admin, alias)
        if existing and args.replace:
            admin("/key/delete", {"key_aliases": [alias]})
            existing = None
        if existing:
            if args.budget is not None:
                settings["max_budget"] = args.budget
            admin("/key/update", {"key": existing["token"], **settings})
            result = "permissions updated"
            if not saved.get(variable):
                lost.append(name)
                result += f", but {variable} is empty in agents/.env"
        else:
            settings["max_budget"] = DEFAULT_BUDGET if args.budget is None else args.budget
            created = admin("/key/generate", {"key_alias": alias, **settings})
            save(AGENTS_ENV, variable, created["key"])
            result = f"created, and saved in agents/.env as {variable}"
        now = find(admin, alias)
        print(f"{alias}: {result}. Spent US$ {now['spend']:.4f} of {now['max_budget']:g}")

    for name in lost:
        print(f"\nThe gateway cannot show a key again. To get another one: --only {name} --replace")
    if not args.only:
        old = sorted(
            alias for alias in aliases(admin) if is_ours(alias) and alias not in map(alias_of, wanted)
        )
        for alias in old:
            print(f"\nNo definition uses the key '{alias}'. To delete it: --revoke {alias}")


def alias_of(name: str) -> str:
    return PLATFORM if name == PLATFORM else PREFIX + name


def is_ours(alias: str) -> bool:
    # "agent" was the only key, for everything, until v0.5.0.
    return alias == "agent" or alias.startswith(PREFIX)


def settings_by_name() -> dict[str, dict]:
    """What each key can do, from the definitions."""
    settings = {
        PLATFORM: {
            # An empty list would mean all the models.
            "models": ["no-default-models"],
            # The tools, plus reading its own spend.
            "allowed_routes": ["mcp_routes", "/key/info"],
            # All the tools of config.yaml.
            "object_permission": {"mcp_servers": ["github"], "mcp_tool_permissions": {}},
        }
    }
    variables = {key_variable(PLATFORM)}
    for path in sorted(DEFINITIONS.glob("*.yaml")):
        agent = load_agent(path)
        if key_variable(agent.name) in variables:
            raise SystemExit(f"{path}: another key already uses {key_variable(agent.name)}. Change the name.")
        variables.add(key_variable(agent.name))
        settings[agent.name] = settings_of(agent)
    return settings


def settings_of(agent: Agent) -> dict:
    # An empty list of tools would mean all of them, so without tools there is no server.
    tools = {"mcp_servers": ["github"], "mcp_tool_permissions": {"github": list(agent.tools)}}
    none = {"mcp_servers": [], "mcp_tool_permissions": {}}
    return {
        "models": [agent.model],
        # Model and tool calls, plus reading its own spend. No admin routes.
        "allowed_routes": ["llm_api_routes", "/key/info"],
        "object_permission": tools if agent.tools else none,
    }


def find(admin, alias: str) -> dict | None:
    """The gateway stores only a hash of each key, which is enough to change it."""
    query = urllib.parse.urlencode({"key_alias": alias, "return_full_object": "true"})
    # The search can also find a part of the name.
    found = [key for key in admin(f"/key/list?{query}")["keys"] if key["key_alias"] == alias]
    return found[0] if found else None


def aliases(admin) -> list[str]:
    keys = admin("/key/list?return_full_object=true&size=100")["keys"]
    return [key["key_alias"] for key in keys if key.get("key_alias")]


def save(path: Path, name: str, value: str) -> None:
    """Change one line of a .env file, or add it, and leave the others as they are."""
    # In bytes, so that the ends of the lines stay the same.
    lines = path.read_bytes().splitlines(keepends=True)
    end = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
    line = f"{name}={value}".encode() + end
    places = [place for place, text in enumerate(lines) if text.partition(b"=")[0].strip() == name.encode()]
    for place in places:
        lines[place] = line
    if not places:
        if lines and not lines[-1].endswith(b"\n"):
            lines[-1] += end
        lines.append(line)
    path.write_bytes(b"".join(lines))


if __name__ == "__main__":
    try:
        main()
    except AgentError as error:
        raise SystemExit(f"Failed: {error}") from error
