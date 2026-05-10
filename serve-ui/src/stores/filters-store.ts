/**
 * Per-page filter + selection state (Zustand).
 *
 * Centralised so the App shell can reset filters on certain transitions
 * and so the command palette can read/write them without drilling props
 * through pages.
 *
 * Keep this lean: only filters the user *chose* belong here. Anything
 * fetched from the server stays in TanStack Query.
 */

import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";

export type Severity = "info" | "attention" | "action_required";
export type NotificationRecipient = "user" | "agent" | "all";

interface FiltersState {
  // Operations / notifications
  opsSeverityFilter: Severity | "all";
  opsRecipientFilter: NotificationRecipient;

  // Actions / approvals
  actionsTab: "approvals" | "runs" | "integrations" | "automations";

  // Home
  homeSeen: Record<string, boolean>; // dismissed-item ids (persisted)

  setOpsSeverityFilter: (v: Severity | "all") => void;
  setOpsRecipientFilter: (v: NotificationRecipient) => void;
  setActionsTab: (v: FiltersState["actionsTab"]) => void;
  markHomeSeen: (id: string) => void;
  clearHomeSeen: () => void;
}

export const useFiltersStore = create<FiltersState>()(
  persist(
    (set) => ({
      opsSeverityFilter: "all",
      opsRecipientFilter: "user",
      actionsTab: "approvals",
      homeSeen: {},

      setOpsSeverityFilter: (v) => set({ opsSeverityFilter: v }),
      setOpsRecipientFilter: (v) => set({ opsRecipientFilter: v }),
      setActionsTab: (v) => set({ actionsTab: v }),
      markHomeSeen: (id) =>
        set((s) => ({ homeSeen: { ...s.homeSeen, [id]: true } })),
      clearHomeSeen: () => set({ homeSeen: {} }),
    }),
    {
      name: "sb:filters",
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        opsSeverityFilter: state.opsSeverityFilter,
        opsRecipientFilter: state.opsRecipientFilter,
        actionsTab: state.actionsTab,
        homeSeen: state.homeSeen,
      }),
    },
  ),
);
