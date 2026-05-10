# Research & Competitive Intelligence Module

Local-first research workflows for zero-effort learning.

## Workflows

### Daily "What Matters" Brief

Scans configured sources (RSS, URLs, local docs), clusters findings by charter relevance, and produces exactly 5 actionable bullets with competitive intelligence delta tracking.

```bash
# Using configured defaults
sb research brief --daily

# Custom sources and charters
sb research brief --sources "https://feed.example.com/rss,vault/00_inbox" \
    --charter agents --charter privacy

# Specific date, JSON output
sb research brief --date 2025-06-15 --json
```

Output: `vault/05_playbooks/briefs/YYYY-MM-DD-what-matters.md`

### Paper-to-Prototype

Analyzes a paper or blog post and produces core algorithm extraction, stack fit analysis, spike plan, and optional starter scaffold.

```bash
# Analyze a paper
sb research prototype https://example.com/paper.pdf --name my-spike

# With scaffold generation
sb research prototype paper.md --scaffold

# JSON output
sb research prototype https://arxiv.org/abs/1234 --json
```

Output:
- Analysis: `vault/05_playbooks/prototypes/<slug>.md`
- Scaffold: `experiments/spikes/<slug>/` (with `--scaffold`)

## Configuration

Add to `~/.config/secondbrain/config.yaml`:

```yaml
research:
  sources:
    - "https://feeds.example.com/ai.rss"
    - "vault/00_inbox"
  charters:
    - agents
    - eval
    - martech
    - travel tech
    - privacy
  max_items_per_run: 25
  enable_web: true
  briefs_dir: vault/05_playbooks/briefs
  prototypes_dir: vault/05_playbooks/prototypes
  spikes_dir: experiments/spikes
```

## Smoke Tests

```bash
# Brief with local sources
sb research brief --sources "vault/" --charter agents

# Prototype from local file
sb research prototype vault/00_inbox/some-note.md --name test-spike --scaffold

# Verify artifacts
ls vault/05_playbooks/briefs/
ls vault/05_playbooks/prototypes/
```
