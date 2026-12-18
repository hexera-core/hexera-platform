// Responsibility: One small drop-down for the viewer's top line ("Surface ▾", "Bands ▾", "Regions ▾"): a button
// that opens a short list, closes on a pick, a click outside or Esc.
// Boundaries: draws into the host it is given; what a pick does is the caller's.

let _openMenu = null;
function closeOpen() { if (_openMenu) _openMenu(); }
document.addEventListener("pointerdown", (e) => {
  if (_openMenu && !(e.target.closest && e.target.closest(".ws-menu"))) closeOpen();
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeOpen(); });

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

/** True when `host` sits inside one of the viewer's own option panels (Parts, View...): menus there are drawn as the
 *  panel's own rows, not as drop-downs (a drop-down in a scrolling panel is clipped and looks foreign). */
export const inPanel = (host) => !!(host && host.closest && host.closest(".v-ov"));

/* The same menu as panel rows: `items` as a labelled segmented choice (the panel's .vo-opt + .vo-seg), `body` as a
   section under a .vo-h heading, always open. Same returned shape as the drop-down. */
function mountInline(host, opts) {
  const wrap = document.createElement("div");
  wrap.className = "ws-menu ws-menu--inline" + (opts.cls ? " " + opts.cls : "");
  host.appendChild(wrap);
  let value = opts.value;
  const draw = () => {
    if (opts.items) {
      wrap.innerHTML = `<div class="vo-opt"><span class="vo-k ws-menu-l">${esc(opts.label)}</span>`
        + `<div class="vo-seg" role="group" aria-label="${esc(opts.label)}" data-seg="ws-${esc(opts.label.toLowerCase())}">`
        + opts.items.map((it) => `<button type="button" class="ws-menu-i" data-v="${esc(it.value)}" role="menuitemradio"`
          + ` aria-checked="${String(String(it.value) === String(value))}" aria-pressed="${String(String(it.value) === String(value))}"`
          + ` title="${esc(it.label)}">${esc(it.short || it.label)}</button>`).join("") + `</div></div>`;
      wrap.querySelectorAll(".ws-menu-i").forEach((b, i) => {
        b.onclick = () => { value = opts.items[i].value; draw(); if (opts.onPick) opts.onPick(value); };
      });
    } else if (!wrap.firstChild) {
      wrap.innerHTML = `<div class="vo-h"><span class="ws-menu-l">${esc(opts.label)}</span></div><div class="ws-menu-p"></div>`;
    }
    if (opts.body) opts.body(wrap.querySelector(".ws-menu-p"));
  };
  ["pointerdown", "wheel", "dblclick"].forEach((t) => wrap.addEventListener(t, (e) => e.stopPropagation()));
  draw();
  // a section reads the viewer when drawn: draw it again when the panel opens, and after a click on the panel's own
  // rows (the Parts eyes hide patches too)
  const panel = host.closest(".v-ov");
  let mo = null, onClick = null;
  if (panel && opts.body) {
    mo = new MutationObserver(() => { if (!panel.hidden) draw(); });
    mo.observe(panel, { attributes: true, attributeFilter: ["hidden"] });
    onClick = (e) => { if (!wrap.contains(e.target)) requestAnimationFrame(draw); };
    panel.addEventListener("click", onClick);
  }
  return {
    el: wrap,
    set(v) { value = v; if (opts.items) draw(); },
    value: () => value,
    open() {}, close() {},
    refresh: draw,
    destroy() { if (mo) mo.disconnect(); if (onClick) panel.removeEventListener("click", onClick); wrap.remove(); },
  };
}

/**
 * mountMenu(host, { label, items: [{ value, label, short? }], value, onPick(value), body(el) })
 * `items` makes a single-choice list; `body(el)` instead fills the panel with the caller's own content. Inside a viewer
 * option panel the same menu is drawn as the panel's own rows (see mountInline).
 */
export function mountMenu(host, opts) {
  if (inPanel(host)) return mountInline(host, opts);
  const wrap = document.createElement("div");
  wrap.className = "ws-menu";
  if (opts.cls) wrap.classList.add(opts.cls);
  wrap.innerHTML = `<button type="button" class="ws-menu-b" aria-haspopup="true" aria-expanded="false">
      <span class="ws-menu-l"></span><svg viewBox="0 0 10 6" aria-hidden="true"><path d="M1 1l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>
    </button><div class="ws-menu-p" hidden></div>`;
  host.appendChild(wrap);
  const btn = wrap.querySelector(".ws-menu-b"), panel = wrap.querySelector(".ws-menu-p");
  let value = opts.value;
  wrap.querySelector(".ws-menu-l").textContent = opts.label;
  ["pointerdown", "wheel", "dblclick"].forEach((t) => wrap.addEventListener(t, (e) => e.stopPropagation()));

  function fillItems() {
    panel.setAttribute("role", "menu");
    panel.innerHTML = "";
    opts.items.forEach((it) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "ws-menu-i"; b.setAttribute("role", "menuitemradio");
      b.dataset.v = String(it.value);
      b.setAttribute("aria-checked", String(String(it.value) === String(value)));
      b.textContent = it.label;
      b.onclick = () => { value = it.value; close(); fillItems(); if (opts.onPick) opts.onPick(it.value); };
      panel.appendChild(b);
    });
  }
  function close() {
    panel.hidden = true; btn.setAttribute("aria-expanded", "false"); wrap.classList.remove("open");
    if (_openMenu === close) _openMenu = null;
  }
  function open() {
    closeOpen();
    if (opts.items) fillItems(); else if (opts.body) opts.body(panel);
    panel.hidden = false; btn.setAttribute("aria-expanded", "true"); wrap.classList.add("open");
    _openMenu = close;
    const first = panel.querySelector("button");
    if (first) first.focus({ preventScroll: true });
  }
  btn.onclick = () => (panel.hidden ? open() : close());
  return {
    el: wrap,
    set(v) { value = v; if (!panel.hidden && opts.items) fillItems(); },
    value: () => value,
    open, close,
    refresh() { if (!panel.hidden) { if (opts.items) fillItems(); else if (opts.body) opts.body(panel); } },
    destroy() { close(); wrap.remove(); },
  };
}
