// Responsibility: The viewer card (spec F2, the reference chat's "… in the Viewer" card): what Opus just showed in a
// window - which builds, coloured by what, over which range, which parts - and one button that shows it again. A plot
// says what is plotted ("Worst shape against base size · in the Plot") and, once the part's own series is read, its
// limit and its best point. The best point never differs from the study's or Opus's: a plot of a study's aim names
// the study's best build; with no study, the order is the study's own (application/study_pick.tie_order: the
// better value, then fewer cells, then the newer build); a plot of another number on a part with a study says
// "Lowest" / "Highest", never "Best".
// Boundaries: markup from the "show it" command as the server sent it (contract 8.7 ViewShow) or as the history kept
// it (8.8 `views`), plus, for a plot, the facts the Plot window draws from (fields, series, histogram) through the
// injected workspace api. Numbers are written by the Plot's own formatter (workspace/plot/format.js), so the card and
// the plot read the same ("0.10", "20 M"); the best point is the record's own point, never a computed value. The
// button carries data-button="show_again".

import { esc } from "../../core/format.js";
import { measureWords, num, withUnit } from "../plot/format.js";

/* the window's name as the user reads it */
export const WINDOW_WORDS = {
  viewer: "the Viewer", compare: "the Compare grid", plot: "the Plot", builds: "the Builds list",
  versions: "Versions", study: "the Study", pipeline: "the Pipeline",
};

/* a measure's key as words: "y_plus_est" -> "y+ estimate" (never "y+" alone), "worst_shape" -> "Worst shape" */
const NAMED = { size: "Cell size", first_layer_mm: "First layer", cad_gap_mm: "Distance to CAD", y_plus_est: "y+ estimate" };
export function keyWords(key) {
  const k = String(key || "").trim();
  if (!k) return "";
  if (NAMED[k]) return NAMED[k];
  const w = k.replace(/_(mm|pct)$/, "").replace(/_est\b/, " estimate").replace(/^y_plus/, "y+").replace(/_/g, " ").trim();
  return w.startsWith("y+") ? w : w.charAt(0).toUpperCase() + w.slice(1);
}

const builds = (list) => (Array.isArray(list) ? list : []).filter((n) => Number.isInteger(n));
function buildList(list) {
  const b = builds(list).map((n) => `#${n}`);
  return b.length <= 2 ? b.join(" and ") : `${b.slice(0, -1).join(", ")} and ${b.at(-1)}`;
}
function partList(parts) {
  const p = (Array.isArray(parts) ? parts : []).map(String).filter(Boolean);
  return p.length <= 3 ? p.join(", ") : `${p.slice(0, 2).join(", ")} and ${p.length - 2} more`;
}

/* ------------------------------------------------------------------ a plot: what it plots, in the part's words */

const plotOf = (show) => (show && show.window === "plot" && show.plot && typeof show.plot === "object" ? show.plot : null);
const plotBuilds = (show, plot) => builds(plot && plot.builds).length ? builds(plot.builds) : builds(show && show.builds);
const fieldList = (facts) => (facts && Array.isArray(facts.fields) ? facts.fields : []);
const fieldFor = (facts, key) => fieldList(facts).find((f) => f && f.key === key) || null;
/* a key's label: the part's own field label when it has one, else the key in words */
const label = (facts, key) => { const f = fieldFor(facts, key); return (f && f.label) || keyWords(key); };
/* "Base size" -> "base size" inside a sentence ("y+ estimate" and names with capitals inside stay) */
const lower = (s) => (/^[A-Z][a-z]/.test(s) ? s.charAt(0).toLowerCase() + s.slice(1) : s);

/** The measure a histogram plot is drawn of (the Plot window's own rule): its `measure`, an `x` that is not a
 *  setting, else element shape. */
export function plotMeasure(plot, facts) {
  if (!plot) return "scaled_jacobian";
  if (plot.measure) return String(plot.measure);
  if (plot.x && !fieldFor(facts, plot.x)) return String(plot.x);
  return "scaled_jacobian";
}

/** "Worst shape against base size", "Element shape histogram", "Cells"; "" when the command names no axis. */
export function plotWhat(plot, facts) {
  if (!plot) return "";
  if (plot.kind === "histogram") return `${measureWords(plotMeasure(plot, facts))} histogram`;
  if (plot.y && plot.x) return `${label(facts, plot.y)} against ${lower(label(facts, plot.x))}`;
  if (plot.y) return label(facts, plot.y);
  return "";
}

const OP = { ">=": "≥", "<=": "≤", ">": ">", "<": "<", "==": "=" };
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/* the limit on the plotted number, from the series (as the Plot draws it): "≥ 0.10", "≤ 20 M" */
function limitOf(plot, facts) {
  if (!plot || !facts) return null;
  if (plot.kind === "histogram") {
    const h = (Array.isArray(facts.hists) ? facts.hists : []).find((x) => x && isNum(x.limit));
    return h ? num(h.limit) : null;
  }
  const lims = facts.series && Array.isArray(facts.series.limits) ? facts.series.limits : [];
  const l = lims.find((x) => x && x.field === plot.y && isNum(x.value));
  if (!l) return null;
  const v = withUnit(l.value, fieldFor(facts, plot.y));
  return v ? `${OP[l.op] || l.op || ""} ${v}`.trim() : null;
}

/* which way is better for the plotted number: the limit's direction, else the field's own */
function betterOf(plot, facts) {
  const lims = facts && facts.series && Array.isArray(facts.series.limits) ? facts.series.limits : [];
  const l = lims.find((x) => x && x.field === plot.y);
  if (l && (l.op === ">=" || l.op === ">")) return "high";
  if (l && (l.op === "<=" || l.op === "<")) return "low";
  const f = fieldFor(facts, plot.y);
  return f && (f.better === "high" || f.better === "low") ? f.better : null;
}

/* the part's studies, and the one whose aim is the plotted number (the latest started when several are) */
const studyList = (facts) => (facts && Array.isArray(facts.studies) ? facts.studies.filter((x) => x && typeof x === "object") : []);
function studyOn(field, facts) {
  const on = studyList(facts).filter((st) => st.aim && st.aim.field === field && st.best && Number.isInteger(st.best.build));
  on.sort((a, b) => String(b.started_at || "").localeCompare(String(a.started_at || "")));
  return on[0] || null;
}

/* a build's cell count: the plotted value when cells is an axis, else the builds list's own fact */
function cellsOf(p, plot, facts) {
  if (plot.y === "cells" && isNum(p.y)) return p.y;
  if (plot.x === "cells" && isNum(p.x)) return p.x;
  const b = (facts && Array.isArray(facts.builds) ? facts.builds : []).find((x) => x && x.number === p.build);
  const c = b && b.facts ? b.facts.cells : null;
  return isNum(c) ? c : null;
}

/* THE ONE ORDER (application/study_pick.tie_order): the better value first; on an equal value, fewer cells first (no
   cell count measured after those with one); then the newer build (the higher number) first */
function tieOrder(better, plot, facts) {
  const cells = (p) => { const c = cellsOf(p, plot, facts); return c === null ? Infinity : c; };
  return (a, b) => (better === "high" ? b.y - a.y : a.y - b.y) || (cells(a) - cells(b) || 0) || b.build - a.build;
}

/* the best point: [row label, "#14 · 0.23 at 3 mm"], or null.
   - the plotted number is a study's aim: the study's best build (when it is on the plot);
   - else the first of the builds that pass their checks, in the study's own order (tieOrder), so Opus, the study
     and the card name the same build; when none passes there is no best (study_pick: only a passing build is one);
   - a part with a study, plotted by another number: "Lowest" / "Highest", so it is never read as a second "best". */
function bestOf(plot, facts) {
  if (!plot || plot.kind === "histogram" || !plot.y || !facts || !facts.series) return null;
  const pts = (Array.isArray(facts.series.points) ? facts.series.points : [])
    .filter((p) => p && isNum(p.y) && Number.isInteger(p.build));
  if (!pts.length) return null;
  const say = (p) => {
    const y = withUnit(p.y, fieldFor(facts, plot.y));
    const x = plot.x && isNum(p.x) ? withUnit(p.x, fieldFor(facts, plot.x)) : "";
    return y ? `#${p.build} · ${y}${x ? ` at ${x}` : ""}` : null;
  };
  const study = studyOn(plot.y, facts);
  const theirs = study && pts.find((p) => p.build === study.best.build);
  if (theirs) return ["Best", say(theirs)];
  const better = (study && study.aim.better) || betterOf(plot, facts);
  if (better !== "high" && better !== "low") return null;
  const passing = pts.filter((p) => !(Array.isArray(p.fails) && p.fails.length));
  const isBest = !!study || !studyList(facts).length;
  // only a build that passes its checks is "Best" (or "Lowest" / "Highest"); none passing, no row
  const pool = passing.slice().sort(tieOrder(better, plot, facts));
  if (!pool.length) return null;
  const label = isBest ? "Best" : (better === "high" ? "Highest" : "Lowest");
  const text = say(pool[0]);
  return text ? [label, text] : null;
}

/* ------------------------------------------------------------------ the title and the rows */

/** "Build #14 in the Viewer", "#5, #6 and #7 in the Compare grid", "Worst shape against base size · in the Plot" */
export function viewTitle(show, facts = null) {
  const where = WINDOW_WORDS[(show && show.window) || "viewer"] || WINDOW_WORDS.viewer;
  const what = plotWhat(plotOf(show), facts);
  if (what) return `${what} · in ${where}`;
  const b = builds(show && show.builds);
  const who = b.length === 1 ? `Build #${b[0]}` : b.length ? buildList(b) : "The part";
  return `${who} in ${where}`;
}

/** The rows: only what the command and the record say. */
export function viewRows(show, facts = null) {
  if (!show || typeof show !== "object") return [];
  const rows = [];
  const plot = plotOf(show);
  if (plot) {
    // no builds named: all of them, as the Plot's own header says it (a count here could differ from the header's,
    // which also counts builds without these numbers)
    const b = plotBuilds(show, plot);
    rows.push(["Builds", b.length ? buildList(b) : "All builds"]);
    if (plot.colour_by) rows.push(["Colour by", label(facts, plot.colour_by)]);
    if (plot.lines_by) rows.push(["Lines by", label(facts, plot.lines_by)]);
    const limit = limitOf(plot, facts);
    if (limit) rows.push(["Limit", limit]);
    const best = bestOf(plot, facts);
    if (best && best[1]) rows.push(best);
    return rows;
  }
  const b = builds(show.builds);
  if (b.length > 1) rows.push(["Builds", buildList(b)]);
  if (show.colour_by) rows.push(["Colour by", keyWords(show.colour_by)]);
  if (Array.isArray(show.range) && show.range.length === 2) rows.push(["Range", `${show.range[0]} to ${show.range[1]}`]);
  if (show.step) rows.push(["Step", String(show.step)]);
  const parts = partList(show.parts);
  if (parts) rows.push(["Parts", parts]);
  if (show.camera) rows.push(["Camera", String(show.camera)]);
  return rows;
}

/* ------------------------------------------------------------------ a plot's facts, read as the Plot reads them */

const settle = async (p) => { try { return await p; } catch (e) { return null; } };

/** {fields, series} for a scatter/line/bar, {fields, hists} for a histogram; null when nothing can be read. Never
 *  throws: a card without its limit and best point is still a card. */
export async function plotFacts(show, { sid, api } = {}) {
  const plot = plotOf(show);
  if (!plot || !sid || !api) return null;
  const got = await settle(api.fields ? api.fields(sid) : null);
  const facts = { fields: got && Array.isArray(got.fields) ? got.fields : [] };
  const b = plotBuilds(show, plot);
  if (plot.kind === "histogram") {
    if (!b.length || !api.histogram) return facts;
    const measure = plotMeasure(plot, facts);
    facts.hists = (await Promise.all(b.slice(0, 4).map((n) => settle(api.histogram(sid, n, measure))))).filter(Boolean);
    return facts;
  }
  if (!plot.x || !plot.y || !api.series) return facts;
  // the part's studies: a plot of a study's aim names the study's best build
  // and its builds' cell counts: on an equal value the build with fewer cells is the better one
  const [st, bl] = await Promise.all([settle(api.listStudies ? api.listStudies(sid) : null),
                                      settle(api.listBuilds ? api.listBuilds(sid) : null)]);
  if (st && Array.isArray(st.studies)) facts.studies = st.studies;
  if (bl && Array.isArray(bl.builds)) facts.builds = bl.builds;
  const spec = { kind: plot.kind, x: plot.x, y: plot.y, colour_by: plot.colour_by || null,
                 lines_by: plot.lines_by || null, builds: b, checks: plot.checks !== false };
  const series = await settle(api.series(sid, spec));
  if (series && Array.isArray(series.points)) facts.series = series;
  return facts;
}

/* ------------------------------------------------------------------ markup */

const CUBE = '<svg class="wsx-ico" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<path d="M6 1.5l4 2.2v4.6L6 10.5 2 8.3V3.7z"/><path d="M2 3.7l4 2.2 4-2.2M6 5.9v4.6"/></svg>';
const CHART = '<svg class="wsx-ico" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<path d="M2 2v8h8"/><path d="M4 7.5l2-2.5 1.6 1.4L10 3.5"/></svg>';

export function viewCardHtml(show, facts = null) {
  if (!show || typeof show !== "object") return "";
  const title = viewTitle(show, facts);
  const where = WINDOW_WORDS[show.window || "viewer"] || WINDOW_WORDS.viewer;
  const rows = viewRows(show, facts).map(([k, v]) => `<div class="wsx-kv-row"><dt>${esc(k)}</dt><dd title="${esc(v)}">${esc(v)}</dd></div>`);
  return `<div class="wsx-card wsx-view" role="group" aria-label="${esc(title)}">`
    + `<div class="wsx-title">${show.window === "plot" ? CHART : CUBE}<span class="wsx-head" title="${esc(title)}">${esc(title)}</span></div>`
    + (rows.length ? `<dl class="wsx-kv">${rows.join("")}</dl>` : "")
    + `<div class="wsx-foot"><span class="wsx-btns"><button type="button" class="wsx-btn" data-button="show_again">`
    + `Show in ${esc(where)}</button></span></div></div>`;
}

/* the card into its place in the chat */
export function renderViewCard(el, show, facts = null) {
  if (!el) return;
  el.innerHTML = viewCardHtml(show, facts);
}
