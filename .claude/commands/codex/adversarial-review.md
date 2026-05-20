---
description: Ask Codex to challenge the architecture/design — be deliberately critical.
argument-hint: "<path or topic>"
allowed-tools: Bash(.venv/bin/sb codex adversarial-review *)
---

# /codex:adversarial-review

Run an *adversarial* design review against the given target with OpenAI Codex.
Codex is prompted to look for hidden coupling, missing invariants, race
conditions, scalability holes, and trust-boundary issues — not polite
suggestions.

## Run

!`.venv/bin/sb codex adversarial-review $ARGUMENTS`

## After the call

- Group findings by severity (architecture > concurrency > scale > nits).
- For each finding, state the concrete failure mode (what breaks, when).
- End with the single highest-leverage change Codex recommended.
- If a finding contradicts the project's existing convention, flag it as
  "needs human decision" rather than silently endorsing it.
