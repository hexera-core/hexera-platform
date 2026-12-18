// Responsibility: The step lines an Opus reply keeps (spec F2, contract 8.8): short, past tense, above the reply's words.
// Three or fewer show as they are; more fold into one line ("Looked at the part · 4 more") that opens on a click.
// The "You answered" line under a question, and the "About #14" line on the message a context went with.
// Boundaries: markup only, from the stored message; the words are the server's.

import { esc } from "../../core/format.js";

export const SHOWN = 3;

const MARK = '<svg class="wsx-mark" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<polyline points="2.5,6.5 5,9 9.5,3.5"/></svg>';
const line = (s) => `<div class="wsx-step">${MARK}<span>${esc(s)}</span></div>`;

export function stepsHtml(steps) {
  const list = (Array.isArray(steps) ? steps : []).map((s) => String(s || "").trim()).filter(Boolean);
  if (!list.length) return "";
  if (list.length <= SHOWN) return `<div class="wsx-steps">${list.map(line).join("")}</div>`;
  return `<details class="wsx-steps wsx-fold"><summary><span class="wsx-first">${esc(list[0])}</span>`
    + `<span class="wsx-count"> · ${list.length - 1} more</span></summary>`
    + `<div class="wsx-lines">${list.map(line).join("")}</div></details>`;
}

/* the steps into an Opus message's element, once, above its words (after the thinking fold, if any) */
export function drawSteps(el, steps) {
  if (!el || el.querySelector(":scope > .wsx-steps")) return null;
  const html = stepsHtml(steps);
  if (!html) return null;
  const txt = el.querySelector(":scope > .txt");
  if (txt) txt.insertAdjacentHTML("beforebegin", html);
  else el.insertAdjacentHTML("beforeend", html);
  return el.querySelector(":scope > .wsx-steps");
}

export function answeredHtml(answer) {
  const a = String(answer ?? "").trim();
  return a ? `<div class="wsx-answered"><span class="wsx-label">You answered</span> <span class="wsx-answer">${esc(a)}</span></div>` : "";
}

/* "About #14 · Volume & layers · growth": what a message was about, in words (no ids: a version or a study is named
   by what it is) */
export function aboutWords(ctx) {
  if (!ctx || typeof ctx !== "object") return "";
  const bits = [];
  if (Number.isInteger(ctx.build)) bits.push(`#${ctx.build}`);
  if (ctx.step) bits.push(String(ctx.step));
  if (ctx.input) bits.push(String(ctx.input));
  if (!bits.length && ctx.version) bits.push("the version");
  if (!bits.length && ctx.study) bits.push("the study");
  return bits.length ? `About ${bits.join(" · ")}` : "";
}

export function aboutHtml(ctx) {
  const w = aboutWords(ctx);
  return w ? `<div class="wsx-about" title="${esc(w)}">${esc(w)}</div>` : "";
}
