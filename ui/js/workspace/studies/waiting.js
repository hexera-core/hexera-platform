// Responsibility: The waiting Proceed on a study, family or version card: its button is the frame's own proceed (B1
//                 presses the part's live card with the card's ref), and it stands until the press starts it, the record
//                 says it started, or the server says the card was replaced (the "replaced" push).
// Boundaries: shared by the study and version screens (both of package 08). A message the user sends never takes the
//             button away by itself: only a plan that changed does, and the server says so (Areen, 18 Dec).
import { buttonWords } from "../frame/index.js";

/* the card B1's proceed reads its context from: {study} for a study or family, {version} for a version */
const cardOf = (c) => (c && c.version != null ? { kind: "version", ref: c.version } : { kind: "study", ref: c ? c.study : null });

const waiting = new Map();          // key -> { key, btn, onRefused }
let reg = null;
let pressed = null;                 // the button pressed last, until it is known to have started

/** Wire once to the registry (idempotent: the study and version screens both call it). */
export function installWaiting(registry) {
  if (reg) return;
  reg = registry;
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("hexera:press-refused", () => {
      const p = pressed; pressed = null;
      if (!p) return;
      p.btn.disabled = false;
      waiting.set(p.key, p);
      if (p.onRefused) p.onRefused();
    });
  }
}

/** A card that waits for Proceed. `context` is what the press names ({study} or {version}); `onSent` runs when this
 *  card's Proceed was pressed, `onRefused` when that press started nothing (it can be pressed again). Returns the
 *  button. */
export function waitFor(key, _cardEl, context, { onSent, onRefused } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "ws-proceed";
  // the frame names its card buttons in one place (B1, frame/index.js), so the chat's "press Proceed" and the
  // button on screen never part
  btn.append(buttonWords("proceed"));
  // B1 presses it: a press inside a frame card goes to B1's own proceed (data-button), with the card's ref
  btn.dataset.button = "proceed";
  const it = { key, btn, onRefused };
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    btn.disabled = true;
    release(key);
    pressed = it;
    // outside a frame card (no `.im-card[data-kind]` around it) the same press is asked through the registry
    const framed = !!(btn.closest && btn.closest(".im-card[data-kind]"));
    if (!framed && reg && typeof reg.cardButton === "function") reg.cardButton("proceed", cardOf(context), {});
    if (onSent) onSent();
  });
  waiting.set(key, it);
  return btn;
}

/** The card no longer waits (Proceed pressed, the record says it started, or the card was redrawn). */
export function release(key) { waiting.delete(key); }

export const isWaiting = (key) => waiting.has(key);

/** For tests: forget every wait. */
export function _reset() { waiting.clear(); pressed = null; reg = null; }
