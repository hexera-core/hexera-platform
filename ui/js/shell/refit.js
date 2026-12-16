// Responsibility: The result panel's fold (16 Dec refit): a quiet double-arrow in the panel's corner folds it away so the
//                 mesh has the whole view; folded, the same button sits in the view's corner and brings it back.
// Boundaries: one button kept in #workbench and one class on #app (css/refit.css draws both); the choice is kept in this
//             browser. It reads and changes nothing else, and the viewers resize themselves from the window's resize.

const KEY = "hexera.panel";

function folded() {
  try { return localStorage.getItem(KEY) === "folded"; } catch { return false; }
}

function apply(on, btn) {
  const app = document.getElementById("app");
  if (!app) return;
  app.classList.toggle("rf-nopanel", on);
  if (btn) {
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.setAttribute("aria-label", on ? "Show panel" : "Hide panel");
    btn.title = on ? "Show panel" : "Hide panel";
  }
  // the canvas changed size: the viewers fit their render windows on resize
  window.dispatchEvent(new Event("resize"));
}

function ensure() {
  const wb = document.getElementById("workbench");
  if (!wb || wb.querySelector(":scope > .rf-pfold")) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "rf-pfold";
  btn.addEventListener("click", () => {
    const on = !document.getElementById("app").classList.contains("rf-nopanel");
    try { localStorage.setItem(KEY, on ? "folded" : "open"); } catch { /* not kept: still folds now */ }
    apply(on, btn);
  });
  wb.appendChild(btn);
  apply(folded(), btn);
}

function start() {
  ensure();
  const wb = document.getElementById("workbench");
  // the workbench is rebuilt for each run: put the fold back whenever it goes
  if (wb) new MutationObserver(ensure).observe(wb, { childList: true });
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
else start();
