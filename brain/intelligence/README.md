# Intelligence Subsystem (`brain/intelligence`)

SecondBrain's intelligence layer adds cross-session synthesis and learning loops on top of memory.

## What It Does

- Synthesizes recurring patterns into `Insight` records (`Dreamer`)
- Detects recurring unresolved/blocker signals as `gap` insights (`Dreamer`)
- Stores/edit/searches insights with dedup + audit logging (`InsightStore`)
- Captures user corrections/tips as `FeedbackRecord` entries (`FeedbackStore`)
- Derives reusable strategy rules from feedback (`MetaCognition`)
- Injects strategy tips + cross-session insights into runtime prompts (`IntelligenceContext`)
- Queues and processes autonomous research tasks (`ResearchQueueStore`, `AutonomousResearchLearner`)
- Generates proactive operational notes (`ChiefOfStaff`)

## Runtime Flow

1. `sb brain dream` scans recent episodic memory and proposes/persists insights.
2. `InsightStore.search()` ranks relevant insights using SQLite FTS (`insights_fts`).
3. `AgentRunner` requests query-aware insights each turn via `IntelligenceContext.get_insights(query)`.
4. `MetaCognition.get_active_tips(query)` deduplicates and relevance-ranks strategy tips (with fallback global tips).
5. `PromptComposer` injects:
   - `[LEARNED ADJUSTMENTS]`
   - `[CROSS-SESSION INSIGHTS]`
6. User feedback is recorded with `sb brain feedback`, then transformed into rules with `sb brain evolve`.
7. Assistant uncertainty can auto-enqueue research tasks; queue runners generate Knowledge Patch markdown files.
8. `ChiefOfStaff` scans due tasks, open loops, and queue backlog to propose proactive notes.

When `sb brain dream` returns no candidates, the JSON output includes a `diagnostics.reason` field explaining why (for example: insufficient cross-session data, no entities, or no episodes in the lookback window).

## CLI

```bash
# Discover cross-session patterns
sb brain dream --lookback-days 30 --json

# Review highest-value insights
sb brain insights --status active --limit 20

# Query insight relevance for current problem space
sb brain insights --query "deployment rollback" --limit 10

# Record a correction or tip
sb brain feedback "file search" "exclude hidden directories" --type correction

# Convert unapplied feedback into reusable strategy adjustments
sb brain evolve --json

# Autonomous research queue
sb brain research-queue enqueue "oauth callback mismatch" --query "why callback mismatch in staging" --json
sb brain research-queue list --status pending --json
sb brain research-queue run --max-items 3 --json

# Proactive chief-of-staff notes
sb brain chief run --dry-run --json
sb brain chief list --status active --json

# Chat REPL in-session demo controls
/brain demo
/brain enqueue "updated_at migration mismatch" --query "why updated_at missing" --json
/brain queue --json
/brain run --dry-run --json
/brain chief --dry-run --json
/brain dream --dry-run --json
/brain insights --query "migration updated_at" --json
```

## Key Files

- `/opt/SecondBrain/brain/intelligence/dreamer.py`
- `/opt/SecondBrain/brain/intelligence/insight_store.py`
- `/opt/SecondBrain/brain/intelligence/feedback_store.py`
- `/opt/SecondBrain/brain/intelligence/meta.py`
- `/opt/SecondBrain/brain/intelligence/autonomous.py`
- `/opt/SecondBrain/brain/intelligence/chief.py`
- `/opt/SecondBrain/brain/agent_runtime/runner.py`
