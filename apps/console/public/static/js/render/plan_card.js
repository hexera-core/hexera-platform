// Responsibility: The plan card's mesh rows in plain words (what the mesh is made of, how fine, how many) and which of
//   the card's checks a user can act on.
// Boundaries: pure - the brief (application/intake_brief.build_brief) in, rows out; no DOM, no network.
// Collaborates with: render/stage.js (Stage.brief draws the card), render/run_progress.js (countWords).
import { countWords } from "./run_progress.js";

/* THE CHECKS THAT ARE PLUMBING, not the user's plan (live walk 3 Dec, A2 / R-17: "Dimensionality 3D is supported",
   "Submission authorized for dispatch"): shown only when they did not pass. The submission is never a line of the
   plan - before Proceed it is always "not yet". */
const INTERNAL = new Set(["requirements_captured", "dimensionality_known", "boundary_names_unique"]);

/** The card's checks worth a line: [{label, status, detail}]. A boundary check that passed is said by the boundary
 *  rows themselves, so it goes too when the card lists them. */
export function cardChecks(b = {}) {
  const listed = (b.boundary_assignments || []).length > 0;
  return (b.checks || []).filter((c) => {
    if (c.id === "submission_authorized") return false;
    if (c.status !== "pass") return true;
    return !(INTERNAL.has(c.id) || (listed && c.id === "boundary_roles_valid"));
  });
}

const mm = (v) => `${Number(Number(v).toPrecision(3))} mm`;

/* AN FEA SOLID'S ELEMENTS from its order, when the plan does not name them: the solid routes mesh tetrahedra */
const TET_ORDER = { 1: "Tetrahedra, 4-node (first order)", 2: "Tetrahedra, 10-node (second order)" };

/** The mesh rows of the plan card: [[label, value]] - the elements, the base size, the finest size and the planned
 *  count, each only when the brief carries it. The plan comes from the server with the card (`b.mesh_plan`:
 *  {elements, base_size_mm, base_size_why, finest_size_mm, planned, noun}); an FEA solid's elements are read from its
 *  element order when the plan does not say them. */
export function planRows(b = {}) {
  const p = (b && b.mesh_plan) || {};
  const out = [];
  // THE AI MESH ENGINEER'S PLAN (an FEA solid, addendum 1): its own words, as targets - no estimate of ours beside it
  if (p.engineer) return p.plan ? [["Plan", String(p.plan)]] : [];
  const order = Number((b.engine_params || {}).element_order);
  const solidFea = b.purpose === "structural" && !b.mesh_as;
  const elements = p.elements || (solidFea && TET_ORDER[order]) || "";
  if (elements) out.push(["Elements", String(elements)]);
  if (Number(p.base_size_mm) > 0)
    out.push(["Base size", mm(p.base_size_mm) + (p.base_size_why ? `: ${p.base_size_why}` : "")]);
  if (Number(p.finest_size_mm) > 0) out.push(["Finest size", mm(p.finest_size_mm)]);
  if (Number(p.planned) > 0)
    out.push(["Planned", `about ${countWords(Number(p.planned))} ${p.noun || (b.purpose === "structural" ? "elements" : "cells")}`]);
  /* PLAN-fea-45: the walls the size typed holds under 2 elements through - a warning before Proceed */
  if (p.thin_walls) out.push(["Thin walls", String(p.thin_walls)]);
  return out;
}
