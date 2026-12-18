// Responsibility: Draw a repaired part in 3D for the repair result - the CAD with every problem pinned where it was
//                 found (fixed / not fixed / left as is), a "how far faces moved" colouring against the review
//                 threshold, and a switch between the repaired part and the original. A switch that cannot be used
//                 says why under it, in words.
// Owns: the repair view's scene, its pins and its two switches.
// Boundaries: it reads the surfaces it is handed (api/v1 repair surfaces, or the geometry check's skin) and the
//             typed problems; every word it shows comes from core/repair_words.js. It decides nothing about a repair.

import { esc } from "../core/format.js";
import { LEGEND, VIEW_SWITCHES, deviationLegend, deviationSwitchWords, partSwitchWords, problemName, reviewThresholdMm,
  statusOf } from "../core/repair_words.js";
import { mountCanvas } from "./scene/canvas.js";
import { aspectOf, fitBounds } from "./scene/fit.js";
import { makeOverlay } from "./scene/overlay.js";
import { b64f32, b64u32, loadVtk } from "./scene/vtk_load.js";
import { bindSeg, segHtml, setSeg, themeRgb } from "./toolbar.js";
import { shield } from "./view_controls.js";

const BODY = [0.77, 0.76, 0.72];
/* THE 3D VIEW'S OWN BACKDROP (viewer.js): the theme's viewport colours, drawn as the page's gradient under a clear scene -
   never a flat black of its own (Areen, dev, 18 Dec) */
const SCENE = () => ({ background: themeRgb("--viewer-canvas", [0.220, 0.200, 0.180]),
  background2: themeRgb("--viewer-canvas-top", [0.078, 0.075, 0.067]) });
/* the deviation ramp in the viewer's own inks, against the REVIEW threshold: calm stone where nothing moved, brighter
   stone as a move nears the threshold, and the review amber past it. There is no movement limit, so nothing on this
   ramp is a failure colour: a move past the threshold only waits for the person's review. */
const STOPS = [[0, [110, 109, 101]], [0.6, [175, 174, 162]], [1.0, [222, 214, 190]]];
const REVIEW = [241, 189, 99];   // --warn: "needs your review"

/** The colour of a move of `v` mm against the review threshold `ref` mm, into out[o..o+2]. Pure, exported for the
 *  browser tier. */
export function deviationColour(v, ref, out = [0, 0, 0], o = 0) {
  // -1 (or anything negative or missing) is a point the server could not measure: the body's own colour, never "0 mm"
  if (!(Number(v) >= 0)) { for (let k = 0; k < 3; k++) out[o + k] = Math.round(BODY[k] * 255); return out; }
  const lim = ref > 0 ? ref : 1;
  const f = Math.max(0, Number(v) || 0) / lim;
  if (f > 1.0001) { out[o] = REVIEW[0]; out[o + 1] = REVIEW[1]; out[o + 2] = REVIEW[2]; return out; }
  let i = 1; while (i < STOPS.length - 1 && f > STOPS[i][0]) i++;
  const [a, ca] = STOPS[i - 1], [b, cb] = STOPS[i], t = Math.min(1, Math.max(0, (f - a) / ((b - a) || 1)));
  for (let k = 0; k < 3; k++) out[o + k] = ca[k] + (cb[k] - ca[k]) * t;
  return out;
}

/* the legend's bar: the ramp up to the threshold at 80%, the review band above it */
const GRADIENT = "linear-gradient(0deg," + STOPS.map(([f, c]) => `rgb(${c}) ${(f * 80).toFixed(1)}%`)
  .concat([`rgb(${REVIEW}) 80.1%`, `rgb(${REVIEW}) 100%`]).join(",") + ")";

/** True when a skin carries a deviation field with at least one measured point (-1 is "not measured"). */
export function hasMeasuredDeviation(skin) {
  return ((skin && skin.patches) || []).some((p) => {
    if (!p.deviation_b64) return false;
    try { return b64f32(p.deviation_b64).some((v) => v >= 0); } catch { return false; }
  });
}

/** The controls and legends the view puts on its canvas. `parts` is {after, before}: why each part cannot be shown,
 *  "" when it can. `noDeviation` is why the colouring cannot be shown, "" when it can. `which` is the part shown. */
export function repairViewChrome(job, repair, { parts = { after: "", before: "" }, noDeviation = "", which = "after" } = {}) {
  const dl = deviationLegend(repair);
  const id = String(job).replace(/[^\w-]/g, "");
  const ref = (k, text) => (text ? `rpv-why-${k}-${id}` : "");
  // A DISABLED OPTION SAYS WHY UNDER ITS SWITCH, in words: one that explained itself only on hover read as a broken
  // control (owner, a prod repair-only run)
  const why = (k, text) => (text ? `<p class="rpv-why" id="${ref(k, text)}">${esc(text)}</p>` : "");
  const partWhy = parts.before || parts.after;
  const P = VIEW_SWITCHES.part, C = VIEW_SWITCHES.colour;
  return `<div class="rpv-ctl">
      <div class="rpv-sw">${segHtml("part", [["after", esc(P.after), parts.after ? ref("part", partWhy) : ""],
        ["before", esc(P.before), parts.before ? ref("part", partWhy) : ""]], which, esc(P.label), "rpv-switch")}${why("part", partWhy)}</div>
      <div class="rpv-sw">${segHtml("colour", [["pins", esc(C.pins), ""], ["dev", esc(C.dev), ref("colour", noDeviation)]],
        "pins", esc(C.label), "rpv-switch")}${why("colour", noDeviation)}</div>
    </div>
    <div class="rpv-foot"><div class="rpv-legend" role="list" aria-label="Pin colours">${LEGEND.map((l) =>
      `<span role="listitem"><i class="rpv-dot ${l.key}" aria-hidden="true"></i>${esc(l.label)}</span>`).join("")}</div>
    <div class="v-hint rpv-hint">Drag to turn · scroll to zoom · click a pin to look at it</div></div>
    <div class="v-legend rpv-dev" hidden>
      <span class="lg-h"><b>${esc(dl.title)}</b></span>
      <span class="scale"><span class="ticks">
        ${dl.allowed != null ? `<span class="lim" style="bottom:80%">${esc(dl.markText)}</span>` : ""}
        <span style="bottom:0">0 mm</span></span>
      <span class="bar" style="background:${GRADIENT}">${dl.allowed != null ? '<i style="bottom:80%"></i>' : ""}</span></span>
      ${dl.reviewText ? `<span class="rpv-review"><i aria-hidden="true"></i><span>${esc(dl.reviewText)}</span></span>` : ""}
      ${dl.maxText ? `<span class="mxv">${esc(dl.maxText)}</span>` : ""}
    </div>`;
}

/** Where a problem is, in millimetres: its first point, else nothing (it is listed, not pinned). */
export function pinPoint(p) {
  const pts = (((p || {}).location || {}).points || []).filter((q) => Array.isArray(q) && q.length === 3
    && q.every((v) => Number.isFinite(Number(v))));
  return pts.length ? pts[0].map(Number) : null;
}

function polyOf(pt) {
  let pts, polys, normals = null;
  if (pt.polys_b64) {
    pts = b64f32(pt.points_b64); polys = b64u32(pt.polys_b64);
    if (pt.normals_b64) normals = b64f32(pt.normals_b64);
  } else {
    pts = b64f32(pt.positions_b64); const n = pts.length / 9; polys = new Uint32Array(n * 4);
    for (let t = 0; t < n; t++) polys.set([3, t * 3, t * 3 + 1, t * 3 + 2], t * 4);
  }
  const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
  pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
  if (normals && normals.length === pts.length) {
    pd.getPointData().setNormals(vtk.Common.Core.vtkDataArray.newInstance(
      { name: "Normals", values: normals, numberOfComponents: 3 }));
  }
  return { pd, nPts: pts.length / 3 };
}

/**
 * Mount the view in `host`. `surfaces` is `{original, repaired}` (either may be missing); `repair` the typed result.
 * Resolves to a controller {focus(id), set(which), colour(mode), stop()}, or null when nothing can be drawn.
 */
export async function mountRepairView(host, job, repair, surfaces) {
  const drawable = (s) => (s && (s.patches || []).length ? s : null);
  const original = drawable(surfaces && surfaces.original), repaired = drawable(surfaces && surfaces.repaired);
  const main = repaired || original;
  if (!main) return null;
  await loadVtk();
  // THE RAMP'S MARK IS THE REVIEW THRESHOLD (#557/#558): there is no movement limit, only a point past which a change
  // waits for the person
  const ref = reviewThresholdMm(repair) ?? (Number(repair && repair.max_change_mm) || 1);
  const hasDeviation = !!repaired && (hasMeasuredDeviation(repaired) || hasMeasuredDeviation(original));
  // the API's own "no repaired file" (repaired: null) is a part kept as it was; the check's skin says nothing either way
  const kept = !!surfaces && surfaces.repaired === null && !surfaces.fromCheck;
  const parts = partSwitchWords({ original: !!original, repaired: !!repaired, kept });
  host.insertAdjacentHTML("beforeend", repairViewChrome(job, repair, {
    parts, noDeviation: deviationSwitchWords({ repaired: !!repaired, measured: hasDeviation }),
    which: repaired ? "after" : "before" }));
  // THE SWITCHES ARE THE PAGE'S, NOT THE CAMERA'S. vtk binds its pointer listeners on `host` itself, so an
  // unshielded press on a switch bubbled into it and vtk captured the pointer on `host`: the release then landed on
  // `host`, and the browser sent the click to `host` instead of the button - no switch ever answered a mouse
  // (owner, a prod repair-only run; reproduced on a personal slug). view_controls.shield stops that at the switch.
  shield(host.querySelector(".rpv-ctl"));
  const canvas = mountCanvas(host, { ...SCENE(), ignore: ".rpv-ctl,.rpv-foot,.rpv-legend,.v-legend,.rp-pin" });
  const { ren, rw, cam } = canvas;
  const overlay = makeOverlay(canvas);

  const draw = (skin) => (skin && skin.patches || []).map((pt) => {
    const { pd, nPts } = polyOf(pt);
    const mapper = vtk.Rendering.Core.vtkMapper.newInstance(); mapper.setInputData(pd);
    const actor = vtk.Rendering.Core.vtkActor.newInstance(); actor.setMapper(mapper);
    const pr = actor.getProperty(); pr.setColor(...BODY); pr.setInterpolationToPhong();
    pr.setAmbient(0.32); pr.setDiffuse(0.76); pr.setSpecular(0.12); pr.setSpecularPower(20);
    ren.addActor(actor);
    let rgb = null;
    if (hasDeviation && pt.deviation_b64) {
      const d = b64f32(pt.deviation_b64);
      // a field that does not match the points is dropped, not trusted: it would colour the wrong faces
      if (d.length === nPts) {
        rgb = new Uint8Array(nPts * 3);
        for (let i = 0; i < nPts; i++) deviationColour(d[i], ref, rgb, i * 3);
      }
    }
    return { actor, mapper, pd, rgb };
  });
  // each part is drawn once and shown or hidden; the original carries its own field (where surface was removed or
  // joined, which no repaired face can show - application/repair_viewer.py BOTH WAYS)
  const after = draw(repaired);
  const before = draw(original);
  [...after, ...before].forEach((e) => e.actor.setVisibility(false));
  (after.length ? after : before).forEach((e) => e.actor.setVisibility(true));

  cam.azimuth(45); cam.elevation(25); ren.resetCamera(); rw.render();
  const bounds = ren.computeVisiblePropBounds().slice();
  const diag = Math.max(Math.hypot(bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]), 1e-9);
  // the whole part on screen with a margin, for the pane's real shape (scene/fit.js); the tab is
  // often mounted hidden, so the observer's first real size re-fits it
  // THE GAP THE USER SEES, as the 3D view frames it (viewer.js frameCam): the canvas runs under the chat and the result
  // panel, so the part is framed between them and a pin's spot lands in their middle - never under a panel
  const box = host.closest(".rr-result");
  function seenInset() {
    const c = host.getBoundingClientRect();
    if (!(c.width > 0 && c.height > 0)) return [0, 0];
    const over = (el) => { if (!el || el.hidden) return null; const b = el.getBoundingClientRect();
      return b.width > 0 && b.height > 0 && b.bottom > c.top + 1 && b.top < c.bottom - 1
        && getComputedStyle(el).visibility !== "hidden" ? b : null; };
    const chat = over(document.getElementById("stage")), bar = over(box && box.querySelector(":scope > .v-bar"));
    let l = c.left, r = c.right;
    if (chat && chat.left <= c.left + 1 && chat.right > l) l = Math.min(chat.right, c.right);
    if (bar && bar.right >= c.right - 24 && bar.left < r) r = Math.max(bar.left, c.left);
    return r - l < 0.25 * c.width ? [0, 0] : [l - c.left, c.right - r];
  }
  const centre = () => { const [il, ir] = seenInset(), W = host.clientWidth || 1;
    cam.setWindowCenter((ir - il) / W, 0); return (W - il - ir) / W; };
  const fit = () => {
    const share = centre();
    if (!fitBounds(cam, bounds, aspectOf(canvas.apiRW) * share)) ren.resetCamera(bounds);
    ren.resetCameraClippingRange(); rw.render(); };
  canvas.fit = fit;
  // the chat folded or shown, the panel folded: the gap moved, so the view follows it (a framing the user made stays
  // where they put it, only re-centred)
  const app = document.getElementById("app");
  const gapWatch = app ? new MutationObserver(() => {
    if (!host.isConnected) { gapWatch.disconnect(); return; }
    if (canvas.touched) { centre(); rw.render(); overlay.tick(); } else fit();
  }) : null;
  if (gapWatch) gapWatch.observe(app, { attributes: true, attributeFilter: ["class"] });

  // THE SKIN'S OWN SCALE: problems are located in millimetres; the skin is in metres as the check read the file,
  // rescaled when the user confirmed another unit (the same correction the review view makes)
  const toSkin = (v) => (v / 1000) * (Number(main.rescaled_by) || 1);
  const probs = (repair && repair.problems) || [];
  const pins = [];
  // where the server pinned each problem (its own point, else the centre of its first face), by id
  const served = new Map(((surfaces && surfaces.pins) || []).map((q) => [String(q.id), q.point]));
  probs.forEach((p, i) => {
    const at = pinPoint(p) || pinPoint({ location: { points: [served.get(String(p.id))] } });
    if (!at) return;
    const s = statusOf(p), n = i + 1;
    const el = document.createElement("button");
    el.type = "button";
    el.className = `v-pin rp-pin ${s}`;
    el.textContent = String(n);
    el.dataset.id = String(p.id ?? n);
    el.setAttribute("aria-label", `Problem ${n}: ${problemName(p.type, p.type_text)}, ${LEGEND.find((l) => l.key === s).label.toLowerCase()}`);
    el.title = `${n}. ${problemName(p.type, p.type_text)} - ${LEGEND.find((l) => l.key === s).label.toLowerCase()}`;
    host.appendChild(el);
    shield(el);   // a pin is pressed, not orbited from: its click must reach it (see the switches above)
    const w = at.map(toSkin);
    overlay.anchor(el, () => w);
    el.onclick = () => focus(el.dataset.id);
    pins.push({ id: el.dataset.id, el, at: w, p });
  });

  function focus(id) {
    const pin = pins.find((q) => q.id === String(id));
    if (!pin) return false;
    pins.forEach((q) => q.el.classList.toggle("sel", q === pin));
    canvas.touched = true;
    const reach = 0.35 * diag, fp = cam.getFocalPoint(), pos = cam.getPosition();
    let dir = [pos[0] - fp[0], pos[1] - fp[1], pos[2] - fp[2]];
    const L = Math.hypot(...dir) || 1; dir = dir.map((v) => v / L);
    cam.setFocalPoint(...pin.at);
    cam.setPosition(pin.at[0] + dir[0] * reach, pin.at[1] + dir[1] * reach, pin.at[2] + dir[2] * reach);
    ren.resetCameraClippingRange(); rw.render(); overlay.tick();
    host.dispatchEvent(new CustomEvent("repair-focus", { detail: { id: pin.id } }));
    return true;
  }

  let which = after.length ? "after" : "before", mode = "pins";
  function paint() {
    const shown = which === "after" ? after : before;
    after.forEach((e) => e.actor.setVisibility(shown === after));
    before.forEach((e) => e.actor.setVisibility(shown === before));
    const dev = mode === "dev";
    [...after, ...before].forEach((e) => {
      if (dev && e.rgb) {
        e.pd.getPointData().setScalars(vtk.Common.Core.vtkDataArray.newInstance(
          { name: "deviation", values: e.rgb, numberOfComponents: 3 }));
        e.mapper.setScalarModeToUsePointData(); e.mapper.setColorModeToDirectScalars(); e.mapper.setScalarVisibility(true);
      } else e.mapper.setScalarVisibility(false);
    });
    const leg = host.querySelector(".rpv-dev");
    // the scale is shown only over a part it colours: a part with no field is drawn in its own colour, unexplained
    if (leg) leg.hidden = !(dev && shown.some((e) => e.rgb));
    host.querySelector(".rpv-legend").hidden = dev;
    pins.forEach((q) => { q.el.hidden = dev; });
    setSeg(host, "part", which); setSeg(host, "colour", mode);
    rw.render(); overlay.tick();
  }
  // a side with nothing drawn is never chosen, whoever asks (the switch disables it; the debug handle may not)
  const set = (w) => { which = w === "before" ? (before.length ? "before" : which) : (after.length ? "after" : which); paint(); };
  const colour = (m) => { mode = m === "dev" && hasDeviation ? "dev" : "pins"; paint(); };
  bindSeg(host, "part", set);
  bindSeg(host, "colour", colour);
  canvas.setRenderScale(); fit(); paint();

  window._vdbg = window._vdbg || {};
  const api = { focus, set, colour,
    state: () => ({ which, mode, pins: pins.length, visiblePins: pins.filter((q) => !q.el.hidden).length,
      before: before.length, after: after.length,
      shown: (which === "after" ? after : before).filter((e) => e.actor.getVisibility()).length,
      hidden: (which === "after" ? before : after).filter((e) => e.actor.getVisibility()).length,
      coloured: [...after, ...before].some((e) => e.actor.getVisibility() && e.mapper.getScalarVisibility()),
      focal: cam.getFocalPoint() }),
    // the camera as the browser tests project the part through it
    view: () => ({ focal: cam.getFocalPoint().slice(), position: cam.getPosition().slice(), up: cam.getViewUp().slice(),
      angle: cam.getViewAngle(), size: canvas.apiRW.getSize().slice(), bounds: bounds.slice() }),
    stop() { if (gapWatch) gapWatch.disconnect(); overlay.stop(); canvas.dispose(); delete window._vdbg["repair:" + job]; } };
  window._vdbg["repair:" + job] = api;
  return api;
}
