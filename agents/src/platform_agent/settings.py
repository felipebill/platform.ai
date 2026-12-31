"""The settings that more than one command needs, from `.env` and the environment."""

from urllib.parse import urlsplit

DEFAULT_BASE_URL = "http://127.0.0.1:4000"


def base_url(env: dict[str, str | None]) -> str:
    return (env.get("LITELLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def database_url_of(env: dict[str, str | None]) -> str:
    url = require(env, "PLATFORM_DATABASE_URL")
    # In a container the database has another address, and the same user and password.
    if address := env.get("PLATFORM_DATABASE_ADDRESS"):
        parts = urlsplit(url)
        user, at, _ = parts.netloc.rpartition("@")
        url = parts._replace(netloc=f"{user}{at}{address}").geturl()
    return url


def require(env: dict[str, str | None], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SystemExit(f"{name} is not set. Add it to agents/.env")
    return value
