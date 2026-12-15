// Responsibility: Type a checked reply out in the chat, word by word and quickly (Areen, 15 Dec: "feel like ChatGPT /
// Claude"), once the whole reply is ready. Nothing is revealed that the page does not already hold in full.
// Boundaries: markup it is handed only - the reply's text is already rendered (core/format.mdChat); a reopened
// conversation and reduced motion show it whole. No timers outlive the element.

/* the whole reveal takes about this long, however long the reply: a normal reply ~1-2 s */
export const REVEAL_MS = 1400;
const MIN_STEP_MS = 8, MAX_STEP_MS = 45;

function calm() {
  return !!(globalThis.matchMedia && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

/* wrap every word of `el`'s text in a hidden span, leaving the markup (lists, tables, bold) as it is */
function wrapWords(el) {
  const words = [];
  const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walk.nextNode()) nodes.push(walk.currentNode);
  for (const node of nodes) {
    const parts = node.nodeValue.split(/(\s+)/);
    if (parts.length < 2 && !parts[0]) continue;
    const frag = document.createDocumentFragment();
    for (const p of parts) {
      if (!p) continue;
      if (/^\s+$/.test(p)) { frag.appendChild(document.createTextNode(p)); continue; }
      const s = document.createElement("span");
      s.className = "rw";
      s.textContent = p;
      frag.appendChild(s);
      words.push(s);
    }
    node.parentNode.replaceChild(frag, node);
  }
  return words;
}

/** Type out the reply in `el` (its markup already in place). Resolves when every word shows; the element ends with
 *  exactly the markup it started with. `total`: the reveal's length in ms. */
export function typeOut(el, total = REVEAL_MS) {
  if (!el || calm()) return Promise.resolve();
  const whole = el.innerHTML;
  const words = wrapWords(el);
  if (words.length < 2) { el.innerHTML = whole; return Promise.resolve(); }
  el.classList.add("typing");
  const step = Math.max(MIN_STEP_MS, Math.min(MAX_STEP_MS, total / words.length));
  const per = Math.max(1, Math.round(words.length / Math.max(1, total / step)));
  let i = 0;
  return new Promise((done) => {
    const finish = () => { el.classList.remove("typing"); el.innerHTML = whole; done(); };
    const tick = () => {
      if (!el.isConnected) { done(); return; }
      for (let k = 0; k < per && i < words.length; k++) words[i++].classList.add("on");
      if (i >= words.length) { finish(); return; }
      setTimeout(tick, step);
    };
    tick();
  });
}
