// Responsibility: The workspace frame's seam part: where a registered window opens in the work area, how a `view`
//                 push reaches it, the three card buttons B1 answers itself (proceed, open_outputs, show_in_viewer),
//                 and how a card of a kind no package drew yet still reads.
// Owns: which window is on screen, the panes of registered windows in #workbench.
// Boundaries: it binds the registry's working parts (registry._bind*) and nothing else reaches into it. The viewer is
//             the page's own (viewer.js); this module only shows it or puts a pane in its place.
import * as reg from "../registry.js";
import { get as getState } from "../../core/state.js";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

reg.css("workspace.css");

const state = { shown: "viewer", build: null, mounted: new Set(), viewerShow: [] };

/* ------------------------------------------------------------------ the part on screen */

reg._bindPart(() => ({ sid: getState.sessionId() || null, build: state.build }));
/** (the frame's own Builds list) the build now shown. */
export function setShownBuild(n) { state.build = n == null ? null : Number(n); }

/* ------------------------------------------------------------------ windows */

function visibleViewer(wb) { return wb ? wb.querySelector(":scope > .viewer:not([hidden])") : null; }

function paneFor(spec) {
  const wb = $("workbench");
  if (!wb) return null;
  let pane = wb.querySelector(`:scope > .ws-pane[data-w="${CSS.escape(spec.id)}"]`);
  if (!pane) {
    pane = document.createElement("section");
    pane.className = "ws-pane";
    pane.dataset.w = spec.id;
    pane.setAttribute("aria-label", spec.label || spec.id);
    pane.hidden = true;
    pane.innerHTML = `<div class="ws-pane-body"></div>`;
    wb.appendChild(pane);
  }
  return pane;
}

function ctx(args) { return { ...reg.currentPart(), args: args || {} }; }

/* the work area shows one window: the viewer (the page's own), or a registered window's pane */
function open(id, args = {}) {
  const wb = $("workbench"), app = $("app");
  if (!wb) return;
  if (id === "viewer") {
    wb.querySelectorAll(":scope > .ws-pane").forEach((p) => { p.hidden = true; });
    const v = visibleViewer(wb) || wb.querySelector(":scope > .viewer");
    if (v) v.hidden = false;
    state.shown = "viewer";
    wb.dataset.wsShow = "viewer";
    for (const fn of state.viewerShow) { try { fn(args); } catch (e) { console.warn("viewer show", e); } }
    return;
  }
  const spec = reg.windowSpec(id);
  if (!spec) { console.warn(`workspace: no window "${id}"`); return; }
  if (app && !app.classList.contains("wb")) { app.classList.add("wb"); app.classList.remove("wb-collapsed"); }
  const pane = paneFor(spec);
  const body = pane.querySelector(".ws-pane-body");
  if (!state.mounted.has(id)) {
    state.mounted.add(id);
    try { if (spec.mount) spec.mount(body, ctx(args)); } catch (e) { console.warn(`window ${id}`, e); }
  }
  wb.querySelectorAll(":scope > .ws-pane").forEach((p) => { p.hidden = p !== pane; });
  wb.querySelectorAll(":scope > .viewer").forEach((v) => { v.dataset.wsAside = "1"; });
  state.shown = id;
  wb.dataset.wsShow = id;
  try { if (spec.show) spec.show(args, ctx(args)); } catch (e) { console.warn(`window ${id}`, e); }
}

/** (viewer.js wiring) fn(args) for each `view` push or openWindow("viewer", args). */
export function onViewerShow(fn) { state.viewerShow.push(fn); }
export function shownWindow() { return state.shown; }

reg._bindFrame({ open, registered: () => {} });

/* the viewer's own share of a `view` push: what it is coloured by (and over what range), and where the camera is */
function viewerOnScreen() {
  const v = visibleViewer($("workbench"));
  const job = v && v.id ? v.id.replace(/^viewer-/, "") : "";
  return reg.openViewers().find((a) => a.job === job) || null;
}
onViewerShow((args) => {
  const api = viewerOnScreen();
  if (!api) return;
  if (Object.prototype.hasOwnProperty.call(args, "colour_by")) api.colourBy(args.colour_by || null, { range: args.range || null });
  if (args.camera) api.setCamera(args.camera);
});

/* a `view` push: show.window goes to openWindow, the rest of show to that window's show(args) */
reg.onPush("view", (msg) => {
  const show = (msg && msg.show) || {};
  const { window: id, ...args } = show;
  reg.openWindow(id || "viewer", args);
});

/* ------------------------------------------------------------------ the three buttons B1 answers */

const BUTTON_WORDS = { open_outputs: "Open outputs", show_in_viewer: "Show in viewer", proceed: "Proceed" };
export const builtinButtons = Object.keys(BUTTON_WORDS);
export function buttonWords(name) { return BUTTON_WORDS[name] || ""; }

/* what Proceed carries: the card's study or version (a family is a study), else its build */
function proceedContext(card) {
  const k = card && card.kind, ref = card ? card.ref : null;
  if (ref == null) return {};
  if (k === "version") return { version: ref };
  if (k === "study" || k === "family") return { study: ref };
  return { build: ref };
}

reg._bindCardButtons((name, card) => {
  if (name === "proceed") { reg.chat.send("Proceed", { context: proceedContext(card) }); return true; }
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
