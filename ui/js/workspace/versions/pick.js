// Responsibility: The Versions window's one small drop-down ("Changes from v1.1 ▾"): a quiet button that opens a short
//                 list, the chosen item marked with a dot; it closes on a pick, a click outside or Esc, and the arrow
//                 keys move through the list. Drawn as the app's own list, never the browser's native select.
// Boundaries: pickHtml is pure markup (detailHtml puts it in the page); wirePick adds the behaviour. What a pick does
//             is the caller's (onPick).
import { esc } from "../studies/words.js";

const CHEVRON = `<svg viewBox="0 0 10 6" aria-hidden="true"><path d="M1 1l4 4 4-4" fill="none" stroke="currentColor"`
  + ` stroke-width="1.3"/></svg>`;

/** The drop-down's markup: items [{value, label}], the chosen value, the name a screen reader hears. */
export function pickHtml(cls, label, items, value) {
  const cur = items.find((it) => String(it.value) === String(value)) || items[0];
  if (!cur) return "";
  return `<div class="ws-vpick ${esc(cls)}" data-value="${esc(cur.value)}">`
    + `<button type="button" class="ws-vpick-b" aria-haspopup="listbox" aria-expanded="false" aria-label="${esc(label)}">`
    + `<span class="ws-vpick-l">${esc(cur.label)}</span>${CHEVRON}</button>`
    + `<div class="ws-vpick-p" role="listbox" aria-label="${esc(label)}" hidden>`
    + items.map((it) => `<button type="button" role="option" class="ws-vpick-i" data-v="${esc(it.value)}"`
      + ` aria-selected="${String(it.value) === String(cur.value)}">${esc(it.label)}</button>`).join("")
    + `</div></div>`;
}

let openOne = null;   // the one open drop-down's close()
document.addEventListener("pointerdown", (e) => {
  if (openOne && !(e.target.closest && e.target.closest(".ws-vpick"))) openOne();
}, true);

/** Behaviour for a pickHtml root: onPick(value) after the user picks a different item. Returns { value() }. */
export function wirePick(root, onPick) {
  if (!root) return null;
  const btn = root.querySelector(".ws-vpick-b"), list = root.querySelector(".ws-vpick-p");
  const items = () => [...list.querySelectorAll(".ws-vpick-i")];
  function close(focusBtn) {
    if (list.hidden) return;
    list.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    root.classList.remove("open");
    if (openOne === close) openOne = null;
    if (focusBtn) btn.focus({ preventScroll: true });
  }
  function open() {
    if (openOne) openOne();
    list.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    root.classList.add("open");
    openOne = close;
    const on = items().find((b) => b.getAttribute("aria-selected") === "true") || items()[0];
    if (on) on.focus({ preventScroll: true });
  }
  function choose(b) {
    const v = b.dataset.v;
    const changed = v !== root.dataset.value;
    root.dataset.value = v;
    root.querySelector(".ws-vpick-l").textContent = b.textContent;
    for (const x of items()) x.setAttribute("aria-selected", String(x === b));
    close(true);
    if (changed && onPick) onPick(v);
  }
  btn.addEventListener("click", () => (list.hidden ? open() : close()));
  list.addEventListener("click", (e) => { const b = e.target.closest(".ws-vpick-i"); if (b) choose(b); });
  root.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !list.hidden) { e.preventDefault(); e.stopPropagation(); close(true); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    if (list.hidden) { open(); return; }
    const all = items(), i = all.indexOf(document.activeElement);
    const next = all[(i + (e.key === "ArrowDown" ? 1 : all.length - 1)) % all.length];
    if (next) next.focus({ preventScroll: true });
  });
  return { value: () => root.dataset.value, close };
}
