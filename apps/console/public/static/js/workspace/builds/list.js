// Responsibility: Draw a part's Builds list (F3): one row per build, newest first - tick box, number, status word, the
//                 five-step bar, its version, a failed-check count, its age - with a study's builds in one folder.
// Boundaries: DOM for the list only. It holds no state: what is shown and ticked comes in, and a click goes out through
//             onShow(number) / onTick(number, on). Colour is on the status word and the bar only.
import { esc } from "../../core/format.js";
import { ageWords, engineShort, statusRole } from "../frame/format.js";

const STEPS = 5;

/** How many of the five steps a build has done: all five once it ended; while building, the step its worker is on
 *  (from the study) or the steps its record carries. */
export function stepsDone(b, worker) {
  if (b.status !== "building") return STEPS;
  if (worker && worker.step) return Math.max(0, Math.min(STEPS, worker.step - 1));
  if (typeof b.step === "number") return Math.max(0, Math.min(STEPS, b.step - 1));
  return Array.isArray(b.steps) ? Math.max(0, b.steps.length - 1) : 0;
}

const shortVersion = (v) => { const m = String(v || "").match(/v\d+(?:\.\d+)*\s*$/); return m ? m[0].trim() : ""; };

function barHtml(b, worker) {
  const done = stepsDone(b, worker), role = statusRole(b.status);
  let s = "";
  for (let i = 0; i < STEPS; i++) {
    const cls = i < done ? "on" : (b.status === "building" && i === done ? "now" : "");
    s += `<i${cls ? ` class="${cls}"` : ""}></i>`;
  }
  return `<span class="bl-bar" data-role="${role}" aria-hidden="true">${s}</span>`;
}

function whoWords(b) {
  const who = b.started_by === "opus" ? "Opus" : "you";
  const t = Date.parse(b.started_at || "");
  const at = isFinite(t) ? new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
  return [`Started by ${who}`, at, engineShort(b.engine)].filter(Boolean).join(" · ");
}

function rowHtml(b, o) {
  const n = b.number, on = o.ticked.has(n), shown = o.shown === n, w = o.workers.get(n);
  const fails = Number(b.fails) || 0, ver = shortVersion(b.version);
  return `<div class="bl-row${shown ? " is-shown" : ""}" data-n="${n}" role="button" tabindex="0"`
    + ` aria-current="${shown ? "true" : "false"}" title="${esc(whoWords(b))}">`
    + `<span class="bl-tick" role="checkbox" tabindex="0" aria-checked="${on}" aria-label="Tick #${n}" data-tick="${n}"></span>`
    + `<span class="bl-n">#${n}</span>`
    + `<span class="bl-word" data-role="${statusRole(b.status)}">${esc(b.status_words || b.status || "")}</span>`
    + barHtml(b, w)
    + `<span class="bl-tag">${ver ? `<span class="bl-ver">${esc(ver)}</span>` : ""}</span>`
    + `<span class="bl-age">${esc(b.status === "building" ? ageWords(b.started_at, o.now) : ageWords(b.ended_at || b.started_at, o.now))}</span>`
    // the failed checks in full, on a line of their own under the status (the row has no room for them beside it)
    + `${fails ? `<span class="bl-fail">Fails ${fails} check${fails === 1 ? "" : "s"}</span>` : ""}`
    + `</div>`;
}

const cap = (s) => String(s || "").charAt(0).toUpperCase() + String(s || "").slice(1);

/** The list in display order: newest first, a study's builds gathered in one folder where its newest build falls. */
export function listOrder(builds) {
  const sorted = builds.slice().sort((a, b) => b.number - a.number);
  const out = [], seen = new Set();
  for (const b of sorted) {
    if (!b.study_id) { out.push({ build: b }); continue; }
    if (seen.has(b.study_id)) continue;
    seen.add(b.study_id);
    out.push({ study: b.study_id, builds: sorted.filter((x) => x.study_id === b.study_id) });
  }
  return out;
}

/** Draw the list into `host`. `opts`: {builds, studies, shown, ticked:Set, workers:Map, open:Set (folders opened),
 *  now, onShow(n), onTick(n, on), onFolder(id, open)}. */
export function renderBuilds(host, opts) {
  const o = { studies: [], ticked: new Set(), workers: new Map(), open: new Set(), now: Date.now(), ...opts };
  const builds = o.builds || [];
  if (!builds.length) {
    host.innerHTML = `<div class="bl"><div class="bl-head"><span class="bl-title">Builds</span></div>`
      + `<p class="bl-none">No builds yet.</p></div>`;
    return;
  }
  const studyOf = (id) => (o.studies || []).find((s) => s.id === id) || null;
  const parts = listOrder(builds).map((it) => {
    if (it.build) return rowHtml(it.build, o);
    const s = studyOf(it.study), done = it.builds.filter((b) => b.status !== "building").length;
    const name = s ? s.name : "Study";
    const open = o.open.has(it.study) || it.builds.some((b) => b.number === o.shown);
    return `<details class="bl-study" data-study="${esc(it.study)}"${open ? " open" : ""}>`
      + `<summary><span class="bl-sname" title="${esc(`Study · ${cap(name)}`)}">Study · ${esc(cap(name))}</span>`
      + `<span class="bl-sdone">${done} of ${it.builds.length} done</span></summary>`
      + `<div class="bl-rows">${it.builds.map((b) => rowHtml(b, o)).join("")}</div></details>`;
  });
  host.innerHTML = `<div class="bl"><div class="bl-head"><span class="bl-title">Builds</span>`
    + `<span class="bl-count">${builds.length}</span></div><div class="bl-rows">${parts.join("")}</div></div>`;
  const tick = (el) => {
    const n = Number(el.dataset.tick), on = el.getAttribute("aria-checked") !== "true";
    el.setAttribute("aria-checked", String(on));
    if (o.onTick) o.onTick(n, on);
  };
  host.querySelectorAll(".bl-tick").forEach((el) => {
    el.addEventListener("click", (e) => { e.stopPropagation(); tick(el); });
    el.addEventListener("keydown", (e) => {
      if (e.key === " " || e.key === "Enter") { e.preventDefault(); e.stopPropagation(); tick(el); }
    });
  });
  host.querySelectorAll(".bl-row").forEach((row) => {
    const go = () => { if (o.onShow) o.onShow(Number(row.dataset.n)); };
    row.addEventListener("click", go);
    row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  });
  host.querySelectorAll(".bl-study").forEach((d) => {
    d.addEventListener("toggle", () => { if (o.onFolder) o.onFolder(d.dataset.study, d.open); });
  });
}
