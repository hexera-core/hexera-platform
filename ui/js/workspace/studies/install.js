// Responsibility: Wire the study screens into the workspace: the "study" card kind, the swarm card per round, the end
//                 card, the study panel in the facts column and the Study window, all kept in step with `study` and
//                 `worker` pushes.
// Boundaries: everything it needs comes in `reg` (the registry, ui/js/workspace/registry.js) and `api`
//             (ui/js/api/workspace.js), so a test can hand it fakes. It places a swarm or end card at the end of the
//             chat when its event begins and never moves it; a card the history serves for a round (kind "study" with
//             a `round`) is drawn where the history puts it.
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
  const endCards = new Set();       // study id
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

  function chatHost() {
    if (typeof reg.chatHost === "function") { const h = reg.chatHost(); if (h) return h; }
    return document.getElementById("cc");
  }
  function appendToChat(cls) {
    const host = chatHost();
    if (!host) return null;
    const wrap = chatCardEl(cls);
    host.appendChild(wrap);
    return wrap;
  }
  /* a card of ours in the chat wears the frame's card box, as a pushed card does (stage.js _cardEl) */
  function chatCardEl(cls) {
    const wrap = document.createElement("div");
    wrap.className = `im assistant im-card ws-card ws-chatcard ${cls}`;
    wrap.dataset.kind = "study";
    return wrap;
  }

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

  /* ------------------------------------------------------------ the cards in the chat */
  function drawSwarm(study, n, where) {
    const key = `${study.id}:${n}`;
    if (swarmCards.has(key)) return swarmCards.get(key);
    const wrap = where || appendToChat("ws-swarm");
    if (!wrap) return null;
    const c = renderSwarmCard(wrap, study, n, deps());
    swarmCards.set(key, c);
    anchors.set(study.id, wrap);
    tick();
    return c;
  }

  function drawEnd(study, after) {
    if (endCards.has(study.id)) return;
    let wrap;
    if (after && after.isConnected) {
      wrap = chatCardEl("ws-end");
      after.after(wrap);
    } else wrap = appendToChat("ws-end");
    if (!wrap) return;
    endCards.add(study.id);
    renderEndCard(wrap, study, deps());
    anchors.set(study.id, wrap);
  }

  /** A study the page met first in the history: its rounds and end, not drawn yet, go after its last card. */
  function catchUp(study) {
    let at = anchors.get(study.id);
    if (!at || !at.isConnected) return;
    for (const r of (study.rounds || []).slice().sort((a, b) => a.n - b.n)) {
      if (swarmCards.has(`${study.id}:${r.n}`)) { at = swarmCards.get(`${study.id}:${r.n}`).el.parentElement; continue; }
      const wrap = chatCardEl("ws-swarm");
      at.after(wrap);
      drawSwarm(study, r.n, wrap);
      at = wrap;
    }
    if (study.status === "ended" || study.status === "stopped") drawEnd(study, at);
  }

  reg.registerCard("study", {
    render(el, card) {
      loadFields();
      if (card && Number.isInteger(card.round)) {
        // a round's card served by the history: the swarm card goes exactly here
        const id = card.ref;
        if (!store.get(id)) quietly(id, { id, name: "", rounds: [{ n: card.round, workers: [] }] });
        drawSwarm(store.get(id), card.round, el);
        getStudy(id).then((st) => {
          if (!st) return;
          quietly(id, st);
          const s = store.get(id), last = Math.max(...(s.rounds || []).map((r) => r.n));
          if (last === card.round && (s.status === "ended" || s.status === "stopped")) drawEnd(s, el);
        });
        return;
      }
      const id = card && card.ref;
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
    },
  });

  store.onChange((c) => {
    if (c.kind === "study" && catching.has(c.id)) {
      for (const sc of startCards.get(c.id) || []) sc.update(c.study);
      for (const r of c.study.rounds || []) {
        const sw = swarmCards.get(`${c.id}:${r.n}`);
        if (sw) sw.update(c.study);
      }
      return;
    }
    if (c.kind === "study") {
      for (const sc of startCards.get(c.id) || []) sc.update(c.study);
      for (const n of c.newRounds) drawSwarm(c.study, n);
      for (const r of c.study.rounds || []) {
        const sw = swarmCards.get(`${c.id}:${r.n}`);
        if (sw) sw.update(c.study);
      }
      if (c.ended && !c.first) drawEnd(c.study);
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
  if (reg.registerWindow) {
    reg.registerWindow({
      id: "study", label: "Study", icon: STUDY_ICON, order: 70,
      mount(el) { win = mountStudyWindow(el, { store, fields: () => fields, getStudy, getBuild, showBuild }); },
      show(args) {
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
