// Responsibility: The workspace frame's entry: its stylesheet, the frame itself (workspace.js: top row, windows, Builds,
//                 build header, outputs), how a `view` push reaches a window, the three card buttons B1 answers itself
//                 (proceed, open_outputs, show_in_viewer), and how a card of a kind no package drew yet still reads.
// Boundaries: it binds the registry's working parts (registry._bind*) and nothing else reaches into it.
import * as reg from "../registry.js";
import "./workspace.js";
import "./chat_scroll.js";   // the conversation reads bottom-up; the scrollbar only while scrolling
import "./chat_width.js";    // the chat's width, dragged on its right edge and kept
import { currentAppearance, setAppearance } from "../../shell/appearance.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

reg.css("workspace.css");
reg.css("chat_look.css");   // the chat column, box and About chip (Vertical look, 18 Dec): after every other sheet

/* OUR THEME ONLY (Areen, 18 Dec): the workspace has no Appearance menu (workspace.css hides the gear, which held only
   that), so a Light page or another colour set chosen before goes back to Hexera's own - dark, Charcoal - and stays */
{
  const now = currentAppearance();
  if (now.theme !== "dark") setAppearance("theme", "dark");
  if (now.viewport !== "charcoal") setAppearance("viewport", "charcoal");
}

/* a `view` push: show.window goes to openWindow, the rest of show to that window's show(args) */
reg.onPush("view", (msg) => {
  const show = (msg && msg.show) || {};
  const { window: id, ...args } = show;
  reg.openWindow(id || "viewer", args);
});

/* ------------------------------------------------------------------ the three buttons B1 answers */

const BUTTON_WORDS = { open_outputs: "Open outputs", show_in_viewer: "Show in Viewer", proceed: "Proceed" };
export const builtinButtons = Object.keys(BUTTON_WORDS);
export function buttonWords(name) { return BUTTON_WORDS[name] || ""; }

/* what the press names (the card's revision is the chat's: shell/composer.pressCard): the card's study or version (a family is a study), else its build */
function proceedContext(card) {
  const k = card && card.kind, ref = card ? card.ref : null;
  if (ref == null) return {};
  if (k === "version") return { version: ref };
  if (k === "study" || k === "family") return { study: ref };
  return { build: ref };
}

reg._bindCardButtons((name, card) => {
  if (name === "proceed") {
    // the press itself (never a word in the chat): one that did not start can be pressed again
    Promise.resolve(reg.chat.press(proceedContext(card)))
      .then((ok) => { if (!ok) window.dispatchEvent(new CustomEvent("hexera:press-refused")); });
    return true;
  }
  if (name === "show_in_viewer") { reg.openWindow("viewer", { builds: [card.ref] }); return true; }
  if (name === "open_outputs") { reg.openWindow("viewer", { builds: [card.ref], outputs: true }); return true; }
  return false;
});

/* ------------------------------------------------------------------ a card no package drew */

const MAX_ROWS = 5;
reg._bindFallbackCard((el, card) => {
  const rows = Array.isArray(card.rows) ? card.rows : [];
  const shown = rows.slice(0, MAX_ROWS);
  const more = (rows.length - shown.length) + (Number(card.more) || 0);
  const buttons = (card.buttons || []).filter((b) => BUTTON_WORDS[b]);
  el.innerHTML = `${card.title ? `<div class="wsc-title">${esc(card.title)}</div>` : ""}`
    + (shown.length ? `<dl class="wsc-rows">${shown.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : "")
    + (more > 0 || buttons.length
      ? `<div class="wsc-foot">${more > 0 ? `<span class="wsc-more">${more} more</span>` : ""}`
        + buttons.map((b) => `<button type="button" class="wsc-btn" data-button="${esc(b)}">${esc(BUTTON_WORDS[b])}</button>`).join("")
        + `</div>`
      : "");
});
