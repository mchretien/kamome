# 0004 · Passkeys rather than passwords or SMS

**Status:** accepted

## Context

The instance can be exposed on the internet and holds an SMTP password. There
is a single owner. Passwords get reused and phished; SMS costs money and is
weak; running an identity provider is overkill.

## Decision

- WebAuthn passkeys (via `webauthn`) are the login method. The first passkey is
  registered with a one-time setup code printed in the logs.
- Magic links by e-mail are the fallback once SMTP is configured.
- `kamome reset-auth` (shell access to the container) revokes everything and
  prints a new setup code: whoever can run it already controls the server.
- Sessions are server-side, cookies are `HttpOnly`/`SameSite`, every form has
  a CSRF token, and sensitive endpoints are rate-limited.

## Consequences

- Nothing to steal or brute-force; phishing-resistant by design.
- Passkeys are bound to the domain: moving from localhost to a public domain
  requires registering a new passkey, documented in the README.
- Requires a secure context (localhost or HTTPS), which the deployment modes
  provide.
