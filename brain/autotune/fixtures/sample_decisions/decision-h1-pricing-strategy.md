---
note_id: sample_decision_h1
note_type: decision
created_at: "2026-01-15T09:00:00Z"
topics:
  - pricing
  - go-to-market
  - bundling
---

# Decision: Tiered SaaS Pricing With Annual Discount

## Context

The product was launched with a single $29/month tier. Early customer
interviews revealed two distinct cohorts: hobbyist users who balk at
$29 but happily pay $9, and team users who would pay $99 for shared
seats and SSO but currently see no reason to.

## Decision

Adopt a three-tier structure: Hobby ($9/mo), Pro ($29/mo, unchanged),
and Team ($99/mo, billed per seat with a 5-seat minimum). Annual
prepay carries a 20% discount on every tier.

## Alternatives considered

- Stay single-tier and rely on usage-based add-ons. Rejected — usage
  metering takes 2–3 quarters to ship cleanly, and the price ceiling
  problem is immediate.
- Two tiers (Hobby + Pro) only. Rejected — leaves the team-features
  uplift on the table.

## Trade-offs

The 20% annual discount cuts ARR per converted user but materially
reduces churn-recovery cost and stabilizes the revenue forecast for
the next two quarters.
