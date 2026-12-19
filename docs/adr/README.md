# Architecture decision records

Short records of the choices that shape kamome: context, decision, consequences.

| # | Decision |
|---|----------|
| [0001](0001-suwayomi-as-engine.md) | Suwayomi-Server as the download engine |
| [0002](0002-mangadex-for-volume-mapping.md) | MangaDex metadata, not AI, for chapter → volume mapping |
| [0003](0003-sqlite.md) | SQLite rather than Postgres |
| [0004](0004-passkeys.md) | Passkeys rather than passwords or SMS |
| [0005](0005-no-separate-frontend.md) | Server-rendered HTML + HTMX, no separate frontend |
| [0006](0006-history-not-files.md) | Keep the history, not the files; know mangas by source and URL |
