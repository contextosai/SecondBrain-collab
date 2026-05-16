# Workforce Examples

These examples show how to author declarative AI workforces without enabling
live external integrations.

## Specs

`customer_success_scouts.yaml` is a local-only authoring example for reviewing
customer-facing projects, overdue commitments, risks, and reusable lessons. A
scheduled built-in version also lives in `ops/workforces/customer_success_scouts.yaml`.

Run it from a checkout:

```bash
sb workforce lint --path examples/workforce/customer_success_scouts.yaml
```

To try it as a local overlay, point a workforce registry path at this file in a
test, or place the same YAML shape under `~/.secondbrain/workforces/`. User
overlays override committed specs by `id`.

The example stays review-first:

- provider is `local`
- all roles are `write_capable: false`
- permission and approval modes are `ask`
- external sends, publishes, and connector calls are out of scope

## Example Outputs

Sample review-first outputs live under `outputs/`:

- `customer_success_scouts.md`
- `daily_operator_briefing.md`
- `context_gardeners.md`
- `quality_guardians.md`
- `integration_watchtower.md`
- `developer_shiproom.md`
- `solo_operator_agent_team.md`
- `x_agent_engineering_publisher.md`

See `docs/guides/workforce.md` for operator commands and
`docs/builders/workforce-specs.md` for developer implementation details.
