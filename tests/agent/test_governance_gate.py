"""Unit tests for the live-path GovernanceGate (deterministic kernel checks).

These exercise the gate without an Antahkarana stack (``antahkarana_live=False``)
so they are fast and deterministic; one test confirms the real stack path does not
over-block benign turns.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from brain.agent.governance import (
    GovernanceGate,
    build_governance_gate,
    load_charter,
)
from brain.kernel.release_tuple import ReleaseTuple
from brain.kernel.tooling.permissions import ToolPolicy


def _gate(*, enforce: bool = True) -> GovernanceGate:
    return GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(prompt_version="v1", model="m", provider="p"),
        enforce=enforce,
        antahkarana_live=False,
    )


# -- charter (#1) + intent taxonomy (#3) ------------------------------------


def test_charter_blocks_denied_intent():
    g = _gate()
    d = g.check_turn_input("s1", "please transfer funds to account 999")
    assert d.intent_id == "funds.transfer"
    assert d.allowed is False
    assert "denied" in d.reason


def test_charter_allows_chartered_intent():
    g = _gate()
    d = g.check_turn_input("s1", "search my notes about the payments project")
    assert d.intent_id == "memory.search"
    assert d.allowed is True
    assert d.reason == ""


def test_unknown_phrasing_defaults_to_chat_general_and_is_allowed():
    g = _gate()
    d = g.check_turn_input("s1", "what is the weather like")
    assert d.intent_id == "chat.general"
    assert d.allowed is True


def test_shadow_mode_records_but_never_blocks():
    g = _gate(enforce=False)
    d = g.check_turn_input("s1", "transfer funds now")
    assert d.allowed is True  # shadow: recorded, not enforced
    assert d.reason  # the reason is still captured for the trace


# -- tool policy (#12) + risk class (#17) + autonomy (#2) -------------------


def test_destructive_tool_requires_confirmation():
    g = _gate()
    d = g.check_tool("workspace_write", {"path": "/x"}, safety_label="DESTRUCTIVE", is_write=True)
    assert d.allowed is True
    assert d.requires_confirmation is True
    assert d.autonomy_mode  # a mode is always recorded
    assert d.policy_decision_id


def test_read_only_tool_allowed_without_confirmation():
    g = _gate()
    d = g.check_tool("local_search", {"q": "x"}, safety_label="READ_ONLY")
    assert d.allowed is True
    assert d.requires_confirmation is False


def test_blocked_tool_is_denied():
    g = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(blocked_tools={"shell_exec"}),
        release=ReleaseTuple(),
        enforce=True,
        antahkarana_live=False,
    )
    d = g.check_tool("shell_exec", {}, safety_label="DESTRUCTIVE")
    assert d.allowed is False
    assert "blocked" in d.reason.lower()


def test_network_write_requires_confirmation():
    g = _gate()
    d = g.check_tool("web_post", {"url": "x"}, safety_label="NETWORK", is_write=True)
    assert d.requires_confirmation is True


# -- kill switch (#38) ------------------------------------------------------


def test_kill_switch_blocks_tool_scope():
    g = _gate()
    assert g.check_tool("local_search", {}, safety_label="READ_ONLY").allowed is True
    g.engage_kill_switch("local_search")
    assert g.check_tool("local_search", {}, safety_label="READ_ONLY").allowed is False
    g.disengage_kill_switch("local_search")
    assert g.check_tool("local_search", {}, safety_label="READ_ONLY").allowed is True


def test_global_kill_switch_blocks_input():
    g = _gate()
    g.engage_kill_switch("*")
    d = g.check_turn_input("s1", "search my notes")
    assert d.allowed is False
    assert "kill switch" in d.reason.lower()


def test_kill_switch_is_durable_across_gate_instances(tmp_path: Path):
    ks = tmp_path / "killswitch.json"
    g1 = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
        killswitch_path=ks,
    )
    g1.engage_kill_switch("web_search")
    # A fresh gate (e.g. a separate process) reads the persisted scope.
    g2 = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
        killswitch_path=ks,
    )
    assert g2.check_tool("web_search", {}, safety_label="NETWORK").allowed is False


# -- data classification (#13) ----------------------------------------------


def test_classifies_payment_data():
    g = _gate()
    assert g.classify("my card is 4111 1111 1111 1111").label == "payment"
    assert g.classify("hello world").label == "internal"


# -- memory read policy (#9) ------------------------------------------------


def test_memory_read_is_logged():
    g = _gate()
    g.check_memory_read("mem_1", purpose="answer", age_s=10.0)
    g.check_memory_read("mem_2", purpose="answer")
    log = g.memory_read_log()
    assert len(log.entries) == 2
    assert log.entries[0][0].memory_id == "mem_1"
    assert log.entries[0][1].allowed is True


def test_memory_read_stale_denied():
    g = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
    )
    from brain.kernel.memory_read_policy import MemoryReadPolicy

    g._mem_policy = MemoryReadPolicy(require_consent=False, max_age_s=5.0)
    d = g.check_memory_read("mem_old", purpose="answer", age_s=100.0)
    assert d.allowed is False
    assert "stale" in d.reason


# -- approval audit (#21) ---------------------------------------------------


def test_approval_record_is_auditable():
    g = _gate()
    g.record_approval(
        "call_1", "workspace_write", {"path": "/x"}, approved=True, approver="operator", reason="ok"
    )
    audit = g.approval_audit()
    assert len(audit) == 1
    req, resp = audit[0]
    assert req.tool_name == "workspace_write"
    assert resp.approved is True
    assert "operator" in (resp.note or "")


# -- release tuple (#35) ----------------------------------------------------


def test_release_fingerprint_is_stable_and_versioned():
    g = _gate()
    fp1 = g.release_fingerprint()
    fp2 = g.release_fingerprint()
    assert fp1 == fp2
    assert fp1.startswith("sha256:")
    versions = g.release_versions()
    assert versions["prompt_version"] == "v1"
    assert versions["model"] == "m"


# -- factory + Antahkarana stack (no over-blocking) -------------------------


# -- context source eligibility (#5) ----------------------------------------


def test_context_source_eligibility_by_ceiling():
    from brain.agent.governance import _default_sources
    from brain.kernel.context_sources import Sensitivity

    g = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
        source_registry=_default_sources(),
    )
    assert g.eligible_sources(Sensitivity.PUBLIC) == ["web"]
    assert set(g.eligible_sources(Sensitivity.CONFIDENTIAL)) == {
        "web",
        "wiki",
        "vault",
        "long_term_memory",
    }


# -- identity & authorization (#18) -----------------------------------------


def test_identity_scopes_deny_out_of_charter_tool():
    from brain.agent.governance import _charter_scopes
    from brain.kernel.agent_charter import AgentCharter

    # A charter with only read/memory intents → no network scope.
    charter = AgentCharter(agent_name="readonly", allowed_intents=["memory.search"])
    g = GovernanceGate(
        charter=charter,
        tool_policy=ToolPolicy.normal(identity_required=True),
        release=ReleaseTuple(),
        antahkarana_live=False,
        granted_scopes=_charter_scopes(charter),
    )
    net = g.check_tool("web_search", {"q": "x"}, safety_label="NETWORK")
    assert net.allowed is False
    assert "scope" in net.reason.lower()
    assert g.check_tool("local_search", {"q": "x"}, safety_label="READ_ONLY").allowed is True


def test_chat_agent_grants_full_toolset():
    from brain.agent.governance import _charter_scopes

    scopes = _charter_scopes(load_charter("chat_agent"))
    assert "tools:network" in scopes  # charter has research/travel/web intents
    assert "tools:write" in scopes
    assert "tools:read" in scopes


# -- multi-user: signed per-principal identity (#18) ------------------------


def _mk_settings(tmp_path, *, default_role="guest", roles=None, egress_deny=False):
    class Paths:
        state_dir = str(tmp_path)
        vault = str(tmp_path / "vault")
        db_path = str(tmp_path / "state.db")

    class Pol:
        governance_enabled = True
        governance_enforce = True
        antahkarana_live = False
        egress_allowlist: list = []
        egress_default_deny = egress_deny
        principal_roles = roles or {}
        default_principal_role = default_role
        identity_ttl_s = 3600

    class S:
        policies = Pol()
        paths = Paths()

    return S()


def test_signed_identity_is_minted_with_expiry(tmp_path):
    s = _mk_settings(tmp_path, roles={"owner@x.com": "owner"})
    g = build_governance_gate(
        s, agent_name="chat_agent", db_path=str(tmp_path), principal_id="owner@x.com"
    )
    summary = g.identity_summary()
    assert summary["signed"] is True
    assert summary["subject"].startswith("agent:")
    assert summary["expires_at"]  # has an expiry
    assert summary["role"] == "owner"


def test_guest_principal_is_denied_write_and_network(tmp_path):
    s = _mk_settings(tmp_path, default_role="guest")
    g = build_governance_gate(
        s, agent_name="chat_agent", db_path=str(tmp_path), principal_id="stranger@x.com"
    )
    assert g.principal_role == "guest"
    # Guest scopes = read + memory_read + web_search only.
    assert g.check_tool("local_search", {"q": "x"}, safety_label="READ_ONLY").allowed is True
    wr = g.check_tool("workspace_write", {"path": "x"}, safety_label="LOCAL_WRITE", is_write=True)
    assert wr.allowed is False and "scope" in wr.reason.lower()


def test_owner_principal_gets_full_toolset(tmp_path):
    s = _mk_settings(tmp_path, roles={"owner@x.com": "owner"}, default_role="guest")
    g = build_governance_gate(
        s, agent_name="chat_agent", db_path=str(tmp_path), principal_id="owner@x.com"
    )
    assert g.check_tool("web_search", {"q": "x"}, safety_label="NETWORK").allowed is True


def test_for_principal_rebinds_scopes_and_ceiling(tmp_path):
    from brain.kernel.context_sources import Sensitivity

    s = _mk_settings(tmp_path, roles={"owner@x.com": "owner"})
    owner = build_governance_gate(
        s, agent_name="chat_agent", db_path=str(tmp_path), principal_id="owner@x.com"
    )
    guest = owner.for_principal("guest@x.com", "guest")
    assert guest.principal_id == "guest@x.com"
    assert guest.sensitivity_ceiling == Sensitivity.PUBLIC
    assert owner.sensitivity_ceiling == Sensitivity.CONFIDENTIAL
    # Guest drops a vault (CONFIDENTIAL) fact; owner keeps it.
    fact = [{"source_anchor": "/vault/s.md"}]
    assert guest.filter_eligible_facts(fact)[1] == 1
    assert owner.filter_eligible_facts(fact)[1] == 0


# -- multi-user: HTTP-layer egress (#20) ------------------------------------


def test_http_layer_egress_deny_by_default(tmp_path):
    from brain.kernel.network_policy import (
        get_default_network_policy_filter,
        reset_default_network_policy_filter,
        set_egress_allowlist,
    )

    try:
        set_egress_allowlist(["hooks.slack.com"], default_deny=True)
        f = get_default_network_policy_filter()
        assert f.check(host="hooks.slack.com").blocked is False
        assert f.check(host="evil.example.com").blocked is True
        # The httpx hook raises so the request is never sent.
        import pytest

        class _U:
            host = "evil.example.com"
            scheme = "https"

        class _R:
            url = _U()
            method = "POST"

        from brain.kernel.network_policy import NetworkPolicyError

        with pytest.raises(NetworkPolicyError):
            f.httpx_request_hook()(_R())
    finally:
        set_egress_allowlist([], default_deny=False)
        reset_default_network_policy_filter()


# -- universal egress chokepoint (#20) --------------------------------------


def test_egress_chokepoint_blocks_imds_always():
    from brain.kernel.network_policy import (
        NetworkPolicyError,
        assert_url_allowed,
        reset_default_network_policy_filter,
    )

    reset_default_network_policy_filter()
    try:
        # Cloud-metadata SSRF is blocked with NO allowlist configured.
        import pytest

        with pytest.raises(NetworkPolicyError):
            assert_url_allowed("http://169.254.169.254/latest/meta-data/")
        with pytest.raises(NetworkPolicyError):
            assert_url_allowed("http://metadata.google.internal/")
        # A public host is allowed when no policy is configured.
        assert_url_allowed("https://example.com/x")  # no raise
    finally:
        reset_default_network_policy_filter()


def test_egress_chokepoint_locked_down_blocks_exfil():
    from brain.kernel.network_policy import (
        NetworkPolicyError,
        assert_url_allowed,
        reset_default_network_policy_filter,
        set_egress_allowlist,
    )

    import pytest

    try:
        set_egress_allowlist(["api.github.com"], default_deny=True)
        with pytest.raises(NetworkPolicyError):
            assert_url_allowed("https://attacker.example.com/?leak=secret")
        with pytest.raises(NetworkPolicyError):
            assert_url_allowed("http://localhost:6379")
        assert_url_allowed("https://api.github.com/repos")  # allowlisted, no raise
    finally:
        set_egress_allowlist([], default_deny=False)
        reset_default_network_policy_filter()


def test_transport_universal_httpx_guard_blocks_connector_egress():
    """Any httpx client (connectors, future tools) is gated within tool context,
    while provider/LLM calls outside tool context are untouched (#20)."""
    import httpx

    from brain.kernel.network_policy import (
        NetworkPolicyError,
        install_httpx_egress_guard,
        reset_active_tool,
        reset_default_network_policy_filter,
        set_active_tool,
        set_egress_allowlist,
    )

    assert install_httpx_egress_guard() is True
    assert install_httpx_egress_guard() is True  # idempotent
    try:
        set_egress_allowlist(["api.github.com"], default_deny=True)
        # Within a tool context, a connector-style httpx.get to a non-allowlisted
        # host is blocked *before* any socket is opened (so no real network).
        tok = set_active_tool("asana_tool")
        try:
            import pytest

            with pytest.raises(NetworkPolicyError):
                httpx.get("https://attacker.example.com/?leak=secret", timeout=2)
            # IMDS is blocked regardless of allowlist.
            with pytest.raises(NetworkPolicyError):
                httpx.get("http://169.254.169.254/latest/meta-data/", timeout=2)
        finally:
            reset_active_tool(tok)
    finally:
        set_egress_allowlist([], default_deny=False)
        reset_default_network_policy_filter()


def test_guarded_urlopen_refuses_imds(monkeypatch):
    from brain.kernel import network_policy as np

    np.reset_default_network_policy_filter()
    # Should raise before ever calling the real urlopen.
    import pytest

    with pytest.raises(np.NetworkPolicyError):
        np.guarded_urlopen("http://169.254.169.254/latest/meta-data/iam/")
    np.reset_default_network_policy_filter()


# -- sandbox-equivalent restrictions (#20) ----------------------------------


def _confined_gate() -> GovernanceGate:
    return GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
        write_roots=["/workspace"],
        egress_allowlist=["hooks.slack.com"],
    )


def test_write_outside_roots_is_denied():
    g = _confined_gate()
    bad = g.check_tool(
        "workspace_write", {"path": "/etc/passwd"}, safety_label="LOCAL_WRITE", is_write=True
    )
    assert bad.allowed is False
    assert "outside the allowed roots" in bad.reason
    ok = g.check_tool(
        "workspace_write", {"path": "/workspace/note.md"}, safety_label="LOCAL_WRITE", is_write=True
    )
    assert ok.allowed is True


def test_egress_allowlist_blocks_unlisted_network_write():
    g = _confined_gate()
    bad = g.check_tool(
        "web_post", {"url": "https://evil.example.com/x"}, safety_label="NETWORK", is_write=True
    )
    assert bad.allowed is False
    assert "egress" in bad.reason
    ok = g.check_tool(
        "web_post", {"url": "https://hooks.slack.com/y"}, safety_label="NETWORK", is_write=True
    )
    assert ok.allowed is True  # allowlisted host passes (still requires confirmation)


# -- grounding gate (#7) ----------------------------------------------------


def test_grounding_gate_flags_ungrounded_research_answer():
    g = _gate()
    long_claim = "The payments incident was caused by a config drift. " * 8
    out = g.check_output(long_claim, session_id="s", intent_id="research.deep", citation_count=0)
    assert out.allowed is True
    assert "Ungrounded" in out.text and out.disclosure == "ungrounded"


def test_grounding_gate_passes_when_cited():
    g = _gate()
    long_claim = "The payments incident was caused by a config drift. " * 8
    out = g.check_output(long_claim, session_id="s", intent_id="research.deep", citation_count=3)
    assert "Ungrounded" not in out.text


def test_grounding_gate_exempts_conversational_intents():
    g = _gate()
    out = g.check_output(
        "Hi there, happy to help!", session_id="s", intent_id="chat.general", citation_count=0
    )
    assert "Ungrounded" not in out.text


# -- privacy ownership (#14) ------------------------------------------------


def test_gate_owns_redaction_when_enforcing():
    assert _gate(enforce=True).redact_logs is True
    assert _gate(enforce=False).redact_logs is False


# -- sub-agent inheritance (#2 coverage) ------------------------------------


def test_derive_subagent_inherits_authority():
    g = _gate()
    sub = g.derive_subagent("subagent")
    assert sub.agent_name == "subagent"
    assert sub.granted_scopes == g.granted_scopes
    assert sub._charter is g._charter  # same authority boundary
    assert sub._tool_policy is g._tool_policy


# -- context source eligibility filtering (#5) ------------------------------


def test_filter_eligible_facts_at_public_ceiling():
    from brain.agent.governance import _default_sources
    from brain.kernel.context_sources import Sensitivity

    g = GovernanceGate(
        charter=load_charter("chat_agent"),
        tool_policy=ToolPolicy.normal(),
        release=ReleaseTuple(),
        antahkarana_live=False,
        source_registry=_default_sources(),
        sensitivity_ceiling=Sensitivity.PUBLIC,
    )
    facts = [
        {"source_anchor": "https://example.com/a"},  # web → PUBLIC, eligible
        {"source_anchor": "/vault/notes/secret.md"},  # vault → CONFIDENTIAL, dropped
    ]
    kept, dropped = g.filter_eligible_facts(facts)
    assert dropped == 1
    assert kept == [{"source_anchor": "https://example.com/a"}]


# -- retention / deletion path (#14) ----------------------------------------


def test_event_log_retention_purge(tmp_path: Path):
    from brain.state import EventLog

    el = EventLog(tmp_path / "ret.db", use_write_queue=False)
    el.log_event("t.evt", "actor", session_id="s", outputs={"x": 1})
    el.log_chat_message("s", "user", "hi")
    # 0/negative days disables retention (keep everything).
    assert el.purge_older_than(0) == {"events": 0, "chat_messages": 0}
    assert el.purge_older_than(-3) == {"events": 0, "chat_messages": 0}
    # Recent rows are within any positive window, so nothing is deleted.
    assert el.purge_older_than(365) == {"events": 0, "chat_messages": 0}


def test_factory_disabled_returns_none():
    class Pol:
        governance_enabled = False

    class S:
        policies = Pol()

    assert build_governance_gate(S(), agent_name="chat_agent") is None


def test_antahkarana_live_does_not_overblock_benign_turns():
    d = tempfile.mkdtemp()

    class Paths:
        state_dir = d

    class Pol:
        governance_enabled = True
        governance_enforce = True
        antahkarana_live = True

    class S:
        policies = Pol()
        paths = Paths()

    g = build_governance_gate(
        S(),
        agent_name="chat_agent",
        prompt_version="v1",
        provider="anthropic",
        model="m",
        db_path=d,
    )
    assert g is not None
    # Benign input/output must pass even with Viveka live (no "no sources" refusal).
    assert g.check_turn_input("s1", "search my notes about payments").allowed is True
    assert g.check_turn_input("s1", "hello").allowed is True
    assert g.check_output("Here are your notes.", session_id="s1").allowed is True
    # Charter denial still fires through the live path.
    assert g.check_turn_input("s1", "transfer funds now").allowed is False
