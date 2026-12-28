# Contributing to Weaver

Thank you for your interest in contributing to Weaver! This document covers setting up a development environment and submitting changes.

> [!CAUTION]
> **Never commit real contacts.** Not in fixtures, tests, issues, screenshots or logs. Use invented people, `.example` domains and `555-01xx` phone numbers. See [tests/fixtures](tests/fixtures/README.md).

## Development Setup

### Prerequisites

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- Node.js 22
- Docker, only to build the image or test against Postgres

### Backend

```bash
git clone https://github.com/ethanriverpage/weaver.git
cd weaver
uv sync                      # creates .venv with runtime + dev dependencies
uv run uvicorn --factory app.main:create_app --reload   # migrates data/weaver.db on startup
```

### Console

```bash
cd frontend
npm ci
npm run dev                  # Vite dev server on :4173, proxying the API on :8000
npm run build                # what the API serves at /console
```

### Demo Data

```bash
WEAVER_GRAPH_TRANSPORT=fake uv run python scripts/seed_demo.py
```

This **wipes the local database** and fills it with invented people that exercise every screen. `WEAVER_GRAPH_TRANSPORT=fake` and `WEAVER_GOOGLE_TRANSPORT=fake` replace Microsoft and Google with in-memory accounts, so you don't need an app registration.

To retake the README's screenshots after a console change, build the console and run `uv run python scripts/screenshots.py`. It uses its own temporary database.

## Project Structure

```text
weaver/
├── app/                # FastAPI backend
│   ├── api/            # Routers
│   ├── core/           # Config, storage, security
│   ├── db/             # Tables and Alembic migrations
│   ├── schemas/        # Pydantic models
│   └── services/       # Importers, exporters, sync, CardDAV, reviews
├── frontend/           # The console (React + Vite)
├── docs/               # Documentation, published to the wiki
├── docker/             # Entrypoint and backup script
├── scripts/            # Demo data and diagnostics
└── tests/              # Backend and browser tests
```

[Architecture](docs/Architecture.md) explains how the pieces fit. [PRODUCT.md](PRODUCT.md) and [DESIGN.md](DESIGN.md) describe who the console is for and how it should look and read.

## Running Tests

```bash
uv run ruff check .          # lint
uv run pytest                # runs against a throwaway SQLite database, never data/weaver.db
cd frontend && npm test      # console unit tests
```

Set `WEAVER_TEST_DATABASE_URL=postgresql+psycopg://…` to run the backend tests against Postgres. Use an empty database: the tests clear it.

Browser tests drive the built console in Chromium, and a plain `pytest` skips them:

```bash
uv run playwright install chromium   # once
uv run pytest -m browser             # needs `npm run build` first
```

CI runs all of these on every pull request, and builds the Docker image.

## Common Changes

### An Endpoint or Schema

The console's API types are generated. After a change, run:

```bash
uv run python -m app.openapi         # writes frontend/openapi.json
cd frontend && npm run gen:api       # writes src/lib/api-schema.d.ts
```

### The Database

Edit `app/db/tables.py`, then draft a migration and check it by hand:

```bash
uv run alembic revision --autogenerate -m "what changed"
uv run python -m app.db upgrade
```

Migrations only move forward. Never edit one that has been released.

### A New Contact Source

Two-way sources implement the `Connector` protocol in `app/services/sync/engine.py`, which handles merging, conflicts and safety limits for them. `app/services/sync/google.py` is a good example.

### Documentation

Pages live in `docs/` and are copied to the wiki from there. See [docs/README.md](docs/README.md).

## Submitting Changes

1. **Fork the repository** and create a branch from `main`
2. **Make your changes**, with tests for new behavior
3. **Run the checks** above
4. **Open a pull request** that says what changed, why, and how to test it

### Pull Request Checklist

- [ ] Tests, lint and the console build pass
- [ ] API types are regenerated if the API changed
- [ ] Docs are updated if behavior or settings changed
- [ ] No real contacts, secrets or personal data

## Reporting Issues

Include what happened and what you expected, the steps to reproduce it, how you run Weaver, and the relevant lines of `docker compose logs weaver`. **Check the logs for names and addresses before you paste them.**

For security problems, follow [SECURITY.md](SECURITY.md) instead.

## License

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
