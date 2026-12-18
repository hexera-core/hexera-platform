// Responsibility: Turn a mesh run's events into the run box's live line - what the row running now is
// doing, in plain words (choosing the engine, designing, meshing and what the mesher says it is doing,
// checking, the review), how far through the engine's own estimate says it is, a note when a row runs
// long, and how the run ended. Its steps are the box's rows (core/run_rows.js).
// Boundaries: a model the stage renderer feeds and reads (render/stage.js draws the line inside the row
// running now). It reads no prose to decide anything: an event's TYPE and lane say what happened; a note
// is only ever shown as it was said.
import { DESIGNS_IN, ROWS, STAGE_ROW } from "../core/run_rows.js";
import { durationWords } from "./check_progress.js";
import { asksWords } from "./outcome.js";

/* THE STEPS ARE THE RUN BOX'S ROWS (core/run_rows.js): the same for every route */
const STEPS = ROWS.map((r) => [r.key, r.doing, r.title]);
/* which lane opening starts which step: the one table, with the builder's lane opening on its design */
const LANE_STEP = Object.fromEntries(Object.entries(STAGE_ROW).map(([k, v]) => [k, k === DESIGNS_IN ? "design" : v]));
/* what the running line says while a lane inside a row is open, when that is more exact than the row's word */
const LANE_DOING = { executor: "Checking the mesh…",
                     classifier: "Checking the mesh…", reviewer: "Reviewing the mesh against your brief…" };
/* a step this long with no word from the run gets a note: it is still running, and the page will move */
const QUIET_NOTE_MS = 10 * 60 * 1000;
/* how long a step may run before its line says so - the mesh's own is the engine's measured time */
const SOFT_MS = { repair: 5 * 60e3, engine: 5 * 60e3, design: 5 * 60e3, review: 8 * 60e3 };

/** "1.2M", "850k", "4,200" - a count read at a glance (the server's cells_words). */
export function countWords(n) {
  const v = Math.round(Number(n) || 0);
  if (v >= 1e6) return `${(v / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
  if (v >= 1e4) return `${Math.round(v / 1000)}k`;
  return v.toLocaleString("en-GB");
}
/* the most commentary lines a run line keeps in view: the newest, the older ones scroll away */
const SAID_MAX = 6;
/** HOW FAR THROUGH, as a fraction of the engine's own estimate, kept on the stage info.
 *  It is FIRST set only when both numbers are on the wire: a count with no estimate says nothing
 *  about how far through a mesh is, so until an estimate arrives there is nothing to draw. After
 *  that it never falls - a count the mesher re-reads from its log can come back smaller, and a bar
 *  that twitches is worse than no bar at all - and it never leaves.
 *
 *  Past the estimate it holds at FULL. The backend drops `of` once the count passes it
 *  (contracts/mesh_progress), so a bar tied to the fraction would vanish at exactly the moment a
 *  user is watching hardest, which reads as a failure rather than as progress. Held at full it
 *  stops being a fraction and becomes a true statement - at or past what we expected, still
 *  working - and the words beside it carry the honest number ("2.9M cells so far"), so nothing is
 *  overclaimed. A full bar never means done: the step row and its tick say that.
 *
 *  A line with no count at all (a stage that does not count, "Finishing up") moves nothing: it is
 *  silence about the number, not news that the estimate has been passed. */
function advance(info) {
  const n = Number(info.n), of = Number(info.of);
  if (info.n == null || !Number.isFinite(n) || n < 0) return;
  if (!Number.isFinite(of) || of <= 0) { if (info.frac != null) info.frac = 1; return; }
  info.frac = Math.max(info.frac || 0, Math.min(1, n / of));
}
/* the most rows a step's receipt draws - the contract says at most 12, and this holds it to that */
const RECEIPT_MAX = 12;

export function createRunProgress(now = () => Date.now()) {
  let steps, attempt, waitingText, ended, meshInfo, lastEventAt, said, told, pre;
  function reset() {
    steps = STEPS.map(([key, doing, label]) => ({ key, doing, label, state: "todo", seconds: null, t0: null, receipt: null }));
    attempt = 1; waitingText = ""; ended = null; meshInfo = null; lastEventAt = 0; said = []; told = null; pre = null;
  }
  reset();
  const step = (k) => steps.find((s) => s.key === k);
  const idx = (k) => steps.findIndex((s) => s.key === k);

  function finish(s, at) {
    if (s.state !== "active") return;
    s.state = "done"; s.seconds = Math.max(0, (at - s.t0) / 1000);
  }
  /** `key` starts now: every step before it that was open is done, and any it skipped is done too
   *  (a pinned engine opens no engine lane; an engine without a planner sends no design). */
  function start(key, at) {
    const i = idx(key);
    steps.forEach((s, j) => {
      if (j < i) { if (s.state === "active") finish(s, at); else if (s.state === "todo") s.state = "done"; }
      // a step run again (a second meshing pass) makes the steps after it to do again
      else if (j > i && s.state !== "todo") Object.assign(s, { state: "todo", seconds: null, t0: null, label: STEPS[j][2], receipt: null });
    });
    const s = steps[i];
    if (s.state === "active" || (key === "engine" && s.state === "done")) return s;
    Object.assign(s, { state: "active", t0: at, seconds: null });
    return s;
  }
  const touch = (at) => { lastEventAt = Math.max(lastEventAt, at); };

  return {
    reset,
    lane(agent, at) { touch(at); const k = LANE_STEP[agent]; if (!k) return;
      const s = start(k, at); s.doing = LANE_DOING[agent] || STEPS[idx(k)][1]; },
    waiting(text) { waitingText = text || ""; },
    /** the engine lane's own words: "Mesh engine: cfMesh - it did best in our lab on shapes like this one" */
    engine(text, at) {
      // it names the engine and starts nothing: which step runs is the rows' to say (render/stage.js, lane)
      touch(at); const s = step("engine");
      if (/^Mesh engine:/.test(String(text || ""))) { s.label = String(text).trim(); s.engine = true; }
    },
    plan(summary, at) {
      touch(at); const s = start("design", at);
      if (summary) s.label = "Plan: " + summary;
      finish(s, at);
    },
    meshing(engine, budgetS, history, at) {
      touch(at); start("build", at).doing = "Meshing on the cloud mesher…";
      const e = step("engine"); if (!e.engine && engine) e.label = "Mesh engine: " + engine;
      meshInfo = { budget: Number(budgetS) || 0, typical: (history && history.typical_s) || 0, stage: "" };
      // the machine was said just before the mesher started: it is what the mesh is doing first
      if (told) Object.assign(meshInfo, told);
    },
    /** the mesher's own label - used only for a run that does not narrate (an older worker):
     *  a narrated run says the same thing in the user's words, and its label can name a tool */
    meshStage(label, at) { touch(at); if (meshInfo && !meshInfo.narrated) meshInfo.stage = String(label || ""); },
    /** a narration event (contracts/narration): a commentary line, or what the mesh is doing now */
    narrate(ev, at) {
      touch(at);
      const text = String(ev.text || "").trim();
      if (!text) return;
      if (ev.kind === "say") {
        if (!said.includes(text)) { said.push(text); if (said.length > SAID_MAX) said.shift(); }
        return;
      }
      // a heartbeat re-says the stage already in view: it only adds its note, the stage and count stay
      const info = /^Still /.test(text) ? { narrated: true, beat: text }
        : { narrated: true, kind: String(ev.kind || ""), stage: text, n: ev.n, of: ev.of, unit: ev.unit || "", beat: "" };
      // before the mesher runs: the machine waits for the mesh; any other work (measuring, planning)
      // is what the step running now is doing
      if (!meshInfo && ev.kind !== "machine" && !/^Still /.test(text)) { pre = { kind: info.kind, stage: text, at }; return; }
      // `told` outlives a mesh (it is what the machine said before one started), so no fraction is
      // ever parked on it: a rebuild must start with an empty bar, not inherit the last one's.
      if (!meshInfo) { told = { ...(told || {}), ...info, frac: undefined }; return; }
      Object.assign(meshInfo, info);
      advance(meshInfo);
    },
    /** THE RECEIPT for a step: the durable rows that phase decided, as the backend published them
     *  (`{type:"receipt", stage, title, rows:[{label, value, why?}]}`). Nothing is summarised,
     *  reworded or computed here - the rows are shown as they were said, capped at RECEIPT_MAX so a
     *  runaway publisher cannot bury the line. A receipt for a stage this build has no step for is
     *  dropped, the same way an unknown event type is. */
    receipt(ev, at) {
      touch(at);
      const s = step(LANE_STEP[String((ev && ev.stage) || "")] || "");
      if (!s) return;
      const rows = ((ev && ev.rows) || [])
        .filter((r) => r && typeof r === "object")
        .slice(0, RECEIPT_MAX)
        .map((r) => ({ label: String(r.label == null ? "" : r.label),
                       value: String(r.value == null ? "" : r.value),
                       why: r.why == null ? "" : String(r.why) }));
      if (!rows.length) return;
      s.receipt = { title: String((ev && ev.title) || "Receipt"), rows };
    },
    meshed(cells, at) {
      touch(at); const s = step("build");
      if (s.state !== "active") start("build", at);
      if (cells) s.label = "Meshed - " + cells;
      finish(s, at); meshInfo = null;
    },
    verdict(ok, at) {
      touch(at); const s = step("review");
      if (s.state !== "active") start("review", at);
      s.label = ok ? "Review passed" : "Review asked for changes";
      finish(s, at);
    },
    /** a rebuild: the plan, the mesh and the checks run again; the engine and the repair check stand */
    attempt(n, at) {
      touch(at);
      if (!(n > attempt)) return;
      attempt = n;
      steps.forEach((s) => { if (s.key !== "engine") Object.assign(s, { state: "todo", seconds: null, t0: null, label: STEPS[idx(s.key)][2], receipt: null }); });
      meshInfo = null;
    },
    final(data, at) {
      const failed = !data.pass && !data.cancelled;
      steps.forEach((s) => {
        if (s.state === "active") { if (failed) { s.state = "failed"; s.seconds = (at - s.t0) / 1000; } else finish(s, at); }
      });
      ended = { pass: !!data.pass, cancelled: !!data.cancelled, concerns: !!data.concerns, notes: !!data.notes,
                asks: data.asks ? (asksWords(data.asks) || "something you asked for was not met") : "",
                total: data.totalMs != null ? data.totalMs / 1000 : null };
    },
    /** The commentary said so far, oldest first. */
    said() { return said.slice(); },
    /** The line as check_progress draws it. */
    view() {
      const t = now();
      const shown = steps.map((s) => ({ key: s.key, doing: s.doing, label: s.label, state: s.state,
        seconds: s.state === "active" ? null : s.seconds, receipt: s.receipt || null }));
      const prefix = attempt > 1 ? `Attempt ${attempt}: ` : "";
      if (ended) {
        const total = ended.total;
        const took = total != null ? ` in ${durationWords(total)}` : "";
        // WORD-tmp1: "Mesh ready in 9 min, but 1 of the 3 things you asked for was not met"
        if (ended.pass && ended.asks && !ended.concerns) return { state: "done", live: false, steps: shown,
          current: `Mesh ready${took}, but ${ended.asks}` };
        if (ended.pass) return { state: "done", live: false, steps: shown,
          current: (ended.concerns ? "Mesh delivered with concerns" : ended.notes ? "Mesh ready, with notes" : "Mesh ready")
            + took };
        if (ended.cancelled) return { state: "failed", live: false, steps: shown, current: "Run cancelled.",
          advice: "", can_retry: false };
        const at = steps.find((s) => s.state === "failed");
        return { state: "failed", live: false, steps: shown,
          current: at ? `Stopped while ${at.doing.replace(/…$/, "").replace(/^./, (c) => c.toLowerCase())}.` : "The run ended without a mesh.",
          advice: "Tell me what to change, or run it again.", can_retry: false };
      }
      const active = steps.find((s) => s.state === "active");
      if (!active) {
        const started = steps.some((s) => s.state !== "todo");
        // WORK SAID SINCE THE LAST STEP ENDED (a shell run meshing its faces before any mesher event, 8 Dec): that is
        // what the run is doing - never "Still getting the next step ready" for the 25 minutes it meshed
        const endedAt = Math.max(0, ...steps.filter((s) => s.t0 != null && s.seconds != null).map((s) => s.t0 + s.seconds * 1000));
        if (started && pre && pre.at >= endedAt) {
          return { state: "running", live: true, steps: shown, current: `${prefix}${pre.stage}…`, note: "",
                   elapsed_s: Math.max(0, (t - pre.at) / 1000), kind: pre.kind, progress: null, detail: "" };
        }
        // the wait for a machine is said once: as the line itself, with its upper bound when the server sent one
        return { state: "queued", live: true, steps: shown,
          current: started ? prefix + "Getting the next step ready…" : waitingText || "Waiting for a mesh machine to start…",
          note: "", elapsed_s: null };
      }
      const elapsed = Math.max(0, (t - active.t0) / 1000);
      let current = prefix + active.doing, note = "", limit = "";
      let kind = "", progress = null, detail = "";
      if (active.key !== "build" && pre && pre.at >= active.t0) {
        kind = pre.kind; current = `${prefix}${pre.stage}…`;
      }
      if (active.key === "build" && meshInfo && meshInfo.narrated) {
        kind = meshInfo.kind || "fill";
        // an estimate is "about" (cells, elements); a count of known things is exact ("140 of 227 faces")
        const about = !meshInfo.unit || /^(cells|elements)$/.test(meshInfo.unit) ? "about " : "";
        const count = meshInfo.n != null && meshInfo.of ? ` · ${countWords(meshInfo.n)} of ${about}${countWords(meshInfo.of)}${meshInfo.unit ? " " + meshInfo.unit : ""}`
          : meshInfo.n != null ? ` · ${countWords(meshInfo.n)}${meshInfo.unit ? " " + meshInfo.unit : ""} so far` : "";
        current = `${prefix}${meshInfo.stage || "Meshing your part"}${count}…`;
        // the count alone, for a box that lists the mesher's steps above the line (render/stage.js)
        detail = count.replace(/^ · /, "");
        // once this mesh has had an estimate, it keeps its bar for the rest of the mesh (advance):
        // a heartbeat holds it, a stage with no count holds it, and the estimate being passed
        // pins it at full. It starts again at nothing with the next mesh.
        if (meshInfo.frac != null) progress = meshInfo.frac;
        if (meshInfo.beat) note = meshInfo.beat + ". This updates when it moves.";
        // EVERY ONE OF A COUNT OF KNOWN THINGS DONE ("42 of 42 faces") while the mesher goes on: that is not progress
        // to show, and "Still meshing the faces" is no longer true (S05-01: a full bar for seven minutes, read as an
        // error). The line says the count is done and the mesh is being finished; no bar, no heartbeat.
        if (!about && meshInfo.n != null && Number(meshInfo.of) > 0 && Number(meshInfo.n) >= Number(meshInfo.of)) {
          current = `${prefix}All ${countWords(meshInfo.of)} ${meshInfo.unit || "parts"} meshed - finishing the mesh…`;
          detail = ""; progress = null; note = "";
        }
      }
      if (active.key === "build" && meshInfo) {
        if (meshInfo.stage && !meshInfo.narrated) current = `${prefix}Meshing on the cloud mesher - ${meshInfo.stage}…`;
        const typ = meshInfo.typical, cap = meshInfo.budget;
        if (cap && elapsed >= cap) note = "Past its time limit - it stops by itself.";
        else if (cap && elapsed >= 0.8 * cap) note = `If it's still going at ${durationWords(cap)}, it stops by itself.`;
        else if (typ && elapsed > typ) note = `Taking longer than similar runs (usually about ${durationWords(typ)}).`;
        // with no similar runs to go by nothing is said about time until the run nears its limit (A17: "No similar
        // runs yet · Time limit 69 min" meant nothing to a user) - the 80% line above says the limit when it matters
      } else if (SOFT_MS[active.key] && elapsed * 1000 > SOFT_MS[active.key]) {
        note = `Past ${durationWords(SOFT_MS[active.key] / 1000)} - still running.`;
      }
      if (!note && lastEventAt && t - lastEventAt > QUIET_NOTE_MS && active.key !== "build") {
        note = `No news for ${durationWords(QUIET_NOTE_MS / 1000)}. Still running; this updates when it moves.`;
      }
      return { state: "running", live: true, steps: shown, current, note: note || limit, elapsed_s: elapsed,
               slow: note ? "yes" : undefined, kind, progress, detail };
    },
  };
}
