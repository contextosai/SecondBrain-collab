import { describe, expect, it } from "vitest";
import {
  capabilityLabel,
  capabilityState,
  normalizeProviderOption,
  providerWarnings,
} from "./providers";

describe("provider capability helpers", () => {
  it("normalizes legacy bootstrap provider rows", () => {
    const row = normalizeProviderOption({
      name: "openai",
      configured: true,
      default_model: "gpt-5-mini",
      streaming: true,
      tool_calls: true,
      structured_output: false,
    });

    expect(row.name).toBe("openai");
    expect(row.default_model).toBe("gpt-5-mini");
    expect(capabilityState(row, "streaming")).toBe("supported");
    expect(capabilityState(row, "tool_calls")).toBe("supported");
    expect(capabilityState(row, "structured_output")).toBe("unsupported");
    expect(capabilityState(row, "thinking_trace")).toBe("unknown");
  });

  it("preserves explicit tri-state capability values", () => {
    const row = normalizeProviderOption({
      provider: "anthropic",
      configured: true,
      capabilities: {
        reasoning_controls: "partial",
        thinking_trace: "supported",
      },
    });

    expect(capabilityLabel(capabilityState(row, "reasoning_controls"))).toBe("partial");
    expect(capabilityState(row, "thinking_trace")).toBe("supported");
  });

  it("warns when selected controls exceed provider support", () => {
    const row = normalizeProviderOption({
      name: "local",
      configured: true,
      capabilities: {
        reasoning_controls: "unsupported",
        tool_calls: "unsupported",
        hosted_web_search: "unsupported",
        usage_reporting: "unsupported",
      },
    });

    expect(providerWarnings(row, {
      thinkLevel: "high",
      toolSets: ["code"],
      webMode: "on",
    })).toEqual([
      "local does not support reasoning controls in this adapter.",
      "local cannot use native tool calls with selected tool sets.",
      "Web mode uses SecondBrain retrieval/tools, not provider-hosted web search.",
      "Usage and cost may be unavailable for this provider.",
    ]);
  });
});
