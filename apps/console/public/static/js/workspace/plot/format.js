// Responsibility: The plot's arithmetic and words: nice axis ticks, a linear map, a number said short ("3.4 M", "0.20",
//                 "4 mm"), a field's label, and the calm colour scale (stone to cream) a third field is drawn in.
// Boundaries: pure functions of their arguments; no DOM, no network. The colours are read from the theme by the caller.

/** A step that reads well on an axis (1, 2, 2.5 or 5 times a power of ten) for about `count` intervals over `span`. */
export function niceStep(span, count = 5) {
  const raw = Math.abs(span) / Math.max(1, count);
  if (!(raw > 0) || !isFinite(raw)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}

const tidy = (v, step) => {
  const d = Math.min(12, Math.max(0, 2 - Math.floor(Math.log10(step))));
  return Number(v.toFixed(d));
};

/** An axis over [lo, hi]: widened outward to whole steps. {lo, hi, step, ticks}. One value gets a little room around it. */
export function niceDomain(lo, hi, count = 5) {
  if (!isFinite(lo) || !isFinite(hi)) return { lo: 0, hi: 1, step: 0.25, ticks: [0, 0.25, 0.5, 0.75, 1] };
  if (lo > hi) [lo, hi] = [hi, lo];
  if (lo === hi) {
    const d = Math.abs(lo) * 0.1 || 1;
    lo -= d; hi += d;
  }
  const step = niceStep(hi - lo, count);
  const a = Math.floor(lo / step + 1e-9) * step;
  const b = Math.ceil(hi / step - 1e-9) * step;
  const ticks = [];
  for (let i = 0; i <= 60; i++) {
    const v = a + i * step;
    if (v > b + step * 1e-6) break;
    ticks.push(tidy(v, step));
  }
  return { lo: tidy(a, step), hi: tidy(b, step), step, ticks };
}

/** v in [d0, d1] to a pixel in [r0, r1]. */
export function lin(d0, d1, r0, r1) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  return (v) => r0 + (v - d0) * k;
}

const strip = (s) => (s.includes(".") && !/e/i.test(s) ? s.replace(/0+$/, "").replace(/\.$/, "") : s);

/** A number short enough for a tick or a tooltip: "3.4 M", "870 k", "1,820", "97.2", "4", "1.2", "0.20", "0.012". */
export function num(v) {
  const x = Number(v);
  if (v === null || v === undefined || v === "" || !isFinite(x)) return "";
  const a = Math.abs(x);
  if (a >= 1e6) return `${strip((x / 1e6).toFixed(a >= 1e7 ? 0 : 1))} M`;
  if (a >= 1e4) return `${strip((x / 1e3).toFixed(a >= 1e5 ? 0 : 1))} k`;
  if (a >= 100) return Math.round(x).toLocaleString("en-US");
  if (a >= 1) return strip(x.toPrecision(3));
  if (a === 0) return "0";
  if (a < 1e-4) return x.toExponential(1);
  // two figures, and at least two decimals: "0.20", "0.08", "0.012"
  let s = x.toPrecision(2);
  while (/\.\d{3,}$/.test(s) && s.endsWith("0")) s = s.slice(0, -1);
  return s;
}

/** A field's value with its unit: "4 mm", "97.2 %", "3.4 M". */
export function withUnit(v, field) {
  const s = num(v);
  if (!s) return "";
  const u = (field && field.unit) || "";
  if (!u) return s;
  return u === "%" ? `${s} %` : `${s} ${u}`;
}

/** A key said as words when no field names it: "cad_gap_max_mm" -> "Cad gap max". Never shown as the raw key. */
export function keyWords(key) {
  const t = String(key || "").replace(/_(mm|m|s|pct|deg)$/, "").replace(/_/g, " ").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
}

/** The field record for a key, or a stand-in that says the key as words. */
export function fieldOf(fields, key) {
  const f = (fields || []).find((x) => x && x.key === key);
  return f || { key, label: keyWords(key), unit: "" };
}

/** An axis title: "BASE SIZE · MM" (the label in capitals is the CSS's job; the unit follows a dot). */
export function axisTitle(field) {
  if (!field) return "";
  return field.unit ? `${field.label} · ${field.unit}` : field.label;
}

/** The label as it reads inside a sentence: "worst shape", "base size". */
export function lowerLabel(field) {
  const l = String((field && field.label) || "");
  return l && /^[A-Z][a-z]/.test(l) ? l.charAt(0).toLowerCase() + l.slice(1) : l;
}

/** "#5", "#5 and #7", "#5, #7 and #9". */
export function buildList(ns) {
  const t = (ns || []).map((n) => `#${n}`);
  if (t.length < 2) return t.join("");
  return `${t.slice(0, -1).join(", ")} and ${t[t.length - 1]}`;
}

/** "#rrggbb" or "rgb(r, g, b)" to [r, g, b]; null when it cannot be read. */
export function rgbOf(css) {
  const s = String(css || "").trim();
  let m = s.match(/^#([0-9a-f]{6})$/i);
  if (m) return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
  m = s.match(/^#([0-9a-f]{3})$/i);
  if (m) return [0, 1, 2].map((i) => parseInt(m[1][i] + m[1][i], 16));
  m = s.match(/^rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)/i);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

/** The colour-by scale: t in [0, 1] from the low colour to the high colour, as "rgb(...)". */
export function ramp(lowRgb, highRgb) {
  return (t) => {
    const k = Math.max(0, Math.min(1, Number(t) || 0));
    const c = lowRgb.map((a, i) => Math.round(a + (highRgb[i] - a) * k));
    return `rgb(${c[0]}, ${c[1]}, ${c[2]})`;
  };
}

/** The measures a histogram can be drawn of, said as the viewer says them. */
const MEASURE_WORDS = { scaled_jacobian: "Element shape", jacobian: "Element shape", aspect_ratio: "Aspect ratio",
                        skewness: "Skewness", non_orthogonality: "Non-orthogonality", non_ortho: "Non-orthogonality",
                        min_angle: "Smallest angle", min_dihedral: "Smallest angle", max_angle: "Largest angle",
                        max_dihedral: "Largest angle", size: "Element size", size_step: "Growth between neighbours",
                        first_layer_mm: "First layer height", layer_stack_mm: "Wall layer thickness",
                        layer_step: "Growth along the wall layers", layers: "Layers on the wall",
                        y_plus_est: "y+ estimate" };
export function measureWords(m) {
  return MEASURE_WORDS[m] || keyWords(m);
}
