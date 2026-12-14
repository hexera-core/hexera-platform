// Responsibility: VIEW-1 on the stage - the part's open edges, its edges where more than two faces meet, its loose
// faces and the other places the clean check flagged, drawn over the part in three muted colours while "Health" is on,
// with a small legend that says what each colour means and how many there are; a legend row frames its items.
// Owns: the Health actors, the legend and the framing of one class. Off, it hides all of them: the stage is as before.
// Boundaries: the classes, counts and places are the worker's (cad/edge_health, stored with the check and served as
// they are); nothing here measures the part. The switch on the bar and the other views it shares the bar with are the
// stage's (geometry_stage.js).
import { esc } from "../core/format.js";
import { b64f32, b64u32 } from "./scene/vtk_load.js";
import { aspectOf, fitBounds } from "./scene/fit.js";
import { themeRgb } from "./toolbar.js";

/** What the legend says on a part with nothing open, branching or loose. */
export const CLEAN_WORDS = "All edges closed. Nothing loose.";
/* the class bytes the worker writes (cad/edge_health OPEN, BRANCHING) */
const OPEN = 1, BRANCHING = 2;

const n = (v) => Number(v) || 0;
const fmt = (v) => n(v).toLocaleString("en-US");
const plural = (v, one, many) => `${fmt(v)} ${n(v) === 1 ? one : many}`;

/** The legend's rows, in plain words, only for what the part has: [{key, count, words}]. Pure. */
export function healthRows(counts) {
  const c = counts || {};
  const rows = [];
  if (n(c.open)) rows.push({ key: "open", count: n(c.open), words: plural(c.open, "open edge", "open edges") });
  if (n(c.branching)) rows.push({ key: "branching", count: n(c.branching),
    words: plural(c.branching, "edge where more than two faces meet", "edges where more than two faces meet") });
  if (n(c.loose_faces)) rows.push({ key: "loose", count: n(c.loose_faces), words: plural(c.loose_faces, "loose face", "loose faces") });
  if (n(c.check_spots)) rows.push({ key: "spots", count: n(c.check_spots),
    words: plural(c.check_spots, "other problem the check found", "other problems the check found") });
  return rows;
}

/** Whether the check found anything to show: the Health view opens on by itself only then. Pure. */
export function hasProblems(counts) { return healthRows(counts).length > 0; }

/* THE COLOURS: the theme's own warning red and amber, each pulled a quarter of the way to the stone of the page so
   they sit with the part rather than shout over it; the loose tint is the part's own grey warmed by the amber. */
const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
export function healthColours() {
  const stone = themeRgb("--stone", [0.686, 0.682, 0.635]), body = themeRgb("--part-body", [0.525, 0.522, 0.486]);
  const red = themeRgb("--danger", [1, 0.42, 0.37]), amber = themeRgb("--warn", [0.945, 0.741, 0.388]);
  return { open: mix(red, stone, 0.22), branching: mix(amber, stone, 0.22), loose: mix(body, amber, 0.4),
           spots: mix(red, stone, 0.1) };
}
const css = (c) => `rgb(${c.map((v) => Math.round(v * 255)).join(",")})`;

/** The legend: a row per class (a swatch, the count and what it means), each a button that frames its items; or the
 *  one clean line. Pure. */
export function healthLegendHtml(counts, colours = healthColours()) {
  const rows = healthRows(counts);
  // a clean part: the view is on and says so with a calm tick (dev 14 Dec: with nothing drawn, nothing showed it on)
  if (!rows.length) return `<p class="gs-lg-clean"><i class="gs-ok" aria-hidden="true"></i>${esc(CLEAN_WORDS)}</p>`;
  return rows.map((r) => `<button type="button" class="gs-lg-row" data-k="${r.key}" title="Show where">`
    + `<i class="gs-sw gs-sw-${r.key === "loose" ? "fill" : r.key === "spots" ? "dot" : "line"}" style="background:${css(colours[r.key])}"></i>`
    + `<span>${esc(r.words)}</span></button>`).join("");
}

function lineActor(pts, cells, colour, width) {
  const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
  pd.getPoints().setData(pts, 3); pd.getLines().setData(cells);
  const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
  const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
  const pp = ac.getProperty(); pp.setColor(...colour); pp.setLineWidth(width); pp.setLighting(false);
  return ac;
}

/** The problem edges of one class as their own polylines (the payload's cells, read by their class byte). */
function cellsOf(lines, classes, want) {
  const out = [];
  for (let q = 0, k = 0; q < lines.length; k++) {
    const len = lines[q];
    if (classes[k] === want) for (let j = 0; j <= len; j++) out.push(lines[q + j]);
    q += len + 1;
  }
  return Uint32Array.from(out);
}

function boundsOf(pts, ids) {
  const b = [Infinity, -Infinity, Infinity, -Infinity, Infinity, -Infinity];
  const take = (i) => { for (let k = 0; k < 3; k++) { const v = pts[i * 3 + k]; if (v < b[2 * k]) b[2 * k] = v; if (v > b[2 * k + 1]) b[2 * k + 1] = v; } };
  if (ids) ids.forEach(take); else for (let i = 0; i < pts.length / 3; i++) take(i);
  return b;
}

/**
 * Mount the Health view on a stage's scene. `s`: {ren, rw, apiRW, cam, canvas, host, diag}; `payload`: the stored
 * edge health. Returns {set(on), on(), rows(), actors(), zoom(key), legend, stop()} - drawn off until `set(true)`.
 */
export function mountHealth(s, payload) {
  const counts = (payload && payload.counts) || {};
  const colours = healthColours();
  const actors = {};
  const bounds = {};
  const e = payload && payload.edges;
  if (e && e.lines_b64 && e.points_b64) {
    const pts = b64f32(e.points_b64), lines = b64u32(e.lines_b64);
    const classes = new Uint8Array(atob(e.class_b64 || "").split("").map((ch) => ch.charCodeAt(0)));
    for (const [key, want] of [["open", OPEN], ["branching", BRANCHING]]) {
      const cells = cellsOf(lines, classes, want);
      if (!cells.length) continue;
      actors[key] = lineActor(pts, cells, colours[key], 2.2);
      const ids = [];
      for (let q = 0; q < cells.length;) { const len = cells[q]; for (let j = 1; j <= len; j++) ids.push(cells[q + j]); q += len + 1; }
      bounds[key] = boundsOf(pts, ids);
    }
  }
  const lo = payload && payload.loose;
  if (lo && lo.points_b64 && lo.tris_b64) {
    const pts = b64f32(lo.points_b64), tri = b64u32(lo.tris_b64), nt = tri.length / 3;
    const polys = new Uint32Array(nt * 4);
    for (let t = 0; t < nt; t++) { polys[t * 4] = 3; polys[t * 4 + 1] = tri[t * 3]; polys[t * 4 + 2] = tri[t * 3 + 1]; polys[t * 4 + 3] = tri[t * 3 + 2]; }
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    // the loose faces lie on the skin itself: drawn a hair in front of it (the face pick's own light does the same)
    if (mp.setRelativeCoincidentTopologyPolygonOffsetParameters) mp.setRelativeCoincidentTopologyPolygonOffsetParameters(-2, -2);
    if (mp.setResolveCoincidentTopology) mp.setResolveCoincidentTopology(1);
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pr = ac.getProperty(); pr.setColor(...colours.loose); pr.setAmbient(0.45); pr.setDiffuse(0.6); pr.setSpecular(0);
    actors.loose = ac; bounds.loose = boundsOf(pts);
  }
  const spots = ((payload && payload.spots) || []).filter((q) => q && q.at_m && q.at_m.length === 3);
  if (spots.length) {
    const pts = Float32Array.from(spots.flatMap((q) => q.at_m));
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3);
    pd.getVerts().setData(Uint32Array.from(spots.flatMap((_q, i) => [1, i])));
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pp = ac.getProperty(); pp.setColor(...colours.spots); pp.setPointSize(8); pp.setLighting(false);
    actors.spots = ac; bounds.spots = boundsOf(pts);
  }
  Object.values(actors).forEach((a) => { a.setVisibility(false); s.ren.addActor(a); });

  const legend = document.createElement("div");
  legend.className = "gs-legend gs-health"; legend.hidden = true;
  legend.setAttribute("role", "group"); legend.setAttribute("aria-label", "Health");
  legend.innerHTML = healthLegendHtml(counts, colours);
  s.host.appendChild(legend);
  legend.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest(".gs-lg-row");
    if (b) zoom(b.dataset.k);
  });

  let on = false;
  function set(v) {
    on = !!v;
    Object.values(actors).forEach((a) => a.setVisibility(on));
    legend.hidden = !on;
    s.rw.render();
  }
  /** Frame one class's items (a little room round them, never closer than a few percent of the part). */
  function zoom(key) {
    const b = bounds[key];
    if (!b || !Number.isFinite(b[0])) return false;
    if (!on) set(true);
    const pad = 0.03 * (s.diag || 1);
    const box = b.map((v, i) => (i % 2 ? v + pad : v - pad));
    if (!fitBounds(s.cam, box, aspectOf(s.apiRW))) s.ren.resetCamera(box);
    s.ren.resetCameraClippingRange(); s.rw.render();
    if (s.canvas) s.canvas.touched = true;
    return true;
  }
  return {
    set, on: () => on, rows: () => healthRows(counts), zoom, legend,
    actors: () => Object.fromEntries(Object.entries(actors).map(([k, a]) => [k, a.getVisibility()])),
    colour: (k) => (actors[k] ? actors[k].getProperty().getColor().slice() : null),
    stop: () => { Object.values(actors).forEach((a) => s.ren.removeActor(a)); legend.remove(); },
  };
}
