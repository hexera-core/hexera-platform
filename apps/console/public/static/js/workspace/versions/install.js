// Responsibility: Wire the version screens into the workspace: the "version" and "family" card kinds and the
//                 Versions window (in the window bar, last).
// Boundaries: everything comes in `reg` (ui/js/workspace/registry.js) and `api` (ui/js/api/workspace.js), so a test
//             can hand it fakes. Proceed goes through the shared wait (studies/waiting.js).
import { renderFamilyCard, renderVersionCard } from "./cards.js";
import { mountVersionsWindow } from "./window.js";
import { installWaiting } from "../studies/waiting.js";
import { fieldMap } from "../studies/words.js";

/* Hexera's own 16 px line icon: three stacked sheets, the newest on top */
export const VERSIONS_ICON = `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor"
  stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.2 14 5 8 7.8 2 5z"/>
  <path d="M2 8l6 2.8L14 8"/><path d="M2 11l6 2.8L14 11"/></svg>`;

export function installVersions(reg, api, opts = {}) {
  let fields = new Map();
  let fieldsSid = null;
  let win = null;
  const idleWaiters = new Set();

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
    if (got) fields = fieldMap(got);
  }
  const getVersion = async (id) => { const v = await call("getVersion", id); return v && v.id === id ? v : null; };
  const getStudy = async (id) => { const s = await call("getStudy", sid(), id); return s && s.id === id ? s : null; };
  const openVersions = (id) => { try { reg.openWindow("versions", id ? { version: id } : {}); } catch {} };
  const showStudy = (id) => { try { reg.openWindow("study", { study: id }); } catch {} };

  // a Proceed's result is read once the turn it started has finished (no polling)
  const chat = reg.chat || {};
  if (typeof chat.onTurnState === "function") {
    chat.onTurnState((state) => {
      if (state !== "idle") return;
      for (const fn of [...idleWaiters]) { idleWaiters.delete(fn); try { fn(); } catch (e) { console.warn(e); } }
      if (win) win.refresh();
    });
  }
  const onIdle = (fn) => {
    if (typeof chat.onTurnState === "function") idleWaiters.add(fn);
    else setTimeout(fn, 1500);
  };

  reg.registerCard("version", {
    render(el, card) { loadFields(); renderVersionCard(el, card, { getVersion, openVersions, onIdle }); },
  });

  const familyCards = new Map();
  reg.registerCard("family", {
    render(el, card) {
      const c = renderFamilyCard(el, card, { getStudy, showStudy });
      if (card && card.ref) familyCards.set(card.ref, c);
    },
  });
  // a family is a study of kind "family": its card follows the study pushes too
  reg.onPush("study", (msg) => {
    const s = msg && msg.study;
    const c = s && familyCards.get(s.id);
    if (c) c.update(s);
  });

  let shown = false;
  reg.registerWindow({
    id: "versions", label: "Versions", icon: VERSIONS_ICON, order: 60,
    mount(el) {
      shown = false;
      win = mountVersionsWindow(el, {
        api: { listVersions: (s) => call("listVersions", s), getVersion,
          versionDiff: (id, from) => call("versionDiff", id, from),
          versionBundle: (id) => call("versionBundle", id),
          deleteVersion: (id) => call("deleteVersion", id) },
        sid, fields: () => fields, download: opts.download || download,
      });
      // the frame's window button mounts without a show(); openWindow mounts and shows in the same task
      queueMicrotask(() => { if (win && !shown) { loadFields(); win.show({}); } });
    },
    show(args) { shown = true; loadFields(); if (win) win.show(args || {}); },
    unmount() { win = null; },
  });

  installWaiting(reg);
  return { openVersions };
}

/* the signed link opens as a download in place, never a new page */
function download(url) {
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
