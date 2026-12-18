// Responsibility: Draw 2-6 builds side by side in ONE WebGL context: one vtk.js render window, one renderer per
// cell with its own viewport, one shared camera while "Lock cameras" is on, and the faces coloured per cell.
// Boundaries: draws meshes and nothing else. The cells' boxes, captions and the key are the window's (window.js);
// this module only reads where each cell box sits, so the CSS grid decides the layout and the viewports follow it.

import { bindMouse } from "../../viewer/view_controls.js";
import { fitBounds } from "../../viewer/scene/fit.js";

const LIGHT_RIG = [[-0.7, 0.9, 1.0, 0.62], [0.9, 0.25, 0.7, 0.28], [0.0, -0.4, -1.0, 0.14]];   // viewer/scene/canvas.js
const VIEW_DIR = [1, -1, 0.7];
const EDGE = [0.11, 0.09, 0.08], EDGE_HEAT = [0.24, 0.23, 0.22];
const PART_FALLBACK = [[0.690, 0.396, 0.227], [0.773, 0.561, 0.639], [0.741, 0.718, 0.518], [0.561, 0.749, 0.749],
                       [0.831, 0.678, 0.235], [0.541, 0.659, 0.227], [0.557, 0.353, 0.651], [0.659, 0.624, 0.569]];

function themeRgb(name, fb) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const m = /^#([0-9a-f]{6})$/i.exec(v);
  if (!m) return fb;
  const n = parseInt(m[1], 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}
const partColours = () => PART_FALLBACK.map((c, i) => themeRgb(i ? `--part-tint-${i}` : "--part-body", c));

/* one colour per part, as the viewer gives it: every CAD face of a part (Part_k_Face_j) takes its part's colour */
function slotter() {
  const slots = new Map();
  return (name) => {
    const n = String(name || ""), k = n.lastIndexOf("_Face_");
    const key = k >= 0 ? n.slice(0, k) : (/^Face_\d+$/.test(n) ? "" : "#" + n);
    if (!slots.has(key)) slots.set(key, slots.size);
    return slots.get(key);
  };
}

/**
 * mountScene(glHost, cellEls, builds) - builds: [{ patches (decoded) }], one per cell, in cell order.
 * Returns { setColours(i, rgbPerFace | null), setLocked(bool), fit(), render(), layout(), camera(i), dispose() }.
 */
export function mountScene(glHost, cellEls, builds) {
  const V = window.vtk;
  const grw = V.Rendering.Misc.vtkGenericRenderWindow.newInstance({ background: [0, 0, 0] });
  grw.setContainer(glHost);
  const rw = grw.getRenderWindow();
  const apiRW = grw.getApiSpecificRenderWindow ? grw.getApiSpecificRenderWindow() : grw.getOpenGLRenderWindow();
  bindMouse(grw);
  const shared = grw.getRenderer().getActiveCamera();
  const parts = partColours();

  const cells = builds.map((b, i) => {
    const ren = i === 0 ? grw.getRenderer() : V.Rendering.Core.vtkRenderer.newInstance();
    if (i > 0) rw.addRenderer(ren);
    ren.setBackground(0, 0, 0, 0);
    ren.setActiveCamera(shared);
    // the same rig in every cell (the window's own renderer starts with a headlight of its own)
    if (ren.removeAllLights) ren.removeAllLights();
    if (ren.setAutomaticLightCreation) ren.setAutomaticLightCreation(false);
    LIGHT_RIG.forEach(([x, y, z, k]) => {
      const l = V.Rendering.Core.vtkLight.newInstance();
      if (l.setLightTypeToCameraLight) l.setLightTypeToCameraLight();
      l.setPosition(x, y, z); l.setFocalPoint(0, 0, 0); l.setIntensity(k); l.setColor(1, 1, 1);
      ren.addLight(l);
    });
    const slot = slotter();
    const wall = b.patches.find((p) => /^wall/i.test(p.name));
    if (wall) slot(wall.name);
    const actors = b.patches.map((p) => {
      const pd = V.Common.DataModel.vtkPolyData.newInstance();
      pd.getPoints().setData(p.pts, 3);
      pd.getPolys().setData(p.polys);
      const mapper = V.Rendering.Core.vtkMapper.newInstance();
      mapper.setInputData(pd);
      mapper.setScalarVisibility(false);
      const actor = V.Rendering.Core.vtkActor.newInstance();
      actor.setMapper(mapper);
      const c = parts[slot(p.name) % parts.length];
      const pr = actor.getProperty();
      pr.setColor(c[0], c[1], c[2]);
      pr.setEdgeVisibility(true); pr.setEdgeColor(...EDGE); pr.setLineWidth(1);
      pr.setAmbient(0.20); pr.setDiffuse(0.85); pr.setSpecular(0.22); pr.setSpecularPower(28);
      if (pr.setBackfaceCulling) pr.setBackfaceCulling(false);
      ren.addActor(actor);
      return { actor, pd, mapper, n: p.nCells };
    });
    return { ren, actors };
  });

  let locked = true;
  // until the user takes the camera, a size change re-frames the part (as viewer/scene/canvas.js does)
  let touched = false;
  const take = () => { touched = true; };
  glHost.addEventListener("pointerdown", take, true);
  glHost.addEventListener("wheel", take, { capture: true, passive: true });

  function layout() {
    const h = glHost.getBoundingClientRect();
    if (!(h.width > 0 && h.height > 0)) return;
    grw.resize();
    cells.forEach((c, i) => {
      const el = cellEls[i];
      if (!el) return;
      const r = (el.querySelector(".ws-cmp-view") || el).getBoundingClientRect();
      const x0 = (r.left - h.left) / h.width, x1 = (r.right - h.left) / h.width;
      const y0 = 1 - (r.bottom - h.top) / h.height, y1 = 1 - (r.top - h.top) / h.height;
      c.ren.setViewport(Math.max(0, x0), Math.max(0, y0), Math.min(1, x1), Math.min(1, y1));
    });
    if (!touched && ready) fit(); else rw.render();
  }
  let ready = false;

  function bounds() {
    const b = [Infinity, -Infinity, Infinity, -Infinity, Infinity, -Infinity];
    cells.forEach((c) => c.actors.forEach((a) => {
      const x = a.pd.getBounds();
      for (let k = 0; k < 6; k += 2) { b[k] = Math.min(b[k], x[k]); b[k + 1] = Math.max(b[k + 1], x[k + 1]); }
    }));
    return b[0] <= b[1] ? b : null;
  }
  // the aspect of cell i's viewport on the drawing surface
  function aspectOf(i) {
    const size = apiRW.getSize(), vp = cells[i].ren.getViewport();
    const w = size[0] * (vp[2] - vp[0]), h = size[1] * (vp[3] - vp[1]);
    return w > 0 && h > 0 ? w / h : 1;
  }
  function fit() {
    const b = bounds();
    const cams = locked ? [[shared, 0]] : cells.map((c, i) => [c.ren.getActiveCamera(), i]);
    cams.forEach(([cam, i]) => {
      cam.setFocalPoint(0, 0, 0); cam.setPosition(...VIEW_DIR); cam.setViewUp(0, 0, 1);
      // the whole part in the cell, with a margin, whatever the cell's shape (viewer/scene/fit.js)
      if (!b || !fitBounds(cam, b, aspectOf(i), 0.9)) cells[i].ren.resetCamera();
    });
    cells.forEach((c) => c.ren.resetCameraClippingRange());
    rw.render();
  }

  function copyCam(from, to) {
    to.setPosition(...from.getPosition()); to.setFocalPoint(...from.getFocalPoint());
    to.setViewUp(...from.getViewUp()); to.setViewAngle(from.getViewAngle());
    if (from.getParallelProjection && to.setParallelProjection) to.setParallelProjection(from.getParallelProjection());
    if (from.getParallelScale && to.setParallelScale) to.setParallelScale(from.getParallelScale());
  }
  function setLocked(on) {
    if (on === locked) return;
    locked = !!on;
    if (locked) {
      copyCam(cells[0].ren.getActiveCamera(), shared);
      cells.forEach((c) => c.ren.setActiveCamera(shared));
    } else {
      cells.forEach((c) => { const cam = V.Rendering.Core.vtkCamera.newInstance(); copyCam(shared, cam); c.ren.setActiveCamera(cam); });
    }
    cells.forEach((c) => c.ren.resetCameraClippingRange());
    rw.render();
  }

  /** rgb: one Uint8 triple per drawn face of cell i, in patch order; null = the parts' own colours. */
  function setColours(i, rgb) {
    const c = cells[i];
    if (!c) return;
    let off = 0;
    c.actors.forEach((a) => {
      const pr = a.actor.getProperty();
      if (rgb) {
        a.pd.getCellData().setScalars(V.Common.Core.vtkDataArray.newInstance(
          { name: "measure", values: rgb.slice(off * 3, (off + a.n) * 3), numberOfComponents: 3 }));
        a.mapper.setScalarModeToUseCellData(); a.mapper.setColorModeToDirectScalars();
        if (a.mapper.setInterpolateScalarsBeforeMapping) a.mapper.setInterpolateScalarsBeforeMapping(false);
        // (a copy per patch, not a view: the colours are uploaded from the array's own buffer)
        a.mapper.setScalarVisibility(true);
        pr.setEdgeColor(...EDGE_HEAT);
      } else {
        a.mapper.setScalarVisibility(false);
        pr.setEdgeColor(...EDGE);
      }
      off += a.n;
    });
  }

  const ro = new ResizeObserver(() => layout());
  ro.observe(glHost);
  let disposed = false;
  // every interaction re-renders all cells: with one camera they all move together
  const inter = grw.getInteractor();
  if (inter && inter.onAnimation) inter.onAnimation(() => { if (locked) cells.forEach((c) => c.ren.resetCameraClippingRange()); });

  layout(); ready = true; fit();
  return {
    setColours, setLocked, fit, layout,
    render: () => { if (!disposed) rw.render(); },
    locked: () => locked,
    camera: (i) => { const cam = cells[i] && cells[i].ren.getActiveCamera(); return cam ? { position: cam.getPosition(), focal: cam.getFocalPoint(), up: cam.getViewUp() } : null; },
    lights: () => cells.map((c) => c.ren.getLights().map((l) => (l.getLightType ? l.getLightType() : ""))),
    sameCamera: () => cells.every((c) => c.ren.getActiveCamera() === cells[0].ren.getActiveCamera()),
    contexts: () => glHost.querySelectorAll("canvas").length,
    renderers: () => rw.getRenderers().length,
    dispose() {
      if (disposed) return; disposed = true; ro.disconnect();
      try { grw.delete(); } catch (e) { /* already gone */ }
      glHost.innerHTML = "";
    },
    _grw: grw, _apiRW: apiRW,
  };
}
