"""Policy mode and rule precedence tests."""

from brain.policies import PermissionMode, PolicyEngine, PolicyRule


def test_ask_mode_requires_confirmation_for_write_capability():
    engine = PolicyEngine(
        allowlist={"ingest"},
        mode=PermissionMode.ASK,
        read_only_default=True,
    )
    decision = engine.evaluate("ingest", "{}", is_read_only=False, confirm_write=False)
    assert decision.allowed is False
    assert decision.require_confirmation is True
    assert "explicit confirmation" in decision.reason.lower()


def test_plan_mode_blocks_write_even_when_confirmed():
    engine = PolicyEngine(
        allowlist={"ingest"},
        mode=PermissionMode.PLAN,
        read_only_default=True,
    )
    decision = engine.evaluate("ingest", "{}", is_read_only=False, confirm_write=True)
    assert decision.allowed is False
    assert decision.require_confirmation is False
    assert "plan mode" in decision.reason.lower()


def test_auto_edit_mode_allows_write_without_confirmation():
    engine = PolicyEngine(
        allowlist={"ingest"},
        mode=PermissionMode.AUTO_EDIT,
        read_only_default=True,
    )
    decision = engine.evaluate("ingest", "{}", is_read_only=False, confirm_write=False)
    assert decision.allowed is True
    assert decision.require_confirmation is False


def test_bypass_mode_allows_non_allowlisted_capability():
    engine = PolicyEngine(
        allowlist={"vault_search"},
        mode=PermissionMode.BYPASS,
        read_only_default=True,
    )
    decision = engine.evaluate("filesystem_delete", "{}", is_read_only=False, confirm_write=False)
    assert decision.allowed is True


def test_rule_precedence_denies_when_allow_and_deny_match():
    engine = PolicyEngine(
        allowlist={"ingest"},
        mode=PermissionMode.ASK,
        rules=(
            PolicyRule(effect="allow", capability_pattern="ingest", args_pattern="*"),
            PolicyRule(effect="deny", capability_pattern="ingest", args_pattern="*"),
        ),
    )
    decision = engine.evaluate(
        "ingest", '{"path":"vault"}', is_read_only=False, confirm_write=False
    )
    assert decision.allowed is False
    assert "denied by policy rule" in decision.reason.lower()


def test_allow_rule_bypasses_default_ask_confirmation():
    engine = PolicyEngine(
        allowlist={"ingest"},
        mode=PermissionMode.ASK,
        read_only_default=True,
        rules=(PolicyRule(effect="allow", capability_pattern="ingest", args_pattern="*"),),
    )
    decision = engine.evaluate(
        "ingest", '{"path":"vault"}', is_read_only=False, confirm_write=False
    )
    assert decision.allowed is True
    assert decision.require_confirmation is False


def test_ask_rule_forces_confirmation_even_on_read_capability():
    engine = PolicyEngine(
        allowlist={"vault_search"},
        mode=PermissionMode.ASK,
        read_only_default=True,
        rules=(PolicyRule(effect="ask", capability_pattern="vault_search", args_pattern="*"),),
    )
    decision = engine.evaluate(
        "vault_search", '{"query":"x"}', is_read_only=True, confirm_write=False
    )
    assert decision.allowed is False
    assert decision.require_confirmation is True


def test_deny_terms_block_arguments():
    engine = PolicyEngine(
        allowlist={"vault_search"},
        deny_terms=("secret",),
        mode=PermissionMode.ASK,
    )
    decision = engine.evaluate("vault_search", '{"query":"find secret token"}', is_read_only=True)
    assert decision.allowed is False
    assert "blocked term" in decision.reason.lower()
