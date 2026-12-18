// Responsibility: Plug the viewer measures into the workspace: the Colour by rows (Cell size, First layer,
// y+ estimate, Layers, Distance to CAD), the Bands and Surface menus, the regions list, the orbit hint, and a range
// Opus set with show().
// Boundaries: everything goes through the registry it is handed (registerColourBy, onViewer, onPush, css). index.js
// hands it the real one; the tests hand it a stand-in.

import { MEASURES, hasMeasure } from "./defs.js";
import { applyMeasure, clearMeasure, activeOn, bands, setBands } from "./colour.js";
import { mountSurfaceMenu } from "./surface_menu.js";
import { mountRegions } from "./regions.js";
import { showOrbitHint } from "./hint.js";
import { mountMenu } from "./menu.js";
import { BAND_CHOICES } from "./ramp.js";

const MINE = new Set(MEASURES.map((m) => m.key));

export function install(reg) {
  if (reg.css) reg.css("/static/css/ws_measures.css");
  const viewers = new Set();          // the viewers open now
  const menus = new WeakMap();        // viewerApi -> { bands }

  function bandsMenuOn(api, on) {
    const m = menus.get(api);
    if (m && m.bands) m.bands.el.hidden = !on;
  }

  MEASURES.forEach((m) => reg.registerColourBy({
    key: m.key, label: m.label, family: "size",
    // Cell size is never a row on the viewer: the viewer has its own "size" (each drawn face, or each FEA element, in
    // mm). It stays a choice in Compare, which colours from the payload alone.
    available: (surf) => m.key !== "size" && hasMeasure(surf, m.key),
    apply(api) {
      viewers.add(api);
      // a range Opus set with show(): the viewer's colourBy hands it as api.range
      const r = Array.isArray(api.range) && api.range.length === 2 ? api.range : null;
      applyMeasure(api, m.key, { range: r });
      bandsMenuOn(api, true);
    },
    clear(api) { clearMeasure(api); bandsMenuOn(api, false); },
  }));

  if (reg.onViewer) reg.onViewer((api) => {
    viewers.add(api);
    const own = {};
    try {
      if (api.menuHost) {
        own.bands = mountMenu(api.menuHost, {
          label: "Bands", cls: "ws-menu--bands", value: bands(),
          items: [{ value: 0, label: "Continuous", short: "Smooth" }].concat(BAND_CHOICES.map((n) => ({ value: n, label: `${n} bands`, short: String(n) }))),
          onPick: (v) => setBands(v),
        });
        own.bands.el.hidden = !activeOn(api);
      }
    } catch (e) { console.warn("bands menu", e); }
    try { own.surface = mountSurfaceMenu(api); } catch (e) { console.warn("surface menu", e); }
    try { own.regions = mountRegions(api); } catch (e) { console.warn("regions", e); }
    try { showOrbitHint(api); } catch (e) { console.warn("orbit hint", e); }
    menus.set(api, own);
  });

  // "Set the range to 0.1-0.5": Opus's show() carries colour_by and range. The viewer's colourBy applies the row with
  // api.range; a row already shown takes the new range here too (the same range twice changes nothing).
  if (reg.onPush) reg.onPush("view", (msg) => {
    const show = (msg && msg.show) || {};
    const k = show.colour_by, r = show.range;
    if (!MINE.has(k) || !Array.isArray(r) || r.length !== 2) return;
    viewers.forEach((api) => { const h = activeOn(api); if (h && h.key === k) h.setRange(r); });
  });

  return { viewers, menus };
}
