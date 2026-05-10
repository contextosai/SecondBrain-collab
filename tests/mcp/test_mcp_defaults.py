"""Default MCP control-plane catalog tests."""

from __future__ import annotations

import yaml

from brain.config import Settings


def test_default_mcp_catalog_includes_curated_remote_presets(tmp_path) -> None:
    settings = Settings.load(config_path=tmp_path / "missing-config.yaml")
    servers = settings.control_plane.mcp_servers
    by_name = {
        str(item.get("name", "")).strip(): item for item in servers if isinstance(item, dict)
    }

    assert "flights" in by_name
    assert "hotels" in by_name
    assert by_name["flights"].get("enabled") is True
    assert by_name["hotels"].get("enabled") is True

    for server_name in (
        "github_remote",
        "atlassian_rovo",
        "mcp_CalendarTools",
        "mcp_MailTools",
        "mcp_ODSPRemoteServer",
    ):
        assert server_name in by_name
        cfg = by_name[server_name]
        assert cfg.get("enabled") is False
        assert cfg.get("transport") == "streamable_http"
        assert cfg.get("protocol") == "mcp"
        assert cfg.get("protocol_version") == settings.control_plane.mcp_protocol_version
        assert cfg.get("policy_profile")
        assert cfg.get("tags")

    assert "gitlab_local" in by_name
    assert by_name["gitlab_local"].get("enabled") is False
    assert by_name["gitlab_local"].get("transport") == "stdio"
    assert by_name["gitlab_local"].get("protocol") == "mcp"
    assert (
        by_name["gitlab_local"].get("protocol_version")
        == settings.control_plane.mcp_protocol_version
    )
    assert by_name["github_remote"].get("url") == "https://api.githubcopilot.com/mcp/"
    assert by_name["github_remote"].get("auth_token_env") == "GITHUB_TOKEN"
    assert by_name["atlassian_rovo"].get("url") == "https://mcp.atlassian.com/v1/mcp"
    assert by_name["atlassian_rovo"].get("auth_token_env") == "ATLASSIAN_MCP_TOKEN"
    assert by_name["gitlab_local"].get("command") == "glab"
    assert by_name["gitlab_local"].get("args") == ["mcp", "serve"]
    assert by_name["gitlab_local"].get("stdio_allowed_commands") == ["glab"]
    assert by_name["gitlab_local"].get("sandbox_profile") == "restricted"
    assert by_name["mcp_ODSPRemoteServer"].get("policy_profile") == "experimental_blocked"
    assert "deprecated" in (by_name["mcp_ODSPRemoteServer"].get("tags") or [])


def test_settings_load_merges_builtin_mcp_catalog_with_named_local_overrides(tmp_path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "control_plane": {
                    "mcp_servers": [
                        {
                            "name": "flights",
                            "enabled": False,
                            "url": "http://example.test/flights",
                        },
                        {
                            "name": "apple_local",
                            "protocol": "mcp",
                            "protocol_version": "2025-11-25",
                            "transport": "stdio",
                            "command": "python",
                            "args": ["-m", "brain.apple.mcp_server"],
                            "enabled": True,
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    settings = Settings.load(config_path=config_path)
    servers = settings.control_plane.mcp_servers
    by_name = {
        str(item.get("name", "")).strip(): item for item in servers if isinstance(item, dict)
    }

    assert by_name["flights"].get("enabled") is False
    assert by_name["flights"].get("url") == "http://example.test/flights"
    assert "github_remote" in by_name
    assert "atlassian_rovo" in by_name
    assert "mcp_MailTools" in by_name
    assert "gitlab_local" in by_name
    assert "apple_local" in by_name


def test_settings_load_preserves_explicit_empty_mcp_catalog(tmp_path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"control_plane": {"mcp_servers": []}}),
        encoding="utf-8",
    )

    settings = Settings.load(config_path=config_path)
    assert settings.control_plane.mcp_servers == []


def test_settings_load_merges_config_d_overlays(tmp_path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "apple": {
                    "enabled": True,
                    "preferred_provider": "native",
                }
            }
        ),
        encoding="utf-8",
    )
    config_d = tmp_path / "config.d"
    config_d.mkdir(parents=True, exist_ok=True)
    (config_d / "indriya.yaml").write_text(
        yaml.safe_dump({"indriya": {"enabled": True, "watch_interval_seconds": 42}}),
        encoding="utf-8",
    )
    (config_d / "apple.yaml").write_text(
        yaml.safe_dump({"apple": {"preferred_mail_account_names": ["Exchange"]}}),
        encoding="utf-8",
    )

    settings = Settings.load(config_path=config_path)

    assert settings.apple.enabled is True
    assert settings.apple.preferred_provider == "native"
    assert settings.apple.preferred_mail_account_names == ["Exchange"]
    assert settings.indriya.enabled is True
    assert settings.indriya.watch_interval_seconds == 42


def test_settings_load_honors_explicit_imports(tmp_path) -> None:
    config_path = tmp_path / "config.yaml"
    overlays = tmp_path / "overlays"
    overlays.mkdir(parents=True, exist_ok=True)
    (overlays / "models.yaml").write_text(
        yaml.safe_dump({"models": {"aliases": {"fast": "gpt-5.4-mini"}}}),
        encoding="utf-8",
    )
    config_path.write_text(
        yaml.safe_dump({"imports": ["overlays/models.yaml"]}),
        encoding="utf-8",
    )

    settings = Settings.load(config_path=config_path)

    assert settings.models.aliases["fast"] == "gpt-5.4-mini"
