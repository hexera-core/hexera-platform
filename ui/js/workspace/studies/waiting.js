// Responsibility: The one waiting Proceed of the chat (a study, family or version card): its button is the frame's own
//                 proceed (B1 sends "Proceed" with the card's ref as context), the grey line under the composer
//                 says "Sending a message replaces the waiting Proceed.", and any other message the user sends takes
//                 the button away.
// Boundaries: shared by the study and version screens (both of package 08). It reads nothing the user typed: any
//             message other than the card's own Proceed replaces the wait, and the server's next push says what
//             happened. It keeps no state across a reload (the record does).
import { esc } from "./words.js";
import { buttonWords } from "../frame/index.js";

/* the card B1's proceed reads its context from: {study} for a study or family, {version} for a version */
const cardOf = (c) => (c && c.version != null ? { kind: "version", ref: c.version } : { kind: "study", ref: c ? c.study : null });

const waiting = new Map();          // key -> { el, onReplaced }
let reg = null;
let sendingOwn = false;
let hintEl = null;

export const HINT = "Sending a message replaces the waiting Proceed.";

/** Wire once to the registry's chat (idempotent: the study and version screens both call it). */
export function installWaiting(registry) {
  if (reg) return;
  reg = registry;
  const chat = reg && reg.chat;
  if (chat && typeof chat.interceptSend === "function") {
    chat.interceptSend(() => {
      if (sendingOwn) { sendingOwn = false; return false; }
      replaceAll();
      return false;                 // never handled here: the message goes to Opus as typed
    });
  }
}

/** A card that waits for Proceed. `context` is what Proceed sends ({study} or {version}); `onSent` runs when this
 *  card's Proceed was pressed, `onReplaced` when another message took its place. Returns the button. */
export function waitFor(key, cardEl, context, { onSent, onReplaced } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "ws-proceed";
  // the frame names its card buttons in one place (B1, frame/index.js), so the chat's "press Proceed" and the
  // button on screen never part
  btn.append(buttonWords("proceed"));
  // B1 sends it: a press inside a frame card goes to B1's own proceed (data-button), with the card's ref as context
  btn.dataset.button = "proceed";
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    btn.disabled = true;
    release(key);
    sendingOwn = true;
    try {
      // outside a frame card (no `.im-card[data-kind]` around it) the same sender is asked through the registry
      const framed = !!(btn.closest && btn.closest(".im-card[data-kind]"));
      if (!framed && reg && typeof reg.cardButton === "function") reg.cardButton("proceed", cardOf(context), {});
    } finally {
      // a send that did not pass through interceptSend must not swallow the user's next message
      setTimeout(() => { sendingOwn = false; }, 0);
    }
    if (onSent) onSent();
  });
  waiting.set(key, { el: cardEl, btn, onReplaced });
  showHint();
  return btn;
}

/** The card no longer waits (Proceed pressed, the record says it started, or the card was redrawn). */
export function release(key) {
  waiting.delete(key);
  if (!waiting.size) hideHint();
}

export const isWaiting = (key) => waiting.has(key);

function replaceAll() {
  const all = [...waiting.entries()];
  waiting.clear();
  hideHint();
  for (const [, w] of all) {
    try { w.btn.remove(); if (w.onReplaced) w.onReplaced(); } catch (e) { console.warn(e); }
  }
}

function hintHost() {
  const chat = reg && reg.chat;
  const host = chat && typeof chat.controlsHost === "function" ? chat.controlsHost() : null;
  if (host) return (host.closest && host.closest("#input-bar, [data-composer]")) || host.parentElement || host;
  return document.getElementById("input-bar");
}

function showHint() {
  if (hintEl && hintEl.isConnected) { hintEl.hidden = false; return; }
  const host = hintHost();
  if (!host) return;
  hintEl = document.createElement("div");
  hintEl.className = "ws-wait-hint";
  hintEl.setAttribute("role", "note");
  hintEl.innerHTML = esc(HINT);
  host.appendChild(hintEl);
}

function hideHint() {
  if (hintEl) hintEl.hidden = true;
}

/** For tests: forget every wait. */
export function _reset() { waiting.clear(); hideHint(); reg = null; sendingOwn = false; }
