import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import type { ThinkLevel, WebMode } from "../types";
import { ProviderModelPicker } from "./ProviderModelPicker";
import { useToast } from "./Toast";

type Engine = "native" | "claude" | "codex";
type RunnerKind = "chat" | "agentic" | "bridge";

const CLAUDE_PERMISSION_MODES = ["", "plan", "acceptEdits", "bypassPermissions"] as const;
const CODEX_APPROVAL_MODES = ["suggest", "auto-edit", "full-auto"] as const;

interface BackgroundAgentLauncherProps {
  compact?: boolean;
  onStarted?: (sessionId: string) => void;
}

function clampTopK(value: number) {
  if (!Number.isFinite(value)) return 8;
  return Math.max(1, Math.min(50, Math.round(value)));
}

function firstValue<T extends string>(values: T[] | undefined, fallback: T): T {
  return values?.[0] ?? fallback;
}

export function BackgroundAgentLauncher({ compact = false, onStarted }: BackgroundAgentLauncherProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { addToast } = useToast();
  const bootstrapQ = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap });

  const profiles = bootstrapQ.data?.runtime.agent_profiles ?? [];
  const providers = bootstrapQ.data?.runtime.providers ?? [];
  const defaultProfile = useMemo(
    () => profiles.find(profile => profile.name === bootstrapQ.data?.runtime.default_profile) ?? profiles[0],
    [bootstrapQ.data?.runtime.default_profile, profiles],
  );
  const defaultProvider = useMemo(
    () => providers.find(provider => provider.name === bootstrapQ.data?.runtime.default_provider) ?? providers[0],
    [bootstrapQ.data?.runtime.default_provider, providers],
  );

  const [goal, setGoal] = useState("");
  const [title, setTitle] = useState("");
  const [cwd, setCwd] = useState("");
  const [engine, setEngine] = useState<Engine>("native");
  const [runnerKind, setRunnerKind] = useState<RunnerKind>("chat");
  const [provider, setProvider] = useState("openai");
  const [model, setModel] = useState("");
  const [agentProfile, setAgentProfile] = useState("");
  const [permissionMode, setPermissionMode] = useState<string>("ask");
  const [approvalMode, setApprovalMode] = useState<string>("safe");
  const [webMode, setWebMode] = useState<WebMode>("auto");
  const [thinkLevel, setThinkLevel] = useState<ThinkLevel>("medium");
  const [topK, setTopK] = useState(8);
  const [maxRetries, setMaxRetries] = useState(0);
  const [expiresAt, setExpiresAt] = useState("");
  const [healthPolicyMode, setHealthPolicyMode] = useState<"approval" | "pause" | "observe">("approval");
  const [maxRuntimeMinutes, setMaxRuntimeMinutes] = useState(120);
  const [maxTotalTokens, setMaxTotalTokens] = useState(100000);
  const [maxCostUsd, setMaxCostUsd] = useState(5);
  const [maxContextUsagePct, setMaxContextUsagePct] = useState(95);
  const [runtimeDefaultsApplied, setRuntimeDefaultsApplied] = useState(false);

  useEffect(() => {
    if (!bootstrapQ.data || runtimeDefaultsApplied) return;
    setProvider(defaultProvider?.name ?? bootstrapQ.data.runtime.default_provider ?? "openai");
    setModel(defaultProvider?.default_model || "");
    setAgentProfile(defaultProfile?.name || bootstrapQ.data.runtime.default_profile || "");
    setPermissionMode(firstValue(bootstrapQ.data.runtime.permission_modes, "ask"));
    setApprovalMode(firstValue(bootstrapQ.data.runtime.approval_modes, "safe"));
    setWebMode(defaultProfile?.web_mode || firstValue(bootstrapQ.data.runtime.web_modes, "auto"));
    setThinkLevel(defaultProfile?.think_level || firstValue(bootstrapQ.data.runtime.think_levels, "medium"));
    setTopK(defaultProfile?.top_k || 8);
    setRuntimeDefaultsApplied(true);
  }, [bootstrapQ.data, defaultProfile, defaultProvider, runtimeDefaultsApplied]);

  function applyProfile(profileName: string) {
    setAgentProfile(profileName);
    const profile = profiles.find(item => item.name === profileName);
    if (!profile) return;
    setWebMode(profile.web_mode);
    setThinkLevel(profile.think_level);
    setTopK(profile.top_k);
  }

  function applyEngine(next: Engine) {
    setEngine(next);
    if (next === "native") {
      setRunnerKind("chat");
      setProvider(defaultProvider?.name ?? bootstrapQ.data?.runtime.default_provider ?? "openai");
      setModel(defaultProvider?.default_model || "");
      setPermissionMode(firstValue(bootstrapQ.data?.runtime.permission_modes, "ask"));
      setApprovalMode(firstValue(bootstrapQ.data?.runtime.approval_modes, "safe"));
      return;
    }
    setRunnerKind("bridge");
    setProvider(next);
    setModel("");
    setPermissionMode("");
    setApprovalMode(next === "codex" ? "suggest" : "");
  }

  const payloadPermissionMode = engine === "native" || engine === "claude"
    ? (permissionMode.trim() || null)
    : null;
  const payloadApprovalMode = engine === "native"
    ? (approvalMode.trim() || null)
    : engine === "codex"
      ? (approvalMode.trim() || "suggest")
      : null;

  const startMut = useMutation({
    mutationFn: () => api.backgroundSessionStart({
      goal: goal.trim(),
      title: title.trim(),
      cwd: cwd.trim() || null,
      engine,
      runner_kind: engine === "native" ? runnerKind : "bridge",
      provider,
      model: model.trim() || null,
      web_mode: webMode,
      top_k: clampTopK(topK),
      agent_profile: agentProfile || null,
      permission_mode: payloadPermissionMode,
      approval_mode: payloadApprovalMode,
      think_level: thinkLevel,
      detach: true,
      max_retries: maxRetries,
      expires_at: expiresAt.trim() || null,
      health_policy: {
        enabled: healthPolicyMode !== "observe",
        action: healthPolicyMode === "pause" ? "pause" : "approval",
        min_score: 35,
        max_runtime_minutes: Math.max(1, Math.round(maxRuntimeMinutes || 120)),
        max_total_tokens: Math.max(1, Math.round(maxTotalTokens || 100000)),
        max_cost_usd: Math.max(0, Number(maxCostUsd) || 0),
        max_context_usage_pct: Math.max(1, Math.min(100, Number(maxContextUsagePct) || 95)),
        max_failed_tool_calls: 3,
        max_loop_warnings: 1,
        max_repeated_plan_events: 3,
        max_tool_latency_ms: 60000,
        max_events_without_evidence: 40,
        escalate_on_warning: false,
      },
    }),
    onSuccess: (payload) => {
      const sessionId = payload.session.session_id;
      setGoal("");
      setTitle("");
      setCwd("");
      setExpiresAt("");
      addToast("Background agent launched", "success");
      queryClient.invalidateQueries({ queryKey: ["background-sessions"] });
      queryClient.invalidateQueries({ queryKey: ["background-sessions", "agent"] });
      queryClient.invalidateQueries({ queryKey: ["home-summary"] });
      queryClient.invalidateQueries({ queryKey: ["work-summary"] });
      if (sessionId) {
        onStarted?.(sessionId);
        navigate(`/agents?session=${encodeURIComponent(sessionId)}`);
      }
    },
    onError: (error) => addToast(error instanceof Error ? error.message : "Agent launch failed", "error"),
  });

  const nativePermissionModes = bootstrapQ.data?.runtime.permission_modes ?? ["ask", "plan", "auto_edit", "bypass"];
  const nativeApprovalModes = bootstrapQ.data?.runtime.approval_modes ?? ["safe", "read_only", "full"];
  const permissionModes = engine === "claude" ? [...CLAUDE_PERMISSION_MODES] : nativePermissionModes;
  const approvalModes = engine === "codex" ? [...CODEX_APPROVAL_MODES] : nativeApprovalModes;
  const webModes = bootstrapQ.data?.runtime.web_modes ?? ["auto", "on", "off"];
  const thinkLevels = bootstrapQ.data?.runtime.think_levels ?? ["medium", "low", "high", "off"];
  const providerControlsDisabled = engine !== "native";

  return (
    <section className={`agent-launcher${compact ? " compact" : ""}`} aria-label="Launch background agent">
      <div className="agent-launcher-head">
        <div>
          <h2>Launch Agent</h2>
          <p>Start durable background work with explicit runtime and approval controls.</p>
        </div>
        <span className="badge badge-info">detached</span>
      </div>
      <div className="agent-launcher-grid">
        <label className="form-field span-2">
          <span className="form-label">Goal</span>
          <textarea
            value={goal}
            onChange={event => setGoal(event.target.value)}
            placeholder="Inspect the failing CI run and propose a fix"
            rows={compact ? 2 : 3}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Title</span>
          <input value={title} onChange={event => setTitle(event.target.value)} placeholder="Optional title" />
        </label>
        <label className="form-field">
          <span className="form-label">Working directory</span>
          <input value={cwd} onChange={event => setCwd(event.target.value)} placeholder="Optional cwd" />
        </label>
        <label className="form-field">
          <span className="form-label">Engine</span>
          <select value={engine} onChange={event => applyEngine(event.target.value as Engine)}>
            <option value="native">native</option>
            <option value="claude">claude bridge</option>
            <option value="codex">codex bridge</option>
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Runner</span>
          <select
            value={engine === "native" ? runnerKind : "bridge"}
            onChange={event => setRunnerKind(event.target.value as RunnerKind)}
            disabled={engine !== "native"}
          >
            <option value="chat">chat</option>
            <option value="agentic">agentic</option>
            <option value="bridge">bridge</option>
          </select>
        </label>
        <div className="form-field span-2">
          <ProviderModelPicker
            providers={providers}
            provider={provider}
            model={model}
            disabled={providerControlsDisabled}
            thinkLevel={thinkLevel}
            webMode={webMode}
            onProviderChange={(nextProvider, defaultModel) => {
              setProvider(nextProvider);
              setModel(defaultModel);
            }}
            onModelChange={setModel}
          />
          {providerControlsDisabled && (
            <div className="small dim">
              Bridge engines use their native provider session; SecondBrain provider controls are disabled.
            </div>
          )}
        </div>
        <label className="form-field">
          <span className="form-label">Profile</span>
          <select value={agentProfile} onChange={event => applyProfile(event.target.value)}>
            {profiles.length ? profiles.map(item => (
              <option key={item.name} value={item.name}>{item.name}</option>
            )) : <option value={agentProfile}>{agentProfile || "default"}</option>}
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Permission</span>
          <select
            value={permissionMode}
            onChange={event => setPermissionMode(event.target.value)}
            disabled={engine === "codex"}
          >
            {engine === "codex"
              ? <option value="">not used</option>
              : permissionModes.map(item => <option key={item || "default"} value={item}>{item || "default"}</option>)}
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Approval</span>
          <select
            value={approvalMode}
            onChange={event => setApprovalMode(event.target.value)}
            disabled={engine === "claude"}
          >
            {engine === "claude"
              ? <option value="">not used</option>
              : approvalModes.map(item => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Web</span>
          <select value={webMode} onChange={event => setWebMode(event.target.value as WebMode)}>
            {webModes.map(item => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Think</span>
          <select value={thinkLevel} onChange={event => setThinkLevel(event.target.value as ThinkLevel)}>
            {thinkLevels.map(item => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Top-k</span>
          <input
            type="number"
            min={1}
            max={50}
            value={topK}
            onChange={event => setTopK(clampTopK(Number(event.target.value)))}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Retries</span>
          <input
            type="number"
            min={0}
            max={10}
            value={maxRetries}
            onChange={event => setMaxRetries(Math.max(0, Math.min(10, Math.round(Number(event.target.value) || 0))))}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Expires at</span>
          <input
            value={expiresAt}
            onChange={event => setExpiresAt(event.target.value)}
            placeholder="Optional ISO-8601"
          />
        </label>
        <label className="form-field">
          <span className="form-label">Health policy</span>
          <select value={healthPolicyMode} onChange={event => setHealthPolicyMode(event.target.value as "approval" | "pause" | "observe")}>
            <option value="approval">approval gate</option>
            <option value="pause">auto pause</option>
            <option value="observe">observe only</option>
          </select>
        </label>
        <label className="form-field">
          <span className="form-label">Runtime min</span>
          <input
            type="number"
            min={1}
            max={10080}
            value={maxRuntimeMinutes}
            onChange={event => setMaxRuntimeMinutes(Math.max(1, Math.min(10080, Math.round(Number(event.target.value) || 120))))}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Token budget</span>
          <input
            type="number"
            min={1}
            value={maxTotalTokens}
            onChange={event => setMaxTotalTokens(Math.max(1, Math.round(Number(event.target.value) || 100000)))}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Cost USD</span>
          <input
            type="number"
            min={0}
            step="0.25"
            value={maxCostUsd}
            onChange={event => setMaxCostUsd(Math.max(0, Number(event.target.value) || 0))}
          />
        </label>
        <label className="form-field">
          <span className="form-label">Context %</span>
          <input
            type="number"
            min={1}
            max={100}
            value={maxContextUsagePct}
            onChange={event => setMaxContextUsagePct(Math.max(1, Math.min(100, Number(event.target.value) || 95)))}
          />
        </label>
      </div>
      <div className="agent-launcher-actions">
        <button
          type="button"
          className="btn btn-primary"
          disabled={startMut.isPending || !goal.trim()}
          onClick={() => startMut.mutate()}
        >
          {startMut.isPending ? "Launching..." : "Launch agent"}
        </button>
        <span className="muted">Runs as a resumable background session.</span>
      </div>
    </section>
  );
}
