// Responsibility: Carry the two answers to a delivered mesh - send a change to it, or accept it against a bar.
// Boundaries: it reports through one injected callback; what starting the new run means belongs to the entrypoint.

/* The two ways a user can answer a delivered mesh: send a change to it, or accept it against
 * a bar they state.
 *
 * Both were duplicated - `confirmDispute` lived in viewer.js and `acceptMesh` in review.js,
 * and each ended with the same six lines reaching into another module's state: reassigning
 * `jobId` and `_outcomeMsg`, clearing `UI.proc`, `UI.nodes`, `UI.tl` and `_liveCur`, then
 * calling `startPipeline`. Neither owned any of that.
 *
 * They now report through one injected `onRerun` callback. What "start the new run" means -
 * resetting the stage, moving the state, attaching the stream - belongs to the entrypoint that
 * composed those pieces, and is written once there instead of twice here.
 */
import { esc } from "../core/format.js";
import { disputeReview, requestChange } from "../api/endpoints.js";

let onRerun = () => {};
let say = () => {};
let tell = () => {};
/** Installed by the entrypoint: onRerun (newJobId, message, disputedJobId, sessionId?) -> void, say
 *  (text) -> void for Hexera's words in the chat, and tell (text) -> void for the user's own words there.
 *  The disputed run is named so the new one can
 *  belong to the same conversation - not to whatever the page holds. */
export function configureDispute({ onRerun: fn, say: s, tell: t } = {}) {
  onRerun = fn || (() => {});
  say = s || (() => {});
  tell = t || (() => {});
}

function modal(html) {
  const m = document.createElement("div");
  m.className = "v-modal";
  m.innerHTML = html;
  document.body.appendChild(m);
  // Escape closes it, and focus lands inside, so a keyboard user is not stranded behind it.
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const close = () => { document.removeEventListener("keydown", onKey); m.remove(); };
  document.addEventListener("keydown", onKey);
  m.querySelector("textarea, button")?.focus();
  return { el: m, close };
}

/** CASE A - SEND CHANGE: the marks and the words, sent from the result panel as they stand.
 *  What the user asked goes into the chat as their own message (`said`), and the back end answers in
 *  words, which the chat shows as Hexera's. When it started a new run, this mesh stays on screen with
 *  its marks, held as "being changed", and the run's one progress box (in the chat) is the only
 *  progress; its mesh then takes this one's place (the entrypoint's result handler), or, if it failed
 *  or was stopped, this mesh simply stays, free again. When no run started (a question back, a mark
 *  it could not place), the marks and the words stay so the person can adjust and send again.
 *  `marks` is what the new mesh rings when it arrives (viewer/changes.js). */
export async function sendChange(job, flags, comment, { busy = () => {}, said = "", marks = [] } = {}) {
  busy(true);
  if (said) tell(said);
  let d;
  try {
    d = await requestChange(job, { flags, comment });
  } catch {
    busy(false);
    say(SEND_FAILED);
    return;
  }
  // a second look at the same mesh comes back without words of its own: one plain line stands in
  say(d.reply || (d.job_id ? LOOK_AGAIN : ""));
  if (!d.job_id) { busy(false); return; }
  revisions.set(d.job_id, { from: job, busy, marks });
  busy(true, d.job_id);
  onRerun(d.job_id, "", job, d.session_id);
}

/* the Changes box of each delivered mesh on screen: job -> (faces) => {busy, marks} - so a change asked in the chat
   holds that mesh and rings its faces exactly as Send does (viewer/changes.js registers it) */
const boxes = new Map();
export function registerChangeBox(job, take) { boxes.set(String(job), take); }

/* THE SELECTION AS A DRAFT (14 Dec, one place to type): each delivered mesh's Selection panel registers what its
   picked places ask - {pending() -> n, words() -> "2 faces: finer", send(text) -> bool, live() -> bool}; the chat
   box reads the live one for its Send label and its one-line summary, and sends through it when a choice is made. */
const drafts = new Map();
const draftListeners = new Set();
export function registerDraft(job, api) { drafts.set(String(job), api); draftChanged(); }
/** The draft of the mesh on screen, or null. */
export function activeDraft() {
  let last = null;
  drafts.forEach((d, job) => { if (d.live()) last = d; else drafts.delete(job); });
  return last;
}
export function onDraft(fn) { draftListeners.add(fn); return () => draftListeners.delete(fn); }
export function draftChanged() { draftListeners.forEach((fn) => { try { fn(); } catch (e) { console.warn("draft listener", e); } }); }

/** CHAT-llm13: A CHANGE ASKED IN THE CHAT on delivered mesh `job` started run `newJob`: the same as Send's ending
 *  above - the mesh held as "being changed" with the faces it was sent on as its marks, the run's one progress box,
 *  the new mesh ringed where they were. With the mesh no longer on screen, the run still opens as a change. */
export function adoptChange(job, newJob, { faces = [], sessionId = null } = {}) {
  if (!job || !newJob || revisions.has(newJob)) return;
  const take = boxes.get(String(job));
  const held = take ? take(faces) : null;
  const busy = held ? held.busy : () => {};
  revisions.set(newJob, { from: job, busy, marks: held ? held.marks : [] });
  busy(true, newJob);
  onRerun(newJob, "", job, sessionId);
}

const LOOK_AGAIN = "I'll look again at the spots you marked, then rebuild the mesh.";
export const SEND_FAILED = "I couldn't send that change just now. Your marks and words are still here, so you can send it again.";

/* the new run's id -> the view it revises, its busy switch and the marks it was asked about */
const revisions = new Map();

/** The job a running revision revises, or null. */
export function revisionOf(job) { const r = revisions.get(job); return r ? r.from : null; }

/** The marks a running revision was asked about (to ring on its mesh), or []. */
export function revisionMarks(job) { const r = revisions.get(job); return r ? r.marks || [] : []; }

/** Kept for the entrypoint's event path: the step now lives in the run's one progress box only. */
export function revisionStep() {}

/** The new run ended. A delivered mesh has already taken the old view's place; otherwise the old
 *  view is free again, its marks and words where they were. */
export function revisionEnded(job) {
  const r = revisions.get(job);
  if (!r) return;
  revisions.delete(job);
  r.busy(false);
}

/** CASE B - the reviewer held it back, and the user states a bar it should be judged against.
 *  The SAME mesh is re-reviewed; validity is never overridden and it can still fail. */
export function acceptMesh(job, findings) {
  const { el: m, close } = modal(`<div class="box">
    <h3>Is this mesh good enough for your study?</h3>
    <div>It was held back on ${findings.length ? "<b>" + findings.map(esc).join("</b>, <b>") + "</b>" : "quality"}.
      Everything a solver needs to run it passed. Say why it is good enough for you: I'll check it
      again against what you say and deliver it if it holds up. It can still be held back.</div>
    <textarea id="v-acc-note" placeholder="e.g. Thinner layers at the wing root are fine: I only need the pressure on the surface."></textarea>
    <p class="v-acc-err" role="status" hidden></p>
    <div class="row2"><button class="v-btn" id="v-acc-cancel">Cancel</button>
      <button class="v-btn primary" id="v-acc-go" disabled>Check it against my reason</button></div></div>`);

  const ta = m.querySelector("#v-acc-note"), go = m.querySelector("#v-acc-go");
  ta.addEventListener("input", () => { go.disabled = !ta.value.trim(); });
  m.querySelector("#v-acc-cancel").onclick = close;
  go.onclick = async () => {
    go.disabled = true;
    try {
      const d = await disputeReview(job, { flags: [], comment: ta.value, mode: "accept" });
      close();
      document.getElementById("viewer-" + job)?.remove();
      onRerun(d.job_id,
        "Understood. I'll check the same mesh again against what you said, and deliver it if it holds up.",
        job);
    } catch {
      go.disabled = false;
      const err = m.querySelector(".v-acc-err");
      err.textContent = "That didn't go through. Please try again in a moment.";
      err.hidden = false;
    }
  };
}
