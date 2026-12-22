# Agents

The seed agent. It reads an issue and the repository, plans the change, writes it and prints the diff. Opening the pull request comes next, in [milestone v0.2.0](https://github.com/felipebill/platform.ai/milestone/2).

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

## Run

With the gateway running and the virtual environment active:

```bash
platform-agent run --issue 12
```

The agent only works on an issue that is open, was written by the owner of the repository and has the label `agent`. The repository is public, so anyone can open an issue, and its text is given to the model. Anything else is refused before the model is called.

It reads up to 10 files, chosen by the model, and checks the plan against the repository: a file to modify must exist, and a file to create must not. Then the model writes the files, and the command prints the diff. The changes stay in memory: they are never executed, saved to disk or written to GitHub.

## Guardrails

The rules are plain code in [`guardrails.py`](src/platform_agent/guardrails.py) that checks the plan and the files written by the model. The model gets up to 3 attempts to give a valid answer, and then the run stops.

| Rule | Limit |
|---|---|
| Blocked paths | `.git`, `.github/`, `.env*`, `gateway/`, the guardrails and their tests, and the App's authentication |
| Changed files | 10, only the ones in the plan |
| Size | 60 KB per file, 150 KB per run |
| Calls to the model | 8 per run, with up to 32,000 output tokens each |
| Content | Text only, without control characters that could hide a change |

The agent can change the rest of its own code, including the code that calls the guardrails. That is on purpose, because the platform builds itself, and it is why every pull request needs the review of a person.

## Develop

| Command, from `agents/` | What it does |
|---|---|
| `pytest` | Runs the tests, without network access |
| `ruff check .. && ruff format ..` | Checks and formats all the Python code |
