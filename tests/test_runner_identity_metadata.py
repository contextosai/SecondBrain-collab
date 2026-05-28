"""Runner stamps ``AgentMetadataItem.agent_version`` from ``RunContext.signed_identity``.

Wave 3A wired the cryptographic proof model into the kernel runner so
the audit transcript carries the agent build version on every run-start
and handoff. These tests pin that contract:

* with a signed identity on the run, every :class:`AgentMetadataItem`
  emission carries the version from the attached ABOM
* without one, the field stays None (backward compat with pre-Wave-3 runs)
* the per-handoff re-emission also picks up the version (otherwise a
  multi-agent transcript would lose provenance on swap)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from brain.agent_identity import (
    AgentBillOfMaterials,
    IdentityClaim,
    IdentitySigner,
    SessionSource,
    SignedIdentityClaim,
    generate_keypair,
)
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.handoff import handoff
from brain.kernel.items import AgentMetadataItem
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, ModelToolCall, Runner
from brain.kernel.session import InMemorySession


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_signed_claim(*, agent_version: str = "2.5.7") -> SignedIdentityClaim:
    private, _public = generate_keypair()
    now = datetime.now(timezone.utc)
    claim = IdentityClaim(
        issuer="secondbrain.local",
        subject="agent:sb/echo@1.0.0",
        run_id="run_x",
        not_before=now.isoformat().replace("+00:00", "Z"),
        expires_at=(now + timedelta(seconds=300)).isoformat().replace("+00:00", "Z"),
    )
    abom = AgentBillOfMaterials(
        agent_version=agent_version,
        agent_harness_id="sb-kernel-runtime/22",
        running_location="local",
        session_source=SessionSource.CLI,
    )
    return IdentitySigner(private_key=private, kid="k1").sign(claim, abom, ttl_s=600)


def _model_returns(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


async def _agent_metadata_items(session: InMemorySession) -> list[AgentMetadataItem]:
    enveloped = await session.get_enveloped()
    return [env.item for env in enveloped if isinstance(env.item, AgentMetadataItem)]


# ---------------------------------------------------------------------------
# Run-start emission picks up signed_identity.abom.agent_version
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_with_signed_identity_stamps_agent_version_at_start():
    """First AgentMetadataItem carries the version from the attached ABOM."""

    signed = _make_signed_claim(agent_version="3.1.4")
    agent = AgentDefinition(name="echo", instructions="hi")
    session = InMemorySession("s_identity_1")
    model = _model_returns(ModelReply(content="ok"))

    await Runner.run(agent, "go", model_call_fn=model, session=session, identity=signed)

    metas = await _agent_metadata_items(session)
    assert len(metas) == 1
    assert metas[0].agent_version == "3.1.4"


@pytest.mark.asyncio
async def test_run_without_signed_identity_keeps_agent_version_none():
    """Backward compat — pre-Wave-3 callers see the historical None behaviour."""

    agent = AgentDefinition(name="echo", instructions="hi")
    session = InMemorySession("s_identity_2")
    model = _model_returns(ModelReply(content="ok"))

    await Runner.run(agent, "go", model_call_fn=model, session=session)

    metas = await _agent_metadata_items(session)
    assert len(metas) == 1
    assert metas[0].agent_version is None


@pytest.mark.asyncio
async def test_handoff_re_emits_agent_metadata_with_version():
    """After a handoff the new agent's AgentMetadataItem also picks up the version."""

    signed = _make_signed_claim(agent_version="9.9.9")
    other = AgentDefinition(name="other", instructions="other")
    parent = AgentDefinition(
        name="parent",
        instructions="parent",
        handoffs=[handoff("other")],
    )
    session = InMemorySession("s_identity_3")

    model = _model_returns(
        # First turn: parent hands off to other. Handoff tool naming
        # matches the kernel's transfer_to_<name> convention used
        # throughout the runner tests.
        ModelReply(
            content="",
            tool_calls=[ModelToolCall(name="transfer_to_other", arguments={}, call_id="h1")],
        ),
        # Second turn: other finishes.
        ModelReply(content="done"),
    )

    await Runner.run(
        parent,
        "go",
        model_call_fn=model,
        session=session,
        agent_registry={"other": other},
        identity=signed,
    )

    metas = await _agent_metadata_items(session)
    # One at run start (parent), one on the handoff (other).
    assert len(metas) >= 2
    # Both carry the agent version from the signed identity — the
    # version travels with the *run*, not the agent definition.
    assert all(m.agent_version == "9.9.9" for m in metas)


@pytest.mark.asyncio
async def test_signed_identity_kwarg_overrides_pre_existing_ctx_value():
    """When ctx and identity= are both passed, the kwarg wins (last-write)."""

    older = _make_signed_claim(agent_version="1.0.0")
    newer = _make_signed_claim(agent_version="2.0.0")
    ctx = RunContext(agent_name="echo", signed_identity=older)

    agent = AgentDefinition(name="echo", instructions="hi")
    session = InMemorySession("s_identity_4")
    model = _model_returns(ModelReply(content="ok"))

    await Runner.run(agent, "go", model_call_fn=model, session=session, ctx=ctx, identity=newer)

    metas = await _agent_metadata_items(session)
    assert metas[0].agent_version == "2.0.0"
    # And the ctx was mutated to reflect the override.
    assert ctx.signed_identity is newer


@pytest.mark.asyncio
async def test_ctx_with_signed_identity_no_kwarg_still_stamps_version():
    """Callers that wired identity through the ctx (not kwarg) still get the stamp."""

    signed = _make_signed_claim(agent_version="7.0.0")
    ctx = RunContext(agent_name="echo", signed_identity=signed)

    agent = AgentDefinition(name="echo", instructions="hi")
    session = InMemorySession("s_identity_5")
    model = _model_returns(ModelReply(content="ok"))

    await Runner.run(agent, "go", model_call_fn=model, session=session, ctx=ctx)

    metas = await _agent_metadata_items(session)
    assert metas[0].agent_version == "7.0.0"


# ---------------------------------------------------------------------------
# RunContext property surface
# ---------------------------------------------------------------------------


def test_run_context_agent_version_property_returns_none_without_signed_identity():
    """The accessor is a plain helper — None when nothing is attached."""

    ctx = RunContext(agent_name="x")
    assert ctx.signed_identity is None
    assert ctx.agent_version is None


def test_run_context_agent_version_property_returns_abom_value_when_attached():
    """The accessor reaches into the ABOM, not the IdentityClaim."""

    signed = _make_signed_claim(agent_version="42.0.1")
    ctx = RunContext(agent_name="x", signed_identity=signed)
    assert ctx.agent_version == "42.0.1"


def test_run_context_to_dict_serialises_signed_identity_when_present():
    """RunContext.to_dict folds the signed claim into its dict view."""

    signed = _make_signed_claim(agent_version="5.5.5")
    ctx = RunContext(agent_name="x", signed_identity=signed)
    data = ctx.to_dict()
    assert data["signed_identity"] is not None
    assert data["signed_identity"]["abom"]["agent_version"] == "5.5.5"
    assert data["signed_identity"]["encoded"] == signed.envelope.encoded


def test_run_context_to_dict_signed_identity_is_none_when_absent():
    """Absence is explicitly serialised as None — not omitted, so audit
    pipelines have a stable schema."""

    ctx = RunContext(agent_name="x")
    data = ctx.to_dict()
    assert "signed_identity" in data
    assert data["signed_identity"] is None
