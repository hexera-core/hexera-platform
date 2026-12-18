// Responsibility: THE OPEN GAP of a scene the chat lies over (Areen, 18 Dec: the see-through chat). Once a part is shown
//                 in the workspace, the canvas runs under the chat, which is a veil over it; the part is framed in the
//                 room beside the chat, not behind it. The camera's window centre is moved over by half the chat's
//                 width, and the fit is made for the open gap's shape - as the mesh viewer does (viewer.js seenInset).
// Boundaries: it moves the camera's window centre only and tells the caller the gap's aspect; picking and the screen
//             positions go through vtk's own projection, which includes that centre. With no chat over the canvas
//             (the chat folded, its own column, a narrow window) the centre is the canvas's own.

/** How far, in CSS pixels, the chat (#stage) lies over the left of `host`; 0 when it does not. */
export function chatInset(host) {
  const c = host && host.getBoundingClientRect();
  if (!(c && c.width > 0 && c.height > 0)) return 0;
  const st = document.getElementById("stage");
  if (!st || st.hidden) return 0;
  const b = st.getBoundingClientRect(), cs = getComputedStyle(st);
  if (!(b.width > 0 && b.height > 0) || cs.display === "none" || cs.visibility === "hidden") return 0;
  if (!(b.bottom > c.top + 1 && b.top < c.bottom - 1 && b.left <= c.left + 1 && b.right > c.left)) return 0;
  const il = Math.min(b.right, c.right) - c.left;
  return c.width - il < 120 ? 0 : il;   // (no room beside it worth framing in: the canvas's own middle)
}

/** Keep `cam` centred on the open gap of `host`, now and as the chat moves (its width, its fold, the window).
 *  Returns { aspect() - the gap's width / height for a fit, which also sets the centre; stop() }. */
export function keepGap(host, cam, apiRW, render) {
  const W = () => host.clientWidth || 1;
  const centre = () => {
    const il = chatInset(host), want = -il / W();
    const now = cam.getWindowCenter();
    if (Math.abs(now[0] - want) > 1e-4 || now[1] !== 0) cam.setWindowCenter(want, 0);
    return il;
  };
  const aspect = () => {
    const il = centre(), w = W(), s = apiRW && apiRW.getSize && apiRW.getSize();
    return s && s[0] > 0 && s[1] > 0 ? (s[0] * (w - il)) / w / s[1] : 1;
  };
  let raf = 0;
  const app = document.getElementById("app");
  const again = () => {
    if (!host.isConnected) { stop(); return; }
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      const was = cam.getWindowCenter()[0];
      centre();
      if (cam.getWindowCenter()[0] !== was) render();
    });
  };
  const mo = app && typeof MutationObserver === "function" ? new MutationObserver(again) : null;
  if (mo) mo.observe(app, { attributes: true, attributeFilter: ["class", "style"] });
  window.addEventListener("resize", again);
  function stop() { if (mo) mo.disconnect(); window.removeEventListener("resize", again); }
  return { aspect, stop };
}
