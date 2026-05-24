# Demo Company Brain workspace

This directory is a minimal example workspace used by the Company Brain
tutorial and the regression suite. The files mirror the four kinds of
operating knowledge that the compiler + adapter understand:

- `processes/refund.md` — a typical playbook (`process` kind, `DOC` authority).
- `policies/security.md` — a hard rule (`policy` kind, `POLICY` authority).
- `decisions/0001-fastapi.md` — an ADR-style decision (`decision` kind,
  `ADR` authority).
- `open_loops/onboarding.md` — a tracked open loop (`open_loop` kind,
  `ISSUE` authority).

## Bootstrap

```bash
sb company-brain init demo \
  --name "Demo Co" \
  --root demo_vault/company_brain \
  --connectors file \
  --sensitivity-floor 1

# Optionally pull the legacy compile output into the substrate too:
sb company-brain compile demo_vault/company_brain --mirror-to-workspace demo

# Or ingest the directory directly through the shared parser + chunker:
sb company-brain ingest from-dir demo --glob "**/*.md" .
```

## Verify

```bash
sb company-brain answer demo "What is our refund process?"
sb company-brain context-build run demo --task "draft a refund policy update"
sb company-brain decisions list demo
```
