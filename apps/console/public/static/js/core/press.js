// Responsibility: THE PRESS (Areen, 19 Dec), the behaviour half of css/press.css: a press stays visible for a moment
//                 after a quick click or a key press (data-pressing), and busy() puts anything that takes a moment
//                 into its working state - a spinner, aria-busy, disabled - until the work ends.
// Boundaries: one listener on the document for every pressable thing (no per-button wiring); busy() is the only
//             helper a caller uses. Loaded by the page (index.html) and by every console route (the dashboard layout).

/** What counts as pressable: the same list press.css styles. */
export const PRESSABLE = "button, [role='button'], [role='menuitem'], [role='menuitemradio'], [role='tab'], "
  + "[role='option'], summary, a[href], label.chip, input[type='button'], input[type='submit'], input[type='reset']";

/** How long a press shows at least, in ms: a quick click is over before the eye sees :active. */
export const PRESS_MS = 120;

function pressable(target) {
  const el = target && target.closest ? target.closest(PRESSABLE) : null;
  if (!el || el.disabled || el.getAttribute("aria-disabled") === "true" || el.getAttribute("aria-busy") === "true") return null;
  return el;
}

function hold(el) {
  if (!el) return;
  clearTimeout(el.__pressTimer);
  el.setAttribute("data-pressing", "");
  const t0 = performance.now();
  const release = () => {
    const left = Math.max(0, PRESS_MS - (performance.now() - t0));
    clearTimeout(el.__pressTimer);
    el.__pressTimer = setTimeout(() => el.removeAttribute("data-pressing"), left);
  };
  // released when the pointer or key comes up (or leaves), never later than a second
  const once = { once: true, capture: true };
  document.addEventListener("pointerup", release, once);
  document.addEventListener("pointercancel", release, once);
  document.addEventListener("keyup", release, once);
  el.__pressTimer = setTimeout(() => el.removeAttribute("data-pressing"), 1000);
}

function install(doc) {
  if (!doc || doc.__hexeraPress) return;
  doc.__hexeraPress = true;
  doc.addEventListener("pointerdown", (e) => { if (e.button === 0) hold(pressable(e.target)); }, true);
  doc.addEventListener("keydown", (e) => {
    if (e.repeat || (e.key !== "Enter" && e.key !== " ")) return;
    const el = pressable(e.target);
    // a text box's Enter is typing, not a press
    if (el && el === e.target) hold(el);
  }, true);
}

/** Put `el` in its working state while `work` (a promise, or a function returning one) runs: a spinner before its
 *  words, aria-busy, disabled. Back as it was when the work ends, however it ends. Resolves with the work's value. */
export async function busy(el, work) {
  if (!el) return typeof work === "function" ? work() : work;
  if (el.getAttribute("aria-busy") === "true") return undefined;       // pressed again while working: nothing
  const wasDisabled = "disabled" in el ? el.disabled : false;
  const spin = document.createElement("span");
  spin.className = "press-spin";
  spin.setAttribute("aria-hidden", "true");
  el.setAttribute("aria-busy", "true");
  if ("disabled" in el) el.disabled = true;
  // a box has no inside to draw in: the spinner goes just before it
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)) el.before(spin); else el.prepend(spin);
  try {
    return await (typeof work === "function" ? work() : work);
  } finally {
    spin.remove();
    el.removeAttribute("aria-busy");
    if ("disabled" in el) el.disabled = wasDisabled;
  }
}

if (typeof document !== "undefined") install(document);
