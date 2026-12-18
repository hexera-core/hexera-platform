// Responsibility: The CAD repair's box in the pipeline: how many problems were found, fixed and left as they are, each
//                 problem with what was done, how far the part moved, the time it took and whether it needs an approval -
//                 from the run as it happens, and from the build's own repair record once there is one.
// Boundaries: pure. Every word about a repair is core/repair_words.js's or the run box's own; a number the record does not
//             have is left out, never made up. It decides nothing about a repair.
import { headlineOf, repairKeyNumbers, statusOf, traceRows } from "../../core/repair_words.js";

const NAME = "CAD repair";
const cap = (t) => (t ? t.charAt(0).toUpperCase() + t.slice(1) : "");
const mm = (v) => `${Number(Number(v).toPrecision(3))} mm`;
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/** Whether a repair is part of this run: the user's choice, when it is known. null: not known yet. */
export function repairChosen(r) {
  return r && r.choice ? r.choice !== "off" : null;
}

/** How the approval stands, in words, with its tone; null when the record does not say. */
function approvalOf(r) {
  if (r.waiting_for_review) return { v: "Waiting for you", tone: "warn" };
  if (r.accepted_by_person) return { v: "You approved it" };
  if (r.declined_by_person) return { v: "You kept your original part" };
  if (r.auto_accepted || r.applied_without_review) return { v: "Applied without asking" };
  if (r.needs_review === true) return { v: "Needed", tone: "warn" };
  return r.needs_review === false ? { v: "Not needed" } : null;
}

/** The box from a finished repair's record, or null when the record has no repair to show. */
export function repairFromRecord(r) {
  if (!r || repairChosen(r) === false || !r.ran) return null;
  const probs = Array.isArray(r.problems) ? r.problems : [], counts = r.counts || {};
  const listed = probs.length > 0 || counts.found > 0;
  const n = (s) => probs.filter((p) => statusOf(p) === s).length;
  const kv = [];
  if (listed) {
    kv.push({ k: "Problems found", v: String(probs.length || counts.found) });
    if (probs.length) {
      kv.push({ k: "Fixed", v: String(n("fixed")) });
      if (n("not_fixed")) kv.push({ k: "Not fixed", v: String(n("not_fixed")), tone: "warn" });
      if (n("left_as_is")) kv.push({ k: "Left as is", v: String(n("left_as_is")) });
    }
  }
  if (isNum(r.max_change_mm)) kv.push({ k: "Largest move", v: r.max_change_mm > 0 ? mm(r.max_change_mm) : "Nothing moved" });
  const ap = approvalOf(r);
  if (ap && (probs.length || ap.tone)) kv.push({ k: "Your approval", ...ap });
  const rest = repairKeyNumbers(r).filter((x) => ["Volume change", "Size change"].includes(x.k))
    .map((x) => ({ k: x.k, v: x.v }));
  const problems = traceRows(r).map((t, i) => {
    const ch = probs[i].change_mm;
    return { text: cap(t.problem), v: t.status === "fixed" ? "Fixed" : t.status === "left_as_is" ? "Left as is" : "Not fixed",
      tone: t.status === "not_fixed" ? "warn" : "", sub: t.reason ? cap(t.reason) : isNum(ch) && ch > 0 ? `Moved ${mm(ch)}` : "" };
  });
  const said = headlineOf(r);
  return { id: "repair", name: NAME, kv: [...kv, ...rest], problems, note: probs.length ? "" : said.head.replace(/\.$/, ""),
           seconds: isNum(r.seconds) ? r.seconds : 0, state: r.waiting_for_review ? "waiting" : said.cls === "warn" ? "warn" : "done",
           only: r.choice === "standalone", changed: ["repaired", "partly_repaired"].includes(r.outcome) };
}

/** The box while the run is on the page: the run box's own step (live_run.js `repair`). `held` is what waits for an
 *  approval: {changes, max_mm}, when the run stopped for one. */
export function repairFromRun(step, { waiting = false, held = null } = {}) {
  // only a repair at work is working on a problem: one that stopped for an approval is not
  const probs = step.problems || [], at = step.state === "active" && !waiting;
  const did = (t) => (/^Fixed /.test(t) ? { text: cap(t.slice(6).replace(/^an? /, "")), v: "Fixed" }
    : /^Couldn't fix .* left as is$/.test(t)
      ? { text: cap(t.replace(/^Couldn't fix (an? )?/, "").replace(/\s+—\s+left as is$/, "")), v: "Left as is" }
      : /^Repairing /.test(t) ? { text: cap(t.slice(10).replace(/^an? /, "")), v: at ? "Working on it" : "", tone: at ? "live" : "" } : { text: t, v: "" });
  const problems = probs.map((p) => did(p.text));
  const kv = [], over = step.state !== "active";
  if (step.total !== null) {
    kv.push({ k: "Problems found", v: String(step.total) });
    const fixed = step.fixed !== null ? step.fixed : problems.filter((p) => p.v === "Fixed").length;
    const left = problems.filter((p) => p.v === "Left as is").length;
    if (step.total > 0) kv.push({ k: over ? "Fixed" : "Fixed so far", v: String(fixed) });
    if (left) kv.push({ k: "Left as is", v: String(left) });
  }
  if (held && isNum(held.max_mm) && held.max_mm > 0) kv.push({ k: "Largest move", v: mm(held.max_mm) });
  if (waiting) kv.push({ k: "Your approval", v: held && held.changes ? `Waiting on ${held.changes} change${held.changes === 1 ? "" : "s"}`
    : "Waiting for you", tone: "warn" });
  // the lines the run box says in view that are no count already above
  const note = kv.length ? "" : step.facts[0] || "";
  return { id: "repair", name: NAME, kv, problems, note, live: true, state: waiting ? "waiting" : step.state, time: step.time,
           doing: waiting ? "" : step.doing, moving: step.moving, pct: step.pct };
}

/** What an open review holds back: how many changes, and the largest move among them when it was measured. */
export function heldChanges(review) {
  if (!review || review.status !== "open") return null;
  const items = (review.groups || []).flatMap((g) => (g && g.items) || []);
  const open = items.filter((i) => i && (!i.state || i.state === "open"));
  const moves = items.map((i) => i && i.measurements && i.measurements.change_mm).filter(isNum);
  return { changes: isNum(review.open) ? review.open : open.length, max_mm: moves.length ? Math.max(...moves) : null };
}
