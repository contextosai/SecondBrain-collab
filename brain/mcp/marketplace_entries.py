"""Curated SecondBrain-compatible MCP marketplace entries."""

from __future__ import annotations

from .marketplace_types import (
    MarketplaceEntry,
    remote_http_config_template,
    stdio_config_template,
)


REGISTRY: list[MarketplaceEntry] = [
    MarketplaceEntry(
        id="github",
        name="GitHub MCP Server",
        description="Full GitHub API access: repos, issues, PRs, code search, actions. "
        "Essential for software teams using SecondBrain as a dev copilot.",
        category="development",
        author="github",
        trust="trusted",
        tags=["git", "code", "issues", "prs", "cicd"],
        homepage="https://github.com/github/github-mcp-server",
        install={"docker": "docker pull ghcr.io/github/github-mcp-server"},
        config_template={
            "server_id": "github",
            "name": "github",
            "transport": "docker",
            "image": "ghcr.io/github/github-mcp-server",
            "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
        },
        secondbrain_notes=(
            "Use `sb mcp marketplace configure github` to scaffold the config. "
            "Requires a GitHub personal access token with repo + read:org scopes."
        ),
    ),
    MarketplaceEntry(
        id="filesystem",
        name="Filesystem MCP Server",
        description="Secure read/write access to local files and directories. "
        "Used by SecondBrain's vault ingestion and context compilation.",
        category="knowledge",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["files", "local", "vault", "read", "write"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
        install={"npm": "npx @modelcontextprotocol/server-filesystem"},
        config_template=stdio_config_template(
            server_id="filesystem",
            command="npx",
            args=["@modelcontextprotocol/server-filesystem", "${VAULT_PATH}"],
        ),
        secondbrain_notes=(
            "Point VAULT_PATH at your SecondBrain vault/ directory. "
            "SecondBrain's read-only policy applies; set trust=cautious for write tools."
        ),
    ),
    MarketplaceEntry(
        id="brave-search",
        name="Brave Search MCP Server",
        description="Web and local search via Brave Search API. "
        "Powers SecondBrain's web-mode in sb chat.",
        category="search",
        author="brave",
        trust="trusted",
        tags=["web", "search", "internet", "rag"],
        homepage="https://github.com/brave/brave-search-mcp-server",
        install={"npm": "npx -y @brave/brave-search-mcp-server --transport stdio"},
        config_template=stdio_config_template(
            server_id="brave-search",
            command="npx",
            args=["-y", "@brave/brave-search-mcp-server", "--transport", "stdio"],
            env={"BRAVE_API_KEY": "${BRAVE_API_KEY}"},
        ),
        secondbrain_notes=(
            "Requires a Brave Search API key. Prefer the official Brave package over the "
            "archived MCP reference server."
        ),
    ),
    MarketplaceEntry(
        id="fetch",
        name="Fetch MCP Server",
        description="Fetch web pages and convert HTML to markdown for compact agent context. "
        "Useful for one-off ingestion, source review, and grounded research.",
        category="knowledge",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["web", "fetch", "markdown", "ingest", "research"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/fetch",
        install={"uv": "uvx mcp-server-fetch"},
        config_template=stdio_config_template(
            server_id="fetch",
            command="uvx",
            args=["mcp-server-fetch"],
            env={"PYTHONIOENCODING": "utf-8"},
        ),
        secondbrain_notes=(
            "Good default for turning trusted URLs into concise markdown before "
            "`sb ingest` or `sb mcp compile-resource` workflows."
        ),
    ),
    MarketplaceEntry(
        id="context7",
        name="Context7 MCP Server",
        description="Up-to-date, version-specific library documentation and code examples. "
        "Reduces stale framework/API answers during coding sessions.",
        category="development",
        author="upstash",
        trust="cautious",
        tags=["docs", "developer", "libraries", "frameworks", "coding"],
        homepage="https://github.com/upstash/context7",
        docs="https://context7.com",
        install={"npm": "npx -y @upstash/context7-mcp --api-key <CONTEXT7_API_KEY>"},
        config_template=stdio_config_template(
            server_id="context7",
            command="npx",
            args=["-y", "@upstash/context7-mcp", "--api-key", "${CONTEXT7_API_KEY}"],
        ),
        secondbrain_notes=(
            "Use for current package docs before code generation. Keep it cautious because "
            "retrieved third-party docs are external context, not local truth."
        ),
    ),
    MarketplaceEntry(
        id="postgres",
        name="PostgreSQL MCP Server",
        description="Read-only SQL access to PostgreSQL databases. "
        "Complements SecondBrain's ExecutionGuard for structured data analysis.",
        category="data",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["sql", "database", "analytics", "postgres"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/postgres",
        install={"npm": "npx @modelcontextprotocol/server-postgres"},
        config_template=stdio_config_template(
            server_id="postgres",
            command="npx",
            args=["@modelcontextprotocol/server-postgres", "${DATABASE_URL}"],
        ),
        secondbrain_notes=(
            "SecondBrain's ExecutionGuard wraps every query with anomaly detection. "
            "Use `sb data-agent ask` to query via the full governance pipeline."
        ),
    ),
    MarketplaceEntry(
        id="sqlite",
        name="SQLite MCP Server",
        description="Local SQLite database access with schema inspection. "
        "Works directly with SecondBrain's state databases.",
        category="data",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["sql", "sqlite", "local", "analytics"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/sqlite",
        install={"npm": "npx @modelcontextprotocol/server-sqlite"},
        config_template=stdio_config_template(
            server_id="sqlite",
            command="npx",
            args=["@modelcontextprotocol/server-sqlite", "${DB_PATH}"],
        ),
        secondbrain_notes=(
            "Point DB_PATH at ~/.secondbrain/state/runtime.db or your SB_STATE_DIR runtime DB. "
            "Use read-only mode: SecondBrain's event tables are append-only."
        ),
    ),
    MarketplaceEntry(
        id="supabase",
        name="Supabase MCP Server",
        description="Project-scoped Supabase access for tables, migrations, logs, advisors, "
        "Edge Functions, generated types, and Supabase docs.",
        category="data",
        author="supabase",
        trust="cautious",
        tags=["supabase", "postgres", "database", "logs", "docs"],
        homepage="https://supabase.com/mcp",
        docs="https://supabase.com/docs/guides/getting-started/mcp",
        install={"http": "https://mcp.supabase.com/mcp?project_ref=<project>&read_only=true"},
        config_template=remote_http_config_template(
            server_id="supabase",
            url="https://mcp.supabase.com/mcp?project_ref=${SUPABASE_PROJECT_REF}&read_only=true",
            auth_token_env="SUPABASE_ACCESS_TOKEN",
            require_approval=[
                "apply_migration",
                "execute_sql",
                "deploy_edge_function",
                "create*",
                "update*",
                "delete*",
                "pause*",
                "restore*",
            ],
        ),
        secondbrain_notes=(
            "Keep `read_only=true` and scope to one project by default. Do not point this at "
            "production data unless the workspace policy explicitly allows it."
        ),
    ),
    MarketplaceEntry(
        id="neon",
        name="Neon MCP Server",
        description="Neon Postgres project, branch, schema, SQL, and migration workflows. "
        "Useful for branch-based database changes during app development.",
        category="data",
        author="neon",
        trust="cautious",
        tags=["neon", "postgres", "database", "branches", "migrations"],
        homepage="https://neon.com/docs/ai/neon-mcp-server",
        install={"http": "https://mcp.neon.tech/mcp"},
        config_template=remote_http_config_template(
            server_id="neon",
            url="https://mcp.neon.tech/mcp",
            auth_token_env="NEON_API_KEY",
            require_approval=[
                "run_sql",
                "run_sql_transaction",
                "prepare_database_migration",
                "complete_database_migration",
                "create*",
                "delete*",
                "reset*",
            ],
        ),
        secondbrain_notes=(
            "Use for development and test Neon projects. Prefer branch workflows and review "
            "schema-affecting tools before execution."
        ),
    ),
    MarketplaceEntry(
        id="slack",
        name="Slack MCP Server",
        description="Read messages, post replies, search channels in Slack. "
        "Pairs with SecondBrain's capture pipeline for meeting notes.",
        category="communication",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["slack", "messaging", "team", "capture"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/slack",
        install={"npm": "npx @modelcontextprotocol/server-slack"},
        config_template=stdio_config_template(
            server_id="slack",
            command="npx",
            args=["@modelcontextprotocol/server-slack"],
            env={
                "SLACK_BOT_TOKEN": "${SLACK_BOT_TOKEN}",
                "SLACK_TEAM_ID": "${SLACK_TEAM_ID}",
            },
        ),
        secondbrain_notes=(
            "Slack messages can be ingested into your vault via `sb ingest`. "
            "SecondBrain's approval gate applies to any post/reply operations."
        ),
    ),
    MarketplaceEntry(
        id="notion",
        name="Notion MCP Server",
        description="Read and write Notion pages, databases, and blocks. "
        "SecondBrain has a built-in Notion toolset; this adds MCP-layer access.",
        category="productivity",
        author="modelcontextprotocol",
        trust="trusted",
        tags=["notion", "notes", "knowledge", "databases"],
        homepage="https://github.com/modelcontextprotocol/servers",
        install={"npm": "npx @modelcontextprotocol/server-notion"},
        config_template=stdio_config_template(
            server_id="notion",
            command="npx",
            args=["@modelcontextprotocol/server-notion"],
            env={"NOTION_API_KEY": "${NOTION_API_KEY}"},
        ),
        secondbrain_notes=(
            "SecondBrain also has a native Notion toolset (`notion_search`, `notion_get_page`). "
            "The MCP layer adds richer block-level access."
        ),
    ),
    MarketplaceEntry(
        id="puppeteer",
        name="Puppeteer MCP Server",
        description="Browser automation: screenshot, navigate, click, and fill forms. "
        "Used by SecondBrain's browser connector for dashboard capture.",
        category="infrastructure",
        author="modelcontextprotocol",
        trust="cautious",
        tags=["browser", "automation", "scraping", "screenshots"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/puppeteer",
        install={"npm": "npx @modelcontextprotocol/server-puppeteer"},
        config_template=stdio_config_template(
            server_id="puppeteer",
            command="npx",
            args=["@modelcontextprotocol/server-puppeteer"],
        ),
        secondbrain_notes=(
            "Marked cautious: browser automation can trigger unintended actions. "
            "Prefer Playwright MCP for new browser automation work."
        ),
    ),
    MarketplaceEntry(
        id="playwright",
        name="Playwright MCP Server",
        description="Browser automation through structured accessibility snapshots. "
        "Useful for local UI QA, bug reproduction, screenshots, and form workflows.",
        category="infrastructure",
        author="microsoft",
        trust="cautious",
        tags=["browser", "automation", "testing", "screenshots", "frontend"],
        homepage="https://github.com/microsoft/playwright-mcp",
        docs="https://playwright.dev/docs/getting-started-mcp",
        install={"npm": "npx @playwright/mcp@latest"},
        config_template=stdio_config_template(
            server_id="playwright",
            command="npx",
            args=["@playwright/mcp@latest", "--isolated"],
        ),
        secondbrain_notes=(
            "Use `--isolated` by default so browser state does not silently persist across "
            "agent sessions. Require approval for mutating browser actions."
        ),
    ),
    MarketplaceEntry(
        id="sentry",
        name="Sentry MCP Server",
        description="Query Sentry issues, events, and performance traces. "
        "Integrates with SecondBrain's connector for incident briefings.",
        category="development",
        author="getsentry",
        trust="trusted",
        tags=["sentry", "errors", "monitoring", "incidents"],
        homepage="https://github.com/getsentry/sentry-mcp",
        install={"pip": "pip install sentry-mcp"},
        config_template=stdio_config_template(
            server_id="sentry",
            command="python",
            args=["-m", "sentry_mcp"],
            env={"SENTRY_AUTH_TOKEN": "${SENTRY_AUTH_TOKEN}"},
        ),
        secondbrain_notes=(
            "Use `sb brief 'I have an incident call in 5 minutes'` to pull "
            "recent Sentry issues into your pre-call briefing context."
        ),
    ),
    MarketplaceEntry(
        id="grafana",
        name="Grafana MCP Server",
        description="Query metrics and logs, search dashboards, manage alerts, work with "
        "Grafana Incident/OnCall, and generate deep links.",
        category="infrastructure",
        author="grafana",
        trust="cautious",
        tags=["grafana", "observability", "metrics", "logs", "alerts"],
        homepage="https://github.com/grafana/mcp-grafana",
        docs="https://grafana.com/docs/grafana/latest/developer-resources/mcp/",
        install={"uv": "uvx mcp-grafana"},
        config_template=stdio_config_template(
            server_id="grafana",
            command="uvx",
            args=["mcp-grafana"],
            env={
                "GRAFANA_URL": "${GRAFANA_URL}",
                "GRAFANA_SERVICE_ACCOUNT_TOKEN": "${GRAFANA_SERVICE_ACCOUNT_TOKEN}",
            },
        ),
        secondbrain_notes=(
            "Use service-account scopes that match the enabled tools. Dashboard, alert, and "
            "incident mutations should stay behind approval."
        ),
    ),
    MarketplaceEntry(
        id="linear",
        name="Linear MCP Server",
        description="Query and update Linear issues, cycles, and projects. "
        "Pairs with SecondBrain's task subsystem for sprint context.",
        category="productivity",
        author="linear",
        trust="trusted",
        tags=["linear", "issues", "sprints", "projects", "tasks"],
        homepage="https://linear.app/changelog/2025-01-mcp",
        install={"npm": "npx linear-mcp"},
        config_template=stdio_config_template(
            server_id="linear",
            command="npx",
            args=["linear-mcp"],
            env={"LINEAR_API_KEY": "${LINEAR_API_KEY}"},
        ),
        secondbrain_notes=(
            "Linear issues can feed SecondBrain's open-loops tracker. "
            "Use `sb tasks list` to see cross-source task aggregation."
        ),
    ),
    MarketplaceEntry(
        id="git",
        name="Git MCP Server",
        description="Local Git repository status, diff, log, branch, and commit operations. "
        "Expose read-only tools first for codebase understanding.",
        category="development",
        author="modelcontextprotocol",
        trust="cautious",
        tags=["git", "repository", "diff", "history", "local"],
        homepage="https://github.com/modelcontextprotocol/servers/tree/main/src/git",
        install={"uv": "uvx mcp-server-git --repository <repo-path>"},
        config_template=stdio_config_template(
            server_id="git",
            command="uvx",
            args=["mcp-server-git", "--repository", "${REPO_PATH}"],
        ),
        secondbrain_notes=(
            "Start with status/diff/log tools and deny init/commit/write operations unless an "
            "operator explicitly enables them for a trusted workspace."
        ),
    ),
    MarketplaceEntry(
        id="figma",
        name="Figma MCP Server",
        description="Design-to-code context from Figma plus selected design and canvas workflows. "
        "Useful for UI implementation against real design files.",
        category="productivity",
        author="figma",
        trust="cautious",
        tags=["figma", "design", "ui", "handoff", "components"],
        homepage="https://www.figma.com/dev-mode/",
        docs="https://help.figma.com/hc/en-us/articles/32132100833559-Guide-to-the-Figma-MCP-server",
        install={"npm": "npx -y mcp-remote https://mcp.figma.com/mcp"},
        config_template=stdio_config_template(
            server_id="figma",
            command="npx",
            args=["-y", "mcp-remote", "https://mcp.figma.com/mcp"],
        ),
        secondbrain_notes=(
            "The remote server uses Figma authorization. Treat generated design changes and "
            "canvas writes as external side effects requiring approval."
        ),
    ),
    MarketplaceEntry(
        id="atlassian-rovo",
        name="Atlassian Rovo MCP Server",
        description="Cloud-hosted Jira, Confluence, and Compass context with read/write "
        "operations through Atlassian's permission model.",
        category="productivity",
        author="atlassian",
        trust="cautious",
        tags=["jira", "confluence", "compass", "tasks", "docs"],
        homepage="https://www.atlassian.com/platform/remote-mcp-server",
        docs="https://support.atlassian.com/atlassian-rovo-mcp-server/docs/getting-started-with-the-atlassian-remote-mcp-server/",
        install={"npm": "npx -y mcp-remote https://mcp.atlassian.com/v1/mcp"},
        config_template=stdio_config_template(
            server_id="atlassian-rovo",
            command="npx",
            args=["-y", "mcp-remote", "https://mcp.atlassian.com/v1/mcp"],
        ),
        secondbrain_notes=(
            "Use least-privilege Atlassian access and require approval for create/update/delete "
            "issue, page, and bulk content operations."
        ),
    ),
    MarketplaceEntry(
        id="firecrawl",
        name="Firecrawl MCP Server",
        description="Search, scrape, crawl, and extract structured web data through Firecrawl. "
        "Useful when Brave search snippets are not enough.",
        category="search",
        author="firecrawl",
        trust="cautious",
        tags=["web", "scraping", "crawl", "research", "extract"],
        homepage="https://github.com/firecrawl/firecrawl-mcp-server",
        docs="https://docs.firecrawl.dev/mcp-server",
        install={"npm": "FIRECRAWL_API_KEY=<key> npx -y firecrawl-mcp"},
        config_template=stdio_config_template(
            server_id="firecrawl",
            command="npx",
            args=["-y", "firecrawl-mcp"],
            env={"FIRECRAWL_API_KEY": "${FIRECRAWL_API_KEY}"},
        ),
        secondbrain_notes=(
            "Good for explicit web capture and extraction. Keep crawl depth and batch limits "
            "low unless the operator approves a larger research job."
        ),
    ),
    MarketplaceEntry(
        id="docker-mcp-gateway",
        name="Docker MCP Gateway",
        description="Containerized gateway over Docker's curated MCP Catalog. "
        "Runs selected MCP servers in isolated containers with profile-based control.",
        category="infrastructure",
        author="docker",
        trust="cautious",
        tags=["docker", "catalog", "gateway", "containers", "sandbox"],
        homepage="https://docs.docker.com/ai/mcp-catalog-and-toolkit/catalog/",
        docs="https://docs.docker.com/ai/mcp-catalog-and-toolkit/mcp-gateway/",
        install={"docker": "docker mcp gateway run"},
        config_template=stdio_config_template(
            server_id="docker-mcp-gateway",
            command="docker",
            args=["mcp", "gateway", "run"],
        ),
        secondbrain_notes=(
            "Use Docker profiles to curate exactly which catalog servers are visible. "
            "Keep SecondBrain governance in front of the gateway and avoid enabling all servers."
        ),
    ),
]
