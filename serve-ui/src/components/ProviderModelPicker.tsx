import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import {
  capabilityLabel,
  capabilityState,
  capabilityTone,
  normalizeProviderOptions,
  providerReadinessLabel,
  providerWarnings,
} from "../lib/providers";
import type { ProviderOption } from "../types";

interface ProviderModelPickerProps {
  providers: ProviderOption[];
  provider: string;
  model: string;
  disabled?: boolean;
  compact?: boolean;
  thinkLevel?: string;
  toolSets?: string[];
  webMode?: string;
  onProviderChange: (provider: string, defaultModel: string) => void;
  onModelChange: (model: string) => void;
}

function badgeClass(state: string) {
  const tone = capabilityTone(state);
  if (tone === "ok") return "badge-ok";
  if (tone === "error") return "badge-error";
  if (tone === "warn") return "badge-pending";
  return "badge-info";
}

function asProviderList(providers: ProviderOption[]) {
  return normalizeProviderOptions(providers);
}

export function ProviderModelPicker({
  providers,
  provider,
  model,
  disabled = false,
  compact = false,
  thinkLevel,
  toolSets,
  webMode,
  onProviderChange,
  onModelChange,
}: ProviderModelPickerProps) {
  const [catalogOpen, setCatalogOpen] = useState(false);
  const normalized = useMemo(() => asProviderList(providers), [providers]);
  const selected = normalized.find(item => item.name === provider || item.provider === provider)
    ?? (provider
      ? {
        name: provider,
        provider,
        family: "bridge",
        configured: true,
        default_model: model,
        streaming: false,
        tool_calls: false,
        structured_output: false,
        model_discovery: false,
        embeddings: false,
        local_offline: false,
        api_key_required: false,
        setup_requirements: {},
        capabilities: {},
        limits: {},
        limitations: ["Bridge provider capabilities are reported by the native CLI when available."],
      }
      : null)
    ?? normalized[0]
    ?? null;
  const selectedName = selected?.name ?? provider;
  const warnings = providerWarnings(selected, { thinkLevel, toolSets, webMode }).slice(0, compact ? 2 : 4);
  const catalogQ = useQuery({
    queryKey: ["provider-models", selectedName, model],
    queryFn: () => api.providerModels(selectedName, { currentModel: model || selected?.default_model || "" }),
    enabled: catalogOpen && Boolean(selectedName) && !disabled,
    staleTime: 60_000,
  });
  const catalogModels = catalogQ.data?.models ?? [];

  function applyProvider(value: string) {
    const next = normalized.find(item => item.name === value || item.provider === value);
    onProviderChange(value, String(next?.default_model ?? ""));
    setCatalogOpen(false);
  }

  return (
    <div className={`provider-model-picker${compact ? " compact" : ""}`}>
      <label className="provider-field">
        <span className="form-label">Provider</span>
        <select
          className="ctrl-select"
          value={selectedName}
          onChange={event => applyProvider(event.target.value)}
          disabled={disabled}
          title="Provider"
        >
          {selected && !normalized.some(item => item.name === selected.name) && (
            <option value={selected.name}>{selected.name}</option>
          )}
          {normalized.length ? normalized.map(item => (
            <option key={item.name} value={item.name}>
              {item.name}{item.configured ? "" : " (setup)"}
            </option>
          )) : <option value={selectedName}>{selectedName || "provider"}</option>}
        </select>
      </label>
      <label className="provider-field provider-model-field">
        <span className="form-label">Model</span>
        <input
          className="ctrl-input"
          type="text"
          value={model}
          onChange={event => onModelChange(event.target.value)}
          placeholder={selected?.default_model || "model override"}
          title="Model override"
          disabled={disabled}
          list={catalogModels.length ? `models-${selectedName}` : undefined}
        />
        {catalogModels.length > 0 && (
          <datalist id={`models-${selectedName}`}>
            {catalogModels.map(item => <option key={item} value={item} />)}
          </datalist>
        )}
      </label>
      <button
        className="btn btn-ghost btn-sm provider-model-refresh"
        type="button"
        disabled={disabled || !selectedName}
        onClick={() => setCatalogOpen(open => !open)}
        title="Load provider model catalog"
      >
        Models
      </button>
      {selected && (
        <div className="provider-capability-strip">
          <span className={`badge ${selected.configured ? "badge-ok" : "badge-error"}`}>
            {providerReadinessLabel(selected)}
          </span>
          <span className="badge badge-info">{selected.family}</span>
          {selected.local_offline && <span className="badge badge-info">local</span>}
          {["streaming", "tool_calls", "structured_output", "reasoning_controls", "thinking_trace", "prompt_caching", "usage_reporting"].map(key => {
            const state = capabilityState(selected, key);
            return (
              <span key={key} className={`badge ${badgeClass(state)}`}>
                {key.replace(/_/g, " ")}:{capabilityLabel(state)}
              </span>
            );
          })}
        </div>
      )}
      {catalogOpen && (
        <div className="provider-catalog-row">
          {catalogQ.isFetching && <span>Loading models…</span>}
          {!catalogQ.isFetching && catalogQ.data && (
            <span>
              models: {catalogQ.data.count} · source {catalogQ.data.source}
              {catalogQ.data.error ? ` · ${catalogQ.data.error}` : ""}
            </span>
          )}
          {!catalogQ.isFetching && catalogQ.isError && <span>Model catalog unavailable.</span>}
        </div>
      )}
      {warnings.length > 0 && (
        <div className="provider-warning-list">
          {warnings.map(warning => <span key={warning}>{warning}</span>)}
        </div>
      )}
    </div>
  );
}
