// Responsibility: The viewer card (spec F2, the reference chat's "… in the Viewer" card): what Opus just showed in a
// window - which builds, coloured by what, over which range, which parts - and one button that shows it again.
// Boundaries: markup only, from the "show it" command as the server sent it (contract 8.7 ViewShow) or as the history
// kept it (8.8 `views`); it never computes or rounds a number. The button carries data-button="show_again".

import { esc } from "../../core/format.js";

/* the window's name as the user reads it */
export const WINDOW_WORDS = {
  viewer: "the Viewer", compare: "the Compare grid", plot: "the Plot", builds: "the Builds list",
  versions: "Versions", study: "the Study", pipeline: "the Pipeline",
};

/* a measure's key as words: "y_plus_est" -> "y+ estimate" (never "y+" alone), "worst_shape" -> "Worst shape" */
const NAMED = { size: "Cell size", first_layer_mm: "First layer", cad_gap_mm: "Distance to CAD", y_plus_est: "y+ estimate" };
export function keyWords(key) {
  const k = String(key || "").trim();
  if (!k) return "";
  if (NAMED[k]) return NAMED[k];
  const w = k.replace(/_(mm|pct)$/, "").replace(/_est\b/, " estimate").replace(/^y_plus/, "y+").replace(/_/g, " ").trim();
  return w.startsWith("y+") ? w : w.charAt(0).toUpperCase() + w.slice(1);
}

const builds = (list) => (Array.isArray(list) ? list : []).filter((n) => Number.isInteger(n));
function buildList(list) {
  const b = builds(list).map((n) => `#${n}`);
  return b.length <= 2 ? b.join(" and ") : `${b.slice(0, -1).join(", ")} and ${b.at(-1)}`;
}
function partList(parts) {
  const p = (Array.isArray(parts) ? parts : []).map(String).filter(Boolean);
  return p.length <= 3 ? p.join(", ") : `${p.slice(0, 2).join(", ")} and ${p.length - 2} more`;
}

/* "Build #14 in the Viewer", "#5, #6 and #7 in the Plot" */
export function viewTitle(show) {
  const b = builds(show && show.builds);
  const where = WINDOW_WORDS[(show && show.window) || "viewer"] || WINDOW_WORDS.viewer;
  const what = b.length === 1 ? `Build #${b[0]}` : b.length ? buildList(b) : "The part";
  return `${what} in ${where}`;
}

/* the rows: only what the command says */
export function viewRows(show) {
  if (!show || typeof show !== "object") return [];
  const rows = [];
  const b = builds(show.builds);
  if (b.length > 1) rows.push(["Builds", buildList(b)]);
  const plot = show.plot && typeof show.plot === "object" ? show.plot : null;
  if (plot && plot.y && plot.x) rows.push(["Plot", `${keyWords(plot.y)} against ${keyWords(plot.x)}`]);
  const colour = show.colour_by || (plot && plot.colour_by);
  if (colour) rows.push(["Colour by", keyWords(colour)]);
  if (Array.isArray(show.range) && show.range.length === 2) rows.push(["Range", `${show.range[0]} to ${show.range[1]}`]);
  if (show.step) rows.push(["Step", String(show.step)]);
  const parts = partList(show.parts);
  if (parts) rows.push(["Parts", parts]);
  if (show.camera) rows.push(["Camera", String(show.camera)]);
  return rows;
}

const CUBE = '<svg class="wsx-ico" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<path d="M6 1.5l4 2.2v4.6L6 10.5 2 8.3V3.7z"/><path d="M2 3.7l4 2.2 4-2.2M6 5.9v4.6"/></svg>';
const CHART = '<svg class="wsx-ico" viewBox="0 0 12 12" aria-hidden="true" focusable="false">'
  + '<path d="M2 2v8h8"/><path d="M4 7.5l2-2.5 1.6 1.4L10 3.5"/></svg>';

export function viewCardHtml(show) {
  if (!show || typeof show !== "object") return "";
  const title = viewTitle(show);
  const where = WINDOW_WORDS[show.window || "viewer"] || WINDOW_WORDS.viewer;
  const rows = viewRows(show).map(([k, v]) => `<div class="wsx-kv-row"><dt>${esc(k)}</dt><dd title="${esc(v)}">${esc(v)}</dd></div>`);
  return `<div class="wsx-card wsx-view" role="group" aria-label="${esc(title)}">`
    + `<div class="wsx-title">${show.window === "plot" ? CHART : CUBE}<span class="wsx-head" title="${esc(title)}">${esc(title)}</span></div>`
    + (rows.length ? `<dl class="wsx-kv">${rows.join("")}</dl>` : "")
    + `<div class="wsx-foot"><span class="wsx-btns"><button type="button" class="wsx-btn" data-button="show_again">`
    + `Show in ${esc(where)}</button></span></div></div>`;
}

/* the card into its place in the chat */
export function renderViewCard(el, show) {
  if (!el) return;
  el.innerHTML = viewCardHtml(show);
}
