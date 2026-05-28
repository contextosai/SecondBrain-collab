"""Tests for the provider registry, TOML loader, and default singleton."""

from __future__ import annotations

import textwrap

import pytest

from brain.kernel.profile_home import KernelHome, set_current_kernel_home
from brain.kernel.provider_info import (
    ModelInfo,
    ProviderInfo,
)
from brain.kernel.provider_registry import (
    BUILTIN_CATALOG_PATH,
    ProviderRegistry,
    ProviderRegistryError,
    USER_OVERLAY_FILENAME,
    get_default_registry,
    load_provider_info_from_toml,
    reset_default_registry,
)


@pytest.fixture
def reset_singleton():
    """Make sure the default singleton is rebuilt for each test."""
    reset_default_registry()
    yield
    reset_default_registry()


# ---------------------------------------------------------------------------
# load_provider_info_from_toml
# ---------------------------------------------------------------------------


def test_load_builtin_catalog_parses_cleanly(tmp_path):
    infos = load_provider_info_from_toml(BUILTIN_CATALOG_PATH)
    assert "anthropic" in infos
    assert "openai" in infos
    assert "openai-responses" in infos
    assert "ollama" in infos
    assert "gemini" in infos
    assert "bedrock" in infos
    assert "cohere" in infos


def test_load_builtin_anthropic_has_opus_with_costs():
    infos = load_provider_info_from_toml(BUILTIN_CATALOG_PATH)
    anthropic = infos["anthropic"]
    opus = anthropic.get_model("claude-opus-4-7")
    assert opus is not None
    assert opus.cost_per_1m_input_tokens == 5.0
    assert opus.cost_per_1m_output_tokens == 25.0
    assert opus.capabilities.vision is True
    assert opus.capabilities.thinking is True
    assert opus.capabilities.prompt_caching is True


def test_loader_rejects_unknown_top_level_keys(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.foo]
            env_key = "FOO"
            default_model = "x"
            [provider.foo.models.x]
            family = "x"

            [stray]
            value = 1
            """
        )
    )
    with pytest.raises(ProviderRegistryError, match="unexpected top-level keys"):
        load_provider_info_from_toml(f)


def test_loader_rejects_unknown_model_field(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.foo]
            env_key = "FOO"
            default_model = "x"
            [provider.foo.models.x]
            family = "x"
            nonsense_field = 1
            """
        )
    )
    with pytest.raises(ProviderRegistryError, match="unknown field 'nonsense_field'"):
        load_provider_info_from_toml(f)


def test_loader_ignores_unknown_capability_for_forward_compat(tmp_path):
    f = tmp_path / "ok.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.foo]
            env_key = "FOO"
            default_model = "x"
            [provider.foo.models.x]
            family = "x"
            [provider.foo.models.x.capabilities]
            vision = true
            future_thing = true
            """
        )
    )
    infos = load_provider_info_from_toml(f)
    # The known field is parsed; the unknown is silently dropped.
    assert infos["foo"].get_model("x").capabilities.vision is True


def test_loader_rejects_provider_name_field_mismatch(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.foo]
            name = "bar"
            env_key = "FOO"
            """
        )
    )
    with pytest.raises(ProviderRegistryError, match="disagrees with name"):
        load_provider_info_from_toml(f)


def test_loader_rejects_capability_non_bool(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.foo]
            env_key = "FOO"
            default_model = "x"
            [provider.foo.models.x]
            family = "x"
            [provider.foo.models.x.capabilities]
            vision = "yes"
            """
        )
    )
    with pytest.raises(ProviderRegistryError, match="must be bool"):
        load_provider_info_from_toml(f)


def test_loader_empty_overlay_file_returns_empty_dict(tmp_path):
    f = tmp_path / "empty.toml"
    f.write_text("# nothing here\n")
    assert load_provider_info_from_toml(f) == {}


# ---------------------------------------------------------------------------
# ProviderRegistry — register + lookup
# ---------------------------------------------------------------------------


def _sample_info(name="x") -> ProviderInfo:
    return ProviderInfo(
        name=name,
        env_key="X_KEY",
        models={
            "m1": ModelInfo(id="m1", family="x", aliases=("alias-1",)),
            "m2": ModelInfo(id="m2", family="x"),
        },
        default_model="m1",
    )


def test_register_then_get_round_trip():
    r = ProviderRegistry()
    r.register(_sample_info())
    info = r.get("x")
    assert info is not None
    assert info.default_model == "m1"


def test_register_rejects_hard_validation_failures():
    bad = ProviderInfo(
        name="x",
        env_key="X",
        models={"m1": ModelInfo(id="m1", family="x")},
        default_model="missing",
    )
    r = ProviderRegistry()
    with pytest.raises(ProviderRegistryError, match="default_model"):
        r.register(bad)


def test_register_tolerates_missing_env_key_warning():
    # api_key auth without env_key is a *warning*, not hard fail.
    info = ProviderInfo(
        name="warned",
        env_key=None,
        auth_kind="api_key",
        models={"m1": ModelInfo(id="m1", family="x")},
        default_model="m1",
    )
    r = ProviderRegistry()
    r.register(info)  # must not raise
    assert r.get("warned") is not None


def test_register_overwrites_existing():
    r = ProviderRegistry()
    r.register(_sample_info())
    upd = ProviderInfo(
        name="x",
        env_key="X_KEY",
        models={"new": ModelInfo(id="new", family="x")},
        default_model="new",
    )
    r.register(upd)
    info = r.get("x")
    assert info.default_model == "new"
    assert info.get_model("m1") is None


def test_get_case_insensitive():
    r = ProviderRegistry()
    r.register(_sample_info(name="anthropic"))
    assert r.get("ANTHROPIC") is not None
    assert r.get("  Anthropic  ") is not None


def test_get_unknown_returns_none():
    r = ProviderRegistry()
    assert r.get("ghost") is None
    assert r.get("") is None


def test_list_providers_sorted():
    r = ProviderRegistry()
    r.register(_sample_info(name="b"))
    r.register(_sample_info(name="a"))
    assert r.list_providers() == ["a", "b"]


def test_remove_returns_true_only_when_present():
    r = ProviderRegistry()
    r.register(_sample_info())
    assert r.remove("x") is True
    assert r.remove("x") is False


def test_clear_drops_everything():
    r = ProviderRegistry()
    r.register(_sample_info())
    r.clear()
    assert r.list_providers() == []


# ---------------------------------------------------------------------------
# resolve_model
# ---------------------------------------------------------------------------


def test_resolve_model_by_id_returns_pair():
    r = ProviderRegistry()
    r.register(_sample_info())
    pair = r.resolve_model("x", "m1")
    assert pair is not None
    provider, model = pair
    assert provider.name == "x"
    assert model.id == "m1"


def test_resolve_model_by_alias():
    r = ProviderRegistry()
    r.register(_sample_info())
    pair = r.resolve_model("x", "alias-1")
    assert pair is not None
    assert pair[1].id == "m1"


def test_resolve_model_unknown_provider_returns_none():
    r = ProviderRegistry()
    assert r.resolve_model("ghost", "m1") is None


def test_resolve_model_unknown_model_returns_none():
    r = ProviderRegistry()
    r.register(_sample_info())
    assert r.resolve_model("x", "not-a-model") is None


# ---------------------------------------------------------------------------
# overlay_from_toml
# ---------------------------------------------------------------------------


def test_overlay_from_toml_adds_new_provider(tmp_path):
    r = ProviderRegistry()
    r.register(_sample_info())
    f = tmp_path / "overlay.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.y]
            env_key = "Y_KEY"
            default_model = "m1"
            [provider.y.models.m1]
            family = "y"
            """
        )
    )
    count = r.overlay_from_toml(f)
    assert count == 1
    assert r.get("y") is not None
    # Existing provider untouched.
    assert r.get("x") is not None


def test_overlay_from_toml_missing_path_is_no_op(tmp_path):
    r = ProviderRegistry()
    r.register(_sample_info())
    count = r.overlay_from_toml(tmp_path / "missing.toml")
    assert count == 0
    assert r.get("x") is not None


def test_overlay_from_toml_overrides_existing(tmp_path):
    r = ProviderRegistry()
    r.register(_sample_info())
    f = tmp_path / "overlay.toml"
    f.write_text(
        textwrap.dedent(
            """
            [provider.x]
            env_key = "X_KEY"
            default_model = "overridden"
            [provider.x.models.overridden]
            family = "x"
            cost_per_1m_input_tokens = 99.0
            cost_per_1m_output_tokens = 99.0
            """
        )
    )
    r.overlay_from_toml(f)
    info = r.get("x")
    assert info.default_model == "overridden"
    assert info.get_model("overridden").cost_per_1m_input_tokens == 99.0


# ---------------------------------------------------------------------------
# load_builtin
# ---------------------------------------------------------------------------


def test_load_builtin_registers_all_seven_canonical_providers():
    r = ProviderRegistry()
    r.load_builtin()
    names = set(r.list_providers())
    assert {
        "anthropic",
        "bedrock",
        "cohere",
        "gemini",
        "ollama",
        "openai",
        "openai-responses",
    } <= names


def test_load_builtin_missing_path_raises(tmp_path):
    r = ProviderRegistry()
    with pytest.raises(ProviderRegistryError, match="not found"):
        r.load_builtin(path=tmp_path / "nope.toml")


# ---------------------------------------------------------------------------
# Default singleton
# ---------------------------------------------------------------------------


def test_default_registry_is_singleton(reset_singleton):
    a = get_default_registry()
    b = get_default_registry()
    assert a is b


def test_default_registry_picks_up_user_overlay(reset_singleton, tmp_path, monkeypatch):
    # Point the kernel home at a temp dir so the overlay path lands here.
    home = KernelHome.resolve(root_override=tmp_path)
    home.ensure()
    set_current_kernel_home(home)
    overlay = home.root / USER_OVERLAY_FILENAME
    overlay.write_text(
        textwrap.dedent(
            """
            [provider.local-custom]
            env_key = "MY_KEY"
            default_model = "m1"
            wire_api = "raw_http"
            [provider.local-custom.models.m1]
            family = "local"
            """
        )
    )
    reset_default_registry()
    try:
        reg = get_default_registry()
        assert reg.get("local-custom") is not None
        # Built-ins still load.
        assert reg.get("anthropic") is not None
    finally:
        set_current_kernel_home(None)


def test_default_registry_tolerates_broken_user_overlay(reset_singleton, tmp_path, caplog):
    home = KernelHome.resolve(root_override=tmp_path)
    home.ensure()
    set_current_kernel_home(home)
    (home.root / USER_OVERLAY_FILENAME).write_text("this is not valid {{{ toml")
    reset_default_registry()
    try:
        # Must not raise — broken overlay degrades to "built-ins only".
        reg = get_default_registry()
        assert reg.get("anthropic") is not None
    finally:
        set_current_kernel_home(None)
