// Responsibility: Colour one viewer's mesh by one size-type measure: take the values, keep the range and the bands,
// paint the faces, and keep the key beside it in step (drag the key: mesh and key change together).
// Boundaries: works only through viewerApi (values, setFaceColours, keyHost, render). The built-in shape measures,
// their ramp, histogram and the Element shape card are never touched.

import { colourValues, valueRange, tally, BAND_CHOICES } from "./ramp.js";
import { describe, scaled } from "./defs.js";
import { mountKey } from "./key.js";

/* THE BANDS CHOICE is one for the page: 0 = continuous, else 5, 10 or 20. Every size key follows it. */
let _bands = 0;
const _bandsListeners = new Set();
export function bands() { return _bands; }
export function setBands(n) {
  const v = BAND_CHOICES.includes(Number(n)) ? Number(n) : 0;
  _bands = v;
  _bandsListeners.forEach((fn) => { try { fn(v); } catch (e) { console.warn("bands listener", e); } });
}
export function onBands(fn) { _bandsListeners.add(fn); return () => _bandsListeners.delete(fn); }

/** The word for what one coloured face is, plural ("faces", "elements"). */
export function nounOf(surf) {
  const n = (surf && surf.quality_fields && surf.quality_fields.noun) || "face";
  return /s$/.test(n) ? n : n + "s";
}

const _live = new WeakMap();     // viewerApi -> the measure shown on it now

/** The measure shown on this viewer now ({ key, range(), setRange() }), or null. */
export function activeOn(api) { return _live.get(api) || null; }

/**
 * Show measure `key` on the viewer. Returns a handle with setRange / reset / clear. A build without values for it
 * shows nothing and returns null (the row is not offered then anyway).
 */
export function applyMeasure(api, key, { range = null } = {}) {
  clearMeasure(api);
  const raw = api.values ? api.values(key) : null;
  if (!raw || !raw.length) return null;
  const d = describe(api.surf, key);
  const values = scaled(raw, d.scale);
  const full = valueRange(values) || [0, 1];
  const counts = tally(values, d.limit, d.low);
  let cur = range && range.length === 2 && range[1] > range[0] ? [range[0], range[1]] : full.slice();

  const key_ = mountKey(api.keyHost, {
    label: d.label, unit: d.unit, integer: !!d.integer,
    onRange: (r) => { cur = r; paint(); },
    onReset: () => { cur = full.slice(); paint(); },
  });
  function paint() {
    api.setFaceColours(colourValues(values, { lo: cur[0], hi: cur[1], bands: _bands, limit: d.limit, low: d.low }));
    key_.update({ lo: cur[0], hi: cur[1], bands: _bands, limit: d.limit, low: d.low,
                  past: counts.past, none: counts.none, noun: nounOf(api.surf) });
    if (api.render) api.render();
  }
  const offBands = onBands(paint);
  paint();
  const handle = {
    key, label: d.label, full, key_: key_,
    range: () => cur.slice(),
    setRange(r) { if (r && r.length === 2 && Number.isFinite(r[0]) && Number.isFinite(r[1]) && r[1] > r[0]) { cur = [r[0], r[1]]; paint(); } },
    reset() { cur = full.slice(); paint(); },
    clear() {
      offBands(); key_.destroy();
      try { api.setFaceColours(null); } catch (e) { console.warn("setFaceColours(null)", e); }
      if (api.render) api.render();
      if (_live.get(api) === handle) _live.delete(api);
    },
  };
  _live.set(api, handle);
  return handle;
}

export function clearMeasure(api) {
  const h = _live.get(api);
  if (h) h.clear();
}
