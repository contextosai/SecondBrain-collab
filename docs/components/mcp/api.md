# MCP API

SecondBrain ships a curated **MCP Marketplace** registry and CLI for discovering, searching, and configuring Model Context Protocol servers.

Marketplace entries are discovery aids, not execution authority. A server still
has to pass local zero-trust policy before it can run: reviewed command
allowlists for stdio, signed manifest metadata, sandbox profile, per-client
consent, capability policy, and quarantine/ban overrides.

## Marketplace CLI

```bash
sb mcp marketplace list                          # all servers
sb mcp marketplace list --category development   # filter by category
sb mcp marketplace list --trust trusted          # filter by trust level
sb mcp marketplace search "postgres"             # full-text search
sb mcp marketplace info github                   # detailed entry
sb mcp marketplace configure sqlite              # generate config snippet
```

## Python API

```python
from brain.mcp.marketplace import list_servers, search_servers, get_server

# List all trusted development servers
servers = list_servers(category="development", trust="trusted")

# Search across id, name, description, tags
results = search_servers("sql")

# Get a specific server
entry = get_server("github")
print(entry.name, entry.trust, entry.config_template)
```

## API Reference

::: brain.mcp.marketplace.MarketplaceEntry
    options:
      show_source: true
      members:
        - to_dict

::: brain.mcp.marketplace.list_servers
::: brain.mcp.marketplace.search_servers
::: brain.mcp.marketplace.get_server

## Registry

| ID | Category | Trust | Description |
|----|----------|-------|-------------|
| `github` | development | trusted | GitHub repos, PRs, issues, code search, and Actions |
| `filesystem` | knowledge | trusted | Local file read/write with configured roots |
| `brave-search` | search | trusted | Web, local, image, video, news, and LLM-context search via Brave |
| `fetch` | knowledge | trusted | URL fetch and HTML-to-markdown conversion |
| `context7` | development | cautious | Current library/framework documentation for coding agents |
| `postgres` | data | trusted | PostgreSQL query interface |
| `sqlite` | data | trusted | SQLite query interface |
| `supabase` | data | cautious | Project-scoped Supabase database, logs, advisors, and docs |
| `neon` | data | cautious | Neon Postgres projects, branches, schema, SQL, and migrations |
| `slack` | communication | trusted | Slack channel search, messages, and replies |
| `notion` | productivity | trusted | Notion pages, databases, and blocks |
| `puppeteer` | infrastructure | cautious | Legacy headless browser automation |
| `playwright` | infrastructure | cautious | Browser automation through Playwright accessibility snapshots |
| `sentry` | development | trusted | Sentry issues, events, and performance traces |
| `grafana` | infrastructure | cautious | Grafana metrics, logs, dashboards, alerts, incidents, and OnCall |
| `linear` | productivity | trusted | Linear issues, cycles, projects, and sprint context |
| `git` | development | cautious | Local Git status, diff, log, branch, and commit operations |
| `figma` | productivity | cautious | Figma design-to-code context and canvas workflows |
| `atlassian-rovo` | productivity | cautious | Jira, Confluence, and Compass context through Atlassian Rovo |
| `firecrawl` | search | cautious | Web search, scrape, crawl, and structured extraction |
| `docker-mcp-gateway` | infrastructure | cautious | Docker MCP Catalog gateway for curated containerized servers |
