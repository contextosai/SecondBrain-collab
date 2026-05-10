# Maps Grounding for Travel Planning

Extends the SecondBrain travel module with **Gemini Grounding with Google Maps** — fetching fresh, factual, location-aware information (places, opening hours, review summaries) with citations and optional Google Maps widget tokens.

---

## Setup

### 1. Install the dependency

`google-genai` is already listed in `pyproject.toml`. If it's missing from your environment:

```bash
pip install google-genai
```

### 2. Set your API key

```bash
export GEMINI_API_KEY="your-key-here"
```

The key is read from the `GEMINI_API_KEY` environment variable. You can also add it to `.env` or `~/.config/secondbrain/keys.env` (loaded automatically by the `sb` shell script).

---

## Configuration

All settings are env-var first, with sensible defaults:

| Environment Variable | Default | Description |
|---|---|---|
| `GEMINI_API_KEY` | *(required)* | Gemini API key |
| `SB_TRAVEL_MAPS_GROUNDING_PROVIDER` | `gemini_api` | Provider: `gemini_api` \| `vertex_ai` (placeholder) |
| `SB_TRAVEL_MAPS_GROUNDING_MODEL` | `gemini-2.5-flash` | Gemini model ID |
| `SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET` | `false` | Request Maps widget context token |
| `SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS` | `21600` | Cache TTL (6 hours) |
| `SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS` | `30` | Per-request timeout |
| `SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES` | `2` | Retries on 429 / 503 |

These can also be set in `~/.config/secondbrain/config.yaml` under the `maps_grounding` key.

---

## Model Restrictions

> **Important**: Grounding with Google Maps is **NOT available on Gemini 3** models via the Gemini API.
> Use **Gemini 2.x / 2.5** models only — the default `gemini-2.5-flash` is recommended.

Supported models (as of the API launch):
- `gemini-2.5-flash` *(default)*
- `gemini-2.5-pro`
- `gemini-2.0-flash`

---

## When Grounding Is Triggered

Grounding is **off by default** and only invoked when **geo / location intent** is detected in the query. The policy function `needs_maps_grounding()` checks for signals like:

- Proximity keywords: *near me*, *nearby*, *closest*, *walking distance*
- POI queries: *restaurants*, *cafes*, *hotels*, *museums*, *attractions*
- Operational queries: *opening hours*, *open now*, *address*, *directions*
- Contextual patterns: *"things to do in X"*, *"best Y in Z"*

Examples that trigger grounding:
```
"Best vegetarian restaurants near Connaught Place"
"Museums open on Sunday in Kolkata"
"Walking distance cafes"
"Things to do in Dharamshala"
```

Examples that do **not** trigger grounding:
```
"Plan a 5-day trip from Delhi to Goa"          # no geo-specific intent
"Compare flight prices for next weekend"        # booking query
"What documents do I need for a UK visa?"       # informational
```

### Override

Force grounding regardless of intent detection:
- **CLI**: `sb travel maps-ground "query" --force`
- **Python**: pass `grounding_override=True` to `_try_maps_grounding()`

---

## Usage

### CLI Debug Command

```bash
# Basic query
sb travel maps-ground "Best vegetarian restaurants near Colaba"

# With lat/lng for precise location context
sb travel maps-ground "Cafes open now" --lat 19.06 --lng 72.83

# Request Maps widget context token
sb travel maps-ground "Hotels near India Gate" --widget

# JSON output (for scripting)
sb travel maps-ground "Tourist spots in Hampi" --json

# Force grounding even without geo intent
sb travel maps-ground "Plan my trip" --force

# With user preference context
sb travel maps-ground "Good restaurants" --context "vegetarian, budget traveller"
```

### Python API

```python
from brain.travel.grounding import GeminiMapsGrounder, MapsGroundingRequest

# From environment
grounder = GeminiMapsGrounder.from_env()

response = grounder.ground(MapsGroundingRequest(
    query="Best street food near Chandni Chowk",
    lat=28.6507, lng=77.2334,        # optional: improves locality
    user_context="vegetarian",        # optional: non-PII preferences
    enable_widget=False,              # optional: get widget token
))

print(response.text)
print(f"Grounded: {response.grounded}, Citations: {len(response.citations)}")
for c in response.citations:
    print(f"  - {c.title}: {c.uri}  place_id={c.place_id}")
```

### Concierge Service

Grounding is wired into `TravelConciergeService.plan()` automatically. The result includes a `maps_grounding` key when triggered:

```python
from brain.travel.concierge.service import TravelConciergeService

result = svc.plan("Best veg restaurants near our hotel in Goa")
if result.get("maps_grounding"):
    mg = result["maps_grounding"]
    print(mg["text"])
    for c in mg["citations"]:
        print(f"  • {c['title']} — {c['uri']}")
```

---

## Caching

Responses are cached in a local SQLite database (`state/maps_grounding_cache.db`) keyed by:

```
sha256(normalized_query + rounded_lat_lng + model + enable_widget)
```

- Lat/lng is rounded to 2 decimal places (~1 km radius) before hashing.
- Default TTL: **6 hours** — configurable via `SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS`.
- Cached data: text, citations (title, uri, place_id, review_id), widget token, grounding metadata.
- Only **successful, grounded** responses are cached. Errors are never cached.

---

## Response Structure

```python
MapsGroundingResponse(
    text="Here are the best cafes...",
    grounded=True,
    citations=[
        GroundingCitation(
            title="Blue Tokai Coffee",
            uri="https://maps.google.com/?q=...",
            place_id="ChIJ_abc",    # optional
            review_id="rv_xyz",     # optional
        )
    ],
    widget_context_token="token...",  # when enable_widget=True
    provider="gemini_api",
    model="gemini-2.5-flash",
    latency_ms=450.2,
    error_type=None,      # set on failure
    error_message=None,   # set on failure
)
```

---

## Cost Note

Each Maps Grounding call incurs API costs (Gemini API + Maps usage). To control costs:

1. **Gating is on by default** — grounding only fires for geo-intent queries.
2. **Caching reduces repeat calls** — same query within 6 hours hits the local cache.
3. Monitor usage with `--json` output and `latency_ms` / `grounded` fields.
4. Consider setting a higher `SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS` for low-volume use.

---

## Observability

Each grounding call emits a structured log event:

```json
{
  "event": "travel.maps_grounding",
  "grounded": true,
  "citations_count": 3,
  "latency_ms": 450.1,
  "provider": "gemini_api",
  "model": "gemini-2.5-flash",
  "error_type": null,
  "has_widget_token": false,
  "query_len": 47,
  "has_latlng": true
}
```

---

## Smoke Test

```bash
export GEMINI_API_KEY="your-key"
sb travel maps-ground "Best coffee shops near Indiranagar, Bangalore" \
  --lat 12.97 --lng 77.64 --json
```

Expected output includes `"grounded": true` and at least one citation.

Without an API key:
```bash
sb travel maps-ground "Cafes near me"
# → GEMINI_API_KEY is not set.
```
