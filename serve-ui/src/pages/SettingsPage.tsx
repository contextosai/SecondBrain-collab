import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import {
  capabilityLabel,
  capabilityState,
  capabilityTone,
  normalizeProviderOptions,
  providerReadinessLabel,
  providerSetupDetail,
} from "../lib/providers";
import type { ProviderOption } from "../types";
import type { PluginStatusItem } from "../lib/api";

function badgeClass(state: string) {
  const tone = capabilityTone(state);
  if (tone === "ok") return "badge-ok";
  if (tone === "error") return "badge-error";
  if (tone === "warn") return "badge-pending";
  return "badge-info";
}

function ProviderSettingsRow({ provider }: { provider: ProviderOption }) {
  const [catalogOpen, setCatalogOpen] = useState(false);
  const catalogQ = useQuery({
    queryKey: ["provider-models", provider.name, provider.default_model ?? ""],
    queryFn: () => api.providerModels(provider.name, { currentModel: provider.default_model ?? "" }),
    enabled: catalogOpen,
    staleTime: 60_000,
  });
  const detail = providerSetupDetail(provider);
  const limitations = provider.limitations ?? [];
  const setup = provider.setup_requirements ?? {};
  const setupBits = [
    setup.api_key_env ? `key ${String(setup.api_key_env)}` : "",
    setup.model_env ? `model ${String(setup.model_env)}` : "",
    setup.api_base_env ? `base ${String(setup.api_base_env)}` : "",
  ].filter(Boolean);
  return (
    <div className="provider-settings-row">
      <div className="provider-settings-main">
        <div className="list-item-title">{provider.name}</div>
        <div className="list-item-sub">
          {provider.family} · {provider.default_model || "default model unset"}
        </div>
        {detail && <div className="small dim">{detail}</div>}
        {setupBits.length > 0 && <div className="small dim">{setupBits.join(" · ")}</div>}
        <div className="provider-capability-strip">
          {provider.local_offline && <span className="badge badge-info">local/offline</span>}
          {["streaming", "tool_calls", "structured_output", "model_discovery", "reasoning_controls", "thinking_trace", "prompt_caching", "usage_reporting"].map(key => {
            const state = capabilityState(provider, key);
            return (
              <span key={key} className={`badge ${badgeClass(state)}`}>
                {key.replace(/_/g, " ")}:{capabilityLabel(state)}
              </span>
            );
          })}
        </div>
        {limitations.length > 0 && (
          <div className="provider-warning-list">
            {limitations.slice(0, 2).map(item => <span key={item}>{item}</span>)}
          </div>
        )}
        {catalogOpen && (
          <div className="provider-catalog-row">
            {catalogQ.isFetching && "Loading models…"}
            {!catalogQ.isFetching && catalogQ.data && `models: ${catalogQ.data.count} · source ${catalogQ.data.source}${catalogQ.data.error ? ` · ${catalogQ.data.error}` : ""}`}
            {!catalogQ.isFetching && catalogQ.isError && "Model catalog unavailable."}
          </div>
        )}
      </div>
      <div className="provider-settings-actions">
        <span className={`badge ${provider.configured ? "badge-ok" : "badge-error"}`}>
          {providerReadinessLabel(provider)}
        </span>
        <button className="btn btn-ghost btn-sm" type="button" onClick={() => setCatalogOpen(open => !open)}>
          Models
        </button>
        <Link className="btn btn-ghost btn-sm" to="/diagnostics">
          Diagnostics
        </Link>
      </div>
    </div>
  );
}

function PluginSettingsRow({ plugin }: { plugin: PluginStatusItem }) {
  const writes = plugin.external_write_count;
  const reads = plugin.capabilities.filter(item => item.side_effect === "network_read").length;
  return (
    <div className="provider-settings-row">
      <div className="provider-settings-main">
        <div className="list-item-title">{plugin.name}</div>
        <div className="list-item-sub">
          {plugin.provider || "builtin"} · {plugin.capability_count} capabilities · {writes} gated writes
        </div>
        {plugin.setup_hint && <div className="small dim">{plugin.setup_hint}</div>}
        <div className="provider-capability-strip">
          <span className={`badge ${plugin.enabled ? "badge-ok" : "badge-error"}`}>
            {plugin.enabled ? "enabled" : "disabled"}
          </span>
          <span className="badge badge-info">{reads} reads</span>
          <span className={writes ? "badge badge-pending" : "badge badge-info"}>
            {writes} external writes
          </span>
          {plugin.categories.slice(0, 4).map(category => (
            <span className="badge badge-info" key={category}>{category}</span>
          ))}
        </div>
      </div>
      <div className="provider-settings-actions">
        <Link className="btn btn-ghost btn-sm" to="/runner">
          CLI
        </Link>
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const q = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap });
  const pluginsQ = useQuery({ queryKey: ["plugins-status"], queryFn: api.pluginsStatus });
  const b = q.data;
  const providers = normalizeProviderOptions(b?.runtime.providers);
  const plugins = pluginsQ.data?.plugins ?? [];
  const teamsStatus = pluginsQ.data?.connectors?.teams ?? {};

  return (
    <div className="page-grid">
      <div className="card">
        <div className="card-header"><h2>Diagnostics</h2></div>
        <div className="card-body">
          <pre className="json-block">{JSON.stringify(b?.service ?? {}, null, 2)}</pre>
        </div>
      </div>
      <div className="card">
        <div className="card-header">
          <h2>Providers</h2>
          <span className="badge badge-info">{providers.filter(provider => provider.configured).length}/{providers.length} ready</span>
        </div>
        <div className="card-body">
          <div className="provider-settings-list">
            {providers.map(provider => <ProviderSettingsRow key={provider.name} provider={provider} />)}
            {!providers.length && <div className="empty small">No providers reported by the daemon.</div>}
          </div>
        </div>
      </div>
      <div className="card">
        <div className="card-header">
          <h2>Plugins</h2>
          <span className="badge badge-info">
            {plugins.filter(plugin => plugin.enabled).length}/{plugins.length} enabled
          </span>
        </div>
        <div className="card-body">
          <div className="provider-settings-list">
            {plugins.map(plugin => <PluginSettingsRow key={plugin.plugin_id} plugin={plugin} />)}
            {!plugins.length && !pluginsQ.isLoading && (
              <div className="empty small">No plugins reported by the daemon.</div>
            )}
            {pluginsQ.isLoading && <div className="empty small">Loading plugin status…</div>}
          </div>
        </div>
      </div>
      <div className="card">
        <div className="card-header"><h2>Teams Graph</h2></div>
        <div className="card-body">
          <pre className="json-block">{JSON.stringify(teamsStatus, null, 2)}</pre>
        </div>
      </div>
      <div className="card">
        <div className="card-header"><h2>Runtime Defaults</h2></div>
        <div className="card-body">
          <pre className="json-block">{JSON.stringify(b?.runtime ?? {}, null, 2)}</pre>
        </div>
      </div>
      <div className="card">
        <div className="card-header"><h2>Readiness</h2></div>
        <div className="card-body">
          <pre className="json-block">{JSON.stringify(b?.readiness ?? {}, null, 2)}</pre>
        </div>
      </div>
      <div className="card">
        <div className="card-header"><h2>Feature Flags</h2></div>
        <div className="card-body">
          <pre className="json-block">{JSON.stringify(b?.feature_flags ?? {}, null, 2)}</pre>
        </div>
      </div>
    </div>
  );
}
