# Semantic ID Specification

Format:

`sid:<namespace>:<entity_type>:v<version>:<slug>:<suffix>`

Rules:
- `namespace` and `entity_type` are lowercase alphanumeric with `_`/`-`.
- `version` is a positive integer.
- `slug` is normalized from human label.
- `suffix` is deterministic SHA-1 prefix from stable key material.

Examples:
- `sid:contextos:decision:v1:choose-sqlite:1a2b3c4d5e6f`
- `sid:contextos:context_pack:v2:sprint-plan:abc12345def0`
