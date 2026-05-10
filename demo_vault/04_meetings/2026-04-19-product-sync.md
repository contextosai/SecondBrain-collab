# Product Sync — 2026-04-19

Attendees: Alice, Ben, Cara

## Summary

The team agreed that the best launch story is a local-first setup that works quickly with no paid API key.

## Notes

- Alice: we should make `make setup` produce a repo-local config so reviewers do not inherit someone else's home-directory state
- Ben: the demo should show ingest, context assembly, and one grounded answer
- Cara: we should keep the release examples deterministic and safe for public sharing

## Risks

- the current README still tries to explain too many subsystems at once
- the doctor flow is noisy when the configured state directory is not writable

## Action Items

- Alice to rewrite the quickstart around a portable local config
- Ben to verify the demo vault can be ingested end-to-end
- Cara to cut the roadmap to a realistic v0.1 scope
