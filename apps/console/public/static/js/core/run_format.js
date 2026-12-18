// Responsibility: THE ONE FORMAT of the run box, for every route and every mesher (owner, 6 Dec: "for every route and
// mesher it's something different"). Owns: the five steps "Creating the mesh" always shows, which narration kind feeds
// which step, the one caption a progress bar carries, the words a route counts in, and the fixed facts each finished
// section shows. Boundaries: pure - no DOM. render/stage.js draws what this decides; contracts/narration.py (STAGES)
// gives every mesher stage the kind this table reads, so a new mesher maps here by its kinds, never by its name.
import { fmtDur } from "./format.js";

/* THE FIVE STEPS of "Creating the mesh", the same names on every route whatever the mesher does underneath.
 * `cfd`: only a flow mesh has boundary layers; elsewhere the step is left out. */
export const BUILD_STEPS = [
  { key: "ready", title: "Getting the machine ready" },
  { key: "surface", title: "Meshing the surface" },
  { key: "volume", title: "Filling the volume" },
  { key: "layers", title: "Boundary layers", cfd: true },
  { key: "improve", title: "Improving the {noun}" },
];
export const BUILD_KEYS = BUILD_STEPS.map((s) => s.key);

/* WHICH STEP A MESHER'S WORK IS, by the narration kind its stage carries (contracts/narration.STAGES). "plan" and
 * "say" are not steps: a plan line inside the build is a new attempt (see isNewTry) or the step running on. */
export const KIND_STEP = { machine: "ready", read: "surface", measure: "surface", refine: "surface",
                           fill: "volume", layer: "layers", check: "improve", export: "improve" };

/** The step a narrate event moves the build to, or "" when it moves nothing. */
export function stepOf(ev) { return KIND_STEP[String((ev && ev.kind) || "")] || ""; }

/** A step's title in the route's own word: "Improving the cells" on a flow mesh, "...the elements" elsewhere. */
export function stepTitle(key, noun = "elements") {
  const s = BUILD_STEPS.find((x) => x.key === key);
  return s ? s.title.replace("{noun}", noun === "cells" ? "cells" : "elements") : "";
}

/** THE NEW-ATTEMPT SIGNAL inside one build: a narrate step counted in attempts (contracts/narration.atry) - its text is
 *  the plain reason and what happens next, its `n` which attempt starts. */
export function isNewTry(ev) {
  return !!ev && ev.type !== "attempt" && String(ev.unit || "") === "attempts" && Number(ev.n) >= 2;
}

/** A PASS MENDED IN PLACE (contracts/narration.amended): a build line in this unit, said under the attempt's steps. */
export function isMended(ev) { return !!ev && String(ev.unit || "") === "mended"; }

/** The heading of an attempt: "Attempt 2 of 3", or "Attempt 2" when the run does not know how many it may make. */
export function attemptHeading(k, of) {
  const t = Number(of);
  return `Attempt ${k}` + (Number.isFinite(t) && t >= k ? ` of ${t}` : "");
}

/** "1.2M", "850k", "4,200" - a count read at a glance. */
export function countWords(n) {
  const v = Math.round(Number(n) || 0);
  if (v >= 1e6) return `${(v / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
  if (v >= 1e4) return `${Math.round(v / 1000)}k`;
  return v.toLocaleString("en-GB");
}

/** A step's time as the row says it ("42 s", "3 min 10 s"); a step that has only just begun reads "0 s". */
export function elapsedWords(seconds) { return fmtDur(Math.max(0, Number(seconds) || 0) * 1000) || "0 s"; }

/** The unit a count is said in: a mesh's count in the route's own word, anything else as the run named it. */
export function unitWords(unit, noun = "elements") {
  const u = String(unit || "").trim();
  if (!u || /^(cells|elements|shell elements)$/.test(u)) return noun === "cells" ? "cells" : "elements";
  return u;
}

const lower = (t) => t.charAt(0).toLowerCase() + t.slice(1);
const clean = (t) => String(t || "").trim().replace(/[.…]+$/, "").replace(/\s+·\s+\d+\s*min$/, "");

/** THE ONE CAPTION under the one bar: `<doing> · <n> of [about] <total> <unit> · <elapsed>` with a filling bar when both
 *  numbers are known and the count is within its total; otherwise `Still <doing> · <elapsed>` over a moving bar.
 *  {text, frac} - `frac` null for the moving bar. */
export function caption({ doing, n, of, unit, noun, elapsed }) {
  const what = clean(doing) || "Working";
  const t = elapsedWords(elapsed);
  const k = Number(n), tot = Number(of);
  if (n != null && Number.isFinite(k) && k >= 0 && Number.isFinite(tot) && tot > 0 && k <= tot) {
    // a mesh's own count is measured against its plan, an estimate: "of about 1.9M cells"; anything else is exact
    const about = /^(cells|elements|shell elements)$/.test(String(unit || "").trim()) ? "about " : "";
    return { text: `${what} · ${countWords(k)} of ${about}${countWords(tot)} ${unitWords(unit, noun)} · ${t}`,
             frac: k / tot };
  }
  // "Still" goes before work being done ("Still filling the volume"), never before a result ("First mesh done: ...")
  const act = what.replace(/^Still\s+/i, "");
  if (!/^[A-Z][a-z]+ing\b/.test(act)) return { text: `${act} · ${t}`, frac: null };
  return { text: `Still ${lower(act)} · ${t}`, frac: null };
}

/** What each section says while it runs, when the run has not said something more exact. */
export const RUNNING = {
  repair: "Checking your CAD",
  engine: "Choosing the engine",
  design: "Designing the mesh",
  build: "Getting the machine ready",
  review: "Running the checks",
};

/* THE DESIGN'S FOUR FACTS, always these four and in this order: element type, base size and why, the finest size and
 * where, the planned count and the machine. Each is read from the design receipt's labelled rows
 * (contracts/mesh_design) or, on a route that says its design as lines, from those lines. */
const DESIGN_SLOTS = [
  { key: "element", label: /^(element|elements|element type|cells?)$/i,
    said: /\b(tetrahedra|hexahedra|hex-dominant|polyhedra|quads?|triangles|shell elements|cubes?)\b/i },
  { key: "base", label: /^base( size)?$/i, said: /^Base (size|cells)\b/i },
  { key: "finest", label: /^(finest|walls|hot spots|rounds|smallest)$/i, said: /\bfinest\b|refined down to|first layer/i },
  { key: "planned", label: /^(size|planned)$/i, said: /\bplanned\b|^I expect about\b|\bup to [\d.,]+[kM]? cells\b/i },
];

/** The finest size a line names, in mm, to keep the smallest of several "finest" rows ("the finest 0.296 mm"). */
function finestMm(t) {
  const m = String(t).match(/finest\s+(?:about\s+)?([\d.]+)\s*(mm|m)\b/i) || String(t).match(/([\d.]+)\s*(mm|m)\b/i);
  return m ? Number(m[1]) * (m[2].toLowerCase() === "m" ? 1000 : 1) : Infinity;
}

/** THE DESIGN SECTION'S FACTS: {facts: [4 or fewer lines, in slot order], more: [every other line]}. `rows` are the
 *  design receipt's rows ({label, why|value}), `said` the design's own lines in the order they came, `machine` the
 *  machine sentence ("Meshing on a faster machine (16 cores)") or "". Nothing is reworded except the machine, which
 *  joins the planned count ("About 1M elements planned · on a faster machine (16 cores)"). */
export function designFacts(rows, said, machine) {
  const lines = [];
  (rows || []).forEach((r) => { const t = String(r.why || r.value || "").trim(); if (t) lines.push({ label: String(r.label || ""), t }); });
  (said || []).forEach((t) => { if (t && !lines.some((l) => l.t === t)) lines.push({ label: "", t }); });
  const slot = {};
  const used = new Set();
  for (const s of DESIGN_SLOTS) {
    let pick = null;
    lines.forEach((l, i) => {
      if (used.has(i)) return;
      const hit = l.label ? s.label.test(l.label) : s.said.test(l.t);
      if (!hit) return;
      if (!pick || (s.key === "finest" && finestMm(l.t) < finestMm(lines[pick.i].t))) pick = { i };
    });
    if (pick) { slot[s.key] = lines[pick.i].t; used.add(pick.i); }
  }
  // a CFD design line that says the base AND the finest ("Base cells about 20 mm across, refined down to about 1.2 mm
  // at the walls") fills both slots once
  if (slot.base && !slot.finest && /refined down to/i.test(slot.base)) {
    const [a, b] = slot.base.split(/,\s*(?=refined down to)/i);
    slot.base = a.replace(/[.,]?$/, ".");
    slot.finest = b ? b.charAt(0).toUpperCase() + b.slice(1) : "";
  }
  const m = String(machine || "").trim().replace(/^Meshing on\s+/i, "on ");
  if (m) slot.planned = slot.planned ? `${slot.planned.replace(/\.$/, "")} · ${m}` : `Meshing ${m}`;
  const facts = DESIGN_SLOTS.map((s) => slot[s.key]).filter(Boolean);
  const more = lines.filter((_, i) => !used.has(i)).map((l) => l.t).filter((t) => !facts.includes(t));
  return { facts, more };
}

/* THE ENGINES' PLAIN LABELS, by the id a "meshing" event carries - the same words as contracts/display_names
 * (ENGINE_LABELS), so an id never reaches the card. */
const ENGINE_LABELS = {
  bodyfit: "Hex core (wall layers + cube core)", cfmesh: "Cube mesh (even layer along the wall)",
  gmsh: "Tetrahedral or shell mesh", ftetwild: "Tetrahedral or shell mesh", netgen: "Tetrahedral mesh with wall layers",
  snappy: "Cube mesh (cut and snapped to the wall)", snappyhexmesh: "Cube mesh (cut and snapped to the wall)",
  snappy_multiregion: "Cube mesh, one per region", snapgrid: "Cube mesh, one per part (thermal model)",
};

/** An engine as the card names it: its plain label for a known id, a label already in words ("Cube mesh ...") as it
 *  is, else "" - an id or an internal name ("hex core") is never shown. */
export function engineLabel(engine) {
  const t = String(engine || "").trim();
  if (ENGINE_LABELS[t.toLowerCase()]) return ENGINE_LABELS[t.toLowerCase()];
  return /^[A-Z]/.test(t) && /\s/.test(t) ? t : "";
}

/** THE CAD CHECK'S RESULT as its own row says it: "Nothing to fix", "Repaired 3 defects: closed 2 gaps". */
export function cadWords(check) {
  const t = String(check || "").trim().replace(/^The repair check found\s+/i, "");
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** THE ENGINE SECTION'S FACTS: the engine in plain words and why (one sentence).
 *  `engine` is the backend's "Mesh engine: <what it builds> - <why>" line (or the engine's name alone). */
export function engineFacts(engine) {
  const t = String(engine || "").trim().replace(/^Mesh engine:\s*/, "");
  const cut = t.indexOf(" - ");
  const name = cut > 0 ? t.slice(0, cut) : t;
  const why = cut > 0 ? t.slice(cut + 3).trim() : "";
  const out = [];
  if (name) out.push(name);
  if (why) out.push(`Why: ${why.replace(/\.$/, "")}.`);
  return out;
}

/** THE REVIEW SECTION'S VERDICT, in three words at most: Passed, Passed with notes, or Not delivered. */
export function verdictWords(data) {
  const d = data || {};
  if (!d.pass) return d.cancelled ? "Cancelled" : "Not delivered";
  const o = String(d.reviewOutcome || "");
  return o && o !== "passed" ? "Passed with notes" : "Passed";
}
