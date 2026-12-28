"""Check the gateway end to end, using only the virtual key of the coder."""

import time

from _gateway import DEFAULT_BASE_URL, ROOT, call, load_env, require

ENV_FILE = ROOT / "agents" / ".env"
SPEND_TIMEOUT_SECONDS = 90


def check(name: str, passed: bool, detail: object) -> None:
    print(f"[{'ok' if passed else 'FAILED'}] {name}: {detail}", flush=True)
    if not passed:
        raise SystemExit(1)


def main() -> None:
    env = load_env(ENV_FILE)
    base_url = env.get("LITELLM_BASE_URL", DEFAULT_BASE_URL)
    key = require(env, "LITELLM_KEY_CODER", ENV_FILE)

    def chat(with_key: str, model: str = "default") -> tuple[int, dict]:
        messages = [{"role": "user", "content": "Reply with the single word: pong"}]
        return call(base_url, "/v1/chat/completions", with_key, {"model": model, "messages": messages})

    def spend() -> float:
        status, body = call(base_url, "/key/info", key)
        if status != 200:
            check("key can read its own spend", False, f"HTTP {status}: {body}")
        return body["info"]["spend"]

    status, _ = chat("sk-invalid")
    check("invalid key is refused", status == 401, f"HTTP {status}")

    status, _ = chat(key, model="not-allowed")
    check("other models are refused", status in (401, 403), f"HTTP {status}")

    before = spend()
    status, body = chat(key)
    answer = body["choices"][0]["message"]["content"] if status == 200 else body
    check("model answers", status == 200 and bool(answer), answer)

    # The gateway records spend in batches, a few seconds after the call.
    deadline = time.monotonic() + SPEND_TIMEOUT_SECONDS
    while (after := spend()) <= before and time.monotonic() < deadline:
        time.sleep(3)
    check("spend is recorded on the key", after > before, f"US$ {after - before:.6f}")

    print("\nThe gateway works.")


if __name__ == "__main__":
    main()
