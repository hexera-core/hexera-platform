// Responsibility: The short result screen beside a delivered mesh (revamp 5/5): a one-line verdict, three or four key numbers, the downloads (Everything first, each file, then the Mesh report) and two folded lists - Notes and Hot spots - each grouped by kind.
// Boundaries: pure text in, HTML out, plus one binder for the hot-spot rows and the report download. Everything long - every limit, every place, every hot spot, the per-solver checks, the pairs - lives in the Mesh report (render/mesh_report.py), never in a list here.
// Collaborates with: viewer/viewer.js (mounts it), viewer/fea_results.js (the FEA block's short lines), api/v1/simulation.py (GET /report.html), render/download.js (fresh links).
import { esc, fmtBytes, sigHalfUp } from "../core/format.js";
import { downloadAttrs } from "../render/download.js";
import { roundNumbers, asksWords } from "../render/outcome.js";
// a limit as every screen writes it (two decimals below 1, "limit 0.10"; a degree sign on the number): 07's rule
import { fmtValue } from "../workspace/measures/ramp.js";

/* an attribute value: esc() leaves quotes alone */
const attr = (s) => esc(s).replace(/"/g, "&quot;");

const ICON = {
  pass: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.2l2.3 2.3 4.7-5"/></svg>',
  // a pass with notes is still a pass: the same tick, in a quieter tone (no warning mark)
  notes: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.2l2.3 2.3 4.7-5"/></svg>',
  fail: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M3.2 3.2l5.6 5.6M8.8 3.2L3.2 8.8"/></svg>',
  // not a pass: an exclamation mark in the warning tone (a repair that left problems, or a part some meshers refuse)
  warn: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M6 2.8v4"/><path d="M6 9.2v.01"/></svg>',
  // nothing to judge: a neutral dash, never a tick
  info: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M3.5 6h5"/></svg>',
  down: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.5v8M4.5 7L8 10.5 11.5 7M3 13.5h10"/></svg>',
  file: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M4 2h5l3 3v9H4z"/></svg>',
  report: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M4 2h5l3 3v9H4z"/><path d="M6 8h4M6 10.5h4"/></svg>',
  chev: '<svg class="rp-chev" viewBox="0 0 10 10" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3.5 2l3 3-3 3"/></svg>',
};

/** The one-line verdict: {cls: pass|notes|warn|fail, head, sub}. Read from what the run said, never guessed: the
 *  run's own outcome (`opts.outcome`, the API's review_outcome) is the same word the chat and the run box say. */
export function verdictOf(opts = {}, fea = null) {
  const outcome = fea && fea.check ? fea.check.outcome : "";
  // CLEAN SCREEN (14 Dec): the head is the verdict; a second line only when there is something to do about it - a
  // pass needs no "Your mesh is ready." under it (the Download button says that)
  if (opts.unreviewed) return { cls: "fail", head: "Not signed off.", sub: "The mesh is valid, but the review did not pass it." };
  if (outcome === "fail" || (opts.metrics && opts.metrics.pass === false))
    return { cls: "fail", head: "Failed.", sub: "This mesh did not pass its checks." };
  // A MESH DELIVERED WITH CONCERNS is not a pass (the car of 3 Dec read "Passed with notes" here, "with concerns"
  // in the chat): the same words as the chat and the review row
  // the concerns and the figures past a limit are listed once, in the chat's closing message: the verdict points there
  if ((opts.concerns || []).length || opts.outcome === "delivered_with_concerns")
    return { cls: "warn", head: "Delivered with concerns.", sub: "Read them in the chat before you rely on it." };
  // WORD-tmp1: A TYPED ASK THE MESH MISSED is never a pass: the count in the words the chat and the run box say
  if (opts.outcome === "asks_not_met" || asksWords(opts.asks)) {
    const missed = asksWords(opts.asks) || "something you asked for was not met";
    return { cls: "warn", head: `Delivered, but ${missed}.`, sub: "" };
  }
  // ...and a figure only this page measured (`pageNotes`), or the reviewer's notes, are listed under Notes here
  const notes = (opts.withNotes || []).length || opts.outcome === "passed_with_notes"
    || outcome === "concerns" || outcome === "unmeasured" || Number(opts.pageNotes) > 0;
  if (notes) return { cls: "notes", head: "Passed with notes.", sub: "" };
  return { cls: "pass", head: "Passed.", sub: "" };
}

export function verdictHtml(v) {
  return `<p class="rp-verdict ${v.cls}" role="status"><span class="rp-vm" aria-hidden="true">${ICON[v.cls]}</span>`
    + `<span class="rp-vt"><b class="v-title">${esc(v.head)}</b>${v.sub ? ` <span class="rp-vsub">${esc(v.sub)}</span>` : ""}</span></p>`;
}

/** "9 min 40 s" from two server times; "" when either is missing. */
export function tookWords(from, to) {
  const a = Date.parse(from || ""), b = Date.parse(to || "");
  if (!Number.isFinite(a) || !Number.isFinite(b) || b < a) return "";
  const s = Math.round((b - a) / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), h = Math.floor(m / 60);
  if (h) return `${h} h ${m % 60} min`;
  return `${m} min${s % 60 ? ` ${s % 60} s` : ""}`;
}

/* THREE FIGURES, AS THE CHAT SAYS THEM (S05-04: the panel read 0.582, the chat 0.583 for one value): the server
   writes a measure to four figures (verdict_limits.words, ":.4g") and the chat rounds that to three, so the panel
   rounds the same way - through four figures - and both say 0.583; half up on those digits, as the chat rounds
   (live run 1, 15 Dec: 1.065 read 1.06 here and 1.07 in the chat - core/format.halfUp) */
// three significant figures, in plain digits: a figure too small to matter reads 0, never "1.35e-10"
/* A NUMBER AS THE PANEL SAYS IT: three significant figures, half up - the viewer's legend says its ends the same way
   (live run 4, 16 Dec: the legend's 2.97 / 0.04 beside the panel's 2.98 / 0.0352) */
export const three = (v) => {
  const n = sigHalfUp(Number(Number(v).toPrecision(4)), 3);
  if (!Number.isFinite(n)) return String(v);
  if (Math.abs(n) < 1e-4) return "0";
  return Math.abs(n) >= 1e21 ? n.toString() : n.toLocaleString("en-US", { maximumSignificantDigits: 3, useGrouping: false });
};

/* CHAT-N6: the elements through a wall as ONE figure on every screen - two significant figures ("0.86", "2.6", "12"),
   as the result note and the chat say it (contracts/narration.wall_count); the panel read "0.9" beside their "0.86" */
const wallCount = (v) => {
  const x = Number(v);
  const d = Math.abs(x) < 1 ? 2 : Math.abs(x) < 10 ? 1 : 0;
  return `${Number(x.toFixed(d))}`;
};

/** What the mesh is made of, in the route's own word (the run box's, contracts/narration.count_noun): a shell's
 *  "shell elements", an FEA mesh's "elements", a flow mesh's "cells". */
export function countNoun(surf = {}) {
  const fea = surf && surf.fea;
  // NOTE-spec28: the server's own word for this mesh's count when it sends one (a brick mesh: "bricks")
  const own = fea && typeof fea.noun === "string" ? fea.noun.trim() : "";
  if (/^[a-z][a-z ]{2,30}$/.test(own)) return own;
  return !fea ? "cells" : fea.shell ? "shell elements" : "elements";
}

/** The viewer's count line: "685 shell elements", "1,553,935 cells"; the boundary faces drawn when the mesh's own
 *  count is unknown, named as such. */
export function countLabel(surf = {}, faces = 0) {
  const fea = (surf && surf.fea) || null;
  const n = Number((fea && fea.elements) || (surf && surf.cell_count) || 0);
  return n > 0 ? `${n.toLocaleString()} ${countNoun(surf)}` : `${Number(faces || 0).toLocaleString()} boundary faces`;
}

/** A length in the part's unit, as an engineer says it: a metre mesh's 0.049 is "49 mm", never "0.049 m" beside
 *  every other size in mm (live walk 3 Dec); a length of a metre or more stays in metres. */
export function lengthWords(v, units = "m") {
  const two = (x) => Number(Number(x).toPrecision(2)).toString();
  if (!Number.isFinite(Number(v))) return "";
  if (units === "m" && Math.abs(v) < 1) return `${two(v * 1000)} mm`;
  return `${two(v)} ${units}`;
}

/* WHICH MEASURE THE WORST-ELEMENT FIGURE IS, by name (live walk 3 Dec: "Worst quality 0.148 needs 0.01+" named no
   measure and read as a lax bar): a solid's scaled Jacobian, a delivered shell's Jacobian (engines/shell_delivery) */
const WORST_ELEMENT = { fea_min_scaled_jacobian: "Worst scaled Jacobian", shell_jacobian_ratio: "Worst Jacobian" };

/** The key numbers: [{k, v, sub}] - the size, the worst element by its measure's name against its limit, the
 *  thinnest wall, the time. */
export function keyNumbers(surf = {}, opts = {}) {
  const out = [];
  const fea = surf.fea || null, q = surf.quality || {};
  if (fea && fea.panel) return engineerNumbers(fea.panel, opts);
  const cells = Number((fea && fea.elements) || surf.cell_count || q.cells || 0);
  // WORD-tmp7: a built count in full digits ("1,553,935", never "1.55M"), as the chat and the run box say it
  // (`count`: the figure the viewport's own count line already shows - a screen that has that line leaves it out)
  if (cells > 0) out.push({ k: fea ? "Elements" : "Cells", v: cells.toLocaleString("en-US"), title: cells.toLocaleString("en-US"), count: true });
  if (fea) {
    const rows = (fea.check && fea.check.rows) || [];
    const sj = rows.find((r) => WORST_ELEMENT[r.key]);
    // the figure and the limit the check holds it to (an engineer knows a perfect element is 1)
    if (sj && typeof sj.measured === "number")
      out.push({ k: WORST_ELEMENT[sj.key], v: three(sj.measured),
                 sub: `limit ${fmtValue(sj.limit)}`, title: "1 is a perfect element", bad: sj.ok === false });
    const tw = fea.through_wall || {};
    // the thinnest wall in elements across it, two figures ("2.6", "0.86" elements across, never "All 2.56+ across")
    if (tw.ok) out.push({ k: "Thinnest wall", v: tw.min != null ? wallCount(tw.min) : "OK",
                          sub: tw.min == null ? "2 or more elements across"
                            : wallCount(tw.min) === "1" ? "element across" : "elements across" });
    else if ((tw.short || []).length) out.push({ k: "Thin walls", v: `${tw.short.length}`, sub: "under 2 elements across", bad: true });
  } else if (typeof q.max_non_ortho === "number") {
    const lim = surf.quality_fields && surf.quality_fields.metrics && surf.quality_fields.metrics.non_ortho
      && surf.quality_fields.metrics.non_ortho.limit;
    const over = typeof lim === "number" && q.max_non_ortho > lim;
    // just over its limit reads as over: "65.01°", never "65°" beside "limit 65°"
    const v = over && three(q.max_non_ortho) === three(lim) ? Number(q.max_non_ortho.toFixed(2)) : three(q.max_non_ortho);
    out.push({ k: "Worst non-ortho", v: `${v}°`, sub: typeof lim === "number" ? `limit ${fmtValue(lim, "°")}` : "", bad: over });
    const sk = skewOf(surf);
    if (sk) out.push({ k: "Worst skewness", v: three(sk.max), sub: sk.limitWords, bad: sk.over > 0 });
  }
  const took = tookWords(opts.createdAt, opts.endedAt);
  // a run started again after its machine was lost took longer than its mesh: the time says why
  const r = Number(opts.restarts) || 0;
  if (took) out.push({ k: "Time", v: took, sub: r ? (r === 1 ? "restarted once" : `restarted ${r} times`) : "" });
  return out.slice(0, 4);
}

/* THE AI MESH ENGINEER'S MESH (addendum 1, section 9): the panel's numbers in the main view, read from the job record
   for the delivered mesh - the same numbers the chat quotes: the count with what the elements are, the worst element
   and how many are under the floor, the size range, the largest size step between neighbours, and the time */
function engineerNumbers(p = {}, opts = {}) {
  const out = [];
  const n = Number(p.elements || 0);
  if (n > 0) out.push({ k: "Elements", v: n.toLocaleString("en-US"), sub: p.element_words || "", title: n.toLocaleString("en-US") });
  // the node count, beside the elements (the approved mock, 16 Dec)
  if (Number(p.nodes) > 0) out.push({ k: "Nodes", v: Number(p.nodes).toLocaleString("en-US") });
  if (typeof p.worst_shape === "number") {
    const under = Number(p.under_floor || 0), floor = fmtValue(p.floor || 0.1);
    out.push({ k: "Worst element", v: three(p.worst_shape), title: "gmsh minSICN: 1 is a perfect element",
               sub: `1 is perfect · ${under ? under.toLocaleString("en-US") : "none"} under ${floor}`,
               bad: under > 0 });
  }
  if (typeof p.size_min_mm === "number" && typeof p.size_max_mm === "number")
    out.push({ k: "Element sizes", v: `${three(p.size_min_mm)} – ${three(p.size_max_mm)} mm`,
               sub: typeof p.size_median_mm === "number" ? `median ${three(p.size_median_mm)} mm` : "" });
  if (typeof p.growth_max === "number")
    out.push({ k: "Growth", v: `${three(p.growth_max)}×`, sub: "largest size step between neighbours" });
  const took = tookWords(opts.createdAt, opts.endedAt);
  const r = Number(opts.restarts) || 0;
  if (took) out.push({ k: "Time", v: took, sub: r ? (r === 1 ? "restarted once" : `restarted ${r} times`) : "" });
  return out;
}

/* THE SKEWNESS AND ITS LIMIT (face_quality.attach_quality_fields: {limit, boundary_limit, max, n_over}): the limit
   is said beside the figure, inside and at the walls when they differ */
function skewOf(surf = {}) {
  const q = (surf && surf.quality) || {}, m = surf && surf.quality_fields && surf.quality_fields.metrics;
  const s = (m && m.skewness) || {};
  const max = typeof s.max === "number" ? s.max : q.max_skewness;
  if (typeof max !== "number") return null;
  const lim = typeof s.limit === "number" ? s.limit : null, wall = typeof s.boundary_limit === "number" ? s.boundary_limit : null;
  const limitWords = lim == null ? "" : wall != null && wall !== lim ? `limit ${fmtValue(lim)} · ${fmtValue(wall)} at walls` : `limit ${fmtValue(lim)}`;
  return { max, lim, wall, over: Number(s.n_over) || 0, limitWords };
}

/** A CFD mesh's figures past their limit, as notes in the server's shape ("title - why: measured x, limit y").
 *  `said`: the notes the run already gave - a measure one of them names is not said again (the car of 3 Dec listed
 *  its non-orthogonality twice, "77.4" and "77.42"). */
export function cfdPastLimit(surf = {}, said = []) {
  return cfdPastRows(surf).filter((r) => !r.said(said)).map((r) => r.text);
}

/* a CFD mesh's measures past their limit as rows: the words, the count past the limit and what it counts (the
   stored spread's own word: non-orthogonality and skewness are judged face by face) */
function cfdPastRows(surf = {}) {
  const q = (surf && surf.quality) || {}, m = (surf && surf.quality_fields && surf.quality_fields.metrics) || {};
  const named = (re) => (said) => (said || []).some((t) => re.test(String(t || "")));
  const noun = (md, dflt) => (md && md.spread && md.spread.noun) || dflt;
  // ONE NUMBER (RESULT-4): the count is the stored spread's - the same the scale's line, the areas and the chat say
  const counted = (md, dflt) => (md && md.spread && typeof md.spread.past === "number" ? md.spread.past : dflt);
  const out = [];
  // RESULT-4: a limit the user typed on the cells, past somewhere: its own count and places at THAT limit (the run's
  // closing message lists it, so it is never a note only this page found)
  const asks = (surf && surf.quality_fields && surf.quality_fields.asks) || {};
  Object.values(asks).forEach((a) => {
    const s = a && a.spread;
    if (!s || !(s.past > 0)) return;
    const metric = a.metric && m[a.metric] ? a.metric : null;
    const own = metric && Math.abs(Number(m[metric].limit) - Number(a.limit)) <= 1e-9 * Math.max(1, Math.abs(Number(a.limit)));
    out.push({ key: `ask:${a.id}`, said: () => true, count: s.past, noun: s.noun || "cell", yours: true, metric,
      places: Array.isArray(s.worst) && s.worst.length ? { worst: s.worst } : null,
      ask: { limit: Number(a.limit), op: a.op }, spread: own ? null : s,
      // (the worst placed is the worst there is: the spread keeps the worst first)
      // the report's own line ("Non-orthogonality under 5: not fully met - 33.3% of cells (2) are over 5°")
      text: a.line || a.said || "Your limit" });
  });
  const no = m.non_ortho, lim = no && no.limit;
  if (typeof q.max_non_ortho === "number" && typeof lim === "number" && q.max_non_ortho > lim)
    out.push({ key: "max_non_ortho", metric: "non_ortho", said: named(/non-?orthogonal/i),
      count: counted(no, typeof no.n_over === "number" ? no.n_over : null), noun: noun(no, "face"),
      text: `Worst non-orthogonality (degrees) - the solver needs care with these cells: measured ${Number(q.max_non_ortho.toFixed(2))}, limit at most ${three(lim)}` });
  const sk = skewOf(surf);
  if (sk && sk.over > 0 && sk.lim != null)
    out.push({ key: "max_skewness", metric: "skewness", said: named(/skew/i), count: counted(m.skewness, sk.over),
      noun: noun(m.skewness, "face"),
      text: `Worst skewness: measured ${Number(sk.max.toFixed(2))}, limit at most ${three(sk.lim)}${sk.wall != null && sk.wall !== sk.lim ? ` (${three(sk.wall)} at walls)` : ""}` });
  return out;
}

/** RESULT-4: EVERY QUALITY ROW PAST ITS LIMIT, as the Notes list shows it - its words (the server's), its count
 *  past the limit and, when the view can take the user there, `go` and its `key`. An FEA mesh's rows are its check's
 *  rows judged not met (ok === false): a row the heatmap reads (`metric`, linked on the worker at the same limit) or
 *  whose elements were placed (`places`) can be gone to; a row with neither is listed with its count when it has one.
 *  `said`: the run's own notes - a row they already name is `said` (the chat lists it; the panel lists only its count
 *  and the way to it). [{text, key, count, noun, go, said, metric, places}] */
export function pastRows(surf = {}, said = []) {
  const fea = surf && surf.fea;
  const metrics = (surf && surf.quality_fields && surf.quality_fields.metrics) || {};
  if (!fea) {
    return cfdPastRows(surf).map((r) => ({ ...r, said: r.said(said), go: !!metrics[r.metric] }));
  }
  const rows = ((fea.check && fea.check.rows) || []).filter((r) => r && r.ok === false && !r.told);
  return rows.map((r) => {
    const places = r.places && Array.isArray(r.places.worst) && r.places.worst.length ? r.places : null;
    const metric = r.metric && metrics[r.metric] ? r.metric : null;
    const count = typeof r.past_count === "number" ? r.past_count
      : /_nastran_past$/.test(String(r.key || "")) && typeof r.measured === "number" ? r.measured : null;
    // (a count the worker took from the measure's spread says that spread's word: "surface face" on a model's skin)
    // RESULT-4: a limit the user typed counts and places its elements past THEIR limit ("4 elements past your limit")
    const yours = r.past_of === "yours";
    return { text: r.words || r.label, key: String(r.key || ""), count, noun: String(r.past_noun || "element"), metric, places,
             yours, ask: r.ask || null, spread: r.spread || null,
             go: !!(metric || places), quality: count != null || !!metric || !!places };
  });
}

/** WHAT THE MESH IS MADE OF, in one plain line under the key numbers (S03-12 / S05-18 / S05-06: the element type,
 *  the size and a shell's thickness were only in folds): "10-node tets · about 2.5 mm", "4-node quads, 99% quads ·
 *  1.5 mm thick". Read from the FEA block (engines/fea_results, engines/shell_delivery): `element_words` and
 *  `typical_size_mm` when the server sends them, else a solid's element from its summary ("(10-node)") and a
 *  shell's from its quad and triangle counts; a shell's thickness from `shell.walls_mm`. "" for a flow mesh. */
export function meshLine(surf = {}) {
  const fea = (surf && surf.fea) || null;
  if (!fea) return "";
  const out = [], sh = fea.shell || null;
  if (fea.element_words) out.push(String(fea.element_words));
  else if (sh) {
    const q = Number(sh.quads) || 0, t = Number(sh.trias) || 0, n = q + t;
    // a mesh with any triangle is never "100% quads"
    if (n) out.push(!t ? "4-node quads" : !q ? "3-node triangles" : `4-node quads, ${Math.min(99, Math.round((100 * q) / n))}% quads`);
  } else {
    const m = String(fea.summary || "").match(/tetrahedra \((\d+)-node\)/);
    if (m) out.push(`${m[1]}-node tets`);
  }
  if (Number(fea.typical_size_mm) > 0) out.push(`about ${three(fea.typical_size_mm)} mm`);
  if (sh) {
    const w = (sh.walls_mm || []).map(Number).filter((x) => x > 0);
    if (w.length) {
      const lo = Math.min(...w), hi = Math.max(...w);
      out.push(lo === hi ? `${three(lo)} mm thick` : `${three(lo)} to ${three(hi)} mm thick`);
    }
  }
  return out.join(" · ");
}

/** A repair that changed nothing, said once as a fact under the mesh's numbers ("Repair: nothing needed"), in place of
 *  a Repair tab with nothing in it (Areen, dev, 18 Dec). `text` is the whole line; "" says nothing. */
export function repairNoteHtml(job, text) {
  return text ? `<p class="rp-repair" id="rp-repair-${attr(job)}">${esc(text)}</p>` : "";
}

export function keyNumbersHtml(list) {
  if (!list.length) return "";
  return `<dl class="rp-keys">${list.map((x) => `<div${x.bad ? ' class="bad"' : ""}><dt>${esc(x.k)}</dt>`
    + `<dd${x.title ? ` title="${attr(x.title)}"` : ""}>${esc(x.v)}${x.sub ? `<small>${esc(x.sub)}</small>` : ""}</dd></div>`).join("")}</dl>`;
}

/** A file's label in two parts: its short name, and the caveat the server adds after a dash
 *  ("Nastran bulk data (.bdf) - not yet tested in the real solver") - shown as a small tag and a
 *  tooltip, never as label text. */
export function fileLabel(label) {
  const t = String(label || "").trim();
  const dash = t.indexOf(" - ");
  const name = dash > 0 ? t.slice(0, dash) : t;
  const note = dash > 0 ? t.slice(dash + 3).trim() : "";
  const tag = !note ? "" : /^not yet tested/i.test(note) ? "untested" : /not yet tested/i.test(note) ? "partly tested" : "note";
  return { name, note, tag };
}

/** The downloads: ONE "Download" button that opens a short menu - Everything (the one bundle)
 *  first, then the solver files by short name and size (the OpenFOAM case, Fluent, EnSight; an FEA
 *  mesh's decks), then the Mesh report, then the small reports. ParaView joins the menu above the
 *  Mesh report, and a thermal model's files at its end, when the mesh is read (viewer.js,
 *  thermal_results.js). */
export function downloadsHtml(job, files = [], { report = "" } = {}) {
  const list = files.filter((f) => f && f.type !== "video");
  const bundle = list.filter((f) => f.type === "mesh_bundle");
  const solver = list.filter((f) => f.type === "mesh");
  const small = list.filter((f) => f.type !== "mesh_bundle" && f.type !== "mesh");
  const row = (f, main) => {
    const l = fileLabel(main ? "" : (f.label || f.type));
    const title = main ? (f.label ? `${f.label}: case folder, solver files, report` : "Case folder, solver files, report") : (l.note || l.name);
    return `<a class="v-dlbtn rp-dl${main ? " rp-all" : ""}" role="menuitem" href="${attr(f.url || "#")}"${downloadAttrs(job, f)}`
      + ` download target="_blank" rel="noopener" title="${attr(title)}">`
      + `${main ? ICON.down : ICON.file}<b>${esc(main ? "Everything" : l.name)}</b>`
      + (l.tag ? `<em class="rp-tag">${esc(l.tag)}</em>` : "")
      + `<span>${fmtBytes(f.size)}</span></a>`;
  };
  const all = bundle[0];
  const trig = `<button type="button" class="rp-dltrig" id="v-dltrig-${attr(job)}" aria-haspopup="menu" aria-expanded="false"`
    + ` aria-controls="v-dlmenu-${attr(job)}">${ICON.down}<b>Download</b>`
    + (all ? `<span>${fmtBytes(all.size)}</span>` : "") + `<i class="rp-dlcaret" aria-hidden="true"></i></button>`;
  // RESULT-5: the sign-off report sits beside Download, one press away
  return (report ? `<div class="rp-dlrow">${trig}${report}</div>` : trig)
    + `<div class="rp-dlmenu" id="v-dlmenu-${attr(job)}" role="menu" hidden>`
    + bundle.map((f) => row(f, true)).join("") + solver.map((f) => row(f, false)).join("")
    + `<a class="v-dlbtn rp-dl rp-report" role="menuitem" href="#" id="v-report-${attr(job)}" title="Every limit, place, hot spot and check, as a page you can print">`
    + `${ICON.report}<b>Mesh report</b><span>HTML</span></a>`
    + small.map((f) => row(f, false)).join("") + `</div>`;
}

/** RESULT-5: the "Report" button - the delivered run's sign-off report, the page to print and sign. Only on a result
 *  that holds it (the worker writes it for a delivered mesh) and never while a run is going: "" otherwise, never a
 *  dead button. A click asks for a fresh link like every download (render/download.js). */
export function signoffHtml(job, files = [], { live = false } = {}) {
  const f = (files || []).find((x) => x && x.type === "signoff_report");
  if (!f || live) return "";
  return `<a class="rp-signoff" href="${attr(f.url || "#")}"${downloadAttrs(job, f)} download target="_blank" rel="noopener"`
    + ` title="What you asked for, the quality and the pictures on one page, to print and sign">${ICON.report}<b>Report</b></a>`;
}

/** The Download button opens and closes its menu; Escape or a click elsewhere closes it. */
export function bindDownloadMenu(root) {
  const trig = root && root.querySelector(".rp-dltrig"), menu = root && root.querySelector(".rp-dlmenu");
  if (!trig || !menu || trig.__menu) return;
  trig.__menu = true;
  const set = (open) => { menu.hidden = !open; trig.setAttribute("aria-expanded", open ? "true" : "false"); };
  trig.addEventListener("click", (e) => { e.stopPropagation(); set(menu.hidden); });
  document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target) && e.target !== trig) set(false); });
  root.addEventListener("keydown", (e) => { if (e.key === "Escape" && !menu.hidden) { set(false); trig.focus(); } });
}

/* A NOTE as a title and a short why. The server's words carry a list of places ("... . At (1, 2, 3) mm; (4, 5, 6) mm"
   - verdict_limits.words, or the older "measured (1, 2, 3) mm, ...") and long reasons after a dash; the places go
   to the report, the reason is cut to its first part. */
export function noteParts(text, { asTyped = false, withLimit = false } = {}) {
  let t = String(text || "").trim().replace(/^important\s*[:-]\s*/i, "").replace(/^reviewer note:\s*/i, "");
  let places = false;
  const at = t.match(/^(.*?)\.\s+At\s+\(\s*-?\d.*$/);
  if (at) { t = at[1]; places = true; }
  const m = t.match(/^(.*?):\s*measured\s+(.*?)(?:,\s*limit\s+(.*))?$/i);
  let measured = "";
  if (m) {
    t = m[1];
    // RESULT-7: a solver's row says its limit beside the measured value ("0.552 · limit at least 0.707")
    if (/\(\s*-?\d/.test(m[2])) places = true; else measured = withLimit && m[3] ? `${m[2]} · limit ${m[3]}` : m[2];
  }
  const dash = t.indexOf(" - ");
  let title = dash > 0 ? t.slice(0, dash) : t, why = dash > 0 ? t.slice(dash + 3) : "";
  why = why.split(/;\s+/)[0];
  if (places) why = (why ? why.replace(/[.\s]+$/, "") + ". " : "") + "Each place is in the Mesh report.";
  // a name the user gave (an opening, a part) stays as they typed it
  if (!asTyped) {
    title = title.charAt(0).toUpperCase() + title.slice(1);
    if (why) why = why.charAt(0).toUpperCase() + why.slice(1);
  }
  return { title: roundNumbers(title), why: roundNumbers(why), measured: roundNumbers(measured) };
}

/* RESULT-4: how many are past a limit, in the measure's own word ("4 elements past the limit", "1 face") */
export function pastWords(count, noun = "element", yours = false) {
  const n = Number(count);
  if (!Number.isFinite(n) || n < 0) return "";
  const word = String(noun || "element");
  return `${n.toLocaleString("en-US")} ${n === 1 ? word : `${word}s`} past ${yours ? "your" : "the"} limit`;
}

/** A note: the server's words (a string), or a row past its limit ({text, count, noun, key, go}) - its count said
 *  under its title and, when `go`, a button that takes the view to those elements (data-row = its key). */
function noteItemHtml(it) {
  const row = it && typeof it === "object" ? it : { text: it };
  const p = noteParts(row.text, { asTyped: !!row.asTyped, withLimit: !!row.withLimit });
  const cnt = row.countText || (row.count != null ? pastWords(row.count, row.noun, !!row.yours) : "");
  // the count said once (dev 14 Dec: "12 elements past your limit" over "0.0135% of elements (12) are over 2.7")
  const why = String(p.why || "").replace(/ \((\d[\d,]*)\)/, (m, n) => (cnt && cnt.startsWith(n + " ") ? "" : m));
  const inner = `<b>${esc(p.title)}</b>${p.measured ? `<span class="rp-c">${esc(p.measured)}</span>` : ""}`
    + (cnt ? `<span class="rp-cnt">${esc(cnt)}</span>` : "")
    + (why ? `<span class="rp-why">${esc(why)}</span>` : "") + (row.keyHtml || "");
  return row.go && row.key
    ? `<button type="button" class="rp-kind rp-past${row.met ? " rp-met" : ""}" data-row="${attr(row.key)}" aria-pressed="false" title="Show them on the mesh">${inner}</button>`
    : `<div class="rp-kind">${inner}</div>`;
}

/* RESULT-9: WHERE, ON A FLOW MESH. The wall layers as the run counted them, face by face (place_index_cfd.
   wall_layer_state: 0 none, 1 fewer than asked, 2 every layer asked), and the openings the user placed that the mesh
   does not have, each where it was placed when the run knows it. The colours the view paints the walls with: */
export const LAYER_RGB = { 2: [120, 160, 150], 1: [236, 180, 92], 0: [226, 44, 44] };
const n0 = (n) => Number(n).toLocaleString("en-US");
const dot = (k) => `<i style="background:rgb(${LAYER_RGB[k].join(",")})"></i>`;

/** The wall layers' row: the run box's own figure in its own words (contracts/narration.layer_cover_words: snappy's
 *  "98% of the wall-layer cells asked were built" is no share of the walls), then the wall faces with none and with
 *  fewer than asked OUT OF the wall faces counted, so the numbers add up on the row; null when the result holds no
 *  layer per face. A click colours the walls and frames the largest place without layers. */
export function layerRow(surf = {}) {
  const L = surf && surf.quality_fields && surf.quality_fields.layers;
  if (!L || !L.faces || !L.patches || !Object.keys(L.patches).length) return null;
  const f = L.faces, asked = Number(L.asked) || 0;
  const said = String(L.coverage_words || "");
  const text = said ? said.charAt(0).toUpperCase() + said.slice(1)
    : typeof L.coverage_pct === "number" ? `Wall layers on ${Math.round(L.coverage_pct)}% of the walls`
    : `Every layer asked on ${Math.round((L.area_pct && L.area_pct.all) || 0)}% of the walls`;
  const total = (Number(f.none) || 0) + (Number(f.fewer) || 0) + (Number(f.all) || 0);
  // "171 of 49,709 wall faces have none, 1,632 have fewer than the 8 asked" - the first count names the total
  const has = (n) => (n === 1 ? "has" : "have");
  const parts = [];
  if (f.none) parts.push(`${n0(f.none)} of ${n0(total)} wall faces ${has(f.none)} none`);
  if (f.fewer) parts.push(`${n0(f.fewer)}${parts.length ? "" : ` of ${n0(total)} wall faces`} ${has(f.fewer)} fewer than the ${
    asked} asked`);
  // met: every wall face has every layer asked - a click still paints the walls, but the row never reads as a fault
  return { text, key: "layers", view: "layers", go: true, hint: "Wall layers", met: !f.none && !f.fewer,
           countText: parts.length ? parts.join(", ") : `All ${asked} layers on every wall face`,
           keyHtml: `<span class="rp-lkey">${dot(2)}All asked${dot(1)}Fewer${dot(0)}None</span>` };
}

/** The openings the user placed that were not meshed: a row each, its name and the sentence the run told; one the run
 *  knows the place of rings it on the mesh. */
export function openingRows(surf = {}) {
  return ((surf && surf.openings_missed) || []).filter((o) => o && o.name).map((o) => {
    const at = Array.isArray(o.at) && o.at.length === 3 && o.at.every(Number.isFinite) ? o.at : null;
    return { text: `${o.name}${o.words ? ` - ${o.words}` : ""}`, key: `opening:${o.name}`, view: "opening", go: !!at,
             asTyped: true, hint: o.name,
             places: at ? { worst: [[...at, 0]] } : null, ring: Number(o.radius) > 0 ? Number(o.radius) : 0,
             countText: at ? "" : "The run did not record where it was placed" };
  });
}

/** The groups these rows are listed in, after the rows past a limit. */
export function whereGroups(surf = {}) {
  const lay = layerRow(surf), op = openingRows(surf);
  return [{ kind: "Wall layers", items: lay ? [lay] : [] },
          { kind: "Openings you placed that were not meshed", items: op }];
}

/** RESULT-7: THE SOLVERS a result can be checked against - [{key, name, checks}] counted on the worker against each
 *  solver's own default limits (render/solver_checks; quality_fields.solver_checks). [] when none were counted. */
export function solverChecks(surf = {}) {
  const s = surf && surf.quality_fields && surf.quality_fields.solver_checks;
  return ((s && s.solvers) || []).filter((x) => x && x.key && Array.isArray(x.checks) && x.checks.length);
}

/** The solver the user's own words named ("for Nastran", "Abaqus deck"), when the result can be checked against it;
 *  "" otherwise. `texts`: the run's notes as the notes reader wrote them. */
export function namedSolver(texts = [], solvers = []) {
  const said = (texts || []).map((t) => String((t && t.text) || t || "")).join(" ");
  const names = { nastran: /\b(msc\s*)?nastran\b/i, abaqus: /\babaqus\b/i, ansys: /\b(ansys|mapdl)\b(?!\s*fluent)/i,
                  openfoam: /\bopen\s*foam\b/i };
  const hit = solvers.find((s) => names[s.key] && names[s.key].test(said));
  return hit ? hit.key : "";
}

const OP_WORDS = { "<": "at least", "<=": "above", ">": "at most", ">=": "under" };
const fig = (v) => (typeof v === "number" && Number.isFinite(v) ? String(Number(v.toPrecision(4))) : "-");

/** One solver's checks as the Notes list's rows (pastRows' form): each check past its limit with its true count and
 *  the way to its elements, then one plain line for the checks it meets. `test` outlines a flow mesh's faces past
 *  the solver's own limit when its figure is the heatmap's. */
export function presetRows(solver) {
  const checks = (solver && solver.checks) || [];
  const past = checks.filter((c) => c.past > 0);
  const rows = past.map((c) => {
    const u = c.unit || "";
    const lim = c.limit;
    const n = Number(c.past);
    const places = c.places && Array.isArray(c.places.worst) && c.places.worst.length ? c.places : null;
    const metric = c.metric || null;
    // a value AT the limit, to one part in a hundred thousand, is judged as at it (contracts/solver_limits.AT_PART)
    const e = 1e-5 * Math.max(1, Math.abs(Number(lim))), L = Number(lim);
    const past = { ">": (v) => v > L + e, ">=": (v) => v >= L - e, "<": (v) => v < L - e, "<=": (v) => v <= L + e }[c.op];
    return { text: `${c.words}, ${c.elements}: measured ${fig(c.worst)}${u}, limit ${OP_WORDS[c.op] || c.op} ${fig(lim)}${u}`,
             key: `check:${solver.key}:${c.key}`, count: n, noun: c.element,
             countText: `${n.toLocaleString("en-US")} ${n === 1 ? c.element : c.elements} past ${solver.name}'s limit`,
             metric, test: metric && past ? past : null,
             places, go: !!(places || metric), quality: true, withLimit: true };
  });
  const ok = checks.length - past.length;
  // (only the checks measured here: never read as every check the solver has)
  if (ok) rows.push({ met: true, text: past.length
    ? `The other ${ok} ${solver.name} check${ok === 1 ? "" : "s"} we measure ${ok === 1 ? "is" : "are"} met`
    : `Every ${solver.name} check we measure is met (${ok})` });
  return rows;
}

/** The quiet choice above the Notes: "Check against: Our limits / Nastran / ...", and when a solver is chosen one
 *  line saying the result itself is unchanged. "" when the result holds no solver's counts. */
export function checkChoiceHtml(job, solvers = [], chosen = "") {
  if (!solvers.length) return "";
  const opt = (v, t) => `<option value="${attr(v)}"${v === chosen ? " selected" : ""}>${esc(t)}</option>`;
  // ONE STATUS LINE (14 Dec): "Limits  Ours ▾" at the right of "Hot spots"; the note goes on the line under it
  // the approved mock (16 Dec): "Check against  Hexera limits ▾" under Download and Report
  return `<div class="rp-check"><label for="v-check-${attr(job)}">Check against</label>`
    + `<select id="v-check-${attr(job)}" class="rp-checksel" aria-label="Check against">${opt("", "Hexera limits")}${solvers.map((s) => opt(s.key, s.name)).join("")}</select>`
    + `</div>`
    + (chosen ? `<p class="rp-checknote">The result stays judged on the run's own limits.</p>` : "");
}

/** The Notes dropdown, grouped by kind: [{kind, items: [text | {text, count, noun, key, go}]}]. Starts closed. */
export function notesHtml(groups, extra = "") {
  const live = groups.filter((g) => (g.items || []).length);
  const n = live.reduce((a, g) => a + g.items.length, 0);
  if (!n) return "";
  // a group's head that its one row already starts with ("Wall layers" over "Wall layers on 100% of the walls") is
  // kept for readers and tools but not drawn: never the same words twice
  const same = (g) => live.length === 1 && g.items.length === 1 && String(g.kind || "")
    && String((g.items[0] && g.items[0].text) || g.items[0] || "").toLowerCase().startsWith(String(g.kind).toLowerCase());
  const body = live.map((g) => `<div class="rp-group"><p class="rp-gh${same(g) ? " rp-gh-same" : ""}">${esc(g.kind)}</p>`
    + g.items.map(noteItemHtml).join("") + `</div>`).join("");
  // THE TAG FOLLOWS WHAT IS LISTED: how many are past a limit when any is, else "worth a look" - never "nothing to
  // fix" over a note that says "round it off in CAD" (live walk 3 Dec, R-06 / A18)
  const past = live.filter((g) => g.past).reduce((a, g) => a + g.items.length, 0);
  // every row listed met (a wall-layer row with every layer built, a solver's checks all met): said so
  const allMet = live.every((g) => g.items.every((i) => i && typeof i === "object" && i.met));
  const hint = past ? `${past} past a limit` : allMet ? "all met" : "worth a look";
  return `<details class="rp-drop rp-notes"><summary>${ICON.chev}Notes <span class="rp-n">${n}</span>`
    + `<span class="rp-hint">${hint}</span></summary><div class="rp-body">${body}${extra}</div></details>`;
}

const kindOf = (h) => String(h.shape || h.type || "hot spot");
// "Notch" -> "Notches", "Box" -> "Boxes", "Body" -> "Bodies"; a kind already plural ("Holes") stays
const plural = (k, n) => n === 1 || /s$/.test(k) ? k
  : /(x|z|ch|sh)$/.test(k) ? `${k}es` : /[^aeiou]y$/.test(k) ? `${k.slice(0, -1)}ies` : `${k}s`;

/** Hot spots grouped by kind: [{kind, count, short, ids, why}], the biggest group first. */
export function groupSpots(spots = []) {
  const by = new Map();
  for (const h of spots) {
    const k = kindOf(h);
    if (!by.has(k)) by.set(k, { kind: k, count: 0, short: 0, ids: [], radii: [] });
    const g = by.get(k);
    g.count += 1; g.ids.push(h.id);
    if (h.short) g.short += 1;
    if (typeof h.radius_mm === "number") g.radii.push(h.radius_mm);
  }
  return [...by.values()].sort((a, b) => b.count - a.count || a.kind.localeCompare(b.kind)).map((g) => {
    const lo = Math.min(...g.radii), hi = Math.max(...g.radii);
    // one short line: the radii, and only what is short (the list's own tag says "all refined" when none is)
    const size = g.radii.length ? (lo === hi ? `Radius ${three(lo)} mm` : `Radius ${three(lo)}–${three(hi)} mm`) : "";
    const rule = g.short ? `${g.short} short of the finer cells planned` : "";
    return { kind: g.kind, count: g.count, short: g.short, ids: g.ids, why: [size, rule].filter(Boolean).join(" · ") };
  });
}

/** The Hot spots dropdown. Starts closed; a kind steps through its places on the part. */
export function hotSpotsHtml(spots = []) {
  if (!spots.length) return "";
  const groups = groupSpots(spots);
  const short = groups.reduce((a, g) => a + g.short, 0);
  return `<details class="rp-drop rp-spots"><summary>${ICON.chev}Hot spots <span class="rp-n">${spots.length.toLocaleString()}</span>`
    + `<span class="rp-hint">${short ? `${short} short` : "all refined"}</span></summary><div class="rp-body">`
    + groups.map((g) => `<button type="button" class="rp-kind rp-spotkind" data-kind="${attr(g.kind)}">`
      + `<b>${esc(plural(g.kind.charAt(0).toUpperCase() + g.kind.slice(1), g.count))}</b><span class="rp-c">${g.count.toLocaleString()}</span>`
      + `<span class="rp-why">${esc(g.why)}</span><span class="rp-at" aria-live="polite"></span></button>`).join("")
    + `<p class="rp-foot">Click a kind to step through its places.</p>`
    + `</div></details>`;
}

/** Wire the hot-spot kinds (each click points at the next place of that kind) and the report download. */
export function bindResultPanel(root, job, { spots = [], point = null, isolate = null, fetchReport = null } = {}) {
  if (!root) return null;
  const next = new Map();
  root.querySelectorAll(".rp-spotkind").forEach((btn) => {
    const list = spots.filter((h) => kindOf(h) === btn.dataset.kind);
    btn.onclick = () => {
      const i = next.get(btn.dataset.kind) || 0, h = list[i % list.length];
      next.set(btn.dataset.kind, i + 1);
      root.querySelectorAll(".rp-spotkind").forEach((b) => b.classList.toggle("on", b === btn));
      root.querySelectorAll(".rp-spotkind .rp-at").forEach((s) => { s.textContent = ""; });
      btn.querySelector(".rp-at").textContent = `${(i % list.length) + 1} of ${list.length}`;
      if (isolate) isolate((h.faces || [])[0] || null);
      if (point) point(h.at_m || null);
    };
  });
  const rep = root.querySelector(`#v-report-${CSS.escape(String(job))}`);
  if (rep && fetchReport) {
    rep.onclick = async (e) => {
      e.preventDefault();
      if (rep.dataset.busy) return;
      rep.dataset.busy = "1";
      const lbl = rep.querySelector("span"), was = lbl.textContent;
      lbl.textContent = "preparing…";
      try {
        const blob = await fetchReport(job);
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a"); a.href = url; a.download = `mesh_report_${String(job).slice(0, 8)}.html`;
        document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 10000);
        lbl.textContent = fmtBytes(blob.size);
      } catch (err) {
        lbl.textContent = "not available";
        console.warn("mesh report", err);
      } finally {
        delete rep.dataset.busy;
        setTimeout(() => { lbl.textContent = was; }, 4000);
      }
    };
  }
  return { reset: () => { next.clear(); root.querySelectorAll(".rp-spotkind").forEach((b) => b.classList.remove("on")); } };
}
