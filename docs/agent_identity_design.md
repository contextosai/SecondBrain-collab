# Agent Identity in SecondBrain — Design

> **Status:** design draft, 2026-05-16. Companion to
> [`agent_identity_checklist.md`](./agent_identity_checklist.md). This doc
> audits the current identity surface, identifies gaps, and proposes a
> phased implementation. Industry context lives in
> `vault/05_playbooks/research/2026-05-16-agent-identity.md`.

## 1. Working definition (reproduced)

Agent identity is the **verifiable identity of a software or AI agent as an
actor**, distinct from the human user, organization, app, or runtime it
uses. A useful agent identity must answer:

1. Who is this agent?
2. Who owns or authorized it?
3. What human, org, tenant, or workflow is it acting for?
4. What is it allowed to do, for how long, under what approval gates?
5. Which key, workload, model/runtime, version, policy, or environment
   proves it is really that agent?
6. How are its actions audited, revoked, rotated, and attributed?

## 2. Why now

- SB is repositioning as **durable memory + grounded-citations substrate**
  ([[substrate_pivot]]). Substrate consumers (other agents, MCP clients,
  remote A2A peers) need to verify they're really talking to a SecondBrain
  agent and that an answer was produced by the policy they expect.
- The codebase already has the *pieces* — `AgentManifest`, `A2AAgentCard`,
  `A2AEnvelope`, `A2ACardSigner`, `RunContext`, `automation_tokens`,
  `decisions/`, `policies/injection.py` — but no integrated story. Each
  layer carries part of the answer and they don't share a vocabulary.
- The deep-research note shows the industry is converging on the *shape*
  (unique per-agent identity, scoped tokens, signed claims, runtime
  attestation, traceable owners) but not on a single standard. We need an
  internally coherent model that we can later adapt to Microsoft Entra
  Agent ID, MCP/OAuth, SPIFFE/SPIRE, etc.

## 3. Current state — per question

### Q1: Who is this agent?

**Where answered:**

- `brain/agent_builder/models.py:129` — `AgentManifest{id, name, slug,
  version}`; `id` defaults to `agent-<uuid8>`, `slug` derived from name.
- `brain/a2a/models.py:392` — `A2AAgentCard{agent_id, name, version,
  provider, supported_interfaces, …}`; doc-comment calls `agent_id` "a
  local registry key."
- `brain/a2a/models.py:575` — `A2AAgentCard.local()` synthesises endpoint
  as `internal://a2a/{agent_id}` when none is given.
- `brain/kernel/run_context.py:168` — `RunContext.agent_name` (string) is
  the runtime handle.

**What works:** stable slug + version + manifest id; protocol-aligned card.

**Gaps:**

- No canonical URN. `id`, `slug`, `agent_name`, and `from_agent_id` are all
  strings in different formats with no validator that they refer to the
  same thing.
- Version is on the manifest and the card but not threaded into
  `RunContext.agent_name`, so the event log can't tell which version of
  `meeting_copilot` produced a result.

### Q2: Who owns or authorized it?

**Where answered:**

- `brain/agent_builder/models.py:141` — `AgentManifest.author: str | None`
  — a freeform string.
- `brain/a2a/models.py:366` — `A2AAgentProvider{organization, url}` on the
  card.

**Gaps:**

- `author` is unstructured. There is no `owner_id`, `team_id`, `tenant_id`,
  `created_by`, or `signing_key_id`.
- No **lifecycle status** on the manifest (`active | deprecated | revoked`)
  — a deprecated agent can still mint runs.
- A2A card has `signatures` but no formal binding of "this signer attests
  to ownership."

### Q3: What human/org/tenant/workflow is it acting for?

**Where answered:**

- `brain/kernel/run_context.py:165` — `user_sid: str`, `actor: str = "agent"`,
  `workspace: str | None`, `intent: str`. Per-run.
- `brain/a2a/models.py:186` — `A2APushNotificationConfig.tenant`;
  several A2A request models carry `tenant: str | None`.
- `brain/agent_builder/models.py:191-192` — `A2AEnvelope{from_agent_id,
  to_agent_id, conversation_id}`. No `on_behalf_of` field.

**Gaps:**

- `actor` and `user_sid` are flat strings. There is no `Principal`
  data class that distinguishes user / service / agent and no list/chain
  for delegation.
- A2A envelopes lose the original human after the first hop: a sub-agent
  call carries the parent agent's `from_agent_id`, not the human who
  triggered the parent.
- Tenants are sprinkled across A2A request models but not unified in a
  single place enforced by the runtime.

### Q4: What is it allowed to do, for how long, under what approval gates?

**Where answered:**

- `brain/agent_builder/models.py:102` — `ToolsSpec{mcp_servers,
  tool_allowlist, tool_policies}` on the manifest.
- `brain/agent_builder/models.py:94` — `RuntimeSpec{max_turns,
  token_budget, timeout_s}`.
- `brain/kernel/run_context.py:52` — `RunBudget{max_tool_calls,
  max_cost_usd, max_latency_ms, thinking_budget_tokens}` enforced
  atomically (`claim_tool_call()`).
- `brain/kernel/run_context.py:33` — `SafetyMode{SAFE, NORMAL, STRICT}`;
  `is_safe_mode()` toggles classes of tools.
- `brain/kernel/tooling/permissions.py` + `executor.py` — central
  `ToolPolicy` / `ToolExecutor` evaluating before each call.
- `tests/test_research_brief_agent.py:34` — contracts already carry an
  `approval_tier` (`"gate"` vs auto) and a `tool_allowlist`.
- `brain/policies/injection.py:46` — `identity_override` rule treats
  identity as a defended boundary.

**What works:** strong runtime budget + safety-mode story; manifest-level
allowlist; per-intent approval tier on contracts.

**Gaps:**

- No formal **scope vocabulary** (`memory:read`, `memory:write`,
  `web:fetch`, `email:send`, `spend:usd<=1`). Allowlists are tool names,
  not semantic capabilities — so two agents that both list `WebFetch` can
  reach different domains with the same authority.
- No per-run **expiry on identity** — `RunBudget` is consumption-based,
  not wall-clock. A captured token has no `exp` claim.
- Tool policies are declared on the manifest but there is no canonical
  enforcement point in `A2A` ingress that checks "the caller's claim
  carries the scopes this tool requires."

### Q5: Which key/workload/model/runtime/version/policy/environment proves it is really that agent?

**Where answered:**

- `brain/a2a/card_signing.py:1` — `A2AAgentCardSigner` signs cards with
  HMAC-SHA256 (JWS-style), key stored at `<state>/a2a_card_signing_key.json`.
  Verification via `verify_card`.
- `brain/a2a/models.py:426` — `A2AAgentCard.signatures: list[dict]` holds
  the signed envelope.
- `brain/automation_tokens.py` — hashed invoke-tokens for automations
  (per-automation, plaintext returned once, SHA-256 stored).
- `brain/kernel/run_context.py:182-183` — `RunContext.provider`, `model`
  are present but not signed into anything.

**What works:** card signing is real, verifiable, and key-rotatable in
principle.

**Gaps:**

- **No per-run claim.** The card proves the agent definition was approved;
  it does not prove *this* invocation was produced by *that* approved
  agent running *that* policy. A receiver of an A2A message currently has
  to trust the SQLite queue's transport, not a cryptographic claim.
- The signing key is shared per workspace; there's no agent-specific
  signing key bound to the manifest.
- `model`, `provider`, `policy_profile` on `RunContext` are observable in
  the event log but not part of any signed claim.

### Q6: How are actions audited, revoked, rotated, and attributed?

**Where answered:**

- `brain/decisions/` — `decision_key` namespace (`a.b.c`), `evidence_refs`,
  `support.research.brief` style intents.
- `EventLog.log_action(action_type, description, input_data, output_data)`
  used everywhere (incl. the new `research_deep`).
- `RunContext.to_dict()` (run_context.py:222) emits a full snapshot
  including budget, working_set, IDs — already audit-grade per run.
- `brain/automation_tokens.py` supports rotation by re-issuing a token and
  invalidating the old hash.

**Gaps:**

- No agent **revocation list**. Marking a manifest deprecated does not
  block its `agent_id` from being used at runtime.
- Card-signing key rotation is **not documented or tested** —
  `A2AAgentCardSigner` reads a single file; rotation needs a key id +
  multi-key verifier.
- Logged actions don't always carry the identity claim alongside
  `run_id`/`trace_id` — different subsystems log different subsets.
- No reconstruction tool: given an event, walk back to the principal chain
  and the agent version that produced it.

## 4. Gap summary

| # | Gap                                              | Severity | Phase |
|---|--------------------------------------------------|----------|-------|
| A | No canonical agent URN / version-in-runtime      | Med      | 1     |
| B | `AgentManifest.author` is unstructured           | Med      | 1     |
| C | No `Principal` / delegation chain in `RunContext`| **High** | 2     |
| D | No `on_behalf_of` on `A2AEnvelope`               | **High** | 2     |
| E | No scope vocabulary; allowlists are tool names   | Med      | 3     |
| F | No per-run signed `IdentityClaim`                | **High** | 3     |
| G | No agent revocation enforcement                  | Med      | 4     |
| H | Card-signing key rotation undocumented/untested  | Med      | 4     |
| I | Event log carries identity inconsistently        | Med      | 4     |

## 5. Proposed implementation

Designed to land in four phases, each independently shippable and
behind-the-existing-APIs additive (no breakage of MeetingCopilot, A2A
queue, or AgentBuilder).

### Phase 1 — Naming + ownership (gaps A, B)

Files: `brain/agent_builder/models.py`, `brain/identity/` (new).

1. Add `brain/identity/urn.py` — canonical `AgentURN` parser/formatter:
   `agent:secondbrain/<slug>@<version>` (e.g.
   `agent:secondbrain/meeting-copilot@1.1.0`). Pydantic validator and
   `from_manifest()` helper.
2. Extend `AgentManifest` (non-breaking, fields optional):
   ```python
   class Ownership(BaseModel):
       owner_id: str               # required when set
       owner_kind: Literal["user", "team", "service"] = "user"
       tenant_id: str | None = None
       signing_key_id: str | None = None
       lifecycle: Literal["active", "deprecated", "revoked"] = "active"
       created_by: str | None = None  # agent_urn or user_sid
   ```
   Add `AgentManifest.ownership: Ownership | None = None` (back-compat
   default). Loader emits a warning when `ownership` is missing.
3. Thread `urn` into `RunContext`: add
   `agent_urn: str | None = None`, populate from manifest at run start.
   Event log already serialises `RunContext.to_dict()` → no extra wiring.
4. Tests: `tests/test_identity_urn.py`, `tests/test_manifest_ownership.py`.

### Phase 2 — Principal + delegation chain (gaps C, D)

Files: `brain/identity/principal.py` (new), `brain/kernel/run_context.py`,
`brain/agent_builder/models.py`, `brain/a2a/models.py`.

1. `Principal` dataclass:
   ```python
   @dataclass(frozen=True)
   class Principal:
       kind: Literal["user", "service", "agent", "automation"]
       id: str                       # user_sid / service_id / agent_urn
       tenant_id: str | None = None
       display: str = ""
   ```
2. `PrincipalChain = tuple[Principal, ...]` — ordered, oldest first.
   `RunContext.principal_chain: PrincipalChain = ()`. Construction helpers
   `from_user(user_sid)`, `chain.extend(agent_urn)`.
3. `A2AEnvelope.on_behalf_of: list[Principal] = []`. When a child run is
   forked (`SecondBrainRunner.fork_session`), the child's
   `principal_chain` is `parent.chain + (agent_urn_of_parent,)`.
4. `RunContext.actor` becomes a derived property (`chain[-1].display`)
   while remaining read-only-compatible.
5. Tests: principal-chain extension across fork, A2A round-trip preserves
   `on_behalf_of`, tenant boundary refusal.

### Phase 3 — Scopes + per-run IdentityClaim (gaps E, F)

Files: `brain/identity/scopes.py`, `brain/identity/claim.py` (new),
`brain/agent_builder/models.py`, `brain/kernel/tooling/permissions.py`,
`brain/a2a/grpc_server.py`.

1. Scope vocabulary as a frozen enum, e.g.
   ```python
   class Scope(str, Enum):
       MEMORY_READ = "memory:read"
       MEMORY_WRITE = "memory:write"
       WEB_FETCH = "web:fetch"
       WEB_SEARCH = "web:search"
       EMAIL_SEND = "email:send"
       DECISION_RECORD = "decision:record"
       AGENT_FORK = "agent:fork"
       SPEND_USD_1 = "spend:usd<=1"
       # ...
   ```
   Each `ToolSpec` declares `required_scopes: set[Scope]`. `ToolPolicy`
   verifies the active claim covers them.
2. `AgentManifest.scopes: set[Scope]` (max grant). The granted set on a
   run is the intersection of the manifest, the caller's delegation, and
   the contract's `approval_tier`.
3. `IdentityClaim`:
   ```python
   class IdentityClaim(BaseModel):
       version: Literal["sbid/1"] = "sbid/1"
       agent_urn: str                      # who
       principal_chain: list[Principal]    # for whom
       scopes: list[Scope]                 # what
       not_before: str                     # iso8601
       not_after: str                      # iso8601 (≤ run timeout + slack)
       run_id: str
       provider: str | None
       model: str | None
       policy_profile: str | None
       claim_hash: str                     # sha256(canonical_json)
       signature: str                      # signed by ownership.signing_key_id
       key_id: str
   ```
   Minted at run start (`Mint(agent_manifest, principal_chain,
   requested_scopes, run_ctx) -> IdentityClaim`), attached to
   `RunContext.identity_claim`, propagated into every `ToolExecutor` call
   and every outgoing `A2AEnvelope`.
4. `A2A` ingress (`brain/a2a/grpc_server.py`) verifies the claim's
   signature, expiry, and tenant before accepting.
5. Tests: claim mint/verify round-trip; expired-claim refusal;
   scope-narrowing on `fork_session`; tampered-claim refusal.

### Phase 4 — Revocation, rotation, attribution loop (gaps G, H, I)

Files: `brain/identity/revocation.py` (new), `brain/a2a/card_signing.py`,
`brain/state/event_log.py`, `brain/cli/identity.py` (new).

1. Revocation: `Ownership.lifecycle == "revoked"` is checked at every
   `IdentityClaim.mint`. Add a CLI command
   `sb identity revoke <agent_urn> --reason "..."` that flips lifecycle
   and writes an event.
2. Key rotation: `A2AAgentCardSigner` learns about multiple `key_id`s.
   `keys/active.json` is the current minting key; `keys/trusted/` is the
   acceptance set. `sb identity rotate-key --reason "..."` mints a new
   key, moves the old one into trusted, schedules a deprecation date.
3. Event-log uniformity: helper `log_with_identity(action_type, **kwargs,
   run_ctx)` that always includes `agent_urn`, `principal_chain[0].id`
   (the human at the root), `run_id`, `claim_hash`. Refactor existing
   call-sites incrementally.
4. Attribution CLI: `sb identity trace <event_id|run_id>` walks the event
   log and prints the chain "human → manifest(version) → sub-agents →
   tools → side effects."

## 6. What we are not doing yet

- Asymmetric (Ed25519 / X.509) signing. HMAC is enough for a single
  workspace; multi-organization deployments will need a swap-in but the
  surface (`A2ACardSigner`, `IdentityClaim.signature`) is the same.
- Federation with external identity providers (Entra Agent ID,
  SPIFFE/SPIRE, MCP OAuth). The `agent_urn` + scope vocabulary + claim
  shape is intentionally close enough to map later.
- UI for browsing identities. The CLI surface in Phase 4 is enough for an
  operator workflow; a UI can come once the data is stable.

## 7. Risk register

| Risk | Mitigation |
|---|---|
| Adding required fields breaks existing manifests | All new fields default to `None`/empty; loader emits warnings, not errors, until a deprecation pass |
| Per-run claim minting adds latency | Signing is HMAC-SHA256; expected <1ms. Skip when `safety_mode=SAFE` and run is fully in-process |
| Scope vocabulary explodes | Start with the ~10 enum values listed. Adding scopes is cheap; removing them is not — review additions like any public API |
| Delegation chain becomes a leak channel | `Principal.tenant_id` propagates; A2A ingress refuses cross-tenant chains unless explicitly allowed by manifest |
| Card-signing key compromise | Rotation tooling in Phase 4 is a precondition for shipping Phase 3 to any external surface |

## 8. Open questions

Mirror of the deep-research note's open questions, scoped to SB:

1. What `signing_key_id` format should we adopt — workspace-scoped UUID,
   or owner-rooted (`tenant:<id>:key:<n>`)?
2. Should the `IdentityClaim` be embeddable in MCP responses (so an MCP
   consumer can verify "this answer came from a SecondBrain agent under
   this policy") or kept internal?
3. How do we represent **delegation chains crossing organizations** — do
   we lock to single-tenant until federation is on the roadmap?
4. Which subsystems must refuse to run without an `IdentityClaim` (likely:
   `email`, `web_fetch` to allow-listed domains, `decision.record`) and
   which can run claim-less in dev (likely: `memory:read`, `vault`
   reads)?

## 9. Tracking

- Checklist: [`agent_identity_checklist.md`](./agent_identity_checklist.md).
- Memory: `[[agent-identity-definition]]` (user's canonical framing),
  `[[deep-research-2026-05-16]]` (industry context source).
- Vault: `vault/05_playbooks/research/2026-05-16-agent-identity.md`.
- This doc updates as phases land; each phase should ship with a section
  here moving "Proposed" → "Done @ <commit>".
