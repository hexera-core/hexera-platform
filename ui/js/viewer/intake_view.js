// Responsibility: The one viewer of the intake - the user's part beside the conversation from the moment it is
// drawn until the mesher starts: the workbench takeover, the split between the chat and the model (a divider the
// user drags, remembered), and the parts mode the notes' rows are drawn in on the same viewer.
// Owns: the held intake viewer, the divider and its stored width, the host the parts model is mounted in.
// Boundaries: it draws nothing in 3D itself - the geometry stage and the parts view do - and it decides nothing
// about the check or the notes. It only says where they are drawn and when the viewer goes.
import { resetFacePick } from "./face_pick.js";

/* THE WORKBENCH TAKEOVER, the same move the mesh viewer makes: with a workbench on the page the box fills it and
   the conversation becomes the drawer; without one it opens inline. Releasing gives the page back exactly as it
   was unless another viewer is still waiting in the workbench. */
export function takeOver(box, anchorEl) {
  const wb = document.getElementById("workbench"), app = document.getElementById("app");
  if (!(wb && app)) { if (anchorEl) anchorEl.after(box); return () => box.remove(); }
  wb.querySelectorAll(".viewer").forEach((v) => { v.hidden = true; });
  wb.appendChild(box);
  app.classList.add("wb"); app.classList.remove("wb-collapsed");
  const tg = document.getElementById("wb-toggle");
  if (tg) { tg.hidden = false;
    tg.onclick = () => { const on = app.classList.toggle("wb-collapsed");
      tg.textContent = on ? "Show chat" : "Hide chat";
      tg.setAttribute("aria-pressed", on ? "true" : "false"); }; }
  return () => {
    box.remove();
    const left = [...wb.querySelectorAll(".viewer")];
    if (left.length) { left[left.length - 1].hidden = false; return; }
    app.classList.remove("wb", "wb-collapsed");
    if (tg) { tg.hidden = true; tg.textContent = "Hide chat"; tg.setAttribute("aria-pressed", "false"); }
  };
}

/* THE SPLIT: the conversation on the left (a third by default), the model on the right; the line between them
   is dragged to give either more room, and the width is kept for next time (as a share of the window). */
const KEY = "hexera.intake.chat-share";
const DEFAULT_SHARE = 1 / 3;
export const CHAT_MIN = 320, VIEW_MIN = 420;
let share = DEFAULT_SHARE, divider = null, onResize = null;

function readShare() {
  try { const v = Number(localStorage.getItem(KEY)); if (v > 0.05 && v < 0.95) return v; } catch { /* private mode */ }
  return DEFAULT_SHARE;
}
function keepShare(v) { try { localStorage.setItem(KEY, String(v)); } catch { /* private mode: not kept */ } }

/** The conversation's width in px for a share of the page, held between the two minimums. */
export function chatWidth(total, s) {
  const max = Math.max(CHAT_MIN, total - VIEW_MIN);
  return Math.round(Math.min(Math.max(s * total, CHAT_MIN), max));
}
function apply() {
  const app = document.getElementById("app");
  if (!app) return;
  const total = app.clientWidth || window.innerWidth;
  const w = chatWidth(total, share);
  app.style.setProperty("--intake-w", w + "px");
  if (divider) { divider.setAttribute("aria-valuenow", String(Math.round(100 * w / total))); }
}

function splitOn() {
  const app = document.getElementById("app"), wb = document.getElementById("workbench");
  if (!app || !wb) return;
  share = readShare();
  app.classList.add("intake");
  apply();
  if (!divider) {
    divider = document.createElement("div");
    divider.className = "iv-split";
    divider.setAttribute("role", "separator");
    divider.setAttribute("aria-orientation", "vertical");
    divider.setAttribute("aria-label", "Drag to resize the conversation and the model");
    divider.setAttribute("aria-valuemin", "0"); divider.setAttribute("aria-valuemax", "100");
    divider.tabIndex = 0;
    let drag = null;
    divider.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      drag = { x: e.clientX, w: parseFloat(getComputedStyle(app).getPropertyValue("--intake-w")) || chatWidth(app.clientWidth, share) };
      divider.setPointerCapture(e.pointerId);
      app.classList.add("iv-dragging");
    });
    divider.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const total = app.clientWidth;
      share = chatWidth(total, (drag.w + e.clientX - drag.x) / total) / total;
      apply();
    });
    const end = (e) => {
      if (!drag) return;
      drag = null;
      try { divider.releasePointerCapture(e.pointerId); } catch { /* already released */ }
      app.classList.remove("iv-dragging");
      keepShare(share);
    };
    divider.addEventListener("pointerup", end);
    divider.addEventListener("pointercancel", end);
    // the keyboard moves it too: the arrows a step, Home back to a third
    divider.addEventListener("keydown", (e) => {
      const total = app.clientWidth, step = 24 / total;
      if (e.key === "ArrowLeft") share -= step; else if (e.key === "ArrowRight") share += step;
      else if (e.key === "Home") share = DEFAULT_SHARE; else return;
      e.preventDefault();
      share = chatWidth(total, share) / total;
      apply(); keepShare(share);
    });
    // a double-click puts it back at a third
    divider.addEventListener("dblclick", () => { share = DEFAULT_SHARE; apply(); keepShare(share); });
  }
  if (divider.parentNode !== wb) wb.prepend(divider);
  if (!onResize) { onResize = () => apply(); window.addEventListener("resize", onResize); }
}

function splitOff() {
  if (document.querySelector("#workbench > .start-view")) return;   // the empty view keeps the split until a part is drawn
  const app = document.getElementById("app");
  if (app) { app.classList.remove("intake", "iv-dragging"); app.style.removeProperty("--intake-w"); }
  if (divider) divider.remove();
  if (onResize) { window.removeEventListener("resize", onResize); onResize = null; }
}

/** The chat beside the view, on or off, for the page with no part yet (viewer/start_view.js). */
export function chatSplit(on) { if (on) splitOn(); else splitOff(); }

/* THE HELD VIEWER: the geometry stage's box (or, when the stage never opened, a box of the parts model's own),
   kept from the moment the part is drawn until the run starts. */
let held = null;      // {box, release()}
let partsEl = null;   // the parts model's host inside the held box, while the notes' rows are shown

/** The geometry stage opened as the intake's viewer: `release` gives the workbench back and stops its scene. */
export function holdIntake(box, release) {
  if (held && held.box !== box) {
    // THE PART DRAWN AFTER THE PARTS MODEL (a reload at the plan step draws the plan's list before the check is read
    // again): the parts model moves onto the part's viewer and its own box goes - the picked faces and their marks
    // stay. Any other viewer before this one ends the intake's.
    if (held.box.dataset.own === "1" && partsEl && partsEl.isConnected) {
      const own = held;
      held = null;
      box.appendChild(partsEl); box.classList.add("iv-parts-on");
      try { own.release(); } catch (e) { console.warn("intake viewer: release failed", e); }
    } else endIntake();
  }
  held = { box, release };
  splitOn();
}

/** The held viewer, or null. */
export function intakeBox() { return held && held.box.isConnected ? held.box : null; }

/** A CHANGE ON THE PANEL STILL ON ITS WAY (an opening renamed, a role set, the far field changed a moment ago) goes
 *  before the next message: the chat's Proceed then starts the run with it. The stage sets `box.flushChanges`. */
export async function flushIntake() {
  const box = intakeBox();
  if (!box || typeof box.flushChanges !== "function") return;
  try { await box.flushChanges(); } catch (e) { console.warn("intake viewer: a change could not be sent", e); }
}

/** The check answered: the part stays where it is, its one read-only panel beside it (17 Dec: the same screen
 *  before and after - nothing appears or goes when the facts are sent on). */
export function settleIntake(box) {
  if (box) box.classList.add("iv-plain");
}

/** Where the parts model is drawn: a host laid over the held viewer's model (the same place on the page), or a
 *  viewer of its own when no stage is open. Null with no workbench on the page (the caller draws in the card). */
export function partsHost() {
  if (!document.getElementById("workbench")) return null;
  if (partsEl && partsEl.isConnected) return partsEl;
  let box = intakeBox();
  if (!box) {
    // A VIEWER ALREADY ON SCREEN STAYS (Areen, 14 Dec): a change typed on a finished mesh swapped the mesh for the
    // bare part in a row's colour. The parts model only ever shares the intake's own viewer; it never takes another
    // one's place (the caller then keeps it in the card)
    const wb = document.getElementById("workbench");
    if ([...wb.querySelectorAll(".viewer")].some((v) => !v.hidden)) return null;
    box = document.createElement("div");
    box.className = "viewer iv-view iv-plain";
    box.innerHTML = '<div class="v-canvas"></div>';
    const release = takeOver(box, null);
    holdIntake(box, release);
    box.dataset.own = "1";
  }
  // BESIDE the stage's canvas, laid over it in the same cell - never inside it: the stage's own mouse would take
  // every press on the parts model (a drag turned both, a click never reached the parts)
  partsEl = document.createElement("div");
  partsEl.className = "iv-parts";
  box.appendChild(partsEl);
  // new rows come to the front: a view the stage had on goes off (geometry_stage.js turns it off as it is hidden)
  box.classList.remove("iv-parts-aside");
  box.classList.add("iv-parts-on");
  return partsEl;
}

/** The notes' rows are gone (or the model could not be drawn): the viewer shows the part as it was. */
export function dropPartsHost(el) {
  const box = el && el.closest(".viewer");
  if (el) el.remove();
  if (el === partsEl) partsEl = null;
  if (!box) return;
  box.classList.remove("iv-parts-on", "iv-parts-aside");
  // a viewer that was only ever the parts model has nothing left to show
  if (box.dataset.own === "1" && held && held.box === box) endIntake();
}

/** THE RUN STARTED. In the workspace (Areen, 18 Dec) the page stays exactly as it was - the chat on the left, the part
 *  in 3D, the panels where the user left them - until the run's own view takes the workbench; only then does the
 *  intake end (its viewer goes, the split with it). Without the workspace frame the viewer goes now, as before. */
export function runStarted() {
  const wb = document.getElementById("workbench"), h = held;
  if (!(h && wb && wb.classList.contains("ws-on"))) { endIntake(); return; }
  const replaced = () => [...wb.querySelectorAll(":scope > .viewer")].some((v) => v !== h.box && !v.hidden);
  const mo = new MutationObserver(() => {
    if (held !== h) { mo.disconnect(); return; }     // a new part, or the intake ended some other way
    if (replaced() || !h.box.isConnected) { mo.disconnect(); endIntake(); }
  });
  mo.observe(wb, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
}

/** The run started (or the page moved on): the viewer goes, and the conversation has the page back. */
export function endIntake() {
  const h = held;
  held = null; partsEl = null;
  if (h) { try { h.release(); } catch (e) { console.warn("intake viewer: release failed", e); } }
  resetFacePick();                // the faces picked on this part (and their chips) go with it
  splitOff();
}
