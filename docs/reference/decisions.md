# Decision Namespaces

**Auto-generated from `brain.decisions.namespace.DECISION_NAMESPACES` via `sb docs decisions --write`. Do not hand-edit.**

Regenerate with `sb docs decisions --write` (or `make docs-reference`).

SecondBrain records typed decisions against a canonical key registry. Keys are dot-separated (`a.b.c`) and grouped by domain. Currently 78 keys across 8 namespaces.

Adding a new key requires updating `brain/decisions/namespace.py::DECISION_NAMESPACES` and regenerating this page (`make docs-reference`).

## `antahkarana`

5 keys.

- `antahkarana.buddhi.judgment`
- `antahkarana.buddhi.memo`
- `antahkarana.karma.outcome`
- `antahkarana.loop.completion`
- `antahkarana.viveka.gate`

## `company`

12 keys.

- `company.context.compilation`
- `company.context.injection`
- `company.knowledge.promotion`
- `company.knowledge.supersession`
- `company.retrieval.policy`
- `company.sensitivity.gate`
- `company.skill.approval`
- `company.skill.execution`
- `company.source.authority`
- `company.source.ingest`
- `company.workspace.create`
- `company.workspace.scope`

## `kernel`

9 keys.

- `kernel.budget.exceeded`
- `kernel.context.compilation`
- `kernel.memory.retrieval`
- `kernel.recovery.escalation`
- `kernel.recovery.reversal`
- `kernel.run.lifecycle`
- `kernel.safety.mode`
- `kernel.tool.dispatch`
- `kernel.tool.policy`

## `meeting`

6 keys.

- `meeting.action.extraction`
- `meeting.commitment.storage`
- `meeting.followup.detection`
- `meeting.owner.detection`
- `meeting.risk.detection`
- `meeting.summary.generation`

## `mkt`

12 keys.

- `mkt.audience.eligibility`
- `mkt.audience.segmentation`
- `mkt.budget.allocation`
- `mkt.campaign.channel`
- `mkt.campaign.timing`
- `mkt.content.variant`
- `mkt.context.injection`
- `mkt.guardrail.evaluation`
- `mkt.intent.classification`
- `mkt.offer.hold`
- `mkt.offer.value`
- `mkt.suppression.check`

## `platform`

6 keys.

- `platform.auth.access`
- `platform.cache.policy`
- `platform.feature.flag`
- `platform.model.selection`
- `platform.rate.limit`
- `platform.retry.strategy`

## `support`

20 keys.

- `support.chat.turn`
- `support.context.injection`
- `support.context.window`
- `support.escalation.routing`
- `support.intent.classification`
- `support.meeting.extract`
- `support.meeting.extractor`
- `support.meeting.followup`
- `support.meeting.notifier`
- `support.meeting.ping`
- `support.meeting.planner`
- `support.meeting.verifier`
- `support.memory.retrieval`
- `support.plan.selection`
- `support.reflection.trigger`
- `support.research.brief`
- `support.research.evaluation`
- `support.research.gate`
- `support.response.generation`
- `support.tool.dispatch`

## `travel`

8 keys.

- `travel.booking.gate`
- `travel.content.retrieval`
- `travel.context.compilation`
- `travel.context.injection`
- `travel.intent.classification`
- `travel.plan.composition`
- `travel.plan.execution`
- `travel.ranking.selection`

