// Responsibility: Say what the run box's "Reviewing the mesh" row shows, in view, as one story that agrees with the run's verdict.
// Owns: the row's words - how many checks passed and what fell short, where the reviewer's pictures sit, what the reviewer
// noted, whether a pass it asked for was run, and the one verdict line - and the source of a picture's bytes.
// Boundaries: pure - the row's model in, HTML out; render/stage.js draws it and owns the DOM, the pictures and the mark.
import { esc } from "../core/format.js";

/* THE REVIEW ROW (owner, 3 Dec: "reviewer doesn't even give me pictures, useless"). In view, top to bottom:
 *   what was checked - "8 of 9 checks passed." - what did not pass, and the figures past a limit, each with its
 *   number where the run said one
 *   the pictures the reviewer looked at, each with a few words on what it shows (render/stage.js puts them in the slot)
 *   while the review runs: its own line; once the run ended: what it noted (at most three in view), one line when it
 *   asked for a pass that was not run, and the verdict - the run's, said once ("Delivered with notes.")
 * Never the model's own reasoning, a tool's name or an internal word: the row shows what the run decided. */

/** The most items a list in the row shows before "and N more" (the rest open with the row). */
export const REVIEW_SHOWN = 3;
/** Where the pictures go: render/stage.js swaps this for the grid. */
export const PICS_SLOT = '<div class="rr-pics-slot"></div>';
/** Said when the review asked for one more pass and the run delivered this mesh without one. */
export const REBUILD_NOT_RUN = "It asked for one more pass; none was run, so this mesh was delivered.";

/** Something that fell short, kept to its first clause (the result below has the whole of it): "Y+ of about 50 ...:
 *  not fully met - first layer 0.8997 mm set, ..." reads "Y+ of about 50 ...: not fully met". */
export function shortWords(text) {
  const t = String(text == null ? "" : text).replace(/\s+/g, " ").trim();
  const cut = t.indexOf(" - ");
  let s = cut > 0 && cut <= 200 ? t.slice(0, cut) : t;
  if (s.length > 200) s = s.slice(0, 199).replace(/[ ,;:]+$/, "") + "…";
  return s.replace(/[.;,]+$/, "");
}

/** The picture's source: the reviewer's pictures come as JPEGs now, an older run's as PNGs. */
export function pictureSrc(b64) {
  const s = String(b64 || "");
  return `data:image/${s.startsWith("/9j/") ? "jpeg" : "png"};base64,${s}`;
}

/** HOW THE ROW ENDS, from the run's own result (stream.js terminalResult) and what the row saw. Only a delivered mesh
 *  gets the story: a run that failed keeps what its review said. */
export function reviewEnd(data, row) {
  const d = data || {}, pass = !!d.pass, outcome = String(d.reviewOutcome || "");
  if (!pass) return null;
  const limits = (Array.isArray(d.concerns) ? d.concerns : []).map(shortWords).filter(Boolean);
  const noted = (Array.isArray(d.findings) ? d.findings : []).map((t) => shortWords(t)).filter(Boolean);
  const verdict = outcome === "delivered_with_concerns" ? "Delivered with concerns."
    : outcome === "passed_with_notes" ? "Delivered with notes."
      : row && row.verdict === "PASS" && !noted.length ? "The mesh meets your brief." : "Delivered.";
  return { outcome, limits, noted, verdict, rebuildSkipped: !!(row && row.rebuild) };
}

/** The row's mark once a delivered run ended: a warning when anything fell short or the result carries notes or
 *  concerns, a tick when everything passed - never a cross on a mesh that was delivered. */
export function reviewMark(end, row) {
  if (!end) return null;
  const short = (row.checks && row.checks.bad.length) || end.limits.length;
  return short || end.outcome === "passed_with_notes" || end.outcome === "delivered_with_concerns" ? "warn" : "done";
}

function list(items) {
  const more = items.length - REVIEW_SHOWN;
  return `<ul class="rr-dec rr-rv">${items.map((t, i) => `<li${i >= REVIEW_SHOWN ? ' class="rr-more"' : ""}>${esc(t)}</li>`).join("")}`
    + (more > 0 ? `<li class="rr-count">and ${more} more</li>` : "") + "</ul>";
}

/** The row's lines in view: {html, more} - `more` when a list holds items that open with the row. */
export function reviewHtml(row) {
  const end = row.end || null, c = row.checks || { n: 0, bad: [] }, said = row.rsay || new Set();
  const p = (t, cls = "") => `<p class="rr-line${cls}">${esc(t)}</p>`;
  const out = [];
  let more = false;
  const one = c.n === 1 && c.bad.length === 1;     // "The check did not pass:" and what it was, said once
  if (c.n) {
    const ok = c.n - c.bad.length;
    out.push(!c.bad.length ? p(c.n === 1 ? "The check passed." : `All ${c.n} checks passed.`)
      : one ? p("The check did not pass:", " rr-sub") : p(`${ok} of ${c.n} checks passed.`));
  }
  // a check that did not pass, and - once the run ended - a measured figure past its limit, are told apart: "All 7
  // checks passed" above "Past a limit: smallest corner angle 41.28" is true; under "Fell short" it read as a clash
  const failed = c.bad.map(shortWords);
  const limits = end ? end.limits.filter((t) => !failed.includes(t)) : [];
  if (failed.length) { out.push((one ? "" : p("Did not pass:", " rr-sub")) + list(failed)); more = more || failed.length > REVIEW_SHOWN; }
  if (limits.length) { out.push(p("Past a limit:", " rr-sub") + list(limits)); more = more || limits.length > REVIEW_SHOWN; }
  // the other stages' words on this row (the measured quality, a warning) before the pictures; the review's own after
  const lines = [...row.lines.entries()];
  const own = ([k]) => k === "verdict" || k === "kept" || said.has(k);
  lines.filter((e) => !own(e)).forEach(([, t]) => out.push(p(t)));
  out.push(PICS_SLOT);
  if (!end) lines.filter(own).forEach(([, t]) => out.push(p(t)));
  else {
    if (end.noted.length) { out.push(p("The reviewer noted:", " rr-sub") + list(end.noted)); more = more || end.noted.length > REVIEW_SHOWN; }
    if (end.rebuildSkipped) out.push(p(REBUILD_NOT_RUN));
    if (end.verdict) out.push(p(end.verdict, " rr-verdict"));
  }
  return { html: out.join(""), more };
}
