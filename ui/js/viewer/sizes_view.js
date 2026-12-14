// Responsibility: VIEW-2 on the stage - before Proceed, each CAD face painted by the element size the plan puts
// there on one muted ramp, a legend of the range in mm, the plan's thinnest walls and smallest holes marked, and one
// line under the pointer for the face it is over: the size and why ("1.18 mm - set by the 4.5 mm hole").
// Owns: the painted faces, the marks' dots, the legend and the hover line. Off, it hides all of them and the part is
// drawn as before.
// Boundaries: the sizes and the words are the server's, read from the stored plan (application/plan_sizes); nothing
// here sizes anything. It shows the PLAN, never a mesh. The switch on the bar is the stage's (geometry_stage.js).
import { esc } from "../core/format.js";
import { SHELL_RAMP, lengthText, lengthsIn, wallColour } from "../render/fea_form.js";
import { b64f32, b64u32 } from "./scene/vtk_load.js";

const rgb = (c) => `rgb(${c.map((v) => Math.round(v * 255)).join(",")})`;
/** A legend's range: "1.18 mm – 4 mm", or one length; said as the panel says lengths (`p`: the stage's proposal). */
export function rangeText(lo, hi, p) {
  return Math.abs(hi - lo) <= 1e-9 ? lengthText(lo, p) : `${lengthText(lo, p)} – ${lengthText(hi, p)}`;
}

/** The ramp's colour for a size: fine sizes dark blue, coarse sand - logarithmic, so a 0.5 mm hole and a 10 mm base
 *  are both told apart from their neighbours. Pure. */
export function sizeColour(mm, lo, hi) {
  const l = Math.log(Math.max(lo, 1e-9)), h = Math.log(Math.max(hi, 1e-9));
  return wallColour(Math.log(Math.max(mm, 1e-9)), l, h);
}

/** The legend: "Planned size", the ramp, its range; the size the user typed, held. No marks (dev 14 Dec: at the faces'
 *  middles they read as specks with nothing under them - the colours and the hover line say where it is finest). Pure. */
export function sizesLegendHtml(got, p) {
  const lo = Number(got.min_mm), hi = Number(got.max_mm);
  const one = Math.abs(hi - lo) <= 1e-9;
  const stops = SHELL_RAMP.map((c, i) => `${rgb(c)} ${Math.round(100 * i / (SHELL_RAMP.length - 1))}%`).join(", ");
  const bar = one ? rgb(sizeColour(lo, lo, hi)) : `linear-gradient(90deg, ${stops})`;
  return `<div class="gs-lg-ramp"><span>Planned size</span><i class="gs-ramp" style="background:${bar}"></i>`
    + `<span class="gs-lg-v">${esc(rangeText(lo, hi, p))}</span></div>`
    + (got.held ? `<p class="gs-lg-note">${esc(lengthsIn(got.held, p))}</p>` : "")
    + (got.before_your_notes ? '<p class="gs-lg-note">Your notes are not in these sizes yet</p>' : "");
}

/** The first triangle a ray meets, or -1 (Möller-Trumbore over the painted faces). */
function hitTriangle(T, o, d) {
  const n = T.length / 9;
  let bestT = Infinity, best = -1;
  for (let f = 0; f < n; f++) {
    const a = f * 9;
    const e1x = T[a + 3] - T[a], e1y = T[a + 4] - T[a + 1], e1z = T[a + 5] - T[a + 2];
    const e2x = T[a + 6] - T[a], e2y = T[a + 7] - T[a + 1], e2z = T[a + 8] - T[a + 2];
    const px = d[1] * e2z - d[2] * e2y, py = d[2] * e2x - d[0] * e2z, pz = d[0] * e2y - d[1] * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (det > -1e-18 && det < 1e-18) continue;
    const inv = 1 / det, sx = o[0] - T[a], sy = o[1] - T[a + 1], sz = o[2] - T[a + 2];
    const u = (sx * px + sy * py + sz * pz) * inv;
    if (u < 0 || u > 1) continue;
    const qx = sy * e1z - sz * e1y, qy = sz * e1x - sx * e1z, qz = sx * e1y - sy * e1x;
    const v = (d[0] * qx + d[1] * qy + d[2] * qz) * inv;
    if (v < 0 || u + v > 1) continue;
    const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
    if (t > 1e-12 && t < bestT) { bestT = t; best = f; }
  }
  return best;
}

/**
 * Mount the Sizes view on a stage's scene. `s`: {ren, rw, host, skins (the part's own actors, hidden while the
 * paint is shown), rayAt(clientX, clientY) -> {origin, dir}}; `got`: the served payload; `p`: the stage's proposal
 * (its lengths are said in its unit). Returns {set(on), on(), lineAt(clientX, clientY), faceLine(i), legend, stop()} -
 * drawn off until `set(true)`.
 */
export function mountSizes(s, got, p) {
  const lo = Number(got.min_mm), hi = Number(got.max_mm);
  return mountFacePaint(s, got, { colour: (f) => sizeColour(Number(f.size_mm), lo, hi), legendHtml: sizesLegendHtml(got, p),
                                   cls: "gs-sizes", label: "Planned sizes", p, marks: false });
}

/** Small spheres at `centres` ([[x, y, z]]), radius `r`, as one polydata (8 x 6 bands each). */
export function beads(centres, r) {
  const NU = 8, NV = 6, pts = [], polys = [];
  centres.forEach((c) => {
    const base = pts.length / 3;
    for (let v = 0; v <= NV; v++) {
      const ph = Math.PI * v / NV;
      for (let u = 0; u < NU; u++) {
        const th = 2 * Math.PI * u / NU;
        pts.push(c[0] + r * Math.sin(ph) * Math.cos(th), c[1] + r * Math.sin(ph) * Math.sin(th), c[2] + r * Math.cos(ph));
      }
    }
    for (let v = 0; v < NV; v++) for (let u = 0; u < NU; u++) {
      const a = base + v * NU + u, b = base + v * NU + (u + 1) % NU;
      polys.push(4, a, b, b + NU, a + NU);
    }
  });
  const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
  pd.getPoints().setData(Float32Array.from(pts), 3); pd.getPolys().setData(Uint32Array.from(polys));
  return pd;
}

/**
 * EVERY FACE PAINTED BY ONE NUMBER (VIEW-2, VIEW-3): the served faces' triangles (`got`: points_b64,
 * tris_b64, face_b64 - each triangle's face - faces [{line}], marks [{at_m, words}]) coloured face by face by
 * `opts.colour(face)` ([r, g, b] in 0..1, or null: the part's own grey, nothing said in colour), the marks as small
 * stone dots, the legend `opts.legendHtml` in the corner, and one line under the pointer for the face it is over,
 * its lengths said in `opts.p`'s unit (fea_form.lengthsIn). `opts.quiet`: the paint alone - no legend, no hover line
 * (PLAN-fea-46's offer lighting its faces while its line is pointed at).
 */
export function mountFacePaint(s, got, opts) {
  const pts = b64f32(got.points_b64), tri = b64u32(got.tris_b64), face = b64u32(got.face_b64);
  const faces = got.faces || [];
  const nt = tri.length / 3;
  const polys = new Uint32Array(nt * 4), colours = new Uint8Array(nt * 3);
  const plain = (s.plain || [0.525, 0.522, 0.486]).map((v) => Math.round(v * 255));
  const faceRgb = faces.map((f) => { const c = opts.colour(f); return c ? c.map((v) => Math.round(v * 255)) : plain; });
  const T = new Float64Array(nt * 9);
  for (let t = 0; t < nt; t++) {
    polys[t * 4] = 3;
    for (let j = 0; j < 3; j++) {
      const v = tri[t * 3 + j];
      polys[t * 4 + 1 + j] = v;
      T[t * 9 + j * 3] = pts[v * 3]; T[t * 9 + j * 3 + 1] = pts[v * 3 + 1]; T[t * 9 + j * 3 + 2] = pts[v * 3 + 2];
    }
    const c = faceRgb[face[t]] || [128, 128, 128];
    colours[t * 3] = c[0]; colours[t * 3 + 1] = c[1]; colours[t * 3 + 2] = c[2];
  }
  const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
  pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
  pd.getCellData().setScalars(vtk.Common.Core.vtkDataArray.newInstance({ name: "paint", values: colours, numberOfComponents: 3 }));
  const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
  mp.setScalarModeToUseCellData(); mp.setColorModeToDirectScalars(); mp.setScalarVisibility(true);
  // the part's dark edge lines stay drawn over the paint (they lie on its face borders)
  if (mp.setRelativeCoincidentTopologyPolygonOffsetParameters) mp.setRelativeCoincidentTopologyPolygonOffsetParameters(1, 1);
  if (mp.setResolveCoincidentTopology) mp.setResolveCoincidentTopology(1);
  const paint = vtk.Rendering.Core.vtkActor.newInstance(); paint.setMapper(mp); paint.setPickable(false);
  const pr = paint.getProperty(); pr.setAmbient(0.35); pr.setDiffuse(0.7); pr.setSpecular(0.05);
  paint.setVisibility(false); s.ren.addActor(paint);

  // the marks (the plan's thinnest walls and smallest holes; the thin spots): small stone dots, said in the hover line
  const marks = opts.quiet || opts.marks === false ? []
    : (got.marks || []).filter((m) => m && m.at_m && m.at_m.length === 3);
  let dots = null;
  if (marks.length) {
    // small round beads, lit like the part (a screen point is a square speck: dev 14 Dec)
    const mm = vtk.Rendering.Core.vtkMapper.newInstance(); mm.setInputData(beads(marks.map((m) => m.at_m), 0.007 * (s.diag || 1)));
    dots = vtk.Rendering.Core.vtkActor.newInstance(); dots.setMapper(mm); dots.setPickable(false);
    const dp = dots.getProperty(); dp.setColor(0.93, 0.92, 0.88); dp.setAmbient(0.45); dp.setDiffuse(0.6); dp.setSpecular(0.1);
    dots.setVisibility(false); s.ren.addActor(dots);
  }

  const legend = document.createElement("div");
  legend.className = `gs-legend ${opts.cls}`; legend.hidden = true;
  legend.setAttribute("role", "group"); legend.setAttribute("aria-label", opts.label);
  legend.innerHTML = opts.legendHtml;
  s.host.appendChild(legend);
  const tip = document.createElement("div");
  tip.className = "gs-tip"; tip.hidden = true; tip.setAttribute("role", "status");
  s.host.appendChild(tip);

  let on = false;
  function set(v) {
    on = !!v;
    paint.setVisibility(on); if (dots) dots.setVisibility(on);
    (s.skins || []).forEach((a) => a.setVisibility(!on));
    legend.hidden = !on || !!opts.quiet; if (!on) tip.hidden = true;
    s.rw.render();
  }
  /** The line for the face under a screen point, or "" (off the part). A mark within a few pixels' worth of the
   *  hit says what it is too. */
  function lineAt(clientX, clientY) {
    const r = s.rayAt(clientX, clientY);
    const t = hitTriangle(T, r.origin, r.dir);
    if (t < 0) return "";
    const f = faces[face[t]];
    if (!f) return "";
    const a = t * 9, hit = [T[a], T[a + 1], T[a + 2]];
    const near = marks.find((m) => Math.hypot(m.at_m[0] - hit[0], m.at_m[1] - hit[1], m.at_m[2] - hit[2]) <= 0.04 * (s.diag || 1));
    // a mark the line does not already name says what it is (a thin wall marked on a face sized by a hole)
    return lengthsIn(near && !f.line.includes(near.words) ? `${f.line} · ${near.words}` : f.line, opts.p);
  }
  let queued = null;
  function show(e) {
    if (!on) return;
    if (e.target && e.target.closest && e.target.closest(".vt,.v-ov,.gs-legend,.vm,.vm-group")) { tip.hidden = true; return; }
    queued = [e.clientX, e.clientY];
    requestAnimationFrame(() => {
      if (!queued) return;
      const [x, y] = queued; queued = null;
      const text = lineAt(x, y);
      if (!text) { tip.hidden = true; return; }
      const rect = s.host.getBoundingClientRect();
      tip.textContent = text; tip.hidden = false;
      tip.style.left = `${Math.min(x - rect.left + 14, rect.width - tip.offsetWidth - 8)}px`;
      tip.style.top = `${Math.max(8, y - rect.top - 30)}px`;
    });
  }
  const hide = () => { tip.hidden = true; queued = null; };
  if (!opts.quiet) {
    s.host.addEventListener("pointermove", show);
    s.host.addEventListener("click", show);
    s.host.addEventListener("pointerleave", hide);
  }
  return {
    set, on: () => on, lineAt, legend, tip,
    faceLine: (i) => (faces[i] ? lengthsIn(faces[i].line, opts.p) : ""),
    colourOf: (id) => { const i = faces.findIndex((f) => f.id === id); return i < 0 ? null : faceRgb[i]; },
    marks: () => marks.length,
    stop: () => {
      s.ren.removeActor(paint); if (dots) s.ren.removeActor(dots); legend.remove(); tip.remove();
      s.host.removeEventListener("pointermove", show); s.host.removeEventListener("click", show);
      s.host.removeEventListener("pointerleave", hide);
    },
  };
}
