# 0001 · Suwayomi-Server as the download engine

**Status:** accepted

## Context

Finding a manga, listing its chapters and downloading pages means speaking to
many different websites, each with its own layout, rate limits and anti-bot
measures. Writing and maintaining scrapers is a project of its own and would tie
kamome to specific sources, which it must never ship or recommend.

## Decision

kamome delegates all of this to [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server),
run as a container next to the app. The owner adds their own extension
repository; kamome talks to Suwayomi through its GraphQL API (schema
introspected and committed in `adapters/suwayomi/schema.graphql`) and its REST
endpoint for CBZ files, behind a `SuwayomiGateway` protocol that tests replace
with a fake.

## Consequences

- kamome stays source-agnostic: no scraper code, no source names.
- One more container (and FlareSolverr for sites behind a JavaScript challenge),
  about 1 GB of memory.
- Suwayomi's behaviour becomes ours to absorb (slow first start, enqueue calls
  that time out although they worked, local source that cannot be downloaded).
  These quirks are handled in the adapter and documented there.
- The image version is pinned; upgrades are deliberate and re-checked against
  the committed schema.
