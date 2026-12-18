// Responsibility: Say what the run box's "Reviewing the mesh" row shows, in view, as one story that agrees with the run's verdict.
// Owns: the row's words - how many checks passed and what fell short, where the reviewer's pictures sit, what the reviewer
// noted, whether a pass it asked for was run, and the one verdict line - and the source of a picture's bytes.
// Boundaries: pure - the row's model in, HTML out; render/stage.js draws it and owns the DOM, the pictures and the mark.
import { esc } from "../core/format.js";
import { asksWords } from "./outcome.js";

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
/** Said in the pictures' place when the review looked at no picture (agents/reviewer/visual.NUMBERS_ONLY, the same
 *  words: the reviewer's note is shown here, in view, instead of folded under the row). */
export const NUMBERS_ONLY = "This check was made from the numbers only, with no pictures.";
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

/** The picture's source: the reviewer's pictures come as JPEGs now, an older run's as PNGs, a user's copy as a
 *  see-through WebP (PIC-look1). */
export function pictureSrc(b64) {
  const s = String(b64 || "");
  const kind = s.startsWith("/9j/") ? "jpeg" : s.startsWith("UklGR") ? "webp" : "png";
  return `data:image/${kind};base64,${s}`;
}

/** The title a note carries when the reviewer's point has no criterion (application/final_result). */
const UNNAMED = "The reviewer raised a point it could not name here";

/** WHAT THE REVIEWER FOUND, in its own first sentence. A note reads "Reviewer note: <title>: <finding>", and the
 *  title is the criterion's canned FAILURE title - "The near-wall cells ... are missing" over a finding of 93% layer
 *  coverage (dev-areen tee, 3 Dec) - so the title is dropped and the finding kept; an evidence tag or a snake_case
 *  key left in it is not words. A note with no finding keeps what it has. */
export function findingWords(note, titles) {
  let t = String(note == null ? "" : note).replace(/\s+/g, " ").trim().replace(/^Reviewer note:\s*/i, "");
  for (const title of [...(titles || []), UNNAMED]) {
    const s = String(title || "").trim();
    if (s && t.startsWith(s + ":") && t.length > s.length + 2) { t = t.slice(s.length + 1).trim(); break; }
  }
  t = t.replace(/\[(?:evidence|cites?)[^\]]*\]/gi, "").replace(/\(\s*[a-z]-\d{3}(?:\s*,\s*[a-z]-\d{3})*\s*\)/g, "")
    .replace(/\b([a-z]+(?:_[a-z0-9]+)+)\b/g, (m) => m.replace(/_/g, " ")).replace(/\s+([.,;:])/g, "$1")
    .replace(/\s+/g, " ").trim();
  // the reviewer often opens with its own grade ("Concern. The inspected wall ..."): a word or two is no finding
  let m = t.match(/^.+?[.!?](?=\s+[A-Z(]|$)/);
  while (m && m[0].split(" ").length <= 2 && t.length > m[0].length) {
    t = t.slice(m[0].length).trim();
    m = t.match(/^.+?[.!?](?=\s+[A-Z(]|$)/);
  }
  return shortWords(m ? m[0] : t);
}

/** HOW THE ROW ENDS, from the run's own result (stream.js terminalResult) and what the row saw. Only a delivered mesh
 *  gets the story: a run that failed keeps what its review said. */
export function reviewEnd(data, row) {
  const d = data || {}, pass = !!d.pass, outcome = String(d.reviewOutcome || "");
  if (!pass) return null;
  const limits = (Array.isArray(d.concerns) ? d.concerns : []).map(shortWords).filter(Boolean);
  const titles = Array.isArray(d.findings) ? d.findings : [];
  const notes = Array.isArray(d.notes) ? d.notes : [];
  // the reviewer's own findings when the result carries them; only their titles when it does not (an older result)
  const noted = [...new Set((notes.length ? notes.map((t) => findingWords(t, titles)) : titles.map((t) => shortWords(t)))
    .filter(Boolean))];
  // WORD-tmp1: a typed ask the mesh missed is said as that, with its count - never "with notes" over it
  const missed = outcome === "asks_not_met" ? (asksWords(d.asks) || "something you asked for was not met") : "";
  const verdict = outcome === "delivered_with_concerns" ? "Delivered with concerns."
    : missed ? `Delivered, but ${missed}.`
    : outcome === "passed_with_notes" ? "Delivered with notes."
      : row && row.verdict === "PASS" && !noted.length ? "The mesh meets your brief." : "Delivered.";
  return { outcome, limits, noted, verdict, rebuildSkipped: !!(row && row.rebuild) };
}

/** The row's mark once a delivered run ended: a warning when anything fell short or the result carries notes or
 *  concerns, a tick when everything passed - never a cross on a mesh that was delivered. */
export function reviewMark(end, row) {
  if (!end) return null;
  const short = (row.checks && row.checks.bad.length) || end.limits.length;
  return short || end.outcome === "passed_with_notes" || end.outcome === "delivered_with_concerns"
    || end.outcome === "asks_not_met" ? "warn" : "done";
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
  // ALL IN only once the review is over: checks still arriving are counted "so far" - "All 10 checks passed" read,
  // then became 11 five seconds later (s10, 3 Dec)
  const settled = !!(row.verdict || end || row.state === "done");
  const one = settled && c.n === 1 && c.bad.length === 1;     // "The check did not pass:" and what it was, said once
  // THE ONE FORMAT (core/run_format): the verdict in a word or three, then the same four numbers on every route - the
  // count, the worst element against its limit, the thinnest wall, the time - then the notes, then the pictures
  const words = (r) => String(r.why || r.value || "").trim();
  // NOT DELIVERED SAYS WHY (live on dev, 18 Dec: "Not delivered" over "Worst element 0.00976 (limit 0.1)" and "All 6
  // checks passed"): the run's "Why" fact (contracts/narration.quality_facts) is said with the verdict, once
  const why = (row.facts || []).filter((r) => r.label === "Why").map(words).find(Boolean) || "";
  const head = row.verdictWord === "Not delivered" && why ? `Not delivered: ${why}` : row.verdictWord;
  if (head) out.push(p(head, " rr-verdict-h"));
  const nums = (row.facts || []).filter((r) => r.label !== "Note" && r.label !== "Why").map(words).filter(Boolean)
    .slice(0, 3);
  // the measured notes (contracts/narration.review_notes), each saying where on the part: listed with the reviewer's
  const measured = (row.facts || []).filter((r) => r.label === "Note").map(words).filter(Boolean);
  if (row.tookWords) nums.push(row.tookWords);
  if (nums.length) out.push(`<ul class="rr-dec rr-facts rr-nums">${nums.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`);
  if (c.n) {
    // THE CHECKS ARE VALIDITY CHECKS (the deck parses, no degenerate element, the CAD followed, ...): said so, never
    // a bare "All 6 checks passed" under a mesh not delivered for its shape limit (live on dev, 18 Dec)
    const ok = c.n - c.bad.length, s = c.n === 1 ? "" : "s";
    out.push(!settled ? p(c.bad.length ? `${ok} of ${c.n} validity checks passed so far.`
      : `${c.n} validity check${s} passed so far.`)
      : !c.bad.length ? p(`Valid mesh: ${c.n} of ${c.n} check${s} passed.`)
        : one ? p("The check did not pass:", " rr-sub") : p(`Validity checks: ${ok} of ${c.n} passed.`));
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
  // the measured quality said as a sentence is the numbers above, said once
  const sentence = ([, t]) => nums.length && /^(Quality looks good|The mesh is (valid|built))\b/.test(t);
  lines.filter((e) => !own(e) && !sentence(e)).forEach(([, t]) => out.push(p(t)));
  // WHAT WAS NOTED, BEFORE THE PICTURES (owner, 6 Dec): the measured notes and, once the run ended, the reviewer's own
  const noted = [...new Set([...measured, ...(end ? end.noted : [])])];
  if (noted.length) { out.push(p("The reviewer noted:", " rr-sub") + list(noted)); more = more || noted.length > REVIEW_SHOWN; }
  out.push(row.numbersOnly ? p(NUMBERS_ONLY) : PICS_SLOT);
  if (!end) lines.filter(own).forEach(([, t]) => out.push(p(t)));
  else {
    if (end.rebuildSkipped) out.push(p(REBUILD_NOT_RUN));
    if (end.verdict && !row.verdictWord) out.push(p(end.verdict, " rr-verdict"));
  }
  return { html: out.join(""), more };
}
