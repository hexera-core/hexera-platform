// Responsibility: A bar of a spread clicked: its elements stand out on that build's mesh in the Viewer, and a small line
//                 says how many do, with a cross that puts the mesh back.
// Boundaries: through the viewerApi only (values, selectFaces, keyHost). Only drawn faces can stand out: elements inside
//             the mesh are not on the screen, and the line says so when none of the bar's are.
import { displayUnit, metricMeta } from "../measures/defs.js";
import { num, rgbOf } from "./format.js";

/** The drawn faces whose value lies in the bar. `from` null: the first bar, everything below; `to` null: the last. */
export function facesIn(values, { from = null, to = null, scale = 1 } = {}) {
  const out = [];
  for (let i = 0; i < values.length; i++) {
    let v = values[i] * scale;
    if (!Number.isFinite(v)) continue;
    v += Math.abs(v) * 2e-7;   // (the server's own rule: a float's last digit under an edge starts the next bar)
    if ((from === null || v >= from) && (to === null || v < to)) out.push(i);
  }
  return out;
}

const rangeWords = (p) => `${num(p.from)} to ${num(p.to)}${p.unit ? ` ${p.unit}` : ""}`;

function chip(api, words) {
  const host = api.keyHost && api.keyHost.parentElement;
  if (!host) return;
  host.querySelectorAll(":scope > .pl-lit").forEach((x) => x.remove());
  const el = document.createElement("div");
  el.className = "pl-lit";
  el.setAttribute("role", "status");
  const t = document.createElement("span");
  t.textContent = words;
  const x = document.createElement("button");
  x.type = "button";
  x.setAttribute("aria-label", "Show the whole mesh again");
  x.title = "Show the whole mesh again";
  x.innerHTML = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" fill="none" stroke="currentColor" '
    + 'stroke-width="1.4" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>';
  x.addEventListener("click", () => { api.selectFaces(null); el.remove(); });
  for (const ev of ["pointerdown", "wheel", "dblclick"]) el.addEventListener(ev, (e) => e.stopPropagation());
  el.append(t, x);
  host.appendChild(el);
}

const said = (n) => n.toLocaleString("en-US");

/** What stands out, in words. The server counts which of the bar's elements are on the surface (`seen` of `count`); a
 *  bar counted without that says only how many faces stand out. */
function litWords({ count, seen, noun }, faces) {
  if (typeof seen === "number" && (faces > 0) === (seen > 0)) {
    // "128 elements · 96 are inside the part, not on the surface": how many the bar holds, then the ones that cannot be shown
    const all = `${said(count)} ${noun}${count === 1 ? "" : "s"}`;
    if (!seen) return `${all} · ${count === 1 ? "it is" : "all are"} inside the part, none on the surface`;
    const hid = count - seen;
    return seen >= count ? all : `${all} · ${said(hid)} ${hid === 1 ? "is" : "are"} inside the part, not on the surface`;
  }
  return faces ? `${said(faces)} face${faces === 1 ? "" : "s"} on the surface` : "none on the surface, so none can be shown";
}

/** Light `pick` ({measure, label, unit, noun, from, to, first, last, past, count, seen}) on a viewer, in the bar's own colour: green,
 *  red when all of it is past the limit. Returns how many faces stand out. */
export function lightOn(api, pick) {
  const values = api.values(pick.measure);
  const name = `${pick.label} ${rangeWords(pick)}`;
  if (!values) {
    api.selectFaces(null);
    chip(api, `${name}: the 3D view does not hold this number for each ${pick.noun}.`);
    return 0;
  }
  const md = metricMeta(api.surf, pick.measure);
  const { scale } = displayUnit(pick.measure, md && md.unit);
  const faces = facesIn(values, { from: pick.first ? null : pick.from, to: pick.last ? null : pick.to, scale });
  const theme = api.keyHost ? getComputedStyle(api.keyHost) : null;
  const rgb = theme && rgbOf(theme.getPropertyValue(pick.past ? "--danger" : "--ok"));
  if (faces.length) api.selectFaces(faces, rgb); else api.selectFaces(null);
  chip(api, `${name}: ${litWords(pick, faces.length)}`);
  return faces.length;
}

/** Light `pick` on build `build`'s viewer once it is open. A later call replaces an earlier one still waiting. */
export function createLighter({ openViewers, onViewer }, { ms = 30000 } = {}) {
  let off = null;
  const stop = () => { if (off) off(); off = null; };
  return (build, pick) => {
    stop();
    const is = (v) => v.build === build && !v.gone;
    const now = openViewers().find(is);
    if (now) { lightOn(now, pick); return; }
    let done = false;
    const un = onViewer((v) => { if (!done && is(v)) { done = true; setTimeout(stop); lightOn(v, pick); } });
    const t = setTimeout(stop, ms);
    off = () => { clearTimeout(t); un(); };
  };
}
