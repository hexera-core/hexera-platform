// Responsibility: Say the goal loop's records in plain words: a field's name and value, an aim, a limit, a range, a
//                 budget, an age and a status word with its colour role. Shared by the study and version screens.
// Boundaries: pure functions of their arguments (and the clock passed in); no DOM, no network. Every number said here
//             is one the record carries: nothing is estimated, rounded to a new meaning or filled in.

const UNIT_TAIL = { _mm: "mm", _pct: "%", _s: "s", _deg: "°" };

/** A field's label and unit from the part's `/fields` list, else read from its key ("base_size_mm" -> "Base size",
 *  "mm"). The key is never shown as it is. */
export function fieldInfo(key, fields) {
  const k = String(key || "");
  const f = fields && fields.get ? fields.get(k) : null;
  if (f && f.label) return { key: k, label: String(f.label), unit: f.unit || "", better: f.better || null, kind: f.kind || null };
  let base = k, unit = "";
  for (const [tail, u] of Object.entries(UNIT_TAIL)) {
    if (base.endsWith(tail)) { base = base.slice(0, -tail.length); unit = u; break; }
  }
  if (base === "y_plus_est_max") return { key: k, label: "y+ estimate", unit: "", better: "low" };
  if (base === "y_plus_est") return { key: k, label: "y+ estimate", unit: "", better: "low" };
  const words = base.replace(/_/g, " ").trim();
  return { key: k, label: words ? words.charAt(0).toUpperCase() + words.slice(1) : "", unit, better: null };
}

/** "3.4 M", "870 k", "12,400": a count short enough for a row. */
export function countWords(n) {
  const v = Number(n);
  if (!isFinite(v)) return "";
  if (Math.abs(v) >= 1e6) return `${trim((v / 1e6).toFixed(Math.abs(v) >= 1e7 ? 0 : 1))} M`;
  if (Math.abs(v) >= 1e5) return `${Math.round(v / 1e3)} k`;
  return Math.round(v).toLocaleString("en-US");
}

const trim = (s) => String(s).replace(/\.0+$/, "").replace(/(\.\d*?)0+$/, "$1");
const COUNT_KEYS = /(^|_)(cells|nodes|elements|faces)($|_)/;
// whole counts that are never shape values: cells across a gap, layers
const WHOLE_KEYS = /(^|_)(across|layers|count|n)($|_)/;
// settings Opus varies keep their own form ("1.25 → 1.2", "4 mm")
const SETTING_KEYS = /(^|_)(growth|ratio|base_size|size|layers)($|_)/;

/** A number as a row says it: counts as "3.4 M"; a shape value (a measure with no unit, under 10) with two decimals,
 *  "0.20"; others to three figures, with the unit. "" when absent. */
export function valueWords(key, v, fields) {
  if (v === null || v === undefined || v === "") return "";
  if (typeof v !== "number") return String(v);
  const { unit, kind } = fieldInfo(key, fields);
  const k = String(key);
  const shape = !unit && kind !== "setting" && !COUNT_KEYS.test(k) && !WHOLE_KEYS.test(k)
    && !(kind !== "measure" && SETTING_KEYS.test(k)) && Math.abs(v) < 10;
  let r;
  if (shape) r = v.toFixed(2);
  else if (COUNT_KEYS.test(k) && Math.abs(v) >= 1e5) r = countWords(v);
  else if (Math.abs(v) >= 1000) r = Math.round(v).toLocaleString("en-US");
  else if (Math.abs(v) >= 100) r = String(Math.round(v));
  else r = String(Number(v.toPrecision(3)));
  if (!unit) return r;
  return unit === "%" ? `${r} %` : `${r} ${unit}`;
}

/** "Worst shape 0.23": a field and its value. */
export const named = (key, v, fields) => {
  const said = valueWords(key, v, fields);
  return said ? `${fieldInfo(key, fields).label} ${said}` : "";
};

const OPS = { "<=": "≤", ">=": "≥", "<": "<", ">": ">", "==": "=", "=": "=" };

/** "Cells ≤ 20 M" */
export function limitWords(l, fields) {
  if (!l || !l.field) return "";
  return `${fieldInfo(l.field, fields).label} ${OPS[l.op] || l.op || ""} ${valueWords(l.field, l.value, fields)}`.trim();
}

/** "Growth 1.1–1.3", "Base size 2–8 mm": an en dash, no spaces */
export function varyWords(v, fields) {
  if (!v || !v.field) return "";
  const { label, unit } = fieldInfo(v.field, fields);
  const a = valueWords(v.field, v.from, fields), b = valueWords(v.field, v.to, fields);
  const bare = (s) => (unit && s.endsWith(` ${unit}`) ? s.slice(0, -unit.length - 1) : s);
  if (a && b) return `${label} ${bare(a)}–${b}`;
  return `${label} ${a || b}`.trim();
}

/** "Worst shape, as high as possible" */
export function aimWords(aim, fields) {
  if (!aim || !aim.field) return "";
  const { label } = fieldInfo(aim.field, fields);
  const way = aim.better === "low" ? "as low as possible" : aim.better === "high" ? "as high as possible" : "";
  return way ? `${label}, ${way}` : label;
}

/** "about 40 min", "about 1 h 10 min" from seconds. */
export function durationWords(seconds) {
  const t = Math.round(Number(seconds) || 0);
  if (!(t > 0)) return "";
  if (t < 60) return `${t} s`;
  const m = Math.round(t / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `${h} h ${r} min` : `${h} h`;
}

/** "12 builds · about 40 min (8 at once)" */
export function budgetWords(study) {
  const b = (study && study.budget) || {}, e = (study && study.estimate) || {};
  const parts = [];
  if (Number(b.builds) > 0) parts.push(`${b.builds} build${b.builds === 1 ? "" : "s"}`);
  const d = durationWords(e.seconds);
  if (d) parts.push(`about ${d}${Number(e.at_once) > 0 ? ` (${e.at_once} at once)` : ""}`);
  return parts.join(" · ");
}

/** "11 of 24 builds used" */
export function usedWords(study) {
  const b = (study && study.budget) || {};
  if (!(Number(b.builds) > 0)) return "";
  return `${Number(b.used) || 0} of ${b.builds} builds used`;
}

/** "now", "4 min", "1 h", "2 d", "1 w": how long ago, or how long since, an ISO time. */
export function ageWords(iso, now = Date.now()) {
  const t = Date.parse(iso || "");
  if (!isFinite(t)) return "";
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  if (s < 14 * 86400) return `${Math.floor(s / 86400)} d`;
  return `${Math.floor(s / (7 * 86400))} w`;
}

/** A build status word and its colour role (the only coloured thing on a row). */
export function statusWords(status) {
  return {
    passed: ["Passed", "ok"],
    notes: ["Passed with notes", "warn"],
    not_delivered: ["Not delivered", "bad"],
    stopped: ["Stopped", "idle"],
    building: ["Building", "busy"],
  }[status] || ["", "idle"];
}

/** A study status in one word. */
export function studyStateWords(status) {
  return { waiting_proceed: "Waiting for Proceed", running: "Running", ended: "Ended", stopped: "Stopped" }[status] || "";
}

/** HTML-escape. */
export const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/** A Map of the part's fields by key, from `/fields` (an array or `{fields: [...]}`). */
export function fieldMap(list) {
  const arr = Array.isArray(list) ? list : (list && Array.isArray(list.fields) ? list.fields : []);
  return new Map(arr.filter((f) => f && f.key).map((f) => [f.key, f]));
}

/** Respect the reader's motion setting. */
export const reducedMotion = () =>
  typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
