// Responsibility: The size ramp's colour key: the bar, its two ends you drag to set the range (double-click resets),
// the limit tick, and the plain lines under it (faces past the limit, faces with no value).
// Boundaries: draws into the host it is given and reports range changes through onRange. It colours no mesh and
// knows no viewer: the viewer measures and the compare grid both use it. The built-in shape key is never drawn here.

import { SIZE_STOPS, PAST, bandColours, fmtValue, fmtCount } from "./ramp.js";

const rgb = (c) => `rgb(${c[0]},${c[1]},${c[2]})`;
/** The width of an element's text (not of its box: an end label may span the whole bar). */
function textWidth(el) {
  if (!el || !el.textContent) return 0;
  const r = document.createRange();
  r.selectNodeContents(el);
  return r.getBoundingClientRect().width;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

/** The bar's CSS background: the ramp, or n hard bands. `dir`: "to top" for an upright key, "to right" for a flat one. */
export function barBackground(bands, dir = "to top") {
  if (bands && bands > 1) {
    const cols = bandColours(bands), w = 100 / bands;
    return `linear-gradient(${dir},${cols.map((c, i) => `${rgb(c)} ${(i * w).toFixed(3)}% ${((i + 1) * w).toFixed(3)}%`).join(",")})`;
  }
  return `linear-gradient(${dir},${SIZE_STOPS.map(([f, c]) => `${rgb(c)} ${f * 100}%`).join(",")})`;
}

/**
 * Mount a key in `host`.
 * opts: { label, unit, integer, horizontal, fixed, background(bands, dir), display(v), cls, onRange([lo, hi], done), onReset() }
 *   fixed: no ends to drag (the shape ramp in the compare grid is anchored on its limit). background: the bar's CSS
 *   background instead of the size ramp.
 * state (update): { lo, hi, bands, limit, low, past, none, noun }
 */
export function mountKey(host, opts = {}) {
  const horizontal = !!opts.horizontal;
  const el = document.createElement("div");
  // the viewer's keyHost is the built-in key's box (.v-legend.v-key, worn only while it holds a key, so it may not
  // wear it yet when this mounts; .ws-key / data-ws="key" says it is that box): then only the inside is drawn here
  const bare = !!(host.classList && (host.classList.contains("v-legend") || host.classList.contains("ws-key")
    || (host.dataset && host.dataset.ws === "key")));
  el.className = "ws-mkey" + (horizontal ? " ws-mkey--h" : "") + (opts.fixed ? " ws-mkey--fixed" : "")
    + (bare ? " ws-mkey--bare" : "") + (opts.cls ? " " + opts.cls : "");
  el.setAttribute("role", "group");
  el.innerHTML = `
    <div class="ws-mkey-h"><b class="ws-mkey-name"></b><span class="ws-mkey-unit"></span></div>
    <div class="ws-mkey-scale">
      <div class="ws-mkey-ticks"><span class="t-hi"></span><span class="t-lim" hidden></span><span class="t-lo"></span></div>
      <div class="ws-mkey-bar" title="Drag an end to set the range · double-click to reset">
        <i class="ws-mkey-lim" hidden></i>
        <button type="button" class="ws-mkey-end e-hi"></button>
        <button type="button" class="ws-mkey-end e-lo"></button>
      </div>
    </div>
    <p class="ws-mkey-past" hidden></p>
    <p class="ws-mkey-none" hidden></p>`;
  host.appendChild(el);
  const bar = el.querySelector(".ws-mkey-bar");
  const q = (s) => el.querySelector(s);
  let st = { lo: 0, hi: 1, bands: 0, limit: null, low: false, past: 0, none: 0, noun: "faces" };

  function setText() {
    const u = opts.unit || "";
    q(".ws-mkey-name").textContent = opts.label || "";
    q(".ws-mkey-name").title = opts.label || "";
    q(".ws-mkey-unit").textContent = u;
    el.setAttribute("aria-label", `Colour key: ${opts.label || ""}`);
    const D = opts.display || ((v) => v);   // the compare grid's lower-is-worse shape measures read back from best
    // hiText: the compare grid's shape key names the top end only when a build reaches it (never a made-up value)
    q(".t-hi").textContent = st.hiText !== undefined && st.hiText !== null ? st.hiText : fmtValue(D(st.hi), "", opts.integer);
    q(".t-lo").textContent = fmtValue(D(st.lo), "", opts.integer);
    if (!opts.fixed) q(".e-hi").setAttribute("aria-label", `Top of the range, ${fmtValue(st.hi, u, opts.integer)}. Arrow keys move it.`);
    if (!opts.fixed) q(".e-lo").setAttribute("aria-label", `Bottom of the range, ${fmtValue(st.lo, u, opts.integer)}. Arrow keys move it.`);
    const dir = horizontal ? "to right" : "to top";
    bar.style.background = opts.background ? opts.background(st.bands, dir) : barBackground(st.bands, dir);
    // the limit: a tick on the bar where it falls inside the range, and its value beside it
    const lim = q(".ws-mkey-lim"), tl = q(".t-lim");
    const span = st.hi - st.lo;
    const inside = Number.isFinite(st.limit) && span > 0 && st.limit >= st.lo && st.limit <= st.hi;
    lim.hidden = !inside; tl.hidden = !Number.isFinite(st.limit);
    if (Number.isFinite(st.limit)) {
      tl.textContent = `limit ${fmtValue(D(st.limit), u, opts.integer)}`;   // with its unit: "limit 70°", "limit 0.05 mm"
      const f = inside ? (st.limit - st.lo) / span : (st.limit > st.hi ? 1 : 0);
      const at = `${(f * 100).toFixed(2)}%`;
      // the tick sits exactly on the value; its words keep clear of the two end values
      if (horizontal) {
        lim.style.left = at; tl.style.bottom = "";
        const wl = textWidth(tl), wlo = textWidth(q(".t-lo")), whi = textWidth(q(".t-hi"));
        tl.style.left = wl ? `clamp(${wlo + wl / 2 + 8}px, ${at}, calc(100% - ${whi + wl / 2 + 8}px))` : at;
      } else {
        lim.style.bottom = at; tl.style.left = "";
        tl.style.bottom = `clamp(22px, ${at}, calc(100% - 22px))`;
      }
      tl.classList.toggle("off", !inside);
    }
    const past = q(".ws-mkey-past");
    past.hidden = !(st.past > 0);
    if (st.past > 0) {
      past.innerHTML = `<i style="background:${rgb(PAST)}"></i>${esc(fmtCount(st.past))} ${esc(st.noun)} past the limit`;
    }
    const none = q(".ws-mkey-none");
    none.hidden = !(st.none > 0);
    if (st.none > 0) none.textContent = `${fmtCount(st.none)} ${st.noun} have no value`;
  }

  // DRAG AN END. The bar stands for the range shown; moving an end by the bar's length moves that end by the whole
  // span it had when the drag began. Mesh and key change together, once a frame.
  let raf = 0, pending = null;
  const flush = () => { raf = 0; if (pending && opts.onRange) opts.onRange(pending, false); };
  function push(lo, hi, done) {
    st.lo = lo; st.hi = hi; setText();
    pending = [lo, hi];
    if (done) { if (raf) cancelAnimationFrame(raf); raf = 0; if (opts.onRange) opts.onRange([lo, hi], true); }
    else if (!raf) raf = requestAnimationFrame(flush);
  }
  function clampPair(lo, hi, which, span0) {
    const gap = Math.max(Math.abs(span0) * 0.01, 1e-12);
    if (which === "hi" && hi < lo + gap) hi = lo + gap;
    if (which === "lo" && lo > hi - gap) lo = hi - gap;
    return [lo, hi];
  }
  function bindEnd(btn, which) {
    btn.addEventListener("pointerdown", (e) => {
      e.preventDefault(); e.stopPropagation();
      btn.setPointerCapture(e.pointerId);
      const r = bar.getBoundingClientRect();
      const len = horizontal ? r.width : r.height;
      const start = { lo: st.lo, hi: st.hi, x: e.clientX, y: e.clientY };
      const span0 = start.hi - start.lo || 1;
      el.classList.add("dragging");
      const move = (ev) => {
        const d = horizontal ? ev.clientX - start.x : start.y - ev.clientY;   // up / right = larger
        const dv = (d / Math.max(len, 1)) * span0;
        let lo = start.lo, hi = start.hi;
        if (which === "hi") hi = start.hi + dv; else lo = start.lo + dv;
        [lo, hi] = clampPair(lo, hi, which, span0);
        push(lo, hi, false);
      };
      const up = () => {
        btn.removeEventListener("pointermove", move); btn.removeEventListener("pointerup", up);
        btn.removeEventListener("pointercancel", up);
        el.classList.remove("dragging");
        push(st.lo, st.hi, true);
      };
      btn.addEventListener("pointermove", move);
      btn.addEventListener("pointerup", up);
      btn.addEventListener("pointercancel", up);
    });
    btn.addEventListener("keydown", (e) => {
      const span0 = st.hi - st.lo || 1, step = span0 * (e.shiftKey ? 0.1 : 0.02);
      const k = e.key;
      let dv = 0;
      if (k === "ArrowUp" || k === "ArrowRight") dv = step;
      else if (k === "ArrowDown" || k === "ArrowLeft") dv = -step;
      else if (k === "Home") { e.preventDefault(); if (opts.onReset) opts.onReset(); return; }
      else return;
      e.preventDefault();
      let lo = st.lo, hi = st.hi;
      if (which === "hi") hi += dv; else lo += dv;
      [lo, hi] = clampPair(lo, hi, which, span0);
      push(lo, hi, true);
    });
  }
  if (opts.fixed) {
    q(".e-hi").remove(); q(".e-lo").remove(); bar.removeAttribute("title");
  } else {
    bindEnd(q(".e-hi"), "hi");
    bindEnd(q(".e-lo"), "lo");
    bar.addEventListener("dblclick", (e) => { e.preventDefault(); e.stopPropagation(); if (opts.onReset) opts.onReset(); });
  }
  // a press on the key is a press on a control, never an orbit of the part behind it
  ["pointerdown", "wheel", "dblclick"].forEach((t) => el.addEventListener(t, (e) => e.stopPropagation()));

  setText();
  return {
    el,
    update(next) { st = { ...st, ...next }; setText(); },
    state: () => ({ ...st }),
    setLabel(label, unit, integer) { opts.label = label; opts.unit = unit; opts.integer = integer; setText(); },
    destroy() { if (raf) cancelAnimationFrame(raf); el.remove(); },
  };
}
