// Responsibility: The study cards in the chat: "Start a study?" (its rows, its one Proceed, its fold to "✓ Started ·
//                 Show the study") and the end card (the best build, Opus's one line on why, the builds used).
// Boundaries: draws into the element it is given and nowhere else. Rows are the card's own (filled by code from the
//             record) or, when the card has none, said from the Study record; no number is made up here.
import { aimWords, budgetWords, esc, fieldInfo, limitWords, named, usedWords, valueWords, varyWords } from "./words.js";
import { bestWorker } from "./store.js";
import { release, waitFor } from "./waiting.js";

export const MAX_ROWS = 6;

const MODE_WORDS = { as_set: "As set: each point built once, for a fair comparison", fix: "Fix bad spots at each point",
  free: "Free: any change that meets the limits" };

/** The rows of a study card from its record, in the card's order. */
export function studyRows(study, fields) {
  if (!study) return [];
  const rows = [];
  if (study.name) rows.push(["Name", study.name]);
  const aim = aimWords(study.aim, fields);
  if (aim) rows.push(["Aim", aim]);
  const limits = (study.limits || []).map((l) => limitWords(l, fields)).filter(Boolean);
  if (limits.length) rows.push(["Limits", limits.join(" · ")]);
  const vary = (study.vary || []).map((v) => varyWords(v, fields)).filter(Boolean);
  if (vary.length) rows.push(["Vary", vary.join(" · ")]);
  if (study.worker_mode && MODE_WORDS[study.worker_mode]) rows.push(["Workers", MODE_WORDS[study.worker_mode]]);
  const budget = budgetWords(study);
  if (budget) rows.push(["Budget", budget]);
  if (study.plan) rows.push(["First", study.plan]);
  return rows;
}

/** Label / value rows, the ones past `max` folded under "N more". A row of more than two cells is a table row. */
export function rowsHtml(rows, max = MAX_ROWS) {
  const list = (rows || []).filter((r) => Array.isArray(r) && r.length);
  if (list.some((r) => r.length > 2)) return tableHtml(list);
  const line = ([k, v]) => `<div class="ws-row"><div class="ws-k">${esc(k)}</div>`
    + `<div class="ws-v" title="${esc(v)}">${esc(v)}</div></div>`;
  const shown = list.slice(0, max).map(line).join("");
  const rest = list.slice(max);
  if (!rest.length) return shown;
  return shown + `<details class="ws-more"><summary>${rest.length} more</summary>${rest.map(line).join("")}</details>`;
}

/** A table card (the family table): the first row is the head. */
export function tableHtml(rows) {
  const [head, ...body] = rows;
  const cell = (t, tag) => `<${tag} title="${esc(t)}">${esc(t)}</${tag}>`;
  return `<div class="ws-tablewrap"><table class="ws-table"><thead><tr>${head.map((h) => cell(h, "th")).join("")}`
    + `</tr></thead><tbody>${body.map((r) => `<tr>${r.map((c) => cell(c, "td")).join("")}</tr>`).join("")}`
    + `</tbody></table></div>`;
}

/** A card frame: head line, folding body, foot. Returns its parts. */
export function cardFrame(el, cls, title) {
  el.innerHTML = `<div class="sv-card ${cls}">
    <div class="sv-card-h"><span class="sv-card-t" title="${esc(title)}">${esc(title)}</span>`
    + `<span class="sv-card-state" aria-live="polite"></span></div>
    <div class="ws-fold"><div class="ws-fold-in"><div class="sv-card-body"></div><div class="sv-card-foot"></div></div></div>
  </div>`;
  const card = el.firstElementChild;
  return { card, state: card.querySelector(".sv-card-state"), body: card.querySelector(".sv-card-body"),
    foot: card.querySelector(".sv-card-foot") };
}

/** "Start a study?" Draws the card, then keeps it in step with the record: waiting (rows and Proceed), started
 *  ("✓ Started · Show the study", the rows folded under the title), or replaced by a later message.
 *  deps: { fields, study, showStudy(id) }. Returns { update(study) }. */
export function renderStartCard(el, card, deps = {}) {
  const ref = card && card.ref;
  const title = (card && card.title) || "Start a study?";
  const f = cardFrame(el, "ws-study-card", title);
  f.card.dataset.study = ref ?? "";
  // a card drawn as "replaced" (one card waits: a newer one took its place) no longer waits: its line under the chat box goes too
  if (card && card.state === "replaced") release(`study:${ref}`);
  let study = deps.study || null;
  let replaced = false;
  // deps.defer: no Proceed until the record has been read (a card from the history must not flash a stale Proceed)
  let ready = !deps.defer || !!(study && study.status);

  const drawRows = () => {
    const rows = card && Array.isArray(card.rows) && card.rows.length ? card.rows : studyRows(study, deps.fields);
    f.body.innerHTML = rows.length ? rowsHtml(rows)
      : card && card.state === "replaced" ? "" : `<div class="ws-quiet">Opus is writing the plan.</div>`;
  };

  const startedLine = () => {
    f.state.innerHTML = `<span class="ws-done">✓ Started</span><span class="ws-sep">·</span>`
      + `<button type="button" class="ws-link ws-show-study">Show the study</button>`;
    f.state.querySelector(".ws-show-study").addEventListener("click", () => deps.showStudy && deps.showStudy(ref));
  };

  const fold = (on) => {
    f.card.classList.toggle("ws-folded", on);
    // the rows stay one click away under the title
    f.card.querySelector(".sv-card-t").setAttribute("aria-expanded", on ? "false" : "true");
  };
  f.card.querySelector(".sv-card-t").addEventListener("click", () => {
    if (f.card.classList.contains("ws-folded") || f.card.classList.contains("ws-open")) {
      f.card.classList.toggle("ws-open");
      f.card.classList.toggle("ws-folded");
    }
  });

  function update(next) {
    if (next) study = next;
    drawRows();
    if (!ready) return;
    const status = study && study.status;
    const wantsProceed = !card || !Array.isArray(card.buttons) || card.buttons.includes("proceed");
    if (status && status !== "waiting_proceed") {
      release(`study:${ref}`);
      f.foot.innerHTML = "";
      startedLine();
      fold(!f.card.classList.contains("ws-open"));
      return;
    }
    if (replaced) return;
    if (wantsProceed && !f.foot.querySelector(".ws-proceed")) {
      f.state.textContent = "";
      const btn = waitFor(`study:${ref}`, f.card, { study: ref }, {
        onSent: () => { f.state.innerHTML = `<span class="ws-quiet">Starting…</span>`; },
        onReplaced: () => {
          replaced = true;
          f.state.innerHTML = `<span class="ws-quiet">Replaced by your message</span>`;
          fold(true);
        },
      });
      f.foot.appendChild(btn);
    }
  }
  update(study);
  return { update(next) { ready = true; update(next); }, el: f.card };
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

export { fieldInfo };
