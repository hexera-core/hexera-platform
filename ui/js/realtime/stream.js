// Responsibility: Own the realtime boundary - socket lifecycle, reconnection, the replay cursor and polling.
// Owns: every timer and every socket on the page.
// Boundaries: it renders nothing and does nothing until start() is called; events go to injected callbacks.

/* THE realtime boundary: socket lifecycle, reconnection, the replay cursor, and status polling.
 *
 * It owns every timer and every socket. It does NOT own the application's startup, which is
 * what it used to do - `UI.mount()`, `checkHealth()` and the whole deep-link handler ran at
 * import time from this file, so importing the transport booted the app. Startup now lives in
 * main.js and this module does nothing until `start()` is called.
 *
 * It also renders nothing. Events go to the `onEvent` callback the caller installs; the
 * terminal result goes to `onTerminal`. That is what lets the same transport serve the live
 * page and a replay with no branching inside it.
 */
import { getJob, streamUrl, wsTicket } from "../api/endpoints.js";
import { get as getState, isTerminal, set as setState } from "../core/state.js";

const BACKOFF_MIN = 1000, BACKOFF_MAX = 30000;
const POLL_FAST_MS = 5000, POLL_SLOW_MS = 15000, POLL_SLOW_AFTER = 120;
const REPLAY_TIMEOUT_MS = 25000;
/* WHEN THE LIVE STREAM IS CALLED DOWN: this many attempts in a row that never opened. Two is
   about three seconds of backoff - long enough that one blip says nothing, short enough that a
   page whose socket cannot open at all says so before the user wonders why nothing moves. */
const STREAM_TROUBLE_AFTER = 2;

let socket = null;
/* ONE SOCKET PER JOB PAGE (live walk 3 Dec: a run page held six, each replaying the whole log). A socket belongs to
   the attachment that opened it: `stop()` starts a new one, and a socket of an older attachment - closed by us, or
   still waiting on its ticket when the page moved on - neither reconnects, nor delivers, nor opens at all. */
let attachment = 0;
let reconnectTimer = null;
let pollTimer = null;
let backoff = BACKOFF_MIN;
let cursor = 0;             // last seq RENDERED - handed back on reconnect
let pollCount = 0;
let pollFails = 0;
let lastWasClosing = false; // the last event this attachment drew ended the stream
let failedConnects = 0;     // attempts in a row that never opened
let streamDown = false;     // announced to the page through onStreamTrouble
let sinks = { onEvent() {}, onTerminal() {}, onStatus() {}, onPollTrouble() {}, onPollRecovered() {},
  onStreamTrouble() {}, onStreamRecovered() {} };

export function configure(s) { sinks = { ...sinks, ...s }; }

/** The last event seq this page rendered - where a catch-up replay starts from. */
export function lastSeq() { return cursor; }

/* THE STREAM'S OWN HEALTH, said to the page. The poller keeps the run's status honest on its own,
   so a socket that cannot open is not a stuck run - but without a word the page showed "Generating
   mesh" with no steps under it for the whole run, which reads exactly like one. */
function noteFailedConnect() {
  failedConnects++;
  if (!streamDown && failedConnects >= STREAM_TROUBLE_AFTER && !isTerminal()) {
    streamDown = true;
    sinks.onStreamTrouble();
  }
}

function noteOpened() {
  failedConnects = 0;
  if (streamDown) {
    streamDown = false;
    sinks.onStreamRecovered();
  }
}

/** Everything this module owns, released. Safe to call when nothing is running. */
function stop() {
  attachment++;
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  if (socket) { try { socket.close(); } catch { /* already gone */ } socket = null; }
}

/** How many sockets this module holds open or opening for the live stream: 0 or 1 (a test reads it). */
export function liveSockets() { return socket && socket.readyState <= 1 ? 1 : 0; }

/** Attach to a job. `since` 0 makes the server replay the whole log before going live, which
 *  is what a page reload during a long run needs; omitting it starts from now. Whatever the
 *  previous attachment held is released first and never comes back (see `attachment`). */
export function start(since) {
  stop();
  setState.jobStatus("");
  pollCount = 0; pollFails = 0;
  failedConnects = 0; streamDown = false; lastWasClosing = false;
  backoff = BACKOFF_MIN;
  cursor = since || 0;
  connect();
  pollTimer = setInterval(poll, POLL_FAST_MS);
  // The first status answers "has a worker picked this up yet?" - a job that will wait minutes
  // for the fleet to wake should say so now, not after the first interval elapses.
  poll();
}

async function connect() {
  const jobId = getState.jobId();
  if (!jobId) return;
  const mine = attachment;
  const ticket = await wsTicket(jobId);
  // the page moved on (another run, or the same one attached again) while the ticket was asked for
  if (mine !== attachment || getState.jobId() !== jobId) return;
  if (!ticket) { noteFailedConnect(); scheduleReconnect(); return; }
  // never a second live socket beside one still open or opening
  if (socket && socket.readyState <= 1) return;
  let opened = false;
  let ws;
  try {
    ws = new WebSocket(streamUrl(jobId, ticket, cursor));
  } catch (e) {
    console.error("WS failed:", e);
    noteFailedConnect();
    scheduleReconnect();
    return;
  }
  socket = ws;
  ws.onopen = () => { if (mine !== attachment) return; opened = true; backoff = BACKOFF_MIN; noteOpened(); };
  ws.onmessage = (e) => {
    if (mine !== attachment) return;        // an older attachment's socket says nothing to this page
    let ev;
    try { ev = JSON.parse(e.data); } catch (err) { console.error("bad event", err); return; }
    backoff = BACKOFF_MIN;
    // THE CURSOR. Every event carries a monotonic `seq`; we remember the last one we RENDERED
    // and hand it back on reconnect, so the server replays exactly what we missed. Without it,
    // a dropped socket punched a permanent hole in the timeline - pub/sub does not keep what
    // nobody was listening for. An event at or before the cursor was drawn already.
    if (ev.seq && ev.seq <= cursor) return;
    // the server repeats an ended run's closing (with no seq) to a socket that came back after it
    if (ev.type === "closing" && !ev.seq && lastWasClosing) return;
    if (ev.seq) cursor = ev.seq;
    lastWasClosing = ev.type === "closing";
    if (ev.type === "closing") setState.outcomeMessage(ev.text || "");
    sinks.onEvent(ev);
  };
  ws.onclose = () => {
    // a socket we closed ourselves (stop) is done; only this attachment's own drop reconnects
    if (mine !== attachment) return;
    if (socket === ws) socket = null;
    if (!opened) noteFailedConnect();
    // THE STREAM ENDED ON A CLOSING: ask for the run's status before coming back, so an ended run
    // opens no further socket. A run parked for review is not ended, and its stream resumes.
    if (lastWasClosing) {
      Promise.resolve(poll()).finally(() => { if (mine === attachment) scheduleReconnect(); });
      return;
    }
    scheduleReconnect();
  };
}

/* A mesh job runs for HOURS. This used to give up after five tries in fifteen seconds - and
   because the counter only reset when a message ARRIVED, a socket that dropped during a long,
   legitimately silent meshing phase burned all five attempts against a quiet channel and then
   never tried again: the timeline died while the job ran on. Cloud Run also severs any socket
   at 60 minutes, so on a long job a disconnect is a certainty, not an edge case. Retry for as
   long as the job is alive. */
function scheduleReconnect() {
  if (isTerminal()) return;
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => { reconnectTimer = null; connect(); }, backoff);
  backoff = Math.min(backoff * 2, BACKOFF_MAX);
}

/** Replay a finished run's event log, then resolve. `since=0` makes the server send the whole
 *  history and close; it renders exactly as if it had been watched live, because it is the
 *  same events through the same dispatch. `since` replays only what came after that seq - the
 *  catch-up for a live page whose stream dropped out. Resolves true when the log was read (its
 *  closing event arrived), false when the socket could not deliver it. */
export function replay(jobId, since = 0) {
  return new Promise(async (resolve) => {
    const ticket = await wsTicket(jobId);
    if (!ticket) return resolve(false);
    let w;
    try { w = new WebSocket(streamUrl(jobId, ticket, since)); } catch { return resolve(false); }
    let settled = false;
    let complete = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      clearTimeout(t);
      try { w.close(); } catch { /* already closed */ }
      resolve(complete);
    };
    const t = setTimeout(finish, REPLAY_TIMEOUT_MS);   // never wait on a dead socket
    w.onmessage = (e) => {
      // the page has moved on to another run: this one's log must not land on that run's stage
      if (getState.jobId() !== jobId) { finish(); return; }
      let ev;
      try { ev = JSON.parse(e.data); } catch (err) { console.error("bad event", err); return; }
      // THE LAST CLOSING IS THE RUN'S. A run that parked for review and was re-run has two in its log; the server
      // sends history through the last one and then closes the socket, which is what ends the replay here (onclose).
      // Stopping at the first closing showed the park's "waiting for your review" over a delivered repair.
      if (ev.type === "closing") {
        setState.outcomeMessage(ev.text || getState.outcomeMessage());
        complete = true;
        return;
      }
      sinks.onEvent(ev);
    };
    w.onclose = finish;
    w.onerror = finish;
  });
}

/* A full-aircraft snappy run legitimately takes HOURS. An old 2-hour cap made the UI silently
   stop updating mid-run, which reads as a hang. Poll until the job actually reaches a terminal
   state; back off to keep it cheap. */
async function poll() {
  const jobId = getState.jobId();
  if (!jobId) return;
  pollCount++;
  if (pollCount === POLL_SLOW_AFTER) {
    clearInterval(pollTimer);
    pollTimer = setInterval(poll, POLL_SLOW_MS);
  }
  let job;
  try {
    job = await getJob(jobId, { throwOnError: false });
  } catch (e) {
    // the client already surfaced offline/401; on a 401 mid-run, stop hammering
    if (e && e.status === 401 && getState.jobId() === jobId) { clearInterval(pollTimer); pollTimer = null; }
    return;
  }
  // A STALE ANSWER. The page may have moved on to another run while this request was in flight;
  // an answer about the old run must not become the new run's status, stop the new run's polling,
  // or announce the old run's end over the new one (which would re-offer "run again" mid-run).
  if (getState.jobId() !== jobId) return;
  if (!job) {
    // a transient 5xx is normal on a busy backend; only complain if it PERSISTS, so the user
    // is not left staring at a frozen timeline wondering whether it died
    if (++pollFails >= 6) sinks.onPollTrouble();
    return;
  }
  pollFails = 0;
  sinks.onPollRecovered();
  // the end was announced already (two status reads in flight at once): once is the rule
  if (isTerminal()) return;
  setState.jobStatus(job.status);
  // every poll reports the durable status; the application decides what the header says
  sinks.onStatus(job);
  if (isTerminal()) {
    clearInterval(pollTimer); pollTimer = null;
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    setTimeout(() => socket && socket.close(), 1500);
    // `streamDown`: the live steps never reached this page (or stopped reaching it), so the page
    // still owes the user the run's log before its result.
    sinks.onTerminal(job, { streamDown });
  }
}

/** The shape the result card is built from - derived here so the live poller and the deep
 *  link cannot disagree about what a finished job looks like. Pure. */
export function terminalResult(job, outcomeText) {
  return {
    pass: job.status === "succeeded",
    // the owner's own ending: no verdict was reached, and the reason they gave travels with it
    cancelled: job.status === "cancelled",
    cancelReason: job.cancel_reason || "",
    attempts: job.current_attempt || 0,
    // when the job was created and when it ended, by the server's clock: the run's timer stops
    // there, however late the page heard about it - or however long after it reloaded
    createdAt: job.created_at || "",
    endedAt: job.ended_at || "",
    // how many times the run was started again on another machine after one was lost: the time is the whole run's,
    // and the panel says why it is long ("47 min 59 s · restarted once"); 0 when the API does not say
    restarts: Number(job.restarts) || 0,
    text: outcomeText,
    // `id` lets a Download click ask for a fresh link (render/download.js); `url` is the link
    // signed when this job was read, kept for a middle-click and as the fallback
    files: (job.artifacts || []).map((a) => ({
      id: a.id, type: a.artifact_type, label: a.label, size: a.size_bytes, url: a.download_url,
    })),
    meshAvailable: !!job.mesh_available,
    verdict: job.reviewer_verdict || "",
    findings: job.reviewer_findings || [],
    reasoning: job.reviewer_reasoning || "",
    // what the review came to, said by the API: a delivered mesh whose review left points open is
    // "delivered_with_concerns" - never shown as a pass - and carries those points
    reviewOutcome: job.review_outcome || "",
    concerns: job.review_concerns || [],
    // WORD-tmp1: the things the user typed that the mesh did not meet, counted once by the server ({missed, total})
    asks: job.review_asks || null,
    // the AI reviewer's notes, each labelled "Reviewer note" - shown, never a verdict
    notes: job.review_notes || [],
    // A CHANGE RUN's answer per mark ({ordinal, where, asked, status, said, measured, why_not}): rung on the new mesh
    // (viewer/changes.js). Read where the server serves it; null on every other run.
    markResults: Array.isArray(job.mark_results) ? job.mark_results
      : (job.result && Array.isArray(job.result.mark_results) ? job.result.mark_results : null),
    // THE CAD REPAIR, typed (contract RepairResultV5): shown whenever a repair ran, beside the mesh or as the result
    repair: repairOf(job),
    // the conversation the run came from: its checked part is what the repair view draws when it has nothing newer
    sessionId: job.session_id || "",
    // RESULT-8: the run this change was made from: "Before | After" reads its mesh, after a reload too
    changedFrom: job.changed_from || "",
  };
}

/** The job's repair section with its choice filled in, or null when no repair ran (a "Mesh only" run, an older run).
 *  The choice is the repair's own when it says one, else the job's `repair_goal`. */
export function repairOf(job) {
  const r = job && (job.repair || job.repair_result);
  if (!r || typeof r !== "object") return null;
  return { ...r, choice: r.choice || job.repair_goal || "meshing", problems: Array.isArray(r.problems) ? r.problems : [] };
}
