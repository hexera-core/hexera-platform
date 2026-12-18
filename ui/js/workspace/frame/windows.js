// Responsibility: The work area's window icons (F1). A press shows that window; Shift-press stacks a second one under
//                 the first; the choice is kept per part (localStorage hexera.windows.<session>).
// Boundaries: the icon row and the window choice only. It draws no window: it says which are shown (onChange) and the
//             frame fills them. Only windows that can open have an icon: the Viewer and Builds (B1's own) and every
//             registered window with an icon, in the spec's order (Pipeline, Viewer, Compare, Plot, Builds, Versions,
//             then any other by its `order`). A window that has not landed has no icon, so no icon is dead.

/* Hexera's own line icons, 16 px on a 24 grid, for B1's two windows. */
const PATH = {
  viewer: '<path d="M12 3.5 19.5 7.7v8.6L12 20.5l-7.5-4.2V7.7Z"/><path d="M4.5 7.7 12 12l7.5-4.3M12 12v8.5"/>',
  builds: '<path d="M8 6.5h12M8 12h12M8 17.5h12"/><circle cx="4.5" cy="6.5" r=".9"/><circle cx="4.5" cy="12" r=".9"/><circle cx="4.5" cy="17.5" r=".9"/>',
};
export const svgIcon = (inner) => `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6"`
  + ` stroke-linecap="round" stroke-linejoin="round">${inner}</svg>`;
export const OWN = [
  { id: "viewer", label: "Viewer", icon: svgIcon(PATH.viewer) },
  { id: "builds", label: "Builds", icon: svgIcon(PATH.builds) },
];
const RANK = ["pipeline", "viewer", "compare", "plot", "builds", "versions"];
const rank = (w) => { const i = RANK.indexOf(w.id); return i >= 0 ? i * 10 : 100 + (Number(w.order) || 0); };

/** The icons, in order: B1's own two and every registered window that has an icon. */
export function iconWindows(registered) {
  const seen = new Set(OWN.map((w) => w.id));
  const extra = (registered || []).filter((w) => w.icon && !seen.has(w.id));
  return OWN.concat(extra).sort((a, b) => rank(a) - rank(b));
}

const KEY = (sid) => `hexera.windows.${sid || "page"}`;
const DEFAULT = () => ({ show: ["viewer"], builds: false });

/** The kept choice for part `sid`: {show: [one or two window ids], builds: bool (the list open in the facts panel)}. */
export function loadWindows(sid) {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(sid)) || "null");
    if (v && Array.isArray(v.show) && v.show.length) {
      const show = v.show.filter((k) => typeof k === "string" && k !== "builds").slice(0, 2);
      return { show: show.length ? show : ["viewer"], builds: !!v.builds };
    }
  } catch { /* nothing kept: the default */ }
  return DEFAULT();
}

export function saveWindows(sid, st) {
  try { localStorage.setItem(KEY(sid), JSON.stringify({ show: st.show, builds: !!st.builds })); } catch { /* not kept */ }
}

/** The next choice after a press on `key` (Shift: `stack`). Builds is the list on the right edge: its own switch,
 *  never one of the two stacked windows. A stacked press on a shown window takes it away (one always stays). */
export function nextWindows(st, key, stack = false) {
  if (key === "builds") return { ...st, builds: !st.builds };
  const show = st.show.slice();
  if (!stack) return { ...st, show: [key] };
  const at = show.indexOf(key);
  if (at >= 0) { if (show.length > 1) show.splice(at, 1); return { ...st, show }; }
  return { ...st, show: [show[0], key] };
}

/** Draw the icon row into `host` for part `sid`. `windows()` lists the icons now (it changes as packages register);
 *  `onChange(state)` hears every change, and once at mount. Returns {state(), set(state), press(key, stack), redraw()}. */
export function mountWindows(host, { sid, windows, onChange } = {}) {
  let st = loadWindows(sid);
  host.setAttribute("role", "toolbar");
  host.setAttribute("aria-label", "Windows");
  const draw = () => {
    const list = windows();
    const ids = new Set(list.map((w) => w.id));
    // a kept window that is not on the page (its package has not landed) falls back to the Viewer
    const show = st.show.filter((k) => ids.has(k));
    if (!show.length) show.push("viewer");
    if (show.join() !== st.show.join()) st = { ...st, show };
    host.innerHTML = list.map((w) =>
      `<button type="button" class="ws-win" data-w="${w.id}" aria-pressed="false" aria-label="${w.label}" title="${w.label}`
      + `${w.id === "builds" ? "" : " · Shift-click to stack"}">${w.icon}</button>`).join("");
    host.querySelectorAll(".ws-win").forEach((b) => b.addEventListener("click", (e) => press(b.dataset.w, e.shiftKey)));
  };
  const apply = (fire = true) => {
    host.querySelectorAll(".ws-win").forEach((b) => {
      const k = b.dataset.w, on = k === "builds" ? st.builds : st.show.includes(k);
      b.setAttribute("aria-pressed", String(on));
      b.classList.toggle("is-second", st.show.length > 1 && st.show[1] === k);
    });
    if (fire && onChange) onChange(st);
  };
  const press = (key, stack = false) => { st = nextWindows(st, key, stack); saveWindows(sid, st); apply(); };
  draw();
  apply();
  return {
    state: () => ({ ...st, show: st.show.slice() }),
    set(next, { keep = true } = {}) { st = { ...st, ...next }; if (keep) saveWindows(sid, st); apply(); },
    press,
    redraw() { draw(); apply(false); },
  };
}
