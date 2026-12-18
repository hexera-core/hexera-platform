// Responsibility: List what a build hands over (F13): its mesh files, reports, Opus's pictures, the settings Opus used
//                 and the log, folded under one line in the facts panel until opened.
// Boundaries: DOM for the list only. Every file is a plain link to the URL the server gave; pictures open in the page's
//             own lightbox (onPicture); nothing here starts or changes a build.
import { esc } from "../../core/format.js";
import { fieldValue } from "../frame/format.js";

/** "180 MB", "1.4 MB", "220 KB" - a size in the decimal units a file manager shows. */
export function sizeWords(bytes) {
  const b = Number(bytes);
  if (!(b > 0)) return "";
  if (b >= 1e9) return `${(b / 1e9).toFixed(1)} GB`;
  if (b >= 1e7) return `${Math.round(b / 1e6)} MB`;
  if (b >= 1e6) return `${(b / 1e6).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(b / 1e3))} KB`;
}

const link = (o, withSize) => `<a class="ov-a" href="${esc(o.url || "#")}" download${o.url && o.url !== "#" ? "" : ' aria-disabled="true"'}>`
  + `${esc(o.label)}${withSize && sizeWords(o.bytes) ? ` <small>(${esc(sizeWords(o.bytes))})</small>` : ""}</a>`;

/** The rows of the list: [title, html] in the order Mesh files, Report, Pictures, Settings, Log. */
export function outputRows(outputs, build, fields) {
  const of = (k) => (outputs || []).filter((o) => o.kind === k);
  const rows = [];
  const files = of("mesh").concat(of("bundle"));
  if (files.length) rows.push(["Mesh files", files.map((o, i) => link(o, i === 0)).join(" · ")]);
  if (of("report").length) rows.push(["Report", of("report").map((o) => link(o, false)).join(" · ")]);
  const pics = (build && Array.isArray(build.pictures)) ? build.pictures : [];
  if (pics.length || of("pictures").length) {
    const n = pics.length || Number(String((of("pictures")[0] || {}).label || "").match(/\d+/)) || 0;
    rows.push(["Pictures", `<button type="button" class="ov-more" data-a="pictures">${n ? `${n} from Opus` : "From Opus"} ›</button>`]);
  }
  const settings = (fields || []).filter((f) => f.kind === "setting" && build && build.facts && f.key in build.facts);
  if (settings.length || of("settings").length)
    rows.push(["Settings", `<button type="button" class="ov-more" data-a="settings">What Opus set ›</button>`]);
  if (of("log").length) rows.push(["Log", `<a class="ov-a" href="${esc(of("log")[0].url || "#")}" target="_blank" rel="noopener">Show log ›</a>`]);
  return rows;
}

/** Draw "Outputs of #n" into `host`, folded unless `open`. `onPicture(list, i)` opens a picture large. */
export function renderOutputs(host, { build, outputs, fields, open = false, onPicture } = {}) {
  if (!build || build.status === "building") { host.innerHTML = ""; return; }
  const rows = outputRows(outputs, build, fields);
  if (!rows.length) { host.innerHTML = ""; return; }
  const settings = (fields || []).filter((f) => f.kind === "setting" && f.key in (build.facts || {}));
  host.innerHTML = `<details class="ov"${open ? " open" : ""}><summary>Outputs of #${build.number}</summary>`
    + `<dl class="ov-rows">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>`
    + `<dl class="ov-settings" hidden>${settings.map((f) =>
      `<div><dt>${esc(f.label)}</dt><dd>${esc(fieldValue(f, build.facts[f.key]))}</dd></div>`).join("")}</dl>`
    + `<div class="ov-pics" hidden>${(build.pictures || []).map((p, i) =>
      `<button type="button" class="ov-pic" data-i="${i}">${esc(p.caption || `Picture ${i + 1}`)}</button>`).join("")}</div>`
    + `</details>`;
  host.querySelectorAll(".ov-more").forEach((b) => b.addEventListener("click", () => {
    const el = host.querySelector(b.dataset.a === "settings" ? ".ov-settings" : ".ov-pics");
    if (el) { el.hidden = !el.hidden; b.setAttribute("aria-expanded", String(!el.hidden)); }
  }));
  host.querySelectorAll(".ov-pic").forEach((b) => b.addEventListener("click", () => {
    if (onPicture) onPicture(build.pictures || [], Number(b.dataset.i));
  }));
}

/** Open the fold (a card's "Open outputs"). */
export function openOutputs(host) {
  const d = host && host.querySelector("details.ov");
  if (d) { d.open = true; d.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
  return !!d;
}
