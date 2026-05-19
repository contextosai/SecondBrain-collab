# SecondBrain Integrations

This package provides local-first integrations that pull external service data
into SecondBrain's runtime SQLite database.  All data stays on your machine;
nothing is synced to the Obsidian vault or any cloud backend.

---

## Music Integration (`brain/integrations/music/`)

A local-first music preference subsystem.  Currently supports **Spotify** as a
provider.  Data is stored in the encrypted/sandboxed `runtime.db` and is
automatically surfaced to agents via context packs and kernel tools.

### Architecture

```
brain/integrations/music/
  models.py             Data models (MusicArtist, MusicTrack, MusicListeningEvent,
                        MusicProfileSnapshot, MusicProvider protocol)
  store.py              SQLite persistence layer (MusicStore)
  sync.py               Sync orchestration service (MusicSyncService)
  recommend.py          Deterministic recommendation engine (MusicRecommender)
  providers/
    spotify.py          Spotify Web API provider (SpotifyProvider)
```

**Integration points:**

| Layer              | File                                    | What it does                                      |
|--------------------|-----------------------------------------|---------------------------------------------------|
| Context packs      | `brain/context_packs/service.py`        | Injects top genres, vibe, artists, and podcast subs into shared v2 context packs |
| Kernel tool        | `brain/kernel/tools/local_platform.py`  | `music.recommend` tool usable by any agent         |
| Tool catalog       | `brain/kernel/tools/platform_catalog.py`| Tool schema registered as READ_ONLY                |
| Data Agent prompts | `brain/data_agent/prompt.py`            | Renders context-pack preferences for role-aware synthesis |

**Database schema:**
- `brain/db/migrations/runtime/003_music_tables.sql` — 8 tables (provider
  accounts, sync runs, artists, tracks, track-artists, listening events,
  top-item snapshots, profile snapshots)
- `brain/db/migrations/runtime/004_podcast_tables.sql` — 2 tables (podcast
  shows, podcast episodes)

---

### Setup: Step by Step

#### 1. Create a Spotify Developer App

1. Go to <https://developer.spotify.com/dashboard/>
2. Click **Create App**
3. When asked "Which API/SDKs are you planning to use?", select **Web API**
4. Set a Redirect URI of `http://127.0.0.1:8080/callback`
5. Note your **Client ID** and **Client Secret**

#### 2. Connect Spotify to SecondBrain

```bash
sb music connect spotify
```

You will be prompted for:
- Spotify Client ID
- Spotify Client Secret
- Redirect URI (defaults to `http://127.0.0.1:8080/callback`)

The CLI generates an authorization URL.  Open it in your browser, authorize,
then paste the `code` parameter from the redirect URL back into the terminal.

On success, OAuth tokens are stored in the runtime SQLite database.  They
auto-refresh silently and are **never** written to your Obsidian vault.

#### 3. Sync Your Listening Data

```bash
sb music sync
```

This pulls:
- Top artists (short, medium, and long term --- up to 50 per range)
- Top tracks (short, medium, and long term --- up to 50 per range)
- 50 most recently played listening events
- Currently playing track (if any)
- Saved podcast shows (up to 50)
- Saved podcast episodes (up to 50)
- A derived profile snapshot (top genres, vibe, podcast subscriptions)

Each sync run is recorded in the `music_sync_run` table with timestamps and
stats.  The `last_sync_at` field on your provider account is updated on
success.

Run `sb music sync` as often as you like for fresh context.

#### 4. Verify

```bash
sb music status
```

Shows a table of connected providers with entity counts (tracks, artists,
events) and last sync time.

---

### CLI Reference

| Command                          | Description                                           |
|----------------------------------|-------------------------------------------------------|
| `sb music connect spotify`       | Interactive OAuth flow to connect Spotify              |
| `sb music sync [provider]`       | Sync all connected providers (or a specific one)       |
| `sb music status`                | Show connected providers, sync times, entity counts    |
| `sb music recommend [mood]`      | Get a track recommendation grounded in your profile    |
| `sb music top tracks`            | Show your top tracks from the latest profile           |
| `sb music top artists`           | Show your top artists from the latest profile          |
| `sb music history`               | Show recent listening history                          |
| `sb music podcasts`              | Show saved podcast shows and recent episodes           |
| `sb music link-person <id>`      | Link existing profile to a person in the people graph  |
| `sb music debug-profile`         | Print the raw JSON profile snapshot                    |
| `sb music purge spotify`         | Delete all local music data for a provider             |

#### Mood-Based Recommendations

The `recommend` command accepts an optional mood argument that filters and
ranks candidates by genre affinity.  Supported moods:

| Mood       | Genre affinity                                            |
|------------|-----------------------------------------------------------|
| `focus`    | ambient, classical, lo-fi beats, piano, instrumental, ... |
| `chill`    | chillout, sleep, downtempo, jazz, dream pop, ...          |
| `energy`   | edm, workout, house, techno, hip hop, ...                 |
| `happy`    | pop, funk, disco, afrobeats, soul, ...                    |
| `sad`      | emo, blues, acoustic, folk, singer-songwriter, ...        |
| `workout`  | edm, trap, drum and bass, hardstyle, power metal, ...     |
| `party`    | dance, hip hop, reggaeton, house, disco, ...              |
| `sleep`    | ambient, meditation, nature sounds, piano, ...            |

Example:

```bash
sb music recommend focus
sb music recommend workout
```

#### Vibe Detection

The system automatically derives a vibe label from your top genres:
`chill`, `high-energy`, `melancholic`, `upbeat`, `focused`, or `mixed`
(fallback).  This vibe is included in profile snapshots and context packs.

---

### How It Integrates with Agents

**Passive (context packs):** Every time a context pack is built, the builder
checks for a Spotify profile snapshot.  If found, it appends your top 5 genres
and current vibe as a preference string.  This gives agents ambient awareness
of your musical taste without any explicit tool call.

**Active (kernel tool):** Agents can call the `music.recommend` tool (safety
class: READ_ONLY) to get a deterministic recommendation with rationale.  The
tool returns track name, artists, Spotify URI, candidate list, and vibe.

---

### Data Model

```
MusicArtist       : provider, id, name, uri, genres, metadata
MusicTrack        : provider, id, name, uri, duration, album, artists
MusicListeningEvent : event_id, provider, track, played_at, context
MusicProfileSnapshot: provider, top_artists, top_tracks, recent_tracks,
                      top_genres, recent_vibe
```

All models are frozen dataclasses.  The `MusicProvider` protocol defines the
interface any future provider must implement.

---

### People Graph Integration

The music integration bridges into the **people graph** (`brain/graph/`),
allowing music taste to become part of a person's identity in the knowledge
graph.

#### How It Works

When a `person_id` is provided, the sync service (or the `link-person`
command) calls `PeopleGraphService.sync_from_music_profile()` which:

1. Creates a **MusicProfile** node in `graph_nodes` containing top genres,
   vibe, top artists, and top tracks
2. Creates a **listens_to** edge from the Person node to the MusicProfile node
3. On subsequent syncs, the node is upserted (updated in place, not duplicated)

Each person can have separate MusicProfile nodes per provider (e.g., one for
Spotify, one for Apple Music).

#### Linking During Sync

```bash
# Sync and link to a person in one step
sb music sync --person-id person_abc123
```

#### Linking an Existing Profile

```bash
# Link the latest profile snapshot without re-syncing
sb music link-person person_abc123
```

#### Graph Schema

```
Person ──listens_to──> MusicProfile
                        ├── provider_name: "spotify"
                        ├── top_genres: ["rock", "ambient", ...]
                        ├── recent_vibe: "focused"
                        ├── top_artists: [{id, name}, ...]
                        ├── top_tracks: [{id, name}, ...]
                        └── synced_at: ISO timestamp
```

#### Querying a Person's Music Taste

Agents can traverse the graph to discover a person's music profile:

```python
from brain.graph.people import PeopleGraphService

pgs = PeopleGraphService(db_path)
neighbors = pgs.people_neighbors(person_id)
music_nodes = [
    n for n in neighbors["neighbors"]
    if n["neighbor_type"] == "MusicProfile"
]
```

This enables agent use cases like:
- Personalizing recommendations based on who is asking
- Including music context in meeting prep (e.g., shared taste with attendees)
- Building richer person profiles that go beyond email and calendar

---

### Privacy

- OAuth tokens are stored **only** in the runtime SQLite database
- Tokens are **never** written to the Obsidian vault or any plaintext file
- All data stays local --- no cloud sync, no telemetry
- `sb music purge spotify` fully removes all provider data
- The `music_recommend` kernel tool is classified as `READ_ONLY`

---

### Tests

```bash
# Run all music tests (72 tests across 2 files)
.venv/bin/python -m pytest tests/music/ -q

# Breakdown:
# tests/music/test_music_integration.py — 59 tests
#   store (16), vibe detection (8), recommender (6), sync service (5),
#   spotify provider (7), CLI (5), podcast store (7), podcast sync (2),
#   podcast parsing (3)
#
# tests/music/test_music_people_graph.py — 13 tests
#   sync_from_music_profile (8), sync service bridge (3),
#   neighbor traversal (2)
```

---

### Adding a New Provider

1. Create `brain/integrations/music/providers/<name>.py`
2. Implement the `MusicProvider` protocol from `models.py`
3. Add a branch in `brain/cli/music.py:_get_provider()` for the new name
4. Register exports in `brain/integrations/music/providers/__init__.py`
5. Add tests in `tests/music/test_music_integration.py`

---

## Other Integrations

The `brain/integrations/` package also contains:

| Module       | Description                                 |
|--------------|---------------------------------------------|
| `store.py`   | Generic IntegrationStore for MCP presets     |
| `service.py` | IntegrationService for automation sync       |

These are registered in `brain/integrations/__init__.py` and used by the MCP
adapter layer.
