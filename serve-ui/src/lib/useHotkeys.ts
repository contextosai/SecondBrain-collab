/**
 * React hook wrapper around the globalHotkeys registry.
 *
 * Usage:
 *   useHotkeys([
 *     { keys: "n",      label: "New chat",      group: "Navigation",
 *       handler: () => navigate("/conversations") },
 *     { keys: "g t",    label: "Go to Today",   group: "Navigation",
 *       handler: () => navigate("/today") },
 *     { keys: "mod+k",  label: "Command palette", group: "Global",
 *       handler: () => setPaletteOpen(true) },
 *   ]);
 */

import { useEffect, useRef } from "react";

import {
  globalHotkeys,
  type HotkeyBinding,
} from "./hotkeys";

export function useHotkeys(bindings: HotkeyBinding[]): void {
  // Keep latest handlers so effect only re-runs on spec changes.
  const handlersRef = useRef(bindings.map((b) => b.handler));
  handlersRef.current = bindings.map((b) => b.handler);

  const specs = bindings.map((b) => b.keys).join("|");
  // Serialise labels into the deps string so help-modal changes refresh.
  const shape = bindings.map((b) => `${b.keys}::${b.label}::${b.group ?? ""}::${b.allowInInput ? 1 : 0}`).join("|");

  useEffect(() => {
    const offs = bindings.map((b, i) =>
      globalHotkeys.register({
        ...b,
        handler: (e) => handlersRef.current[i](e),
      }),
    );
    return () => {
      offs.forEach((o) => o());
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [specs, shape]);
}
