"""Tests for brain.mcp.marketplace — curated MCP server registry."""

from __future__ import annotations


from brain.mcp.marketplace import (
    CATEGORIES,
    TRUST_LEVELS,
    get_server,
    list_servers,
    search_servers,
)


# ---------------------------------------------------------------------------
# Registry structure
# ---------------------------------------------------------------------------


class TestRegistry:
    def test_has_entries(self):
        entries = list_servers()
        assert len(entries) >= 20, "Registry should include the curated MCP baseline"

    def test_all_entries_have_required_fields(self):
        for entry in list_servers():
            assert entry.id, f"Entry missing id: {entry}"
            assert entry.name, f"Entry missing name: {entry.id}"
            assert entry.description, f"Entry missing description: {entry.id}"
            assert entry.category in CATEGORIES, (
                f"{entry.id} has unknown category: {entry.category}"
            )
            assert entry.trust in TRUST_LEVELS, f"{entry.id} has unknown trust: {entry.trust}"
            assert isinstance(entry.tags, list), f"{entry.id} tags must be a list"
            assert isinstance(entry.install, dict), f"{entry.id} install must be a dict"
            assert isinstance(entry.config_template, dict), (
                f"{entry.id} config_template must be a dict"
            )

    def test_no_duplicate_ids(self):
        entries = list_servers()
        ids = [e.id for e in entries]
        assert len(ids) == len(set(ids)), "Duplicate IDs found in registry"

    def test_known_servers_present(self):
        ids = {e.id for e in list_servers()}
        for expected in [
            "github",
            "filesystem",
            "sqlite",
            "brave-search",
            "playwright",
            "context7",
            "fetch",
            "git",
            "supabase",
            "neon",
            "grafana",
            "figma",
            "atlassian-rovo",
            "firecrawl",
            "docker-mcp-gateway",
        ]:
            assert expected in ids, f"Expected server '{expected}' not in registry"


# ---------------------------------------------------------------------------
# list_servers filtering
# ---------------------------------------------------------------------------


class TestListServers:
    def test_no_filter_returns_all(self):
        all_entries = list_servers()
        assert len(all_entries) > 0

    def test_filter_by_category(self):
        dev_entries = list_servers(category="development")
        assert all(e.category == "development" for e in dev_entries)
        assert len(dev_entries) > 0

    def test_filter_by_trust_trusted(self):
        trusted = list_servers(trust="trusted")
        assert all(e.trust == "trusted" for e in trusted)
        assert len(trusted) > 0

    def test_filter_by_trust_cautious(self):
        cautious = list_servers(trust="cautious")
        assert all(e.trust == "cautious" for e in cautious)

    def test_filter_combo(self):
        entries = list_servers(category="data", trust="trusted")
        for e in entries:
            assert e.category == "data"
            assert e.trust == "trusted"

    def test_unknown_category_returns_empty(self):
        entries = list_servers(category="nonexistent_category_xyz")
        assert entries == []

    def test_unknown_trust_returns_empty(self):
        entries = list_servers(trust="ultra_trusted_xyz")
        assert entries == []


# ---------------------------------------------------------------------------
# search_servers
# ---------------------------------------------------------------------------


class TestSearchServers:
    def test_search_by_id(self):
        results = search_servers("github")
        ids = [e.id for e in results]
        assert "github" in ids

    def test_search_by_name_fragment(self):
        results = search_servers("postgres")
        assert any("postgres" in e.id.lower() or "postgres" in e.name.lower() for e in results)

    def test_search_by_tag(self):
        results = search_servers("sql")
        assert len(results) >= 2, "At least postgres and sqlite should match 'sql'"

    def test_search_case_insensitive(self):
        lower = search_servers("github")
        upper = search_servers("GITHUB")
        assert {e.id for e in lower} == {e.id for e in upper}

    def test_search_no_match_returns_empty(self):
        results = search_servers("zzz_no_match_xyz_qwerty")
        assert results == []

    def test_search_by_description_word(self):
        results = search_servers("browser")
        assert any(e.id == "puppeteer" for e in results)


# ---------------------------------------------------------------------------
# get_server
# ---------------------------------------------------------------------------


class TestGetServer:
    def test_get_known_server(self):
        entry = get_server("github")
        assert entry is not None
        assert entry.id == "github"
        assert entry.name == "GitHub MCP Server"

    def test_get_unknown_returns_none(self):
        entry = get_server("nonexistent_server_xyz")
        assert entry is None

    def test_all_servers_retrievable_by_id(self):
        for entry in list_servers():
            retrieved = get_server(entry.id)
            assert retrieved is not None
            assert retrieved.id == entry.id


# ---------------------------------------------------------------------------
# MarketplaceEntry.to_dict
# ---------------------------------------------------------------------------


class TestToDict:
    def test_to_dict_has_all_fields(self):
        entry = get_server("github")
        d = entry.to_dict()
        for key in [
            "id",
            "name",
            "description",
            "category",
            "author",
            "trust",
            "tags",
            "install",
            "config_template",
            "homepage",
            "docs",
            "secondbrain_notes",
        ]:
            assert key in d, f"Missing key '{key}' in to_dict()"

    def test_to_dict_values_match(self):
        entry = get_server("sqlite")
        d = entry.to_dict()
        assert d["id"] == "sqlite"
        assert d["trust"] == "trusted"
        assert isinstance(d["tags"], list)
        assert isinstance(d["config_template"], dict)

    def test_config_template_has_server_id(self):
        for entry in list_servers():
            assert "server_id" in entry.config_template, (
                f"{entry.id}.config_template missing 'server_id'"
            )
            assert entry.config_template["server_id"] == entry.id

    def test_stdio_templates_include_zero_trust_placeholders(self):
        for entry in list_servers():
            template = entry.config_template
            if template.get("transport") != "stdio":
                continue
            assert template.get("stdio_allowed_commands"), entry.id
            assert template.get("manifest_digest"), entry.id
            assert template.get("manifest_signature"), entry.id
            assert template.get("sandbox_profile") == "restricted"
            assert template.get("client_consent_required") is True

    def test_remote_http_templates_include_url_and_consent(self):
        for entry in list_servers():
            template = entry.config_template
            if template.get("transport") != "streamable_http":
                continue
            assert template.get("url"), entry.id
            assert template.get("client_consent_required") is True
            assert template.get("policy_profile"), entry.id


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


class TestConstants:
    def test_categories_nonempty(self):
        assert len(CATEGORIES) > 0

    def test_trust_levels_complete(self):
        assert "trusted" in TRUST_LEVELS
        assert "cautious" in TRUST_LEVELS
        assert "unknown" in TRUST_LEVELS
