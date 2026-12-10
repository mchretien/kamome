# 0003 · SQLite rather than Postgres

**Status:** accepted

## Context

kamome is single-owner, self-hosted, often on a NAS or a small VPS. Its data
is small: settings, a job queue, logs, library metadata, subscriptions, a cache.

## Decision

Use SQLite (WAL mode) through SQLAlchemy 2 async with aiosqlite, with Alembic
migrations applied at start-up. The job queue is a table, not a broker.

## Consequences

- Zero extra container, nothing to tune; a backup is a copy of `./data`.
- One writer at a time is plenty for one owner and one worker. Concurrent
  writes that can collide (cache refreshes) use upserts.
- Moving to Postgres later stays possible: the code uses SQLAlchemy Core/ORM,
  with dialect-specific code limited to the SQLite upsert.
