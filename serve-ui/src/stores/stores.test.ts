/**
 * Unit tests for the Zustand UI + filter stores.
 *
 * Resets store state and localStorage between tests so persisted prefs
 * don't leak across specs.
 */

import { describe, it, expect, beforeEach } from "vitest";

import { useFiltersStore } from "./filters-store";
import { useUiStore } from "./ui-store";

function resetStores() {
  window.localStorage.clear();
  useUiStore.setState({
    theme: "system",
    sidebarCollapsed: false,
    notificationsDrawerPinned: false,
    commandPaletteOpen: false,
    notificationsDrawerOpen: false,
  });
  useFiltersStore.setState({
    opsSeverityFilter: "all",
    opsRecipientFilter: "user",
    actionsTab: "approvals",
    homeSeen: {},
  });
}

describe("ui-store", () => {
  beforeEach(resetStores);

  it("defaults", () => {
    const s = useUiStore.getState();
    expect(s.theme).toBe("system");
    expect(s.sidebarCollapsed).toBe(false);
    expect(s.commandPaletteOpen).toBe(false);
    expect(s.notificationsDrawerOpen).toBe(false);
  });

  it("toggleSidebar flips the flag", () => {
    useUiStore.getState().toggleSidebar();
    expect(useUiStore.getState().sidebarCollapsed).toBe(true);
    useUiStore.getState().toggleSidebar();
    expect(useUiStore.getState().sidebarCollapsed).toBe(false);
  });

  it("setTheme persists across reloads", () => {
    useUiStore.getState().setTheme("dark");
    // The persist middleware writes synchronously on set — confirm.
    const raw = window.localStorage.getItem("sb:ui");
    expect(raw).toContain('"theme":"dark"');
  });

  it("notifications drawer toggle works", () => {
    useUiStore.getState().openNotificationsDrawer();
    expect(useUiStore.getState().notificationsDrawerOpen).toBe(true);
    useUiStore.getState().closeNotificationsDrawer();
    expect(useUiStore.getState().notificationsDrawerOpen).toBe(false);
    useUiStore.getState().toggleNotificationsDrawer();
    expect(useUiStore.getState().notificationsDrawerOpen).toBe(true);
  });

  it("only persists the allowed subset", () => {
    const s = useUiStore.getState();
    s.setTheme("dark");
    s.openNotificationsDrawer();
    const raw = JSON.parse(window.localStorage.getItem("sb:ui")!);
    expect(raw.state).toHaveProperty("theme", "dark");
    // notificationsDrawerOpen is ephemeral and should NOT persist
    expect(raw.state).not.toHaveProperty("notificationsDrawerOpen");
    expect(raw.state).not.toHaveProperty("commandPaletteOpen");
  });
});

describe("filters-store", () => {
  beforeEach(resetStores);

  it("defaults", () => {
    const s = useFiltersStore.getState();
    expect(s.opsSeverityFilter).toBe("all");
    expect(s.opsRecipientFilter).toBe("user");
    expect(s.actionsTab).toBe("approvals");
    expect(s.homeSeen).toEqual({});
  });

  it("setOpsSeverityFilter", () => {
    useFiltersStore.getState().setOpsSeverityFilter("action_required");
    expect(useFiltersStore.getState().opsSeverityFilter).toBe("action_required");
  });

  it("markHomeSeen adds to the dismissed set", () => {
    useFiltersStore.getState().markHomeSeen("item-1");
    useFiltersStore.getState().markHomeSeen("item-2");
    expect(useFiltersStore.getState().homeSeen).toEqual({
      "item-1": true,
      "item-2": true,
    });
  });

  it("clearHomeSeen empties the set", () => {
    useFiltersStore.getState().markHomeSeen("x");
    useFiltersStore.getState().clearHomeSeen();
    expect(useFiltersStore.getState().homeSeen).toEqual({});
  });
});
