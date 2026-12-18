// Responsibility: One open viewer as the workspace packages see it (spec Part 5.2): the `viewerApi` handed to every
//                 onViewer listener, and the Colour by rows packages register (registerColourBy) added to the
//                 viewer's two Colour by lists - the line on the canvas and Parts > Show.
// Owns: which registered row colours this viewer now, and the face colours / selection it set.
// Boundaries: viewer.js hands it the vtk pieces it needs and keeps everything else. The built-in shape measures, their
//             ramp, key, card and histogram are viewer.js's and are never touched here: a registered row and a
//             built-in measure take turns (choosing one clears the other). With no row registered and no listener,
//             this adds nothing to the page.
import { colourByRows, viewerOpened } from "../workspace/registry.js";
import { b64f32 } from "./scene/vtk_load.js";
import { shield } from "./view_controls.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
/* how far the faces not chosen sink toward the backdrop: more when the chosen ones have a colour of their own */
const DIM = 0.45, DIM_LIT = 0.62;

/** Wire one viewer. `o`: {job, surf, host, entries, rw, cam, colourBox, opts: {sid, build}, metrics() (the built-in
 *  measures' keys), activeMetric(), setMetric(m) (toggles, as the canvas line does), sceneBg(), setCamera(c),
 *  chainMetric(fn)}. Returns the viewerApi. */
export function attachWorkspace(o) {
  const { job, surf, host, entries, rw, cam } = o;
  const faceCount = entries.reduce((s, en) => s + en.nCells, 0);
  let extRgb = null, selMask = null, selRgb = null, active = null, shownSig = null;

  /* ---------------------------------------------------------------- the face colours */
  function setScalars(en, rgb) {
    const mp = en.actor.getMapper();
    en.pd.getCellData().setScalars(globalThis.vtk.Common.Core.vtkDataArray.newInstance(
      { name: "ws", values: rgb, numberOfComponents: 3 }));
    mp.setScalarModeToUseCellData(); mp.setColorModeToDirectScalars();
    if (mp.setInterpolateScalarsBeforeMapping) mp.setInterpolateScalarsBeforeMapping(false);
    mp.setScalarVisibility(true);
  }
  function paint() {
    const bg = o.sceneBg().map((x) => x * 255);
    let at = 0;
    for (const en of entries) {
      const n = en.nCells;
      if (!extRgb && !selMask) { en.actor.getMapper().setScalarVisibility(false); at += n; continue; }
      const rgb = new Uint8Array(n * 3);
      const pc = en.actor.getProperty().getColor();
      for (let i = 0; i < n; i++) {
        const j = (at + i) * 3;
        if (extRgb) { rgb[i * 3] = extRgb[j]; rgb[i * 3 + 1] = extRgb[j + 1]; rgb[i * 3 + 2] = extRgb[j + 2]; }
        else { rgb[i * 3] = pc[0] * 255; rgb[i * 3 + 1] = pc[1] * 255; rgb[i * 3 + 2] = pc[2] * 255; }
        if (!selMask) continue;
        const d = selRgb ? DIM_LIT : DIM;
        if (!selMask[at + i]) for (let k = 0; k < 3; k++) rgb[i * 3 + k] = rgb[i * 3 + k] * (1 - d) + bg[k] * d;
        else if (selRgb) for (let k = 0; k < 3; k++) rgb[i * 3 + k] = selRgb[k];
      }
      setScalars(en, rgb);
      at += n;
    }
  }

  /* ---------------------------------------------------------------- the api */
  const keyHost = document.createElement("div");
  // While a package's key is in it, it wears the built-in key's own classes: a key drawn as .scale > .ticks + .bar looks
  // exactly like the shape key. Empty, it is only .ws-key, so the viewer has no second legend (the shape key and a
  // package's key never show together: picking either clears the other).
  keyHost.className = "ws-key";
  keyHost.dataset.ws = "key";
  const wearKey = () => {
    const on = keyHost.childNodes.length > 0;
    if (keyHost.classList.contains("v-legend") !== on) { keyHost.classList.toggle("v-legend", on); keyHost.classList.toggle("v-key", on); }
  };
  new MutationObserver(wearKey).observe(keyHost, { childList: true });
  shield(keyHost);
  host.appendChild(keyHost);
  const menuHost = document.createElement("div");
  menuHost.className = "ws-colour-opts";
  if (o.colourBox) o.colourBox.after(menuHost);

  const camFns = new Set();
  let camQueued = false;
  const camSub = cam.onModified(() => {
    if (camQueued || !camFns.size) return;
    camQueued = true;
    requestAnimationFrame(() => { camQueued = false; const c = api.camera(); for (const fn of camFns) { try { fn(c); } catch (e) { console.warn("onCamera", e); } } });
  });

  const api = {
    sid: (o.opts && o.opts.sid) || null,
    build: o.opts && o.opts.build != null ? o.opts.build : null,
    job, surf, faceCount, keyHost, menuHost,
    /** One value per drawn face for measure `key` (quality_fields.patches[p][key + "_b64"]), in draw order; NaN on a
     *  patch that has none; null when no patch has it. */
    values(key) {
      const qf = surf && surf.quality_fields;
      if (!qf || !qf.patches) return null;
      const out = new Float32Array(faceCount);
      let at = 0, any = false;
      for (const en of entries) {
        const p = qf.patches[en.patch], b = p && p[key + "_b64"];
        const a = b ? b64f32(b) : null;
        if (a && a.length === en.nCells) { out.set(a, at); any = true; } else out.fill(NaN, at, at + en.nCells);
        at += en.nCells;
      }
      return any ? out : null;
    },
    /** rgb: one byte triple per drawn face (length faceCount * 3), or null for the parts' own colours. */
    setFaceColours(rgb) {
      extRgb = rgb && rgb.length >= faceCount * 3 ? rgb : null;
      paint(); rw.render();
    },
    /** indices: drawn faces to stand out (the rest sink toward the backdrop), or null for none. `rgb` ([r, g, b], 0 to
     *  255): the colour they stand out in; left out, they keep their own. */
    selectFaces(indices, rgb = null) {
      selRgb = indices && Array.isArray(rgb) && rgb.length === 3 ? rgb : null;
      if (!indices) selMask = null;
      else { selMask = new Uint8Array(faceCount); for (const i of indices) if (i >= 0 && i < faceCount) selMask[i] = 1; }
      paint(); rw.render();
    },
    camera() {
      return { position: cam.getPosition().slice(), focal: cam.getFocalPoint().slice(), up: cam.getViewUp().slice(),
        angle: cam.getViewAngle(), scale: cam.getParallelScale(), parallel: !!cam.getParallelProjection() };
    },
    setCamera(c) { if (c && c.position && c.focal && c.up) o.setCamera(c); },
    onCamera(fn) { camFns.add(fn); return () => camFns.delete(fn); },
    render() { rw.render(); },
    /** The patch names, in draw order. */
    patches: entries.map((en) => en.patch),
    /** names: draw (and pick) only these patches (surf.patches[].name); null: all of them again. One render. */
    showPatches(names) {
      const next = Array.isArray(names) ? names.map(String) : null;
      const sig = next ? next.slice().sort().join("\n") : null;
      if (sig === shownSig) return;
      shownSig = sig;
      if (o.showPatches) o.showPatches(next);
    },
    /** Parts > Show > Surface: "solid" | "edges" | "wire". */
    surface() { return o.surface ? o.surface() : null; },
    setSurface(mode) { if (o.setSurface) o.setSurface(mode); },
    /** The Section switch (the cut's axis, place and flip stay the user's). */
    section() { return o.section ? !!o.section() : false; },
    setSection(on) { if (o.setSection) o.setSection(!!on); },
    /** The patches drawn now (after showPatches and the Parts panel's own hide/isolate). */
    visiblePatches() { return entries.filter((en) => en.actor.getVisibility()).map((en) => en.patch); },
    /** (the frame's `view` push) colour by a built-in measure or a registered row's key; null: the parts' colours. */
    colourBy(key, { range = null } = {}) {
      api.range = range;
      if (!key) { clearExt(); if (o.activeMetric()) o.setMetric(o.activeMetric()); return true; }
      const row = rows.find((r) => r.key === key);
      if (row) { if (active !== row) pick(row); else { row.clear(api); row.apply(api); } return true; }
      if (o.metrics().includes(key)) { if (o.activeMetric() !== key) o.setMetric(key); return true; }
      return false;
    },
    range: null,
    get colouredBy() { return active ? active.key : o.activeMetric(); },
  };

  /* ---------------------------------------------------------------- registered Colour by rows */
  const rows = [];            // the rows on this viewer's two lists, in the registry's order
  function mark() {
    const k = active ? active.key : null;
    document.querySelectorAll(`#v-heatctl-${CSS.escape(job)} a[data-ext]`).forEach((a) => {
      const on = a.dataset.ext === k; a.classList.toggle("on", on); a.setAttribute("aria-pressed", String(on)); });
    if (o.colourBox) o.colourBox.querySelectorAll("[data-ext]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.ext === k)));
    if (o.colourBox && k) o.colourBox.querySelectorAll("[data-colour]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  }
  function clearExt() {
    if (!active) return;
    const was = active;
    active = null;
    try { was.clear(api); } catch (e) { console.warn(`colour by ${was.key}`, e); }
    keyHost.replaceChildren();
    extRgb = null; paint(); rw.render();
    mark();
  }
  function pick(row) {
    if (active === row) { clearExt(); if (o.colourBox) o.colourBox.querySelector('[data-colour="part"]')?.setAttribute("aria-pressed", "true"); return; }
    clearExt();
    if (o.activeMetric()) o.setMetric(o.activeMetric());      // the built-in measure goes first
    active = row;
    try { row.apply(api); } catch (e) { console.warn(`colour by ${row.key}`, e); active = null; }
    mark();
  }
  let ctl = null;
  /* the two lists made ready for rows: once, when this viewer gets its first one */
  function setUpLists() {
    // the line on the canvas: made here when the mesh has no built-in measure
    ctl = document.getElementById(`v-heatctl-${job}`);
    if (!ctl) {
      ctl = document.createElement("div"); ctl.className = "v-heatctl"; ctl.id = `v-heatctl-${job}`; ctl.textContent = "Colour by ";
      shield(ctl); host.appendChild(ctl);
    }
    // a built-in measure picked on the line clears a registered row first
    ctl.addEventListener("click", (e) => { if (e.target.closest("a[data-metric]")) clearExt(); }, true);
    // Parts > Show
    if (o.colourBox) {
      const row = o.colourBox.closest(".vo-colour-row");
      if (row) row.hidden = false;
      if (!o.colourBox.querySelector('[data-colour="part"]'))
        o.colourBox.insertAdjacentHTML("afterbegin", `<button type="button" class="vo-item" data-colour="part" aria-pressed="true">Part</button>`);
      o.colourBox.addEventListener("click", (e) => {
        const ext = e.target.closest("[data-ext]");
        if (ext) { pick(rows.find((r) => r.key === ext.dataset.ext)); return; }
        const b = e.target.closest("[data-colour]");
        if (!b) return;
        clearExt();
        if (b.dataset.colour === "part") b.setAttribute("aria-pressed", "true");
      }, true);
    }
    // a built-in measure chosen anywhere (the card, a check row) takes over from a registered row
    o.chainMetric((m) => { if (m && active) clearExt(); });
  }
  /* Put the registered rows this mesh has values for on both lists: as the viewer opens, and again for a row registered
     after that. A row already there is left as it is, a new one takes its place in the registry's order, and the colour
     the user is looking at does not change. */
  function addRows() {
    const all = colourByRows();
    const at = (key) => all.findIndex((r) => r.key === key);
    for (const r of all) {
      if (rows.some((x) => x.key === r.key)) continue;
      try { if (!r.available(surf)) continue; } catch { continue; }
      if (!ctl) setUpLists();
      let i = rows.findIndex((x) => at(x.key) > at(r.key));
      if (i < 0) i = rows.length;
      const next = rows[i];
      const put = (list, html) => {
        const before = next && list.querySelector(`[data-ext="${CSS.escape(next.key)}"]`);
        if (before) before.insertAdjacentHTML("beforebegin", html); else list.insertAdjacentHTML("beforeend", html);
      };
      rows.splice(i, 0, r);
      put(ctl, `<a data-ext="${esc(r.key)}" role="button" tabindex="0" aria-pressed="false">${esc(r.label)}</a>`);
      ctl.querySelector(`a[data-ext="${CSS.escape(r.key)}"]`).onclick = () => pick(r);
      if (o.colourBox) put(o.colourBox, `<button type="button" class="vo-item" data-ext="${esc(r.key)}" aria-pressed="false">${esc(r.label)}</button>`);
    }
  }
  addRows();
  /** (registry.registerColourBy) a row was registered while this viewer is open. */
  api.colourByAdded = addRows;

  // a viewer taken off the page (a revised mesh replaced it) is gone: the registry no longer hands it out
  Object.defineProperty(api, "gone", { get: () => !host.isConnected });
  api.dispose = () => { try { camSub && camSub.unsubscribe && camSub.unsubscribe(); } catch { /* gone */ } camFns.clear(); };
  viewerOpened(api);
  return api;
}
