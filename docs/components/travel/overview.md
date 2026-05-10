# Travel

`sb travel` is the domain-specific travel planning surface in SecondBrain.

## Purpose

- answer travel questions
- run unified planning over natural-language requests
- inspect goals, preferences, simulations, and route knowledge
- use cognitive and Antahkarana-backed travel flows when needed

## Current CLI Surface

```bash
sb travel ask "Best flights from DEL to GOI under 12000"
sb travel plan "Plan a weekend in Kyoto"
sb travel chat
sb travel cognitive
sb travel meditate
sb travel semantic
sb travel simulate
sb travel recommend
sb travel midway
sb travel goals
sb travel preferences
sb travel kg-seed
sb travel kg-query
sb travel maps-ground
sb travel evolve
```

Use `sb travel --help` and subcommand help for exact options and flags.

## What This Surface Covers

The current `sb travel` command group spans several related layers:

- direct travel Q&A and planning
- interactive travel chat
- cognitive multi-agent planning
- Antahkarana-backed travel flows
- stored goals and preferences
- simulations and recommendations
- knowledge-graph seeding/querying

## Implementation Pointers

Important package areas:

- `/opt/SecondBrain/brain/travel/`
- `/opt/SecondBrain/brain/travel/ota/`
- `/opt/SecondBrain/brain/travel/concierge/`
- `/opt/SecondBrain/brain/cli/travel.py`

## Operational Notes

- use `ask` for direct ranked travel recommendations
- use `plan` or `chat` for broader trip-planning workflows
- use `cognitive` and `meditate` when you explicitly want the richer reasoning layers
- use `simulate` and `recommend` after candidate plans already exist

## Related Docs

- [../../explanation/architecture.md](../../explanation/architecture.md)
- [../antahkarana/overview.md](../antahkarana/overview.md)
