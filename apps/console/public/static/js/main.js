// Responsibility: Compose the modules and start the page - the only script index.html loads.
// Owns: every wire between modules, so none of them needs to know about another.
// Boundaries: nothing runs until the browser loads this file; startup lives here and nowhere else.

/* THE LIVE ENTRYPOINT. Composition and startup, and nothing else.
 *
 * Every wire between modules is made here, in one readable place: which renderer the event
 * dispatch drives, where the HTTP layer reports offline and 401, what "a run finished" means,
 * what "start a new run" means. The modules below it know none of that about each other.
 *
 * Startup used to be spread through the transport layer - importing stream.js mounted the
 * stage, checked API health and ran the deep-link handler. Nothing here runs until the browser
 * loads this module, and this module is the only thing index.html loads.
 */
import { apiFetch, setNotifier, useIdentity } from "./api/client.js";
import { cancelJob, finalizePartMatches, getChatHistory, getJob, getPartMatches, getPartModel,
  getPartPicture, pickPartMatch } from "./api/endpoints.js";
import { dispatch, resultSurface } from "./core/events.js";
import { beginRun, get as getState, isTerminalStatus, set as setState, waitingCopy }
  from "./core/state.js";
import { CheckProgress } from "./render/check_progress.js";
import { Notice } from "./render/notice.js";
import { openRepairPanel, openRepairResult } from "./render/repair.js";
import { Stage, closeLightbox, openLightbox, setCancelHandler, setPlanCostHandler, setResultHandler }
  from "./render/stage.js";
import { configure as configureStream, lastSeq, replay, start as startStream, terminalResult }
  from "./realtime/stream.js";
import { confirmCancel } from "./shell/cancel.js";
import { browseForPart, configureComposer, continueSession, disableInput, enableInput, holdForRun, mountComposer, reopenStage, resumeEngineerReply,
  REPAIR_GOING, REVIEW_WAITING, RUN_GOING, offerNewRun, planAfterModel, promptForRun, resumeSession, say,
  setPlaceholder, showRunFile, waitForPart }
  from "./shell/composer.js";
import { intakeOrder, runOrder } from "./core/conversation.js";
import { refreshHealth } from "./shell/settings.js";
import { mountSettings } from "./shell/appearance.js";
import { adoptChange, configureDispute, revisionEnded, revisionOf } from "./viewer/dispute.js";
import { offerReview, openParked } from "./review/review.js";
import { openGeometryStage } from "./viewer/geometry_stage.js";
import { dropPartsHost, partsHost, runStarted } from "./viewer/intake_view.js";
import { openStart, startSays } from "./viewer/start_view.js";
import { mountPartsView } from "./viewer/parts_view.js";
import { keepMarks } from "./viewer/face_pick.js";
import { savedUp } from "./viewer/view_controls.js";
import { openViewer } from "./viewer/viewer.js";
import { onPush } from "./workspace/registry.js";

/* the HTTP layer's two shared failures, given a voice */
setNotifier({
  offline: () => Notice.hold("net",
    "You appear to be offline - reconnecting when your network returns.", "warn"),
  online: () => Notice.release("net"),
  unauthorized: () => Notice.hold("auth",
    "You are signed out, or this account cannot do that. Sign in again, then reload the page.", "error"),
  authorized: () => Notice.release("auth"),
});

/* one event interpretation path, live and replayed alike */
function onEvent(ev) {
  setState.laneCursor(dispatch(ev, Stage, getState.laneCursor()));
}

/* LIVE STEPS THAT CANNOT REACH THE PAGE. The run itself is fine - the poller still reads its
   status every few seconds and its result arrives the same way - so the page says what is missing
   and what still works, instead of a bare "Generating mesh" that looks stuck. */
const STREAM_DOWN_NOTICE = "Live steps are not reaching this page right now. The run keeps going "
  + "on the server: its status is checked every few seconds, and the steps are filled in when it "
  + "finishes. Reloading the page also brings them back.";
const STREAM_DOWN_SUB = "running · live steps unavailable, checking status every few seconds";
const STEPS_MISSING = "The step-by-step log could not be loaded on this page, so the steps above "
  + "are incomplete. The result below is the server's own. Reload the page to see the full log.";
let streamDown = false;

async function finishRun(job, { streamDown: missedSteps = false } = {}) {
  if (missedSteps) {
    // CATCH UP BEFORE THE RESULT: the log is complete once a job has ended, so one replay from the
    // last step this page drew fills the timeline in, in order, through the same dispatch.
    const run = getState.jobId();
    const read = await replay(run, lastSeq());
    // A NEW RUN STARTED WHILE THIS ONE WAS CATCHING UP ("Run again" is offered at once): the
    // stage is the new run's now, and this run's ending must not be drawn over it.
    if (getState.jobId() !== run) return;
    if (!read) Stage.chat("assistant", STEPS_MISSING);
  }
  Stage.final(terminalResult(job, getState.outcomeMessage()));
}

configureStream({
  onEvent,
  onTerminal(job, how) {
    streamDown = false;
    Notice.release("stream");
    finishRun(job, how);
    // ONLY THE CONVERSATION A RUN CAME FROM CAN RUN IT AGAIN. A run opened from a link has no
    // conversation on this page: with no session at all a message would go nowhere, so the box
    // stays closed and says what does work here - a new upload, which opens a new session. A
    // session a later upload opened is for OTHER geometry: its composer is its own conversation's
    // and is left exactly as it is, with no offer that would send "run again" to the wrong part.
    // A RUN'S OWN CONVERSATION ALWAYS TAKES THE NEXT WORD (Areen's propeller run, 15 Dec: a 14-minute run ended live
    // with the box locked on "Upload a new part", and only a reopen from Runs let him type). The page holds the run's
    // conversation whenever it knows it - the run was started here or reopened as that conversation's latest - even
    // when the page's own session was never set again (a reload or a reopen while the run was going).
    const own = getState.runSessionId();
    if (own && !getState.sessionId()) continueSession(own);
    const session = getState.sessionId();
    if (!session || session !== own) {
      if (!session) {
        disableInput();
        setPlaceholder(lockedPrompt());
      }
      return;
    }
    // THE RUN IS OVER, THE CONVERSATION IS NOT: the same session takes the next run on this
    // geometry - the same requirements again, or a change - and the composer says so.
    openForNext();
  },
  // WHILE THE JOB WAITS FOR A WORKER the header says so, with the backend's estimate; once a
  // worker has it the line empties and the live line and the timeline take over.
  // The run's clock follows the server's: it counts from when the job was created.
  onStatus: (job) => {
    Stage.waiting(waitingCopy(job), streamDown ? STREAM_DOWN_SUB : "");
    Stage.clock(job.created_at);
    // "Repair CAD only": the box is the repair's lane alone, from the first status on
    const repairOnly = (job.repair_goal || (job.repair || {}).choice) === "standalone";
    if (repairOnly) Stage.repairOnly();
    // ...and the closed chat box says what is going on: a repair, never "Generating the mesh…"; a run waiting for
    // review is not generating anything; and a run answered and running on says so again
    if (job.status === "pending_review") runPrompt(REVIEW_WAITING);
    else if (LIVE.includes(job.status)) runPrompt(repairOnly ? REPAIR_GOING : RUN_GOING);
    parkedRun(job);
  },
  onPollTrouble: () => Notice.hold("poll",
    "Having trouble reaching the server for status updates - still retrying.", "warn"),
  onPollRecovered: () => Notice.release("poll"),
  onStreamTrouble: () => {
    streamDown = true;
    // the header's sub-line follows on the next status poll, a few seconds away
    Notice.hold("stream", STREAM_DOWN_NOTICE, "warn");
  },
  onStreamRecovered: () => {
    streamDown = false;
    Notice.release("stream");
  },
});

/* A FINISHED RUN'S CONVERSATION TAKES THE NEXT WORD: a question about the mesh, a change, or the same run again. One
   wording, live and reopened alike (R-01). */
const NEXT_PROMPT = "Message Opus";
const NEW_SESSION_PROMPT = "Upload a new part to start again";
/* THE WORKSPACE (Areen, 18 Dec): a part's conversation is open whenever its run is on the page, so the box never locks
   on it; only a run with no conversation at all says where talking happens, and a new part starts from Projects or
   the composer's + - never "upload a new part" while he is still talking about this one */
const inWorkspace = () => !!globalThis.__hexeraWorkspacePackages;
const NO_CONVERSATION_PROMPT = "Open its part to talk about this run";
const lockedPrompt = () => (inWorkspace() ? NO_CONVERSATION_PROMPT : NEW_SESSION_PROMPT);
function openForNext() {
  enableInput();
  setPlaceholder(NEXT_PROMPT);
  offerNewRun();
}

/* THE CLOSED CHAT BOX SPEAKS FOR A RUN only when it is that run's box, still closed for it (composer.promptForRun): a
   box a later upload opened for another part belongs to that conversation and is never overwritten. */
const LIVE = ["pending", "queued", "running"];
function runPrompt(text) {
  if (getState.sessionId() !== getState.runSessionId()) return;
  promptForRun(text);
}

/* A RUN PARKED FOR REVIEW. The repair stopped on defects the rules were unsure about: the run
   page says how many and that nothing was changed without the engineer, and opens the review. The
   review's "Run it" resumes the SAME job, so the stream carries on from here. */
const _parkedShown = new Set();
function parkedRun(job) {
  if (!job) return;
  // the header follows the wait: "Waiting for your review" while parked, the running title again once answered
  Stage.awaitingReview(job.status === "pending_review", { live: LIVE.includes(job.status) });
  if (job.status !== "pending_review") return;
  const id = job.job_id || job.id || getState.jobId();
  if (_parkedShown.has(id)) return;
  _parkedShown.add(id);
  const opts = { onRun: (r) => { _parkedShown.delete(id); Stage.chat("assistant", r.said); },
    // the approved repair is gone: say so in the conversation and offer a fresh run, never start one
    // - offered only while this page still holds the run's own session: a later upload's chat is other geometry
    onLost: (r) => {
      if (r.said) Stage.chat("assistant", r.said);
      const session = getState.sessionId();
      if (session && session === getState.runSessionId()) offerNewRun();
    } };
  openParked(id, Stage.col(), opts).then((el) => { el?.querySelector("button")?.click(); });
}

/* what "a run finished" means: attach the viewer, or do not */
// NOTE-42: the plan card drawn again from the server once what the user typed is costed
setPlanCostHandler(() => planAfterModel(getState.sessionId()));
setResultHandler((data, anchor) => {
  const job = data.job || getState.jobId();
  if (!job) return;
  const surface = resultSurface(data);
  // A REVISION'S MESH TAKES THE REVISED ONE'S PLACE, on its camera; a revision that delivered no
  // mesh leaves the revised one where it is, usable again
  const replaces = revisionOf(job);
  revisionEnded(job);
  // "REPAIR CAD ONLY": the repaired part IS the result. It takes the stage the way a delivered mesh does, and there
  // is no mesh to open.
  if (data.repair && data.repair.choice === "standalone") {
    openRepairResult(job, anchor, data, { takeover: true });
    offerReview(job, anchor, { onRun: (r) => Stage.chat("assistant", r.said) });
    return;
  }
  if (surface === "mesh") {
    // THE RESULT SURFACE IS THE MESH: open it inline, with the deliverables and the
    // flag -> re-review controls attached to the thing they describe.
    openViewer(job, anchor,
      { metrics: { attempts: data.attempts, pass: true }, files: data.files || [],
        createdAt: data.createdAt, endedAt: data.endedAt, restarts: data.restarts || 0, outcome: data.reviewOutcome || "",
        concerns: data.reviewOutcome === "delivered_with_concerns" ? (data.concerns || []) : null,
        reasoning: data.reviewOutcome === "delivered_with_concerns" ? (data.reasoning || "") : "",
        // passed by the measured limits, with figures past a limit: listed as notes, as on the result screen
        withNotes: data.reviewOutcome === "passed_with_notes" || data.reviewOutcome === "asks_not_met"
          ? (data.concerns || []) : null,
        // WORD-tmp1: a typed ask the mesh did not meet is said as that, never as "Passed with notes."
        asks: data.reviewOutcome === "asks_not_met" ? (data.asks || { missed: 1, total: 0 }) : null,
        notes: data.notes || [], replaces });
  } else if (surface === "unreviewed") {
    openViewer(job, anchor,
      { metrics: { attempts: data.attempts, pass: false }, files: data.files || [],
        createdAt: data.createdAt, endedAt: data.endedAt,
        unreviewed: true, findings: data.findings || [], reasoning: data.reasoning || "", replaces });
  } else {
    // A TERMINAL failure - no valid mesh was ever produced. Any mesh file left in the workspace
    // is structurally INVALID; showing it as "your mesh" would be a lie, and the outcome message
    // has already explained what happened.
    //
    // BUT A REPAIR IS NOT THE MESH. If we fixed the customer's geometry on the way, that file is
    // a deliverable in its own right and it exists whatever the mesher went on to do - so it is
    // handed over here rather than withheld because a later stage failed.
    openRepairPanel(job, anchor, data);
    startSays("This run made no mesh.");   // in the empty view, when that is what is there
  }
  // REPAIR + MESH: the repair is shown as fully as the mesh, under the run, whatever the mesh came to (the failure
  // path above already drew it)
  if (data.repair && surface !== "none") {
    // beside the delivered mesh, as a "Repair" tab next to it (owner default 2026-11-26)
    openRepairResult(job, anchor, data, { tabWith: document.getElementById("viewer-" + job) });
  }
  // A QUIET WAY BACK to the defects the repair was unsure about, only when the run was delivered
  // and the server says it holds an offered review (it answers nothing otherwise).
  offerReview(job, anchor, { onRun: (r) => Stage.chat("assistant", r.said) });
});

/* what "start a new run" means: one definition, used by three callers. `origin` is the
   conversation the run belongs to: the page's own session for a run the chat started, the
   disputed run's conversation for a re-review. */
function attachJob(id, { replayHistory = false, message = "", origin = getState.sessionId(), change = false } = {}) {
  // THE INTAKE'S VIEWER GOES as the mesher starts: the run's own view takes over from here (in the workspace the
  // page stays as it was until that view arrives - intake_view.js runStarted)
  runStarted();
  if (message) Stage.chat("assistant", message);
  // THE CONVERSATION STAYS: the box joins it, under the message that started the run
  openBox(id, { sessionId: origin });
  // A CHANGE TO A DELIVERED MESH: its one progress box says that is what it is building
  if (change) Stage.changeRun();
  // WHERE THE RUN LIVES IN THE URL. The console routes runs at /runs/<id>; ui/index.html has no
  // routes and keeps the query string it has always used. Neither global set means the second
  // branch, which is today's behaviour byte for byte.
  try {
    const routed = globalThis.__HEXERA_ROUTED__;
    history.replaceState(null, "",
      routed ? "/runs/" + id : location.pathname + "?job=" + id);
  } catch { /* ignore */ }
  Stage.showCancel();
  // a change keeps the chat box's own words: the run's box and the line on the mesh already say what is going on
  holdForRun({ keepPrompt: change });
  startStream(replayHistory ? 0 : undefined);
}

/* THE PLAN'S PROCEED, at the card's foot: the same answer a typed yes gives, said in the chat */
const proceedPlan = () => say("Proceed");

/* WHERE A RUN'S BOX GOES - one definition, for a run started here, a run reloaded and an earlier run of the same
   conversation: at the end of what the conversation shows at that moment. A reload draws the stored conversation
   first, in the order core/conversation.js says, so the box lands where it did live. */
function openBox(id, { sessionId = null } = {}) {
  Stage.newRun();
  beginRun(id, { sessionId });
  Stage.ensureProc();
}

/* THE PARTS CHECKLIST under the notes: which parts the notes mean, and the user's fix for one phrase */
const briefParts = {
  get: () => getPartMatches(getState.sessionId()),
  pick: (phrase, parts) => pickPartMatch(getState.sessionId(), phrase, parts),
  picture: (name) => getPartPicture(getState.sessionId(), name),
  // the model in 3D, turned and picked on; the way up the user chose for this file's check
  model: () => getPartModel(getState.sessionId()),
  mount: (host, model, opts) => mountPartsView(host, model,
    { ...opts, upAxis: savedUp("session", getState.sessionId()) || "+z" }),
  // WHERE the model is drawn: the intake's one viewer, beside the conversation (never a second one in the card)
  host: () => partsHost(),
  drop: (el) => dropPartsHost(el),
  // Finalize notes: the parts the words name are read now
  finalize: () => finalizePartMatches(getState.sessionId()),
  // the faces the requirements hold: the sent faces' marks on the model follow them
  faces: (ids) => keepMarks(ids),
};

/* THE CONVERSATION IN THE ADDRESS: an upload's session is named in the URL (?session=<id>) until a run takes the
   address over, so a reload in the middle of the questionnaire reopens it where it stands (openSession) */
function rememberSession(id) {
  try { history.replaceState(null, "", location.pathname + "?session=" + encodeURIComponent(id)); } catch { /* ignore */ }
}

configureComposer({
  sessionStarted: (id) => rememberSession(id),
  notice: Notice,
  // the user's bubble is handed back: a refused send that carried files takes it away again
  chat: (role, text, extra) => Stage.chat(role, text, undefined, extra),
  pending: () => Stage.pending(),
  replyLater: (el) => Stage.replyLater(el),
  brief: (b) => Stage.brief(b, null, briefParts, proceedPlan),
  // a yes before Finalize notes: wait (a minute at most) for the reading the server started
  notesRead: async () => {
    const t0 = Date.now();
    while (Date.now() - t0 < 60e3) {
      let m = null;
      try { m = await getPartMatches(getState.sessionId()); } catch { /* try again */ }
      if (m && m.status !== "reading" && m.status !== "waiting") return;
      await new Promise((r) => setTimeout(r, 2000));
    }
  },
  // the buttons under an application question: what the mesh is for, an FEA part's analysis type
  choices: (list, pick) => Stage.choices(list, pick),
  onJobStarted: (id) => attachJob(id),
  // a change asked in the chat: its run's mesh takes the old one's place (what changed is told in the chat)
  onChangeStarted: (from, id, { sessionId } = {}) => adoptChange(from, id, { sessionId }),
  // THE GEOMETRY CHECK TAKES THE STAGE, the way a delivered mesh does: the part in 3D and ONE read-only panel
  // beside it (17 Dec) - the same screen every time; nothing else stands in for it
  geometryCheck: (sessionId, d, confirm, retry) => openGeometryStage(sessionId, d, confirm,
    { anchorEl: Stage.col(), retry }),
  // the check's live line, in the conversation while the part is checked
  checkProgress: (p, opts) => CheckProgress.show(Stage.col(), p, opts),
});

configureDispute({
  // A RE-REVIEW BELONGS TO THE DISPUTED RUN'S CONVERSATION, not to whatever session the page
  // holds now: a run opened by link, disputed after an upload of other geometry, has none, and
  // its "run again" must never reach that other geometry's session.
  // (a change names the conversation its run belongs to; when it does not, the disputed run's)
  onRerun: (id, message, disputedJobId, sessionId) => attachJob(id,
    { message, origin: sessionId || getState.runOrigin(disputedJobId), change: true }),
});

/* what "stop this run" means: ask first, then the API. The ending arrives through the stream and
   the poller like every other, so a cancelled run renders through the one terminal path. */
setCancelHandler(() => Stage.isChangeRun() ? stopChange() : confirmCancel(getState.jobId(),
  { onError: (msg) => Stage.chat("assistant", msg) }));

/* A CHANGE TO A DELIVERED MESH stops at once from its box's one "Cancel change": nothing is lost (the mesh it changes
   is still on screen, as it was), so there is no second question. */
async function stopChange() {
  const b = document.getElementById("proc-cancel");
  if (b) { b.disabled = true; b.textContent = "Cancelling…"; }
  try { await cancelJob(getState.jobId(), ""); }
  catch {
    Stage.chat("assistant", "I couldn't stop the change just now. Please try again in a moment.");
    if (b) { b.disabled = false; b.textContent = "Cancel change"; }
  }
}

/* global keyboard affordances */
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeLightbox();
});
// role="button" elements are not natively keyboard-operable - make Enter/Space activate them,
// so the header chips work without a mouse.
document.addEventListener("keydown", (e) => {
  const t = e.target;
  if ((e.key === "Enter" || e.key === " ") && t?.getAttribute?.("role") === "button") {
    e.preventDefault();
    t.click();
  }
});
document.getElementById("lb").addEventListener("click", closeLightbox);
// the browser's own signal - instant, no request needed
window.addEventListener("offline", () => Notice.hold("net",
  "You are offline - the run keeps going on the server; this page reconnects when your network returns.",
  "warn"));
window.addEventListener("online", () => { Notice.release("net"); refreshHealth(); });

/* boot */

/* THE WORKSPACE PACKAGES, LOADED: a stored conversation is drawn only once they are, so each message's cards, step
   lines and answers come out as their package draws them (a reload drew them before, as the frame's stand-in card) */
let _packages = Promise.resolve([]);
const packagesReady = () => _packages;
/* one that did not load: the page keeps its layout (it is the page's own markup) and says so, with the way on */
function packagesLost() {
  Notice.hold("packages", "Part of this page did not load. Reload it to try again.", "warn",
    { action: "Reload", onAction: () => location.reload() });
}

function bootLive() {
  Stage.mount();
  mountComposer();
  mountSettings();
  refreshHealth();
  // THE WORKSPACE (spec Part 5.2): a pushed card goes into the chat where the conversation is now, drawn by the package
  // that registered its kind; then every package that has landed plugs in (workspace/plugins.js)
  onPush("card", (msg) => { if (msg && msg.card) Stage.card(msg.card); });
  _packages = import("./workspace/plugins.js")
    .then((m) => m.loaded.then((names) => { if (m.failed.length) packagesLost(); return names; }))
    .catch((e) => { console.warn("workspace", e); packagesLost(); return []; });

  /* Deep link: /ui?job=<id>[&user=<owner>]
   *
   * ONE link, two jobs to do - a run can legitimately take hours and a user WILL reload the
   * page.
   *   still running -> re-attach to the live stream, replaying the history first
   *   finished      -> replay the whole run, then show the result and the mesh
   * The optional `user` parameter sets the identity for this page load; jobs are
   * owner-scoped. */
  const params = new URLSearchParams(location.search);
  // TWO WAYS TO NAME THE RUN, one meaning. The query string is the original contract and still
  // the only one ui/index.html uses; the global is how the console's /runs/<id> route hands the
  // id over without a redirect through a query string it would then have to clean up.
  const deepLinkJob = params.get("job") || globalThis.__HEXERA_BOOT_JOB__ || null;
  if (params.get("user")) useIdentity(params.get("user"));
  const deepLinkSession = params.get("session") || null;
  // ONE LAYOUT (Areen, 18 Dec): the page is painted as the workspace - the chat on the left, the empty view on the
  // right - whatever the address opens: a new part, a conversation read back, a run
  openStart({ run: !!deepLinkJob, onBrowse: browseForPart });
  if (deepLinkJob || deepLinkSession) startSays("Opening your part…");
  if (!deepLinkJob && deepLinkSession) { openSession(deepLinkSession); return; }
  if (!deepLinkJob) { waitForPart(); return; }
  openRun(deepLinkJob);
}

/* AN UNFINISHED CONVERSATION, REOPENED - a reload in the middle of the questionnaire. It draws the stored
   conversation in the one order core/conversation.js says, then hands the composer the open step (its buttons,
   the plan card) and the check to watch again. A conversation that already started a run opens as that run. */
async function openSession(sessionId) {
  Stage.clearEmpty();
  const [history] = await Promise.all([getChatHistory(sessionId), packagesReady()]);
  if (!history) {
    Stage.chat("assistant", "I could not open that conversation. The link may be wrong, or it may belong to another "
      + "account.");
    waitForPart();            // the page still takes a new part
    return;
  }
  if (history.job_id) { openRun(history.job_id); return; }
  for (const item of intakeOrder(history.messages)) Stage.chat(item.role, item.text, undefined, withSid(item, sessionId));
  resumeSession(sessionId, history);
  if (history.engineer_reply) resumeEngineerReply(sessionId, history.engineer_reply);
}

/* what a stored turn carried, with the conversation its files belong to (their thumbnails are fetched from it) */
function withSid(item, sid) {
  if (item.extra) return { ...item.extra, sid };
  // an Opus message with the workspace's additions (steps, cards, answered): the chat draws them with it
  return item.msg ? { msg: item.msg } : null;
}

/* A RUN OPENED BY LINK - a reload, or the run re-opened from the sidebar. It draws what the page showed live, in
   the same order: the conversation the run came from, up to the message that started it (an earlier run of the
   same conversation drawn finished, where it started), then this run's box, then - once it has ended - its result
   and what was said after it. */
async function openRun(runId) {
  Stage.clearEmpty();
  let job = null;
  try {
    job = await getJob(runId, { throwOnError: false });
  } catch { /* already reported by the HTTP boundary */ }
  if (!job) {
    startSays("");
    // ...with the way back to the runs list (P-37), where the console has one
    const said = Stage.chat("assistant", "I could not open that run. The link may be wrong, or the run may belong to "
      + "another account.");
    const txt = globalThis.__HEXERA_ROUTED__ && said && said.querySelector(".txt");
    if (txt) {
      const back = document.createElement("a");
      back.href = "/runs"; back.className = "back-link"; back.textContent = "Back to your runs";
      txt.appendChild(back);
    }
    return;
  }
  // THE QUESTIONS THE RUN ANSWERED. Intake ran against the session BEFORE the job existed, so the job's own event
  // log cannot replay it - it is served beside the job and read back here. A run that began without intake (or
  // whose session cannot be read) draws its box alone.
  const [history] = await Promise.all([job.session_id ? getChatHistory(job.session_id) : null, packagesReady()]);
  // THE CONVERSATION IS THIS PAGE'S AGAIN when the run is its latest: a finished run takes the next word as it did
  // live (R-01); an earlier run of it, or a run with no conversation, says a new upload is the way on
  // (in the workspace the run's conversation is the page's whenever it has one: an earlier run of it included, and a
  // history whose job_id came back empty - dev, 18 Dec: a finished run of the part's own conversation locked the box)
  // (the conversation's latest run is last_job_id: job_id goes null once a word is typed after a run ends)
  const lastRun = history ? String(history.last_job_id || history.job_id || "") : "";
  const latest = !!(job.session_id && history && (inWorkspace() || lastRun === String(runId)));
  for (const item of runOrder(history?.messages, runId)) {
    if (item.current) await showRun(runId, job, latest ? job.session_id : null);
    else if (item.run) await showPastRun(item.run);
    else Stage.chat(item.role, item.text, undefined, withSid(item, job.session_id));
  }
  // THE PLAN CARD THIS RUN WAS APPROVED WITH stays in the conversation, under its plan line, as it was live
  Stage.approvedCard(history?.brief, runId);
  // the conversation is the page's at once, the run still going included: a message sent while it runs goes to it,
  // and its end opens the box for the next word exactly as live (Areen's propeller run, 15 Dec)
  if (latest && (getState.jobId() === runId || inWorkspace())) continueSession(job.session_id);
  if (latest && history.engineer_reply) resumeEngineerReply(job.session_id, history.engineer_reply);
  // the part check Opus opened again after this run still waits: its stage opens, as it did live
  const next = () => { openForNext(); if (history.restage) reopenStage(job.session_id); };
  if (!isTerminalStatus(job.status) || getState.jobId() !== runId) {
    if (latest && getState.jobId() === runId) holdForRun();
    // an earlier run of the part, a later one of it drawn after: the conversation still takes the next word
    else if (latest && inWorkspace() && isTerminalStatus(job.status)) next();
    return;
  }
  if (latest) next();
  else { disableInput(); setPlaceholder(lockedPrompt()); }
}

/* THIS RUN, read back from the server rather than this page's memory: the file it meshes, how long it has been
   running - or ran, once it has ended - and its steps. */
async function showRun(runId, job, sessionId = null) {
  openBox(runId, { sessionId });
  setState.jobStatus(job.status);
  showRunFile(job.geometry_filename);
  Stage.clock(job.created_at, isTerminalStatus(job.status) ? job.ended_at : null);
  Stage.waiting(waitingCopy(job));
  if (isTerminalStatus(job.status)) {
    // REPLAY THE WHOLE RUN FIRST. A finished job still has its event log, and the point of
    // keeping one is that a user can see HOW they got their mesh, not just that they got it.
    if (!(await replay(runId))) Stage.chat("assistant", STEPS_MISSING);
    Stage.final(terminalResult(job, getState.outcomeMessage()));
    return;
  }
  // LIVE. since=0 makes the server replay the entire log, then go live - a reload used to
  // cost the user the history of their run; now it costs them nothing.
  startStream(0);
  startSays("Your mesh will show here.");
  Stage.showCancel();
  holdForRun();
}

/* AN EARLIER RUN OF THE SAME CONVERSATION, where it started: its box replayed and its ending, as they were drawn
   live before the next run began. One that cannot be read, or has not ended, is left out. */
async function showPastRun(runId) {
  let job = null;
  try { job = await getJob(runId, { throwOnError: false }); } catch { /* left out */ }
  if (!job || !isTerminalStatus(job.status)) return;
  openBox(runId);
  setState.jobStatus(job.status);
  Stage.clock(job.created_at, job.ended_at);
  if (!(await replay(runId))) Stage.chat("assistant", STEPS_MISSING);
  Stage.final(terminalResult(job, getState.outcomeMessage()));
}

bootLive();

export { apiFetch };   // re-exported so a console session can exercise the HTTP boundary
