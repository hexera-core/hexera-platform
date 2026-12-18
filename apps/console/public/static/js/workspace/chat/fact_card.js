// Responsibility: Draw a build or step card in the chat (contract 8.7, spec F2): a title, its rows as label and value,
// "N more" that opens the build, and at most two buttons (Open outputs, Show in Viewer).
// Boundaries: markup only, from the card as the server filled it - every value is the record's, written by code; it
// never computes or rounds a number. The buttons carry data-button, which workspace/registry.drawCard routes.

import { esc } from "../../core/format.js";

/* the button words for the names the server may put on a build or step card */
export const BUTTON_WORDS = { open_outputs: "Open outputs", show_in_viewer: "Show in Viewer" };
export const MAX_ROWS = 6;

/* "Build #14 · Passed" -> ["Build #14", "Passed"]; a title without the dot stays whole */
function titleParts(title) {
  const t = String(title || "");
  const i = t.indexOf(" · ");
  return i < 0 ? [t, ""] : [t.slice(0, i), t.slice(i + 3)];
}

function rowHtml(row) {
  const [label, value, mark] = Array.isArray(row) ? row : [];
  if (label == null || value == null || String(value) === "") return "";
  const failed = mark === "failed";
  return `<div class="wsx-row${failed ? " wsx-failed" : ""}"><dt title="${esc(label)}">${esc(label)}</dt>`
    + `<dd title="${esc(value)}">${esc(value)}${failed ? ' <span class="wsx-fail">failed</span>' : ""}</dd></div>`;
}

/* the card's markup; `more` opens the build in the Builds window (data-button="more", the card kind's own button) */
export function factCardHtml(card) {
  if (!card) return "";
  const [head, status] = titleParts(card.title);
  const rows = (Array.isArray(card.rows) ? card.rows : []).slice(0, MAX_ROWS).map(rowHtml).filter(Boolean);
  const more = Math.max(0, Number(card.more) || 0) + Math.max(0, (card.rows || []).length - MAX_ROWS);
  const buttons = (Array.isArray(card.buttons) ? card.buttons : []).filter((b) => BUTTON_WORDS[b]).slice(0, 2);
  const canMore = more > 0 && card.ref != null && card.kind === "build";
  const foot = (more > 0 || buttons.length)
    ? `<div class="wsx-foot">${more > 0
      ? (canMore ? `<button type="button" class="wsx-more" data-button="more">${more} more</button>`
        : `<span class="wsx-more">${more} more</span>`) : ""}`
      + `<span class="wsx-btns">${buttons.map((b) => `<button type="button" class="wsx-btn" data-button="${b}">`
        + `${esc(BUTTON_WORDS[b])}</button>`).join("")}</span></div>`
    : "";
  return `<div class="wsx-card" role="group" aria-label="${esc(card.title || "")}">`
    + `<div class="wsx-title"><span class="wsx-head" title="${esc(head)}">${esc(head)}</span>`
    + `${status ? `<span class="wsx-status" title="${esc(status)}">${esc(status)}</span>` : ""}</div>`
    + (rows.length ? `<dl class="wsx-rows">${rows.join("")}</dl>` : "")
    + foot + `</div>`;
}

/* registry.registerCard's render: the card into its place in the chat */
export function renderFactCard(el, card) {
  if (!el) return;
  el.innerHTML = factCardHtml(card);
}
