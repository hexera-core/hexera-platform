// Responsibility: The size-type measures the workspace adds to "Colour by", in the words the user reads, and what
// the payload says about each (is it there, its limit, which way is worse).
// Boundaries: reads the viewer payload only (contract workspace-v1, 8.6). Draws nothing.

/* The order is the order of the Colour by line. Words: "y+ estimate", never "y+" alone - the value comes from the
   flow speed Opus set, not from a solve. */
export const MEASURES = [
  // size comes in the mesh's own unit (FEA solids are often in metres): its unit is read from the payload
  { key: "size", label: "Cell size", unit: null },
  { key: "first_layer_mm", label: "First layer", unit: "mm" },
  { key: "y_plus_est", label: "y+ estimate", unit: "" },
  { key: "layers", label: "Layers", unit: "", integer: true },
  { key: "cad_gap_mm", label: "Distance to CAD", unit: "mm" },
];

export const MEASURE_BY_KEY = Object.fromEntries(MEASURES.map((m) => [m.key, m]));

/** The payload's own metadata for a measure, or null. The surface and grid-surface routes merge the workspace
 *  measures into `metrics`; the viewer's older payload keeps them apart in `workspace_metrics`. */
export function metricMeta(surf, key) {
  const qf = surf && surf.quality_fields;
  if (!qf) return null;
  return (qf.metrics && qf.metrics[key]) || (qf.workspace_metrics && qf.workspace_metrics[key]) || null;
}

/** Every measure description the payload carries, the merged `metrics` first. */
export function allMetrics(surf) {
  const qf = surf && surf.quality_fields;
  return { ...((qf && qf.workspace_metrics) || {}), ...((qf && qf.metrics) || {}) };
}

/** The measure is listed only when the build has it: its metadata says size-type and some patch carries its array. */
export function hasMeasure(surf, key) {
  const md = metricMeta(surf, key);
  if (!md) return false;
  if (md.family && md.family !== "size") return false;
  // a measure the viewer lists itself (in metrics, with a limit) stays the viewer's: never a second row for it
  const own = surf.quality_fields.metrics && surf.quality_fields.metrics[key];
  if (own && typeof own.limit === "number") return false;
  const pats = surf.quality_fields.patches || {};
  return Object.values(pats).some((p) => p && typeof p[key + "_b64"] === "string" && p[key + "_b64"].length > 0);
}

/** The limit for this measure, if one was set ({ limit, low }); low = smaller is worse (a floor). */
export function limitOf(surf, key) {
  const md = metricMeta(surf, key);
  if (!md || typeof md.limit !== "number" || !Number.isFinite(md.limit)) return { limit: null, low: false };
  return { limit: md.limit, low: !!md.low };
}

/* Length units shown in mm, so every length the workspace shows reads the same way. */
const TO_MM = { m: 1000, cm: 10, mm: 1, um: 0.001, "\u00b5m": 0.001, "\u03bcm": 0.001 };

/** How a measure's raw values are shown: { unit, scale } (shown value = raw x scale). A known length unit becomes
 *  mm; any other unit is kept as it is; a measure with no unit in the record shows bare numbers. */
export function displayUnit(key, rawUnit) {
  const fixed = MEASURE_BY_KEY[key] && MEASURE_BY_KEY[key].unit;
  if (typeof fixed === "string") return { unit: fixed, scale: 1 };
  const u = typeof rawUnit === "string" ? rawUnit.trim() : "";
  const k = u.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(TO_MM, k)) return { unit: "mm", scale: TO_MM[k] };
  return { unit: u, scale: 1 };
}

/** Raw values in the shown unit (the same array when nothing changes). */
export function scaled(values, scale) {
  if (!values || scale === 1) return values;
  const out = new Float32Array(values.length);
  for (let i = 0; i < values.length; i++) out[i] = values[i] * scale;
  return out;
}

/** The measure's words for this payload: our label, the shown unit and scale, integer or not; the limit in the
 *  shown unit. */
export function describe(surf, key) {
  const d = MEASURE_BY_KEY[key] || { key, label: key, unit: null };
  const md = metricMeta(surf, key) || {};
  const { unit, scale } = displayUnit(key, md.unit);
  const lim = limitOf(surf, key);
  return { ...d, unit, scale, limit: lim.limit === null ? null : lim.limit * scale, low: lim.low };
}
