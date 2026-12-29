# UI

The local pages of platform.ai, in Vue and TypeScript ([ADR 0007](../docs/adr/0007-local-ui-with-vue.md)). They read the API of `platform-agent ui`, which also serves them. To only use them, see [the README of the agents](../agents/README.md#see-the-runs-in-the-browser).

## Change the pages

Start the API with `platform-agent ui`, and in another terminal:

```bash
cd ui
npm ci
npm run dev
```

Open the address that it prints. The page changes when you save a file.

| Command | What it does |
|---|---|
| `npm test` | Tests the pages, without the API |
| `npm run lint` | Finds mistakes, such as a text shown as HTML |
| `npm run build` | Checks the types and writes `dist/`, which `platform-agent ui` serves |
| `npm run types` | Writes `src/api-types.ts` from `openapi.json` |

## When the API changes

The types of the pages come from the API, so the CI fails if one of them changes alone. After a change in `api.py`:

```bash
cd agents
python -c 'from platform_agent.api import openapi; print(openapi(), end="")' > ../ui/openapi.json
cd ../ui
npm run types
```
