// Responsibility: The end card of a study in the chat: "Study ended · <name>", the best build and its aim value, Opus's
// one line on why, and the builds used.
// Boundaries: draws into the element it is given, from the Study record alone; no number is made up here. Used by
// studies/install.js, which decides when a study has ended and where its card goes.
import { esc, named, usedWords, valueWords } from "../studies/words.js";
import { bestWorker } from "../studies/store.js";

/** A card frame: head line, folding body, foot. Returns its parts. */
function cardFrame(el, cls, title) {
  el.innerHTML = `<div class="sv-card ${cls}">
    <div class="sv-card-h"><span class="sv-card-t" title="${esc(title)}">${esc(title)}</span>`
    + `<span class="sv-card-state" aria-live="polite"></span></div>
    <div class="ws-fold"><div class="ws-fold-in"><div class="sv-card-body"></div><div class="sv-card-foot"></div></div></div>
  </div>`;
  const card = el.firstElementChild;
  return { card, state: card.querySelector(".sv-card-state"), body: card.querySelector(".sv-card-body"),
    foot: card.querySelector(".sv-card-foot") };
}

const KIND_WORDS = { study: "Study", family: "Mesh family", region_swarm: "Region fixes" };

/** The end card: "Study ended · <name>", the best build and its aim value, Opus's line on why, the builds used.
 *  deps: { fields, showStudy(id), showBuild(n) }. */
export function renderEndCard(el, study, deps = {}) {
  const kind = KIND_WORDS[study.kind] || "Study";
  const stopped = study.status === "stopped";
  const title = `${kind} ${stopped ? "stopped" : "ended"} · ${study.name || ""}`.replace(/ · $/, "");
  const f = cardFrame(el, "ws-end-card", title);
  f.card.dataset.study = study.id;
  const best = study.best || null;
  const lines = [];
  if (best && best.build !== undefined && best.build !== null) {
    const aimKey = study.aim && study.aim.field;
    const val = aimKey ? named(aimKey, best.value, deps.fields) : "";
    const w = bestWorker(study);
    const cells = w && w.numbers && w.numbers.cells !== undefined && aimKey !== "cells"
      ? ` at ${valueWords("cells", w.numbers.cells, deps.fields)}` : "";
    lines.push(`<div class="ws-end-best"><span class="ws-k">${stopped ? "Best so far" : "Best"}</span>`
      + `<button type="button" class="ws-link ws-build" data-build="${esc(best.build)}">#${esc(best.build)}</button>`
      + (val ? `<span class="ws-v">${esc(val)}${esc(cells)}</span>` : "") + `</div>`);
    if (best.why) lines.push(`<p class="ws-why">${esc(best.why)}</p>`);
  } else {
    lines.push(`<p class="ws-quiet">No build passed every limit.</p>`);
  }
  const used = usedWords(study);
  f.body.innerHTML = lines.join("") + (used ? `<div class="ws-end-used">${esc(used)}</div>` : "");
  f.foot.innerHTML = `<button type="button" class="ws-link ws-show-study">Show the study</button>`;
  f.foot.querySelector(".ws-show-study").addEventListener("click", () => deps.showStudy && deps.showStudy(study.id));
  const b = f.body.querySelector(".ws-build");
  if (b) b.addEventListener("click", () => deps.showBuild && deps.showBuild(Number(b.dataset.build)));
  return { el: f.card };
}
