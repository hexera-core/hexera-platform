// Responsibility: The plots a part starts with when nobody has asked for one: picked from the settings that changed
//                 between its finished builds and the numbers its checks set limits on. Two, three at most.
// Boundaries: pure: the part's fields and builds in, plot specs out. The Plot window decides when to use them; a plot
//             Opus or the user made always comes first.
export const STARTER_MAX = 3;
/* among numbers that have a limit, the ones a mesh is judged by first */
const FIRST_Y = ["worst_shape", "cells", "layer_cover_pct"];
const LAYER_X = ["first_layer_mm", "layers"];

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/** The builds that finished with numbers recorded. */
export function finishedBuilds(recs) {
  return (Array.isArray(recs) ? recs : [])
    .filter((b) => b && b.status !== "building" && b.facts && Object.keys(b.facts).length);
}

/** How many builds have finished, numbers or not (what the empty line counts). */
export function finishedCount(recs) {
  return (Array.isArray(recs) ? recs : []).filter((b) => b && b.status !== "building").length;
}

export function starterSpecs(fields, recs) {
  const done = finishedBuilds(recs);
  if (done.length < 2 || !Array.isArray(fields) || !fields.length) return [];
  const has = (k) => done.filter((b) => isNum(b.facts[k]));
  const kinds = (k) => new Set(has(k).map((b) => b.facts[k])).size;

  // the settings that changed, the one with the most values first
  const changed = fields.map((f, i) => ({ f, i, n: f.kind === "setting" && has(f.key).length >= 2 ? kinds(f.key) : 0 }))
    .filter((s) => s.n >= 2).sort((a, b) => b.n - a.n || a.i - b.i).map((s) => s.f.key);

  if (!changed.length) {
    // the same settings built again: how the shape spread differs is what there is to see
    const two = done.map((b) => b.number).filter(Number.isInteger).sort((a, b) => b - a).slice(0, 2);
    return two.length === 2 ? [{ kind: "histogram", builds: two.sort((a, b) => a - b), checks: true }] : [];
  }

  // numbers measured on at least two builds; those with a limit first, then the ones a mesh is judged by first
  const limited = new Set();
  done.forEach((b) => (b.checks || []).forEach((c) => { if (c && c.field) limited.add(c.field); }));
  const order = (k) => (FIRST_Y.includes(k) ? FIRST_Y.indexOf(k) : FIRST_Y.length);
  const ys = fields.map((f, i) => ({ f, i })).filter(({ f }) => f.kind === "measure" && has(f.key).length >= 2)
    .sort((a, b) => (limited.has(b.f.key) - limited.has(a.f.key)) || order(a.f.key) - order(b.f.key) || a.i - b.i)
    .map(({ f }) => f.key);
  if (!ys.length) return [];

  const x = changed[0];
  const colour = changed[1] || null;
  const kind = colour ? "scatter" : "line";
  const out = ys.slice(0, 2).map((y) => ({ kind, x, y, colour_by: colour, checks: true }));

  // the layers were tried too: how well they cover the walls, against the setting that sets them
  const lx = LAYER_X.find((k) => changed.includes(k) && k !== x);
  if (lx && ys.includes("layer_cover_pct") && !out.some((s) => s.y === "layer_cover_pct"))
    out.push({ kind: "scatter", x: lx, y: "layer_cover_pct", colour_by: null, checks: true });
  return out.slice(0, STARTER_MAX);
}
