/**
 * Tiny, dependency-free keyboard-shortcut utility.
 *
 * Why not a library: we need just five behaviours and a library would
 * add ~10KB of handlers we don't need. What we need:
 *   - single-key shortcuts ("/", "?", "n")
 *   - "g-then-x" chord sequences (gmail style: g-t, g-c, etc.)
 *   - cmd/ctrl-prefixed (⌘K, ⌘/)
 *   - don't fire when focused in an input/textarea/contenteditable
 *   - register/unregister cleanly
 */

export type HotkeyHandler = (e: KeyboardEvent) => void;

export interface HotkeyBinding {
  /** Readable spec. See matching rules below. */
  keys: string;
  handler: HotkeyHandler;
  /** Short human label rendered in the help modal. */
  label: string;
  /** Group header in the help modal. */
  group?: string;
  /** If true, fires even when a form element has focus. */
  allowInInput?: boolean;
}

/*
 * Spec grammar (case-insensitive):
 *   - "k"            → press k
 *   - "?"            → shift+/ — browsers report "?" directly
 *   - "mod+k"        → cmd on mac, ctrl elsewhere
 *   - "shift+n"      → shift+n
 *   - "g t"          → press g, then t (chord)
 *   - "g c"          → press g, then c (chord)
 *
 * Chord window: 800ms.
 */

const CHORD_WINDOW_MS = 800;

function isMac(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Mac|iPhone|iPad|iPod/.test(navigator.platform);
}

function isFormElement(el: Element | null): boolean {
  if (!el) return false;
  const tag = el.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if ((el as HTMLElement).isContentEditable) return true;
  return false;
}

function normaliseToken(token: string): string {
  return token.trim().toLowerCase();
}

interface Parsed {
  kind: "single" | "chord";
  // For "single": the key with modifiers — e.g. "mod+k", "shift+?", "/"
  single?: { mod: boolean; shift: boolean; alt: boolean; key: string };
  // For "chord": the two keys
  chord?: { first: string; second: string };
}

function parseSpec(spec: string): Parsed {
  const raw = spec.trim();
  // Chord — two tokens separated by a space
  if (/\s/.test(raw) && !raw.includes("+")) {
    const [first, second] = raw.split(/\s+/).map(normaliseToken);
    return { kind: "chord", chord: { first, second } };
  }
  const parts = raw.split("+").map(normaliseToken);
  const out = { mod: false, shift: false, alt: false, key: "" };
  for (const p of parts) {
    if (p === "mod") out.mod = true;
    else if (p === "cmd" || p === "meta") out.mod = true;
    else if (p === "ctrl") out.mod = true;
    else if (p === "shift") out.shift = true;
    else if (p === "alt" || p === "option") out.alt = true;
    else out.key = p;
  }
  return { kind: "single", single: out };
}

export class HotkeyRegistry {
  private bindings: HotkeyBinding[] = [];
  private lastG = 0;
  private listening = false;
  private boundOnKeyDown = this.onKeyDown.bind(this);

  register(b: HotkeyBinding): () => void {
    this.bindings.push(b);
    if (!this.listening) this.attach();
    return () => {
      this.bindings = this.bindings.filter((x) => x !== b);
      if (this.bindings.length === 0) this.detach();
    };
  }

  getAll(): HotkeyBinding[] {
    return [...this.bindings];
  }

  private attach() {
    if (typeof window === "undefined") return;
    window.addEventListener("keydown", this.boundOnKeyDown, true);
    this.listening = true;
  }
  private detach() {
    if (typeof window === "undefined") return;
    window.removeEventListener("keydown", this.boundOnKeyDown, true);
    this.listening = false;
  }

  private onKeyDown(e: KeyboardEvent) {
    const key = e.key.toLowerCase();
    // Track the "g" prefix for chords.
    const now = Date.now();
    const inForm = isFormElement(document.activeElement);

    // Is the event a chord second-key?
    if (this.lastG && now - this.lastG <= CHORD_WINDOW_MS) {
      this.lastG = 0;
      for (const b of this.bindings) {
        if (inForm && !b.allowInInput) continue;
        const p = parseSpec(b.keys);
        if (p.kind !== "chord") continue;
        if (p.chord!.first === "g" && p.chord!.second === key) {
          e.preventDefault();
          b.handler(e);
          return;
        }
      }
      // Chord didn't match — fall through so the key can trigger a single binding.
    }

    // Record "g" as a chord-start.
    if (
      key === "g" &&
      !e.metaKey &&
      !e.ctrlKey &&
      !e.altKey &&
      !e.shiftKey &&
      !inForm
    ) {
      // Only start a chord if at least one chord-binding starts with g.
      const anyChord = this.bindings.some(
        (b) => parseSpec(b.keys).chord?.first === "g",
      );
      if (anyChord) {
        this.lastG = now;
        return;
      }
    }

    // Single-key + mod-combos.
    for (const b of this.bindings) {
      if (inForm && !b.allowInInput) continue;
      const p = parseSpec(b.keys);
      if (p.kind !== "single") continue;
      const s = p.single!;
      const modWanted = s.mod;
      const shiftWanted = s.shift;
      const altWanted = s.alt;
      const modOk = isMac()
        ? e.metaKey === modWanted
        : e.ctrlKey === modWanted;
      if (!modOk) continue;
      if (shiftWanted && !e.shiftKey) continue;
      if (!shiftWanted && !modWanted && e.shiftKey && s.key !== "?") continue;
      if (altWanted && !e.altKey) continue;
      if (s.key === key) {
        e.preventDefault();
        b.handler(e);
        return;
      }
    }
  }
}

export const globalHotkeys = new HotkeyRegistry();

export function formatShortcut(spec: string): string {
  const mac = isMac();
  const modLabel = mac ? "⌘" : "Ctrl";
  const shiftLabel = mac ? "⇧" : "Shift";
  return spec
    .replace(/mod\+/gi, `${modLabel}`)
    .replace(/cmd\+/gi, `${modLabel}`)
    .replace(/ctrl\+/gi, `${modLabel}`)
    .replace(/shift\+/gi, `${shiftLabel}`)
    .replace(/\s+/g, " then ")
    .toUpperCase();
}
