/**
 * UI-only client state (Zustand). Per the monorepo memo:
 * - TanStack Query owns all server state
 * - Zustand owns all client state (UI selections, filters, drafts, modals)
 * - NEVER copy server data into this store
 *
 * Persisted slice: user preferences that should survive reloads
 * (theme, sidebar collapse, notifications-drawer-open). Ephemeral
 * slice: command-palette open, current notification filter — reset
 * each session.
 */

import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";

type Theme = "light" | "dark" | "system";

interface UiState {
  // persisted prefs
  theme: Theme;
  sidebarCollapsed: boolean;
  notificationsDrawerPinned: boolean;

  // ephemeral
  commandPaletteOpen: boolean;
  notificationsDrawerOpen: boolean;

  // actions
  setTheme: (theme: Theme) => void;
  toggleSidebar: () => void;
  setSidebarCollapsed: (v: boolean) => void;
  openCommandPalette: () => void;
  closeCommandPalette: () => void;
  setCommandPaletteOpen: (v: boolean) => void;
  openNotificationsDrawer: () => void;
  closeNotificationsDrawer: () => void;
  toggleNotificationsDrawer: () => void;
  setNotificationsDrawerPinned: (v: boolean) => void;
}

export const useUiStore = create<UiState>()(
  persist(
    (set) => ({
      theme: "system",
      sidebarCollapsed: false,
      notificationsDrawerPinned: false,
      commandPaletteOpen: false,
      notificationsDrawerOpen: false,

      setTheme: (theme) => set({ theme }),
      toggleSidebar: () =>
        set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
      setSidebarCollapsed: (v) => set({ sidebarCollapsed: v }),
      openCommandPalette: () => set({ commandPaletteOpen: true }),
      closeCommandPalette: () => set({ commandPaletteOpen: false }),
      setCommandPaletteOpen: (v) => set({ commandPaletteOpen: v }),
      openNotificationsDrawer: () =>
        set({ notificationsDrawerOpen: true }),
      closeNotificationsDrawer: () =>
        set({ notificationsDrawerOpen: false }),
      toggleNotificationsDrawer: () =>
        set((s) => ({
          notificationsDrawerOpen: !s.notificationsDrawerOpen,
        })),
      setNotificationsDrawerPinned: (v) =>
        set({ notificationsDrawerPinned: v }),
    }),
    {
      name: "sb:ui",
      storage: createJSONStorage(() => localStorage),
      // Persist only preferences, not transient modal state.
      partialize: (state) => ({
        theme: state.theme,
        sidebarCollapsed: state.sidebarCollapsed,
        notificationsDrawerPinned: state.notificationsDrawerPinned,
      }),
    },
  ),
);

// Stable primitive selectors — safe to use in components without memoisation.
export const selectTheme = (s: UiState) => s.theme;
export const selectSidebarCollapsed = (s: UiState) => s.sidebarCollapsed;
export const selectCommandPaletteOpen = (s: UiState) => s.commandPaletteOpen;
export const selectNotificationsDrawerOpen = (s: UiState) =>
  s.notificationsDrawerOpen;
