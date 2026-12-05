// Responsibility: The job's CAD simplification card under the run: what was removed to make the solve faster and what
//                 the local simulation check estimated it costs, or - for a run that asked and was not simplified - why.
// Owns: the card's markup from the job's `simplification` section (pipeline/simplify_result.section).
// Boundaries: words come from the API (`said`) or are counts and percentages; the simplified file itself is one of the
//             run's downloads and is listed with them. It draws nothing for a run that did not ask.

import { esc, fmtBytes } from "../core/format.js";
import { bindFreshDownloads, downloadAttrs } from "./download.js";

const attr = (s) => esc(s).replace(/"/g, "&quot;");

/** The simplified STEP among the run's files, or null. */
export function simplifiedFile(files) {
  return (files || []).find((f) => f && f.type === "simplified_cad") || null;
}

function downloadHtml(job, f) {
  if (!f) return "";
  return `<a class="v-dlbtn sr-dl" href="${attr(f.url || "#")}"${downloadAttrs(job, f)} download target="_blank"
      rel="noopener"><b>Simplified STEP</b><span>${fmtBytes(f.size)}</span></a>`;
}

/** The job's `simplification` section when the run asked for simplification - or could not read whether it did
 *  (`choice_unread`, said either way) - else null (nothing to show). */
export function simplificationOf(job) {
  const s = job && job.simplification;
  return s && typeof s === "object" && shown(s) ? s : null;
}

function shown(s) {
  return s.asked === true || s.outcome === "choice_unread";
}

function pct(x, digits) {
  return typeof x === "number" && isFinite(x) ? `${x.toFixed(digits)}%` : "";
}

// a stiffness change, as the sentence says it (simplify_result._amount): one that rounds to nothing is not none
function amount(x) {
  return typeof x === "number" && isFinite(x) && Math.abs(x) < 0.0005 ? "less than 0.001%" : pct(x, 3);
}

// the limit to 2 decimals as the sentence says it ("0.10%"), and to as many as 4 when it needs them: a small budget is
// never shown as "0.00%" beside an estimate above it
function limit(x) {
  if (typeof x !== "number" || !isFinite(x)) return "";
  return Math.abs(x - +x.toFixed(2)) < 1e-9 ? `${x.toFixed(2)}%` : `${+x.toFixed(4)}%`;
}

/* each feature by its kind and a running number of that kind ("fillet 3"): the recogniser's own ids ("blend7") mean
 * nothing to a customer, so they are kept only as the row's title, for whoever reads it back with support */
function rowsHtml(list) {
  const seen = {};
  return (Array.isArray(list) ? list : []).map((r) => {
    const kind = r.kind || "feature";
    seen[kind] = (seen[kind] || 0) + 1;
    return `<li class="sr-row"${r.feature ? ` title="${esc(String(r.feature)).replace(/"/g, "&quot;")}"` : ""}>`
      + `<span class="sr-kind">${esc(kind)}</span> <span class="sr-id">${seen[kind]}</span>`
      + `${amount(r.estimated_change_pct) ? ` <span class="sr-est">${esc(amount(r.estimated_change_pct))}</span>` : ""}</li>`;
  }).join("");
}

/** The card as HTML, or "" when there is nothing to say. `file` is the simplified STEP to offer, when delivered. */
export function simplificationHtml(s, { job = "", file = null } = {}) {
  if (!s || !shown(s)) return "";
  if (!s.ran) {
    if (typeof s.said === "string" && !s.said) return "";   // nothing to say of this run (a dispute's re-review)
    const checked = rowsHtml(s.checked);
    return `<div class="sr-card" role="note" aria-label="CAD simplification">
      <div class="sr-k">Simplification</div>
      <p class="sr-said">${esc(s.said || "The part was meshed as uploaded.")}</p>
      ${checked ? `<details class="sr-list"><summary>${esc(String(s.checked.length))} checked</summary><ul>${checked}</ul></details>` : ""}
    </div>`;
  }
  const rows = rowsHtml(s.removed);
  const est = amount(s.estimated_change_pct), budget = limit(s.budget_pct);
  return `<div class="sr-card" role="region" aria-label="CAD simplification">
      <div class="sr-k">Simplified for a faster solve</div>
      <p class="sr-said">${esc(s.said || "")}</p>
      ${est && budget ? `<p class="sr-meter">Estimated stiffness change <b>${esc(est)}</b> of a <b>${esc(budget)}</b> limit</p>` : ""}
      ${rows ? `<details class="sr-list"><summary>${esc(String(s.removed_count ?? s.removed.length))} removed</summary><ul>${rows}</ul></details>` : ""}
      ${downloadHtml(job, file)}
    </div>`;
}

/** Draw the card after `anchorEl` for a run that asked for simplification, with the simplified STEP from `files`
 *  when it was delivered. Idempotent in the job id. */
export function openSimplificationCard(job, anchorEl, s, files = []) {
  if (!s || !anchorEl) return null;
  const existing = document.getElementById("simplify-" + job);
  if (existing) return existing;
  const html = simplificationHtml(s, { job, file: s.ran ? simplifiedFile(files) : null });
  if (!html) return null;
  const box = document.createElement("div");
  box.id = "simplify-" + job;
  box.innerHTML = html;
  bindFreshDownloads(box);
  anchorEl.after(box);
  return box;
}
