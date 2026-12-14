// Responsibility: The few FEA lines the short result screen keeps in sight (revamp 5/5): what the mesh is, an open bonded pair in red with the way on (PLAN-fea-21), how the parts are joined as one table row, and every CAD face accounted for (MESH-8) in one line.
// Boundaries: markup only. Every limit, every place, the plan in words, the full hot-spot list, the per-solver checks, the per-pair table and the named faces are in the Mesh report (render/mesh_report.py); the hot spots by kind are in viewer/result_panel.js.
// Collaborates with: viewer/viewer.js (mounts it when the payload carries `fea`), engines/fea_results.py (builds the block it shows).
import { esc } from "../core/format.js";

/* how the parts share the load, in a word for the row (the server's sentence stays the row's tooltip) */
const JOIN_HOW = { bonded: "shared nodes", tie: "tied", contact: "contact pairs" };

/** CLEAN SCREEN (14 Dec): how the parts are joined as one row of the key table - "Joins  19 bonded  shared nodes" -
 *  read from the server's sentence ("... Pairs: 19 bonded, 0 contact, 0 off (1 set on the stage)."); the zero counts
 *  go, the whole sentence is the tooltip. A sentence with no pair counts (parts that touch nowhere) is said as it is. */
export function joinsRow(a) {
  const words = String((a && a.words) || "").trim();
  if (!words) return null;
  const m = words.match(/Pairs:\s*([^.(]+?)\s*(?:\((\d+) set on the stage\))?\.?\s*$/);
  if (!m) return { v: words, sub: "", title: words, plain: true };
  const parts = m[1].split(/,\s*/).map((s) => s.trim()).filter((s) => s && !/^0\s/.test(s));
  const sub = [JOIN_HOW[a.mode] || "", m[2] ? `${m[2]} set on the stage` : ""].filter(Boolean).join(" · ");
  return { v: parts.join(" · ") || "none", sub, title: words, plain: false };
}

/** An assembly in short: an open bonded pair in red (never a quiet pass), then how the parts are joined. */
function assemblyHtml(a) {
  if (!a) return "";
  const opened = a.open_bonded || [];
  const open = opened.length ? `<div class="fe-open" role="alert">
        <b>${opened.length === 1 ? "A bonded pair is open" : `${opened.length} bonded pairs are open`}</b>: the solver will not join these faces.
        <ul>${opened.map((o) => `<li>${esc(o.words)}</li>`).join("")}</ul></div>` : "";
  const j = joinsRow(a);
  if (!open && !j) return "";
  const row = !j ? "" : j.plain ? `<div class="tr-sum">${esc(j.v)}</div>`
    : `<dl class="rp-kv fe-joins"><div title="${esc(j.title).replace(/"/g, "&quot;")}"><dt>Joins</dt>`
      + `<dd class="tr-sum">${esc(j.v)}${j.sub ? `<small>${esc(j.sub)}</small>` : ""}</dd></div></dl>`;
  return `<div class="fe-asm">${open}${row}</div>`;
}

/** The FEA lines of the result screen (`f` = the payload's `fea` block); "" when there is no line to show - an
 *  empty section drew a blank band under Download (10 Dec). */
export function feaResultsHtml(job, f) {
  if (!f) return "";
  const body = (f.view_note ? `<div class="tr-sum fe-view-note" role="note">${esc(f.view_note)}</div>` : "")
    + assemblyHtml(f.assembly)
    + (f.faces_short ? `<div class="tr-sum fe-faces-short">${esc(f.faces_short)}</div>` : "");
  return body ? `<div class="v-sec tr fe" id="v-fea-sec-${esc(job)}">${body}</div>` : "";
}

/** The section has no controls of its own any more; the viewer's hooks still hold one handle. */
export function bindFeaResults(root, job, f) {
  if (!root || !f) return null;
  return { pick: () => {} };
}
