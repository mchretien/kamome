# Contributing to kamome

Thanks for helping! A few rules keep the project healthy and legal.

## Ground rules

- **No sources, ever.** Code, tests, fixtures, docs and examples must not
  name, link or recommend any real manga source or extension repository. Tests
  use synthetic data ("Sample Saga", `example.org`).
- **No secrets in the repo.** `./data/` is ignored; never commit a real address,
  password, key or `.env`.
- **No network in tests.** External services (Suwayomi, MangaDex, SMTP, KCC)
  sit behind small interfaces and are faked in `tests/fakes.py`.

## Setup

Everything runs in containers; you only need Docker.

```bash
docker compose -f compose.dev.yaml run --rm dev uv sync          # dependencies
docker compose -f compose.dev.yaml run --rm dev uv run pytest -q  # tests
docker compose up -d --build                                     # run the app
```

## Before opening a pull request

```bash
docker compose -f compose.dev.yaml run --rm dev sh -c \
  "uv run ruff format . && uv run ruff check . && uv run mypy && uv run pytest -q"
```

CI runs the same checks plus a multi-arch Docker build.

## Code layout

| Folder | Role |
|---|---|
| `src/kamome/domain/` | Pure rules: query parser, volume mapping, routing, subscriptions. No I/O. |
| `src/kamome/adapters/` | Suwayomi, MangaDex, KCC, SMTP, CBZ, crypto. |
| `src/kamome/services/` | Use cases: pipeline, jobs, library, subscriptions, settings, auth. |
| `src/kamome/web/` | FastAPI routes, Jinja2 templates, i18n, static files. |
| `src/kamome/worker/` | Job worker and subscription scheduler. |
| `src/kamome/db/` | SQLAlchemy models and Alembic migrations. |

## Conventions

- Python 3.13, strict mypy, ruff (lint + format).
- Schema changes go through a new Alembic migration; a test checks that models
  and migrations match.
- User-facing text goes through `web/i18n/{en,fr}.json`; both files must have
  the same keys (tested).
- No inline JavaScript or styles: the Content-Security-Policy forbids them.
  Put behaviour in `web/static/js/`.
- Logs are structured (`structlog`) and never contain secrets or e-mail bodies.
- Larger design choices get a short ADR in `docs/adr/`.

## Commit messages

Imperative mood, a short subject line, and a body explaining *why* when it is
not obvious.
