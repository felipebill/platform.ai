# Agents

Agent code. So far it only contains the agent's GitHub identity; the seed agent, which turns an issue into a pull request, is being built in [milestone v0.2.0](https://github.com/felipebill/platform.ai/milestone/2).

## Set up

Start the [gateway](../gateway/README.md) first and create the virtual key. On Windows, use Git Bash.

1. [Create a GitHub App](https://github.com/settings/apps/new) in your account:

   - Webhook: turn off **Active**
   - Repository permissions: Contents and Pull requests (read and write), Issues (read-only)
   - Where can it be installed: only on this account

2. In the App's settings, generate a **private key** and keep the `.pem` file outside the repository. Then open **Install App** and install it on this repository only.

3. Copy `.env.example` to `.env`, if you have not done it yet, and fill in the App ID and the path to the private key.

4. Install the package in a virtual environment, from the root of the repository:

   ```bash
   python -m venv .venv
   source .venv/Scripts/activate   # on Linux and macOS: source .venv/bin/activate
   pip install -e "agents[dev]"
   ```

5. Check everything with the [GitHub tools tests](../gateway/README.md#github-tools).

## Develop

| Command, from `agents/` | What it does |
|---|---|
| `pytest` | Runs the tests, without network access |
| `ruff check .. && ruff format ..` | Checks and formats all the Python code |
