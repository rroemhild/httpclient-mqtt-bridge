# Contributing

Thanks for considering a contribution.

## Development setup

```bash
uv sync
cp config.json.example config.json
cp routes.json.example routes.json
```

Fill in `config.json` with an API key and MQTT credentials pointing at a
broker you control (e.g. a local Mosquitto instance) before running the
app:

```bash
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8100
```

## Making changes

- Keep changes focused; unrelated refactors make PRs harder to review.
- Update `README.md` when you change configuration fields, routes
  behavior, or setup steps.
- There is currently no automated test suite. When adding one, prefer
  `pytest`. Until then, please describe how you manually verified your
  change (e.g. request/response pairs, a local broker session) in the
  PR description.
- `config.json` and `routes.json` are gitignored and must never be
  committed — they can contain real credentials. Use the
  `.example` files as templates instead.

## Submitting a pull request

1. Fork the repository and create a branch for your change.
2. Make sure `uv sync` succeeds and the app starts locally.
3. Open a pull request describing the change and how you tested it.

## Reporting issues

Please include:
- what you expected vs. what happened
- relevant parts of your `routes.json`/`config.json` with secrets
  redacted
- app logs around the failure, if available
