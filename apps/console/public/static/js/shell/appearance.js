// Responsibility: The header's Settings menu - Dark or Light, and the colour set - kept in this browser.
// Boundaries: it sets two attributes on <html> and announces the change ("hexera:theme" on document); every colour
//             lives in css/tokens.css, and each open view re-reads its own (viewer/toolbar.js onTheme).

/* TWO CHOICES, SAVED HERE. The colour set keeps the old key and attribute (hexera.viewport, data-viewport), so a
 * Charcoal or Neutral saved before the sets came still applies. The page's first paint already wears them: a few lines inline in ui/index.html (and the
 * console's dashboard layout) read the same two keys and set the same two attributes before any stylesheet applies,
 * so a light page never flashes dark. This module only builds the menu, writes the keys and says what changed. */

export const THEME_KEY = "hexera.theme";
export const VIEWPORT_KEY = "hexera.viewport";
export const THEME_EVENT = "hexera:theme";

const CHOICES = {
  theme: { key: THEME_KEY, label: "Appearance", options: [["dark", "Dark"], ["light", "Light"]] },
  // the first is the default; the colours live in css/tokens.css, one block per set
  viewport: { key: VIEWPORT_KEY, label: "Colours", options: [["charcoal", "Charcoal"], ["cae", "Classic CAE"],
    ["softblue", "Soft blue"], ["neutral", "Neutral"], ["studio", "Studio grey"], ["teal", "Deep teal"],
    ["blueprint", "Blueprint"], ["slate", "Slate"]] },
};

const GEAR = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" '
  + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 '
  + '1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 '
  + '2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 '
  + '1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 '
  + '2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 '
  + '0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/></svg>';

function stored(kind) {
  const { key, options } = CHOICES[kind];
  let v = null;
  try { v = localStorage.getItem(key); } catch { /* storage refused: the default */ }
  return options.some(([o]) => o === v) ? v : options[0][0];
}

/** The two choices as the page wears them now: {theme, viewport}. */
export function currentAppearance() {
  const d = document.documentElement.dataset;
  return { theme: d.theme || stored("theme"), viewport: d.viewport || stored("viewport") };
}

/** Wear one choice now, keep it for next time, and tell every open view to re-read its colours. */
export function setAppearance(kind, value) {
  const c = CHOICES[kind];
  if (!c || !c.options.some(([o]) => o === value)) return;
  document.documentElement.dataset[kind] = value;
  try { localStorage.setItem(c.key, value); } catch { /* storage refused: it holds for this page only */ }
  document.dispatchEvent(new CustomEvent(THEME_EVENT, { detail: currentAppearance() }));
}

function segHtml(kind) {
  const { label, options } = CHOICES[kind];
  return `<div class="set-row"><span class="set-l" id="set-l-${kind}">${label}</span>`
    + `<div class="set-seg" role="group" aria-labelledby="set-l-${kind}">`
    + options.map(([v, w]) => `<button type="button" data-kind="${kind}" data-value="${v}" aria-pressed="false">${w}</button>`).join("")
    + "</div></div>";
}

// the colour sets: a short list, each row its set's swatch (drawn by the set's own tokens) and its name
function listHtml(kind) {
  const { label, options } = CHOICES[kind];
  return `<div class="set-col"><span class="set-l" id="set-l-${kind}">${label}</span>`
    + `<div class="set-list" role="group" aria-labelledby="set-l-${kind}">`
    + options.map(([v, w]) => `<button type="button" data-kind="${kind}" data-value="${v}" aria-pressed="false">`
      + `<span class="set-sw" data-viewport="${v}" aria-hidden="true"></span>${w}</button>`).join("")
    + "</div></div>";
}

/** Put the gear at the right end of the header, once. Returns the button. */
export function mountSettings(header = document.querySelector("#app>header")) {
  if (!header) return null;
  const had = header.querySelector("#settings-btn");
  if (had) return had;
  const wrap = document.createElement("div");
  wrap.className = "h-settings";
  wrap.innerHTML = `<button class="chip h-gear" id="settings-btn" type="button" title="Settings" aria-label="Settings" `
    + `aria-haspopup="true" aria-expanded="false" aria-controls="settings-pop">${GEAR}</button>`
    + `<div class="set-pop" id="settings-pop" role="group" aria-label="Settings" hidden>${segHtml("theme")}${listHtml("viewport")}</div>`;
  header.appendChild(wrap);
  const btn = wrap.querySelector("#settings-btn"), pop = wrap.querySelector("#settings-pop");

  const paint = () => {
    const now = currentAppearance();
    pop.querySelectorAll("button[data-kind]").forEach((b) => {
      b.setAttribute("aria-pressed", String(now[b.dataset.kind] === b.dataset.value));
    });
  };
  const open = (on) => {
    pop.hidden = !on;
    btn.setAttribute("aria-expanded", String(on));
    if (on) paint();
  };
  btn.addEventListener("click", () => open(pop.hidden));
  pop.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-kind]");
    if (b) { setAppearance(b.dataset.kind, b.dataset.value); paint(); }
  });
  // a click anywhere else closes it; so does Esc, which gives the focus back to the gear
  document.addEventListener("pointerdown", (e) => { if (!pop.hidden && !wrap.contains(e.target)) open(false); }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || pop.hidden) return;
    open(false); btn.focus();
  });
  // another tab changed it: follow
  window.addEventListener("storage", (e) => {
    const kind = e.key === THEME_KEY ? "theme" : e.key === VIEWPORT_KEY ? "viewport" : null;
    if (kind) setAppearance(kind, stored(kind));
  });
  paint();
  return btn;
}
