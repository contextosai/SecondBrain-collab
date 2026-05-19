# SecondBrain SDK — Versioning Policy

> Reference note: this document describes the intended SDK and snapshot versioning policy. Treat `pyproject.toml` as the source of truth for the package version declared by the repo today.

## SDK Package Version (`pyproject.toml`)

SecondBrain follows [Semantic Versioning](https://semver.org/).

| Bump | When |
|---|---|
| MAJOR (1.x.x) | Any removal from `brain.sdk.__all__`, any parameter rename/removal from `SecondBrain` public methods |
| MINOR (0.x.0) | New optional fields on `Snapshot`, new `SecondBrain` methods, new presets |
| PATCH (0.0.x) | Bug fixes, performance, new private internals |

**Current package version in this repo:** `0.3.0`

## Snapshot Schema Version (independent of SDK version)

- Schema versions live in `contracts/snapshot/v{N}/snapshot.schema.json`
- `v1` is the initial schema (this implementation)
- **Never edit a released schema file in-place** — create a new subdirectory (`v1.1/`, `v2/`) for changes
- Every `Snapshot` carries `meta.schema_version` referencing its contract

## Change Rule Matrix

| Change type | SDK bump | Schema bump | Upcaster needed |
|---|---|---|---|
| Add optional field to `Snapshot` | MINOR | v → v.1 (additive) | No |
| Rename field | MINOR + deprecation alias | v → v+1 | Yes (emit both old + new) |
| Remove field | MAJOR | v → v+1 | Yes (upcaster from old) |
| Add new include preset | MINOR | none | No |
| Remove include preset | MAJOR | none | No |
| Change `snapshot_id` algorithm | MAJOR | v → v+1 | Yes |

## Schema Evolution Workflow

1. Create `contracts/snapshot/v1.1/snapshot.schema.json` with the additive change
2. Add an upcaster function in `brain/sdk/compat/upcasters.py`:
   ```python
   def upcast_v1_to_v1_1(snapshot: dict) -> dict:
       out = {**snapshot}
       out["payload"] = {**snapshot.get("payload", {})}
       out["payload"].setdefault("derived_signals", {})
       out["meta"] = {**snapshot.get("meta", {})}
       out["meta"]["schema_version"] = "v1.1"
       return out

   UPCASTERS[("v1", "v1.1")] = upcast_v1_to_v1_1
   ```
3. Add `"v1.1"` to `SchemaVersionRegistry.SUPPORTED_VERSIONS`
4. Update `SchemaVersionRegistry.CURRENT_VERSION` to `"v1.1"`
5. Add tests in `tests/infra/test_snapshot_upcasters.py`
6. Update golden files: `pytest --update-goldens`

## Consumer Pinning

```python
# Pin to v1 — always works while v1 is in SUPPORTED_VERSIONS
snap = sb.snapshot(schema_version="v1")

# Validate
errors = sb.schema.validate(snap)
assert errors == []

# Upcast archived snapshot to latest
old_json = open("archive/snap_2025.json").read()
new_snap = sb.schema.upcast(old_json, to_version="latest")
```
