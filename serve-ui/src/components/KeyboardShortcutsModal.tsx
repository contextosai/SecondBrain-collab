/**
 * "?"-key modal listing all registered hotkeys.
 *
 * Reads from `globalHotkeys.getAll()` on open so it stays in sync
 * with whatever any page has registered.
 */

import { useEffect, useMemo, useState } from "react";

import { formatShortcut, globalHotkeys, type HotkeyBinding } from "../lib/hotkeys";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function KeyboardShortcutsModal({ open, onClose }: Props) {
  const [snapshot, setSnapshot] = useState<HotkeyBinding[]>([]);

  useEffect(() => {
    if (!open) return;
    setSnapshot(globalHotkeys.getAll());
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const grouped = useMemo(() => {
    const map = new Map<string, HotkeyBinding[]>();
    for (const b of snapshot) {
      const g = b.group ?? "Other";
      if (!map.has(g)) map.set(g, []);
      map.get(g)!.push(b);
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [snapshot]);

  if (!open) return null;

  return (
    <>
      <div className="drawer-overlay" onClick={onClose} aria-hidden />
      <div
        className="shortcut-modal"
        role="dialog"
        aria-label="Keyboard shortcuts"
      >
        <header className="shortcut-modal-head">
          <div>
            <div className="shortcut-modal-title">Keyboard shortcuts</div>
            <div className="small dim">Press <kbd>?</kbd> anywhere to see this list</div>
          </div>
          <button
            className="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label="Close"
          >
            ✕
          </button>
        </header>
        <div className="shortcut-modal-body">
          {grouped.map(([group, items]) => (
            <section key={group} className="shortcut-group">
              <h3>{group}</h3>
              <ul>
                {items.map((b, idx) => (
                  <li key={`${b.keys}-${idx}`}>
                    <span className="shortcut-label">{b.label}</span>
                    <kbd className="shortcut-keys">{formatShortcut(b.keys)}</kbd>
                  </li>
                ))}
              </ul>
            </section>
          ))}
          {grouped.length === 0 && (
            <div className="empty small">No shortcuts registered.</div>
          )}
        </div>
      </div>
    </>
  );
}
