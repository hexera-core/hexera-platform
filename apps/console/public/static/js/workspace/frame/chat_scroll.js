// Responsibility: The conversation reads bottom-up, like any chat (Areen, 18 Dec): while the reader is at the newest
//                 line every new message and every streamed word keeps it in view; scrolled up to read, nothing pulls
//                 them down and a quiet "↓ Latest" takes them back; their own message, and a stored conversation
//                 opened, land at the bottom. Also: the scrollbar shows only while scrolling, and the box keeps the
//                 room the scrollbar takes so it lines up with the column (--cc-gutter, css/chat_look.css).
// Boundaries: it reads and sets Stage's follow state (render/stage.js scrollBottom/_follow) and nothing else in it;
//             it draws one button of its own in #stage.
import { Stage } from "../../render/stage.js";

const scroller = () => document.querySelector("#stage > .scroll");
const NEAR = 48;   // px from the bottom that still counts as "at the newest line" (as Stage's own check)

let bound = null, latest = null, idle = 0, pinning = false;

const atBottom = (s) => s.scrollHeight - s.scrollTop - s.clientHeight < NEAR;

/** to the newest line, as the page's own move (Stage does not read it as the reader's) */
export function toLatest() {
  Stage.scrollBottom(true);
  showLatest(false);
}

function showLatest(on) {
  if (latest) latest.hidden = !on;
}

function gutter(s) {
  const g = Math.max(0, s.offsetWidth - s.clientWidth);
  document.documentElement.style.setProperty("--cc-gutter", `${g}px`);
}

/* Still with the newest line: following, and the view is where the page last put it (or at the bottom). A reader's
   scroll reaches Stage a frame late (the scroll event), so "following" alone could still be true just after they
   moved: a view that is no longer where the page left it is theirs, and it stays (test_run_in_chat: nothing jumps
   while they read). */
function withIt(s) {
  if (Stage._follow === false) return false;
  const own = Stage._ownTop;
  return own == null || Math.abs(s.scrollTop - own) <= 1 || atBottom(s);
}

/* the content grew (a message, a card, a streamed word, a picture loading): follow it if the reader is with it */
function grew() {
  const s = scroller();
  if (!s) return;
  gutter(s);
  if (!withIt(s)) { showLatest(!atBottom(s)); return; }
  if (pinning) return;
  pinning = true;
  requestAnimationFrame(() => {
    pinning = false;
    const now = scroller();
    if (now && withIt(now)) { Stage.scrollBottom(true); showLatest(false); }
  });
}

function bind() {
  const s = scroller(), col = document.getElementById("cc");
  if (!s || !col || bound === s) return;
  bound = s;
  if (!latest || !latest.isConnected) {
    latest = document.createElement("button");
    latest.type = "button";
    latest.className = "cl-latest";
    latest.textContent = "↓ Latest";
    latest.hidden = true;
    latest.addEventListener("click", toLatest);
    s.after(latest);
  }
  s.addEventListener("scroll", () => {
    s.classList.add("cl-scrolling");
    clearTimeout(idle);
    idle = setTimeout(() => s.classList.remove("cl-scrolling"), 900);
    if (atBottom(s)) showLatest(false);
    else if (Stage._follow === false) showLatest(true);
  }, { passive: true });
  const ro = new ResizeObserver(grew);
  ro.observe(col);
  ro.observe(s);
  new MutationObserver(grew).observe(col, { childList: true, subtree: true, characterData: true });
  gutter(s);
}

/* the stage is drawn once (Stage.mount) but may be drawn again; watch for it */
function watch() {
  bind();
  const stage = document.getElementById("stage");
  if (stage) new MutationObserver(bind).observe(stage, { childList: true });
}
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watch, { once: true });
else watch();

/* the reader's own message always lands at the bottom (whatever sent it: the box, a card's button, an ask) */
document.addEventListener("submit", (e) => { if (e.target && e.target.closest && e.target.closest("#input-bar")) toLatest(); }, true);
document.addEventListener("click", (e) => {
  if (e.target && e.target.closest && e.target.closest("#send-btn")) setTimeout(toLatest, 0);
}, true);
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && e.target && e.target.id === "chat-input") setTimeout(toLatest, 0);
}, true);
