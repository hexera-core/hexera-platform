// Responsibility: Opus's reply as it is written, in the workspace chat (Areen, 18 Dec: "when Opus responds it types
// text as it's thinking, just like Claude and GPT, instead of pasting the text in one go. Make it natural"). The step
// lines show as they happen; the answer grows at a steady pace through a small buffer that speeds up when it falls
// behind, so it is never more than about a second behind what Opus wrote; the checked reply takes its place without a
// jump. A reply that did not stream (a study's own turn, a missed socket) types out in about 1.4 s at most. Reduced
// motion shows everything whole.
// Boundaries: it reads what the composer already draws - the live pushes in the reply's waiting place
// (render/live_reply.js) and the checked reply (render/stage.js) - and redraws them in the workspace's shape. It never
// decides what is said: the checked reply always replaces what streamed. Scrolling is the frame's (chat_scroll.js).

import { stepsHtml } from "./step_lines.js";
import { typeOut } from "../../render/reveal.js";

/* the pace: `base` characters a second at least; a backlog is shown within `lag` seconds; the speed eases toward its
   target at `ease` a second (no lurches); a checked reply that lands while some of it is still to show finishes within
   `settle` seconds */
export const PACE = { base: 70, lag: 0.6, ease: 6, settle: 0.5 };

const calm = () => Boolean(globalThis.matchMedia && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches);
const isCard = (n) => Boolean(n && n.classList && (n.classList.contains("im-card") || n.classList.contains("wsx-view-card")));
const now = () => (globalThis.performance ? performance.now() : Date.now());
const frame = (fn) => (globalThis.requestAnimationFrame ? requestAnimationFrame(fn) : setTimeout(() => fn(now()), 16));

/* ------------------------------------------------------------------ text */
/** how many characters of text `html` holds */
export function textLength(html) {
  const t = document.createElement("template");
  t.innerHTML = html || "";
  return t.content.textContent.length;
}

/** the first `n` characters of `html`'s text, with the markup around them kept (a list stays a list, bold stays
 *  bold); everything after them is left out. No element is left open without text in it. */
export function cutHtml(html, n) {
  const t = document.createElement("template");
  t.innerHTML = html || "";
  const root = t.content;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let left = Math.max(0, Math.floor(n)), last = null;
  while (walk.nextNode()) {
    const node = walk.currentNode, len = node.nodeValue.length;
    if (left >= len) { left -= len; last = node; if (!left) break; continue; }
    if (left > 0) { node.nodeValue = node.nodeValue.slice(0, left); last = node; }
    break;
  }
  if (!last) return "";
  if (root.lastChild) {
    const r = document.createRange();
    r.setStartAfter(last);
    r.setEndAfter(root.lastChild);
    r.deleteContents();
  }
  const out = document.createElement("div");
  out.appendChild(root);
  return out.innerHTML;
}

/* ------------------------------------------------------------------ the pace */
/** One step of the reveal: `shown` characters of `total` after `dt` seconds at speed `rate`; returns {shown, rate}. */
export function pace(shown, total, rate, dt, p = PACE) {
  const backlog = Math.max(0, total - shown);
  if (!backlog) return { shown: total, rate: Math.min(rate, p.base) };
  const target = Math.max(p.base, backlog / p.lag);
  const r = rate + (target - rate) * Math.min(1, dt * p.ease);
  // eased, but never slower than the floor, and never so slow that the backlog outlasts about a second
  const speed = Math.max(r, p.base, backlog / (p.lag + 0.4));
  return { shown: Math.min(total, shown + speed * dt), rate: speed };
}

/* ------------------------------------------------------------------ one reply being written */
const _live = new Map();       // waiting place -> its reveal
const _done = new WeakSet();   // reply texts already shown (typed, streamed or reopened): never typed again
const _opus = new WeakSet();   // Opus messages the chat drew (onHistoryMessage)

/** (index.js) an Opus message the chat drew: only these are ever typed out */
export function noteMessage(el) { if (el) _opus.add(el); }

function liveSource(P) {
  const lv = P.querySelector(":scope > .txt .lv");
  if (!lv) return null;
  const lines = [...lv.querySelectorAll(".lv-line > span")].map((s) => s.textContent.trim()).filter(Boolean);
  const text = lv.querySelector(".lv-text");
  return { lines, html: text ? text.innerHTML : "" };
}

function follow(P) {
  if (_live.has(P)) return;
  const st = { P, lines: [], html: "", total: 0, shown: 0, rate: 0, cut: -1, last: now(), steps: null, txt: null, tail: null };
  _live.set(P, st);
  const tick = (t) => {
    if (!P.isConnected || _live.get(P) !== st) return;
    const dt = Math.min(0.1, Math.max(0, (t - st.last) / 1000));
    st.last = t;
    const src = liveSource(P);
    if (src && (src.lines.length || src.html)) draw(st, src, dt);
    frame(tick);
  };
  frame(tick);
}

function draw(st, src, dt) {
  const { P } = st;
  P.classList.add("wsx-live-on");
  // the step lines, as they happen: a new one fades in; more than three fold, open while Opus is still at work
  const key = JSON.stringify(src.lines) + (src.html ? "|t" : "");
  if (key !== st.key) {
    const had = st.lines.length;
    st.key = key;
    st.lines = src.lines;
    const html = stepsHtml(src.lines);
    if (!html) { if (st.steps) { st.steps.remove(); st.steps = null; } }
    else {
      const t = document.createElement("template");
      t.innerHTML = html;
      const el = t.content.firstElementChild;
      el.classList.add("wsx-live-steps");
      [...el.querySelectorAll(".wsx-step")].slice(had).forEach((s) => s.classList.add("wsx-new"));
      if (el.tagName === "DETAILS" && !src.html) el.open = true;
      if (st.steps) st.steps.replaceWith(el);
      else P.appendChild(el);
      st.steps = el;
    }
  }
  // the answer, at a steady pace
  if (src.html !== st.html) { st.html = src.html; st.total = textLength(src.html); st.cut = -1; }
  if (!st.html) return;
  if (!st.txt) {
    st.txt = document.createElement("div");
    st.txt.className = "txt md wsx-live-txt";
    _done.add(st.txt);
  }
  place(st);
  const next = calm() ? { shown: st.total, rate: st.rate } : pace(st.shown, st.total, st.rate, dt);
  st.shown = next.shown;
  st.rate = next.rate;
  const n = Math.floor(st.shown);
  if (n !== st.cut) { st.cut = n; st.txt.innerHTML = n >= st.total ? st.html : cutHtml(st.html, n); }
}

/* the words go under the cards pushed during the turn (the reference chat's order: step lines, cards, words) */
function place(st) {
  let last = null;
  for (let n = st.P.nextElementSibling; isCard(n); n = n.nextElementSibling) last = n;
  if (!last) {
    if (st.tail) { st.tail.remove(); st.tail = null; }
    if (st.txt.parentElement !== st.P) st.P.appendChild(st.txt);
    return;
  }
  if (!st.tail) {
    st.tail = document.createElement("div");
    st.tail.className = "im assistant wsx-tail wsx-live-tail";
  }
  if (st.tail.previousElementSibling !== last) last.after(st.tail);
  if (st.txt.parentElement !== st.tail) st.tail.appendChild(st.txt);
}

/* the checked reply has taken the waiting place: what was still to show finishes quickly in the checked reply's own
   words, from where the live words had got to */
function settle(st, reply) {
  _live.delete(st.P);
  if (st.tail) st.tail.remove();
  const txt = reply && reply.querySelector(":scope > .txt");
  if (!txt) return;
  _done.add(txt);
  if (calm() || !st.html) return;
  const whole = txt.innerHTML, total = textLength(whole);
  let shown = Math.min(st.shown, total);
  if (shown >= total) return;
  const rate = Math.max(st.rate, PACE.base, (total - shown) / PACE.settle);
  txt.innerHTML = cutHtml(whole, shown);
  let last = now();
  const tick = (t) => {
    if (!txt.isConnected) return;
    shown = Math.min(total, shown + rate * Math.min(0.1, Math.max(0, (t - last) / 1000)));
    last = t;
    if (shown >= total) { txt.innerHTML = whole; return; }
    txt.innerHTML = cutHtml(whole, shown);
    frame(tick);
  };
  frame(tick);
}

/* ------------------------------------------------------------------ watching the chat */
function seen(records) {
  const added = [];
  for (const r of records) {
    for (const n of r.removedNodes) {
      const st = n.nodeType === 1 && _live.get(n);
      if (!st) continue;
      // the checked reply comes in the waiting place's stead (live_reply.settleLive: replaceWith), in the same record
      const reply = [...r.addedNodes].find((a) => a.nodeType === 1 && a.classList.contains("assistant")) || null;
      settle(st, reply);
    }
    for (const n of r.addedNodes) if (n.nodeType === 1) added.push(n);
  }
  for (const n of added) if (n.classList.contains("im-pending")) follow(n);
  // A REPLY THAT DID NOT STREAM, drawn by itself (a study's own turn, or the poll's reply typed by the composer): typed
  // out quickly. A reopened conversation draws its messages together, the user's among them: those show whole.
  const said = added.filter((n) => n.classList.contains("im") && !n.classList.contains("im-card")
    && !n.classList.contains("wsx-tail") && !n.classList.contains("wsx-lead") && !n.classList.contains("wsx-queued"));
  const texts = said.map((n) => n.querySelector(":scope > .txt")).filter(Boolean);
  const alone = said.length === 1 && said[0].classList.contains("assistant") && _opus.has(said[0]);
  for (const txt of texts) {
    if (_done.has(txt)) continue;
    _done.add(txt);
    if (alone && !txt.classList.contains("typing") && !calm()) typeOut(txt);
  }
}

/** Watch the conversation (#cc) for replies on their way; true once bound. */
export function watchLive() {
  const list = document.getElementById("cc");
  if (!list) return false;
  for (const p of list.querySelectorAll(":scope > .im-pending")) follow(p);
  for (const t of list.querySelectorAll(":scope > .im > .txt")) _done.add(t);
  new MutationObserver(seen).observe(list, { childList: true });
  return true;
}
