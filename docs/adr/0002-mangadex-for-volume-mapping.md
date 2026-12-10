# 0002 · MangaDex metadata, not AI, for chapter → volume mapping

**Status:** accepted

## Context

Sources list chapters, but readers want volumes ("tome 12"). Which chapters
belong to which volume is factual data that changes rarely. An LLM could guess
it, but guesses are unverifiable, non-deterministic and need an API key.

## Decision

Use the public MangaDex API (`/manga/{id}/aggregate`), with a manga linked once
by the owner (suggested by title similarity, confirmed by a click):

- per-language aggregates (the source language, then English) are merged; a
  chapter placed in two different volumes is left out rather than guessed;
- the all-languages aggregate fills the gaps by majority vote (upload counts),
  which matters for licensed series that have few chapters in any one language;
- outliers that would make volumes go backwards are set aside;
- a volume is "complete" only when no chapter between it and its neighbours is
  unassigned; whole-volume uploads ("Volume 5") are recognised as such.

Responses are cached in SQLite. The pure mapping lives in `domain/volumes.py`
and is tested on synthetic aggregates.

## Consequences

- Deterministic, explainable results: the page shows which chapters are
  missing or uncertain.
- No AI cost or key. An optional AI fallback for free-text parsing remains
  possible later behind its own interface.
- Depends on MangaDex data quality and availability; when it is down, chapters
  stay usable individually and volumes show as not mapped.
