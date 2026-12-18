// Responsibility: The work area before there is a part (Areen, 18 Dec: New run is the same workspace as an open part):
//                 the empty 3D view, with a quiet place to drop or browse for a file, the upload's progress words and
//                 its errors. The part is then drawn in the same place and this view goes.
// Owns: the page's own .start-view in #workbench (drawn by ui/index.html and the console's workbench.tsx, so it is in the
//       first paint and nothing is ever drawn before it) and, while it is there, the chat-beside-the-view layout on #app.
// Boundaries: it sends nothing and reads no file - shell/composer.js does both and says here how it goes. It is never a
//             .viewer: no viewer code can take it for a part.
import { esc } from "../core/format.js";
import { emptyAsksHtml } from "../workspace/frame/empty_state.js";
import { chatSplit, intakeBox, takeOver } from "./intake_view.js";

const $ = (id) => document.getElementById(id);
let box = null, watcher = null;

/** True while the page has no part on screen (none yet, or one still on its way). */
export function startOn() { return !!(box && box.isConnected); }

/** Take over the empty view the page was painted with. `run`: the page opens a run, so its chat has the mesh view's
 *  width from the start; otherwise the part's. `onBrowse` opens the file picker. */
export function openStart({ run = false, onBrowse = () => {} } = {}) {
  const wb = $("workbench"), el = wb && wb.querySelector(":scope > .start-view");
  if (!el || startOn()) return;
  box = el;
  box.querySelector("#start-browse").addEventListener("click", () => onBrowse());
  takeOver(box, null);
  if (!run) chatSplit(true);
  drawFormats();
  // a viewer on screen (the part, a mesh) takes this one's place, in the same paint
  watcher = new MutationObserver(() => {
    if ([...wb.querySelectorAll(":scope > .viewer")].some((v) => !v.hidden)) closeStart();
  });
  watcher.observe(wb, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
}

function closeStart() {
  if (watcher) { watcher.disconnect(); watcher = null; }
  if (box) box.remove();
  box = null;
  if (!intakeBox()) chatSplit(false);   // the part's own screen keeps the split; a mesh has its own layout
}

/** What is happening to the part, in plain words ("Uploading… 42%"); "" leaves the view empty. */
export function startSays(words) {
  if (!startOn()) return;
  box.dataset.state = "busy";
  box.querySelector(".stv-err").textContent = "";
  const now = box.querySelector(".stv-now");
  if (now.textContent !== words) now.textContent = words;
}

/** The invitation, with why the last file was not taken ("" for none), and what to say over the chat box while nothing
 *  has been said yet. */
export function startAsks(why = "") {
  if (!startOn()) return;
  box.dataset.state = "new";
  delete box.dataset.opening;
  box.querySelector(".stv-now").textContent = "";
  box.querySelector(".stv-err").textContent = why;
  const cc = $("cc");
  if (cc && !cc.children.length) cc.insertAdjacentHTML("beforeend", emptyAsksHtml({}));
}

/* The server's own list of what it opens: one short line, the whole list one click under it. Nothing is said until the
   server has answered - the list is never guessed here. */
let formats = { text: "", short: "" };
export function startFormats(text, short = "") { formats = { text: text || "", short }; drawFormats(); }
function drawFormats() {
  const el = $("start-formats");
  if (!el) return;
  const { text, short } = formats;
  el.innerHTML = !text ? "" : short ? `<details><summary>${esc(short)}</summary>${esc(text)}</details>` : esc(text);
}
