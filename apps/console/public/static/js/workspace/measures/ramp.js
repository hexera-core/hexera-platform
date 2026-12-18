// Responsibility: The size ramp (graphite -> stone -> cream) and the arithmetic every size-type measure shares:
// a face's colour from its value, the range, the bands, the limit, and how a value is written.
// Boundaries: pure functions. No DOM, no vtk, no registry. The built-in shape ramp (viewer.js STOPS) is not here and
// is never touched: shape measures keep it byte for byte.

/* THE SIZE RAMP. Calm on purpose: graphite at the low end, the site's stone in the middle, cream at the top. The
   one hot colour is crimson, and only on a face past a limit the user or Opus set. No rainbow, no viridis. */
export const SIZE_STOPS = [
  [0.0, [74, 73, 68]],      // graphite, a step lighter than the canvas foot so the low end still reads
  [0.5, [175, 174, 162]],   // stone  --stone  #afaea2
  [1.0, [226, 224, 212]],   // cream  --text   #e2e0d4
];
/** A face past the limit: the accent crimson #d21319. */
export const PAST = [210, 19, 25];
/** A face that carries no value for this measure (y+ off the walls): flat and dark, off the scale. */
export const NO_VALUE = [44, 43, 40];
/** The band counts the menu offers. */
export const BAND_CHOICES = [5, 10, 20];

/** The ramp's colour at t in [0, 1] (clamped), as [r, g, b] bytes. */
export function rampAt(t) {
  const x = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0;
  for (let i = 1; i < SIZE_STOPS.length; i++) {
    const [f1, c1] = SIZE_STOPS[i];
    if (x <= f1) {
      const [f0, c0] = SIZE_STOPS[i - 1];
      const k = (x - f0) / (f1 - f0 || 1);
      return [0, 1, 2].map((j) => Math.round(c0[j] + (c1[j] - c0[j]) * k));
    }
  }
  return SIZE_STOPS[SIZE_STOPS.length - 1][1].slice();
}

/** The n colours of n bands, low band first: each band takes the ramp at its middle. */
export function bandColours(n) {
  return Array.from({ length: n }, (_, i) => rampAt(n === 1 ? 0.5 : i / (n - 1)));
}

/** Where a value sits on the range, 0..1, snapped to its band's index / (n-1) when bands are on. */
export function position(v, lo, hi, bands) {
  const span = hi - lo;
  let t = span > 0 ? (v - lo) / span : 0.5;
  t = Math.min(1, Math.max(0, t));
  if (bands && bands > 1) {
    const i = Math.min(bands - 1, Math.floor(t * bands));
    return i / (bands - 1);
  }
  return t;
}

/** True when v is past the limit. `low`: smaller is worse (the limit is a floor), else the limit is a ceiling. */
export function isPast(v, limit, low) {
  if (!Number.isFinite(limit) || !Number.isFinite(v)) return false;
  return low ? v < limit : v > limit;
}

/**
 * One rgb triple per face, as the viewer's setFaceColours wants it.
 * opts: { lo, hi, bands (0 = continuous), limit, low }
 */
export function colourValues(values, opts) {
  const { lo, hi, bands = 0, limit = null, low = false } = opts || {};
  const n = values ? values.length : 0;
  const out = new Uint8Array(n * 3);
  for (let i = 0; i < n; i++) {
    const v = values[i];
    let c;
    if (!Number.isFinite(v)) c = NO_VALUE;
    else if (isPast(v, limit, low)) c = PAST;
    else c = rampAt(position(v, lo, hi, bands));
    out[i * 3] = c[0]; out[i * 3 + 1] = c[1]; out[i * 3 + 2] = c[2];
  }
  return out;
}

/** [min, max] of the finite values, or null when there are none. */
export function valueRange(values) {
  let lo = Infinity, hi = -Infinity;
  if (values) for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; }
  }
  return lo <= hi ? [lo, hi] : null;
}

/** The union of several ranges (the shared range of a compare grid); nulls are skipped. */
export function unionRange(ranges) {
  const ok = (ranges || []).filter(Boolean);
  if (!ok.length) return null;
  return [Math.min(...ok.map((r) => r[0])), Math.max(...ok.map((r) => r[1]))];
}

/** How many faces have no value, and how many are past the limit. */
export function tally(values, limit, low) {
  let none = 0, past = 0;
  if (values) for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (!Number.isFinite(v)) none++; else if (isPast(v, limit, low)) past++;
  }
  return { none, past };
}

/** A value as the key and the cells write it: few digits, never a long float. */
export function fmtValue(v, unit = "", integer = false) {
  if (!Number.isFinite(v)) return "-";
  let s;
  if (integer) s = String(Math.round(v));
  else {
    const a = Math.abs(v);
    s = a === 0 ? "0" : a >= 100 ? v.toFixed(0) : a >= 10 ? v.toFixed(1) : a >= 1 ? v.toFixed(2) : a >= 0.01 ? v.toFixed(3) : v.toPrecision(2);
    if (s.includes(".") && !s.includes("e")) s = s.replace(/0+$/, "").replace(/\.$/, "");
    // below 1 a number keeps two decimals, as the plot and the chat write it: "0.10", "0.20", "0.05", "0.131"
    if (a > 0 && a < 1 && !s.includes("e")) s = s.includes(".") ? s.padEnd(s.indexOf(".") + 3, "0") : s;
  }
  // a degree sign sits on the number, as the viewer writes it ("65.4°"); every other unit after a space
  return unit ? (unit === "\u00b0" || unit === "°" ? `${s}°` : `${s} ${unit}`) : s;
}

/** A count as people read it: 3.4 M, 21 k, 940. */
export function fmtCount(n) {
  if (!Number.isFinite(n)) return "-";
  const a = Math.abs(n);
  if (a >= 1e6) return `${(n / 1e6).toFixed(a >= 1e8 ? 0 : 1).replace(/\.0$/, "")} M`;
  if (a >= 1e4) return `${Math.round(n / 1e3)} k`;
  if (a >= 1e3) return `${(n / 1e3).toFixed(1).replace(/\.0$/, "")} k`;
  return String(Math.round(n));
}

/** Distinct rgb triples in a colour buffer (tests and the bands check use it). */
export function distinctColours(rgb) {
  const seen = new Set();
  for (let i = 0; i + 2 < rgb.length; i += 3) seen.add((rgb[i] << 16) | (rgb[i + 1] << 8) | rgb[i + 2]);
  return seen.size;
}
