// Responsibility: Read one build's grid payload (the /surface shape, contract 8.6) into what a compare cell draws:
// the patches' points and polygons, one value per drawn face for a measure, and the measures the build has.
// Boundaries: pure decoding; no vtk, no DOM. Face order is patch order, then the patch's own polygon order - the same
// order the viewer's values() uses.

import { displayUnit, allMetrics } from "../measures/defs.js";

function b64u8(b) { const bin = atob(b), n = bin.length, u = new Uint8Array(n); for (let i = 0; i < n; i++) u[i] = bin.charCodeAt(i); return u; }
const b64f32 = (b) => new Float32Array(b64u8(b).buffer);
const b64u32 = (b) => new Uint32Array(b64u8(b).buffer);

/** The patches of a payload, decoded: [{ name, type, pts, polys, nCells }]. A patch that will not decode is skipped. */
export function decodePatches(surf) {
  const out = [];
  ((surf && surf.patches) || []).forEach((p) => {
    try {
      let pts, polys, nCells = 0;
      if (p.polys_b64) {
        pts = b64f32(p.points_b64); polys = b64u32(p.polys_b64);
        for (let q = 0; q < polys.length; q += polys[q] + 1) nCells++;
      } else if (p.positions_b64) {
        pts = b64f32(p.positions_b64); nCells = pts.length / 9;
        polys = new Uint32Array(nCells * 4);
        for (let t = 0; t < nCells; t++) { polys[t * 4] = 3; polys[t * 4 + 1] = t * 3; polys[t * 4 + 2] = t * 3 + 1; polys[t * 4 + 3] = t * 3 + 2; }
      } else return;
      out.push({ name: String(p.name || ""), type: String(p.type || ""), pts, polys, nCells });
    } catch (e) { console.warn("compare: a patch did not decode", p && p.name, e); }
  });
  return out;
}

/** One value per drawn face for measure m (NaN where a patch has none), or null when no patch has it. */
export function faceValues(surf, patches, m) {
  const qf = surf && surf.quality_fields;
  if (!qf || !qf.patches) return null;
  const total = patches.reduce((s, p) => s + p.nCells, 0);
  const out = new Float32Array(total).fill(NaN);
  let off = 0, any = false;
  patches.forEach((p) => {
    const q = qf.patches[p.name];
    const b = q && q[m + "_b64"];
    if (b) {
      const a = b64f32(b);
      if (a.length === p.nCells) { out.set(a, off); any = true; }
    }
    off += p.nCells;
  });
  return any ? out : null;
}

const cap = (s) => String(s || "").replace(/^./, (c) => c.toUpperCase());
const SIZE_WORDS = { size: "Cell size", first_layer_mm: "First layer", y_plus_est: "y+ estimate", layers: "Layers", cad_gap_mm: "Distance to CAD" };

/** The measures a payload carries: [{ key, label, family, unit, limit, low, best, floor, max, scale_to }]. */
export function measuresOf(surf) {
  const md = allMetrics(surf);
  return Object.keys(md).map((k) => {
    const m = md[k] || {};
    const family = m.family === "size" || SIZE_WORDS[k] ? "size" : "shape";
    // size measures are shown in mm whatever unit the mesh is in (values are scaled where they are read)
    const shown = family === "size" ? displayUnit(k, m.unit) : { unit: typeof m.unit === "string" ? m.unit.trim() : "", scale: 1 };
    return {
      key: k, family,
      label: SIZE_WORDS[k] || cap(m.label || k),
      unit: shown.unit, scale: shown.scale,
      limit: typeof m.limit === "number" && Number.isFinite(m.limit) ? m.limit * shown.scale : null,
      low: !!m.low, best: typeof m.best === "number" ? m.best : null,
      floor: typeof m.floor === "number" ? m.floor : 0,
      max: typeof m.max === "number" ? m.max * shown.scale : null,
      min: typeof m.min === "number" ? m.min * shown.scale : null,
      scale_to: typeof m.scale_to === "number" ? m.scale_to : 0,
    };
  }).filter((m) => m.family === "size" || m.limit !== null);
}

/** The worst value of a measure on the drawn faces: the smallest when lower is worse, else the largest. */
export function worstOf(values, low) {
  if (!values) return null;
  let w = null;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (!Number.isFinite(v)) continue;
    if (w === null || (low ? v < w : v > w)) w = v;
  }
  return w;
}
