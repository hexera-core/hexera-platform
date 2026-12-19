// Responsibility: Carry the two answers to a delivered mesh - a change asked in the chat taking the mesh's place when it
//   runs, or accepting the mesh against a bar.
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
import { disputeReview } from "../api/endpoints.js";

let onRerun = () => {}, onWaits = () => {};
/** Installed by the entrypoint: onRerun (newJobId, message, disputedJobId, sessionId?) -> void. The disputed run is
 *  named so the new one can belong to the same conversation - not to whatever the page holds. onWaits(answer): what was
 *  asked is on the part's card and starts with its Proceed (Areen, 18 Dec). */
export function configureDispute({ onRerun: fn, onWaits: waits } = {}) {
  onRerun = fn || (() => {});
  onWaits = waits || (() => {});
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

/** A CHANGE ASKED IN THE CHAT on delivered mesh `job` started run `newJob` (the AI mesh engineer answered it there,
 *  and the user pressed Proceed): the run's one progress box is in the chat; its mesh takes this one's place, on the
 *  same camera, when it delivers (addendum 2: what changed is told in the chat, never as rows on the mesh). */
export function adoptChange(job, newJob, { sessionId = null } = {}) {
  if (!job || !newJob || revisions.has(newJob)) return;
  revisions.set(newJob, { from: job });
  onRerun(newJob, "", job, sessionId);
}

/* the new run's id -> the view it revises */
const revisions = new Map();

/** The job a running revision revises, or null. */
export function revisionOf(job) { const r = revisions.get(job); return r ? r.from : null; }

/** The new run ended: a delivered mesh has already taken the old view's place; otherwise the old view stays. */
export function revisionEnded(job) { revisions.delete(job); }

/** CASE B - the reviewer held it back, and the user states a bar it should be judged against.
 *  The SAME mesh is re-reviewed; validity is never overridden and it can still fail. */
export function acceptMesh(job, findings) {
  const { el: m, close } = modal(`<div class="box">
    <h3>Is this mesh good enough for your study?</h3>
    <div>It was held back on ${findings.length ? "<b>" + findings.map(esc).join("</b>, <b>") + "</b>" : "quality"}.
      Everything a solver needs to run it passed. Say why it is good enough for you. On Proceed
      I'll check it again against what you say and deliver it if it holds up. It can still be held back.</div>
    <textarea id="v-acc-note" placeholder="e.g. Thinner layers at the wing root are fine: I only need the pressure on the surface."></textarea>
    <p class="v-acc-err" role="status" hidden></p>
    <div class="row2"><button class="v-btn" id="v-acc-cancel">Cancel</button>
      <button class="v-btn primary" id="v-acc-go" disabled>Put the check on the card</button></div></div>`);

  const ta = m.querySelector("#v-acc-note"), go = m.querySelector("#v-acc-go");
  ta.addEventListener("input", () => { go.disabled = !ta.value.trim(); });
  m.querySelector("#v-acc-cancel").onclick = close;
  go.onclick = async () => {
    go.disabled = true;
    try {
      const d = await disputeReview(job, { flags: [], comment: ta.value, mode: "accept" });
      close();
      if (!d.job_id) { onWaits(d); return; }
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
