# Marketer

`sb marketer` is the campaign-planning agent surface in SecondBrain.

## Purpose

- plan campaigns from short briefs
- evaluate briefs or existing campaign plans
- run deterministic demos for sanity checks

## Current CLI Surface

```bash
sb marketer plan "Alert users who searched BOM-DEL in last 7 days about a price drop."
sb marketer plan "Upsell experiences to recent hotel bookers." --json
sb marketer eval "Payment rescue for abandoned checkout." --simulate
sb marketer demo
```

Use `sb marketer --help` and subcommand help for exact options.

## Current Model

The marketer subsystem is organized around:

- CLI entrypoints in `/opt/SecondBrain/brain/cli/`
- orchestration in `/opt/SecondBrain/brain/marketing/orchestrator.py`
- wrapper/runtime entrypoints in `/opt/SecondBrain/brain/marketing/agent.py`
- typed contracts in `/opt/SecondBrain/brain/marketing/models.py`
- stage-specific agents under `/opt/SecondBrain/brain/marketing/agents/`

## Typical Workflow

### Plan

```bash
sb marketer plan "Launch a reactivation campaign for dormant users." --json
```

### Evaluate

```bash
sb marketer eval "Launch a reactivation campaign for dormant users." --simulate
```

### Demo

```bash
sb marketer demo
```

## Related Docs

- [../../explanation/architecture.md](../../explanation/architecture.md)
- [../../reference/cli.md](../../reference/cli.md)
