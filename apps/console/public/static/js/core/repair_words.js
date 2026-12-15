// Responsibility: Say everything the customer reads about a CAD repair - the progress lane, the result's numbers,
//                 the per-problem trace and the pins' legend - in plain words, from the typed repair result and the
//                 typed `repair_progress` events.
// Owns: the plain name of every problem type, the three per-problem results, the choice's three options, and the
//       one guard that keeps internal vocabulary off the page.
// Boundaries: pure - no DOM, no network. The renderers (render/stage.js, render/repair.js, viewer/repair_view.js)
//             draw what this module says; none of them writes a repair sentence of its own.

/* THE LANGUAGE RULE (CRS v5 beta spec, owner-approved 2026-11-26). The customer never reads how the repair works
 * inside: no search strategy names, no internal step names, no operation or class identifiers and no exception
 * text. Every sentence here is built from TYPED fields (a problem type, an index, a count, a status). A free-text
 * field the backend sends (`text`, `reason_text`) is shown only when `isPlain` passes it, and is replaced by this
 * module's own words when it does not - so a leak upstream degrades to a plainer sentence, never to jargon. */

/** Plain name for every problem type (the spec's table). A type this build has not heard of is "unknown". */
export const PROBLEM_WORDS = {
  close_faces: "thin gap",
  overlap_self_intersection: "overlapping parts",
  surface_crossing: "intersecting surfaces",
  facet_crossing_local: "folded surface",
  low_quality: "tiny or sliver feature",
  open_shell_volume: "hole or open surface",
  invalid_brep_tolerance: "damaged geometry",
  closed_periodic_face: "seam problem",
  unknown: "problem we couldn't identify",
};

/** The plural of each plain name, for counts ("3 thin gaps"). */
const PLURAL = {
  "thin gap": "thin gaps",
  "overlapping parts": "overlapping parts",
  "intersecting surfaces": "intersecting surfaces",
  "folded surface": "folded surfaces",
  "tiny or sliver feature": "tiny or sliver features",
  "hole or open surface": "holes or open surfaces",
  "damaged geometry": "areas of damaged geometry",
  "seam problem": "seam problems",
  "problem we couldn't identify": "problems we couldn't identify",
};

/** The plain name of a problem type: the table's for every type it knows. A type it does not know is named by the
 *  server's own display words (`type_text`) only when they read as words; never by the key itself. */
export function problemName(type, typeText) {
  return PROBLEM_WORDS[String(type || "")] || (isPlain(typeText) ? String(typeText).trim().toLowerCase()
    : PROBLEM_WORDS.unknown);
}

/** "a thin gap", "an area of damaged geometry" - the name with its article, for a sentence. */
export function aProblem(type) {
  const n = problemName(type);
  if (n === "overlapping parts" || n === "intersecting surfaces") return n;
  if (n === "damaged geometry") return "damaged geometry";
  return (/^[aeiou]/.test(n) ? "an " : "a ") + n;
}

/** "3 thin gaps", "1 seam problem". */
export function countOf(type, n, typeText) {
  const one = problemName(type, typeText);
  return `${n} ${n === 1 ? one : PLURAL[one] || one}`;
}

/* THE WORDS THE CUSTOMER MAY NEVER READ. Internal search vocabulary, internal step names and every class
 * identifier; `isPlain` also refuses anything shaped like code (snake_case, CamelCase classes, dotted paths, a stack
 * trace or an exception's name). The test that scans the UI's strings (tests/ui/test_repair_words.py) reads this
 * same list, so the rule and its check cannot drift. */
export const FORBIDDEN_TERMS = [
  "tournament", "entrant", "heat", "rule seed", "seed rule", "fallback", "fall back", "conformal",
  "search_ai", "traceback", "exception", "stack trace", "occ", "brep", "b-rep", "opencascade",
  ...Object.keys(PROBLEM_WORDS).filter((k) => k.includes("_")),
];

const CODE_SHAPED = [
  /\b[a-z]+_[a-z0-9_]+\b/,                 // snake_case identifiers and op names
  /\b[A-Z][a-z]+[A-Z][A-Za-z]+(Error|Exception)?\b/,   // ClassNames, ValueError
  /\b\w+\.\w+\.\w+\b/,                     // dotted module paths
  /File "[^"]+", line \d+/,                // a Python traceback frame
  /[{}<>]|=>|\(\)/,                        // code and markup
];

/** True when `text` is safe to put in front of the customer as written. */
export function isPlain(text, maxLen = 240) {
  const t = String(text || "").trim();
  if (!t || t.length > maxLen) return false;
  const low = t.toLowerCase();
  if (FORBIDDEN_TERMS.some((w) => new RegExp(`(^|[^a-z])${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^a-z]|$)`).test(low))) return false;
  return !CODE_SHAPED.some((re) => re.test(t));
}

/** `text` when it is plain, else `ownWords` (this module's own sentence). */
export function plainOr(text, ownWords) {
  return isPlain(text) ? String(text).trim() : ownWords;
}

/* ---------- the choice ---------- */

/** The three options of the geometry-check form, in order, default first. `key` is the dispatch's `repair_goal`. */
export const CHOICES = [
  { key: "meshing", label: "Repair + mesh",
    help: "We fix problems in your CAD, then mesh the repaired part." },
  { key: "standalone", label: "Repair CAD only",
    help: "We fix your CAD and give you back a repaired STEP file. No mesh." },
  { key: "off", label: "Mesh only",
    help: "We mesh your CAD as it is, without repairing it." },
];

/** The form's "skip repair" box: ticked, the run's `repair_goal` is "off" (no repair check, no repair). */
export const AS_UPLOADED = {
  label: "Mesh my file as uploaded (skip CAD repair)",
  help: "We will not check or change your CAD. If it has defects, meshing may fail.",
};

/** What a run that skipped repair says, in the lane, the report and the job's repair section. */
export const SKIPPED_LINE = "Repair skipped at your request; meshing your file as uploaded.";

/** A goal the backend or the intake set, as one of the three keys; anything else is the default. */
export function choiceKey(goal) {
  return CHOICES.some((c) => c.key === goal) ? goal : "meshing";
}

/** The label of a goal ("Repair CAD only"). */
export function choiceLabel(goal) {
  return CHOICES.find((c) => c.key === choiceKey(goal)).label;
}

/* ---------- the live lane ---------- */

/** The repair lane's steps, in the order a repair goes through them. */
export const STEPS = ["checking", "repairing", "broader_repair", "verifying", "done"];

/** Which step a `repair_progress` event is at. The contract names the field `stage`; the wire's `stage` is also the
 *  lane, so a build that moved it to `step` or `phase` is read too. "" when it names no step this build knows. */
export function stepOf(ev) {
  const e = ev || {};
  for (const k of ["step", "phase", "repair_stage", "stage"]) if (STEPS.includes(e[k])) return e[k];
  return "";
}

const num = (v) => (Number.isFinite(Number(v)) && v !== null && v !== "" ? Number(v) : null);

/** What one problem came to: fixed | not_fixed | left_as_is, or "" when the event does not say. */
export function resultOf(ev) {
  const r = String((ev || {}).result || (ev || {}).status || (ev || {}).outcome || "");
  return ["fixed", "not_fixed", "left_as_is"].includes(r) ? r : "";
}

/** The plain words for one problem's result. */
export const RESULT_WORDS = {
  fixed: "Fixed",
  not_fixed: "Couldn't fix this one",
  left_as_is: "Left as is",
};

const problems = (n) => `${n} problem${n === 1 ? "" : "s"}`;

/** The lane's standing "found" line: every problem found so far (the count the result will list), and how many of
 *  them a later check added. prod, 0057_00578564: the lane kept "Found 1 problem to fix" while the result said 5. */
export function foundWords(total, later = 0) {
  const t = num(total), l = num(later) || 0;
  if (t == null) return "";
  if (t === 0) return "No problems found in your CAD";
  return l > 0 && l < t ? `Found ${problems(t)} to fix — ${l} of them on a later check`
    : `Found ${problems(t)} to fix`;
}

/** The lane's line for one `repair_progress` event: {text, index, total, step, done, fixed, more}. Built from the
 *  typed fields; the event's own `text` is used only where the typed fields cannot say it and it passes `isPlain`.
 *  `more` is how many problems a later check added to the total (`problems_new`), null on a first look. */
export function progressLine(ev) {
  // the same fields arrive flat and, whole, under `progress` (PR 2's wire): either is read
  const nested = (ev && typeof ev.progress === "object" && ev.progress) || {};
  const e = { ...nested, ...(ev || {}) }, step = stepOf(ev) || stepOf(nested);
  const index = num(e.problem_index), total = num(e.problem_total);
  const fixed = num(e.problems_fixed ?? e.fixed);
  const more = step === "checking" ? num(e.problems_new) : null;
  const result = resultOf(e);
  let text = "";
  if (step === "checking") {
    text = total == null ? "Checking your CAD"
      : more != null ? (more > 0 ? `Found ${more} more problem${more === 1 ? "" : "s"}` : "Checked again: no new problems")
        : foundWords(total);
  } else if (step === "repairing") {
    const what = e.problem_type ? aProblem(e.problem_type) : "a problem";
    const where = index != null && total != null ? ` — problem ${index} of ${total}` : "";
    // NOT A PROBLEM'S TURN (no type, no number, no result) but a step the server names in plain words ("Lining up
    // parts that should touch"): said as it is, never "Repairing a problem" (slug crsv5ux, 29 Nov)
    const step = !e.problem_type && index == null && !result ? plainOr(e.text, "") : "";
    text = step ? step : result === "fixed" ? `Fixed ${what}${where}`
      : result ? `Couldn't fix ${what} — left as is${where}`
        : `Repairing ${what}${where}`;
  } else if (step === "broader_repair") {
    text = "Trying a broader repair";
  } else if (step === "verifying") {
    text = "Checking the repaired part";
  } else if (step === "done") {
    // a repair parked for a person ends on the server's own plain line saying so, never on "N of N fixed"
    text = isPlain(e.text) && /waiting for your review/i.test(String(e.text)) ? String(e.text).trim()
      : fixed != null && total != null ? `Repair finished: ${fixed} of ${total} fixed`
        : plainOr(e.text, "Repair finished");
  } else {
    text = plainOr(e.text, "");
  }
  return { text, index, total, step, done: step === "done", fixed, result, more };
}

/* ---------- the result ---------- */

/** How a problem's pin and trace row are marked: fixed | not_fixed | left_as_is (anything else is not_fixed). */
export function statusOf(p) {
  const s = String((p || {}).status || "");
  return ["fixed", "not_fixed", "left_as_is"].includes(s) ? s : "not_fixed";
}

/** The legend's words, in the order they are shown, with the CSS class each pin carries. */
export const LEGEND = [
  { key: "fixed", label: "Fixed" },
  { key: "not_fixed", label: "Not fixed" },
  { key: "left_as_is", label: "Left as is" },
];

/** Whether the repaired part meshes with Hexera's own mesher: true, false, or null when not known.
 *
 *  THE PRODUCT MESHER IS THE JUDGE (owner, 5 Dec 2026): a repair is judged against Hexera's own mesher, carried as
 *  `meshes_with_hexera`. A result stored before then has no such field but counts from a panel of meshing tools
 *  (`meshers_passing` / `meshers_total`, now deprecated and null on new results): it passes only when every tool
 *  passed, so a historic job still reads sensibly - in the new words. */
export function meshesWithHexera(r) {
  const res = r || {};
  if (typeof res.meshes_with_hexera === "boolean") return res.meshes_with_hexera;
  const mp = num(res.meshers_passing), mt = num(res.meshers_total);
  return mp == null || !mt ? null : mp >= mt;
}

export const MESHES_WORDS = "Meshes with Hexera";
export const NOT_MESHED_WORDS = "Didn't mesh with Hexera yet";

/** "Meshes with Hexera", "Didn't mesh with Hexera yet", or "" when nothing is known. When a mesh was in fact built
 *  from the repaired part (`meshed`, a repair-and-mesh run that passed) it meshes - never "didn't mesh" under a mesh
 *  that is ready; a repair-only run builds no mesh, whatever its `meshed` says. */
function meshesWords(r, { meshed = null } = {}) {
  if (meshed === true && (r || {}).choice !== "standalone") return MESHES_WORDS;
  const ok = meshesWithHexera(r);
  return ok === true ? MESHES_WORDS : ok === false ? NOT_MESHED_WORDS : "";
}

/** The lane's closing word on meshing: "Meshes with Hexera." or "Didn't mesh with Hexera yet.", else "". A repair
 *  waiting for review or not applied says nothing about meshing: the customer still has their original file. */
export function meshersLine(r, { meshed = false } = {}) {
  const res = r || {};
  if (res.waiting_for_review || res.applied === false) return "";
  const m = meshesWords(res, { meshed });
  return m ? `${m}.` : "";
}

/** The result's headline: {cls: pass|warn|fail|info, head, sub}, from the outcome and the choice.
 *
 *  THE TICK IS EARNED (prod, 0057_00578564: a green tick beside "CAD partly repaired. 3 of 5 problems fixed" on a part
 *  that did not mesh). `pass` - the only class drawn with a tick - is the outcome `repaired` with nothing left unfixed
 *  and the part not refused by Hexera's mesher (meshesWithHexera). Partly repaired, problems left, or a part that
 *  didn't mesh with Hexera is `warn`; nothing to repair is `info` (neutral, no tick); a repair that could not be done
 *  is `fail`. */
export function headlineOf(r, { hasFile = null, meshed = null } = {}) {
  const res = r || {}, probs = res.problems || [];
  // THE CUSTOMER SKIPPED REPAIR ("mesh my file as uploaded"): nothing was checked or changed, and the words say so
  if (res.choice === "off") return { cls: "info", head: "Repair skipped.", sub: SKIPPED_LINE };
  const total = probs.length, fixed = probs.filter((p) => statusOf(p) === "fixed").length;
  const only = res.choice === "standalone";
  // WHAT THE HEADLINE MAY CLAIM (slug crsv5ui, 26 Nov: a failed repair-only job said "Your repaired STEP file is
  // ready" with no file): a file only when one was delivered, a mesh only when the run passed
  // WHETHER IT MESHES WITH HEXERA, said after the count ("Meshes with Hexera." / "Didn't mesh with Hexera yet."),
  // nothing when not known; a part that didn't mesh never also claims a mesh was built from it
  const m = meshesWords(res, { meshed });
  const after = only ? (hasFile === false ? "No repaired file was kept." : "Your repaired STEP file is ready.")
    : (meshed === false || m === NOT_MESHED_WORDS ? "" : "The mesh was built from the repaired part.");
  const tail = `${m ? ` ${m}.` : ""}${after ? ` ${after}` : ""}`;
  const sentence = (s) => `${s}.${tail}`;
  // A REPAIR NOT APPLIED IS NOT A REPAIRED PART (slug crsv5ux, 29 Nov: a green tick and "CAD repaired. All 4 problems
  // fixed" over a change parked for review, with no file kept). Waiting for a person, or not applied at all: no tick,
  // and the words say the original is what the customer has.
  const done = total ? `${fixed} of ${total} problems fixed` : "The repair is ready";
  if (res.waiting_for_review && ["repaired", "partly_repaired"].includes(res.outcome)) {
    // the movement is the reason only when it IS past the threshold: a review can also come from a volume or size
    // change (said by the flags below the numbers), and then the words claim no movement reason
    const rt = reviewThresholdMm(res), mx = num(res.max_change_mm);
    const moved = mx != null && rt != null && mx > rt;
    return { cls: "warn", head: "Waiting for your review.",
      sub: (moved ? `${done}, but some changes are larger than we apply without your approval `
        + `(the largest change is ${mm(mx)}; ${reviewWords(rt)}). `
        : `${done}, but the repair needs your approval before we apply it. `)
        + "Your original file is unchanged until you approve it." };
  }
  if (res.applied === false && ["repaired", "partly_repaired"].includes(res.outcome)) {
    return { cls: "warn", head: "Repair not applied.",
      sub: `${done}, but the changes were not applied. Your original file is unchanged.` };
  }
  switch (res.outcome) {
    case "repaired": {
      const clear = fixed === total && m !== NOT_MESHED_WORDS;
      return { cls: clear ? "pass" : "warn", head: "CAD repaired.",
        sub: total ? sentence(`All ${problems(total)} fixed`) : tail.trim() };
    }
    case "partly_repaired":
      return { cls: "warn", head: "CAD partly repaired.", sub: sentence(`${fixed} of ${total} problems fixed`) };
    case "unchanged":
      return { cls: total ? "warn" : "info", head: total ? "CAD left as it was." : "No problems found.",
        // true of every run: one cancelled or failed built no mesh, and a simplified part was not meshed as it came
        sub: total ? "We found problems but changed nothing. The reasons are listed below."
          : "Your CAD needed no repair." };
    case "unrepairable":
      return { cls: "fail", head: "We couldn't repair this CAD.", sub: "The reasons are listed below. Your original file is unchanged." };
    default:
      return { cls: total && fixed < total ? "warn" : "info", head: "Repair finished.",
        sub: total ? `${fixed} of ${total} problems fixed.` : "No problems were found to fix." };
  }
}

const three = (v) => Number(Number(v).toPrecision(3)).toString();
const mm = (v) => `${three(v)} mm`;
const pct = (ratio) => {
  const d = (Number(ratio) - 1) * 100;
  if (!Number.isFinite(d)) return "";
  if (Math.abs(d) < 0.005) return "no change";
  return `${d > 0 ? "+" : ""}${Math.abs(d) < 1 ? d.toFixed(2) : d.toFixed(1)}%`;
};

/** "4 min 10 s" from seconds. */
export function secondsWords(s) {
  const t = Math.round(Number(s));
  if (!Number.isFinite(t) || t < 0) return "";
  if (t < 60) return `${t} s`;
  const m = Math.floor(t / 60), h = Math.floor(m / 60);
  if (h) return `${h} h ${m % 60} min`;
  return `${m} min${t % 60 ? ` ${t % 60} s` : ""}`;
}

/** Problems found and fixed, by plain type: [{type, name, found, fixed}], most found first. */
export function byType(r) {
  const out = new Map();
  for (const p of (r || {}).problems || []) {
    const name = problemName(p.type, p.type_text);
    const row = out.get(name) || { type: PROBLEM_WORDS[p.type] ? p.type : "unknown", typeText: p.type_text, name,
      found: 0, fixed: 0 };
    row.found += 1;
    if (statusOf(p) === "fixed") row.fixed += 1;
    out.set(name, row);
  }
  return [...out.values()].sort((a, b) => b.found - a.found);
}

/** The review threshold in mm: a change past it waits for a person's review. Read from `review_threshold_mm` (the
 *  API's section: the smaller of the run's auto-accept threshold and the allowance it judges changes against),
 *  else - an older section - from `allowed_change_mm`. Never a limit the repair may not pass. null when unknown. */
export function reviewThresholdMm(r) {
  const res = r || {};
  return num(res.review_threshold_mm) ?? num(res.allowed_change_mm);
}

/** "changes over 0.1 mm need your review" */
export function reviewWords(threshold) {
  return `changes over ${mm(threshold)} need your review`;
}

/** The key numbers: [{k, v, sub, bad}] - the same shape the mesh result's key numbers use. */
export function repairKeyNumbers(r) {
  const res = r || {}, probs = res.problems || [], out = [];
  const fixed = probs.filter((p) => statusOf(p) === "fixed").length;
  out.push({ k: "Problems fixed", v: `${fixed} of ${probs.length}`, bad: fixed < probs.length });
  // THE REVIEW THRESHOLD, NOT A CAP (owner, 29 Nov: the rigid movement limit is gone - any change that makes the
  // part clean may be delivered, and a change past the auto-accept threshold goes to a person). Not "bad" either.
  const mx = num(res.max_change_mm), rt = reviewThresholdMm(res);
  if (mx != null) out.push({ k: "Largest change", v: mm(mx), sub: rt != null ? reviewWords(rt) : "" });
  const vr = num(res.volume_ratio), sr = num(res.size_ratio);
  if (vr != null) out.push({ k: "Volume change", v: pct(vr) });
  if (sr != null) out.push({ k: "Size change", v: pct(sr) });
  const took = Number(res.seconds) >= 1 ? secondsWords(res.seconds) : "";
  if (took) out.push({ k: "Time", v: took });
  return out;
}

/** The flags the result raises, as plain sentences. A flag this build has no words for is shown only if plain. */
const FLAG_WORDS = {
  needs_review: "Some changes were larger than the automatic limit and needed your approval.",
  auto_accepted: "Larger changes were accepted automatically, as this run allowed.",
  volume_changed: "The part's volume changed noticeably. Check it before you use it.",
  size_changed: "The part's overall size changed noticeably. Check it before you use it.",
  gap_closed: "A gap between two surfaces was closed so the part could be meshed. Check it before you use it.",
  gap_opened: "Two surfaces that almost touched were moved apart so the part could be meshed. Check it before you use it.",
  bodies_merged: "Two touching parts were joined into one so the part could be meshed. Check it before you use it.",
  changes_significant: "Changes may be significant. Check the repaired part against your design before you use it.",
  change_over_allowed: "At least one face moved more than we accept without your review.",
  meshers_failing: "The repaired part didn't mesh with Hexera yet.",
  spend_capped: "The repair stopped early to stay within its time and cost limit.",
};
export function flagLines(r) {
  const res = r || {}, out = [];
  for (const f of res.flags || []) {
    const key = typeof f === "string" ? f : (f && (f.key || f.code)) || "";
    const own = FLAG_WORDS[key];
    if (own) out.push(own);
    else if (typeof f === "object" && f && isPlain(f.text)) out.push(String(f.text).trim());
    else if (isPlain(key)) out.push(key);
  }
  if ((res.auto_accepted || res.review_bypass) && !out.includes(FLAG_WORDS.auto_accepted)) out.push(FLAG_WORDS.auto_accepted);
  // WHICH REPAIR FINISHED THE JOB is the admin's to read (owner default 2026-11-26): a customer is not told
  // that a second method took over, and no flag for it is ever said here
  return out;
}

/** The repair's one-paragraph summary of what changed and why it is still the customer's part, or "" when there is
 *  none or it is not plain words. */
export function summaryParagraph(r) {
  const text = String((r || {}).summary || "").split(/\s+/).filter(Boolean).join(" ");
  // the paragraph's own limit (the server's, pipeline/repair_result.SUMMARY_MAX_CHARS), not a line's 240
  return isPlain(text, 900) ? text : "";
}

/** What we did for one problem, from its status, its change and its plain reason. */
function didWords(p) {
  const s = statusOf(p), ch = num(p.change_mm);
  const moved = ch != null && ch > 0 ? ` (faces moved up to ${mm(ch)})` : "";
  if (s === "fixed") return { did: `Repaired it${moved}`, result: "Fixed" };
  if (s === "left_as_is") return { did: "Left it as is", result: "Left as is" };
  return { did: "Tried to repair it", result: "Couldn't fix this one" };
}

/** The plain trace: one row per problem - problem -> what we did -> result, and the reason when it was not fixed.
 *  [{n, id, status, problem, did, result, reason}] */
export function traceRows(r) {
  return ((r || {}).problems || []).map((p, i) => {
    const s = statusOf(p), w = didWords(p);
    const own = s === "left_as_is" ? "it was safer to leave it than to change the part"
      : s === "not_fixed" ? "no repair we tried left the part free of problems" : "";
    // the server's reason may already start with the result ("Couldn't fix this one: ..."): said once, not twice
    const said = String(p.reason_text || "").replace(/^\s*(couldn['’]t fix this one|left as is|not fixed)\s*[:—-]\s*/i, "");
    const reason = s === "fixed" ? "" : plainOr(said, own);
    return { n: i + 1, id: String(p.id ?? i + 1), status: s, problem: problemName(p.type, p.type_text), did: w.did,
      result: w.result, reason };
  });
}

/** One trace row as a sentence, the way the list reads it ("Thin gap -> Repaired it -> Fixed"). */
export function traceSentence(row) {
  const head = row.problem.charAt(0).toUpperCase() + row.problem.slice(1);
  return row.status === "left_as_is" ? `${head} → left as is: ${row.reason}`
    : row.status === "not_fixed" ? `${head} → ${row.did} → ${row.result}: ${row.reason}`
      : `${head} → ${row.did} → ${row.result}`;
}

/** The deviation heatmap's legend: how far faces moved, against the review threshold. Nothing on it is a failure:
 *  there is no movement limit, and a change past the threshold only waits for the person's review. */
export function deviationLegend(r) {
  // the scale's mark is the REVIEW threshold (a change past it waits for a person), not a limit
  const res = r || {}, al = reviewThresholdMm(res), mx = num(res.max_change_mm);
  return { title: "How far faces moved", top: al != null ? Math.max(al, mx || 0) : mx || 0, allowed: al,
    markText: al != null ? mm(al) : "", reviewText: al != null ? reviewWords(al) : "",
    maxText: mx != null ? `largest ${mm(mx)}` : "" };
}

/** The repair view's two switches: their labels, and why one cannot be used, said under it in words. */
export const VIEW_SWITCHES = {
  part: { label: "Which part", after: "Repaired", before: "Original" },
  colour: { label: "Colour", pins: "Problems", dev: "How far faces moved" },
};

/** Why each side of "Which part" cannot be shown, from what the view was handed: {after, before}, "" for a side that
 *  can. `kept` is true when the run said it produced no repaired file (the part was kept as it was). */
export function partSwitchWords({ original = false, repaired = false, kept = false } = {}) {
  return {
    after: repaired ? "" : kept ? "Nothing was changed, so there is no repaired part to show."
      : "The repaired part wasn't saved with this run's view.",
    before: original ? "" : "The original part wasn't saved with this run's view.",
  };
}

/** Why "How far faces moved" cannot be shown; "" when it can. */
export function deviationSwitchWords({ repaired = false, measured = false } = {}) {
  if (repaired && measured) return "";
  if (!repaired) return "There is no repaired part to compare with your original.";
  return "How far faces moved wasn't measured for this run.";
}

/* ---------- a repair change waiting for approval ---------- */

/* THE REVIEW OF A WAITING CHANGE (CRS v5 beta, Decision 2, review row). The repair fixed the part, but a change is larger
   than we apply without the customer's say: the review's items (origin "change_review", pipeline/repair_result.py) are
   changes to approve or refuse, not defects the rules were unsure about, and the review screen says so in these words. */
export const CHANGE_ORIGIN = "change_review";

/** Whether every item of a review is a repair change waiting for approval (never a mix with unsure defects). */
export function isChangeReview(review) {
  const items = ((review || {}).groups || []).flatMap((g) => g.items || []);
  return items.length > 0 && items.every((i) => i.origin === CHANGE_ORIGIN);
}

/** The words of a change review, in one place. */
export const CHANGE_WORDS = {
  title: "Review the changes to your part",
  parked: "Some fixes change your part more than we apply without your approval. Your original file is unchanged "
    + "until you review them.",
  open: "Review the changes",
  approve: "Approve this change",
  keep: "Keep my original",
  finish: "Finish review",
  item: "Approving keeps this change in your repaired file.",
  part: "the whole part",
  done: "Approve every change to get your repaired file. If you keep your original for any change, none of them is "
    + "applied and your file stays as it was.",
};

/** The words of the screen after a sample of like changes: one answer for the rest is an approval or a refusal, never
 *  a request for a new fix (the defect review's "Fix all … the same way" / "Leave the rest"). */
export function changeGroupWords(n) {
  const rest = n === 1 ? "the other change" : `the other ${n} changes`;
  return {
    heading: n === 1 ? "1 more change like these" : `${n} more changes like these`,
    lead: "Those were examples. If the rest are the same, one answer covers them.",
    approveRest: `Approve ${rest}`,
    keepRest: `Keep my original for ${rest}`,
    kept: "You kept your original for every example, so the one answer on offer for the rest is the same.",
    paired: "These changes come in pairs, so each one needs its own answer.",
  };
}

/** What the run says once a change review is finished: what happens next, from the answers given. Any change kept as
 *  it was keeps the whole file as it was (pipeline/repair_result.accepted_by_person: never "some means all"). */
export function changeRunSaid(groups) {
  const items = (groups || []).flatMap((g) => g.items || []);
  return items.length && items.every((i) => i.state === "accepted")
    ? "Applying the changes you approved. Your repaired STEP will be ready when the repair finishes."
    : "Keeping your original file: the changes were not applied. The repair report will say what we found.";
}

/* ---------- the deliverables ---------- */

/** The repair's files, in the order a customer uses them, with the name the list shows. Any other type belongs to
 *  another panel. `returned_cad` is the customer's own STEP handed back unchanged; `mesh_hints` the sizing sidecar. */
export const REPAIR_FILES = [
  ["repaired_cad", "Repaired STEP"],
  ["returned_cad", "Your STEP, unchanged"],
  ["original_cad", "Original STEP"],
  ["repair_report_html", "Repair report (HTML)"],
  ["repair_report", "Repair report (JSON)"],
  ["mesh_hints", "Mesh hints"],
];
export function repairFiles(files) {
  const have = (files || []).filter((f) => f && REPAIR_FILES.some(([t]) => t === f.type));
  return REPAIR_FILES.flatMap(([t, name]) => have.filter((f) => f.type === t).map((f) => ({ ...f, name })));
}
