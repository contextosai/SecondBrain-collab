import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  api,
  apiFetch,
  clearStoredServeToken,
  extractServeToken,
  getStoredServeToken,
  setStoredServeToken,
  streamJsonEvents,
  TOKEN_KEY,
  TOKEN_STORAGE_KEY,
} from "./api";

describe("serve auth token handling", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("normalizes tokens copied from serve_auth.json", () => {
    expect(extractServeToken('"test-token"')).toBe("test-token");
    expect(extractServeToken('{"token": "test-token", "updated_at": "now"}')).toBe("test-token");
    expect(extractServeToken('"token": "test-token",')).toBe("test-token");
    expect(extractServeToken("Bearer test-token")).toBe("test-token");
  });

  it("stores serve tokens in session storage unless remember is selected", () => {
    setStoredServeToken("session-token");
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBe("session-token");
    expect(window.localStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(window.localStorage.getItem(TOKEN_STORAGE_KEY)).toBe("session");
    expect(getStoredServeToken()).toBe("session-token");

    setStoredServeToken("local-token", { remember: true });
    expect(window.localStorage.getItem(TOKEN_KEY)).toBe("local-token");
    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(window.localStorage.getItem(TOKEN_STORAGE_KEY)).toBe("local");
    expect(getStoredServeToken()).toBe("local-token");
  });

  it("clears serve tokens from both browser storage scopes", () => {
    setStoredServeToken("session-token");
    setStoredServeToken("local-token", { remember: true });

    clearStoredServeToken();

    expect(window.sessionStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(window.localStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(window.localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
    expect(getStoredServeToken()).toBe("");
  });

  it("does not open a browser prompt or retry implicitly on 401", async () => {
    window.localStorage.setItem(TOKEN_KEY, "old-token");
    const promptSpy = vi.spyOn(window, "prompt").mockReturnValue("new-token");
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("Unauthorized", { status: 401 }));

    await expect(apiFetch("/ui/bootstrap")).rejects.toMatchObject({ status: 401 });

    expect(promptSpy).not.toHaveBeenCalled();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem(TOKEN_KEY)).toBe("old-token");
  });

  it("accepts successful empty responses", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 204 }));

    await expect(apiFetch("/chat/sessions/sess_1", { method: "DELETE" })).resolves.toBeUndefined();
  });

  it("parses split SSE blocks and flushes the final event without a trailing newline", async () => {
    const encoder = new TextEncoder();
    const responseBody = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode('data: {"type":"session","payload":{"session_id":"s1"}}\n'));
        controller.enqueue(encoder.encode('\ndata: {"type":"thinking","payload":{"text":"trace"}}'));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(responseBody, { status: 200 }));
    const events: Array<{ type: string; payload: Record<string, unknown> }> = [];

    await streamJsonEvents("/chat/send", { stream: true }, event => events.push(event));

    expect(events.map(event => event.type)).toEqual(["session", "thinking"]);
    expect(events[1].payload.text).toBe("trace");
  });

  it("preserves HTTP status on failed streaming requests", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("Unauthorized", { status: 401 }));

    await expect(streamJsonEvents("/chat/send", { stream: true }, () => undefined)).rejects.toMatchObject({
      status: 401,
      body: "Unauthorized",
    });
  });

  it("serializes content editor API requests", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(() => Promise.resolve(new Response("{}", { status: 200 })));

    await api.contentValidate("artifact-1", "body");
    await api.contentSave("artifact-1", { content: "body", base_hash: "a".repeat(64) });
    await api.contentVersion("artifact-1", "Version artifact");

    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      "/content/artifacts/artifact-1/validate",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ content: "body" }),
      }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      "/content/artifacts/artifact-1",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ content: "body", base_hash: "a".repeat(64) }),
      }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      3,
      "/content/artifacts/artifact-1/version",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ message: "Version artifact" }),
      }),
    );
  });

  it("serializes workforce authoring API requests", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(() => Promise.resolve(new Response("{}", { status: 200 })));
    const spec = {
      id: "my_review_workforce",
      version: "1.0.0",
      title: "My Review Workforce",
      roles: [],
    };

    await api.workforces({ include_disabled: true });
    await api.workforceCapabilities();
    await api.workforceTemplates();
    await api.workforceValidate(spec);
    await api.workforceCreate(spec);
    await api.workforceUpdate("my_review_workforce", spec);
    await api.workforceEnable("my_review_workforce");
    await api.workforceDisable("my_review_workforce");
    await api.workforceProposals({
      workforce_id: "my_review_workforce",
      status: "proposed",
      kind: "task",
      limit: 25,
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(1, "/workforces?include_disabled=true", expect.any(Object));
    expect(fetchSpy).toHaveBeenNthCalledWith(2, "/workforces/capabilities", expect.any(Object));
    expect(fetchSpy).toHaveBeenNthCalledWith(3, "/workforces/templates", expect.any(Object));
    expect(fetchSpy).toHaveBeenNthCalledWith(
      4,
      "/workforces/validate",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ spec }) }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      5,
      "/workforces",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ spec }) }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(
      6,
      "/workforces/my_review_workforce",
      expect.objectContaining({ method: "PUT", body: JSON.stringify({ spec }) }),
    );
    expect(fetchSpy).toHaveBeenNthCalledWith(7, "/workforces/my_review_workforce/enable", expect.any(Object));
    expect(fetchSpy).toHaveBeenNthCalledWith(8, "/workforces/my_review_workforce/disable", expect.any(Object));
    expect(fetchSpy).toHaveBeenNthCalledWith(
      9,
      "/workforces/proposals?workforce_id=my_review_workforce&status=proposed&kind=task&limit=25",
      expect.any(Object),
    );
  });
});
