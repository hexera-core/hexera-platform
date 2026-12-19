// Responsibility: One mesh's spreads as the Plot window uses them: which measures to offer, which to draw, the bars of
//                 several builds brought onto the same edges, and the line of words over the bars.
// Boundaries: pure: the server's counts in (GET .../spreads), bars and words out. Nothing is counted here and no number
//             is made up: bars are only ever added together.
import { buildList, measureWords, num } from "./format.js";

/** The measures of these builds' spreads, each once, in the server's order: [{measure, label, unit}]. */
export function measuresOf(spreads) {
  const out = [];
  (spreads || []).forEach((s) => ((s && s.measures) || []).forEach((m) => {
    if (!out.some((x) => x.measure === m.measure))
      out.push({ measure: m.measure, label: m.label || measureWords(m.measure), unit: m.unit || "" });
  }));
  return out;
}

/** The measure a histogram shows: the one it names, else the mesh's own default. */
export function measureOf(spec, spreads, fields) {
  if (spec.measure) return spec.measure;
  if (spec.x && fields && !fields.some((f) => f.key === spec.x)) return spec.x;
  const s = (spreads || []).find((x) => x && x.default);
  return s ? s.default : null;
}

/** The noun its count is said in: "element" -> "elements". */
export const nouns = (hist, n) => `${hist.noun || "element"}${n === 1 ? "" : "s"}`;

/* a spread's bars as a ruler: every edge is `at(whole number)`; null when its bars are not all one width */
function ruler(hist) {
  const es = [...hist.bins.map((b) => b.from), hist.bins[hist.bins.length - 1].to];
  const log = hist.scale === "log";
  if (log && !(es[0] > 0)) return null;
  const f = log ? Math.log : (v) => v, step = (f(es[es.length - 1]) - f(es[0])) / (es.length - 1);
  const pos = (v) => (f(v) - f(es[0])) / step;
  if (!(step > 0) || !es.every((e, i) => Math.abs(pos(e) - i) < 0.01)) return null;
  return { es, log, step, pos, at: (k) => (es[k] !== undefined ? es[k]
    : Number((log ? Math.exp(f(es[0]) + k * step) : es[0] + k * step).toPrecision(6))) };
}
const whole = (v) => Math.abs(v - Math.round(v)) < 0.02;

/** The builds' bars on the widest build's bars, all one width, so one lies over the other bar on bar: [{build, hist}].
 *  Builds whose edges do not meet (a mesh finished before its bars were shared) keep their own. */
export function alignBins(hists) {
  if (hists.length < 2) return hists;
  const rs = hists.map(({ hist }) => ruler(hist));
  if (rs.some((r) => !r || r.log !== rs[0].log)) return hists;
  const wide = rs.reduce((a, r) => (r.step > a.step * 1.001 ? r : a));
  if (!rs.every((r) => whole(wide.step / r.step) && whole(r.pos(wide.es[0])))) return hists;
  const k0 = Math.min(...rs.map((r) => Math.floor(wide.pos(r.es[0]) + 0.02)));
  const k1 = Math.max(...rs.map((r) => Math.ceil(wide.pos(r.es[r.es.length - 1]) - 0.02)));
  return hists.map(({ build, hist }) => {
    const bins = [];
    for (let k = k0; k < k1; k++) bins.push({ from: wide.at(k), to: wide.at(k + 1), count: 0, past: 0, seen: 0 });
    hist.bins.forEach((b) => {
      const mid = wide.log ? Math.sqrt(b.from * b.to) : (b.from + b.to) / 2;
      const t = bins[Math.floor(wide.pos(mid)) - k0];
      t.count += b.count;
      // (an older answer says only that a bar is past: all of it then)
      t.past += typeof b.past === "number" ? b.past : b.band === "past" ? b.count : 0;
      t.seen = t.seen === null || typeof b.seen !== "number" ? null : t.seen + b.seen;
    });
    bins.forEach((b) => { b.band = b.past ? "past" : "ok"; });
    return { build, hist: { ...hist, bins } };
  });
}

/** The one number there is about a solid's walls, said beside its shape and size: the fewest elements through one (the
 *  wall's thickness over the size of its elements, so "about"). "" when the build did not measure it. */
export function wallLine(hist, build, measures) {
  const v = build && build.facts ? build.facts.cells_across_min : null;
  if (typeof v !== "number" || !Number.isFinite(v) || hist.where !== "whole" || hist.noun !== "element") return "";
  if (!["scaled_jacobian", "solid_scaled_jacobian_tet", "size"].includes(hist.measure)) return "";
  // (a shell's walls have no elements through them)
  if (!(measures || []).some((m) => m.measure === "scaled_jacobian" || m.measure.startsWith("solid_"))) return "";
  return `Fewest elements through a wall: about ${num(Math.round(10 * v) / 10)}.`;
}

const past = (h) => (h.past ? h.past.toLocaleString("en-US") : "none");

/** The line over the bars: "Build #1 · 6,785 elements · none past limit 0.10", "#5 and #7 · past limit 0.10: 3 and
 *  none". `left`: how many builds were left out of the drawing. */
export function spreadNote(hists, { checks = true, left = 0 } = {}) {
  if (!hists.length) return "";
  const h = hists[0].hist, limit = typeof h.limit === "number" ? h.limit : null;
  const bits = [];
  if (hists.length === 1) {
    bits.push(`Build #${hists[0].build}`, `${h.n.toLocaleString("en-US")} ${nouns(h, h.n)}`);
    if (checks && limit !== null) bits.push(`${past(h)} past limit ${num(limit)}`);
  } else {
    bits.push(buildList(hists.map((x) => x.build)));
    if (checks && limit !== null) {
      const t = hists.map((x) => past(x.hist));
      bits.push(`past limit ${num(limit)}: ${t.slice(0, -1).join(", ")} and ${t[t.length - 1]}`);
    }
  }
  if (hists.some((x) => x.hist.where === "surface")) bits.push("on the surface only");
  if (left) bits.push(`${left} more not drawn`);
  return bits.join(" \u00b7 ");
}
