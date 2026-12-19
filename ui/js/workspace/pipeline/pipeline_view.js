// Responsibility: The Pipeline view: the shown build's steps as cards in the order a mesh is made (name, engine, the
//                 key settings with "N more", the checks, the outputs, and each card's time or "Reused"), joined by
//                 wires in one column read top to bottom, at every width, live and finished; a click on a
//                 box or a setting puts "About #N · <box> · <setting>" in the chat's chip; while a study runs, each box
//                 says how many of its builds are past it ("3 of 6 done"), from the study's pushes. While the shown
//                 build is being made on this page, its cards are the run box's own steps, followed as they happen,
//                 and the step at work is kept in view until the user scrolls for themselves.
// Boundaries: read-only - it shows facts and has no inputs; a change is typed in the chat. Data only through the
//             injected api; the run on the page only through the injected `run`; the chip only through setContext.
import { BOXES, BOX_WORKER_STEP, liveBoxes, placeBuild, studyCounts } from "./boxes.js";
import { heldChanges, repairChosen, repairFromRecord, repairFromRun } from "./repair_box.js";
import { fmtCount, fmtValue } from "../measures/ramp.js";

export const KEY_SETTINGS = 3;
const KEY_PROBLEMS = 4;
// what a step's state says beside its name when it is not simply done (the run box's own marks)
const STATE_WORDS = { bad: "Did not pass", back: "Sent back", warn: "With a warning", nomesh: "No mesh built", ended: "Stopped",
                      waiting: "Waiting for you" };
const FOLLOW_MS = 500;       // the run box's own beat
const VIEW_PAD = 24;         // the air kept around the step at work when it is brought into view
const HAND_MS = 400;         // a scroll this soon after the wheel, a finger or a key is the user's own
const SCROLL_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " ", "Tab"]);

function h(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c);
  return n;
}
const arr = (d, key) => (Array.isArray(d) ? d : d && Array.isArray(d[key]) ? d[key] : null);
async function call(fn, ...a) {
  if (typeof fn !== "function") return null;
  try { return (await fn(...a)) ?? null; } catch { return null; }
}

/** "3.4 M", "870 k", "4", "1.2", "0.10", "0.012": 07's shared number form (measures/ramp.js), so the pipeline writes a
 *  limit the way the viewer, Checks, the chat and the plots do. */
export function num(v) {
  if (typeof v !== "number" || !isFinite(v)) return v === null || v === undefined ? "" : String(v);
  return Math.abs(v) >= 1e4 ? fmtCount(v) : fmtValue(v);
}
/** "48 s", "2 min 10 s", "6 min 02 s", "1 h 4 min" */
export function stepTime(seconds) {
  const t = Math.round(Number(seconds) || 0);
  if (!(t > 0)) return "";
  if (t < 60) return `${t} s`;
  const hh = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  if (hh) return `${hh} h${m ? ` ${m} min` : ""}`;
  return `${m} min${s ? ` ${String(s).padStart(2, "0")} s` : ""}`;
}
const OP = { "<=": "\u2264", ">=": "\u2265", "<": "<", ">": ">", "==": "=" };
const ENGINE = { hexcore: "hex core", bodyfit: "hex core", gmsh: "tets", gmsh_fea: "tets", ftetwild: "tets",
                 netgen: "tets with layers", cfmesh: "hex-dominant", snappy: "hex-dominant",
                 snappyhexmesh: "hex-dominant", polydual: "poly", poly: "poly", shell: "shell" };
const STATUS_ROLE = { passed: "ok", notes: "warn", not_delivered: "bad", building: "busy", stopped: "idle" };
const STATUS_WORDS = { passed: "Passed", notes: "Passed with notes", not_delivered: "Not delivered",
                       building: "Building", stopped: "Stopped" };

function keyWords(key) {
  const t = String(key || "").replace(/_(mm|m|s|pct|deg)$/, "").replace(/_/g, " ").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
}
function fieldOf(fields, key) {
  return (fields || []).find((f) => f && f.key === key) || { key, label: keyWords(key), unit: "" };
}
/** A setting as [its words, its value with the unit]: ["base size", "4 mm"]. */
function settingParts(field, value) {
  const l = String(field.label || "");
  const label = /^[A-Z][a-z]/.test(l) ? l.charAt(0).toLowerCase() + l.slice(1) : l;
  const v = num(value);
  const unit = field.unit ? (field.unit === "%" ? " %" : ` ${field.unit}`) : "";
  return [label, `${v}${v && typeof value === "number" ? unit : ""}`.trim()];
}

export function createPipelineView(deps) {
  const { api = {}, setContext = () => {}, getContext = () => ({}), currentPart = () => ({}), run = null,
          compare = null } = deps || {};
  const fn = {
    build: api.getBuild, builds: api.listBuilds, fields: api.fields || api.listFields,
    outputs: api.buildOutputs || api.listOutputs, studies: api.listStudies, study: api.getStudy,
    job: api.job, review: api.review, surfaces: api.surfaces,
  };
  const S = { el: null, sid: null, n: null, build: null, fields: null, outputs: [], study: null, seq: 0,
              open: new Set(), state: "idle", timer: 0, hot: null, drawn: "", enterTimer: 0, wireRaf: 0, ro: null,
              job: null, held: null, parts: null, beat: 0, live: null, cards: new Map(), view3d: null,
              hand: 0, drag: false, own: false, glide: false };
  let head, sub, status, studyLine, flow, empty, both;

  /* ------------------------------------------------------------------ window hooks ---------------------------- */
  function mount(el, ctx) {
    S.el = el;
    el.classList.add("wpl");
    sub = h("span", { class: "wpl-sub" });
    status = h("span", { class: "wpl-status", hidden: true });
    head = h("div", { class: "wpl-head" }, h("h2", { class: "wpl-title" }, "Pipeline", sub), status);
    studyLine = h("p", { class: "wpl-study", hidden: true, "aria-live": "polite" });
    empty = h("div", { class: "wpl-empty", hidden: true });
    flow = h("div", { class: "wpl-flow", role: "list", "aria-label": "Steps of the build" });
    both = h("div", { class: "wpl-both", hidden: true });
    el.replaceChildren(head, studyLine, empty, flow, both);
    clearInterval(S.beat);
    if (run) S.beat = setInterval(follow, FOLLOW_MS);
    if (typeof ResizeObserver === "function") {
      // a wider or narrower window: the cards change height, and the wires follow them
      S.ro = new ResizeObserver(() => {
        if (!el.clientWidth) S.own = false;       // put away: opened again, it follows the run again
        if (flow.querySelector(":scope > .wpl-box")) wiresSoon();
      });
      S.ro.observe(flow);
      S.ro.observe(el);
    }
    watchHand(el);
    const sid = (ctx && ctx.sid) || (currentPart() || {}).sid;
    const n = (getContext() || {}).build ?? (currentPart() || {}).build;
    open(sid, Number.isInteger(n) ? n : null);
  }

  function show(args = {}, ctx) {
    const a = args || {};
    const sid = a.sid || (ctx && ctx.sid) || (currentPart() || {}).sid;
    const n0 = Array.isArray(a.builds) && a.builds.length ? Number(a.builds[0]) : Number(a.build);
    const n = Number.isInteger(n0) ? n0 : null;
    if (sid !== S.sid || (n !== null && n !== S.n)) open(sid, n);
  }

  function unmount() {
    clearTimeout(S.timer);
    clearTimeout(S.enterTimer);
    clearInterval(S.beat);
    closeBoth();
    cancelAnimationFrame(S.wireRaf);
    if (S.hands) S.hands.abort();
    if (S.ro) S.ro.disconnect();
    S.ro = null;
    S.el = null;
  }

  /** The chip changed: follow the build it names; mark the setting it names. */
  function onContext(ctx) {
    if (!S.el) return;
    const n = ctx && Number.isInteger(ctx.build) ? ctx.build : null;
    if (n !== null && n !== S.n) { open(S.sid, n); return; }
    markChosen();
  }

  function onStudy(study) {
    if (!study || !study.id) return;
    S.study = study;
    renderStudy();
  }

  function onWorker(msg) {
    const w = msg && msg.worker;
    if (!w) return;
    if (!S.study || (msg.study_id && S.study.id !== msg.study_id)) {
      S.study = { id: msg.study_id, name: "", status: "running", rounds: [{ n: 1, workers: [] }] };
    }
    const rounds = Array.isArray(S.study.rounds) && S.study.rounds.length ? S.study.rounds : [{ n: 1, workers: [] }];
    let placed = false;
    S.study = { ...S.study, rounds: rounds.map((r) => ({ ...r, workers: (r.workers || []).map((x) => {
      if (x && x.build === w.build) { placed = true; return { ...x, ...w }; }
      return x;
    }) })) };
    if (!placed) {
      const last = S.study.rounds[S.study.rounds.length - 1];
      last.workers = [...(last.workers || []), w];
    }
    renderStudy();
    if ((w.state === "done" || w.state === "failed") && w.build === S.n) refreshSoon();
  }

  function refreshSoon(ms = 800) {
    clearTimeout(S.timer);
    S.timer = setTimeout(() => open(S.sid, S.n, { quiet: true }), ms);
  }

  /* ------------------------------------------------------------------ data ------------------------------------ */
  async function open(sid, n, { quiet = false } = {}) {
    if (!S.el) return;
    const my = ++S.seq;
    if (sid !== S.sid) { S.study = null; S.fields = null; S.open.clear(); }
    S.sid = sid || null;
    if (!quiet) closeBoth();
    if (!S.sid) { S.n = null; S.build = null; setEmpty("Open a part to see how its builds are made."); return; }
    if (!quiet) loading(n);
    const needFields = !S.fields;
    const [fd, list, studies] = await Promise.all([
      needFields ? call(fn.fields, S.sid) : null,
      n === null ? call(fn.builds, S.sid) : null,
      S.study ? null : call(fn.studies, S.sid),
    ]);
    if (my !== S.seq || !S.el) return;
    if (needFields) S.fields = arr(fd, "fields") || null;
    if (!S.study) {
      const running = (arr(studies, "studies") || []).find((s) => s && s.status === "running");
      if (running) {
        const full = running.rounds ? running : await call(fn.study, S.sid, running.id);
        if (my !== S.seq || !S.el) return;
        S.study = full || running;
      }
    }
    if (n === null) {
      const builds = arr(list, "builds");
      if (builds === null && !S.study) { error("The builds of this part could not be read just now."); return; }
      const nums = (builds || []).map((b) => b && b.number).filter(Number.isInteger);
      n = nums.length ? Math.max(...nums) : null;
    }
    if (n === null) {
      S.n = null;
      S.build = null;
      if (S.study) { render(); return; }
      setEmpty("No build yet. Its steps show here once Opus starts the first one.");
      return;
    }
    const b = await call(fn.build, S.sid, n);
    if (my !== S.seq || !S.el) return;
    if (!b) { S.n = n; error(`Build #${n} could not be read just now.`); return; }
    if (n !== S.n) { S.open.clear(); S.own = false; }
    S.n = n;
    S.build = b;
    const jid = b.job_id || null;
    if (!S.job || S.job.id !== jid) { S.job = { id: jid, repair: null, file: "", known: false }; S.held = null; S.parts = null; }
    // a build being made shows what the run box has at once; its job's record follows
    if (liveRun()) render();
    const [outs, job] = await Promise.all([
      b.status === "passed" || b.status === "notes" ? call(fn.outputs, S.sid, n) : null,
      jid ? call(fn.job, jid) : null]);
    if (my !== S.seq || !S.el) return;
    S.outputs = arr(outs, "outputs") || [];
    if (job) S.job = { id: jid, repair: job.repair || null, file: job.file || "", known: true };
    render();
    readParts();
  }

  /* ------------------------------------------------------------------ the run on the page ---------------------- */
  /** The run box's steps, when the run on the page is the shown build's and the build has no finished record of its own:
   *  the same rows, words and times the run box shows. */
  function liveRun() {
    if (!run || !S.build || !S.build.job_id) return null;
    const r = run();
    if (!r || !r.run || r.job !== S.build.job_id) return null;
    return S.build.status === "building" || !(S.build.steps || []).length ? r.run : null;
  }

  function liveBoxesNow(r) {
    const chosen = repairChosen(S.job && S.job.repair), step = r.repair;
    // the repair's box: there when the user chose it, or when it is already at work; never for a check that did nothing
    const there = step && (step.worked || (chosen !== false && !step.skipped && (chosen || step.facts.length > 0)));
    const rec = r.ended ? repairFromRecord(S.job && S.job.repair) : null;
    const box = rec ? { ...rec, time: step ? step.time : "" }
      : there ? repairFromRun(step, { waiting: r.waiting, held: S.held }) : null;
    return liveBoxes(r, { repair: box, file: (S.job && S.job.file) || "" });
  }

  /** Every half second, as the run box itself: the steps as they are now. Only a card that says something new is drawn
   *  again; a running step's time and its one line change in place. */
  function follow() {
    if (!S.el || S.state === "loading" || S.el.closest("[hidden]")) return;
    const r = run() || {};
    if (!S.build) {
      // the part's first build has just started: it has a number a moment after its run
      if (r.job && r.run && !r.run.ended && S.sid && S.state === "empty") refreshSoonOnce(1500);
      return;
    }
    const live = liveRun();
    if (!live) { S.live = null; return; }
    const was = S.live || {};
    S.live = { waiting: live.waiting, ended: live.ended, repair: live.repair && live.repair.state };
    if (live.waiting && !was.waiting) readHeld();
    // the run is over: its record follows within moments, and takes over
    if (live.ended && S.build.status === "building") refreshSoonOnce(2000);
    setHead();
    const boxes = liveBoxesNow(live), ids = boxes.map((b) => b.id).join();
    const drawn = [...flow.querySelectorAll(":scope > .wpl-box")].map((c) => c.dataset.box).join();
    if (ids !== drawn) { render({ enter: false }); return; }
    let moved = false;
    boxes.forEach((b, i) => {
      const at = S.cards.get(b.id);
      if (!at || at.sig !== sigOf(b)) {
        const card = boxEl(b, i);
        (at ? at.el : flow.querySelector(`[data-box="${CSS.escape(b.id)}"]`)).replaceWith(card);
        moved = true;
      } else setNow(at.el, b);
    });
    if (moved) { markChosen(); wiresSoon(); }
    keepInView();
  }

  /** The user's own scrolling: a scroll that comes with their wheel, finger, key or a drag of the bar. One made by this
   *  view, or by a card changing its size, is not. */
  function watchHand(el) {
    if (S.hands) S.hands.abort();
    S.hands = new AbortController();
    const on = (t, f) => el.addEventListener(t, f, { passive: true, signal: S.hands.signal });
    // the user's hand also stops a glide of this view's that is still under way: Chrome lets one run on over a wheel
    const hand = () => {
      S.hand = performance.now();
      if (S.glide) { S.glide = false; el.scrollTo({ top: el.scrollTop, behavior: "instant" }); }
    };
    S.own = S.drag = S.glide = false;
    S.hand = -HAND_MS;
    on("wheel", hand);
    on("touchmove", hand);
    on("keydown", (e) => { if (SCROLL_KEYS.has(e.key)) hand(); });
    // the scroll bar, or the middle button's free scroll
    on("pointerdown", (e) => { S.drag = e.button === 1 || (e.target === el && e.offsetX >= el.clientWidth); });
    for (const t of ["pointerup", "pointercancel"]) {
      globalThis.addEventListener(t, () => { if (S.drag) { S.drag = false; hand(); } }, { signal: S.hands.signal });
    }
    on("scroll", () => { if (S.drag || performance.now() - S.hand < HAND_MS) S.own = true; });
    on("scrollend", () => { S.glide = false; });
  }

  /** While the build is being made, the step at work (or the one that waits for the user) stays in view: the window
   *  glides by just enough to show it, and not at all once the user has scrolled it or opened a list in it. */
  function keepInView() {
    const el = S.el;
    if (!el || S.own || S.drag || flow.hidden || flow.classList.contains("is-enter")) return;
    const card = flow.querySelector(':scope > [data-state="active"]') || flow.querySelector(':scope > [data-state="waiting"]');
    if (!card) return;
    const H = el.clientHeight, at = el.scrollTop, r = card.getBoundingClientRect();
    const top = r.top - el.getBoundingClientRect().top - el.clientTop + at - VIEW_PAD, end = top + r.height + 2 * VIEW_PAD;
    // a card taller than the window shows its end, where its running line is
    const want = end - top > H || end > at + H ? end - H : top < at ? top : at;
    const to = Math.round(Math.max(0, Math.min(want, el.scrollHeight - H)));
    if (Math.abs(to - at) < 2) return;
    S.glide = !reduced();
    el.scrollTo({ top: to, behavior: S.glide ? "smooth" : "instant" });
  }

  function refreshSoonOnce(ms) {
    if (S.soon) return;
    S.soon = true;
    setTimeout(() => { S.soon = false; if (S.el) open(S.sid, S.n, { quiet: true }); }, ms);
  }

  /** What an open review holds back, read once when the run stops for it. */
  async function readHeld() {
    const id = S.job && S.job.id;
    const held = heldChanges(await call(fn.review, id));
    if (S.el && S.job && S.job.id === id) S.held = held;
  }

  /** The part before and after its repair, when the build kept them: read once, and only for a repair that changed it. */
  async function readParts() {
    const id = S.job && S.job.id, rec = repairFromRecord(S.job && S.job.repair);
    if (!id || !compare || !rec || !rec.changed || S.parts) return;
    S.parts = { id, data: null };
    const d = await call(fn.surfaces, id);
    const has = (p) => !!(p && (p.patches || []).length);
    if (!S.el || !S.parts || S.parts.id !== id || !d || !has(d.original) || !has(d.repaired)) return;
    S.parts.data = d;
    if (S.state === "ready") render({ enter: false });
  }

  async function openBoth() {
    if (!S.parts || !S.parts.data) return;
    const host = h("div", { class: "wpl-both-view v-canvas" });
    const back = h("button", { type: "button", class: "wpl-retry", onclick: () => { closeBoth(); wiresSoon(); } }, "Back to the steps");
    both.replaceChildren(h("div", { class: "wpl-both-bar" }, h("p", {}, "Your part before and after the repair"), back), host);
    both.hidden = false;
    flow.hidden = true;
    back.focus();
    const my = S.view3d = {};
    let ctl = null;
    try { ctl = await compare(host, S.job.id, S.job.repair, S.parts.data); } catch { ctl = null; }
    if (S.view3d !== my) { if (ctl) ctl.stop(); return; }
    if (!ctl) host.replaceChildren(h("p", { class: "wpl-none" }, "The before and after view could not be drawn."));
    S.view3d = ctl || {};
  }

  function closeBoth() {
    if (S.view3d && S.view3d.stop) S.view3d.stop();
    S.view3d = null;
    if (both) { both.replaceChildren(); both.hidden = true; }
    if (flow) flow.hidden = false;
  }

  /* ------------------------------------------------------------------ drawing --------------------------------- */
  // The flow is always one column read from the top down, at every width, live and finished: a row at some widths and
  // a column at others confused Areen (18 Dec). Straight wires join each step to the one under it; a soft pulse runs
  // along them from the first step to the last; a step a study's builds are in breathes. No motion at all under
  // prefers-reduced-motion.
  const TRAVEL = 0.7, REST = 2.6;
  const SEC_WORDS = { settings: "Settings", checks: "Checks", outputs: "Outputs" };
  const NS = "http://www.w3.org/2000/svg";
  const reduced = () => !!(globalThis.matchMedia && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches);
  function sv(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) n.setAttribute(k, String(v));
    if (parent) parent.append(n);
    return n;
  }

  function setHead() {
    sub.textContent = S.n !== null && S.n !== undefined ? ` \u00b7 Build #${S.n}` : S.study ? " \u00b7 Study" : "";
    const st = S.build && S.build.status;
    status.hidden = !st;
    if (st) {
      const held = st === "building" && S.live && S.live.waiting;
      status.textContent = held ? "Waiting for your review" : S.build.status_words || STATUS_WORDS[st] || "";
      status.dataset.role = held ? "warn" : STATUS_ROLE[st] || "idle";
    }
  }

  function clearFlow() {
    flow.replaceChildren();
    flow.classList.remove("is-loading", "is-enter");
  }

  function setEmpty(words) {
    S.state = "empty";
    setHead();
    clearFlow();
    empty.replaceChildren(h("p", {}, words));
    empty.hidden = false;
    renderStudy();
  }

  function error(words) {
    S.state = "error";
    setHead();
    clearFlow();
    empty.replaceChildren(h("p", {}, words),
      h("button", { type: "button", class: "wpl-retry", onclick: () => open(S.sid, S.n) }, "Try again"));
    empty.hidden = false;
  }

  function loading(n) {
    S.state = "loading";
    sub.textContent = Number.isInteger(n) ? ` \u00b7 Build #${n}` : sub.textContent;
    empty.hidden = true;
    const ghosts = [];
    for (let i = 0; i < 5; i++) ghosts.push(h("div", { class: "wpl-box wpl-ghost", "aria-hidden": "true", style: `--i:${i}` }));
    place(ghosts, { enter: false });
    flow.classList.add("is-loading");
  }

  /** Words as a label on the left and a value on the right; the text reads as one phrase ("base size 4 mm"). */
  function kv(k, v) {
    return v ? [h("span", { class: "wpl-k" }, `${k} `), h("span", { class: "wpl-v" }, v)] : [h("span", { class: "wpl-k" }, k)];
  }

  function chip(kids, title, ctx, cls) {
    const b = h("button", { type: "button", class: cls, title, "aria-pressed": "false",
                            "data-step": ctx.step, "data-input": ctx.input || "" }, kids);
    b.addEventListener("click", () => {
      setContext(ctx.input ? { build: S.n, step: ctx.step, input: ctx.input } : { build: S.n, step: ctx.step });
      markChosen({ build: S.n, step: ctx.step, input: ctx.input || null });
    });
    return b;
  }

  /** What a card says, its running time and line aside: a card is drawn again only when this changes. */
  function sigOf(b) { return JSON.stringify({ ...b, time: 0, doing: 0, pct: 0, moving: 0, open: S.open.has(b.id) }); }

  /** A running step's time and its one line, in place. */
  function setNow(card, b) {
    const t = card.querySelector(".wpl-time"), now = card.querySelector(".wpl-now");
    if (t && b.live) { t.textContent = b.time; t.hidden = !b.time; }
    if (!now) return;
    const on = b.state === "active" || !!b.doing;
    now.hidden = !on;
    now.querySelector("p").textContent = b.doing || "Working";
    now.classList.toggle("is-moving", b.moving || b.pct === null || b.pct === undefined);
    now.querySelector("i").style.width = b.moving || !Number.isFinite(b.pct) ? "" : `${b.pct}%`;
  }

  /** The lines of a repair or of a running step: counts, what each problem came to, the build's own steps, plain facts. */
  function plainSecs(box) {
    const out = [], isOpen = S.open.has(box.id);
    const row = (x) => h("li", { class: `wpl-row${x.tone ? ` is-${x.tone}` : ""}` }, h("span", { class: "wpl-k" }, x.k), " ",
      h("span", { class: "wpl-v" }, x.v));
    if ((box.facts || []).length) out.push(h("div", { class: "wpl-sec", "data-sec": "facts" },
      h("ul", { class: "wpl-lines" }, box.facts.map((t) => h("li", { class: "wpl-fact" }, t)))));
    if ((box.sub || []).length) out.push(h("div", { class: "wpl-sec", "data-sec": "steps" }, h("ul", { class: "wpl-lines" },
      box.sub.map((s) => h("li", { class: `wpl-row is-${s.state}` }, h("span", { class: "wpl-k" }, s.name), " ",
        h("span", { class: "wpl-v" }, s.state === "active" ? "now" : s.state === "bad" ? "stopped" : s.time))))));
    if ((box.kv || []).length) out.push(h("div", { class: "wpl-sec", "data-sec": "counts" },
      h("ul", { class: "wpl-lines" }, box.kv.map(row))));
    const probs = box.problems || [];
    if (probs.length) {
      // while it runs the newest are the ones to see; afterwards the list reads from the first
      const some = isOpen ? probs : box.live ? probs.slice(-KEY_PROBLEMS) : probs.slice(0, KEY_PROBLEMS);
      out.push(h("div", { class: "wpl-sec", "data-sec": "problems" }, h("p", { class: "wpl-sec-t" }, "Problems"),
        h("ul", { class: "wpl-lines" }, some.map((p) => h("li", { class: `wpl-prob${p.tone ? ` is-${p.tone}` : ""}` },
          h("span", { class: "wpl-k" }, p.text), " ", h("span", { class: "wpl-v" }, p.v),
          p.sub ? h("span", { class: "wpl-why" }, p.sub) : null)))));
      if (probs.length > KEY_PROBLEMS) out.push(moreBtn(box, probs.length - KEY_PROBLEMS, isOpen));
    }
    if (box.id === "repair" && S.parts && S.parts.data && !box.live) {
      out.push(h("button", { type: "button", class: "wpl-retry wpl-compare", onclick: openBoth }, "See before and after"));
    }
    return out;
  }

  function moreBtn(box, n, isOpen) {
    return h("button", { type: "button", class: "wpl-more", "aria-expanded": isOpen ? "true" : "false", onclick: () => {
      if (S.open.has(box.id)) S.open.delete(box.id); else S.open.add(box.id);
      S.own = true;        // they are reading the list
      render({ enter: false });
    } }, isOpen ? "Fewer" : `${n} more`);
  }

  function boxEl(box, i) {
    const failed = box.checks.some((c) => c && c.result === "failed") || box.state === "bad";
    const engine = box.file ? box.file : box.engine ? (ENGINE[String(box.engine).toLowerCase()] || keyWords(box.engine).toLowerCase()) : "";
    const time = box.reused ? "Reused" : box.time || stepTime(box.seconds);
    const tip = box.steps.map((s) => `${s.name}: ${s.reused ? "reused" : stepTime(s.seconds) || "no time recorded"}`)
      .join("\n");
    const head = h("div", { class: "wpl-card-head" },
      h("div", { class: "wpl-titles" }, chip(box.name, box.name, { step: box.name }, "wpl-name"),
        engine ? h("p", { class: "wpl-engine", title: box.file || null }, engine) : null,
        // a repair's own counts say what was left; its one word beside the name is that it waits
        STATE_WORDS[box.state] && (box.id !== "repair" || box.state === "waiting") ? h("p", { class: `wpl-state is-${box.state}` }, STATE_WORDS[box.state]) : null),
      h("span", { class: `wpl-time${box.reused ? " is-reused" : ""}`, title: tip || null, hidden: !time }, time));

    const lines = [
      ...box.settings.map((s) => {
        const [k, v] = settingParts(fieldOf(S.fields, s.key), s.value);
        return { sec: "settings", el: h("li", {}, chip(kv(k, v), v ? `${k} ${v}` : k, { step: box.name, input: s.key }, "wpl-set")) };
      }),
      ...box.checks.map((c) => {
        const lim = c.op && c.limit !== undefined && c.limit !== null ? `${OP[c.op] || c.op} ${num(c.limit)}` : "";
        const word = c.result === "failed" ? "failed" : c.result === "not_measured" ? "not measured" : "";
        return { sec: "checks", el: h("li", { class: `wpl-check is-${c.result || "passed"}` },
          chip(kv(c.name, lim), lim ? `${c.name} ${lim}` : c.name, { step: box.name, input: c.field || null }, "wpl-set"),
          word ? h("span", { class: "wpl-word" }, word) : null) };
      }),
      ...box.outputs.map((o) => ({ sec: "outputs", el: h("li", { class: "wpl-out", title: o.label }, o.label) })),
    ];
    const isOpen = S.open.has(box.id);
    const shown = isOpen ? lines : lines.slice(0, KEY_SETTINGS);
    const secs = ["settings", "checks", "outputs"].map((sec) => {
      const items = shown.filter((l) => l.sec === sec).map((l) => l.el);
      return items.length ? h("div", { class: "wpl-sec", "data-sec": sec },
        h("p", { class: "wpl-sec-t" }, SEC_WORDS[sec]), h("ul", { class: "wpl-lines" }, items)) : null;
    });
    let more = null;
    if (lines.length > KEY_SETTINGS) {
      more = moreBtn(box, lines.length - KEY_SETTINGS, isOpen);
    }
    const foot = h("div", { class: "wpl-foot", hidden: true },
      h("p", { class: "wpl-count", hidden: true, "data-box": box.id }),
      h("div", { class: "wpl-meter", "aria-hidden": "true" }, h("i", {})));
    // a house box this build has no step for says so, rather than standing empty
    const own = box.live || box.id === "repair" ? plainSecs(box) : [];
    const say = box.note || (!lines.length && !own.length && !box.steps.length && !box.waiting && !box.live && !box.time
      && box.id !== "repair" ? "No step of its own in this build." : "");
    const none = say ? h("p", { class: "wpl-none" }, say) : null;
    const now = box.live ? h("div", { class: "wpl-now", hidden: true }, h("div", { class: "wpl-meter", "aria-hidden": "true" },
      h("i", {})), h("p", { role: "status" })) : null;
    const card = h("section", { class: `wpl-box${failed ? " has-failed" : ""}${lines.length || own.length ? "" : " is-bare"}`
                                  + `${box.state === "active" ? " is-active" : box.state === "todo" ? " is-todo" : ""}`,
                                role: "listitem", "data-box": box.id, "data-state": box.state || null, "data-live": box.live ? "1" : null,
                                "aria-current": box.state === "active" ? "step" : null, "aria-label": box.name, style: `--i:${i}` },
      head, none, own, secs, more, now, foot);
    if (box.live) setNow(card, box);
    S.cards.set(box.id, { el: card, sig: sigOf(box) });
    card.addEventListener("pointerenter", () => { S.hot = i; lightWires(); });
    card.addEventListener("pointerleave", () => { if (S.hot === i) S.hot = null; lightWires(); });
    return card;
  }

  /** Put the cards in the flow, one under the other, with their wires. */
  function place(cards, { enter }) {
    const svg = sv("svg", { class: "wpl-wires", "aria-hidden": "true", focusable: "false" });
    flow.replaceChildren(svg, ...cards);
    flow.classList.remove("is-loading");
    clearTimeout(S.enterTimer);
    flow.classList.toggle("is-enter", !!enter && !reduced());
    // the cards arrive moving: once they stand still the wires are measured again, and the pulse starts
    if (enter) S.enterTimer = setTimeout(() => { if (S.el) { flow.classList.remove("is-enter"); wiresSoon(); } }, 260 + cards.length * 60);
    flow.style.setProperty("--n", String(Math.max(1, cards.length)));
    wiresSoon();
  }

  function wiresSoon() {
    cancelAnimationFrame(S.wireRaf);
    S.wireRaf = requestAnimationFrame(drawWires);
  }

  function drawWires() {
    if (!S.el || !flow) return;
    const svg = flow.querySelector(":scope > .wpl-wires");
    if (!svg) return;
    svg.replaceChildren();
    const cards = [...flow.querySelectorAll(":scope > .wpl-box")];
    // measured with the wires out of the way, so a narrower window never keeps the old, wider drawing
    svg.setAttribute("width", 0);
    svg.setAttribute("height", 0);
    const W = flow.scrollWidth, H = flow.scrollHeight;
    svg.setAttribute("width", W);
    svg.setAttribute("height", H);
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    if (cards.length < 2) return;
    const base = flow.getBoundingClientRect();
    const R = (el) => {
      const r = el.getBoundingClientRect();
      return { l: r.left - base.left + flow.scrollLeft, t: r.top - base.top + flow.scrollTop, w: r.width, h: r.height };
    };
    const ghost = flow.classList.contains("is-loading");
    const motion = !reduced() && !ghost && !flow.classList.contains("is-enter");
    // a build being made: the pulse runs into the step at work, the wires behind it are lit and the ones ahead wait
    const running = cards.some((c) => c.dataset.state === "active"), made = cards.some((c) => c.dataset.state);
    const onMade = made && !!liveRun();
    const cycle = (cards.length - 1) * TRAVEL + REST;
    const f = (v) => Math.round(v * 10) / 10;
    cards.forEach((c, i) => {
      if (!i) return;
      const a = cards[i - 1], ra = R(a), rb = R(c);
      // straight down: out of the bottom of one step, into the top of the next
      const p1 = [ra.l + ra.w / 2, ra.t + ra.h], p2 = [rb.l + rb.w / 2, rb.t];
      const d = `M${f(p1[0])},${f(p1[1])} L${f(p2[0])},${f(p2[1])}`;
      const into = c.dataset.state;
      const g = sv("g", { class: `wpl-wire${onMade && into === "todo" ? " is-ahead" : ""}`, "data-from": i - 1, "data-to": i }, svg);
      sv("path", { class: "wpl-wire-line", d, pathLength: 1, style: `--i:${i}` }, g);
      sv("circle", { class: `wpl-port is-out${a.classList.contains("has-failed") ? " is-failed" : ""}`,
                     cx: f(p1[0]), cy: f(p1[1]), r: 3.5 }, g);
      sv("circle", { class: "wpl-port is-in", cx: f(p2[0]), cy: f(p2[1]), r: 3.5 }, g);
      if (motion && (!onMade || (running && into === "active"))) {
        const one = TRAVEL + 0.5, span = onMade ? one : cycle;
        const t = TRAVEL / span, begin = `${(onMade ? 0 : (i - 1) * TRAVEL).toFixed(2)}s`, dur = `${span.toFixed(2)}s`;
        const dot = sv("circle", { class: "wpl-pulse", r: 2.6, opacity: 0 }, g);
        sv("animateMotion", { path: d, dur, begin, repeatCount: "indefinite", calcMode: "linear",
                              keyPoints: "0;1;1", keyTimes: `0;${t.toFixed(4)};1` }, dot);
        sv("animate", { attributeName: "opacity", dur, begin, repeatCount: "indefinite", values: "0;1;1;0;0",
                        keyTimes: `0;${(t * 0.15).toFixed(4)};${(t * 0.8).toFixed(4)};${t.toFixed(4)};1` }, dot);
      }
    });
    if (motion && typeof svg.setCurrentTime === "function") svg.setCurrentTime(0);
    lightWires();
  }

  /** The wires of the step under the pointer, and of the chosen step, light up. */
  function lightWires() {
    if (!flow) return;
    const cards = [...flow.querySelectorAll(":scope > .wpl-box")];
    const on = new Set();
    if (Number.isInteger(S.hot)) on.add(S.hot);
    cards.forEach((c, i) => { if (c.classList.contains("is-chosen")) on.add(i); });
    flow.querySelectorAll(".wpl-wire").forEach((g) => {
      g.classList.toggle("is-lit", on.has(Number(g.dataset.from)) || on.has(Number(g.dataset.to)));
    });
  }

  function render({ enter } = {}) {
    if (!S.el) return;
    S.state = "ready";
    setHead();
    const live = liveRun();
    const rec = live ? null : repairFromRecord(S.job && S.job.repair);
    // the run box's own time for the repair, while that run is the one on the page
    const here = rec && run ? run() : null;
    if (here && here.run && here.job === S.job.id && here.run.repair && here.run.repair.time) rec.time = here.run.repair.time;
    S.cards.clear();
    let boxes = live ? (live.started || (live.repair && live.repair.doing) || live.steps.some((s) => s.doing) ? liveBoxesNow(live) : [])
      : S.build ? placeBuild(S.build, { fields: S.fields || [], outputs: S.outputs, repair: rec }) : [];
    if (!boxes.length && S.study) {
      // a study with no build shown yet: the steps every build goes through, with their counts only
      boxes = BOXES.map((b) => ({ ...b, steps: [], settings: [], checks: [], outputs: [], seconds: 0, reused: false,
                                  waiting: true }));
    }
    if (!boxes.length) {
      const made = S.build && S.build.status === "building", attached = made && run && (run() || {}).job === S.build.job_id;
      empty.replaceChildren(h("p", {}, made && !attached && run ? `Build #${S.n} is being made. Its steps show here once it ends.`
        : `Build #${S.n} has no steps recorded yet.`));
      empty.hidden = false;
      clearFlow();
      renderStudy();
      return;
    }
    empty.hidden = true;
    const fresh = enter !== undefined ? enter : S.drawn !== `${S.sid}#${S.n}`;
    S.drawn = `${S.sid}#${S.n}`;
    place(boxes.map((b, i) => boxEl(b, i)), { enter: fresh });
    markChosen();
    renderStudy();
  }

  function markChosen(c) {
    if (!flow) return;
    const ctx = c || getContext() || {};
    flow.querySelectorAll("button[data-step]").forEach((b) => {
      const on = ctx.build === S.n && ctx.step === b.dataset.step
        && (ctx.input || "") === (b.dataset.input || "");
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    flow.querySelectorAll(":scope > .wpl-box").forEach((card) => {
      card.classList.toggle("is-chosen", !!card.querySelector('button[aria-pressed="true"]'));
    });
    lightWires();
  }

  /** The box a study's working builds are in now: the last box whose worker step they have reached. */
  function busyBoxes(st) {
    const ids = new Set();
    const order = Object.entries(BOX_WORKER_STEP).sort((x, y) => x[1] - y[1]);
    for (const r of (st && Array.isArray(st.rounds) ? st.rounds : [])) {
      for (const w of (r && r.workers) || []) {
        if (!w || w.state !== "working") continue;
        const k = Number(w.step);
        let at = null;
        for (const [id, step] of order) if (k >= step) at = id;
        if (at) ids.add(at);
      }
    }
    return ids;
  }

  function renderStudy() {
    if (!S.el) return;
    const st = S.study;
    const live = st && (st.status === "running" || st.status === "waiting_proceed" || !st.status);
    const counts = live ? studyCounts(st) : null;
    const cards = flow ? [...flow.querySelectorAll(":scope > .wpl-box")] : [];
    if (!counts || !counts.of) {
      studyLine.hidden = true;
      cards.forEach((card) => {
        card.classList.remove("is-busy");
        const foot = card.querySelector(".wpl-foot");
        if (foot) foot.hidden = true;
        const p = card.querySelector(".wpl-count");
        if (p) p.hidden = true;
      });
      return;
    }
    const name = st.name ? ` \u00b7 ${st.name}` : "";
    studyLine.textContent = `Study${name} \u00b7 ${counts.done} of ${counts.of} done`
      + (counts.failed ? ` \u00b7 ${counts.failed} failed` : "");
    studyLine.hidden = false;
    const busy = busyBoxes(st);
    cards.forEach((card) => {
      const p = card.querySelector(".wpl-count"), foot = card.querySelector(".wpl-foot");
      if (!p || !foot) return;
      // a build being made here shows its own run; the study's line above the steps says the rest
      if (card.dataset.live) { p.hidden = true; foot.hidden = true; return; }
      const id = p.dataset.box;
      card.classList.toggle("is-busy", busy.has(id));
      if (!(id in counts.perBox)) { p.hidden = true; foot.hidden = true; return; }
      let t = `${counts.perBox[id]} of ${counts.of} done`;
      if (id === "quality" && counts.judged) t += ` \u00b7 checks pass on ${counts.pass} of ${counts.judged}`;
      p.textContent = t;
      p.hidden = false;
      foot.hidden = false;
      const bar = foot.querySelector(".wpl-meter i");
      if (bar) bar.style.width = `${Math.round((100 * counts.perBox[id]) / counts.of)}%`;
    });
  }

  return {
    mount, show, unmount, onContext, onStudy, onWorker, refreshSoon, follow,
    get state() { return { sid: S.sid, build: S.n, status: S.state, study: S.study }; },
  };
}
