// Responsibility: The one place every workspace package plugs into the page (spec Part 5.2, "the UI seam"): windows,
//                 chat cards, side panels, chat pushes, history messages, picked answers, the "About" context, the
//                 chat itself, Colour by rows and the open viewers.
// Owns: the lists of what was registered, and the context ("About #7") the next message carries.
// Boundaries: it imports nothing and draws nothing of its own. The page's own modules (composer.js, stage.js,
//             viewer.js, the workspace frame) bind the working parts with the _bind* calls at the bottom; until they
//             do, a call waits (openWindow, chat.send) or answers plainly (turnRunning() -> false). A package's hook
//             that throws is logged and skipped: one bad package never breaks the page or another package.
//
// The names below are a contract between packages. Change one only through the integration session.

const warn = (what, e) => { try { console.warn(`workspace ${what}:`, e); } catch { /* no console */ } };
function each(fns, ...args) {
  const out = [];
  for (const fn of [...fns]) {
    try { out.push(fn(...args)); } catch (e) { warn("hook", e); }
  }
  return out;
}

/* ------------------------------------------------------------------ windows */

const _windows = new Map();
let _frame = null;          // {open(id, args), registered(spec)} from the workspace frame
const _openQueue = [];

/** A window of the work area. id: "viewer" | "builds" | "compare" | "checks" | "plot" | "pipeline" | "versions" |
 *  "study". icon: Hexera's own 16 px line icon as an inline SVG string (currentColor), or null for a window opened only
 *  from a link or a card. mount(el, ctx) once; show(args, ctx) on each open with arguments; unmount(el) when it goes. */
export function registerWindow(spec) {
  if (!spec || !spec.id) { warn("registerWindow", "a window needs an id"); return; }
  _windows.set(spec.id, { order: 100, icon: null, label: spec.id, ...spec });
  if (_frame && _frame.registered) { try { _frame.registered(_windows.get(spec.id)); } catch (e) { warn("window", e); } }
}
export function windows() { return [..._windows.values()].sort((a, b) => (a.order - b.order) || String(a.id).localeCompare(b.id)); }
export function windowSpec(id) { return _windows.get(id) || null; }

/** Show window `id` with `args` (e.g. {builds: [3, 5, 7]}). What a `view` push calls with its `show`. */
export function openWindow(id, args = {}) {
  if (!_frame) { _openQueue.push([id, args]); return; }
  try { _frame.open(id, args || {}); } catch (e) { warn("openWindow", e); }
}

/* ------------------------------------------------------------------ cards in the chat */

const _cards = new Map();
let _builtinButton = null;   // (name, card, ctx) -> true when B1 handled it ("open_outputs", "show_in_viewer", "proceed")
let _fallbackCard = null;    // (el, card, ctx): how a card of a kind no package registered is drawn

/** A chat card kind. render(el, card, ctx) draws it, live and on reload (history `cards`). onButton(name, card, ctx)
 *  hears every button B1 does not handle itself ("open_outputs", "show_in_viewer", "proceed"). */
export function registerCard(kind, { render, onButton } = {}) {
  if (!kind || typeof render !== "function") { warn("registerCard", "a card needs a kind and a render"); return; }
  _cards.set(kind, { render, onButton: onButton || null });
}
export function cardKinds() { return [..._cards.keys()]; }

/** Draw `card` into `el` (used by the chat for pushed and reloaded cards). A button press inside `el` with
 *  data-button="<name>" goes to B1's own buttons first, then to the kind's onButton. */
/** THE ONE-CARD RULE (pkg 05, 18 Dec): a card pushed again with the same kind and ref and state "replaced" is the
 *  same card, out of date - the earlier one already in the chat, found here, is redrawn in its place (never a grey
 *  copy appended). Null when there is none (it is then drawn where it comes). */
export function replacedCardEl(card, root = document.getElementById("cc")) {
  if (!card || card.state !== "replaced" || card.ref == null || !root) return null;
  const esc = (v) => (globalThis.CSS && CSS.escape ? CSS.escape(String(v)) : String(v).replace(/"/g, '\\"'));
  let sel = `.im-card[data-card-kind="${esc(card.kind)}"][data-card-ref="${esc(card.ref)}"]`;
  if (card.round != null) sel += `[data-card-round="${esc(card.round)}"]`;
  return root.querySelector(sel);
}

export function drawCard(el, card, ctx = {}) {
  if (!el || !card) return el;
  // a replaced card says so on its box (02 greys it, ws_chat.css) and offers nothing to press (workspace.css hides
  // any button a package adds to it later too); its title is the one sent
  if (card.state === "replaced") {
    el.dataset.cardState = "replaced";
    // (its push carries no rows: it keeps the ones it was showing, so the chat still says what the older card offered)
    const was = card.rows && card.rows.length ? null : replacedCardEl(card);
    card = { ...card, rows: card.rows && card.rows.length ? card.rows : el._wsRows || (was && was._wsRows) || [], buttons: [] };
  } else if (el.dataset.cardState) delete el.dataset.cardState;
  el._wsRows = Array.isArray(card.rows) && card.rows.length ? card.rows : null;
  const c = { ...partContext(), ...ctx };
  el.classList.add("ws-card");
  el.dataset.kind = String(card.kind || "");
  const reg = _cards.get(card.kind);
  try {
    if (reg) reg.render(el, card, c);
    else if (_fallbackCard) _fallbackCard(el, card, c);
  } catch (e) { warn(`card ${card.kind}`, e); }
  if (!el._wsButtons) {
    el._wsButtons = true;
    el.addEventListener("click", (ev) => {
      const b = ev.target && ev.target.closest && ev.target.closest("[data-button]");
      if (!b || !el.contains(b)) return;
      cardButton(b.dataset.button, card, { ...partContext(), ...ctx, el, button: b });
    });
  }
  return el;
}

/** A card's button by name: B1's own three first, then the card kind's onButton. */
export function cardButton(name, card, ctx = {}) {
  if (_builtinButton) {
    try { if (_builtinButton(name, card, ctx)) return true; } catch (e) { warn("card button", e); }
  }
  const reg = card && _cards.get(card.kind);
  if (reg && reg.onButton) { try { reg.onButton(name, card, ctx); return true; } catch (e) { warn("card button", e); } }
  return false;
}

/* ------------------------------------------------------------------ the facts column */

const _side = new Map();
/** A section of the facts column: when(ctx) -> bool says whether it shows, mount(el, ctx) draws it. */
export function registerSidePanel(id, { when, mount } = {}) {
  if (!id || typeof mount !== "function") { warn("registerSidePanel", "a side panel needs an id and a mount"); return; }
  _side.set(id, { id, when: when || (() => true), mount });
}
export function sidePanels() { return [..._side.values()]; }

/* ------------------------------------------------------------------ chat pushes, history, answers */

export const PUSH_STATUSES = ["view", "card", "study", "worker"];
const _push = new Map(PUSH_STATUSES.map((s) => [s, new Set()]));

/** fn(msg) for each chat push of `status` ("view" | "card" | "study" | "worker"). Returns an off() function. */
export function onPush(status, fn) {
  if (!_push.has(status)) _push.set(status, new Set());
  _push.get(status).add(fn);
  return () => _push.get(status).delete(fn);
}
/** (the chat stream and mock_push.js) one push message, {status, ...}. */
export function emitPush(msg) {
  if (!msg || !_push.has(msg.status)) return false;
  each(_push.get(msg.status), msg);
  return true;
}

const _history = new Set();
/** fn(msg, el) for each Opus message drawn, live or from history. msg is the stored message ({role, content, steps?,
 *  cards?, answered?}); el is its element in the chat. */
export function onHistoryMessage(fn) { _history.add(fn); return () => _history.delete(fn); }
export function emitHistoryMessage(msg, el) { each(_history, msg, el); }

const _choice = new Set();
/** fn({question, choices, answer}, el) after the user picks an answer (and for a reloaded `answered`). */
export function onChoice(fn) { _choice.add(fn); return () => _choice.delete(fn); }
export function emitChoice(info, el) { each(_choice, info, el); }

/* ------------------------------------------------------------------ the "About #N" context */

const CONTEXT_KEYS = ["build", "step", "input", "version", "study"];
let _context = {};
const _contextFns = new Set();

/** What the next message is about (contract Context: {build?, step?, input?, version?, study?}). Shown as the
 *  "About #7 ×" chip above the chat box and sent with each message as `context`. setContext(null) clears it. */
export function setContext(ctx) {
  const next = {};
  for (const k of CONTEXT_KEYS) {
    const v = ctx ? ctx[k] : undefined;
    if (v !== null && v !== undefined && v !== "") next[k] = v;
  }
  if (JSON.stringify(next) === JSON.stringify(_context)) return;
  _context = next;
  each(_contextFns, getContext());
}
export function getContext() { return { ..._context }; }
export function onContext(fn) { _contextFns.add(fn); return () => _contextFns.delete(fn); }

/* ------------------------------------------------------------------ the chat */

let _chat = null;          // {send(text, {context}), press(context, tell), repair(choice), turnRunning(), stopTurn(), controlsHost()} from composer.js
const _sendQueue = [];
const _turnFns = new Set();
const _intercepts = [];
let _turn = "idle";

export const chat = {
  /** Send `text` to Opus as the user's message, with `context` (default: the chip's). */
  send(text, { context } = {}) {
    if (!_chat) return new Promise((resolve) => _sendQueue.push([text, context, resolve]));
    return _chat.send(text, { context });
  },
  turnRunning() { return _turn === "running"; },
  /** fn("idle" | "running") on each change of the talk turn. */
  onTurnState(fn) { _turnFns.add(fn); return () => _turnFns.delete(fn); },
  /** The press of a card's Proceed: the only thing that starts anything. context: {study} | {version} | {}. Resolves to
   *  whether it started (false: `tell(line)` says why - the chat when not given - and the card can be pressed again). */
  press(context, tell) { return _chat && _chat.press ? _chat.press(context || {}, tell) : Promise.resolve(false); },
  /** The live card's repair choice ("direct" | "repair"), saved at once; a press waits for it. Resolves to "" when
   *  saved, else the one plain line that says why not. */
  repair(choice) { return _chat && _chat.repair ? _chat.repair(choice) : Promise.resolve("That did not save. Pick again."); },
  /** What the slot above the chat box shows now: {card, part_reading} as the composer last had them. */
  card() { return _chat && _chat.card ? _chat.card() : { card: null, part_reading: null }; },
  stopTurn() { return _chat ? _chat.stopTurn() : Promise.resolve(null); },
  /** fn(text) -> true when it handled a typed message (then nothing is sent). */
  interceptSend(fn) { _intercepts.push(fn); return () => { const i = _intercepts.indexOf(fn); if (i >= 0) _intercepts.splice(i, 1); }; },
  /** The element where Stop / Send now / Send sit. */
  controlsHost() { return _chat ? _chat.controlsHost() : null; },
};

/** (composer.js) a typed message, before it is sent: true when a package took it. */
export function interceptSend(text) {
  for (const fn of [..._intercepts]) {
    try { if (fn(text) === true) return true; } catch (e) { warn("interceptSend", e); }
  }
  return false;
}
/** (composer.js) the talk turn's state changed. */
export function setTurnState(state) {
  const s = state === "running" ? "running" : "idle";
  if (s === _turn) return;
  _turn = s;
  each(_turnFns, s);
}

/* ------------------------------------------------------------------ the viewer */

const _colourBy = new Map();
/** A row of the viewer's Colour by list. available(surf) -> bool; apply(viewerApi) colours the mesh and draws its
 *  own key in viewerApi.keyHost; clear(viewerApi) undoes it. family: "shape" | "size" | another word.
 *  A viewer reads the rows as it opens; one already open (a mesh opened while the packages were still loading) is
 *  handed the new row here. openViewers() has dropped the closed ones, so there is no listener to leave behind. */
export function registerColourBy(row) {
  if (!row || !row.key || typeof row.apply !== "function") { warn("registerColourBy", "a row needs a key and an apply"); return; }
  _colourBy.set(row.key, { label: row.key, family: "", available: () => true, clear: () => {}, ...row });
  for (const v of openViewers()) { try { v.colourByAdded && v.colourByAdded(); } catch (e) { warn("registerColourBy", e); } }
}
export function colourByRows() { return [..._colourBy.values()]; }

const _viewerFns = new Set();
const _viewers = [];
/** fn(viewerApi) each time a viewer opens (and at once for each viewer already open). */
export function onViewer(fn) {
  _viewerFns.add(fn);
  for (const v of openViewers()) { try { fn(v); } catch (e) { warn("onViewer", e); } }
  return () => _viewerFns.delete(fn);
}
/** The viewers on the page now, oldest first. */
export function openViewers() {
  for (let i = _viewers.length - 1; i >= 0; i--) {
    const v = _viewers[i];
    if (v.gone || !v.keyHost || !v.keyHost.isConnected) { _viewers.splice(i, 1); try { v.dispose && v.dispose(); } catch { /* gone */ } }
  }
  return _viewers.slice();
}
/** (viewer.js) a viewer opened. */
export function viewerOpened(api) {
  openViewers();
  _viewers.push(api);
  each(_viewerFns, api);
}

/* ------------------------------------------------------------------ small shared helpers */

const _sheets = new Set();
/** Add a stylesheet link once. A bare name ("ws_plot.css") is the page's own /static/css/ folder. */
export function css(href) {
  if (!href || typeof document === "undefined") return null;
  let url = String(href);
  if (!/^(https?:)?\/|^\.{0,2}\//.test(url) && !/^[a-z]+:/i.test(url)) url = `/static/css/${url}`;
  const abs = new URL(url, document.baseURI).href;
  if (_sheets.has(abs) || [...document.querySelectorAll("link[rel=stylesheet]")].some((l) => l.href === abs)) return null;
  _sheets.add(abs);
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = abs;
  document.head.appendChild(link);
  return link;
}

let _part = null;          // () => {sid, build} from the workspace frame
/** The part on screen: {sid, build} (build: the shown build's number, or null). */
export function currentPart() {
  if (_part) { try { return _part(); } catch (e) { warn("currentPart", e); } }
  return { sid: null, build: null };
}
function partContext() { const p = currentPart(); return { sid: p.sid, build: p.build }; }

/* ------------------------------------------------------------------ binding the page's own parts (B1 only) */

export function _bindFrame(frame) {
  _frame = frame;
  for (const w of _windows.values()) { try { frame.registered && frame.registered(w); } catch (e) { warn("window", e); } }
  while (_openQueue.length) { const [id, args] = _openQueue.shift(); openWindow(id, args); }
}
export function _bindPart(fn) { _part = fn; }
export function _bindCardButtons(fn) { _builtinButton = fn; }
export function _bindFallbackCard(fn) { _fallbackCard = fn; }
export function _bindChat(impl) {
  _chat = impl;
  while (_sendQueue.length) { const [t, c, resolve] = _sendQueue.shift(); resolve(impl.send(t, { context: c })); }
}

// one object for tests and the browser console
globalThis.__hexeraWorkspace = {
  registerWindow, openWindow, windows, registerCard, drawCard, cardKinds, registerSidePanel, sidePanels, onPush, emitPush,
  onHistoryMessage, onChoice, setContext, getContext, onContext, chat, registerColourBy, colourByRows, onViewer,
  openViewers, css, currentPart,
};
