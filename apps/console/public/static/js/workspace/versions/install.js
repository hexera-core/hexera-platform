// Responsibility: Wire the version screens into the workspace: the Versions window (in the window bar, last). The
//                 version and family cards are the one live card and its record (chat/live_card.js).
// Boundaries: everything comes in `reg` (ui/js/workspace/registry.js) and `api` (ui/js/api/workspace.js), so a test
//             can hand it fakes.
import { mountVersionsWindow } from "./window.js";
import { fieldMap } from "../studies/words.js";

/* Hexera's own 16 px line icon: three stacked sheets, the newest on top */
export const VERSIONS_ICON = `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor"
  stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2.2 14 5 8 7.8 2 5z"/>
  <path d="M2 8l6 2.8L14 8"/><path d="M2 11l6 2.8L14 11"/></svg>`;

export function installVersions(reg, api, opts = {}) {
  let fields = new Map();
  let fieldsSid = null;
  let win = null;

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
  const openVersions = (id) => { try { reg.openWindow("versions", id ? { version: id } : {}); } catch {} };

  // what a turn changed (a version saved, a build tagged) is read once the turn has ended (no polling)
  const chat = reg.chat || {};
  if (typeof chat.onTurnState === "function") chat.onTurnState((state) => { if (state === "idle" && win) win.refresh(); });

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
