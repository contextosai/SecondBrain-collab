export type PermissionMode =
  | "ask"
  | "plan"
  | "auto_edit"
  | "bypass"
  | "read_only"
  | "safe"
  | "full";

export type ApprovalMode = "read_only" | "safe" | "full" | "suggest" | "auto-edit" | "full-auto";
export type ConversationMode = "ask" | "plan" | "decide" | "reflect" | "execute" | "brief";
export type WebMode = "on" | "off" | "auto";
export type ThinkLevel = "off" | "low" | "medium" | "high";

export interface TrustFinding {
  severity: "risk" | "warn" | "info" | string;
  code: string;
  message: string;
}

export interface PrivacyAudit {
  version: number;
  generated_at: string;
  posture: string;
  summary: {
    permission_mode: string;
    approval_mode: string;
    network_enabled: boolean;
    external_connectors_enabled: number;
    pending_approval_requests: number;
    pending_governed_actions: number;
    provider_keys_from_env: number;
    provider_keys_in_keychain: number;
    finding_counts: Record<string, number>;
  };
  paths: {
    repo_root?: string;
    config_path: string;
    config_exists?: boolean;
    state_dir: string;
    state_dir_exists?: boolean;
    vault: string;
    vault_exists?: boolean;
    prompts_dir?: string;
    wiki_dir?: string;
    allowed_file_roots: string[];
    plaintext_env_files: Array<{ name: string; path: string; exists: boolean }>;
    state_databases: Array<{ database: string; path: string; exists: boolean; filename?: string }>;
  };
  permissions: {
    permission_mode: string;
    approval_mode: string;
    mode_source: string;
    bypass_enabled: boolean;
    redact_logs: boolean;
    read_only_default?: boolean;
    allowed_capabilities: string[];
    read_only_capabilities: string[];
    blocked_terms: string[];
    rules: Array<{ effect: string; capability_pattern: string; args_pattern?: string | null }>;
  };
  storage: Record<string, unknown>;
  secrets: {
    known_provider_keys: Array<{ name: string; source: string; configured: boolean }>;
    stored_key_names?: string[];
    source_counts: Record<string, number>;
    plaintext_env_key_count?: number;
  };
  network: {
    network_enabled: boolean;
    web_fetch: {
      enabled: boolean;
      allow_domains: string[];
      deny_domains?: string[];
      cache_enabled?: boolean;
      timeout_s?: number;
    };
    shell_exec: {
      enabled: boolean;
      allowlist: string[];
      denylist?: string[];
      cwd_root?: string;
      timeout_s?: number;
    };
    connectors: Array<Record<string, unknown>>;
    enabled_connector_count: number;
    mcp_servers: Array<Record<string, unknown>>;
    enabled_mcp_server_count: number;
    mcp_stdio_allowed_commands?: string[];
  };
  approvals: {
    available: boolean;
    error?: string;
    request_counts: { pending: number; pending_stale: number };
    recent_pending_requests?: Array<Record<string, unknown>>;
    saved_rule_count: number;
    saved_rules_by_scope: Record<string, number>;
    saved_rules_by_decision: Record<string, number>;
    global_allow_rule_count: number;
  };
  governed_actions: {
    available: boolean;
    error?: string;
    pending_approval_count: number;
    recent_pending?: Array<Record<string, unknown>>;
  };
  consent: {
    record_count: number;
    granted_count: number;
    denied_count: number;
  };
  tool_surface: {
    default_profile: string;
    profile_count: number;
    profiles?: Record<string, Record<string, unknown>>;
    available_tool_sets?: string[];
    configured_tool_sets: string[];
    configured_tool_set_usage?: Record<string, number>;
    profile_web_modes: Record<string, number>;
    tool_set_risk: Record<string, { locality: string; highest_action: string }>;
  };
  findings: TrustFinding[];
  recommendations: string[];
}

export interface PermissionExplanation {
  version: number;
  generated_at: string;
  effective: {
    permission_mode: string;
    approval_mode: string;
    mode_source: string;
    bypass_enabled: boolean;
    redact_logs: boolean;
    rules_count: number;
  };
  mode_aliases: Array<{ approval_mode: string; permission_mode: string; summary: string }>;
  action_classes: Array<{ class: string; description: string; effective_default: string }>;
  approval_flow: string[];
  trust_boundaries: string[];
  inspection_commands: Record<string, string>;
  rules: Array<{ effect: string; capability_pattern: string; args_pattern?: string | null }>;
}

export interface UiBootstrap {
  service: {
    name: string;
    schema_version: string;
    schema_hash: string;
    root_command: string;
    state_dir: string;
    auth_required: boolean;
    approvals_enforced: boolean;
  };
  schema: {
    command_count: number;
    group_count: number;
  };
  readiness: {
    config_present: boolean;
    vault_exists: boolean;
    vault_doc_count: number;
    promoted_knowledge_ready: boolean;
    promoted_knowledge_count: number;
    context_index_ready: boolean;
    context_item_count: number;
    recent_session_count: number;
    recent_session_ids: string[];
    first_run: boolean;
  };
  runtime: {
    default_provider: string;
    default_profile: string;
    providers: ProviderOption[];
    agent_profiles: AgentProfileSummary[];
    permission_modes: PermissionMode[];
    approval_modes: ApprovalMode[];
    web_modes: WebMode[];
    think_levels: ThinkLevel[];
  };
  counts: {
    pending_approvals: number;
    workflow_automations: number;
    session_automations?: number;
  };
  feature_flags: Record<string, boolean>;
}

export type ContentArtifactKind =
  | "skill"
  | "workflow_skill"
  | "prompt_spec"
  | "marketing_prompt"
  | "template_markdown";

export interface ContentDiagnostic {
  severity: "error" | "warning";
  rule: string;
  message: string;
  path?: string | null;
  line?: number | null;
}

export interface ContentValidationResult {
  artifact_id: string;
  status: "valid" | "warning" | "error";
  diagnostics: ContentDiagnostic[];
  preview: string;
}

export interface ContentCommitSummary {
  hash: string;
  short_hash: string;
  author: string;
  authored_at: string;
  subject: string;
}

export interface ContentArtifactSummary {
  artifact_id: string;
  kind: ContentArtifactKind;
  title: string;
  path: string;
  language: "markdown" | "yaml";
  base_hash: string;
  git_status: string;
  validation: ContentValidationResult;
  last_commit: ContentCommitSummary | null;
  metadata: Record<string, unknown>;
}

export interface ContentArtifactDetail extends ContentArtifactSummary {
  content: string;
  preview: string;
}

export interface ContentConflictDetail {
  status: "conflict";
  message: string;
  current_hash?: string;
  current_content?: string;
}

export interface ContentVersionResponse {
  artifact_id: string;
  committed: boolean;
  commit: ContentCommitSummary | null;
  message: string;
  history: ContentCommitSummary[];
}

export interface AgentProfileSummary {
  name: string;
  description: string;
  web_mode: WebMode;
  think_level: ThinkLevel;
  top_k: number;
  max_steps: number;
  timeout_s: number;
  tool_sets: string[];
  lane: string;
  is_default: boolean;
}

export interface SessionOverview {
  session_id: string;
  title: string;
  provider: string;
  model: string;
  web_mode: string;
  updated_at: string;
  created_at: string;
  message_count: number;
  last_role?: string;
  last_message_preview?: string;
  background_session?: BackgroundSessionRecord | null;
}

export interface BackgroundSessionCheckpoint {
  checkpoint_id?: number | null;
  session_id: string;
  sequence: number;
  checkpoint_type: string;
  status: string;
  summary_text: string;
  resume_cursor?: string | null;
  created_at: string;
}

export interface BackgroundSessionArtifact {
  artifact_id: string;
  session_id: string;
  artifact_type: string;
  title: string;
  uri: string;
  media_type: string;
  role: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export type AgentHealthTone = "neutral" | "good" | "live" | "warn" | "bad";
export type AgentHealthSeverity = "info" | "warning" | "critical";

export interface AgentHealthRiskFlag {
  code: string;
  label: string;
  severity: AgentHealthSeverity;
  detail?: string;
}

export interface AgentHealthEventSummary {
  event_id?: number | null;
  type: string;
  ts: string;
  summary: string;
  subject?: unknown;
  outcome?: unknown;
  reason?: unknown;
}

export interface AgentHealthSafePoint {
  kind?: string;
  summary?: string;
  created_at?: string | null;
  resume_cursor?: string | null;
  source_event_id?: number | null;
}

export interface AgentHealthSnapshot {
  session_id: string;
  status: string;
  tone: AgentHealthTone;
  score: number;
  label: string;
  summary: string;
  risk_flags: AgentHealthRiskFlag[];
  last_event?: AgentHealthEventSummary | null;
  last_tool?: {
    id?: string | number | null;
    name: string;
    status: string;
    latency_ms?: number | null;
    created_at?: string | null;
  } | null;
  audit_trail?: Array<{
    kind: string;
    label: string;
    status?: string;
    ts?: string;
    event_id?: number | string | null;
    why?: string;
    policy?: string;
    evidence?: string;
    changed?: string;
    ref?: unknown;
  }>;
  warnings: Array<{
    code: string;
    severity: AgentHealthSeverity;
    summary: string;
    source?: string;
  }>;
  approvals: {
    waiting: boolean;
    pending_request_id?: string | null;
    policy_decision_count: number;
    last_policy_decision?: AgentHealthEventSummary | null;
  };
  evidence: {
    latest_checkpoint?: AgentHealthSafePoint | null;
    latest_artifact?: {
      artifact_id?: string | null;
      artifact_type?: string | null;
      title?: string | null;
      uri?: string | null;
      role?: string | null;
      created_at?: string | null;
    } | null;
    recent_tool_outcome?: AgentHealthEventSummary | null;
    last_output?: string;
  };
  memory: {
    scope: string;
    proposals: number;
    recent_events: Array<{
      event_id?: number | null;
      session_id?: string;
      ts?: string;
      type: string;
      payload: Record<string, unknown>;
    }>;
    spaces?: Array<{
      space: string;
      owner: string;
      source?: string;
      timestamp?: string;
      confidence?: number | null;
      proposals?: number;
      events?: number;
      promoted_memory_ids?: string[];
      avg_confidence?: number | null;
      rollback?: string;
    }>;
    provenance: {
      source_run_id: string;
      store: string;
      timestamp?: string;
      confidence?: number | null;
      rollback?: string;
    };
  };
  budget: {
    events: number;
    tool_calls: number;
    failed_tool_calls: number;
    max_tool_latency_ms?: number | null;
    loop_warnings: number;
    context_warnings: number;
    transport_diagnostics: number;
    input_tokens?: number;
    output_tokens?: number;
    total_tokens?: number;
    cost_usd?: number | null;
    context_usage_pct?: number | null;
    context_tokens_used?: number | null;
    context_budget_tokens?: number | null;
  };
  audit: {
    events: number;
    tool_calls: number;
    policy_decisions: number;
    checkpoints: number;
    artifacts: number;
    memory_proposals: number;
    warning_events?: number;
  };
  policy?: {
    health?: AgentHealthPolicy;
    enforcement?: {
      status?: string;
      action?: string;
      trigger?: string;
      request_id?: string | null;
      last_request_id?: string | null;
      fingerprint?: string;
      approved_fingerprint?: string;
      enforced_at?: string;
      approved_at?: string;
      denied_at?: string;
      breaches?: AgentHealthRiskFlag[];
      budget?: Record<string, unknown>;
    };
  };
  recovery: {
    can_resume: boolean;
    can_branch: boolean;
    can_cancel: boolean;
    hint: string;
    safe_point?: AgentHealthSafePoint | null;
    approval_request_id?: string | null;
  };
}

export interface AgentHealthPolicy {
  enabled?: boolean;
  action?: "approval" | "pause";
  min_score?: number | null;
  max_runtime_minutes?: number | null;
  max_total_tokens?: number | null;
  max_cost_usd?: number | null;
  max_context_usage_pct?: number | null;
  max_failed_tool_calls?: number | null;
  max_loop_warnings?: number | null;
  max_repeated_plan_events?: number | null;
  max_tool_latency_ms?: number | null;
  max_events_without_evidence?: number | null;
  escalate_on_warning?: boolean;
}

export interface AgentHealthStreamEnvelope {
  type: "health_snapshot";
  payload: Record<string, unknown> & {
    session_id: string;
    session?: BackgroundSessionRecord;
    health: AgentHealthSnapshot;
  };
}

export interface BackgroundSessionRecord {
  session_id: string;
  engine: "native" | "claude" | "codex";
  runner_kind: "chat" | "agentic" | "bridge";
  status: "queued" | "running" | "awaiting_approval" | "paused" | "recovering" | "completed" | "failed" | "cancelled";
  title: string;
  goal: string;
  cwd?: string | null;
  provider: string;
  model: string;
  web_mode: string;
  top_k: number;
  agent_profile: string;
  permission_mode: string;
  approval_mode: string;
  think_level: string;
  task_graph_id?: string | null;
  workspace_id?: string | null;
  approval_request_id?: string | null;
  process_id?: number | null;
  attempt_count?: number;
  max_retries?: number;
  expires_at?: string | null;
  parent_session_id?: string | null;
  branch_source_event_id?: number | null;
  branch_resume_cursor?: string | null;
  last_heartbeat_at?: string | null;
  last_error: string;
  last_output: string;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  ended_at?: string | null;
  health?: AgentHealthSnapshot;
}

export interface WorkforceRoleSummary {
  id: string;
  goal?: string;
  skills?: string[];
  toolsets?: string[];
  engine?: "native" | "claude" | "codex" | string;
  runner_kind?: "chat" | "agentic" | "bridge" | string;
  provider?: string | null;
  model?: string | null;
  permission_mode?: string;
  approval_mode?: string | null;
  write_capable?: boolean;
  runtime_budget_minutes?: number;
}

export interface WorkforceSummary {
  id: string;
  version: string;
  title: string;
  description?: string;
  tags: string[];
  schedule?: string | null;
  roles: string[];
  role_count?: number;
  source_path: string;
  source_type?: "built_in" | "local_overlay" | "external" | string;
  enabled?: boolean;
  dashboard_summary?: WorkforceDashboard["summary"];
}

export interface WorkforceDetail {
  id: string;
  version: string;
  title: string;
  description?: string;
  tags: string[];
  project_selector?: Record<string, unknown>;
  roles: WorkforceRoleSummary[];
  schedule?: string | null;
  memory?: Record<string, unknown>;
  provider_policy?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
  spec_version?: string;
  source_path: string;
  source_type?: "built_in" | "local_overlay" | "external" | string;
  enabled?: boolean;
}

export interface WorkforceRunRecord {
  run_id: string;
  workforce_id: string;
  workforce_version: string;
  status: string;
  title: string;
  dashboard_uri: string;
  selected_project_ids: string[];
  role_runs: Array<Record<string, unknown>>;
  metadata: Record<string, unknown>;
  error?: string;
  created_at: string;
  updated_at: string;
}

export interface WorkforceLesson {
  lesson_id: string;
  workforce_id: string;
  run_id?: string | null;
  project_id?: string | null;
  title: string;
  body: string;
  status: "proposed" | "reviewed" | "promoted" | "rejected" | string;
  evidence_refs: string[];
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  promoted_at?: string | null;
}

export interface WorkforceProposal {
  proposal_id: string;
  workforce_id: string;
  run_id?: string | null;
  role_id?: string | null;
  project_id?: string | null;
  kind: "risk" | "task" | "memory" | "knowledge" | "replay_case" | "draft" | "follow_up" | "runbook" | string;
  title: string;
  body: string;
  status: "proposed" | "reviewed" | "rejected" | string;
  target_type: string;
  target_ref: string;
  evidence_refs: string[];
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface WorkforceDashboard {
  generated_at: string;
  workforce_id?: string | null;
  runs: WorkforceRunRecord[];
  lessons: WorkforceLesson[];
  proposals: WorkforceProposal[];
  artifacts: Array<Record<string, unknown>>;
  summary: {
    run_count?: number;
    lesson_count?: number;
    pending_lesson_count?: number;
    role_run_count?: number;
    artifact_count?: number;
    proposal_count?: number;
    pending_proposal_count?: number;
    proposal_status_counts?: Record<string, number>;
    proposal_kind_counts?: Record<string, number>;
    [key: string]: unknown;
  };
}

export interface WorkforceCapabilities {
  toolsets: string[];
  workflow_skills: Array<{
    ref: string;
    name: string;
    description: string;
    source_dir: string;
  }>;
  providers: string[];
  overlay_dir: string;
  review_first_defaults: Record<string, unknown>;
}

export interface WorkforceTemplate {
  template_id: string;
  title: string;
  description: string;
  source_workforce_id?: string | null;
  spec: WorkforceAuthoringPayload;
}

export interface WorkforceAuthoringPayload {
  id: string;
  version: string;
  title: string;
  description?: string;
  tags?: string[];
  project_selector?: {
    project_ids?: string[];
    active?: boolean;
    limit?: number;
  };
  roles: WorkforceRoleSummary[];
  schedule?: string | null;
  memory?: Record<string, boolean>;
  provider_policy?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
  spec_version?: string;
}

export interface WorkforceValidationResult {
  valid: boolean;
  errors: string[];
  spec?: WorkforceAuthoringPayload | null;
  yaml: string;
  created?: boolean;
  updated?: boolean;
  path?: string;
  workforce?: WorkforceDetail;
}

export interface ChatMessage {
  id?: string;
  session_id?: string;
  role: string;
  content: string;
  created_at?: string;
  timestamp?: string;
  tokens_estimate?: number | null;
  metadata?: Record<string, unknown>;
}

export interface ChatEvent {
  event_id: number;
  session_id: string;
  ts: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface ToolCallRow {
  id: number;
  session_id: string;
  tool_name: string;
  tool_args_json: unknown;
  tool_result_json: unknown;
  status: string;
  latency_ms: number | null;
  created_at: string;
  trace_id?: string;
  metadata_json?: unknown;
}

export interface SessionInspectionEvent {
  event_id?: number | null;
  session_id?: string;
  ts?: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface SessionInspection {
  recent_tool_outcomes: SessionInspectionEvent[];
  policy_decisions: SessionInspectionEvent[];
  compaction_warnings: SessionInspectionEvent[];
  transport_diagnostics: SessionInspectionEvent[];
  loop_warnings: SessionInspectionEvent[];
  counts: {
    tool_outcome_count?: number;
    policy_decision_count?: number;
    context_warning_count?: number;
    context_compaction_count?: number;
    compaction_warning_count?: number;
    transport_diagnostic_count?: number;
    loop_warning_count?: number;
    scanned_event_count?: number;
  };
}

export type QuotaDecisionStatus =
  | "allowed"
  | "warned"
  | "approval_required"
  | "paused"
  | "blocked";

export type QuotaEnforcementMode = "observe" | "approval" | "pause" | "hard_stop";

export interface QuotaUsagePayload {
  input_tokens?: number;
  output_tokens?: number;
  cache_read_tokens?: number;
  cache_creation_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  total_tokens?: number;
  cost_usd?: number | null;
  estimated_cost_usd?: number | null;
  usage_available?: boolean;
  provider?: string;
  model?: string;
  session_id?: string;
  turn_id?: string;
  source?: string;
}

export interface QuotaBudgetPayload extends QuotaUsagePayload {
  turns?: number;
  context_tokens?: number | null;
  context_usage_pct?: number | null;
  max_session_tokens?: number | null;
  remaining_session_tokens?: number | null;
  max_cost_usd?: number | null;
  remaining_cost_usd?: number | null;
  max_context_usage_pct?: number | null;
}

export interface QuotaRiskPayload {
  code?: string;
  label?: string;
  severity?: string;
  detail?: string;
  value?: unknown;
  threshold?: unknown;
}

export interface QuotaDecisionPayload {
  status?: QuotaDecisionStatus;
  reason?: string;
  breaches?: QuotaRiskPayload[];
  warnings?: QuotaRiskPayload[];
  budget?: QuotaBudgetPayload;
  fingerprint?: string;
  mode?: QuotaEnforcementMode;
  stage?: string;
}

export interface QuotaLedgerPayload {
  session_id?: string;
  turn_id?: string;
  usage?: QuotaUsagePayload;
  turns?: number;
  context_tokens?: number | null;
  context_usage_pct?: number | null;
}

export interface QuotaPayload {
  policy?: Record<string, unknown>;
  ledger?: QuotaLedgerPayload;
  budget?: QuotaBudgetPayload;
  decision?: QuotaDecisionPayload;
}

export interface ChatSessionDetail {
  session: SessionOverview;
  background_session?: BackgroundSessionRecord | null;
  active_turn?: {
    session_id: string;
    turn_id: string;
    status: string;
    cancel_requested?: boolean;
  } | null;
  checkpoints?: BackgroundSessionCheckpoint[];
  background_artifacts?: BackgroundSessionArtifact[];
  resume_points?: Array<Record<string, unknown>>;
  subagents?: Array<Record<string, unknown>>;
  messages: ChatMessage[];
  events: ChatEvent[];
  tool_calls: ToolCallRow[];
  cognition?: Record<string, unknown> | null;
  inspection?: SessionInspection;
  quota?: QuotaPayload | null;
  health?: AgentHealthSnapshot | null;
  stats: {
    message_count: number;
    event_count: number;
    tool_call_count: number;
    tool_outcome_count?: number;
    policy_decision_count?: number;
    context_warning_count?: number;
    context_compaction_count?: number;
    transport_diagnostic_count?: number;
    loop_warning_count?: number;
  };
}

export interface BackgroundSessionDetail {
  session: BackgroundSessionRecord;
  checkpoints: BackgroundSessionCheckpoint[];
  artifacts?: BackgroundSessionArtifact[];
  chat?: ChatSessionDetail;
  health?: AgentHealthSnapshot;
  runtime_events?: RuntimeEventRecord[];
  resume_hints?: Array<Record<string, unknown>>;
}

export interface RuntimeEventRecord {
  event_type: string;
  surface: string;
  session_id?: string | null;
  turn_id?: string | null;
  trace_id?: string | null;
  status: string;
  subject: string;
  payload: Record<string, unknown>;
  timestamp: string;
  source_event_id?: number | null;
}

export interface SuperpowerHarnessStatus {
  id: string;
  label: string;
  binary: string;
  binary_path: string;
  installed: boolean;
  available: boolean;
  version: string;
  install_pkg: string;
  install_hint: string;
  best_for: string;
  capabilities: Record<string, boolean>;
}

export interface SuperpowerSessionRecord {
  bridge: string;
  name: string;
  session_id: string;
  work_dir: string;
  created_at: number;
  last_used_at: number;
  metadata: Record<string, unknown>;
}

export interface SuperpowersStatus {
  harnesses: SuperpowerHarnessStatus[];
  sessions: SuperpowerSessionRecord[];
  commands: string[];
}

export interface ChatSendRequest {
  message: string;
  session_id?: string | null;
  project_id?: string | null;
  provider: string;
  model?: string | null;
  web_mode: WebMode;
  top_k: number;
  agent_profile?: string | null;
  conversation_mode?: ConversationMode | null;
  apply_plan_id?: string | null;
  permission_mode?: string | null;
  approval_mode?: ApprovalMode | null;
  think_level?: ThinkLevel | null;
  antahkarana_enabled?: boolean | null;
  skills_enabled?: boolean | null;
  skills_debug?: boolean | null;
  tool_sets?: string[] | null;
  stream: boolean;
}

export interface ApprovalRequest {
  request_id: string;
  session_id: string;
  agent_id: string;
  tool_name: string;
  payload: Record<string, unknown>;
  status: string;
  created_at: string;
  resolved_at?: string | null;
  subject?: string | null;
  display?: string | null;
  reason?: string | null;
  pattern?: string | null;
  command_display?: string | null;
  cwd?: string | null;
  preview_kind?: string | null;
  preview_title?: string | null;
  preview_text?: string | null;
  persist_rule_supported?: boolean;
  chat_message?: string | null;
  chat_provider?: string | null;
  chat_model?: string | null;
  slash_input?: string | null;
  goal?: string | null;
  background_session_id?: string | null;
  tool_arguments?: Record<string, unknown> | null;
  tool_args?: Record<string, unknown> | null;
  tool_id?: string | null;
  rule_scope_options?: Array<{
    value: "agent" | "person" | "global";
    label: string;
    description: string;
  }>;
  default_rule_scope?: "agent" | "person" | "global" | null;
}

export interface SearchResultItem {
  item_id: string;
  source_type: string;
  title: string;
  snippet: string;
  score: number;
  metadata: Record<string, unknown>;
  why_matched?: string | null;
  promoted_state?: string | null;
  source_freshness?: string | null;
  actions_available?: string[];
}

export interface ContextPackRoutingHints {
  subsystems: string[];
  suggested_agent?: string | null;
  confidence: number;
  reason: string;
}

export interface ContextPackDurableFact {
  memory_id: string;
  category: string;
  text: string;
  score: number;
  evidence_refs: string[];
}

export interface ContextPackRelevantFact {
  path: string;
  anchor: string;
  text: string;
  score: number;
}

export interface ContextPackDecisionRef {
  decision_id: string;
  title: string;
  rationale?: string | null;
  source_path?: string | null;
}

export interface ContextPackConflict {
  artifact_id: string;
  text: string;
  score: number;
}

export interface ContextPackTaskStep {
  step_id: string;
  title: string;
  dependencies: string[];
  tool_requirements: string[];
  risk_level: "low" | "medium" | "high";
}

export interface ContextPackSummary {
  pack_id: string;
  created_at: string;
  intent: string;
  pack_strategy: string;
  web_mode: "off" | "auto" | "on";
  durable_fact_count: number;
  relevant_fact_count: number;
  decision_count: number;
  open_loop_count: number;
  evidence_count: number;
  conflict_count: number;
  suggested_step_count: number;
}

export interface ContextPackDetail {
  schema_version: string;
  pack_id: string;
  created_at: string;
  intent: string;
  constraints: string[];
  preferences: string[];
  durable_facts: ContextPackDurableFact[];
  relevant_facts: ContextPackRelevantFact[];
  prior_decisions: ContextPackDecisionRef[];
  open_loops: string[];
  episode_state: Array<{ episode_id: string; summary: string; score: number }>;
  evidence: ContextPackRelevantFact[];
  conflicts: ContextPackConflict[];
  pack_strategy: string;
  suggested_plan: ContextPackTaskStep[];
  allowed_actions: string[];
  success_criteria: string[];
  policy_controls: Record<string, unknown>;
  routing_hints?: ContextPackRoutingHints | null;
  web_mode: "off" | "auto" | "on";
  functional_state?: Record<string, unknown> | null;
}

export type KnowledgeConvertTarget = "memory" | "wiki" | "task" | "decision";

export interface KnowledgeItemDetail {
  item_id: string;
  source_type: string;
  title: string;
  actions_available?: string[];
  payload: Record<string, unknown>;
}

export interface KnowledgeConvertResponse {
  ok: boolean;
  target: KnowledgeConvertTarget;
  source_item_id: string;
  created: Record<string, unknown>;
}

export interface HomeSummary {
  counts: {
    sessions: number;
    runs: number;
    pending_approvals: number;
    automations: number;
    workflow_automations: number;
    session_automations?: number;
    memory: Record<string, number>;
  };
  recent: {
    sessions: SessionOverview[];
    runs: Record<string, unknown>[];
    events: Record<string, unknown>[];
    approvals: ApprovalRequest[];
  };
  today: {
    daily_brief: {
      headline: string;
      summary: string;
    };
    recommended_actions: string[];
    active_goals: Array<Record<string, unknown>>;
    tensions: Array<Record<string, unknown>>;
    open_loops: Array<Record<string, unknown>>;
    fresh_captures: Array<Record<string, unknown>>;
    memory_updates: Array<Record<string, unknown>>;
    interventions: Array<Record<string, unknown>>;
    cognition: Record<string, unknown>;
  };
  readiness: UiBootstrap["readiness"];
}

export interface CliFlag {
  name: string;
  flags: string[];
  help: string;
  type: string;
  default: unknown;
  required: boolean;
  multiple: boolean;
  choices: string[];
  is_bool_flag: boolean;
  is_flag: boolean;
}

export interface CliArgument {
  name: string;
  help: string;
  type: string;
  required: boolean;
  nargs?: number;
}

export interface CliCommand {
  path_str: string;
  description: string;
  effect: string;
  help: string;
  examples: string[];
  arguments: CliArgument[];
  flags: CliFlag[];
}

export interface CliSchema {
  schema_version: string;
  root_command: string;
  stats: {
    total: number;
    groups: number;
  };
  commands: CliCommand[];
}

export interface ChatStreamEnvelope {
  type: string;
  payload: Record<string, unknown>;
}

export interface ImprovementSessionRunRequest {
  session_id: string;
  provider?: string | null;
  attempts?: number | null;
  metric_threshold?: number;
  judge_threshold?: number;
  synthetic_guards?: string[];
  synthetic_pack?: string;
  stream: boolean;
}

export interface ConversationJudgeScores {
  helpfulness: number;
  groundedness: number;
  tool_restraint: number;
  clarity: number;
  overall_quality: number;
  average: number;
  bottleneck: string;
  rationale: string;
}

export interface SessionImprovementIteration {
  iteration: number;
  run_id: string;
  status: string;
  deterministic_score?: number | null;
  llm_judge_average?: number | null;
  judge_scores?: ConversationJudgeScores | null;
  replay_passed?: boolean | null;
  replay_score?: number | null;
  guard_regressed: boolean;
  thresholds_met: boolean;
  candidate_commit?: string | null;
  notes: string[];
  metadata: Record<string, unknown>;
}

export interface SessionImprovementSummary {
  session_id: string;
  route: string;
  lane?: string | null;
  source_case_id?: string | null;
  metric_threshold: number;
  judge_threshold: number;
  baseline_deterministic_score?: number | null;
  baseline_judge?: ConversationJudgeScores | null;
  thresholds_met: boolean;
  best_iteration?: number | null;
  iterations: SessionImprovementIteration[];
  remaining_risks: string[];
  synthetic_guard_summary: Record<string, unknown>;
  metadata: Record<string, unknown>;
}

export interface ImprovementRunReport {
  run_id: string;
  batch_id: string;
  created_at: string;
  finished_at?: string | null;
  status: string;
  artifacts_dir: string;
  intake_path: string;
  route_runs: Array<Record<string, unknown>>;
  case_results: Array<Record<string, unknown>>;
  session_summary?: SessionImprovementSummary | null;
  metadata: Record<string, unknown>;
}

export interface ImprovementStreamEnvelope {
  type: string;
  payload: Record<string, unknown>;
}

export interface StreamEvent {
  ts: string;
  type: string;
  label: string;
}

export interface CognitionLayer {
  id: string;
  name?: string;
  display_name?: string;
  label?: string;
  influence?: string;
  source_status?: string;
  runtime_responsibility?: string;
  health?: Record<string, unknown>;
  recent_events?: Array<Record<string, unknown>>;
}

export interface CognitionSummary {
  enabled: boolean;
  registered_layers: string[];
  current: Record<string, unknown>;
  identity: Record<string, unknown>;
  active_goals: Array<Record<string, unknown>>;
  pending_actions: Array<Record<string, unknown>>;
  regrets: Array<Record<string, unknown>>;
  focus_mode: Record<string, unknown>;
  reflection: Record<string, unknown>;
  layers: CognitionLayer[];
  layer_catalog?: Record<string, CognitionLayer>;
  trace: Array<Record<string, unknown>>;
}

export interface QualityRunRef {
  quality_run_id: string;
  trace_id?: string | null;
  session_id?: string | null;
  run_id?: string | null;
  route?: string | null;
  lane?: string | null;
  source_kind: string;
}

export interface QualityDimensions {
  completion_rate?: number | null;
  failure_rate?: number | null;
  blocked_rate?: number | null;
  latency_p50_ms?: number | null;
  latency_p95_ms?: number | null;
  retrieval_quality?: number | null;
  groundedness?: number | null;
  faithfulness?: number | null;
  tool_correctness?: number | null;
  tool_restraint?: number | null;
  clarity?: number | null;
  overall_score?: number | null;
}

export interface QualityRunSummary {
  quality_run_id: string;
  ref: QualityRunRef;
  status: string;
  gate?: string | null;
  overall_score: number;
  dimensions: QualityDimensions;
  source_kinds: string[];
  regression_flags: string[];
  signal_count: number;
  event_count: number;
  tool_call_count: number;
  approvals_count: number;
  latest_update: string;
  title: string;
  subtitle: string;
  metadata: Record<string, unknown>;
}

export interface QualitySuiteSummary {
  suite_id: string;
  family: string;
  suite_name: string;
  status: string;
  total: number;
  passed: number;
  failed: number;
  avg_score: number;
  coverage_targets: string[];
  updated_at: string;
  metadata: Record<string, unknown>;
}

export interface QualityGateDecision {
  gate_id: string;
  gate: string;
  relevant_surface: string;
  total_traces: number;
  failure_rate: number;
  blocked_rate: number;
  recursive_budget_block_count: number;
  recursive_budget_block_rate: number;
  p95_latency_ms: number;
  reasons: string[];
  metrics: Record<string, unknown>;
  updated_at: string;
}

export interface QualityCoverageRow {
  surface: string;
  route_or_lane: string;
  source_of_truth: string;
  deterministic_checks: string[];
  judge_checks: string[];
  scenario_checks: string[];
  release_gate_inputs: string[];
  coverage_gap: boolean;
}

export interface QualitySummaryResponse {
  counts: {
    runs: number;
    suites: number;
    regressions: number;
    coverage_gaps: number;
  };
  cards: {
    overall_score: number;
    gate: string;
    failure_rate: number;
    blocked_rate: number;
    p95_latency_ms: number;
  };
  latest_gate: QualityGateDecision;
  recent_runs: QualityRunSummary[];
  top_regressions: Array<Record<string, unknown>>;
  suite_health: QualitySuiteSummary[];
  coverage: QualityCoverageRow[];
}

export interface QualityRunDetail {
  summary: QualityRunSummary;
  trace?: Record<string, unknown> | null;
  events: Array<Record<string, unknown>>;
  tool_calls: Array<Record<string, unknown>>;
  eval_outcomes: Array<Record<string, unknown>>;
  approvals: Array<Record<string, unknown>>;
  improvement?: Record<string, unknown> | null;
  autotune?: Record<string, unknown> | null;
  suite?: Record<string, unknown> | null;
}

export interface ContextBudgetDiagnostics {
  max_tokens?: number | null;
  used_tokens_estimate?: number;
  reserved_for_reasoning_estimate?: number;
  top_token_consuming_sources?: Array<Record<string, unknown>>;
  low_value_retrieved_chunks?: Array<Record<string, unknown>>;
  duplicate_context?: Array<Record<string, unknown>>;
  stale_memories?: Array<Record<string, unknown>>;
  recommended_pruning?: Array<string | Record<string, unknown>>;
  max_promoted_items_per_type?: number | null;
  max_raw_evidence_items?: number | null;
  [key: string]: unknown;
}

export interface ContextRankHint {
  source?: string;
  source_key?: string;
  action?: string;
  weight?: number;
  reason?: string;
  managed_by?: string;
  metadata?: Record<string, unknown>;
}

export interface ContextRankHintsPayload {
  schema_version?: string;
  generated_at?: string;
  hint_count: number;
  hints: ContextRankHint[];
}

export interface ContextRankHintCleanup {
  schema_version?: string;
  mode: string;
  rank_hints_path?: string;
  archive_path?: string;
  existing_count?: number;
  current_diagnostic_count?: number;
  resolved_count?: number;
  preserved_unmanaged_count?: number;
  resulting_count?: number;
  resolved_hints?: ContextRankHint[];
  writes?: string[];
}

export interface ContextDoctorReport {
  status: string;
  warnings: string[];
  file_hashes: {
    tracked: number;
    stale: Array<Record<string, unknown>>;
    missing: Array<Record<string, unknown>>;
  };
  vector_index: {
    count: number;
    stale_paths: Array<Record<string, unknown>>;
    error?: string | null;
  };
  promoted_artifacts: {
    checked: number;
    missing: Array<Record<string, unknown>>;
  };
  memory_index: Record<string, unknown>;
  context_budget: ContextBudgetDiagnostics;
  rank_hints?: ContextRankHintsPayload;
  rank_hints_written?: boolean;
  rank_hints_path?: string;
  rank_hints_cleanup?: ContextRankHintCleanup;
}

export interface ContextBudgetActionResponse {
  context_doctor: ContextDoctorReport;
  rank_hints: ContextRankHintsPayload;
  rank_hints_written?: boolean;
  rank_hints_path?: string;
  rank_hints_cleanup?: ContextRankHintCleanup;
}

export type CapabilityState = "supported" | "unsupported" | "partial" | "unknown" | string;

export interface ProviderCapability {
  name?: string;
  provider?: string;
  family?: string;
  default_model?: string | null;
  configured?: boolean;
  streaming?: boolean;
  tool_calls?: boolean;
  structured_output?: boolean;
  model_discovery?: boolean;
  embeddings?: boolean;
  local_offline?: boolean;
  api_key_required?: boolean;
  setup_requirements?: Record<string, unknown>;
  capabilities?: Record<string, CapabilityState>;
  limits?: Record<string, unknown>;
  limitations?: string[];
}

export type ProviderOption = ProviderCapability & {
  name: string;
  configured: boolean;
  default_model?: string | null;
};

export interface ProviderModelCatalog {
  provider: string;
  source: string;
  count: number;
  models: string[];
  error?: string | null;
}

export interface ProviderRouteDecision {
  event_type: string;
  session_id?: string | null;
  turn_id?: string | null;
  trace_id?: string | null;
  requested_provider: string;
  requested_model: string;
  actual_provider: string;
  actual_model: string;
  fallback_count: number;
  failures: Array<Record<string, unknown>>;
  cost_usd: number;
  created_at: string;
}

export interface ApprovalLedgerRecord {
  request_id: string;
  source_surface: string;
  action_pattern: string;
  action_class: string;
  actor: string;
  decision: string;
  rationale?: string | null;
  session_id?: string | null;
  run_id?: string | null;
  trace_id?: string | null;
  created_at: string;
  resolved_at?: string | null;
  metadata: Record<string, unknown>;
}

export interface MemoryReviewSummary {
  count: number;
  status?: string | null;
  proposals: Array<Record<string, unknown>>;
  promotion_evidence: Record<string, number>;
  applied_memory_ids: string[];
  pending_count: number;
}

export interface ModelDeveloperDiagnostics {
  context_doctor: ContextDoctorReport;
  providers: {
    matrix: ProviderCapability[];
    routes: ProviderRouteDecision[];
    since_hours: number;
  };
  approvals_ledger: {
    count: number;
    approvals: ApprovalLedgerRecord[];
  };
  memory_review_summary: MemoryReviewSummary;
}

export interface PolicySimulation {
  simulation_id?: string | null;
  input_kind: string;
  action_class: string;
  approval_mode: string;
  decision: string;
  approval_required: boolean;
  reasons: string[];
  matched_patterns: string[];
  input: Record<string, unknown>;
  created_at?: string | null;
}

export interface OperatorPulse {
  pending_approvals: number;
  unread_notifications: number;
  action_required_notifications: number;
  daemon_status: string;
  active_sessions: number;
  failed_sessions: number;
  latest_gate?: string | null;
}

export interface WorkSummary {
  operator_context: Record<string, unknown>;
  work_graph: Record<string, unknown>;
  work_plan?: WorkPlanSummary;
  recommended_actions: Array<{ why: string; command: string }>;
  top_items: Array<Record<string, unknown>>;
  stale_commitments: Array<Record<string, unknown>>;
  dormant_projects: Array<Record<string, unknown>>;
  decision_watchlist: Array<Record<string, unknown>>;
  pending_governed_actions: Array<Record<string, unknown>>;
}

export interface WorkPlanSummary {
  generated_at: string;
  counts: Record<string, number>;
  lanes: WorkPlanLane[];
  projects: WorkPlanProject[];
}

export interface WorkPlanLane {
  id: "backlog" | "todo" | "doing" | "blocked" | "done" | string;
  label: string;
  count: number;
  tasks: WorkPlanTask[];
}

export interface WorkPlanTask extends TaskSummary {
  lane: string;
  lane_label?: string;
  lane_reason?: string;
  project_name?: string;
}

export interface WorkPlanProject extends ProjectSummary {
  health: string;
  risk_reasons: string[];
  lane_counts: Record<string, number>;
  blocked_task_count: number;
  open_work_count: number;
  next_action?: WorkPlanTask | null;
}

export interface ProjectSummary {
  project_id: string;
  name: string;
  status: string;
  priority: string;
  visibility?: string;
  knowledge_mode?: string;
  deadline?: string | null;
  created_at: string;
  task_count: number;
  open_task_count: number;
  commitment_count: number;
  open_commitment_count: number;
  knowledge_source_count?: number;
  member_count?: number;
}

export interface ProjectDetail {
  project: {
    project_id: string;
    name: string;
    description: string;
    status: string;
    priority: string;
    instructions?: string;
    visibility?: string;
    knowledge_mode?: string;
    deadline?: string | null;
    goals: string[];
    milestones: Array<Record<string, unknown>>;
    created_at: string;
    updated_at: string;
  };
  tasks: TaskSummary[];
  commitments: Array<Record<string, unknown>>;
  decisions: DecisionSummary[];
  knowledge_sources?: Array<Record<string, unknown>>;
  members?: Array<Record<string, unknown>>;
  workspace?: Record<string, unknown>;
  recent_sessions: Array<Record<string, unknown>>;
}

export interface TaskSummary {
  task_ref: string;
  source: "scheduled" | "agent" | string;
  task_id: string;
  title: string;
  description: string;
  status: string;
  priority: string;
  due_at?: string | null;
  recurrence?: string | null;
  project_id?: string | null;
  owner: string;
  owner_person_id?: string | null;
  labels: string[];
  blockers: string[];
  created_at: string;
  updated_at: string;
  metadata: Record<string, unknown>;
}

export interface TaskDetail {
  task: TaskSummary;
}

export interface DecisionSummary {
  decision_ref: string;
  source: "runtime" | "catalog" | string;
  decision_id: string;
  title: string;
  status: string;
  rationale: string;
  project?: string | null;
  actor_type?: string | null;
  actor_id?: string | null;
  confidence?: number | null;
  evidence_refs: string[];
  subject_ids: string[];
  trace_id?: string | null;
  created_at?: string | null;
  timestamp?: string | null;
  tags: string[];
  source_path?: string | null;
  line_no?: number | null;
}

export interface DecisionDetail {
  decision: DecisionSummary;
  raw: Record<string, unknown>;
}
