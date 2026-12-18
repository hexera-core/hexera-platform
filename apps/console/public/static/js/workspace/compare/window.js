// Responsibility: The Compare window: 2-6 ticked builds side by side, Colour by, Lock cameras and Shared range (both
// on by default), one key, and a click on a cell opens that build alone in the Viewer.
// Boundaries: data comes only through the workspace API it is handed (gridSurface, listBuilds); the meshes are drawn
// by grid.js in one WebGL context. Every state is drawn: nothing ticked, one ticked, loading, a build that will not
// load (the others still show), and more than six ticked.

import { decodePatches, faceValues, measuresOf, worstOf } from "./payload.js";
import { flipFor, keyWindow, shapeRamp } from "./shape_ramp.js";
import { mountScene } from "./grid.js";
import { mountMenu } from "../measures/menu.js";
import { mountKey } from "../measures/key.js";
import { colourValues, valueRange, unionRange, NO_VALUE, fmtValue, fmtCount } from "../measures/ramp.js";
import { MEASURES, scaled, displayUnit, metricMeta } from "../measures/defs.js";
import { bands, onBands } from "../measures/colour.js";

/* Each build's size values in mm, whatever unit that build's mesh is in (FEA solids often ship metres). */
function unitScale(surf, m) {
  if (m.family !== "size") return 1;
  const md = metricMeta(surf, m.key);
  return displayUnit(m.key, md && md.unit).scale;
}

export const MAX_CELLS = 6;
const SIZE_ORDER = MEASURES.map((m) => m.key);
const esc = (s) => String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

export const ICON = `<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="1.5" y="2.5" width="5.5" height="11" rx="1"/><rect x="9" y="2.5" width="5.5" height="11" rx="1"/></svg>`;

/** The numbers to compare, in the order asked, without repeats or junk. */
export function pickBuilds(args, ctx) {
  const raw = (args && (args.builds || args.ref)) || (ctx && (ctx.ticked || ctx.builds)) || [];
  const list = (Array.isArray(raw) ? raw : [raw]).map(Number).filter((n) => Number.isInteger(n) && n > 0);
  return [...new Set(list)];
}

/** Columns for n cells: 2 side by side, 3 in a row, 4 as 2 x 2, 5-6 as 3 x 2. */
export const columnsFor = (n) => (n <= 3 ? Math.max(n, 1) : n === 4 ? 2 : 3);

/**
 * deps: { gridSurface(sid, n), listBuilds(sid), currentPart(), openWindow(id, args), loadVtk() }
 */
export function compareWindow(deps) {
  let root = null, ctxNow = null, scene = null, run = 0, offBands = null;
  const state = { builds: [], lock: true, shared: true, measure: null };

  function mount(el, ctx) {
    root = el; ctxNow = ctx;
    el.classList.add("ws-cmp");
    el.innerHTML = `
      <header class="ws-cmp-h">
        <span class="ws-cmp-t">Compare</span>
        <span class="ws-cmp-note" hidden></span>
        <span class="ws-cmp-sp"></span>
        <span class="ws-cmp-colour"></span>
        <button type="button" class="ws-cmp-tg" data-t="lock" aria-pressed="true"><i></i>Lock cameras</button>
        <button type="button" class="ws-cmp-tg" data-t="shared" aria-pressed="true"><i></i>Shared range</button>
      </header>
      <div class="ws-cmp-body">
        <div class="ws-cmp-grid"></div>
        <div class="ws-cmp-gl"></div>
        <p class="ws-cmp-empty" hidden></p>
      </div>
      <footer class="ws-cmp-key"></footer>`;
    el.querySelectorAll(".ws-cmp-tg").forEach((b) => {
      b.onclick = () => {
        const on = b.getAttribute("aria-pressed") !== "true";
        b.setAttribute("aria-pressed", String(on));
        if (b.dataset.t === "lock") { state.lock = on; if (scene) scene.setLocked(on); }
        else { state.shared = on; paint(); }
      };
    });
    offBands = onBands(() => paint());
  }

  function unmount() {
    run++;
    if (scene) { scene.dispose(); scene = null; }
    if (offBands) offBands();
    root = null;
  }

  const q = (s) => root && root.querySelector(s);

  function empty(text) {
    if (scene) { scene.dispose(); scene = null; }
    q(".ws-cmp-grid").innerHTML = "";
    q(".ws-cmp-key").innerHTML = "";
    q(".ws-cmp-colour").innerHTML = "";
    q(".ws-cmp-t").textContent = "Compare";
    const p = q(".ws-cmp-empty"); p.hidden = false; p.textContent = text;
    root.classList.add("is-empty");
    root.querySelectorAll(".ws-cmp-tg").forEach((b) => (b.hidden = true));
  }

  async function show(args, ctx) {
    if (!root) return;
    ctxNow = ctx || ctxNow;
    const my = ++run;
    const part = (deps.currentPart && deps.currentPart()) || {};
    const sid = (args && args.sid) || (ctxNow && ctxNow.sid) || part.sid;
    let nums = pickBuilds(args, ctxNow);
    const over = nums.length > MAX_CELLS ? nums.length : 0;
    nums = nums.slice(0, MAX_CELLS);
    if (args && (args.colour_by || args.measure)) state.measure = args.colour_by || args.measure;
    // a range Opus set with show() lands on the shared key of a size measure (shape keys keep the viewer's scale)
    const r = args && args.range;
    if (Array.isArray(r) && r.length === 2 && Number.isFinite(r[0]) && Number.isFinite(r[1]) && r[1] > r[0]) {
      sharedSize = [r[0], r[1]]; sharedFor = state.measure;
    }
    const note = q(".ws-cmp-note");
    note.hidden = !over;
    note.textContent = over ? `the first ${MAX_CELLS} of ${over} ticked` : "";
    if (nums.length < 2 || !sid) {
      empty(nums.length === 1 ? `Tick one more build in Builds to compare #${nums[0]} with it.`
                              : "Tick 2 to 6 builds in Builds to see them side by side.");
      return;
    }
    root.classList.remove("is-empty");
    q(".ws-cmp-empty").hidden = true;
    root.querySelectorAll(".ws-cmp-tg").forEach((b) => (b.hidden = false));
    q(".ws-cmp-t").textContent = `Compare · ${nums.length} builds`;
    const t0 = performance.now();
    if (scene) { scene.dispose(); scene = null; }
    // the cells at their final size at once, each saying which build is coming: nothing jumps when data arrives
    const grid = q(".ws-cmp-grid");
    grid.style.setProperty("--cols", String(columnsFor(nums.length)));
    grid.style.setProperty("--rows", String(Math.ceil(nums.length / columnsFor(nums.length))));
    grid.innerHTML = nums.map((n) => `
      <div class="ws-cmp-cell is-loading" data-n="${n}">
        <div class="ws-cmp-view"></div>
        <div class="ws-cmp-cap"><b>#${n}</b><span class="ws-cmp-facts">Loading…</span></div>
        <div class="ws-cmp-ck"></div>
      </div>`).join("");
    q(".ws-cmp-key").innerHTML = "";

    const factsP = Promise.resolve(deps.listBuilds ? deps.listBuilds(sid) : { builds: [] })
      .then((r) => Object.fromEntries(((r && r.builds) || []).map((b) => [b.number, b]))).catch(() => ({}));
    // the workspace API answers null when a call fails (it never throws): that is "could not be loaded" too
    const loaded = await Promise.all(nums.map((n) => Promise.resolve(deps.gridSurface(sid, n))
      .then((surf) => (surf ? { n, surf, patches: decodePatches(surf) } : { n, error: new Error("no answer") }))
      .catch((e) => ({ n, error: e }))));
    const facts = await factsP;
    try { if (deps.loadVtk) await deps.loadVtk(); } catch (e) { /* drawn as an error below */ }
    if (my !== run || !root) return;

    const ok = loaded.filter((b) => !b.error && b.patches && b.patches.length);
    loaded.forEach((b) => {
      const cell = grid.querySelector(`.ws-cmp-cell[data-n="${b.n}"]`);
      cell.classList.remove("is-loading");
      const f = facts[b.n] || {};
      cell.title = `Click to open #${b.n} alone`;
      if (!ok.includes(b)) {
        cell.classList.add("is-error");
        cell.querySelector(".ws-cmp-facts").textContent = b.error ? "Could not be loaded." : "No mesh to show.";
        cell.removeAttribute("title");
        if (b.error) {
          const again = document.createElement("button");
          again.type = "button"; again.className = "ws-cmp-again"; again.textContent = "Try again";
          again.onclick = () => show(args, ctxNow);
          cell.querySelector(".ws-cmp-cap").appendChild(again);
        }
      }
      b.cells = f.facts && Number.isFinite(f.facts.cells) ? f.facts.cells : null;
      b.status = f.status_words || null;
    });
    if (!ok.length) { empty("None of these builds could be loaded. Open Builds and tick others."); return; }
    if (!window.vtk) { empty("The 3D view could not start in this browser."); return; }

    state.builds = ok;
    const cellEls = ok.map((b) => grid.querySelector(`.ws-cmp-cell[data-n="${b.n}"]`));
    try {
      scene = mountScene(q(".ws-cmp-gl"), cellEls, ok);
      scene.setLocked(state.lock);
    } catch (e) {
      console.warn("compare scene", e);
      empty("The 3D view could not start. Open each build in the Viewer instead.");
      return;
    }
    colourMenu();
    paint();
    bindOpen(cellEls);
    root.dataset.ms = String(Math.round(performance.now() - t0));
  }

  /* COLOUR BY: Part, then the shape measures the builds have, then the size measures. */
  function available() {
    const seen = new Map();
    state.builds.forEach((b) => measuresOf(b.surf).forEach((m) => { if (!seen.has(m.key)) seen.set(m.key, m); }));
    const all = [...seen.values()];
    const shape = all.filter((m) => m.family === "shape");
    const size = all.filter((m) => m.family === "size").sort((a, b) => SIZE_ORDER.indexOf(a.key) - SIZE_ORDER.indexOf(b.key));
    return shape.concat(size);
  }
  function colourMenu() {
    const host = q(".ws-cmp-colour");
    host.innerHTML = "";
    const list = available();
    const keys = list.map((m) => m.key);
    if (!keys.includes(state.measure) && state.measure !== "part") {
      state.measure = keys.includes("scaled_jacobian") ? "scaled_jacobian" : (keys[0] || "part");
    }
    const items = [{ value: "part", label: "Part" }].concat(list.map((m) => ({ value: m.key, label: m.label })));
    const label = () => `Colour by ${(items.find((i) => i.value === state.measure) || items[0]).label}`;
    const menu = mountMenu(host, { label: label(), items, value: state.measure, cls: "ws-menu--colour",
      onPick: (v) => { state.measure = v; menu.el.querySelector(".ws-menu-l").textContent = label(); paint(); } });
  }

  let sharedSize = null;   // the range dragged on the shared key, until the measure changes
  let sharedFor = null;
  function paint() {
    if (!scene || !root) return;
    const key = q(".ws-cmp-key");
    key.innerHTML = "";
    const cellEls = state.builds.map((b) => root.querySelector(`.ws-cmp-cell[data-n="${b.n}"]`));
    cellEls.forEach((c) => { c.querySelector(".ws-cmp-ck").innerHTML = ""; });
    const m = available().find((x) => x.key === state.measure) || null;
    if (sharedFor !== state.measure) { sharedSize = null; sharedFor = state.measure; }
    const vals = state.builds.map((b) => (m ? scaled(faceValues(b.surf, b.patches, m.key), unitScale(b.surf, m)) : null));
    // captions: cells, and the worst value of the measure shown
    state.builds.forEach((b, i) => {
      const bits = [];
      if (b.cells !== null) bits.push(`${fmtCount(b.cells)} cells`);
      if (m) {
        const w = worstOf(vals[i], m.low);
        bits.push(w === null ? "no values" : `${m.low ? "lowest" : "highest"} ${fmtValue(w, m.unit, m.key === "layers")}`);
      }
      cellEls[i].querySelector(".ws-cmp-facts").textContent = bits.join(" · ") || "\u00a0";
    });
    root.classList.toggle("is-part", !m);
    if (!m) { state.builds.forEach((_, i) => scene.setColours(i, null)); scene.render(); return; }

    if (m.family === "shape") {
      const fm = flipFor(m);
      const raws = vals.map((v) => valueRange(v));
      const maxes = raws.map((r) => (r ? Math.max(fm.flip(r[0]), fm.flip(r[1])) : null));
      const rawAll = unionRange(raws);
      const sharedMax = Math.max(...maxes.filter((x) => x !== null), fm.max || 0);
      state.builds.forEach((b, i) => {
        const rp = shapeRamp(fm, state.shared ? sharedMax : maxes[i]);
        const v = vals[i];
        if (!v) { scene.setColours(i, null); return; }
        const rgb = new Uint8Array(v.length * 3);
        for (let k = 0; k < v.length; k++) {
          if (Number.isFinite(v[k])) rp.color(fm.flip(v[k]), rgb, k * 3);
          else { rgb[k * 3] = NO_VALUE[0]; rgb[k * 3 + 1] = NO_VALUE[1]; rgb[k * 3 + 2] = NO_VALUE[2]; }
        }
        scene.setColours(i, rgb);
        if (!state.shared) shapeKey(cellEls[i].querySelector(".ws-cmp-ck"), m, fm, rp, true, raws[i]);
      });
      if (state.shared) shapeKey(key, m, fm, shapeRamp(fm, sharedMax), false, rawAll);
    } else {
      const ranges = vals.map((v) => valueRange(v));
      const full = unionRange(ranges) || [0, 1];
      const draw = (i, r) => {
        const v = vals[i];
        if (!v) { scene.setColours(i, null); return; }
        scene.setColours(i, colourValues(v, { lo: r[0], hi: r[1], bands: bands(), limit: m.limit, low: m.low }));
      };
      if (state.shared) {
        const cur = sharedSize || full;
        state.builds.forEach((_, i) => draw(i, cur));
        const k = mountKey(key, {
          label: m.label, unit: m.unit, integer: m.key === "layers", horizontal: true,
          onRange: (r) => { sharedSize = r; state.builds.forEach((_, i) => draw(i, r)); k.update({ lo: r[0], hi: r[1] }); scene.render(); },
          onReset: () => { sharedSize = null; paint(); },
        });
        k.update({ lo: cur[0], hi: cur[1], bands: bands(), limit: m.limit, low: m.low });
      } else {
        state.builds.forEach((_, i) => {
          const r = ranges[i] || full;
          draw(i, r);
          const k = mountKey(cellEls[i].querySelector(".ws-cmp-ck"), { label: m.label, unit: m.unit,
            integer: m.key === "layers", horizontal: true, fixed: true, cls: "ws-mkey--cell" });
          k.update({ lo: r[0], hi: r[1], bands: bands(), limit: m.limit, low: m.low });
        });
      }
    }
    scene.render();
  }

  function shapeKey(host, m, fm, rp, cell, rawRange) {
    // the ramp works on the flipped value (distance from a perfect element); the ticks read in the measure's own terms.
    // The ends are the field's own range (with the limit), the bar the faces' own colours over it
    const [lo, hi, limitEnd] = keyWindow(m, fm, rawRange);
    const k = mountKey(host, { label: m.label, unit: m.unit, horizontal: true, fixed: true,
      cls: cell ? "ws-mkey--cell" : "", background: () => rp.cssRange("to right", lo, hi),
      display: m.low ? (x) => (m.best ?? 1) - x : null });
    // an end that is the limit itself is said once, by the limit's own words
    k.update({ lo, hi, limit: fm.limit, low: false, hiText: limitEnd ? "" : null });
    return k;
  }

  /* A CLICK ON A CELL opens that build alone; a drag still turns the camera. */
  function bindOpen(cellEls) {
    const gl = q(".ws-cmp-gl");
    let down = null;
    gl.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY, t: performance.now() }; }, true);
    gl.addEventListener("pointerup", (e) => {
      if (!down || e.button !== 0) return;
      const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y), dt = performance.now() - down.t;
      down = null;
      if (moved > 4 || dt > 450) return;
      const i = cellEls.findIndex((c) => { const r = c.getBoundingClientRect(); return e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom; });
      if (i >= 0 && deps.openWindow) deps.openWindow("viewer", { builds: [state.builds[i].n] });
    }, true);
  }

  return {
    id: "compare", label: "Compare", icon: ICON, order: 30,
    mount, show, unmount,
    _state: state, _scene: () => scene,
  };
}
