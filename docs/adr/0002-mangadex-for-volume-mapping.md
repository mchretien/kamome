# 0002 · MangaDex metadata, not AI, for chapter → volume mapping

**Status:** accepted

## Context

Sources list chapters, but readers want volumes ("tome 12"). Which chapters
belong to which volume is factual data that changes rarely. An LLM could guess
it, but guesses are unverifiable, non-deterministic and need an API key.

## Decision

Use the public MangaDex API (`/manga/{id}/aggregate`), with each manga linked
to one MangaDex title, chosen by title similarity:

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
- MangaDex often lags behind recent volumes (chapters uploaded before the
  volume came out keep no volume number). The owner can then define a volume
  by hand on the manga page ("volume 39 = chapters 401-410", table
  `volume_overrides`). Those ranges win over MangaDex for that manga only and
  also work without a MangaDex link; nothing is ever guessed on their behalf.
- Linking used to wait for the owner's click, yet the best suggestion was
  almost always right, so freshly opened mangas showed everything as "Hors
  tome". A manga is now linked on its own when the best match is clear (score
  at least 0.85 and no tie with another title), flagged as automatic on the
  page. The owner can confirm, change or remove it; once removed it is never
  linked again on its own (table `mangadex_optouts`).
