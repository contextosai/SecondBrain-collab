# Security Policy

All production data exports must be approved by the security on-call before
being shared with any party — including internal teams without active need-to-know.

- Never paste customer secrets (API tokens, passwords, PII) into external tools.
- Production database snapshots leave the secure jump host only after a
  security review ticket is closed.
- Treat anonymisation as a defense-in-depth measure, not a substitute for review.
