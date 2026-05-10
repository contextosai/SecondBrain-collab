import type { CapabilityState, ProviderOption } from "../types";

type LegacyProvider = {
  name?: string;
  provider?: string;
  configured?: boolean;
  default_model?: string | null;
  family?: string;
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
};

const CAPABILITY_KEYS = [
  "streaming",
  "server_cancel",
  "tool_calls",
  "parallel_tool_calls",
  "forced_tool_choice",
  "structured_output",
  "response_json_schema",
  "model_discovery",
  "usage_reporting",
  "cache_token_reporting",
  "prompt_caching",
  "reasoning_controls",
  "thinking_trace",
  "reasoning_token_reporting",
  "hosted_web_search",
  "hosted_code_execution",
  "file_search",
  "multimodal_input",
  "image_output",
  "audio_live",
  "context_window",
] as const;

function boolCapability(value: unknown): CapabilityState {
  if (value === true) return "supported";
  if (value === false) return "unsupported";
  return "unknown";
}

export function normalizeProviderOption(raw: LegacyProvider): ProviderOption {
  const name = String(raw.name ?? raw.provider ?? "").trim() || "provider";
  const setup = raw.setup_requirements ?? {};
  const capabilities: Record<string, CapabilityState> = {};
  for (const key of CAPABILITY_KEYS) {
    capabilities[key] = raw.capabilities?.[key] ?? "unknown";
  }
  capabilities.streaming = raw.capabilities?.streaming ?? boolCapability(raw.streaming);
  capabilities.tool_calls = raw.capabilities?.tool_calls ?? boolCapability(raw.tool_calls);
  capabilities.structured_output = raw.capabilities?.structured_output ?? boolCapability(raw.structured_output);
  capabilities.model_discovery = raw.capabilities?.model_discovery ?? boolCapability(raw.model_discovery);

  return {
    name,
    provider: String(raw.provider ?? name),
    family: String(raw.family ?? "unknown"),
    configured: typeof raw.configured === "boolean"
      ? raw.configured
      : Boolean(setup.ready),
    default_model: raw.default_model ?? "",
    streaming: Boolean(raw.streaming),
    tool_calls: Boolean(raw.tool_calls),
    structured_output: Boolean(raw.structured_output),
    model_discovery: Boolean(raw.model_discovery),
    embeddings: Boolean(raw.embeddings),
    local_offline: Boolean(raw.local_offline),
    api_key_required: Boolean(raw.api_key_required),
    setup_requirements: setup,
    capabilities,
    limits: raw.limits ?? {},
    limitations: Array.isArray(raw.limitations) ? raw.limitations.map(String) : [],
  };
}

export function normalizeProviderOptions(rows: LegacyProvider[] | undefined | null): ProviderOption[] {
  return (rows ?? []).map(normalizeProviderOption);
}

export function capabilityState(
  provider: ProviderOption | null | undefined,
  key: string,
): CapabilityState {
  return provider?.capabilities?.[key] ?? "unknown";
}

export function capabilityTone(state: CapabilityState): "ok" | "warn" | "error" | "info" {
  if (state === "supported") return "ok";
  if (state === "partial" || state === "unknown") return "warn";
  if (state === "unsupported") return "error";
  return "info";
}

export function capabilityLabel(state: CapabilityState): string {
  if (state === "supported") return "yes";
  if (state === "unsupported") return "no";
  return state || "unknown";
}

export function providerReadinessLabel(provider: ProviderOption | null | undefined): string {
  if (!provider) return "unknown";
  if (provider.configured) return provider.local_offline ? "local ready" : "configured";
  return provider.api_key_required ? "missing key" : "setup";
}

export function providerSetupDetail(provider: ProviderOption | null | undefined): string {
  if (!provider) return "";
  return String(provider.setup_requirements?.detail ?? "").trim();
}

export function providerWarnings(
  provider: ProviderOption | null | undefined,
  options: {
    thinkLevel?: string;
    toolSets?: string[];
    webMode?: string;
  } = {},
): string[] {
  if (!provider) return [];
  const warnings: string[] = [];
  if (!provider.configured) {
    const detail = providerSetupDetail(provider);
    warnings.push(detail || `${provider.name} is not configured.`);
  }
  if (options.thinkLevel && options.thinkLevel !== "off") {
    const state = capabilityState(provider, "reasoning_controls");
    if (state === "unsupported") {
      warnings.push(`${provider.name} does not support reasoning controls in this adapter.`);
    } else if (state === "unknown") {
      warnings.push(`${provider.name} reasoning control support is unknown.`);
    }
  }
  if ((options.toolSets?.length ?? 0) > 0) {
    const state = capabilityState(provider, "tool_calls");
    if (state === "unsupported") {
      warnings.push(`${provider.name} cannot use native tool calls with selected tool sets.`);
    } else if (state === "unknown") {
      warnings.push(`${provider.name} tool-call support is unknown.`);
    }
  }
  if (options.webMode && options.webMode !== "off") {
    const hosted = capabilityState(provider, "hosted_web_search");
    if (hosted !== "supported") {
      warnings.push("Web mode uses SecondBrain retrieval/tools, not provider-hosted web search.");
    }
  }
  if (capabilityState(provider, "usage_reporting") === "unsupported") {
    warnings.push("Usage and cost may be unavailable for this provider.");
  }
  return Array.from(new Set(warnings));
}
