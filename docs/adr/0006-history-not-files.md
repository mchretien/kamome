# 0006 · Keep the history, not the files; know mangas by source and URL

**Status:** accepted

## Context

kamome used to keep every EPUB in its Library (forever by default), and
Suwayomi kept every downloaded chapter as a CBZ. On a small server the disk
fills up, for files that are already on the e-reader. Everything was also
indexed by Suwayomi's internal manga id: when Suwayomi's database was lost in
production, those ids pointed at nothing, or at other mangas.

## Decision

- Once a job ends (done, failed or cancelled), the CBZ files of its chapters
  are deleted from Suwayomi (`deleteDownloadedChapters`), unless a waiting job
  needs them. A failure is only logged.
- An EPUB is deleted as soon as it is delivered (Kindle e-mail, Kobo Dropbox).
  One waiting for the browser is kept until 30 minutes after its first
  download, or `library.keep_hours` (6 h by default) at most.
- Library entries, deliveries and subscription chapters are never deleted:
  they are the history. `library_files.file_purged_at` says the file is gone.
- *Download* or *Send* on such an entry queues a normal job (same manga, kind,
  number, language) through `JobQueue.submit` and its dedupe. Chapter ids are
  found again from the chapter numbers, after a refresh from the source.
- Jobs, library entries and subscriptions also store the manga's source id and
  URL in the source. When an id no longer leads to that manga, kamome finds it
  again (Suwayomi's database, then a search of the source matched on the URL)
  and moves every table to the new id. They are filled in at startup for
  mangas Suwayomi still knows, not by the migration, which cannot count on
  Suwayomi being up.

## Consequences

- The disk holds only work in progress and books waiting for a download.
- Sending a book again costs a new download and conversion.
- A rebuild depends on the source still offering the chapters.
