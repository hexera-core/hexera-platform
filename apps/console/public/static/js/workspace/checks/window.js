// Responsibility: The Checks window: one build's checks as rows (Check, Limit, Value, result). Failed rows are red,
// passed rows grey, a check that was not measured says so. Each row with a measure has an eye that shows that measure
// in the Viewer.
// Boundaries: reads the build record (getBuild) and the part's fields (for units) through the API it is handed. Code
// does not judge: the result word is the record's. Never a number that is not in the record.

import { fmtCount, fmtValue } from "../measures/ramp.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const OPS = { "<=": "≤", ">=": "≥", "<": "<", ">": ">", "==": "=", "=": "=", "!=": "≠" };
const RESULT_WORDS = { passed: "Passed", failed: "Failed", not_measured: "Not measured" };

export const ICON = `<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="2" y="2" width="12" height="12" rx="1.5"/><path d="M4.8 8.2l2 2 4.4-4.6"/></svg>`;
const EYE = `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8 12.1 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.2"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>`;

/** A check's number as people read it, with its unit: 21.4 M, 0.03 mm, 97 %. */
export function fmtCheckValue(v, unit) {
  if (v === null || v === undefined || v === "") return "";
  if (typeof v !== "number") return String(v);
  const u = (unit || "").trim();
  if (!u && Math.abs(v) >= 1e4) return fmtCount(v);
  if (u === "%") return `${fmtValue(v)} %`;
  return fmtValue(v, u);
}

/** "Fails 1 check" / "Fails 2 checks" / "Passes every check" / "3 checks, 1 not measured". */
export function summaryWords(checks) {
  const list = checks || [];
  const failed = list.filter((c) => c.result === "failed").length;
  const none = list.filter((c) => c.result === "not_measured").length;
  if (!list.length) return "";
  if (failed) return `Fails ${failed} check${failed === 1 ? "" : "s"}`;
  if (none) return `${none} of ${list.length} not measured`;
  return "Passes every check";
}

/**
 * deps: { getBuild(sid, n), fields(sid), currentPart(), openWindow(id, args) }
 */
export function checksWindow(deps) {
  let root = null, run = 0, ctxNow = null;
  const unitCache = new Map();    // sid -> { field: unit }

  async function units(sid) {
    if (unitCache.has(sid)) return unitCache.get(sid);
    let map = {};
    try {
      const r = deps.fields ? await deps.fields(sid) : null;
      map = Object.fromEntries(((r && r.fields) || []).map((f) => [f.key, f.unit || ""]));
    } catch (e) { /* the numbers still show, without units */ }
    unitCache.set(sid, map);
    return map;
  }

  function mount(el, ctx) {
    root = el; ctxNow = ctx;
    el.classList.add("ws-chk");
    el.innerHTML = `<header class="ws-chk-h"><span class="ws-chk-t">Checks</span><span class="ws-chk-s"></span></header>
      <div class="ws-chk-body"></div>`;
  }
  function unmount() { run++; root = null; }
  const q = (s) => root && root.querySelector(s);

  function line(text, retry) {
    const body = q(".ws-chk-body");
    body.innerHTML = `<p class="ws-chk-empty">${esc(text)}</p>`;
    if (retry) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "ws-chk-again"; b.textContent = "Try again"; b.onclick = retry;
      body.firstElementChild.appendChild(b);
    }
  }

  async function show(args, ctx) {
    if (!root) return;
    ctxNow = ctx || ctxNow;
    const my = ++run;
    const part = (deps.currentPart && deps.currentPart()) || {};
    const sid = (args && args.sid) || (ctxNow && ctxNow.sid) || part.sid;
    const raw = (args && (args.build ?? (Array.isArray(args.builds) ? args.builds[0] : null))) ?? (ctxNow && ctxNow.build) ?? part.build;
    const n = Number(raw);
    q(".ws-chk-s").textContent = "";
    q(".ws-chk-s").className = "ws-chk-s";
    if (!sid || !Number.isInteger(n) || n < 1) {
      q(".ws-chk-t").textContent = "Checks";
      line("Pick a build in Builds to see its checks.");
      return;
    }
    q(".ws-chk-t").textContent = `Checks of #${n}`;
    // a quiet placeholder of the table's own size while the record comes
    q(".ws-chk-body").innerHTML = `<div class="ws-chk-tbl is-loading" aria-busy="true">${"<div class=\"ws-chk-ph\"></div>".repeat(4)}</div>`;
    let build = null;
    try {
      [build] = await Promise.all([deps.getBuild(sid, n), units(sid)]);
    } catch (e) { build = null; }
    if (my !== run || !root) return;
    // the workspace API answers null when a call fails (it never throws)
    if (!build) { line(`The checks of #${n} could not be loaded.`, () => show(args, ctx)); return; }
    const u = unitCache.get(sid) || {};
    const checks = (build && Array.isArray(build.checks)) ? build.checks : [];
    if (!checks.length) {
      line(build.status === "building" ? `#${n} is still building. Its checks come when it ends.`
                                       : `No checks were set for #${n}. Tell Opus the limits in the chat and they are checked on the next build.`);
      return;
    }
    const s = q(".ws-chk-s");
    s.textContent = summaryWords(checks);
    s.classList.toggle("fail", checks.some((c) => c.result === "failed"));
    q(".ws-chk-body").innerHTML = `<div class="ws-chk-tbl" role="table" aria-label="Checks of #${n}">
      <div class="ws-chk-r ws-chk-hd" role="row"><span role="columnheader">Check</span><span role="columnheader">Limit</span>
        <span role="columnheader">Value</span><span role="columnheader">Result</span><span role="columnheader" class="ws-chk-eyeh"><span class="sr">Show</span></span></div>
      ${checks.map((c, i) => {
        const unit = u[c.field] || "";
        const res = RESULT_WORDS[c.result] ? c.result : "not_measured";
        const lim = c.limit === null || c.limit === undefined ? "" : `${OPS[c.op] || esc(c.op || "")} ${esc(fmtCheckValue(c.limit, unit))}`;
        const val = res === "not_measured" || c.value === null || c.value === undefined ? "-" : esc(fmtCheckValue(c.value, unit));
        return `<div class="ws-chk-r is-${res}" role="row" data-i="${i}">
          <span role="cell" class="ws-chk-n" title="${esc(c.name)}">${esc(c.name)}</span>
          <span role="cell" class="ws-chk-l">${lim}</span>
          <span role="cell" class="ws-chk-v">${val}</span>
          <span role="cell" class="ws-chk-res">${RESULT_WORDS[res]}</span>
          <span role="cell">${c.measure ? `<button type="button" class="ws-chk-eye" data-measure="${esc(c.measure)}" aria-label="Show ${esc(c.name)} in the Viewer" title="Show in the Viewer">${EYE}</button>` : ""}</span>
        </div>`;
      }).join("")}</div>`;
    q(".ws-chk-body").querySelectorAll(".ws-chk-eye").forEach((b) => {
      b.onclick = () => deps.openWindow && deps.openWindow("viewer", { builds: [n], colour_by: b.dataset.measure });
    });
  }

  return { id: "checks", label: "Checks", icon: null, order: 35, mount, show, unmount };
}
