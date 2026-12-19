// Responsibility: Hold one function per backend endpoint - every URL the browser knows.
// Boundaries: they return data and throw on failure; they render nothing.

/* One function per backend endpoint the UI calls.
 *
 * Every URL the browser knows lives here. Before this, `/api/v1/upload/step-file` was in
 * app.js, `/api/v1/chat/message` in app.js, `/api/v1/simulation/{id}` in two different files
 * with two different error behaviours, `/api/v1/ws/ticket` in stream.js and
 * `/api/v1/simulation/{id}/dispute` in both review.js and viewer.js - one of them bypassing
 * apiFetch entirely, so a 401 there was silent.
 *
 * These return DATA and throw on failure. They render nothing.
 */
import { apiFetch, headers, formHeaders } from "./client.js";

async function readError(r) {
  const body = await r.json().catch(() => ({ detail: r.statusText }));
  return new Error(body.detail || r.statusText);
}

/* THE DIRECT UPLOAD. A hosted deployment's front end refuses a request body over 32 MiB before the
   API sees it ("413 Request Entity Too Large"), and real CAD is often 40-500 MB. So a large file
   does not travel in a request body: the API hands out a signed PUT URL for one object, the
   browser sends the bytes straight to storage (with progress), and the API then checks what
   arrived and answers exactly what the multipart upload answers. Smaller files keep the one-request
   multipart upload they have always used. */
export const DIRECT_UPLOAD_FROM_BYTES = 20 * 1024 * 1024;

/** Upload a geometry file; resolves to {session_id, step_filename, intake_greeting}. `onProgress`
 *  hears {phase: "sending", sent, total} while a large file travels, then {phase: "checking"}. */
export async function uploadGeometry(file, { onProgress } = {}) {
  if (file.size > DIRECT_UPLOAD_FROM_BYTES) return uploadGeometryDirect(file, { onProgress });
  const fd = new FormData();
  fd.append("file", file);
  const r = await apiFetch("/api/v1/upload/step-file",
    { method: "POST", headers: formHeaders(), body: fd });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/* SEVERAL FILES OF ONE ASSEMBLY (each a CAD solid in the assembly's coordinates): one request, the
   first as `file` and the rest as `parts`; the server joins them into one file of several bodies.
   They travel in the request body, so together they stay under the direct upload's threshold. */
export const ASSEMBLY_UPLOAD_MAX_BYTES = DIRECT_UPLOAD_FROM_BYTES;

export async function uploadAssembly(files) {
  const fd = new FormData();
  files.forEach((f, i) => fd.append(i === 0 ? "file" : "parts", f));
  const r = await apiFetch("/api/v1/upload/step-file",
    { method: "POST", headers: formHeaders(), body: fd });
  if (!r.ok) throw await readError(r);
  return r.json();
}

export async function uploadGeometryDirect(file, { onProgress, makeRequest } = {}) {
  const r = await apiFetch("/api/v1/upload/direct", {
    method: "POST", headers: headers(),
    body: JSON.stringify({ filename: file.name, size_bytes: file.size }) });
  if (!r.ok) throw await readError(r);
  const begun = await r.json();
  await putToStorage(begun, file, onProgress, { makeRequest });
  if (onProgress) onProgress({ phase: "checking" });
  const f = await apiFetch(begun.finalize_url, {
    method: "POST", headers: headers(), body: JSON.stringify({ filename: file.name }) });
  if (!f.ok) throw await readError(f);
  return f.json();
}

/** Send the file to the signed URL, reporting the browser's own upload progress. NOT apiFetch:
 *  this goes to the object store, not the API, and carries no identity header - the URL is the
 *  permission. So a 403 here is an expired or refused link, never a signed-out session. */
export function putToStorage(begun, file, onProgress, { makeRequest } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = makeRequest ? makeRequest() : new XMLHttpRequest();
    xhr.open(begun.method || "PUT", begun.upload_url);
    for (const [k, v] of Object.entries(begun.headers || {})) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => {
      if (onProgress && e.lengthComputable) {
        onProgress({ phase: "sending", sent: e.loaded, total: e.total });
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else reject(new Error(storageRefusal(xhr.status)));
    };
    xhr.onerror = () => reject(new Error("the file could not be sent to storage. Check your "
      + "connection and try again"));
    xhr.onabort = () => reject(new Error("the upload was stopped before it finished"));
    xhr.send(file);
  });
}

function storageRefusal(status) {
  if (status === 403) return "the upload link expired or was refused. Try again";
  if (status === 413) return "storage refused a file this large";
  return "storage did not accept the file (" + status + "). Try again";
}

/* WHAT A MESSAGE OR NOTE CARRIES BESIDE ITS WORDS (shell/chips.js payload): the ids of the files attached and the
   faces picked on the model, {id, label}. Sent only when there are some, so a plain message is as before. */
function carried({ attachments = [], faces = [], context = null } = {}) {
  const out = {};
  if (attachments.length) out.attachments = attachments;
  if (faces.length) out.faces = faces.map((f) => ({ id: f.id, label: f.label || "" }));
  // what the message is about ("About #7": contract workspace-v1 Context), sent only when the chip is set
  if (context && Object.keys(context).length) out.context = context;
  return out;
}

export async function sendMessage(sessionId, content, extra = {}) {
  const r = await apiFetch("/api/v1/chat/message",
    { method: "POST", headers: headers(),
      body: JSON.stringify({ session_id: sessionId, content, ...carried(extra) }) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** THE AI MESH ENGINEER'S ANSWER to one message of an FEA solid conversation: {status: "thinking"} while it works,
 *  then {status: "done", reply, brief, awaiting_confirmation} ("failed": its plain line, the plan still offered). */
export async function getEngineerReply(sessionId, key) {
  const r = await apiFetch(`/api/v1/chat/engineer/${sessionId}/${encodeURIComponent(key)}`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** THE PART'S ONE LIVE CARD (contracts/workspace.LiveCard): {id, revision, kind, ref, title, rows, state, can_approve,
 *  missing, button, started}, or null when nothing has been put up. */
export async function getLiveCard(sessionId) {
  const r = await apiFetch(`/api/v1/chat/card/${sessionId}`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return (await r.json()).card || null;
}

/** THE SLOT ABOVE THE CHAT BOX in one read: {card, part_reading} - the live card (or null) and how the part's reading
 *  goes ({state: "running" | "done" | "failed", why, seconds} or null). */
export async function getCardState(sessionId) {
  const r = await apiFetch(`/api/v1/chat/card/${sessionId}`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  const d = await r.json();
  return { card: d.card || null, part_reading: d.part_reading || null };
}

/** THE CARD'S REPAIR CHOICE ("direct" | "repair"), saved at once. Resolves to {card}. Refused (an older revision, a
 *  locked choice): throws with the server's line, and the card as it now stands on `card`. */
export async function setCardRepair(sessionId, id, revision, choice) {
  const r = await apiFetch(`/api/v1/chat/card/${sessionId}/repair`,
    { method: "POST", headers: headers(), body: JSON.stringify({ id, revision, choice }) });
  if (r.ok) return r.json();
  const body = await r.json().catch(() => ({}));
  const d = body && body.detail;
  const err = new Error((d && d.message) || (typeof d === "string" ? d : "") || r.statusText);
  if (d && typeof d === "object" && "card" in d) err.card = d.card;
  err.status = r.status;
  throw err;
}

/** THE CARD'S PROCEED, the only request that starts anything (Areen, 18 Dec): the card's id and the revision on screen.
 *  Resolves to {card, reply, job_id, study_id, change_of}. Refused (an older revision, something missing): throws with
 *  the server's line, and the card as it now stands on `card`. */
export async function approveCard(sessionId, id, revision) {
  const r = await apiFetch(`/api/v1/chat/card/${sessionId}/approve`,
    { method: "POST", headers: headers(), body: JSON.stringify({ id, revision }) });
  if (r.ok) return r.json();
  const body = await r.json().catch(() => ({}));
  const d = body && body.detail;
  const err = new Error((d && d.message) || (typeof d === "string" ? d : "") || r.statusText);
  if (d && typeof d === "object" && "card" in d) err.card = d.card;
  err.status = r.status;
  throw err;
}

/** The console's notes box: the user's own text, kept word for word beside the session's other
 *  notes, with the files attached and faces picked ({attachments, faces}). Resolves to {session_id, brief} - the
 *  card as it now stands. */
export async function addNote(sessionId, text, extra = {}) {
  const r = await apiFetch("/api/v1/chat/notes",
    { method: "POST", headers: headers(),
      body: JSON.stringify({ session_id: sessionId, text, ...carried(extra) }) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** PLAN-fea-46: take one of the user's notes back before the run (the stage's Undo of an offer they pressed), by
 *  the id the stage was served with it. Resolves to {user_notes, brief}. */
export async function removeNote(sessionId, noteId) {
  const r = await apiFetch(`/api/v1/chat/notes/${sessionId}/${encodeURIComponent(noteId)}`,
    { method: "DELETE", headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** One file attached to the chat or the notes box: resolves to the stored row {id, kind: "image" | "text", name,
 *  mime, bytes, pages?, chars?, cut?, width?, height?}. Throws with the server's one plain line (too big, not a
 *  picture or a text file, a PDF with no text). */
export async function uploadAttachment(sessionId, file) {
  const fd = new FormData();
  fd.append("session_id", sessionId);
  fd.append("file", file, file.name || "pasted.png");
  const r = await apiFetch("/api/v1/chat/attachments", { method: "POST", headers: formHeaders(), body: fd });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** A stored attachment as a local object URL (a thumbnail, or the file opened full size): the route is owner-scoped,
 *  so it is fetched with the session's headers. The caller revokes the URL when the picture goes. */
export async function attachmentBlobUrl(sessionId, attachmentId) {
  const r = await apiFetch(`/api/v1/chat/attachments/${sessionId}/${attachmentId}`, { headers: formHeaders() });
  if (!r.ok) throw await readError(r);
  return URL.createObjectURL(await r.blob());
}

/** The face under a click on the settled model: {id, label, sig, highlight} or null when the click is off the part
 *  (application/face_pick). `point` and `normal` are the hit on the drawn skin, in metres. */
export async function faceAt(sessionId, point, normal) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/faces/at`,
    { method: "POST", headers: headers(), body: JSON.stringify({ point_m: point, normal }) });
  if (r.status === 404) return null;
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** NOTE-spec1: the "Your model" card - what each body will be, the joints, supports, loads and analysis read from the
 *  user's words and edits ({status: "none" | "waiting" | "stale" | "ready", bodies, connections, ...}). */
export async function getModelSpec(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/model`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** Read the user's words as they stand into the model (after a message, after Proceed); `ask` is the one question,
 *  the first time it comes up. */
export async function readModelSpec(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/model/read`, { method: "POST", headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** NOTE-spec3: the user's edits on the card ([{path: "bodies.Part_1.treatment", value: "solid"}]); resolves to the
 *  card as it now stands. */
export async function editModelSpec(sessionId, edits) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/model`,
    { method: "POST", headers: headers(), body: JSON.stringify({ edits }) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The parts checklist under the notes: which parts the notes mean ({status: "none" | "waiting" | "reading" |
 *  "done", rows, unsure, parts, picture}). */
export async function getPartMatches(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/parts`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The parts the user picked for one phrase of their notes; resolves to the checklist as it now stands. */
export async function pickPartMatch(sessionId, phrase, parts) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/parts`,
    { method: "POST", headers: headers(), body: JSON.stringify({ phrase, parts }) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** One of the checklist card's pictures (a side of the model, shaded or its part ids), as a Blob. */
export async function getPartPicture(sessionId, name) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/parts/${name}.png`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.blob();
}

/** Finalize notes: the parts the user's words name are read now; resolves to the checklist ("reading" at first). */
export async function finalizePartMatches(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/parts/finalize`, { method: "POST", headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The checklist's model in 3D (each triangle's part), for the console to turn and pick parts on. */
export async function getPartModel(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/parts/model`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The job's current durable facts. `throwOnError` is false for the poller, which treats a
 *  transient 5xx as normal, and true for the deep link, which must know it failed. */
export async function getJob(jobId, { throwOnError = true } = {}) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}`, { headers: headers() });
  if (!r.ok) {
    if (throwOnError) throw await readError(r);
    return null;
  }
  return r.json();
}

/** The intake conversation a run came out of: {session_id, messages, job_id}. Returns null when
 *  the session cannot be read - a missing transcript must not cost the run's own replay. */
export async function getChatHistory(sessionId) {
  const r = await apiFetch(`/api/v1/chat/history/${sessionId}`, { headers: headers() });
  if (!r.ok) return null;
  return r.json();
}

/** A NEW download link for one deliverable, minted now: {download_url, expires_in_seconds,
 *  size_bytes}. Asked at click time, so the link's whole life - which scales with the file's
 *  size - lies ahead of the download. Throws with `status` set when the API refuses. */
export async function downloadLink(jobId, artifactId) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/artifacts/${artifactId}/download`,
    { headers: headers() });
  if (!r.ok) {
    const err = await readError(r);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

/** A short-lived, single-use WebSocket ticket, minted over authenticated HTTPS.
 *  Credentials go in HEADERS - never in a URL that a proxy or Cloud Run would log. */
export async function wsTicket(jobId) {
  try {
    const r = await apiFetch("/api/v1/ws/ticket",
      { method: "POST", headers: headers(), body: JSON.stringify({ job_id: jobId }) });
    if (!r || !r.ok) return null;
    const d = await r.json();
    return (d && d.ticket) || null;
  } catch {
    return null;
  }
}

/** A ticket for one conversation's chat pushes (api/v1/ws chat_stream): the engineer's status lines and "reply
 *  ready" the moment they happen. null when live pushes are not offered here: the page polls instead. */
export async function chatTicket(sessionId) {
  try {
    const r = await apiFetch("/api/v1/ws/chat-ticket",
      { method: "POST", headers: headers(), body: JSON.stringify({ session_id: sessionId }) });
    if (!r || !r.ok) return null;
    const d = await r.json();
    return (d && d.ticket) || null;
  } catch {
    return null;
  }
}

export function chatStreamUrl(sessionId, ticket) {
  const apiBase = globalThis.__HEXERA_API_WS_BASE_URL__;
  const urlBase = apiBase ? new URL(apiBase) : location;
  const proto = urlBase.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${urlBase.host}/api/v1/ws/chat/${sessionId}/stream?${new URLSearchParams({ ticket })}`;
}

/** The CAD face under a click on a FINISHED run's mesh: {id, label, sig, highlight} as the intake's face finder
 *  answers, null when the click is on no face, or {unavailable: true} when the part has no face map (404: an ECXML
 *  model, say) - there only a round mark can say where. `point` and `normal` are the hit in metres. */
export async function faceOnMesh(jobId, point, normal, patch = "") {
  // `patch`: the drawn patch the click hit - a shell's mid-surface (Mid_k) is resolved by it, not by distance (CHAT-llm13)
  const r = await apiFetch(`/api/v1/simulation/${jobId}/faces/at`,
    { method: "POST", headers: headers(), body: JSON.stringify({ point_m: point, normal: normal || null, ...(patch ? { patch } : {}) }) });
  if (r.status === 404) return { unavailable: true };
  if (!r.ok) throw await readError(r);
  const d = await r.json();
  return d && d.id ? d : null;
}

/** Flag findings, or accept an unreviewed mesh against a stated bar. `mode` distinguishes
 *  them; both re-review the same mesh and return the new job. */
export async function disputeReview(jobId, { flags = [], comment = "", mode } = {}) {
  const body = { flags, comment: String(comment).slice(0, 2000) };
  if (mode) body.mode = mode;
  const r = await apiFetch(`/api/v1/simulation/${jobId}/dispute`,
    { method: "POST", headers: headers(), body: JSON.stringify(body) });
  if (!r.ok) throw new Error((await r.text()).slice(0, 200));
  return r.json();
}

/** Stop a run the caller owns. `reason` is optional and kept with the job. Answers the job's new
 *  durable facts; a repeat on an already-cancelled run answers the same way rather than failing. */
export async function cancelJob(jobId, reason = "") {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/cancel`,
    { method: "POST", headers: headers(),
      body: JSON.stringify({ reason: String(reason || "").slice(0, 500) }) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The geometry check for an upload: `status` is off | none | pending | scouted | ready |
 *  unsupported | failed; a scouted or ready check carries the proposal, a ready one the picture
 *  links, a failed one its `reason` and - when a step can be run again - the `retry` step. A
 *  step whose worker died is served as failed once its time is up. Never throws on a plain
 *  "not yet" - the composer polls it. */
export async function getGeometryCheck(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** What the user confirmed on the geometry-check picture. The reply carries the sentence the
 *  intake will read, so the conversation can show it. */
export async function confirmGeometryCheck(sessionId, body) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/confirm`,
    { method: "POST", headers: headers(), body: JSON.stringify(body) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** A change on the picture AFTER it was confirmed (the information tab, Areen 11 Dec): the same answer sent again
 *  with `amend`, so the server replaces what it holds in place and runs no chat turn. Refused (409) once the run
 *  has started. */
export async function amendGeometryCheck(sessionId, body) {
  return confirmGeometryCheck(sessionId, { ...body, amend: true });
}

/** Run a step of the geometry check again - the scout when the part was never measured, the
 *  naming when it was; `step` left out runs the one the check reports. Resolves to the check as
 *  it then stands, the same shape getGeometryCheck returns. */
export async function retryGeometryCheck(sessionId, step) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/retry`,
    { method: "POST", headers: headers(), body: JSON.stringify(step ? { step } : {}) });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The part's skin as the viewer draws it - the same structure a delivered surface has. 404
 *  when the check stored none, which the stage treats as "show the card instead". */
export async function getGeometrySkin(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/skin`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** VIEW-1: the part's open and branching edges, its loose faces and the clean check's places, as the scout
 *  stored them (cad/edge_health) - the stage's Health view. Rejects (404) when none was stored. */
export async function getEdgeHealth(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/edge-health`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** VIEW-3: the wall the check measured under every face, and the thin spots (application/wall_map) - the
 *  stage's Thickness view. Rejects (404) when no wall was measured. */
export async function getThickness(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/thickness`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** VIEW-2: every face's planned element size and why, from the plan the next run would make
 *  (application/plan_sizes) - the stage's Sizes view. {pending: true} while the plan with the user's notes is being
 *  worked out (ask again). Rejects (404) when the part has no plan face by face. */
export async function getPlanSizes(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/plan-sizes`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** SHSTAGE-4: an FEA part's mid-surface, drawn over the part on the stage (triangles in mm, each with
 *  its wall, and the open edges). Fetched once the stage's "Mesh as" view says it is ready. */
export async function getShellSurface(sessionId) {
  const r = await apiFetch(`/api/v1/geometry/${sessionId}/check/shell-surface`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** The delivered mesh surface - the structure the viewer renders. */
export async function getSurface(jobId) {
  const r = await fetch(`/api/v1/simulation/${jobId}/surface`, { headers: headers() });
  if (!r.ok) throw new Error(`surface ${r.status}`);
  return r.json();
}

/** Build the stream URL. Only the ticket and the cursor go in the query string. */
export function streamUrl(jobId, ticket, since) {
  const apiBase = globalThis.__HEXERA_API_WS_BASE_URL__;
  const urlBase = apiBase ? new URL(apiBase) : location;
  const proto = urlBase.protocol === "https:" ? "wss" : "ws";
  const qs = new URLSearchParams();
  qs.set("ticket", ticket);
  qs.set("since", String(since));
  return `${proto}://${urlBase.host}/api/v1/ws/${jobId}/stream?${qs}`;
}

/** A parked repair run's unsure defects, grouped and sampled: {status: open|offered|closed|none,
 *  geometry_session_id, groups, decided, open}; status none: nothing to review. Throws on failure. */
export async function getReview(jobId) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/review`, { headers: headers() });
  if (!r.ok) throw await readError(r);
  return r.json();
}

/** Record one decision. `body` is {item_id | group_key, action, text?}. Answers {ok, status, data}
 *  and does not throw on a refusal: the caller words each one. */
export async function postReviewDecision(jobId, body) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/review/decision`,
    { method: "POST", headers: headers(), body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, data };
}

/** Resume the parked run with the decisions so far. 202 on success; 503 means the dispatch
 *  failed and the review was put back as it was; 409 means the run is no longer waiting. */
export async function postReviewRun(jobId) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/review/run`,
    { method: "POST", headers: headers() });
  const data = await r.json().catch(() => ({}));
  return { ok: r.ok, status: r.status, data };
}

/** A repaired job's CAD as the repair view draws it: `{original, repaired}` skins in the geometry check's own shape
 *  (patches of points and triangles, in the skin's units, with `rescaled_by`), the repaired one carrying per-point
 *  `deviation_b64` - how far each point moved, in millimetres. Answers null when the server has none (an older run,
 *  a repair that changed nothing): the view then draws the original part alone. */
export async function getRepairSurfaces(jobId) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/repair/surfaces`, { headers: headers() });
  if (!r.ok) return null;
  return r.json();
}

/** A repaired job's report as a file to save: `kind` is "html" (the page to read or print) or "json" (the same
 *  facts, for a script). Resolves to a Blob; throws when the server has none for this run. */
export async function getRepairReport(jobId, kind) {
  const r = await apiFetch(`/api/v1/simulation/${jobId}/repair/report.${kind === "json" ? "json" : "html"}`,
    { headers: headers() });
  if (!r.ok) throw new Error(`repair report ${r.status}`);
  return r.blob();
}
