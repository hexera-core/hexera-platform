// Responsibility: The breadcrumbs at the top left of the work area (F1): Projects / the project's name, and a small
//                 words-only menu on the name: Rename, CAD revisions, New part.
// Boundaries: DOM for the crumbs only. The menu sits in the top layer (popover), so no pane is ever drawn over it.
//             Rename edits the name in place and saves it through projects/data.js (the server keeps it; every list
//             on the page hears of it); CAD revisions asks Opus (onSend); New part goes to a fresh page (onNewPart).
import { esc } from "../../core/format.js";
import { busy } from "../../core/press.js";
import { project, rename as saveName } from "../../projects/data.js";

/** A file name in the console's display style: "front_arm_v3.step" -> "Front arm v3" (the server's file_title). */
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

/** The longest name a rename keeps (application/projects.NAME_MAX). */
const NAME_MAX = 120;

/** `menu`: false for a page with no part yet - its name is plain words, with nothing to press. `sid()` names the
 *  project (the part's conversation); `onRenamed(title)` hears the saved name. */
export function mountCrumbs(host, { part, sid = () => "", projectsHref = "", onSend, onNewPart, onRenamed,
                                    menu: withMenu = true } = {}) {
  const name = part || "This part";
  host.innerHTML = `<nav class="ws-crumbs" aria-label="Where you are">`
    + (projectsHref ? `<a class="ws-cr" href="${esc(projectsHref)}">Projects</a>` : `<span class="ws-cr">Projects</span>`)
    + `<span class="ws-cr-sep" aria-hidden="true">/</span>`
    + (!withMenu ? `<span class="ws-cr ws-cr-part is-plain">${esc(name)}</span>` :
      `<button type="button" class="ws-cr ws-cr-part" aria-haspopup="menu" aria-expanded="false">${esc(name)}</button>`
    + `<div class="ws-cr-menu" role="menu" popover="auto">`
    + `<button type="button" role="menuitem" data-a="rename">Rename</button>`
    + `<button type="button" role="menuitem" data-a="revisions">CAD revisions</button>`
    + `<button type="button" role="menuitem" data-a="new">New part</button></div>`
    + `<span class="ws-cr-note" role="status" aria-live="polite" hidden></span>`)
    + `<span class="ws-cr-sep ws-cr-file-sep" aria-hidden="true" hidden>/</span><span class="ws-cr ws-cr-file" hidden></span></nav>`;
  if (!withMenu) return;
  const btn = host.querySelector(".ws-cr-part"), menu = host.querySelector(".ws-cr-menu");
  const note = host.querySelector(".ws-cr-note");
  menu.addEventListener("toggle", (e) => btn.setAttribute("aria-expanded", String(e.newState === "open")));
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (menu.matches(":popover-open")) { menu.hidePopover(); return; }
    menu.showPopover();
    btn.setAttribute("aria-expanded", "true");   // now, not when the toggle event comes
    // under the name, kept on screen
    const r = btn.getBoundingClientRect();
    menu.style.left = `${Math.round(Math.max(8, Math.min(r.left, innerWidth - menu.offsetWidth - 8)))}px`;
    menu.style.top = `${Math.round(r.bottom + 6)}px`;
    const first = menu.querySelector("button");
    if (first) first.focus({ preventScroll: true });
  });
  menu.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    menu.hidePopover();
    const a = b.dataset.a;
    if (a === "rename") startRename();
    else if (a === "revisions" && onSend) onSend("Show the CAD revisions of this part");
    else if (a === "new" && onNewPart) onNewPart();
  }));

  const say = (text) => {
    note.textContent = text;
    note.hidden = !text;
    clearTimeout(say.t);
    if (text) say.t = setTimeout(() => { note.hidden = true; note.textContent = ""; }, 5000);
  };
  const show = (title) => { btn.textContent = title; btn.title = title; };

  /* THE PROJECT'S OWN NAME (19 Dec): the server's title, once the part is known, over the file's */
  const named = async () => {
    const id = sid();
    if (!id || host.dataset.named === id) return;
    host.dataset.named = id;
    const p = await project(id);
    if (p && p.title && btn.isConnected && !host.querySelector(".ws-cr-input")) { show(p.title); if (onRenamed) onRenamed(p.title); }
  };
  named();
  host.addEventListener("ws:named", named);

  /* RENAME: the name becomes a box in place; Enter or leaving it saves, Escape keeps the old name */
  function startRename() {
    const id = sid();
    if (!id) { say("Rename works once the part is uploaded."); return; }
    const before = btn.textContent;
    const box = document.createElement("input");
    box.className = "ws-cr ws-cr-input";
    box.value = before;
    box.maxLength = NAME_MAX;
    box.setAttribute("aria-label", "Project name");
    box.style.width = `${Math.max(12, before.length + 2)}ch`;
    btn.hidden = true;
    btn.after(box);
    box.focus();
    box.select();
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const next = box.value.trim();
      if (!save || next === before) { box.remove(); btn.hidden = false; btn.focus(); return; }
      box.readOnly = true;
      const saved = await busy(box, () => saveName(id, next));
      box.remove();
      btn.hidden = false;
      if (saved && saved.title) { show(saved.title); say(""); if (onRenamed) onRenamed(saved.title); }
      else { show(before); say("Couldn't rename. Try again."); }
    };
    box.addEventListener("input", () => { box.style.width = `${Math.max(12, box.value.length + 2)}ch`; });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    box.addEventListener("blur", () => finish(true));
  }
}
