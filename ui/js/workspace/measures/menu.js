// Responsibility: One small drop-down for the viewer's top line ("Surface ▾", "Bands ▾", "Regions ▾"): a button
// that opens a short list, closes on a pick, a click outside or Esc.
// Boundaries: draws into the host it is given; what a pick does is the caller's.

let _openMenu = null;
function closeOpen() { if (_openMenu) _openMenu(); }
document.addEventListener("pointerdown", (e) => {
  if (_openMenu && !(e.target.closest && e.target.closest(".ws-menu"))) closeOpen();
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeOpen(); });

/**
 * mountMenu(host, { label, items: [{ value, label }], value, onPick(value), body(el) })
 * `items` makes a single-choice list; `body(el)` instead fills the panel with the caller's own content.
 */
export function mountMenu(host, opts) {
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
