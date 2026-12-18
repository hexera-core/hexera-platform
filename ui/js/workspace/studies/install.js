// Responsibility: Wire the study screens into the workspace: the "study" card kind, the swarm card per round, the end
//                 card, the study panel in the facts column and the Study window, all kept in step with `study` and
//                 `worker` pushes.
// Boundaries: everything it needs comes in `reg` (the registry, ui/js/workspace/registry.js) and `api`
//             (ui/js/api/workspace.js), so a test can hand it fakes. A round or end that begins now is pushed as a
//             card (registry.emitPush), so the frame puts it in time order; it never appends to the chat itself and
//             never moves a card. A card the history serves for a round (kind "study" with a `round`) is drawn where
//             the history puts it.
import { createStudyStore } from "./store.js";
import { renderStartCard, renderEndCard } from "./cards.js";
import { renderSwarmCard } from "./swarm.js";
import { mountPanel, mountStudyWindow } from "./panel.js";
import { installWaiting } from "./waiting.js";
import { fieldMap } from "./words.js";

export const STUDY_ICON = null;   // opened from a card's "Show the study", not from the window bar

export function installStudies(reg, api, opts = {}) {
  const store = opts.store || createStudyStore();
  const startCards = new Map();     // study id -> [{update}]
  const swarmCards = new Map();     // `${id}:${n}` -> {update, el}
  const endCards = new Map();       // study id -> its end card element
  const anchors = new Map();        // study id -> the last element of that study in the chat (reload order)
  let fields = new Map();
  let fieldsSid = null;
  let shownStudy = null;
  let timer = null;
  /* a record read for a card already in the chat is merged without drawing at the chat's end: catchUp places it */
  const catching = new Set();
  function quietly(id, st) {
    catching.add(id);
    try { store.applyStudy(st); } finally { catching.delete(id); }
  }


  const sid = () => {
    try { const p = reg.currentPart && reg.currentPart(); return p && p.sid; } catch { return null; }
  };
  const call = async (name, ...args) => {
    const fn = api && api[name];
    if (typeof fn !== "function") return null;
    try { return await fn(...args); } catch { return null; }
  };
  async function loadFields() {
    const s = sid();
    if (!s || s === fieldsSid) return;
    fieldsSid = s;
    const got = await (api.fields ? call("fields", s) : call("listFields", s));
    if (got) { fields = fieldMap(got); redrawAll(); }
  }
  // a record is used only when it is the study asked for (the mock layer serves one example for any id)
  const getStudy = async (id) => { const s = await call("getStudy", sid(), id); return s && s.id === id ? s : null; };
  const getBuild = (n) => call("getBuild", sid(), n);

  /* a card of ours placed after another one of ours (history catch-up), boxed as the frame boxes a card
     (stage.js _cardEl), drawn through registry.drawCard so its buttons go where a pushed card's go */
  function placeAfter(at, card) {
    // (the one-card rule: a replaced card redraws the earlier one in its place - registry.replacedCardEl)
    const was = typeof reg.replacedCardEl === "function" ? reg.replacedCardEl(card) : null;
    const el = document.createElement("div");
    el.className = "im assistant im-card";
    el.dataset.cardKind = "study";
    el.dataset.cardRef = String(card.ref);
    if (was) { el._wsRows = was._wsRows; was.replaceWith(el); } else at.after(el);
    if (typeof reg.drawCard === "function") reg.drawCard(el, card); else render(el, card);
    return el;
  }
  /* a card that begins now goes through the frame's own door for card pushes: the frame puts it at the chat's end,
     in time order, and hands the element back to render() */
  function placeLive(card) {
    if (typeof reg.emitPush === "function") reg.emitPush({ status: "card", card });
  }
  /* one card per study round, keyed on `${id}:${n}`: whichever comes first draws it - the lead's card (05 sends one as
     each round starts) or ours, pushed at once when a study push says a round began - and the second only updates it.
     Ours is pushed only for a study that already has a card in this chat; a study first met mid-way (another page,
     a reconnect) gets its round cards from the lead and the history. */
  const inChat = (id) => { const a = anchors.get(id); return !!(a && a.isConnected); };
  function roundNow(id, n) {
    if (!swarmCards.has(`${id}:${n}`) && inChat(id)) placeLive(roundCard(id, n));
  }
  const roundCard = (id, n) => ({ kind: "study", ref: id, round: n, title: `Study round ${n}`, local: true });
  const endCard = (id) => ({ kind: "study", ref: id, end: true, title: "Study ended", local: true });
  /* the same round or end drawn twice (the lead's card and ours, whichever came second) shows once */
  function hideTwin(el) { el.style.display = "none"; el.dataset.twin = "1"; }

  function showBuild(n) {
    if (!Number.isFinite(n)) return;
    try { reg.setContext && reg.setContext({ ...(reg.getContext ? reg.getContext() || {} : {}), build: n }); } catch {}
    try { reg.openWindow && reg.openWindow("viewer", { builds: [n] }); } catch {}
  }
  function showStudy(id) {
    shownStudy = id || null;
    try { reg.openWindow && reg.openWindow("study", { study: id }); } catch {}
  }
  const deps = () => ({ fields, showStudy, showBuild, getBuild });
  const ended = (s) => s && (s.status === "ended" || s.status === "stopped");

  /* ------------------------------------------------------------ the cards in the chat */
  function drawSwarm(el, id, n) {
    const key = `${id}:${n}`;
    const had = swarmCards.get(key);
    if (had && had.wrap !== el && had.wrap.isConnected) {
      // the same round again (the lead's card after ours, or ours after the lead's): the first one is updated in place
      hideTwin(el);
      if (store.get(id)) had.update(store.get(id));
      return null;
    }
    if (!store.get(id)) quietly(id, { id, name: "", rounds: [{ n, workers: [] }] });
    const c = renderSwarmCard(el, store.get(id), n, deps());
    c.wrap = el;
    swarmCards.set(key, c);
    anchors.set(id, el);
    tick();
    return c;
  }

  function drawEnd(el, id) {
    const had = endCards.get(id);
    const st = store.get(id);
    if ((had && had !== el && had.isConnected) || !st) { hideTwin(el); return; }
    endCards.set(id, el);
    renderEndCard(el, st, deps());
    anchors.set(id, el);
  }

  /** A study the page met first in the history: its rounds and end, not drawn yet, go after its last card. */
  function catchUp(study) {
    let at = anchors.get(study.id);
    if (!at || !at.isConnected) return;
    for (const r of (study.rounds || []).slice().sort((a, b) => a.n - b.n)) {
      const had = swarmCards.get(`${study.id}:${r.n}`);
      at = had && had.wrap.isConnected ? had.wrap : placeAfter(at, roundCard(study.id, r.n));
    }
    if (ended(study) && !endCards.has(study.id)) placeAfter(at, endCard(study.id));
  }

  function render(el, card) {
    loadFields();
    const id = card && card.ref;
    if (card && card.end) { drawEnd(el, id); return; }
    if (card && Number.isInteger(card.round)) {
      // a round's card: one we pushed as the round began, or the lead's, live or from the history
      if (!drawSwarm(el, id, card.round) || card.local) return;
      getStudy(id).then((st) => {
        if (!st) return;
        quietly(id, st);
        const s = store.get(id), last = Math.max(...(s.rounds || []).map((r) => r.n));
        if (last === card.round && ended(s) && !endCards.has(id) && el.isConnected) placeAfter(el, endCard(id));
      });
      return;
    }
    const c = renderStartCard(el, card, { ...deps(), study: store.get(id), defer: !!id });
    if (!startCards.has(id)) startCards.set(id, []);
    startCards.get(id).push(c);
    if (!anchors.has(id)) anchors.set(id, el);
    if (id) getStudy(id).then((st) => {
      if (!st) { c.update(store.get(id)); return; }
      quietly(id, st);
      c.update(store.get(id));
      catchUp(store.get(id));
    });
  }
  reg.registerCard("study", { render });

  store.onChange((c) => {
    if (c.kind === "study") {
      for (const sc of startCards.get(c.id) || []) sc.update(c.study);
      if (!catching.has(c.id)) {
        for (const n of c.newRounds) roundNow(c.id, n);
      }
      for (const r of c.study.rounds || []) {
        const sw = swarmCards.get(`${c.id}:${r.n}`);
        if (sw) sw.update(c.study);
      }
      if (!catching.has(c.id) && c.ended && !c.first && !endCards.has(c.id) && inChat(c.id)) placeLive(endCard(c.id));
    } else if (c.kind === "worker") {
      const sw = swarmCards.get(`${c.id}:${c.round}`);
      if (sw) sw.update(c.study);
    }
    tick();
  });

  reg.onPush("study", (msg) => { loadFields(); if (msg && msg.study) store.applyStudy(msg.study); });
  reg.onPush("worker", (msg) => { if (msg && msg.study_id) store.applyWorker(msg.study_id, msg.worker); });

  /* the minutes on working rows: one clock for every live card, stopped when nothing works */
  function tick() {
    const working = store.all().some((s) => (s.rounds || []).some((r) => (r.workers || []).some((w) => w.state === "working")));
    if (working && !timer) timer = setInterval(() => { for (const sw of swarmCards.values()) sw.update(); tick(); }, 30000);
    if (!working && timer) { clearInterval(timer); timer = null; }
  }
  function redrawAll() {
    for (const s of store.all()) {
      for (const sc of startCards.get(s.id) || []) sc.update(s);
      for (const r of s.rounds || []) { const sw = swarmCards.get(`${s.id}:${r.n}`); if (sw) sw.update(s); }
    }
  }

  /* ------------------------------------------------------------ the facts column and the window */
  const studyId = () => {
    let ctx = null;
    try { ctx = reg.getContext ? reg.getContext() : null; } catch {}
    return (ctx && ctx.study) || shownStudy || (store.running() && store.running().id) || null;
  };
  // the panel shows while a study is shown: one runs, the chip names one, or "Show the study" opened one; picking a
  // build (the chip "About #N") hands the column back to that build's facts
  if (typeof reg.onContext === "function") {
    reg.onContext((c) => { if (c && c.build !== undefined && c.build !== null && !c.study) shownStudy = null; });
  }
  if (reg.registerSidePanel) {
    reg.registerSidePanel("study", {
      when: (ctx) => !!((ctx && ctx.study) || studyId()),
      mount: (el) => mountPanel(el, { store, studyId, fields: () => fields, getStudy, showBuild }),
    });
  }

  let win = null;
  let shown = false;
  if (reg.registerWindow) {
    reg.registerWindow({
      id: "study", label: "Study", icon: STUDY_ICON, order: 70,
      mount(el) {
        shown = false;
        win = mountStudyWindow(el, { store, fields: () => fields, getStudy, getBuild, showBuild });
        // a mount with no show() in the same task (the frame's own window state) shows the study in view
        queueMicrotask(() => { if (win && !shown) { loadFields(); win.show(studyId()); } });
      },
      show(args) {
        shown = true;
        const id = (args && args.study) || studyId();
        shownStudy = id || shownStudy;
        loadFields();
        if (win) win.show(id);
      },
      unmount() { win = null; },
    });
  }

  installWaiting(reg);
  return { store, showStudy, showBuild };
}
