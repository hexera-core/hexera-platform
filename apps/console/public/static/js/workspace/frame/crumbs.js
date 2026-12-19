// Responsibility: The breadcrumbs at the top left of the work area (F1): Projects / the part's name, and a small words-
//                 only menu on the part: Rename, CAD revisions, New part.
// Boundaries: DOM for the crumbs only. The menu changes nothing itself: Rename and CAD revisions hand words to the chat
//             (onAsk), New part goes to a fresh page (onNewPart).
import { esc } from "../../core/format.js";

/** A file name in the console's display style: "front_arm_v3.step" -> "Front arm v3". */
export function partName(file) {
  const base = String(file || "").split(/[\\/]/).pop().replace(/\.[a-z0-9_]+$/i, "").replace(/[_-]+/g, " ").trim();
  if (!base) return "";
  return base.charAt(0).toUpperCase() + base.slice(1);
}

/** the file the part was read from, last in the crumbs (the bar above the chat no longer shows it) */
export function setCrumbFile(host, file) {
  const f = host && host.querySelector(".ws-cr-file"), sep = host && host.querySelector(".ws-cr-file-sep");
  if (!f) return;
  const name = String(file || "").trim();
  if (f.textContent !== name) { f.textContent = name; f.title = name; }
  f.hidden = sep.hidden = !name;
}

/** `menu`: false for a page with no part yet - its name is plain words, with nothing to press. */
export function mountCrumbs(host, { part, projectsHref = "", onAsk, onNewPart, menu: withMenu = true } = {}) {
  const name = part || "This part";
  host.innerHTML = `<nav class="ws-crumbs" aria-label="Where you are">`
    + (projectsHref ? `<a class="ws-cr" href="${esc(projectsHref)}">Projects</a>` : `<span class="ws-cr">Projects</span>`)
    + `<span class="ws-cr-sep" aria-hidden="true">/</span>`
    + (!withMenu ? `<span class="ws-cr ws-cr-part is-plain">${esc(name)}</span>` :
      `<button type="button" class="ws-cr ws-cr-part" aria-haspopup="menu" aria-expanded="false">${esc(name)}</button>`
    + `<div class="ws-cr-menu" role="menu" hidden>`
    + `<button type="button" role="menuitem" data-a="rename">Rename</button>`
    + `<button type="button" role="menuitem" data-a="revisions">CAD revisions</button>`
    + `<button type="button" role="menuitem" data-a="new">New part</button></div>`)
    + `<span class="ws-cr-sep ws-cr-file-sep" aria-hidden="true" hidden>/</span><span class="ws-cr ws-cr-file" hidden></span></nav>`;
  if (!withMenu) return;
  const btn = host.querySelector(".ws-cr-part"), menu = host.querySelector(".ws-cr-menu");
  const close = () => { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); };
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    menu.hidden = !menu.hidden;
    btn.setAttribute("aria-expanded", String(!menu.hidden));
  });
  document.addEventListener("click", (e) => { if (!host.contains(e.target)) close(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  menu.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    close();
    const a = b.dataset.a;
    if (a === "rename" && onAsk) onAsk(`Rename this part to `);
    else if (a === "revisions" && onAsk) onAsk(`Show the CAD revisions of this part`);
    else if (a === "new" && onNewPart) onNewPart();
  }));
}
