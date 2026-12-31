# End-to-end tests

A few scenarios that use the whole platform: the image and the Compose files of the repository, with real Postgres, Redis and Kafka, the source, two workers and the pages in a real browser. The scenarios are in [Gherkin](https://cucumber.io/docs/gherkin/reference). [Playwright](https://playwright.dev) runs the ones that use the pages, and pytest runs the one that looks inside.

Only GitHub, the model and LiteLLM are fake, so nothing costs money and no key is needed.

## Run them

You need Docker with Compose 2.30 or later and Node 22.22 or later.

```bash
cd e2e
npm ci
npx playwright install chromium
npm test
```

`npm test` takes about 2 minutes after the first build. It builds the image, starts the containers, runs the scenarios and removes everything that it created. The platform that you use can stay on: the tests have their own project, `platform-ai-e2e`, with other volumes and ports, and never read `agents/.env` or `gateway/.env`.

To follow one task through Postgres and Kafka, which takes about a minute more, use Python 3.11 or later in a virtual environment:

```bash
pip install -r inside/requirements.txt
pytest inside
```

Run one of the two at a time, because they use the same containers.

When a scenario of the pages fails, `npx playwright show-report` shows the step and its trace, and `test-results/containers.log` has the logs of all the containers. The CI keeps both for 7 days.

## What is here

| File | What it does |
|---|---|
| `features/` | The scenarios |
| `steps/` | What each step does, in TypeScript with [playwright-bdd](https://vitalets.github.io/playwright-bdd) |
| `inside/` | The path of one task: its row in Postgres, its message in Kafka, its worker and its pull request |
| `platform.ts` | Starts and stops the containers, and talks to the fake GitHub |
| `compose.yml` | The platform of the tests. `compose.agents.yml` and `compose.services.yml` say what changes from the files of the repository |
| `fake.py` | The fake GitHub and model, with the server that the tests of the agents use |
| `launch.py` | Starts `platform-agent` with a fake token of the GitHub App and shorter waits |

## Add a scenario

Add one only when it needs many parts of the platform at once. The tests in `agents/tests` and `ui/tests` are faster, and say better what failed.

- Say what a person does and sees, and not how the platform works inside. Only the scenario of `inside/` looks at tables and topics, so that a change there breaks one test and not all.
- Each scenario has its own issue, and starts with a new GitHub and two workers. So it can run alone, and does not clean the data of the one before.
- The one that kills a worker is the last one. Kafka takes 45 seconds to notice that a worker disappeared, and the next scenario could wait for it.
- To know if it is stable, run it many times with `npm test -- --repeat-each 10`.
