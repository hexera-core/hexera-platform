// Responsibility: The orbit hint at the foot of the viewer, once per session: "Drag to orbit · scroll to zoom ·
// Shift-drag to pan". It fades on the first press or after a few seconds.
// Boundaries: one small line in the viewer's box. When the viewer already shows its own mouse hint, nothing is added.

export const HINT = "Drag to orbit · scroll to zoom · Shift-drag to pan";
const SEEN = "ws.orbitHint.seen";

export function showOrbitHint(api, { ms = 6000 } = {}) {
  try { if (sessionStorage.getItem(SEEN)) return null; } catch (e) { /* storage off: show it */ }
  const box = (api.job && document.getElementById("viewer-" + api.job))
    || (api.keyHost && api.keyHost.parentElement) || null;
  if (!box) return null;
  const own = box.querySelector(".v-hint");
  if (own && own.offsetParent !== null && getComputedStyle(own).visibility !== "hidden") return null;
  try { sessionStorage.setItem(SEEN, "1"); } catch (e) { /* fine */ }
  const el = document.createElement("div");
  el.className = "ws-orbit-hint";
  el.setAttribute("role", "note");
  el.textContent = HINT;
  box.appendChild(el);
  requestAnimationFrame(() => el.classList.add("in"));
  let t = 0;
  const go = () => {
    clearTimeout(t); box.removeEventListener("pointerdown", go, true); box.removeEventListener("wheel", go, true);
    el.classList.remove("in"); el.classList.add("out");
    setTimeout(() => el.remove(), 220);
  };
  box.addEventListener("pointerdown", go, true);
  box.addEventListener("wheel", go, { capture: true, passive: true });
  t = setTimeout(go, ms);
  return el;
}
