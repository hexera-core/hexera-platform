// Responsibility: The job's CAD simplification card under the run: what was removed to make the solve faster and what
//                 the local simulation check estimated it costs, or - for a run that asked and was not simplified - why.
// Owns: the card's markup from the job's `simplification` section (pipeline/simplify_result.section).
// Boundaries: words come from the API (`said`) or are counts and percentages; the simplified file itself is one of the
//             run's downloads and is listed with them. It draws nothing for a run that did not ask.

import { esc } from "../core/format.js";

/** The job's `simplification` section when the run asked for simplification, else null (nothing to show). */
export function simplificationOf(job) {
  const s = job && job.simplification;
  return s && typeof s === "object" && s.asked === true ? s : null;
}

function pct(x, digits) {
  return typeof x === "number" && isFinite(x) ? `${x.toFixed(digits)}%` : "";
}

/** The card as HTML, or "" when there is nothing to say. */
export function simplificationHtml(s) {
  if (!s || s.asked !== true) return "";
  if (!s.ran) {
    return `<div class="sr-card" role="note" aria-label="CAD simplification">
      <div class="sr-k">Simplification</div>
      <p class="sr-said">${esc(s.said || "The part was meshed as uploaded.")}</p>
    </div>`;
  }
  const rows = (Array.isArray(s.removed) ? s.removed : []).map((r) => `<li class="sr-row">`
    + `<span class="sr-kind">${esc(r.kind || "feature")}</span> <span class="sr-id">${esc(r.feature || "")}</span>`
    + `${pct(r.estimated_change_pct, 3) ? ` <span class="sr-est">${esc(pct(r.estimated_change_pct, 3))}</span>` : ""}</li>`)
    .join("");
  const est = pct(s.estimated_change_pct, 3), budget = pct(s.budget_pct, 2);
  return `<div class="sr-card" role="region" aria-label="CAD simplification">
      <div class="sr-k">Simplified for a faster solve</div>
      <p class="sr-said">${esc(s.said || "")}</p>
      ${est && budget ? `<p class="sr-meter">Estimated stiffness change <b>${esc(est)}</b> of a <b>${esc(budget)}</b> limit</p>` : ""}
      ${rows ? `<details class="sr-list"><summary>${esc(String(s.removed_count ?? s.removed.length))} removed</summary><ul>${rows}</ul></details>` : ""}
    </div>`;
}

/** Draw the card after `anchorEl` for a run that asked for simplification. Idempotent in the job id. */
export function openSimplificationCard(job, anchorEl, s) {
  if (!s || !anchorEl) return null;
  const existing = document.getElementById("simplify-" + job);
  if (existing) return existing;
  const html = simplificationHtml(s);
  if (!html) return null;
  const box = document.createElement("div");
  box.id = "simplify-" + job;
  box.innerHTML = html;
  anchorEl.after(box);
  return box;
}
