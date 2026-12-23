"""Create the database where the agents save their runs.

It is in the same Postgres as the one of LiteLLM, with its own user, which cannot read
anything else. If it already exists, only the permissions are updated.
"""

import argparse
import secrets
import subprocess

from _gateway import ROOT, load_env, require

GATEWAY = ROOT / "gateway"
# Published by docker-compose.yml.
PORT = 5433


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--new-password", action="store_true", help="replace the password, if it was lost")
    args = parser.parse_args()

    env = load_env(GATEWAY / ".env")
    admin = require(env, "POSTGRES_USER", GATEWAY / ".env")

    def sql(text: str) -> str:
        """Run as the administrator. The text goes through the input, so no password is in a process list."""
        command = ["docker", "compose", "exec", "-T", "postgres"]
        command += ["psql", "-U", admin, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-qAt"]
        reply = subprocess.run(  # noqa: S603 - a fixed command, without a shell
            command, cwd=GATEWAY, input=text, capture_output=True, text=True
        )
        if reply.returncode:
            raise SystemExit(f"Postgres refused the command. Is the gateway running?\n{reply.stderr.strip()}")
        return reply.stdout.strip()

    is_new_user = not sql("SELECT 1 FROM pg_roles WHERE rolname = 'platform';")
    if is_new_user:
        sql("CREATE ROLE platform LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;")
    if not sql("SELECT 1 FROM pg_database WHERE datname = 'platform';"):
        sql("CREATE DATABASE platform OWNER platform;")
    # By default, every user can connect to every database.
    for database in sql("SELECT quote_ident(datname) FROM pg_database WHERE datallowconn;").splitlines():
        sql(f"REVOKE CONNECT, TEMPORARY ON DATABASE {database} FROM PUBLIC;")

    if not is_new_user and not args.new_password:
        print("Database 'platform' already existed. Permissions updated, password unchanged.")
        return
    password = secrets.token_hex(24)
    sql(f"ALTER ROLE platform PASSWORD '{password}';")
    print("Database 'platform'. Its password is shown only once:\n")
    print(f"PLATFORM_DATABASE_URL=postgresql://platform:{password}@127.0.0.1:{PORT}/platform\n")
    print("Paste this line into agents/.env")


if __name__ == "__main__":
    main()
