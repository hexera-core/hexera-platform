// Responsibility: The live swarm card of one study round (spec 6.4): a row per worker with its build number, its step
//                 line or final status word, a five-step bar and its time, the goal's two or three numbers when done;
//                 "Best so far #N · U of B builds used" at the foot. A row opens the worker's step lines in the card.
// Boundaries: draws into the element it is given and updates it in place (it never moves). Every word and number is a
//             worker's or the study's own; the minutes are the time since the worker's `since`.
import { ageWords, esc, fieldInfo, statusWords, usedWords, valueWords } from "./words.js";

const KIND_WORDS = { study: "Study", family: "Mesh family", region_swarm: "Region fixes" };

/** The done numbers of a worker, in the study's `card_numbers` order: "3.4 M · worst shape 0.23". */
export function workerNumbers(study, worker, fields) {
  return workerNumberParts(study, worker, fields).join(" · ");
}

/** The same, one string per number (each wraps as a whole). */
export function workerNumberParts(study, worker, fields) {
  const keys = (study && study.card_numbers) || Object.keys((worker && worker.numbers) || {});
  const nums = (worker && worker.numbers) || {};
  return keys.filter((k) => nums[k] !== undefined && nums[k] !== null).map((k) => {
    const v = valueWords(k, nums[k], fields);
    const label = fieldInfo(k, fields).label;
    // the count alone, as the spec's row ("3.4 M"); a measure with its name ("worst shape 0.23")
    return /(^|_)(cells|nodes|elements)($|_)/.test(k) && !/_(min|max)$/.test(k)
      ? v : `${label.charAt(0).toLowerCase()}${label.slice(1)} ${v}`;
  });
}

/** One worker's row as HTML. */
export function workerRowHtml(study, w, fields, now = Date.now()) {
  const n = esc(w.build);
  let mid = "", tail = "", cls = w.state || "waiting";
  if (w.state === "done" || w.state === "failed") {
    const [word, role] = statusWords(w.status || (w.state === "failed" ? "not_delivered" : ""));
    const parts = w.state === "done" ? workerNumberParts(study, w, fields) : [];
    const why = w.state === "failed" && w.doing ? w.doing : "";
    const all = [...parts, why].filter(Boolean);
    // each number stays whole when the row wraps; a reason wraps as words
    const html = parts.map((p) => `<span class="ws-num">${esc(p)}</span>`)
      .concat(why ? [esc(why)] : []).join(`<span class="ws-dot"> · </span>`);
    mid = `<span class="ws-sw-word ws-st-${role}">${esc(word || "Finished")}</span>`
      + (all.length ? `<span class="ws-sw-nums" title="${esc(all.join(" · "))}">${html}</span>` : "");
  } else if (w.state === "working") {
    const of = Math.max(1, Number(w.of) || 5), step = Math.min(of, Math.max(0, Number(w.step) || 0));
    const segs = Array.from({ length: of }, (_, i) =>
      `<i class="${i < step - 1 ? "on" : i === step - 1 ? "now" : ""}"></i>`).join("");
    mid = `<span class="ws-sw-doing" title="${esc(w.doing || "")}">${esc(w.doing || "Working")}</span>`
      + `<span class="ws-sw-bar" role="img" aria-label="step ${step} of ${of}">${segs}</span>`;
    const t = ageWords(w.since, now);
    tail = t ? `<span class="ws-sw-time">${esc(t === "now" ? "0 min" : t)}</span>` : "";
  } else {
    mid = `<span class="ws-sw-doing ws-quiet">Waiting for a machine</span>`;
  }
  return `<li class="ws-sw-row ws-sw-${esc(cls)}" data-build="${n}">`
    + `<button type="button" class="ws-sw-main" aria-expanded="false"><span class="ws-sw-n">#${n}</span>${mid}${tail}</button>`
    + `<div class="ws-sw-steps" hidden></div></li>`;
}

/** The swarm card of `study`'s round `n`. deps: { fields, getBuild(n) -> Build|null, showBuild(n) }.
 *  Returns { update(study), el }. */
export function renderSwarmCard(el, study, n, deps = {}) {
  el.innerHTML = `<div class="sv-card ws-swarm-card" data-study="${esc(study.id)}" data-round="${esc(n)}">
    <div class="sv-card-h"><span class="sv-card-t"></span></div>
    <ul class="ws-sw-rows"></ul>
    <div class="ws-sw-foot"></div></div>`;
  const card = el.firstElementChild;
  const head = card.querySelector(".sv-card-t");
  const list = card.querySelector(".ws-sw-rows");
  const foot = card.querySelector(".ws-sw-foot");
  const open = new Set();

  list.addEventListener("click", (e) => {
    const btn = e.target.closest(".ws-sw-main");
    if (!btn) return;
    const li = btn.closest(".ws-sw-row");
    const b = Number(li.dataset.build);
    if (open.has(b)) open.delete(b); else open.add(b);
    toggleSteps(li, open.has(b));
    if (open.has(b) && deps.showBuild) deps.showBuild(b);
  });

  async function toggleSteps(li, on) {
    const box = li.querySelector(".ws-sw-steps");
    li.querySelector(".ws-sw-main").setAttribute("aria-expanded", on ? "true" : "false");
    li.classList.toggle("ws-open", on);
    if (!on) { box.hidden = true; return; }
    box.hidden = false;
    if (!box.dataset.drawn) box.innerHTML = `<div class="ws-quiet ws-sw-loading">Reading the build…</div>`;
    const b = Number(li.dataset.build);
    let build = null;
    try { build = deps.getBuild ? await deps.getBuild(b) : null; } catch { build = null; }
    if (!li.classList.contains("ws-open")) return;
    box.dataset.drawn = "1";
    box.innerHTML = stepsHtml(build, current(b));
  }

  const current = (b) => {
    const r = (study.rounds || []).find((x) => x.n === n);
    return r && (r.workers || []).find((w) => w.build === b);
  };

  function update(next, now = Date.now()) {
    if (next) study = next;
    const r = (study.rounds || []).find((x) => x.n === n) || { workers: [] };
    const workers = r.workers || [];
    const kind = KIND_WORDS[study.kind] || "Study";
    const title = `${kind} · ${study.name || ""} · round ${n} · ${workers.length} worker${workers.length === 1 ? "" : "s"}`;
    head.textContent = title;
    head.title = title + (r.why ? `\n${r.why}` : "");
    // redraw rows in place, keeping each open row's step lines
    const keep = new Map([...list.querySelectorAll(".ws-sw-row")].map((li) => [Number(li.dataset.build), li]));
    const frag = document.createDocumentFragment();
    for (const w of workers) {
      const tmp = document.createElement("ul");
      tmp.innerHTML = workerRowHtml(study, w, deps.fields, now);
      const li = tmp.firstElementChild;
      const old = keep.get(w.build);
      if (old && open.has(w.build)) {
        li.classList.add("ws-open");
        li.querySelector(".ws-sw-main").setAttribute("aria-expanded", "true");
        li.replaceChild(old.querySelector(".ws-sw-steps"), li.querySelector(".ws-sw-steps"));
      }
      frag.appendChild(li);
    }
    list.replaceChildren(frag);
    for (const b of open) {
      const li = list.querySelector(`.ws-sw-row[data-build="${b}"]`);
      const w = current(b);
      if (li && w && w.state === "working") {
        // a working worker's steps follow it: its current line is redrawn (the record's steps are kept)
        const box = li.querySelector(".ws-sw-steps");
        const cur = box.querySelector(".ws-step-now");
        if (cur) cur.textContent = w.doing || "";
      }
    }
    const best = study.best && study.best.build !== undefined && study.best.build !== null
      ? `${study.status === "ended" ? "Best" : "Best so far"} #${study.best.build}` : "";
    const used = usedWords(study);
    foot.textContent = [best, used].filter(Boolean).join(" · ");
    foot.hidden = !foot.textContent;
  }
  update(study);
  return { update, el: card, round: n };
}

/** A worker's step lines: the build's finished steps with their times, then its current line. */
export function stepsHtml(build, worker) {
  const steps = (build && Array.isArray(build.steps) ? build.steps : []);
  const lines = steps.map((s) => `<li><span>${esc(s.name)}</span>`
    + `<span class="ws-step-t">${s.reused ? "reused" : esc(secs(s.seconds))}</span></li>`);
  if (worker && worker.state === "working" && worker.doing)
    lines.push(`<li class="ws-step-now">${esc(worker.doing)}</li>`);
  if (build && build.summary) lines.push(`<li class="ws-step-sum">${esc(build.summary)}</li>`);
  if (!lines.length) return `<div class="ws-quiet">No step lines yet.</div>`;
  return `<ol class="ws-steps">${lines.join("")}</ol>`;
}

function secs(s) {
  const t = Math.round(Number(s) || 0);
  if (!(t > 0)) return "";
  if (t < 60) return `${t} s`;
  const m = Math.floor(t / 60), r = t % 60;
  return r ? `${m} min ${String(r).padStart(2, "0")} s` : `${m} min`;
}
