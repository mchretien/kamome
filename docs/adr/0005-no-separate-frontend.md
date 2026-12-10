# 0005 · Server-rendered HTML + HTMX, no separate frontend

**Status:** accepted

## Context

The UI is forms, lists and progress: search, a manga page, a few settings
pages. A SPA would add a second build, a JSON API to version, client-side state
and a larger attack surface.

## Decision

FastAPI renders Jinja2 templates; HTMX adds partial updates (search results per
source, job progress). Tailwind CSS is compiled at image build time. JavaScript
is limited to small static files (passkeys, volume picker, service worker): no
inline scripts, so the Content-Security-Policy stays strict (`script-src 'self'`).

## Consequences

- One language, one deployable, pages that work without JavaScript for the
  essentials (forms post normally; HTMX enhances).
- i18n is a simple dictionary per language used by the templates.
- Very rich client interactions would be harder; none are needed so far.
- The PWA (manifest, service worker, offline page) still works: it only caches
  static assets, never private pages.
