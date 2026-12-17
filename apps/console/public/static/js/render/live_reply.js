// Responsibility: Draw a reply while the AI mesh engineer writes it - its own thinking lines (grey, a small mark each,
// a thin rule at the left), then its answer word by word - and settle it into the checked reply when that comes.
// Boundaries: markup only, into the reply's waiting place (render/stage.pending) and then the checked reply's bubble;
// it knows nothing of sockets or polls (shell/composer.js feeds it) and never decides what is said: the checked
// reply always takes the place of what streamed, with a small "corrected" note when the words differ.

import { esc, mdChat } from "../core/format.js";
import { prettyText } from "../core/engineering_text.js";

// one small mark per thinking line: a hexagon outline in stone
const MARK = '<svg class="lv-mark" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<polygon points="6,1 10.3,3.5 10.3,8.5 6,11 1.7,8.5 1.7,3.5"/></svg>';

const linesHtml = (lines) => (lines || []).map((l) => `<div class="lv-line">${MARK}<span>${esc(l)}</span></div>`).join("");
const foldLabel = (s) => (typeof s === "number" && s >= 1 ? `Thought for ${Math.round(s)} s` : "Thought for a moment");

/* the streamed state into `host` (the reply's waiting place): lines while it thinks; once the answer starts, the lines
   fold under "Thought for N s" (a click opens them) and the answer shows as it is written */
export function showLive(host, d) {
  const txt = host && host.querySelector ? host.querySelector(".txt") : null;
  if (!txt || !d) return;
  let lv = txt.querySelector(".lv");
  if (!lv) {
    txt.innerHTML = `<div class="lv"><div class="lv-think"></div><div class="lv-text md"></div></div>`;
    lv = txt.querySelector(".lv");
    host.classList.add("im-live");
  }
  const think = lv.querySelector(".lv-think");
  const lines = Array.isArray(d.lines) ? d.lines : [];
  if (d.text) {
    host.dataset.live = "1";
    let fold = think.querySelector("details.lv-fold");
    if (!fold) {
      think.innerHTML = `<details class="lv-fold"><summary>${esc(foldLabel(d.thought_s))}</summary><div class="lv-lines"></div></details>`;
      fold = think.querySelector("details.lv-fold");
    }
    fold.querySelector(".lv-lines").innerHTML = linesHtml(lines);
    if (!lines.length) fold.classList.add("lv-empty");
    else fold.classList.remove("lv-empty");
    lv.querySelector(".lv-text").innerHTML = mdChat(prettyText(String(d.text)));
  } else if (lines.length) {
    think.innerHTML = `<div class="lv-lines lv-open" role="status">${linesHtml(lines)}</div>`;
  }
}

/* the checked reply has come: it takes the waiting place, carrying the fold of thinking lines; when its words are not
   the words that streamed, a small note says it was corrected */
export function settleLive(host, bubble, corrected) {
  if (!host || !bubble) return;
  const fold = host.querySelector && host.querySelector("details.lv-fold");
  const txt = bubble.querySelector(".txt");
  if (fold && txt && !fold.classList.contains("lv-empty")) txt.before(fold);
  if (corrected && txt) txt.insertAdjacentHTML("afterend", '<div class="lv-corrected">corrected</div>');
  if (host.isConnected) host.replaceWith(bubble);
}

/* whether the waiting place has shown answer words (then the checked reply is not typed out again) */
export function hasLiveText(host) {
  return Boolean(host && host.dataset && host.dataset.live === "1");
}
