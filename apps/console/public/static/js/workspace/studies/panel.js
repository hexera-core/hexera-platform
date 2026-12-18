// Responsibility: The study panel in the facts column (name, state, aim, limits, vary, budget used, best so far and
//                 Opus's one line) and the Study window (every round of a study, its rows as the swarm cards draw them).
// Boundaries: facts only: no button but a build number to show; stopping is the chat's Stop. Draws from the Study
//             record the store holds; nothing is computed but the words.
import { aimWords, esc, limitWords, studyStateWords, usedWords, valueWords, varyWords, named } from "./words.js";
import { bestWorker } from "./store.js";
import { workerRowHtml, stepsHtml } from "./swarm.js";

/** The panel's HTML for one study. */
export function panelHtml(study, fields) {
  if (!study) return `<div class="ws-panel ws-study-panel"><div class="ws-plabel">Study</div>`
    + `<div class="ws-ph ws-skel" aria-hidden="true"></div><div class="ws-skel ws-skel-row"></div>`
    + `<div class="ws-skel ws-skel-row"></div></div>`;
  const row = (k, v) => (v ? `<div class="ws-prow"><dt>${esc(k)}</dt><dd>${v}</dd></div>` : "");
  const lines = (arr) => arr.filter(Boolean).map((t) => `<span class="ws-pline" title="${esc(t)}">${esc(t)}</span>`).join("");
  const state = studyStateWords(study.status);
  const best = study.best;
  let bestHtml = "";
  if (best && best.build !== undefined && best.build !== null) {
    const w = bestWorker(study);
    const aimKey = study.aim && study.aim.field;
    const val = aimKey ? valueWords(aimKey, best.value, fields) : "";
    const cells = w && w.numbers && w.numbers.cells !== undefined && aimKey !== "cells"
      ? ` at ${valueWords("cells", w.numbers.cells, fields)}` : "";
    bestHtml = `<button type="button" class="ws-link ws-build" data-build="${esc(best.build)}">#${esc(best.build)}</button>`
      + (val ? ` · ${esc(val)}${esc(cells)}` : "");
  }
  const b = study.budget || {};
  const budget = Number(b.builds) > 0 ? `${Number(b.used) || 0} of ${b.builds} builds` : "";
  return `<div class="ws-panel ws-study-panel" data-study="${esc(study.id)}">
    <div class="ws-plabel">Study</div>
    <div class="ws-ph" title="${esc(study.name || "")}">${esc(study.name || "")}</div>
    ${state ? `<div class="ws-pstate ws-pstate-${esc(study.status)}">${esc(state)}</div>` : ""}
    <dl class="ws-pfacts">
      ${row("Aim", esc(aimWords(study.aim, fields)))}
      ${row("Limits", lines((study.limits || []).map((l) => limitWords(l, fields))))}
      ${row("Vary", lines((study.vary || []).map((v) => varyWords(v, fields))))}
      ${row("Budget", esc(budget))}
      ${row(study.status === "ended" ? "Best" : "Best so far", bestHtml)}
    </dl>
    ${best && best.why ? `<p class="ws-why">${esc(best.why)}</p>` : ""}
  </div>`;
}

/** Mount the panel and keep it drawn. deps: { store, studyId(), fields(), getStudy(id), showBuild(n) }. */
export function mountPanel(el, deps) {
  // the study the column was opened for stays its study until the column is mounted again
  const fixed = deps.studyId();
  deps = { ...deps, studyId: () => fixed };
  const draw = () => {
    if (!el.isConnected && el.dataset.drawn) return false;
    const id = deps.studyId();
    const s = id ? deps.store.get(id) : null;
    // no study to show: the column shows nothing of ours (the frame asks when() first, so this is a race only)
    el.innerHTML = id ? panelHtml(s, deps.fields()) : "";
    el.dataset.drawn = "1";
    return true;
  };
  el.addEventListener("click", (e) => {
    const b = e.target.closest(".ws-build");
    if (b && deps.showBuild) deps.showBuild(Number(b.dataset.build));
  });
  draw();
  const id = deps.studyId();
  if (id && !deps.store.get(id) && deps.getStudy) {
    Promise.resolve(deps.getStudy(id)).then((s) => { if (s) deps.store.applyStudy(s); else noRecord(); })
      .catch(noRecord);
  }
  function noRecord() {
    if (!deps.store.get(deps.studyId())) el.innerHTML = `<div class="ws-panel ws-study-panel"><div class="ws-plabel">Study</div>`
      + `<p class="ws-quiet">This study could not be read just now. It shows here again when Opus next reports on it.</p></div>`;
  }
  const off = deps.store.onChange((c) => {
    if (c.id !== deps.studyId()) return;
    if (!draw()) off();
  });
  return { redraw: draw, off };
}

/** The Study window: the study's name and state, then each round (Opus's why, a row per build). */
export function windowHtml(study, fields, now = Date.now()) {
  if (!study) return `<div class="ws-studywin"><div class="ws-win-h"><div class="ws-skel ws-ph"></div></div>`
    + `<div class="ws-skel ws-skel-block"></div></div>`;
  const rounds = (study.rounds || []).slice().sort((a, b) => a.n - b.n);
  const body = rounds.length ? rounds.map((r) => `<section class="ws-round">
      <div class="ws-round-h"><span class="ws-plabel">Round ${esc(r.n)}</span>`
      + `<span class="ws-round-n">${(r.workers || []).length} build${(r.workers || []).length === 1 ? "" : "s"}</span></div>
      ${r.why ? `<p class="ws-why">${esc(r.why)}</p>` : ""}
      <ul class="ws-sw-rows">${(r.workers || []).map((w) => workerRowHtml(study, w, fields, now)).join("")}</ul>
    </section>`).join("")
    : `<p class="ws-quiet ws-empty">No builds yet. The first round starts after Proceed.</p>`;
  const used = usedWords(study);
  const best = study.best && study.best.build !== undefined && study.best.build !== null
    ? `Best${study.status === "ended" ? "" : " so far"} #${study.best.build}`
      + (study.aim && study.aim.field ? ` · ${named(study.aim.field, study.best.value, fields)}` : "") : "";
  return `<div class="ws-studywin" data-study="${esc(study.id)}">
    <div class="ws-win-h"><div class="ws-win-t" title="${esc(study.name || "")}">${esc(study.name || "Study")}</div>
      <div class="ws-win-sub">${esc([studyStateWords(study.status), used].filter(Boolean).join(" · "))}</div></div>
    ${best ? `<div class="ws-win-best">${esc(best)}</div>` : ""}
    <div class="ws-win-body">${body}</div>
  </div>`;
}

/** Mount the Study window's content. deps: { store, fields(), getStudy(id), getBuild(n), showBuild(n) }.
 *  Returns { show(id) }. */
export function mountStudyWindow(el, deps) {
  let id = null;
  let off = null;
  el.classList.add("ws-studywin-host");
  el.addEventListener("click", async (e) => {
    const btn = e.target.closest(".ws-sw-main");
    if (!btn) return;
    const li = btn.closest(".ws-sw-row");
    const b = Number(li.dataset.build);
    const box = li.querySelector(".ws-sw-steps");
    const on = box.hidden;
    box.hidden = !on;
    li.classList.toggle("ws-open", on);
    btn.setAttribute("aria-expanded", on ? "true" : "false");
    if (!on) { opened.delete(b); return; }
    opened.set(b, `<div class="ws-quiet">Reading the build…</div>`);
    if (deps.showBuild) deps.showBuild(b);
    box.innerHTML = opened.get(b);
    let build = null;
    try { build = await deps.getBuild(b); } catch { build = null; }
    const s = deps.store.get(id);
    const w = s && (s.rounds || []).flatMap((r) => r.workers || []).find((x) => x.build === b);
    if (!opened.has(b)) return;
    opened.set(b, stepsHtml(build, w));
    const now = el.querySelector(`.ws-sw-row[data-build="${b}"] .ws-sw-steps`);
    if (now) now.innerHTML = opened.get(b);
  });
  // a redraw (a push moved a worker) keeps every open row open with its step lines
  const opened = new Map();
  const draw = () => {
    const sc = el.querySelector(".ws-win-body");
    const top = sc ? el.scrollTop : 0;
    el.innerHTML = windowHtml(deps.store.get(id), deps.fields());
    for (const [b, html] of opened) {
      const li = el.querySelector(`.ws-sw-row[data-build="${b}"]`);
      if (!li) continue;
      li.classList.add("ws-open");
      li.querySelector(".ws-sw-main").setAttribute("aria-expanded", "true");
      const box = li.querySelector(".ws-sw-steps");
      box.hidden = false;
      box.innerHTML = html;
    }
    el.scrollTop = top;
  };
  function show(nextId) {
    if (nextId !== id) opened.clear();
    id = nextId;
    if (off) off();
    if (!id) {
      el.innerHTML = `<div class="ws-studywin"><p class="ws-quiet ws-empty">No study yet. Tell Opus a goal and the `
        + `limits, for example "best worst shape under 20 M cells, base 2 to 8 mm".</p></div>`;
      return;
    }
    draw();
    off = deps.store.onChange((c) => { if (c.id === id) draw(); });
    Promise.resolve(deps.getStudy(id)).then((s) => {
      if (s) deps.store.applyStudy(s);
      else if (!deps.store.get(id)) el.innerHTML = `<div class="ws-studywin"><p class="ws-quiet ws-empty">This study `
        + `could not be read just now. Try again in a moment.</p></div>`;
    }).catch(() => {});
  }
  return { show };
}
