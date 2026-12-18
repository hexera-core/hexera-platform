// Responsibility: The chat's width, set by hand (Areen, 18 Dec: "like Claude's desktop app"): a thin line on the chat's
//                 right edge, highlighted on hover, dragged to make the chat wider or narrower (320 px to 55% of the
//                 window), double-clicked to go back to the default, and the width kept in this browser. The 3D view and
//                 the panels follow while dragging; the views are told of the new size at most once a frame.
// Boundaries: one element on #app (.ws-chat-edge), one class and one variable on #app (ws-chat-sized, --ws-chat-w;
//             workspace.css turns them into the grid's chat column, mesh view and CAD stage alike). Wide windows only;
//             with the chat folded the line is not there. It reads nothing else and changes nothing else.

const KEY = "hexera.chat.width";
export const CHAT_MIN = 320, CHAT_MAX_SHARE = 0.55;

const $ = (id) => document.getElementById(id);

/** The width a wanted one is held to, for a window `total` px wide. */
export function clampWidth(want, total) {
  const max = Math.max(CHAT_MIN, Math.round(total * CHAT_MAX_SHARE));
  return Math.round(Math.min(Math.max(want, CHAT_MIN), max));
}

function stored() {
  try { const v = Number(localStorage.getItem(KEY)); return v > 0 ? v : null; } catch { return null; }
}
function keep(w) { try { if (w == null) localStorage.removeItem(KEY); else localStorage.setItem(KEY, String(w)); } catch { /* not kept */ } }

/* the views fit their render windows on a window resize: told at most once a frame while the line moves */
let told = 0;
function tellViews() {
  if (told) return;
  told = requestAnimationFrame(() => { told = 0; window.dispatchEvent(new Event("resize")); });
}

let want = null;      // the width asked for (px), or null for the default
function apply() {
  const app = $("app");
  if (!app) return;
  // (a class or a style written only when it differs: this module listens to #app's class and would hear itself)
  if (want == null) {
    if (app.classList.contains("ws-chat-sized")) app.classList.remove("ws-chat-sized");
    if (app.style.getPropertyValue("--ws-chat-w")) app.style.removeProperty("--ws-chat-w");
  } else {
    const w = clampWidth(want, app.clientWidth || window.innerWidth) + "px";
    if (app.style.getPropertyValue("--ws-chat-w") !== w) app.style.setProperty("--ws-chat-w", w);
    if (!app.classList.contains("ws-chat-sized")) app.classList.add("ws-chat-sized");
  }
  place();
}

/* the line sits on the chat's right edge, wherever the grid put it */
let edge = null;
function place() {
  const app = $("app"), stage = $("stage");
  if (!edge || !app || !stage) return;
  const on = app.classList.contains("wb") && app.classList.contains("ws-app") && !app.classList.contains("wb-collapsed")
    && window.innerWidth > 900;
  edge.hidden = !on;
  if (!on) return;
  const r = stage.getBoundingClientRect();
  edge.style.left = Math.round(r.right - 4) + "px";
}

function mount() {
  const app = $("app");
  if (!app || edge) return;
  edge = document.createElement("div");
  edge.className = "ws-chat-edge";
  edge.setAttribute("role", "separator");
  edge.setAttribute("aria-orientation", "vertical");
  edge.setAttribute("aria-label", "Drag to resize the chat");
  edge.title = "Drag to resize the chat · double-click for the default";
  edge.tabIndex = 0;
  edge.hidden = true;
  app.appendChild(edge);

  let drag = null;
  edge.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    drag = { x: e.clientX, w: $("stage").getBoundingClientRect().width };
    edge.setPointerCapture(e.pointerId);
    app.classList.add("ws-chat-dragging");
  });
  edge.addEventListener("pointermove", (e) => {
    if (!drag) return;
    want = clampWidth(drag.w + e.clientX - drag.x, app.clientWidth);
    apply();
    tellViews();
  });
  const end = (e) => {
    if (!drag) return;
    drag = null;
    try { edge.releasePointerCapture(e.pointerId); } catch { /* already released */ }
    app.classList.remove("ws-chat-dragging");
    keep(want);
    tellViews();
  };
  edge.addEventListener("pointerup", end);
  edge.addEventListener("pointercancel", end);
  // the default again: a double-click, or Home on the keyboard; the arrows move it a step
  const reset = () => { want = null; keep(null); apply(); tellViews(); };
  edge.addEventListener("dblclick", reset);
  edge.addEventListener("keydown", (e) => {
    const now = $("stage").getBoundingClientRect().width;
    if (e.key === "ArrowLeft") want = clampWidth(now - 24, app.clientWidth);
    else if (e.key === "ArrowRight") want = clampWidth(now + 24, app.clientWidth);
    else if (e.key === "Home") { e.preventDefault(); reset(); return; }
    else return;
    e.preventDefault();
    apply(); keep(want); tellViews();
  });

  // the line follows the chat's edge: the layout changing (a result, the CAD stage, the fold, the window's size)
  new MutationObserver(() => requestAnimationFrame(apply)).observe(app, { attributes: true, attributeFilter: ["class"] });
  const st = $("stage");
  if (st && typeof ResizeObserver === "function") new ResizeObserver(() => place()).observe(st);
  window.addEventListener("resize", () => { if (!told) apply(); });
}

function start() {
  want = stored();
  mount();
  apply();
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
else start();
