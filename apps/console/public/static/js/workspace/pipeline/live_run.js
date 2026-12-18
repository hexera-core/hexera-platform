// Responsibility: Read the run on the page as the run box itself has it - its steps in their order, each with its state,
//                 its time, what it says and what it is doing now - so the Pipeline and the run box can never disagree.
// Boundaries: it reads the run box's rows (render/stage.js, handed in) and works nothing out again: no event is read here
//             and no time is measured. It draws nothing. A step the run box hides is not here.
import { ROWS } from "../../core/run_rows.js";

const words = (el) => (el ? String(el.textContent || "").replace(/\s+/g, " ").trim() : "");
const shown = (el) => !!el && !el.closest("[hidden]");

/** "Fixed a thin gap — problem 2 of 12" -> {n: 2, text: "Fixed a thin gap"}; a line about no one problem -> null. */
function problemLine(text) {
  const m = /^(.*?)\s+[—-]\s+problem (\d+) of \d+$/.exec(text);
  return m ? { n: Number(m[2]), text: m[1] } : null;
}

/** The problems the repair has taken up so far, each with the last word said about it, from the repair's own lines. */
function problemsOf(row) {
  const by = new Map();
  for (const el of row.body ? row.body.querySelectorAll(".e-info") : []) {
    const p = problemLine(words(el));
    if (p) by.set(p.n, p);
  }
  return [...by.values()].sort((a, b) => a.n - b.n);
}

function rowState(row) {
  if (row.state === "todo") return "todo";
  if (row.state === "active" && !row.reviewed) return "active";
  const c = row.dot && row.dot.classList;
  for (const k of ["bad", "back", "warn", "nomesh", "ended", "skip"]) if (c && c.contains(k)) return k;
  return "done";
}

function stepOf(key, row) {
  const said = row.saidEl, nowEl = [...row.el.querySelectorAll(".rr-now")].find(shown) || null;
  const bar = nowEl && nowEl.parentElement.querySelector(".rr-bar"), fill = bar && bar.querySelector("i");
  const width = fill ? parseFloat(fill.style.width) : NaN;
  return {
    key, title: words(row.el.querySelector(".nm")), state: rowState(row), time: words(row.dur), skipped: !!row.skipped,
    doing: words(nowEl), moving: !!(bar && bar.classList.contains("moving")), pct: Number.isFinite(width) ? width : null,
    // what the row says in view, line by line; the build's own steps apart, and nothing folded away
    facts: said ? [...said.querySelectorAll("p, li")].filter((e) => !e.closest(".rr-steps, .rr-pics-slot")
      && !e.matches(".rr-more, .rr-count") && shown(e)).map(words).filter(Boolean) : [],
    steps: said ? [...said.querySelectorAll(".rr-steps > li")].map((e) => ({ name: words(e.querySelector(".rs-t")),
      time: words(e.querySelector(".rs-d")), state: e.classList.contains("now") ? "active"
        : e.classList.contains("bad") ? "bad" : e.classList.contains("skip") ? "skip" : "done" })) : [],
  };
}

/** The run as the run box has it: {steps, repair, ended, waiting, started}, or null when no run box is drawn. `repair`
 *  is the CAD check's own step with its counts and its problems, or null when the run box has no row for it. */
export function readRun(stage) {
  const rows = stage && stage.rows;
  if (!rows || !stage.proc) return null;
  const row = stage._rr || rows.repair || null;
  const only = !!stage._repairOnly;
  const steps = only ? [] : ROWS.map((r) => r.key).filter((k) => k !== "repair" && rows[k]).map((k) => stepOf(k, rows[k]));
  const num = (v) => (Number.isFinite(v) ? v : null);
  const repair = row ? { ...stepOf("repair", row), total: num(row.total), fixed: num(row.fixed), problems: problemsOf(row),
                         worked: !!stage._rr, prep: !!row.prep } : null;
  return { steps, repair, ended: !!stage._ended, waiting: stage.proc.classList.contains("r-review"), only,
           started: [...steps, ...(repair ? [repair] : [])].some((s) => s.state !== "todo") };
}
