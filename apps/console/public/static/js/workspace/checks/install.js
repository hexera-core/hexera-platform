// Responsibility: Plug the Checks window into the workspace, and never show it before its stylesheet is in.
// Boundaries: through the registry and the workspace API it is handed; index.js hands it the real ones.

import { checksWindow } from "./window.js";

const SHEET = "/static/css/ws_checks.css";
const CAP_MS = 3000;   // a sheet that never comes must not leave the window blank

/** Resolves once the stylesheet `link` is usable (already loaded, loaded, or failed), or after CAP_MS. */
function sheetReady(link) {
  if (!link) {
    const abs = new URL(SHEET, document.baseURI).href;
    link = [...document.querySelectorAll("link[rel=stylesheet]")].find((l) => l.href === abs) || null;
  }
  if (!link) return Promise.resolve();
  const loaded = () => { try { return !!(link.sheet && link.sheet.cssRules); } catch (e) { return !!link.sheet; } };
  if (loaded()) return Promise.resolve();
  return new Promise((done) => {
    const end = () => { clearTimeout(t); link.removeEventListener("load", end); link.removeEventListener("error", end); done(); };
    const t = setTimeout(end, CAP_MS);
    link.addEventListener("load", end);
    link.addEventListener("error", end);
  });
}

export function install(reg, api) {
  const dom = typeof document !== "undefined";
  const link = dom && reg.css ? reg.css(SHEET) : null;
  const ready = dom ? sheetReady(link) : Promise.resolve();
  const win = checksWindow({
    getBuild: api.getBuild, fields: api.fields,
    currentPart: reg.currentPart, openWindow: reg.openWindow,
  });
  // Integration, 18 Dec: a failed row read as plain text, its red tint missing, because the sheet had not arrived yet.
  // The box stays hidden (an inline style, which needs no sheet) until the sheet is in, and show() settles only once
  // it is, so nobody sees the table unstyled.
  const mount = win.mount, show = win.show;
  win.mount = (el, ctx) => {
    const r = mount(el, ctx);
    if (el) {
      el.style.visibility = "hidden";
      ready.then(() => { if (el.style.visibility === "hidden") el.style.visibility = ""; });
    }
    return r;
  };
  win.show = async (args, ctx) => { const r = show(args, ctx); await ready; return r; };
  reg.registerWindow(win);
  return win;
}
