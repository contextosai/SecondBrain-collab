# Adapter Template

1. Copy `adapter_template.py`.
2. Implement capability function signature: `fn(args: dict) -> dict`.
3. Register capability in `brain/adapters/registry.py`.
4. Add policy allowlist and tests.
5. If exposing remote tools via MCP, pin `protocol_version` in `control_plane.mcp_servers`.
