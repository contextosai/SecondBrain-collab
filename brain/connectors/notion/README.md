# Notion Connector

Bidirectional sync between Notion workspaces and SecondBrain's local vault, event log, and memory graph.

Notion acts as the **human-friendly control plane and collaborative workspace**. SecondBrain's local vault remains the **canonical runtime and durable system of record**.

## Architecture

```
brain/connectors/notion/
  auth.py            — NotionAuth (integration token + future OAuth)
  client.py          — NotionRESTClient (httpx, rate-limited, all REST ops)
  models.py          — IngestItem dataclass
  mapper.py          — Notion API objects → SecondBrain typed entities
  markdown.py        — blocks_to_markdown() + markdown_to_blocks() (bidirectional)
  store.py           — NotionSyncStore (SQLite: content hashes, projection versions)
  policy.py          — NotionSyncPolicy (conflict resolution, allow/block lists, write guard)
  sync.py            — NotionSyncEngine (pull-index, round-trip, writeback, evidence)
  projector.py       — NotionProjector (publish artifacts to Notion pages)
  comments.py        — NotionCommentClient (read/insert, approval polling)
  files.py           — NotionFileClient (download file blocks, attach external URLs)
  webhook_server.py  — NotionWebhookServer (WSGI, HMAC-SHA256, event queue)
  commands.py        — sb notion CLI commands
```

## Authentication

### Internal integration (recommended for headless use)

1. Go to <https://www.notion.so/profile/integrations> and create a new integration.
2. Choose **Internal** type. Select the capabilities you need (read content is enough for pull-only).
3. Copy the integration secret and add it to `/opt/SecondBrain/.env`:

```bash
# /opt/SecondBrain/.env
NOTION_TOKEN=ntn_xxxxxxxxxxxx
```

Or export it in your shell session:

```bash
export NOTION_TOKEN="ntn_xxxxxxxxxxxx"
```

`NotionAuth.from_env()` checks `.env`, `.env.local`, and `~/.config/secondbrain/keys.env` in that order before falling back to the shell environment. Explicit shell variables always win (`override=False`).

4. In each Notion page or database you want to sync, click **Connect** → select your integration.

### Hosted MCP (OAuth, for interactive agent use)

Set `NOTION_MCP_TOKEN` to the OAuth bearer token obtained after connecting your workspace at <https://developers.notion.com/guides/mcp>. Enable `notion_remote` in your config:

```yaml
mcp_servers:
  - name: notion_remote
    enabled: true
    auth_token_env: NOTION_MCP_TOKEN
```

## Sync modes

### pull-index (default)

Incremental pull of pages modified since the last run. Uses a `last_edited_time` cursor stored in `ConnectorStateStore`.

```bash
sb notion sync
sb notion sync --mode pull --write-vault
sb notion sync --mode pull --no-write-vault --json
```

### selective round-trip

Pull specific pages by ID. Skips pages whose content hash is unchanged.

```bash
sb notion sync --mode round-trip --page-id <page-id> --page-id <page-id>
```

### project-writeback

Append local markdown to a Notion page. Requires `write_enabled=True` in policy.

```bash
# From a file
sb notion push <page-id> --file summary.md

# From stdin
echo "# Key findings\n\nResult A." | sb notion push <page-id>
```

### append-evidence

Append-only blocks to a page without overwriting existing content. Use from Python:

```python
engine.append_evidence(page_id, "- Key finding: ...")
```

## Webhook receiver

Notion fires a POST when workspace content changes. The receiver validates the HMAC-SHA256 signature, enqueues the event, fetches fresh content, and calls your `on_change` handler.

```bash
export NOTION_WEBHOOK_SECRET="your-signing-secret"
sb notion webhook-serve --host 0.0.0.0 --port 8765
```

For programmatic use:

```python
from brain.connectors.notion.webhook_server import NotionWebhookServer
from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.store import NotionSyncStore
from brain.connectors.notion.auth import NotionAuth

server = NotionWebhookServer(
    signing_secret="your-signing-secret",
    rest_client=NotionRESTClient(NotionAuth.from_env()),
    sync_store=NotionSyncStore(db_path),
    on_change=lambda page_id, data: print(f"changed: {page_id}"),
)
server.start(host="127.0.0.1", port=8765)
```

Notion webhooks signal that something changed but do not include the changed content. The receiver fetches the latest page after each event.

## Python API

### Pull pages into the vault

```python
from brain.connectors.notion import NotionConnector  # legacy compat shim
from brain.connectors.state import ConnectorStateStore

state_store = ConnectorStateStore(settings.paths.state_dir / "connector_state.db")
connector = NotionConnector(
    token=os.environ["NOTION_TOKEN"],
    root_page_ids=settings.connectors.notion.root_pages,
    state_store=state_store,
)
items = connector.sync()
paths = connector.write_items_to_vault(items, settings.paths.vault)
```

Or use `NotionSyncEngine` directly for new code:

```python
from brain.connectors.notion.auth import NotionAuth
from brain.connectors.notion.sync import NotionSyncEngine
from brain.connectors.notion.policy import NotionSyncPolicy
from brain.connectors.notion.store import NotionSyncStore

engine = NotionSyncEngine(
    NotionAuth.from_env(),
    state_store=state_store,
    sync_store=NotionSyncStore(db_path),
    policy=NotionSyncPolicy(max_pages_per_sync=200),
)
items = engine.pull_index()
```

### Publish an artifact to Notion

```python
from brain.connectors.notion.projector import NotionProjector
from brain.connectors.notion.client import NotionRESTClient
from brain.connectors.notion.policy import NotionSyncPolicy

client = NotionRESTClient(NotionAuth.from_env())
projector = NotionProjector(client, NotionSyncPolicy(write_enabled=True))

page_id = projector.create(
    parent_id="<parent-page-or-database-id>",
    title="Q3 Decision Log",
    content_md="## Decision\n\nWe chose approach A because ...",
)
```

### Approval flow via comments

```python
from brain.connectors.notion.comments import NotionCommentClient

comments = NotionCommentClient(client)
comments.create_comment(page_id, "Please review and reply ✅ approved to proceed.")
approved = comments.await_approval(page_id, timeout_s=3600, poll_interval_s=30)
```

### Query a database

```python
rows = client.query_data_source(
    data_source_id="<data-source-id>",
    filter={"property": "Status", "select": {"equals": "Ready"}},
    sorts=[{"property": "Due", "direction": "ascending"}],
)
```

## Conflict resolution

`NotionSyncPolicy` controls what happens when local and remote content diverge:

| Mode | Behaviour |
|---|---|
| `NOTION_WINS` (default) | Notion is authoritative; local state is overwritten |
| `LOCAL_WINS` | Local vault content takes precedence |
| `MERGE` | Not yet implemented; raises `NotImplementedError` |
| `MANUAL` | Raises `ValueError`; human must choose |

```python
from brain.connectors.notion.policy import NotionSyncPolicy, ConflictResolution

policy = NotionSyncPolicy(
    conflict_resolution=ConflictResolution.LOCAL_WINS,
    allow_page_ids=["page-id-1", "page-id-2"],  # restrict to specific pages
    block_page_ids=["draft-page-id"],            # always exclude
    write_enabled=True,                          # required for any push
)
```

## Rate limits

Notion enforces **3 requests per second** per integration. `NotionRESTClient` enforces this with a token-bucket throttle and retries on `429` with the `Retry-After` header.

## Sync state

Two stores track sync state:

- **`ConnectorStateStore`** (`connector_state.db`) — `last_edited_time` cursor for incremental pull.
- **`NotionSyncStore`** (`notion_sync.db`) — per-page content hash + projection version for change detection.

```bash
sb notion status           # show tracked pages
sb notion status --json    # machine-readable
```

## Chat REPL integration (`sb chat`)

Notion tools are available inside the `sb chat` REPL and agentic harness. Enable the `"notion"` toolset in your agent config and set `integrations.notion_enabled = true` in settings.

Five tools are registered:

| Tool | Access | Description |
|---|---|---|
| `notion_search` | read | Full-text search across pages and databases |
| `notion_get_page` | read | Retrieve a page with content rendered as Markdown |
| `notion_query_database` | read | Filter/sort rows in a Notion database |
| `notion_push_page` | **write** | Append Markdown content to an existing page |
| `notion_add_comment` | **write** | Add a comment to a page |

Write tools (`notion_push_page`, `notion_add_comment`) additionally require `integrations.notion_write_enabled = true`.

Example session:

```
sb chat --toolsets notion
> Search Notion for "Q3 decisions"
> Get page abc-123
> Add a comment to page abc-123 saying "Reviewed and approved"
```

The toolset is registered in `brain/agent/toolsets/notion_ext.py` and gated in `brain/agent/tools.py` via `_tool_disabled_reason` — all five tools are disabled when `notion_enabled = false`.

## Smoke test

```bash
# Pull (requires NOTION_TOKEN):
NOTION_TOKEN=ntn_xxx sb notion sync --no-write-vault --json | python3 -m json.tool

# Status (no token required once synced):
sb notion status
```

## Tests

```bash
.venv/bin/python -m pytest tests/connectors/notion/ -q
```

224 tests across: `test_auth`, `test_mapper`, `test_markdown`, `test_store`, `test_policy`, `test_sync`, `test_projector`, `test_comments`, `test_webhook`, `test_compat`, `test_toolset`.
