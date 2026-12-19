// Responsibility: Draw one plot as SVG - scatter, line, histogram or bar - from the record's own numbers: the axes with
//                 nice ticks, the limits as dashed lines, failing builds ringed in crimson, the measured spread where
//                 the same settings were built twice, and a mark per build that says its numbers and opens it.
// Boundaries: no chart library and no network. It draws what it is given (a Series or Histograms from the contract) and
//             reports hover and click through callbacks; the window owns data, state and the tooltip.
import { axisTitle, buildList, fieldOf, lin, lowerLabel, measureWords, niceDomain, num, ramp, rgbOf, withUnit }
  from "./format.js";
import { alignBins, nouns } from "./spread.js";

const NS = "http://www.w3.org/2000/svg";
/** The frame around the plotting area, in CSS pixels. Points sit PAD inside it so none is cut by an axis. */
export const MARGIN = { l: 60, r: 24, t: 24, b: 46 };
export const PAD = 12;
/** The opacity of each build's bars in an overlaid histogram, first build first. */
export const HIST_OPACITY = [0.9, 0.55, 0.32, 0.2];

let uid = 0;

function svgEl(tag, attrs, parent) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== undefined && v !== null) n.setAttribute(k, String(v));
  if (parent) parent.appendChild(n);
  return n;
}
function text(parent, x, y, s, cls, anchor = "start") {
  const t = svgEl("text", { x: x.toFixed(1), y: y.toFixed(1), class: cls, "text-anchor": anchor }, parent);
  t.textContent = s;
  return t;
}
const isNum = (v) => typeof v === "number" && isFinite(v);
const f1 = (v) => v.toFixed(1);

function colourScale(host) {
  const cs = getComputedStyle(host);
  const lo = rgbOf(cs.getPropertyValue("--stone-muted")) || [142, 141, 130];
  const hi = rgbOf(cs.getPropertyValue("--text")) || [226, 224, 212];
  return ramp(lo, hi);
}

/** Ticks on an axis of `px` pixels, keeping every k-th label so none touch. */
function labelEvery(ticks, px, minGap) {
  if (ticks.length < 2) return 1;
  const gap = px / (ticks.length - 1);
  return Math.max(1, Math.ceil(minGap / gap));
}

function frame(svg, o, dx, dy, ttlX, ttlY, top) {
  const { width: W, height: H } = o;
  const L = MARGIN.l, R = W - MARGIN.r, T = top, B = H - MARGIN.b;
  const at = lin(dx.log ? Math.log(dx.lo) : dx.lo, dx.log ? Math.log(dx.hi) : dx.hi, L + PAD, R - PAD);
  const sx = dx.log ? (v) => at(Math.log(v)) : at;
  const sy = lin(dy.lo, dy.hi, B - PAD, T + PAD);
  const g = svgEl("g", {
    class: "pl-frame", "data-x0": dx.lo, "data-x1": dx.hi, "data-y0": dy.lo, "data-y1": dy.hi,
    "data-px0": f1(sx(dx.lo)), "data-px1": f1(sx(dx.hi)), "data-py0": f1(sy(dy.lo)), "data-py1": f1(sy(dy.hi)),
  }, svg);
  const ky = labelEvery(dy.ticks, B - T - 2 * PAD, 18);
  dy.ticks.forEach((t, i) => {
    const y = sy(t);
    svgEl("line", { class: "pl-grid", x1: L, x2: R, y1: f1(y), y2: f1(y) }, g);
    if (i % ky === 0) text(g, L - 8, y + 3.5, dy.fmt ? dy.fmt(t) : num(t), "pl-tick", "end");
  });
  if (dx.ticks) {
    const kx = dx.log ? 1 : labelEvery(dx.ticks, R - L - 2 * PAD, 44);
    dx.ticks.forEach((t, i) => {
      const x = sx(t);
      svgEl("line", { class: "pl-tickmark", x1: f1(x), x2: f1(x), y1: B, y2: B + 4 }, g);
      if (i % kx === 0) text(g, x, B + 17, dx.fmt ? dx.fmt(t) : num(t), "pl-tick", "middle");
    });
  }
  svgEl("line", { class: "pl-axis", x1: L, x2: L, y1: T, y2: B }, g);
  svgEl("line", { class: "pl-axis", x1: L, x2: R, y1: B, y2: B }, g);
  if (ttlX) text(g, (L + R) / 2, H - 10, ttlX, "pl-title", "middle");
  if (ttlY) {
    const t = text(g, 0, 0, ttlY, "pl-title", "middle");
    t.setAttribute("transform", `translate(14 ${f1((T + B) / 2)}) rotate(-90)`);
  }
  return { L, R, T, B, sx, sy, g };
}

function limitLine(svg, f, l, dir) {
  const g = svgEl("g", { class: "pl-limit", "data-field": l.field, "data-value": l.value }, svg);
  // our own words and number format on every plot (a label the record carries may hold the raw number)
  const label = `limit ${num(l.value)}`;
  if (dir === "h") {
    const y = f.sy(l.value);
    svgEl("line", { x1: f.L, x2: f.R, y1: f1(y), y2: f1(y) }, g);
    text(g, f.R - 2, y - 5, label, "pl-limlab", "end");
  } else {
    const x = f.sx(l.value);
    svgEl("line", { x1: f1(x), x2: f1(x), y1: f.T, y2: f.B }, g);
    // (beside the line, on its left where the plot ends)
    const right = x + 5 + 7 * label.length <= f.R + MARGIN.r;
    text(g, right ? x + 5 : x - 5, f.T + 10, label, "pl-limlab", right ? "start" : "end");
  }
}

/* pointer: false when the chart itself finds the mark under the pointer (points can sit on top of each other) */
function mark(o, g, info, { pointer = true } = {}) {
  g.setAttribute("tabindex", "0");
  g.setAttribute("role", "button");
  g.setAttribute("aria-label", info.words);
  const on = () => o.onHover && o.onHover(info, g);
  const off = () => o.onLeave && o.onLeave();
  if (pointer) {
    g.addEventListener("pointerenter", on);
    g.addEventListener("pointerleave", off);
    g.addEventListener("click", () => o.onPick && o.onPick(info.build, info));
  }
  g.addEventListener("focus", on);
  g.addEventListener("blur", off);
  g.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); o.onPick && o.onPick(info.build, info); }
  });
}

function colourKey(svg, o, fc, cmin, cmax, colour) {
  const id = `plg-${++uid}`;
  const defs = svgEl("defs", {}, svg);
  const grad = svgEl("linearGradient", { id, x1: 0, x2: 1, y1: 0, y2: 0 }, defs);
  [0, 0.5, 1].forEach((t) => svgEl("stop", { offset: t, "stop-color": colour(t) }, grad));
  const y = 14;
  let x = o.width - MARGIN.r;
  const g = svgEl("g", { class: "pl-key" }, svg);
  // laid out from the right, each word measured once drawn
  x -= textWidth(text(g, x, y + 4, num(cmax), "pl-tick", "end")) + 6;
  svgEl("rect", { x: f1(x - 72), y: y - 3, width: 72, height: 6, rx: 1, fill: `url(#${id})` }, g);
  x -= 78;
  x -= textWidth(text(g, x, y + 4, num(cmin), "pl-tick", "end")) + 12;
  text(g, x, y + 4, axisTitle(fc), "pl-title", "end");
}

/** Move each word a line up or down until it touches no other; a word with no free place is hidden (its mark still
 *  says it on hover). `fixed`: words that stay where they are (the limits' labels, the key). */
function declutter(words, fixed = []) {
  const box = (t) => { try { const b = t.getBBox(); return b.width ? b : null; } catch { return null; } };
  const hit = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
  const placed = fixed.map(box).filter(Boolean);
  for (const t of words) {
    const y0 = Number(t.getAttribute("y"));
    let free = false;
    for (const dy of [0, 12, -12, 24, -24]) {
      t.setAttribute("y", f1(y0 + dy));
      const b = box(t);
      if (!b) { free = true; break; }
      if (!placed.some((p) => hit(p, b))) { placed.push(b); free = true; break; }
    }
    if (!free) { t.setAttribute("y", f1(y0)); t.style.display = "none"; }
  }
}

function textWidth(t) {
  try {
    return t.getComputedTextLength() || t.textContent.length * 6.4;
  } catch {
    return t.textContent.length * 6.4;
  }
}

/* ---------------------------------------------------------------- scatter and line ------------------------------- */
function drawXY(svg, host, o) {
  const { spec, series, fields } = o;
  const fx = fieldOf(fields, spec.x), fy = fieldOf(fields, spec.y);
  const fc = spec.colour_by ? fieldOf(fields, spec.colour_by) : null;
  const fl = spec.lines_by ? fieldOf(fields, spec.lines_by) : null;
  const checks = spec.checks !== false;
  const pts = (series.points || []).filter((p) => isNum(p.x) && isNum(p.y));
  const spread = (series.spread || []).filter((s) => isNum(s.x) && isNum(s.y_min) && isNum(s.y_max));
  const limits = checks ? (series.limits || []).filter((l) => isNum(l.value)) : [];
  const limY = limits.filter((l) => l.field === spec.y), limX = limits.filter((l) => l.field === spec.x);
  const xs = pts.map((p) => p.x).concat(spread.map((s) => s.x), limX.map((l) => l.value));
  const ys = pts.map((p) => p.y).concat(spread.flatMap((s) => [s.y_min, s.y_max]), limY.map((l) => l.value));
  const top = MARGIN.t + (fc ? 12 : 0);
  const dx = niceDomain(Math.min(...xs), Math.max(...xs), Math.max(3, Math.round((o.width - 84) / 110)));
  const dy = niceDomain(Math.min(...ys), Math.max(...ys), Math.max(3, Math.round((o.height - 70) / 56)));
  const f = frame(svg, o, dx, dy, axisTitle(fx), axisTitle(fy), top);

  limY.forEach((l) => limitLine(svg, f, l, "h"));
  limX.forEach((l) => limitLine(svg, f, l, "v"));

  const sg = svgEl("g", { class: "pl-spreads" }, svg);
  spread.forEach((s) => {
    const x = f.sx(s.x), y0 = f.sy(s.y_min), y1 = f.sy(s.y_max);
    const g = svgEl("g", { class: "pl-spread", "data-x": s.x, "data-n": s.n }, sg);
    svgEl("line", { x1: f1(x), x2: f1(x), y1: f1(y0), y2: f1(y1) }, g);
    svgEl("line", { x1: f1(x - 5), x2: f1(x + 5), y1: f1(y0), y2: f1(y0) }, g);
    svgEl("line", { x1: f1(x - 5), x2: f1(x + 5), y1: f1(y1), y2: f1(y1) }, g);
    const t = svgEl("title", {}, g);
    t.textContent = `Built ${s.n} times with the same settings: ${withUnit(s.y_min, fy)} to ${withUnit(s.y_max, fy)}`;
  });

  const cvals = fc ? pts.map((p) => p.c).filter(isNum) : [];
  const cmin = Math.min(...cvals), cmax = Math.max(...cvals);
  const scale = colourScale(host);
  const colourOf = (c) => (fc && isNum(c) ? scale(cmax > cmin ? (c - cmin) / (cmax - cmin) : 1) : null);
  if (fc && cvals.length) colourKey(svg, o, fc, cmin, cmax, scale);

  // lines: one per value of "Lines by", or one through every point on a line plot; repeated x values meet at their mean
  if (o.kind === "line" || fl) {
    const groups = new Map();
    pts.forEach((p) => {
      const k = fl ? p.line : "all";
      if (k === null || k === undefined) return;
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(p);
    });
    const keys = [...groups.keys()].sort((a, b) => (isNum(a) && isNum(b) ? a - b : String(a).localeCompare(String(b))));
    const lg = svgEl("g", { class: "pl-lines" }, svg);
    keys.forEach((k, i) => {
      const byX = new Map();
      groups.get(k).forEach((p) => { if (!byX.has(p.x)) byX.set(p.x, []); byX.get(p.x).push(p.y); });
      const path = [...byX.entries()].sort((a, b) => a[0] - b[0])
        .map(([x, yv]) => [f.sx(x), f.sy(yv.reduce((s, v) => s + v, 0) / yv.length)]);
      if (path.length < 2) return;
      const stroke = keys.length > 1 ? scale(keys.length > 1 ? i / (keys.length - 1) : 1) : null;
      const pl = svgEl("polyline", { class: "pl-line", points: path.map(([x, y]) => `${f1(x)},${f1(y)}`).join(" "),
                                     "data-line": String(k) }, lg);
      if (stroke) pl.style.stroke = stroke;
      if (fl && keys.length <= 6) {
        const [ex, ey] = path[path.length - 1];
        const t = text(lg, Math.min(ex + 8, f.R - 2), ey + 3.5, `${lowerLabel(fl)} ${withUnit(k, fl)}`, "pl-glabel",
                       ex + 8 > f.R - 60 ? "end" : "start");
        if (ex + 8 > f.R - 60) t.setAttribute("y", f1(ey - 9));
      }
    });
  }

  const showLabels = pts.length <= 12;
  const pg = svgEl("g", { class: "pl-points" }, svg);
  const out = [], near = [];
  pts.forEach((p) => {
    const px = f.sx(p.x), py = f.sy(p.y);
    const fails = checks && Array.isArray(p.fails) && p.fails.length > 0;
    const g = svgEl("g", { class: `pl-pt${fails ? " is-fail" : ""}`, "data-build": p.build }, pg);
    if (fails) svgEl("circle", { class: "pl-ring", cx: f1(px), cy: f1(py), r: 8.5 }, g);
    const dot = svgEl("circle", { class: "pl-dot", cx: f1(px), cy: f1(py), r: 4.5 }, g);
    const col = colourOf(p.c);
    if (col) dot.style.fill = col;
    svgEl("circle", { class: "pl-hit", cx: f1(px), cy: f1(py), r: 12 }, g);
    if (showLabels) text(g, px + 8, py - 8, `#${p.build}`, "pl-lab");
    const bits = [`#${p.build}`, `${lowerLabel(fx)} ${withUnit(p.x, fx)}`, `${lowerLabel(fy)} ${withUnit(p.y, fy)}`];
    if (fc && isNum(p.c)) bits.push(`${lowerLabel(fc)} ${withUnit(p.c, fc)}`);
    if (fl && p.line !== null && p.line !== undefined && spec.lines_by !== spec.colour_by)
      bits.push(`${lowerLabel(fl)} ${withUnit(p.line, fl)}`);
    const info = { build: p.build, words: bits.join(" · "), fails: fails ? p.fails : [], x: px, y: py };
    mark(o, g, info, { pointer: false });
    near.push({ px, py, g, info });
    out.push({ build: p.build, x: p.x, y: p.y, px, py, failing: fails });
  });
  nearestPoint(svg, o, near);
  declutter([...svg.querySelectorAll(".pl-glabel"), ...svg.querySelectorAll(".pl-lab")],
            [...svg.querySelectorAll(".pl-limlab, .pl-key text")]);
  svg.setAttribute("aria-label", `${fy.label} against ${fx.label}, ${pts.length} build${pts.length === 1 ? "" : "s"}`);
  return { points: out, frame: f };
}

/* The point nearest the pointer (within HIT px) is the one hovered and clicked: two builds a few pixels apart each
   stay reachable, which overlapping hit circles alone would not give. */
const HIT = 14;
function nearestPoint(svg, o, near) {
  let cur = null;
  const at = (e) => {
    const r = svg.getBoundingClientRect();
    let x = e.clientX - r.left, y = e.clientY - r.top;
    const m = svg.getScreenCTM && svg.getScreenCTM();
    if (m && svg.createSVGPoint) {
      const q = svg.createSVGPoint(); q.x = e.clientX; q.y = e.clientY;
      const t = q.matrixTransform(m.inverse()); x = t.x; y = t.y;
    }
    let best = null, bd = HIT * HIT;
    near.forEach((n) => { const d = (n.px - x) ** 2 + (n.py - y) ** 2; if (d <= bd) { bd = d; best = n; } });
    return best;
  };
  svg.addEventListener("pointermove", (e) => {
    const n = at(e);
    if (n === cur) return;
    cur = n;
    svg.style.cursor = n ? "pointer" : "";
    if (n) { if (o.onHover) o.onHover(n.info, n.g); } else if (o.onLeave) o.onLeave();
  });
  svg.addEventListener("pointerleave", () => {
    if (cur && o.onLeave) o.onLeave();
    cur = null;
    svg.style.cursor = "";
  });
  svg.addEventListener("click", (e) => { const n = at(e); if (n && o.onPick) o.onPick(n.info.build); });
}

/* ---------------------------------------------------------------- bar -------------------------------------------- */
function drawBar(svg, host, o) {
  const { spec, series, fields } = o;
  const fx = spec.x ? fieldOf(fields, spec.x) : null, fy = fieldOf(fields, spec.y);
  const fc = spec.colour_by ? fieldOf(fields, spec.colour_by) : null;
  const checks = spec.checks !== false;
  const pts = (series.points || []).filter((p) => isNum(p.y))
    .sort((a, b) => (fx && isNum(a.x) && isNum(b.x) && a.x !== b.x ? a.x - b.x : a.build - b.build));
  const limY = checks ? (series.limits || []).filter((l) => l.field === spec.y && isNum(l.value)) : [];
  const ys = pts.map((p) => p.y).concat(limY.map((l) => l.value), [0]);
  const top = MARGIN.t + (fc ? 12 : 0);
  const dy = niceDomain(Math.min(...ys), Math.max(...ys), Math.max(3, Math.round((o.height - 70) / 56)));
  const f = frame(svg, o, { lo: 0, hi: 1, ticks: null }, dy, fx ? axisTitle(fx) : "Build", axisTitle(fy), top);
  limY.forEach((l) => limitLine(svg, f, l, "h"));

  const cvals = fc ? pts.map((p) => p.c).filter(isNum) : [];
  const cmin = Math.min(...cvals), cmax = Math.max(...cvals);
  const scale = colourScale(host);
  if (fc && cvals.length) colourKey(svg, o, fc, cmin, cmax, scale);

  const n = Math.max(1, pts.length);
  const band = (f.R - f.L - 2 * PAD) / n;
  const bw = Math.max(3, Math.min(48, band * 0.62));
  const every = Math.max(1, Math.ceil(40 / band));
  const base = f.sy(Math.max(dy.lo, Math.min(dy.hi, 0)));
  const bg = svgEl("g", { class: "pl-points" }, svg);
  const out = [];
  pts.forEach((p, i) => {
    const cx = f.L + PAD + band * (i + 0.5), py = f.sy(p.y);
    const fails = checks && Array.isArray(p.fails) && p.fails.length > 0;
    const g = svgEl("g", { class: `pl-pt pl-barg${fails ? " is-fail" : ""}`, "data-build": p.build }, bg);
    const y0 = Math.min(base, py), h = Math.max(1, Math.abs(base - py));
    const r = svgEl("rect", { class: "pl-bar", x: f1(cx - bw / 2), y: f1(y0), width: f1(bw), height: f1(h), rx: 1 }, g);
    if (fc && isNum(p.c)) r.style.fill = scale(cmax > cmin ? (p.c - cmin) / (cmax - cmin) : 1);
    if (fails) svgEl("rect", { class: "pl-ring", x: f1(cx - bw / 2 - 3), y: f1(y0 - 3), width: f1(bw + 6),
                               height: f1(h + 6), rx: 2 }, g);
    svgEl("rect", { class: "pl-hit", x: f1(cx - band / 2), y: f.T, width: f1(band), height: f1(f.B - f.T) }, g);
    if (i % every === 0) {
      text(g, cx, f.B + 15, `#${p.build}`, "pl-tick", "middle");
      if (fx && isNum(p.x)) text(g, cx, f.B + 28, withUnit(p.x, fx), "pl-tick pl-tick2", "middle");
    }
    const bits = [`#${p.build}`];
    if (fx && isNum(p.x)) bits.push(`${lowerLabel(fx)} ${withUnit(p.x, fx)}`);
    bits.push(`${lowerLabel(fy)} ${withUnit(p.y, fy)}`);
    if (fc && isNum(p.c)) bits.push(`${lowerLabel(fc)} ${withUnit(p.c, fc)}`);
    mark(o, g, { build: p.build, words: bits.join(" · "), fails: fails ? p.fails : [], x: cx, y: py });
    out.push({ build: p.build, x: p.x, y: p.y, px: cx, py, failing: fails });
  });
  svg.setAttribute("aria-label", `${fy.label} for ${pts.length} build${pts.length === 1 ? "" : "s"}`);
  return { points: out, frame: f };
}

/* ---------------------------------------------------------------- histogram -------------------------------------- */
/** Ticks on an axis of equal factors: 1, 2 and 5 times a power of ten, more when there is room, fewer when not. */
function logTicks(lo, hi, px) {
  for (const ms of [[1, 1.5, 2, 3, 4, 5, 7], [1, 2, 5], [1, 3], [1]]) {
    const t = [];
    for (let k = Math.floor(Math.log10(lo)); k <= Math.ceil(Math.log10(hi)); k++)
      ms.forEach((m) => { const v = Number((m * 10 ** k).toPrecision(3)); if (v >= lo * 0.9999 && v <= hi * 1.0001) t.push(v); });
    const gap = Math.min(...t.slice(1).map((v, i) => Math.log(v / t[i]))) / Math.log(hi / lo) * px;
    if (t.length >= 2 && gap >= 40) return t;
  }
  return [Number(lo.toPrecision(3)), Number(hi.toPrecision(3))];
}

function drawHist(svg, host, o) {
  const hists = alignBins((o.hists || []).filter((h) => h && h.hist && Array.isArray(h.hist.bins) && h.hist.bins.length));
  const first = hists[0] ? hists[0].hist : {};
  const noun = nouns(first, 2);
  const checks = o.spec.checks !== false;
  const bins = hists.flatMap((h) => h.hist.bins);
  const log = hists.some((h) => h.hist.scale === "log") && bins.every((b) => b.from > 0);
  let limit = checks ? hists.map((h) => h.hist.limit).find(isNum) : null;
  let lo = Math.min(...bins.map((b) => b.from)), hi = Math.max(...bins.map((b) => b.to));
  if (isNum(limit)) {
    // a limit the mesh is far inside of is said over the bars: drawn, it would squeeze them into a corner
    const at = (v) => (log ? Math.log(v) : v), p = Math.min(lo, limit), q = Math.max(hi, limit);
    if ((log && !(p > 0)) || at(q) - at(p) > 1.6 * (at(hi) - at(lo))) limit = null;
    else { lo = p; hi = q; }
  }
  // one or two bars (every wall face grows by 1.2): room for two more on either side, so a bar stays a bar
  const spans = [...new Set(bins.map((b) => b.from))].length;
  if (spans < 3 && bins.length) {
    const b = bins[0];
    if (log) { const r = b.to / b.from; lo /= r * r; hi *= r * r; }
    else { const w = b.to - b.from; lo = lo >= 0 ? Math.max(0, lo - 2 * w) : lo - 2 * w; hi += 2 * w; }
  }
  const maxC = Math.max(1, ...bins.map((b) => Number(b.count) || 0));
  const ticksX = log ? logTicks(lo, hi, o.width - MARGIN.l - MARGIN.r - 2 * PAD)
    : niceDomain(lo, hi, Math.max(3, Math.round((o.width - 84) / 110))).ticks.filter((t) => t >= lo - 1e-9 && t <= hi + 1e-9);
  // an end bar that also holds everything beyond it says so: "3+"
  const over = hists.some((h) => h.hist.held_high && h.hist.bins[h.hist.bins.length - 1].to >= hi * 0.9999);
  const fmtX = (t) => (over && Math.abs(t - hi) < 1e-6 * Math.max(1, hi) ? `${num(t)}+` : num(t));
  // counts on a square-root axis, as the viewer's histogram draws them, so a handful past the limit still shows
  // (the axis ends at the biggest bin; its ticks are round counts placed at their roots)
  const counts = niceDomain(0, maxC, 4).ticks.filter((t) => t <= maxC * 1.0001);
  const dy = { lo: 0, hi: Math.sqrt(maxC), ticks: counts.map(Math.sqrt), fmt: (t) => num(Math.round(t * t)) };
  const measure = first.measure || "";
  const name = first.label || measureWords(measure);
  const top = MARGIN.t + (hists.length > 1 ? 12 : 0);
  const f = frame(svg, o, { lo, hi, ticks: ticksX, log, fmt: fmtX }, dy, first.unit ? `${name} · ${first.unit}` : name,
                  `${noun} · root scale`, top);
  if (isNum(limit)) limitLine(svg, f, { field: measure, value: limit }, "v");

  const K = hists.length;
  const bg = svgEl("g", { class: "pl-points" }, svg);
  const out = [];
  const base = f.B - PAD;
  const topOf = (c) => (c > 0 ? Math.min(f.sy(Math.sqrt(c)), base - 2) : base);
  hists.forEach((h, k) => {
    const op = HIST_OPACITY[Math.min(k, HIST_OPACITY.length - 1)];
    const of = Number(h.hist.n) || 0, bs = h.hist.bins;
    const unit = h.hist.unit ? ` ${h.hist.unit}` : "";
    bs.forEach((b, i) => {
      const c = Number(b.count) || 0;
      if (!(b.to > b.from)) return;
      // (an older answer says only that a bar is past: all of it then)
      const p = Math.min(c, isNum(b.past) ? b.past : b.band === "past" ? c : 0);
      const end = i === bs.length - 1;
      const x0 = f.sx(b.from), x1 = f.sx(b.to);
      const sub = Math.max(1, (x1 - x0 - 2) / K);
      const bx = x0 + 1 + k * sub, w = Math.max(1, sub - (K > 1 ? 1 : 0));
      const top_ = topOf(c);
      const g = svgEl("g", { class: `pl-pt pl-bing band-${p && p === c ? "past" : "ok"}`, "data-build": h.build,
                              "data-from": b.from, "data-to": b.to, "data-count": c, "data-past": p }, bg);
      const bar = (cls, y) => {
        const r = svgEl("rect", { class: cls, x: f1(bx), y: f1(y), width: f1(w), height: f1(Math.max(0, base - y)), rx: 1 }, g);
        r.style.fillOpacity = String(op);
      };
      bar("pl-bin", top_);
      // some of the bar is past the limit, not all of it: that many, from the axis up, on the same scale
      if (p && p < c) bar("pl-bin pl-binpast", topOf(p));
      svgEl("rect", { class: "pl-hit", x: f1(bx), y: f.T, width: f1(w), height: f1(f.B - f.T) }, g);
      const range = h.hist.held_high && end ? `${num(b.from)}${unit} and over`
        : h.hist.held_low && i === 0 ? `${num(b.to)}${unit} and under`
        : measure === "layers" ? num((b.from + b.to) / 2) : `${num(b.from)} to ${num(b.to)}${unit}`;
      const share = !of || !c ? "" : c / of < 0.001 ? " (under 0.1 %)" : ` (${num(Math.round(1000 * c / of) / 10)} %)`;
      const words = `#${h.build} · ${range} · ${c.toLocaleString("en-US")} ${nouns(h.hist, c)}${share}`;
      mark(o, g, { build: h.build, words, x: bx + w / 2, y: top_,
                   fails: !p ? [] : [p === c ? "Past the limit" : `${p.toLocaleString("en-US")} past the limit`],
                   bar: c && h.hist.drawn !== false
                     ? { measure, label: name, unit: h.hist.unit || "", noun: h.hist.noun || "element",
                         from: b.from, to: b.to, first: i === 0, last: end, past: p > 0 && p === c,
                         count: c, seen: isNum(b.seen) ? b.seen : null } : null });
      out.push({ build: h.build, from: b.from, to: b.to, count: c, px: bx, w });
    });
  });
  if (K > 1) {
    const lg = svgEl("g", { class: "pl-key" }, svg);
    let x = o.width - MARGIN.r;
    [...hists].reverse().forEach((h, ri) => {
      const k = K - 1 - ri;
      x -= textWidth(text(lg, x, 17, `#${h.build}`, "pl-tick", "end")) + 5;
      const s = svgEl("rect", { class: "pl-swatch", x: f1(x - 10), y: 8, width: 10, height: 10, rx: 1 }, lg);
      s.style.fillOpacity = String(HIST_OPACITY[Math.min(k, HIST_OPACITY.length - 1)]);
      x -= 26;
    });
  }
  svg.setAttribute("aria-label", `${name} of the ${noun} of ${buildList(hists.map((h) => h.build))}`);
  return { points: out, frame: f };
}

/** Draw `o.kind` into `host` (emptied first). o = { kind, spec, series | hists, fields, width, height,
 *  onHover(info, el), onLeave(), onPick(build, info) }. Returns { points, frame } - each mark's build and pixel place. */
export function drawChart(host, o) {
  host.replaceChildren();
  const W = Math.max(240, Math.round(o.width || 600)), H = Math.max(180, Math.round(o.height || 300));
  const opts = { ...o, width: W, height: H };
  const svg = svgEl("svg", { class: `pl-svg pl-kind-${o.kind}`, width: W, height: H, viewBox: `0 0 ${W} ${H}`,
                             role: "group" }, host);
  if (o.kind === "histogram") return drawHist(svg, host, opts);
  if (o.kind === "bar") return drawBar(svg, host, opts);
  return drawXY(svg, host, opts);
}
