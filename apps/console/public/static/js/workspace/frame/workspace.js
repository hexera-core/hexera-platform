// Responsibility: The workspace frame (spec F1, F3, F4, F13): the top row (breadcrumbs, window icons), the work area's
//                 windows (one, or two stacked), and in the facts panel the shown build's header, its outputs, the
//                 registered side panels and the Builds list - all read from the part's build records (workspace-v1).
// Owns: which build is shown, which are ticked (kept per part), which windows are open (frame/windows.js keeps that),
//       the panes of registered windows, and the study rows that pushes fill in before the list is read again.
// Boundaries: it reads only through api/workspace.js and hears pushes only through the registry. With no builds list
//             from the server (an older server, a run opened by link) the top row and the panel additions are not
//             drawn and the page is as before; registered windows still open in a pane. With ?mock=1 it opens the
//             demo part. Nothing here builds, tags or sends on its own: "Tag as version" puts words in the chat box.
import * as reg from "../registry.js";
import * as api from "../../api/workspace.js";
import { installed, mockOn, ready as mockReady } from "../../api/mock_workspace.js";
import { get as getState, watch } from "../../core/state.js";
import { intakeOrder } from "../../core/conversation.js";
import { Stage, openLightbox } from "../../render/stage.js";
import { holdPush, resumeSession } from "../../shell/composer.js";
import { getGeometrySkin } from "../../api/endpoints.js";
import { openViewer } from "../../viewer/viewer.js";
import { renderBuildHeader } from "../builds/header.js";
import { renderBuilds } from "../builds/list.js";
import { openOutputs, renderOutputs } from "../builds/outputs.js";
import { mountCrumbs, partName, setCrumbFile } from "./crumbs.js";
import { iconWindows, mountWindows } from "./windows.js";

const $ = (id) => document.getElementById(id);
const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };

const ws = {
  sid: null, part: "", builds: null, studies: [], fields: null, shown: null, ticked: new Set(), open: new Set(),
  full: new Map(), outputs: new Map(), wins: null, asked: null, viewArgs: null, mounted: new Set(), live: new Map(), timer: 0, refreshT: 0,
  loading: null, args: new Map(),
};

/* ---------------------------------------------------------------- what the packages read */

/** What a window's mount/show and a side panel get: the part, its builds, the shown build, the ticked ones. */
export function frameContext(args = {}) {
  return { sid: ws.sid || getState.sessionId() || null, build: ws.shown, part: ws.part, builds: allBuilds(),
           ticked: [...ws.ticked].sort((a, b) => a - b), studies: ws.studies, fields: ws.fields, args };
}
reg._bindPart(() => ({ sid: ws.sid || getState.sessionId() || null, build: ws.shown }));

/** Put words in the chat box for the user to send (the chat is the one place to type). */
export function askInChat(text) {
  const inp = $("chat-input");
  if (!inp) return;
  inp.value = text;
  inp.dispatchEvent(new Event("input", { bubbles: true }));
  inp.focus();
  try { inp.setSelectionRange(text.length, text.length); } catch { /* not a text box */ }
}

/* the list the user sees: the records, and a study's new builds the pushes named before the records were read again */
function allBuilds() {
  const have = new Set((ws.builds || []).map((b) => b.number));
  return (ws.builds || []).concat([...ws.live.values()].filter((b) => !have.has(b.number)));
}

/* ---------------------------------------------------------------- the part's records */

const TICKS = (sid) => `hexera.ticks.${sid}`;
function loadTicks(sid) {
  try { return new Set((JSON.parse(localStorage.getItem(TICKS(sid)) || "[]") || []).map(Number)); } catch { return new Set(); }
}
function saveTicks() { try { localStorage.setItem(TICKS(ws.sid), JSON.stringify([...ws.ticked])); } catch { /* not kept */ } }

async function onSession(sid) {
  if (sid === ws.sid) return;
  clearInterval(ws.timer);
  Object.assign(ws, { sid, part: "", builds: null, studies: [], fields: null, shown: null, ticked: sid ? loadTicks(sid) : new Set(),
                      open: new Set(), full: new Map(), outputs: new Map(), wins: null, live: new Map(), loading: null });
  // (ws.asked and ws.viewArgs stay: a window or a build asked for while the part was still arriving is shown once
  // its row and its builds are here)
  teardown();
  if (wantLoad()) await load();
}

/* The records are read once per part, when the work area first opens for it (a part or a result on screen): before
   that the frame draws nothing, so a chat-only page asks the server for nothing more than before. */
function wantLoad() {
  const app = $("app");
  return !!(ws.sid && !ws.loading && app && app.classList.contains("wb"));
}

async function load() {
  const sid = ws.sid;
  const p = (async () => {
    const [b, s, f] = await Promise.all([api.listBuilds(sid), api.listStudies(sid), api.fields(sid)]);
    if (ws.sid !== sid) return;
    ws.builds = b && Array.isArray(b.builds) ? b.builds : null;
    ws.studies = (s && s.studies) || [];
    ws.fields = (f && f.fields) || null;
    if (ws.builds) ws.ticked = new Set([...ws.ticked].filter((n) => ws.builds.some((x) => x.number === n)));
  })();
  ws.loading = p;
  await p;
  if (ws.sid !== sid) return;
  if (!ws.builds) { teardown(); return; }
  followLive();
  frame();
  // a build asked for in the Viewer before the list was here is shown now
  const asked = ws.viewArgs; ws.viewArgs = null;
  if (asked) { ws.viewAsked = true; await showInViewer(asked); }
}

/* building ones change: the list is read again now and then until each has ended (study pushes say it sooner) */
function followLive() {
  clearInterval(ws.timer);
  const going = allBuilds().some((b) => b.status === "building") || ws.studies.some((s) => s.status === "running");
  if (going && !mockOn()) ws.timer = setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  // the chat stream stays open while a study runs, so its study and worker pushes arrive
  // (the demo part has no socket: mock_push plays its pushes)
  if (ws.sid && !mockOn()) holdPush(ws.sid, ws.studies.some((s) => s.status === "running" || s.status === "waiting_proceed"));
}

async function refresh() {
  const sid = ws.sid;
  const [b, s] = await Promise.all([api.listBuilds(sid), api.listStudies(sid)]);
  if (ws.sid !== sid || !b || !Array.isArray(b.builds)) return;
  const was = new Map((ws.builds || []).map((x) => [x.number, x.status]));
  ws.builds = b.builds;
  if (s && s.studies) ws.studies = s.studies;
  for (const x of ws.builds) { ws.live.delete(x.number); if (x.status === "building") { ws.full.delete(x.number); ws.outputs.delete(x.number); } }
  followLive();
  frame();
  // the shown build has just ended: its mesh takes the place of the part drawn while it built
  const shown = ws.builds.find((x) => x.number === ws.shown);
  if (shown && was.get(shown.number) === "building" && shown.status !== "building") await reshow(shown);
}

/* build `b`'s viewer opened again: the one drawn while it built goes, its mesh (or why it has none) comes */
async function reshow(b) {
  const old = $(`viewer-${b.job_id || `build-${ws.sid}-${b.number}`}`);
  if (!old || old.hidden) return;
  old.remove();
  await showBuild(b.number, { chip: false, bring: false });
}
function refreshSoon(ms = 800) { clearTimeout(ws.refreshT); ws.refreshT = setTimeout(refresh, ms); }

/* ---------------------------------------------------------------- study and worker pushes (contract 8.7) */

const WORDS = { passed: "Passed", notes: "Passed with notes", not_delivered: "Not delivered", building: "Building", stopped: "Stopped" };

reg.onPush("study", (msg) => {
  const s = msg && msg.study;
  if (!s || !s.id || !ws.builds) return;
  const i = ws.studies.findIndex((x) => x.id === s.id);
  if (i >= 0) ws.studies[i] = s; else ws.studies.push(s);
  for (const r of s.rounds || []) for (const w of r.workers || []) liveRow(s, r, w);
  followLive();
  redraw();
});

reg.onPush("worker", (msg) => {
  const w = msg && msg.worker;
  if (!w || w.build == null || !ws.builds) return;
  const s = ws.studies.find((x) => x.id === msg.study_id);
  let round = null;
  if (s) {
    s.rounds = s.rounds || [];
    round = s.rounds.find((r) => (r.workers || []).some((x) => x.build === w.build)) || s.rounds[s.rounds.length - 1];
    if (!round) { round = { n: 1, why: "", workers: [] }; s.rounds.push(round); }
    round.workers = round.workers || [];
    const j = round.workers.findIndex((x) => x.build === w.build);
    if (j >= 0) round.workers[j] = w; else round.workers.push(w);
  }
  liveRow(s || { id: msg.study_id }, round, w);
  // a worker that finished: its record now holds its numbers
  if (w.state === "done" || w.state === "failed") refreshSoon();
  redraw();
});

/* a study build the list has no record of yet: one row from the worker's own push (number, state, when) */
function liveRow(study, round, w) {
  const known = (ws.builds || []).find((b) => b.number === w.build);
  if (known) {
    if (known.status === "building" && (w.state === "done" || w.state === "failed")) refreshSoon();
    return;
  }
  const status = w.state === "done" ? (w.status || "passed") : (w.state === "failed" ? (w.status || "not_delivered") : "building");
  ws.live.set(w.build, { number: w.build, status, status_words: WORDS[status] || status, study_id: study.id,
                         round: round ? round.n : null, started_by: "opus", started_at: w.since || null, ended_at: null,
                         step: w.step || null, facts: {}, checks: [], fails: 0 });
}

function workersOf() {
  const m = new Map();
  for (const s of ws.studies || []) for (const r of s.rounds || []) for (const w of r.workers || []) if (w && w.build != null) m.set(w.build, w);
  return m;
}

/* ---------------------------------------------------------------- the frame */

function visibleViewer() {
  const wb = $("workbench");
  return wb ? wb.querySelector(":scope > .viewer:not([hidden])") : null;
}
const jobOf = (v) => (v && v.id ? v.id.replace(/^viewer-/, "") : "");
const isResultViewer = (v) => !!v && !v.classList.contains("gc-stage") && !v.classList.contains("tm-stage")
  && !v.classList.contains("part-view") && !!v.querySelector(":scope > .v-bar");

/* a class set only when it differs: classList.add/remove always write the attribute, and the frame's own observers
   would hear that write and frame again, without end */
function setClass(e, cls, on) { if (e && e.classList.contains(cls) !== !!on) e.classList.toggle(cls, !!on); }

/* the last part's own pieces go; the frame itself never does (Areen, 18 Dec: the old layout showed for a moment each
   time a part or a run was opened, while its records were read) */
function teardown() {
  const wb = $("workbench");
  if (!wb) return;
  wb.querySelectorAll(":scope > .ws-top:not([data-start])").forEach((x) => x.remove());
  wb.querySelectorAll(".ws-bh, .ws-out, .ws-builds, .ws-side").forEach((x) => x.remove());
  setClass(wb, "ws-stacked", false);
  ws.wins = null;
  frameStart();
}

/* the observers' way in: once per burst of changes, after they settle */
let frameT = 0;
function frameSoon() {
  if (!ws.builds) { frameStart(); return; }
  if (frameT) return;
  frameT = setTimeout(() => { frameT = 0; frame(); }, 30);
}

/* THE TOP ROW WITHOUT A PART'S RECORDS (no part yet, or they are still being read, or the server has none): where the
   user is and the file's name. The window icons come with the records - before them there is nothing for a window to
   show - and the part's own row then takes this one's place. */
function frameStart() {
  const wb = $("workbench"), app = $("app");
  const view = wb && wb.querySelector(":scope > .start-view");
  if (!app || !wb) return;
  let top = wb.querySelector(":scope > .ws-top");
  if (top && top.dataset.start !== "1") return;      // the part's own row, or this one already followed
  setClass(wb, "ws-on", true);
  setClass(app, "ws-app", true);
  // (the page is painted with this row already: it is taken over as it stands)
  if (!top) { top = el("div", "ws-top", `<div class="ws-crumbs-host"></div>`); wb.prepend(top); }
  top.dataset.start = "followed";
  const host = top.querySelector(".ws-crumbs-host"), label = $("file-label");
  mountCrumbs(host, { part: "New part", menu: false, projectsHref: globalThis.__HEXERA_ROUTED__ ? "/runs" : "" });
  const put = () => {
    const file = label ? label.textContent : "";
    if (file && view) delete view.dataset.opening;           // (no name is shown while the address's part is being read)
    host.querySelector(".ws-cr-part").textContent = partName(file) || "New part";
    setCrumbFile(host, file);
  };
  put();
  if (label) new MutationObserver(put).observe(label, { childList: true, characterData: true, subtree: true });
}

let framing = false;
function frame() {
  const wb = $("workbench"), app = $("app");
  if (!wb || !app || !ws.builds || !app.classList.contains("wb")) return;
  if (framing) return;
  framing = true;
  try {
    setClass(wb, "ws-on", true);
    setClass(app, "ws-app", true);
    let top = wb.querySelector(":scope > .ws-top");
    if (top && top.dataset.start) { top.remove(); top = null; }   // the row of a page with no part yet
    if (!top) {
      top = el("div", "ws-top", `<div class="ws-crumbs-host"></div><div class="ws-wins"></div>`);
      wb.prepend(top);
      ws.part = ws.part || partName(($("file-label") || {}).textContent || "") || (mockOn() && installed() ? installed().part : "");
      mountCrumbs(top.querySelector(".ws-crumbs-host"), {
        part: ws.part, sid: () => ws.sid, projectsHref: globalThis.__HEXERA_ROUTED__ ? "/runs" : "",
        // a menu item that asks Opus sends the words, as if typed and sent (the chat draws them)
        onSend: (text) => reg.chat.send(text),
        onRenamed: (title) => { ws.part = title; },
        onNewPart: () => { location.href = globalThis.__HEXERA_ROUTED__ ? "/runs/new" : location.pathname; },
      });
      ws.wins = mountWindows(top.querySelector(".ws-wins"), { sid: ws.sid, windows: () => iconWindows(reg.windows()),
                                                               onChange: applyWindows });
      // a window asked for before the row was here wins over the one kept from last time
      if (ws.asked) { const id = ws.asked; ws.asked = null; if (!ws.wins.state().show.includes(id)) ws.wins.set({ show: [id] }); }
      // the file's name, last in the crumbs, as the file bar has it (it changes with a new upload)
      const crumbsHost = top.querySelector(".ws-crumbs-host"), label = $("file-label");
      const putFile = () => setCrumbFile(crumbsHost, label ? label.textContent : "");
      putFile();
      if (label) new MutationObserver(putFile).observe(label, { childList: true, characterData: true, subtree: true });
    }
    // the shown build follows the viewer on screen (a run's own result opened by the page)
    const v = visibleViewer();
    const onScreen = allBuilds().find((b) => b.job_id && b.job_id === jobOf(v));
    if (onScreen && !(v && v.dataset.wsBuild)) ws.shown = onScreen.number;
    else if (v && v.dataset.wsBuild) ws.shown = Number(v.dataset.wsBuild);
    attachPanel();
    if (ws.wins) applyWindows(ws.wins.state(), false);
  } finally { framing = false; }
}

/* the list, the header and the panes again, after a push or a tick (no viewer change) */
function redraw() {
  const wb = $("workbench");
  if (!wb || !wb.classList.contains("ws-on")) { frame(); return; }
  attachPanel();
  drawBuildsPane();
}

/* ---------------------------------------------------------------- the facts panel */

async function attachPanel() {
  drawBuildsPane();
  const v = visibleViewer();
  if (!isResultViewer(v) || !ws.builds) return;
  const bar = v.querySelector(":scope > .v-bar");
  let bh = bar.querySelector(":scope > .ws-bh"), out = bar.querySelector(":scope > .ws-out"), bl = bar.querySelector(":scope > .ws-builds");
  if (!bh) { bh = el("div", "v-sec ws-bh"); bar.prepend(bh); }
  if (!out) { out = el("div", "v-sec ws-out"); bh.after(out); }
  if (!bl) {
    bl = el("details", "v-sec ws-builds", `<summary class="ws-builds-sum"></summary><div class="ws-builds-list"></div>`);
    bar.append(bl);
    bl.addEventListener("toggle", () => { if (ws.wins && ws.wins.state().builds !== bl.open) ws.wins.set({ builds: bl.open }); });
  }
  bl.querySelector(".ws-builds-sum").textContent = `Builds · ${allBuilds().length}`;
  drawList(bl.querySelector(".ws-builds-list"));
  if (ws.wins) bl.open = !!ws.wins.state().builds;
  const n = ws.shown;
  if (n == null) { bh.innerHTML = ""; out.innerHTML = ""; drawSide(bar, out); return; }
  const sum = allBuilds().find((b) => b.number === n);
  if (bh.dataset.n !== String(n) || !bh.firstChild) renderBuildHeader(bh, sum, { onAsk: askInChat });
  bh.dataset.n = String(n);
  const [full, outputs] = await Promise.all([fullBuild(n), outputsOf(n)]);
  if (ws.shown !== n || !bh.isConnected) return;
  if (full) renderBuildHeader(bh, full, { onAsk: askInChat });
  const wasOpen = !!out.querySelector("details.ov[open]") && out.dataset.n === String(n);
  renderOutputs(out, { build: full || sum, outputs, fields: ws.fields, open: wasOpen,
    onPicture: (pics, i) => { const p = pics[i]; if (p && p.url) openLightbox(p.url); } });
  out.dataset.n = String(n);
  drawSide(bar, out);
}

/* the registered side panels, under the outputs, each when it says it applies */
function drawSide(bar, after) {
  const ctx = frameContext();
  const sig = `${ctx.sid}#${ctx.build}`;
  let at = after;
  for (const p of reg.sidePanels()) {
    let host = bar.querySelector(`:scope > .ws-side[data-side="${CSS.escape(p.id)}"]`);
    let on = false;
    try { on = !!p.when(ctx); } catch (e) { console.warn(`side panel ${p.id}`, e); }
    if (!on) { if (host) host.remove(); continue; }
    if (!host) { host = el("div", "v-sec ws-side"); host.dataset.side = p.id; }
    at.after(host);
    at = host;
    if (host.dataset.sig === sig) continue;
    host.dataset.sig = sig;
    host.replaceChildren();
    try { p.mount(host, ctx); } catch (e) { console.warn(`side panel ${p.id}`, e); }
  }
}

/** One build with every field (steps, tries, pictures), read once (again while it builds). */
export async function fullBuild(n) {
  if (ws.full.has(n)) return ws.full.get(n);
  const b = await api.getBuild(ws.sid, n);
  if (b && b.status !== "building") ws.full.set(n, b);
  return b;
}

async function outputsOf(n) {
  if (ws.outputs.has(n)) return ws.outputs.get(n);
  const o = await api.buildOutputs(ws.sid, n);
  const list = (o && o.outputs) || [];
  if (o) ws.outputs.set(n, list);
  return list;
}

function drawList(host) {
  renderBuilds(host, {
    builds: allBuilds(), studies: ws.studies, shown: ws.shown, ticked: ws.ticked, workers: workersOf(), open: ws.open,
    onShow: (n) => showBuild(n),
    onTick: (n, on) => { if (on) ws.ticked.add(n); else ws.ticked.delete(n); saveTicks(); ticked(); },
    onFolder: (id, open) => { if (open) ws.open.add(id); else ws.open.delete(id); },
  });
}

/* ticks feed Compare and Plot: their windows hear the new list through show() when they are on screen */
function ticked() {
  drawBuildsPane();
  const v = visibleViewer();
  const bl = v && v.querySelector(":scope > .v-bar > .ws-builds .ws-builds-list");
  if (bl) drawList(bl);
  for (const id of (ws.wins ? ws.wins.state().show : [])) {
    const spec = reg.windowSpec(id);
    if (spec && spec.show && ws.mounted.has(id)) {
      try { spec.show({ ...(ws.args.get(id) || {}), ticked: frameContext().ticked }, frameContext()); } catch (e) { console.warn(`window ${id}`, e); }
    }
  }
}

/* ---------------------------------------------------------------- the windows */

function paneFor(id, label) {
  const wb = $("workbench");
  let pane = wb.querySelector(`:scope > .ws-pane[data-w="${CSS.escape(id)}"]`);
  if (!pane) {
    pane = el("section", "ws-pane", `<div class="ws-pane-body"></div>`);
    pane.dataset.w = id;
    pane.setAttribute("aria-label", label || id);
    pane.hidden = true;
    wb.appendChild(pane);
  }
  return pane;
}

/* Builds as a window of its own: only before a result is on screen (then it folds under the facts) */
function drawBuildsPane() {
  const wb = $("workbench");
  if (!wb || !ws.builds || !wb.classList.contains("ws-on")) return;
  const pane = paneFor("builds", "Builds");
  drawList(pane.querySelector(".ws-pane-body"));
}

function mountWindow(id, args) {
  const spec = reg.windowSpec(id);
  if (!spec) return null;
  const pane = paneFor(id, spec.label);
  const body = pane.querySelector(".ws-pane-body");
  const ctx = frameContext(args);
  if (!ws.mounted.has(id)) {
    ws.mounted.add(id);
    try { if (spec.mount) spec.mount(body, ctx); } catch (e) { console.warn(`window ${id}`, e); }
  }
  return { spec, pane, ctx };
}

function applyWindows(st, fire = true) {
  const wb = $("workbench");
  if (!wb) return;
  const v = visibleViewer();
  const result = isResultViewer(v);
  // Builds open with no result on screen is a window of its own, after the others
  const show = st.show.filter((k) => k === "viewer" || reg.windowSpec(k));
  if (!show.length) show.push("viewer");
  if (st.builds && !result && ws.builds) show.push("builds");
  for (const id of show) if (id !== "viewer" && id !== "builds") mountWindow(id, ws.args.get(id) || {});
  if (wb.dataset.wsShow !== show.join(" ")) wb.dataset.wsShow = show.join(" ");
  setClass(wb, "ws-stacked", show.length > 1);
  wb.querySelectorAll(":scope > .viewer").forEach((x) => { x.style.order = ""; });
  if (v) v.style.order = String(show.indexOf("viewer") + 2);
  wb.querySelectorAll(":scope > .ws-pane").forEach((p) => {
    const at = show.indexOf(p.dataset.w);
    if (p.hidden !== (at < 0)) p.hidden = at < 0;
    p.style.order = at < 0 ? "" : String(at + 2);
  });
  const bl = v && v.querySelector(":scope > .v-bar > .ws-builds");
  if (bl && bl.open !== !!st.builds) bl.open = !!st.builds;
  if (fire) window.dispatchEvent(new Event("resize"));
}

/* openWindow(id, args) and a `view` push: the window shown (alone), its show(args) */
async function open(id, args = {}) {
  const wb = $("workbench"), app = $("app");
  if (!wb) return;
  if (id === "builds") {
    if (ws.wins) ws.wins.set({ builds: true }); else ws.args.set("builds", args);
    return;
  }
  if (id !== "viewer" && !reg.windowSpec(id)) { console.warn(`workspace: no window "${id}"`); return; }
  // any window asked for opens the work area, the Viewer too (a deep-linked part has no other way in)
  if (app && !app.classList.contains("wb")) { app.classList.add("wb"); app.classList.remove("wb-collapsed"); }
  ws.args.set(id, args);
  // asked before this part's row is up (a deep link, a package on load): its row shows this, not the kept choice
  if (!ws.wins || !ws.sid) ws.asked = id;
  if (ws.wins) {
    const st = ws.wins.state();
    if (!st.show.includes(id)) ws.wins.set({ show: [id] });
    else applyWindows(st);
  } else {
    // no row yet (the part is still loading) or no frame at all: the window alone in the work area
    applyWindows({ show: [id], builds: false });
  }
  if (id === "viewer") return showInViewer(args);
  const m = mountWindow(id, args);
  if (m && m.spec.show) { try { m.spec.show(args, m.ctx); } catch (e) { console.warn(`window ${id}`, e); } }
}
reg._bindFrame({ open, registered: () => { if (ws.wins) ws.wins.redraw(); } });

/* the viewer's share of a `view` push: which build, what it is coloured by (over what range), the camera, the outputs */
async function showInViewer(args) {
  const n = Array.isArray(args.builds) && args.builds.length ? Number(args.builds[0]) : null;
  // the part's builds are not read yet (a deep link, a package on load): kept, and shown once they are (load())
  if (n != null && !ws.builds) { ws.viewArgs = args; if (wantLoad()) load(); return; }
  if (n != null && n !== ws.shown) await showBuild(n, { chip: false });
  const v = visibleViewer();
  if (args.outputs) { await attachPanel(); openOutputs(v && v.querySelector(".ws-out")); }
  const wants = Object.prototype.hasOwnProperty.call(args, "colour_by") || args.camera;
  if (!wants || !v) return;
  const api = await viewerApiOf(jobOf(v));
  if (!api) return;
  if (Object.prototype.hasOwnProperty.call(args, "colour_by")) api.colourBy(args.colour_by || null, { range: args.range || null });
  if (args.camera) api.setCamera(args.camera);
}

/* the viewerApi of the viewer of `job`, once it has opened (it opens when it comes on screen) */
function viewerApiOf(job, ms = 20000) {
  const now = reg.openViewers().find((a) => a.job === job);
  if (now) return Promise.resolve(now);
  return new Promise((resolve) => {
    let off = null;
    const t = setTimeout(() => { if (off) off(); resolve(null); }, ms);
    off = reg.onViewer((a) => { if (a.job === job) { clearTimeout(t); if (off) off(); resolve(a); } });
  });
}

/* ---------------------------------------------------------------- showing a build */

function viewerOpts(b) {
  const o = { files: [], createdAt: b.started_at, endedAt: b.ended_at, sid: ws.sid, build: b.number,
              loadSurface: () => api.buildSurface(ws.sid, b.number) };
  if (b.status === "building") {
    o.noMesh = `#${b.number} is still building.`;
    // the part's CAD meanwhile, the stage's own skin of it (never an error on a build that has not ended)
    o.cadSkin = () => getGeometrySkin(ws.sid);
  }
  else if (b.status === "not_delivered" || b.status === "stopped") {
    o.noMesh = `#${b.number} was ${b.status === "stopped" ? "stopped" : "not delivered"}, so it has no mesh to show.`;
    o.metrics = { pass: false };
  } else {
    o.metrics = { pass: true };
    if (b.status === "notes") o.outcome = "passed_with_notes";
  }
  return o;
}

/** Make build `n` the shown build: its mesh in the Viewer, its facts in the panel, "About #n" above the chat box. */
export async function showBuild(n, { chip = true, bring = true } = {}) {
  const b = allBuilds().find((x) => x.number === Number(n));
  if (!b) return false;
  ws.shown = b.number;
  if (chip) reg.setContext({ build: b.number });
  // (bring: false - the demo's own first build - leaves the windows as they are, a window asked for included)
  if (bring && ws.wins && !ws.wins.state().show.includes("viewer")) {
    const st = ws.wins.state();
    ws.wins.set({ show: st.show.length > 1 ? ["viewer", st.show[1]] : ["viewer", st.show[0]].filter((x, i, a) => a.indexOf(x) === i) });
  }
  const wb = $("workbench");
  const job = b.job_id || `build-${ws.sid}-${b.number}`;
  const had = $(`viewer-${job}`);
  if (had && wb && had.parentElement === wb) {
    wb.querySelectorAll(":scope > .viewer").forEach((x) => { x.hidden = x !== had; });
    window.dispatchEvent(new Event("resize"));
  } else {
    const cur = visibleViewer();
    const replaces = cur && cur.dataset.wsBuild ? jobOf(cur) : undefined;
    await openViewer(job, Stage.col(), { ...viewerOpts(b), replaces });
    const opened = $(`viewer-${job}`);
    if (opened) opened.dataset.wsBuild = String(b.number);
  }
  frame();
  return true;
}

/* ---------------------------------------------------------------- the demo part (?mock=1) */

async function until(test, ms = 8000) {
  const t0 = Date.now();
  while (!test()) { if (Date.now() - t0 > ms) return false; await new Promise((r) => setTimeout(r, 40)); }
  return true;
}

async function bootDemo() {
  const part = await mockReady;
  if (!part) return;
  await until(() => $("cc") || ($("stage") && $("stage").children.length));
  // the stored conversation is drawn once every package is in, so its cards and step lines are theirs
  const [h] = await Promise.all([api.history(part.session), import("../plugins.js").then((m) => m.loaded, () => [])]);
  if (!h) return;
  Stage.clearEmpty();
  for (const it of intakeOrder(h.messages)) Stage.chat(it.role, it.text, undefined, it.msg ? { msg: it.msg } : null);
  resumeSession(part.session, h, { watch: false });
  // the demo part is a part on screen from the start: its records are read now, not when the work area opens
  await until(() => ws.sid === part.session);
  const asked = !!ws.viewArgs;   // a build asked for in the Viewer while the demo loaded is the one shown
  await (ws.loading || load());
  await until(() => ws.builds);
  const best = (part.study && part.study.best && part.study.best.build) || 14;
  if (!asked && !ws.viewAsked && !ws.viewArgs) await showBuild(best, { chip: false, bring: false });
  document.documentElement.dataset.wsDemo = "ready";
}

/* ---------------------------------------------------------------- start */

function start() {
  watch("sessionId", (sid) => { onSession(sid); });
  const wb = $("workbench");
  if (wb) {
    new MutationObserver(frameSoon).observe(wb, { childList: true });
    // a viewer's own `hidden` flips (another result took the stage): the panel follows the one on screen
    new MutationObserver((ms) => { if (ms.some((m) => m.target.classList && m.target.classList.contains("viewer")
                                                     && m.oldValue !== m.target.getAttribute("hidden"))) frameSoon(); })
      .observe(wb, { attributes: true, attributeFilter: ["hidden"], attributeOldValue: true, subtree: true });
  }
  // the work area opening or closing (#app.wb)
  const app = $("app");
  let wbOpen = !!(app && app.classList.contains("wb"));
  if (app) new MutationObserver(() => {
    const now = app.classList.contains("wb");
    if (now !== wbOpen) { wbOpen = now; if (wantLoad()) load(); else frameSoon(); }
  }).observe(app, { attributes: true, attributeFilter: ["class"] });
  frameStart();
  if (getState.sessionId()) onSession(getState.sessionId());
  if (mockOn()) bootDemo();
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
else start();

globalThis._wsdbg = { frameContext, showBuild, fullBuild, state: () => ws, askInChat, refresh };
