// Responsibility: Own the user's two inputs - the geometry upload and the chat composer.
// Boundaries: listeners are registered only when it is mounted, and it owns the state of its own controls.

/* The user's two inputs: the geometry upload and the chat composer.
 *
 * It wires DOM listeners, calls endpoints, and reports what happened. It owns the
 * enabled/disabled presentation of its own controls and nothing else - it used to also mutate
 * the URL, start the pipeline and hold `sessionId` as a global.
 *
 * Every listener is registered by `mountComposer`, called once by the entrypoint. Before, they
 * were registered at import time, so importing this file attached handlers.
 */
import { ASSEMBLY_UPLOAD_MAX_BYTES, approveCard, chatStreamUrl, chatTicket, confirmGeometryCheck, getCardState, getChatHistory, getEngineerReply, getGeometryCheck, retryGeometryCheck, sendMessage, setCardRepair, uploadAssembly, uploadGeometry }
  from "../api/endpoints.js";
import { acceptAttribute, isOfferable, loadIntakeFormats, refusalCopy, shortSupportedCopy, supportedCopy }
  from "./intake_formats.js";
import { get as getState, isTerminal, set as setState, watch } from "../core/state.js";
import { modelAfterWords, onModelChanged } from "../render/model_panel.js";
import { goesOnLater } from "../render/geometry_form.js";
import { flushIntake, intakeBox } from "../viewer/intake_view.js";
import { startAsks, startFormats, startOn, startSays } from "../viewer/start_view.js";
import * as chips from "./chips.js";
import { idle, mountAttach, onPartFiles, onPickPart, say as sayUnder, sentRows } from "./attach.js";
import { sayDoing } from "../render/thinking.js";
import { hasLiveText, settleLive, showLive } from "../render/live_reply.js";
import * as wsReg from "../workspace/registry.js";
import { stopTurn as stopTalk } from "../api/workspace.js";


const MAX_INPUT_HEIGHT = 140;

const $ = (id) => document.getElementById(id);

let deps = {
  notice: { show() {}, },
  chat() {},
  // a quiet "Reading…" where the reply will be, while a message is answered (returns what to remove)
  pending() { return null; },
  // NOTE-19: the reply comes later, with the card's poll of the reading - "Reading…" is handed over until then
  replyLater(el) { if (el && el.remove) el.remove(); },
  brief() {},
  onJobStarted() {},
  // CHAT-llm13: a change asked in the chat on the delivered mesh started a run that revises it (run as a change)
  onChangeStarted() {},
  // the geometry check's labelled picture and proposal, with the confirm action to call
  geometryCheck() {},
  // the check's live line in the conversation (render/check_progress.js), fed by the poll
  checkProgress() {},
  // the buttons under an application question (what the mesh is for, an FEA part's analysis
  // type), and the function that sends the picked answer
  choices() {},
  // the part's live card as the server last sent it (null: none)
  card() {},
  // the upload opened a session: the page's address names it, so a reload reopens the conversation
  sessionStarted() {},
};
export function configureComposer(d) { deps = { ...deps, ...d }; }
// PLAN-fea-46: the stage's offer pressed (or taken back) moved the notes - the card as it now stands
if (typeof window !== "undefined") {
  window.addEventListener("hexera:brief", (e) => { if (e && e.detail && deps.brief) deps.brief(e.detail); });
}

/* THE PART'S ONE LIVE CARD (application/card_rule): what its Proceed would start, as the server last sent it to this page.
   Every answer that can change it carries it (`card`), and the server's live_card push says to read it again. With it
   goes how the part's reading goes (`part_reading`, GET /chat/card only). Both are drawn in the one slot above the chat
   box (workspace/chat/live_card.js), which hears them as a "live_card" push with the card on it. */
let _card = null, _reading = null, _readSid = null, _readTimer = null, _saving = null;
const READ_POLL_MS = 1500;
export function noteCard(card) {
  if (card === undefined) return;
  _card = card || null;
  deps.card(_card);
  wsReg.emitPush({ status: "live_card", card: _card, part_reading: _reading });
}
/** The live card this page holds, or null. */
export function liveCard() { return _card; }
export async function refreshCard(sessionId = getState.sessionId()) {
  if (!sessionId) return null;
  clearTimeout(_readTimer);
  try {
    const d = await getCardState(sessionId);
    if (getState.sessionId() === sessionId) {
      const was = _readSid === sessionId ? _reading : null;
      _reading = d.part_reading; _readSid = sessionId;
      noteCard(d.card);
      // WHILE THE PART IS READ the slot follows the reading, and stops asking once it is read
      if (_reading && _reading.state === "running") _readTimer = setTimeout(() => refreshCard(sessionId), READ_POLL_MS);
      else wokeOpus(sessionId, was, _reading);
    }
  } catch { /* the next answer carries it */ }
  return _card;
}
/* OPUS FROM THE UPLOAD ON (Areen, 18 Dec): the part's reading ending wakes Opus (05's wake_reading) - a turn nobody
   typed. Its key comes on the reading's end (`reply_key`); a page that saw the reading run waits for that reply as for a
   sent message: the working mark under the conversation, then Opus's words. A reading the page met already ended (a
   reload) is left to the history, which keeps the reply. Nothing more is asked of the card for it. */
function wokeOpus(sessionId, was, now) {
  if (!was || was.state !== "running" || !now || (now.state !== "done" && now.state !== "failed")) return;
  const key = now.reply_key ? String(now.reply_key) : "";
  if (!key || _keysSeen.has(key) || _awaited.has(key)) return;
  _keysSeen.add(key);
  engineerLater(sessionId, key, deps.pending());
}
/** THE CARD'S REPAIR CHOICE, saved at once ("direct" | "repair"): one save after another, and a press waits for the
 *  last. Resolves to "" when saved, else the one plain line that says why not (the card as it is now is drawn). */
export function chooseRepair(choice) {
  const sessionId = getState.sessionId();
  const save = async () => {
    const card = _card;
    if (!sessionId || !card) return "Nothing is waiting for Proceed.";
    try {
      const d = await setCardRepair(sessionId, card.id, card.revision, choice);
      if (getState.sessionId() === sessionId) noteCard(d.card || null);
      return "";
    } catch (e) {
      if (e && "card" in e) noteCard(e.card); else await refreshCard(sessionId);
      return (e && e.status !== 401 && e.message) || "That did not save. Pick again.";
    }
  };
  const mine = (_saving || Promise.resolve()).then(save, save);
  _saving = mine;
  mine.finally(() => { if (_saving === mine) _saving = null; });
  return mine;
}
let _pressing = false;
/** ONLY THE CARD'S PROCEED STARTS ANYTHING (Areen, 18 Dec): the press goes with the id and the revision of the card on
 *  screen, so one that changed meanwhile is refused and shown as it is now. `of`: the card the button stands on
 *  ({study} | {version} | {}), never another one's. `tell(line)`: where a press that started nothing says why (the
 *  slot's card itself), else the chat. A repair pick still being saved goes first. Resolves to whether it started. The
 *  approved card goes into the conversation as the record (it stands for the press: no "Proceed" line is said). */
export async function pressCard(of = {}, tell = (line) => deps.chat("assistant", line)) {
  const sessionId = getState.sessionId();
  if (!sessionId || _pressing) return false;
  _pressing = true;
  try {
    if (_saving) await _saving;
    const card = _card || await refreshCard(sessionId);
    const ref = of.study ?? of.version ?? null;
    if (!card || (ref != null && String(card.ref) !== String(ref))) {
      await refreshCard(sessionId);
      tell(_card ? `That card is out of date. The one waiting now is "${_card.title}".`
        : "Nothing is waiting for Proceed. Tell me what to mesh.");
      return false;
    }
    // a change on the part's panel still on its way goes first: what starts is what is on screen
    await flushIntake();
    const d = await approveCard(sessionId, card.id, card.revision);
    noteCard(d.card);
    if (d.change_of && d.job_id) {
      if (d.reply) deps.chat("assistant", d.reply);
      deps.onChangeStarted(d.change_of, d.job_id, { sessionId });
    } else if (d.job_id) deps.onJobStarted(d.job_id);
    else if (d.reply) deps.chat("assistant", d.reply);
    return true;
  } catch (e) {
    if (e && "card" in e) noteCard(e.card); else await refreshCard(sessionId);
    if (!e || e.status !== 401) tell((e && e.message) || "That did not start. Press Proceed again.");
    return false;
  } finally { _pressing = false; }
}

/** A PAGE WITH NO PART YET: the box is open from the start. What is typed waits for the part (holdWords). */
export function openForPart() {
  $("chat-input").disabled = false;
  setPlaceholder("Message Opus");
  syncSend();
}

export function enableInput() {
  const i = $("chat-input");
  i.disabled = false;
  i.placeholder = "Message Opus";
  $("send-btn").disabled = false;
  i.focus();
  syncSend();
}

export function disableInput() {
  $("chat-input").disabled = true;
  $("send-btn").disabled = true;
}

export function setPlaceholder(text) { $("chat-input").placeholder = text; }

/** A RUN IS GOING: the box says so, and STAYS OPEN (live run 1, 15 Dec: a box closed for the whole run made every
 *  message sent during a run impossible). What is typed now goes to the run as it stands - the mesh engineer takes it
 *  into the mesh it is building, any other route answers it - and the run's own Stop stays on its box. */
export const RUN_GOING = "Generating the mesh…";
/** ...and for a "Repair CAD only" run, which makes no mesh. */
export const REPAIR_GOING = "Repairing your CAD…";
/** ...and for a run waiting for the customer's review. */
export const REVIEW_WAITING = "Waiting for your review…";
/** A RUN'S STATUS SPEAKS ONLY IN A BOX SHOWING A RUN PROMPT. A box open for a reply, or one asking something else
 *  ("Finish on the panel →"), is left alone. Returns whether the prompt changed. */
const RUN_PROMPTS = new Set([RUN_GOING, REPAIR_GOING, REVIEW_WAITING]);
export function promptForRun(text) {
  const box = $("chat-input");
  if (!box || !RUN_PROMPTS.has(box.placeholder)) return false;
  setPlaceholder(text);
  return true;
}
/** A RUN STARTED OR REOPENED: the box says the run is going and stays open, Send with it (see RUN_GOING). */
export function holdForRun({ keepPrompt = false } = {}) {
  clearNewRunOffer();
  const i = $("chat-input");
  if (i) i.disabled = false;
  if (!keepPrompt) setPlaceholder(RUN_GOING);
  syncSend();
}

/** THE FILE A RUN MESHES, named by the server. The label was only ever filled by this page's own
 *  upload, so a reload - or a run opened from a link - named no file beside a
 *  run that plainly had one. A page that holds an upload of its own keeps naming that upload. */
export function showRunFile(name) {
  const lbl = $("file-label");
  if (!name || !lbl || getState.sessionId()) return;
  lbl.textContent = lbl.title = name; lbl.className = "ready";
}

function autoResize(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, MAX_INPUT_HEIGHT) + "px";
}

/** SEVERAL FILES AT ONCE are one assembly: each part in its own file, placed by its own coordinates.
 *  One file goes the usual way. */
function uploadFiles(list) {
  const files = Array.from(list || []);
  if (files.length > 1) return upload(files[0], files);
  if (files.length === 1) return upload(files[0]);
  return null;
}

/* THE NEXT PART FROM A FINISHED CONVERSATION (Areen's propeller run, 15 Dec: a file attached after the run was refused
   with "The run has already started"). A CAD file attached, pasted or dropped once this conversation's run has ended
   is a new part: it starts on a fresh page, exactly as New run starts one, and is uploaded there at once. The file
   crosses the page change in this browser's own storage (IndexedDB keeps a File whole), never through a server, and
   a handoff older than a minute is dropped unread. */
const PART_SUFFIX = /\.(step|stp|iges|igs|brep|brp|x_t|x_b|sat|sab|stl|obj|ply|3mf|ecxml)$/i;
const PART_DB = "hexera-next-part", PART_KEY = "next", PART_FRESH_MS = 60000;

export function isPartFile(file) { return PART_SUFFIX.test(String((file && file.name) || "")); }

function finishedConversation() { return !!(getState.sessionId() && getState.jobId() && isTerminal()); }

function newPartPage() { return globalThis.__HEXERA_ROUTED__ ? "/runs/new" : location.pathname; }

function partDb() {
  return new Promise((ok, no) => {
    const r = indexedDB.open(PART_DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore("files");
    r.onsuccess = () => ok(r.result);
    r.onerror = () => no(r.error);
  });
}

function partTx(mode, work) {
  return partDb().then((db) => new Promise((ok, no) => {
    const tx = db.transaction("files", mode);
    const out = work(tx.objectStore("files"));
    tx.oncomplete = () => { db.close(); ok(out && "result" in out ? out.result : undefined); };
    tx.onerror = () => { db.close(); no(tx.error); };
  }));
}

/** Hand `files` to a fresh page as the next part and go there (true), or false when this is not a finished
 *  conversation or nothing in `files` is a part. */
export function newPartFrom(files) {
  const parts = Array.from(files || []).filter(isPartFile);
  if (!parts.length || !finishedConversation()) return false;
  const to = newPartPage();
  partTx("readwrite", (st) => st.put({ files: parts, at: Date.now(), to }, PART_KEY))
    .then(() => { location.assign(to); },
          () => deps.notice.show("That part could not be opened here. Press New run and upload it.", "error"));
  return true;
}

/** On a fresh page: the part a finished conversation handed over, uploaded as if picked (once, and only fresh). */
async function takeNextPart() {
  if (getState.sessionId() || location.search) return;
  let got = null;
  try {
    got = await partTx("readwrite", (st) => { const g = st.get(PART_KEY); st.delete(PART_KEY); return g; });
  } catch { return; }
  if (!got || !got.files || !got.files.length || got.to !== location.pathname) return;
  if (Date.now() - Number(got.at || 0) > PART_FRESH_MS) return;
  uploadFiles(got.files);
}

/* WHY A FILE WAS NOT TAKEN, where the user is looking: in the empty view with the invitation back, or as a notice on a
   page that already has something on screen. It stays until the next upload: a refusal says what to do instead, and
   that takes longer to read, and to act on, than a line that fades. */
function refuse(why) {
  if (startOn()) startAsks(why);
  else deps.notice.show(why, "error", { sticky: true });
}

/* how the upload goes: in the empty view, or as a line on a page that already has something on screen */
function uploadSays(words) {
  if (startOn()) startSays(words);
  else deps.notice.show(words, "info", { sticky: true });
}

let _uploading = false;

async function upload(file, many) {
  // A FINISHED CONVERSATION'S NEXT PART: dropped on the page, it starts as New run starts one
  if (getState.sessionId() && newPartFrom(many || [file])) return;
  // One geometry per session, whatever the route in: a drag-and-drop reaches here directly and would
  // otherwise replace the file the intake conversation was built on.
  if (getState.sessionId()) {
    deps.notice.show("This session is already meshing " + $("file-label").textContent
      + ". Start a new session to use different geometry.", "warn");
    return;
  }
  // one part at a time: a second file while the first is on its way is not taken (the view says what is going up)
  if (_uploading) return;
  _uploading = true;
  try { await uploadPart(file, many); } finally { _uploading = false; }
}

async function uploadPart(file, many) {
  // Advisory only - the SERVER validates every upload. When capability data cannot be fetched
  // the file is offered anyway and refused server-side if unsupported, so a degraded fetch
  // never becomes the security boundary.
  const intake = await loadIntakeFormats();
  const bad = (many || [file]).find((f) => !isOfferable(f.name, intake));
  if (bad) file = bad;
  if (many && !bad && many.reduce((n, f) => n + f.size, 0) > ASSEMBLY_UPLOAD_MAX_BYTES) {
    refuse("Several files go up together up to " + Math.round(ASSEMBLY_UPLOAD_MAX_BYTES / 1048576)
      + " MB in all. For a bigger assembly, export it as one STEP file and upload that.");
    return;
  }
  if (!isOfferable(file.name, intake)) {
    // A native CAD file (a SolidWorks part, a Creo assembly...) is told which export to upload
    // instead, in the server's own words.
    if (startOn()) startAsks(refusalCopy(file.name, intake));
    else deps.notice.show(refusalCopy(file.name, intake), "error", { sticky: true });
    return;
  }
  // The size limit is the server's to state: a file over it is refused before a byte is sent, in
  // words that say the limit and what to do instead.
  const lbl = $("file-label");
  uploadSays("Uploading…");
  // THE PART IS BEING READ from this moment: the slot above the chat box says so until the server says how it went
  _reading = { state: "running", why: "", seconds: 0 };
  noteCard(null);
  lbl.textContent = lbl.title = many ? `${many.length} files (one assembly)` : file.name;
  // A large file travels straight to storage and can take minutes, so the view counts it up,
  // then says what happens while the server reads it back.
  const progress = (p) => {
    if (p.phase === "sending" && p.total) {
      uploadSays("Uploading… " + Math.min(99, Math.floor((100 * p.sent) / p.total)) + "%");
    } else if (p.phase === "checking") {
      uploadSays("Checking the file…");
    }
  };
  try {
    const d = many ? await uploadAssembly(many) : await uploadGeometry(file, { onProgress: progress });
    setState.sessionId(d.session_id);
    deps.sessionStarted(d.session_id);
    refreshCard(d.session_id);
    lbl.textContent = lbl.title = d.step_filename; lbl.className = "ready";
    // The geometry a session was opened on is FINAL: the intake conversation, the admission
    // verdict and the approved contract are all bound to it, so swapping the file underneath
    // them would silently invalidate every answer given so far. The file input closes with it.
    $("step-file-input").disabled = true;
    // the reading is said in the slot above the chat box, not here: the empty view goes quiet
    if (startOn()) startSays(""); else deps.notice.clear?.();
    clipSays();
    enableInput();
    // WORDS TYPED BEFORE THE PART go now; "Say what you need" is not said to someone who already has
    if (_waiting) sendHeld();
    else if (d.intake_greeting) deps.chat("assistant", d.intake_greeting);
    watchGeometryCheck(d.session_id);
  } catch (e) {
    _reading = null; noteCard(null);
    lbl.textContent = ""; lbl.title = ""; lbl.className = "";
    if (e.status === 401) startAsks(); else refuse("Upload failed: " + e.message);
  }
}

/* a part that has no drawing of its own here, said in the empty view */
const NOT_DRAWN = "Your part is in. Its mesh will show here.";

/* WORDS BEFORE THE PART (Areen, 18 Dec: never lock the box). They stand in the conversation where they were typed, one
   bubble however many lines, and go as one message the moment the part is in. A refused file keeps them waiting. */
let _waiting = null;      // {lines, el}
const HELD_NOTE = "Goes to Opus once your part is in.";
function holdWords(txt) {
  const lines = _waiting ? [..._waiting.lines, txt] : [txt];
  const el = deps.chat("user", lines.join("\n"));
  if (!el) return;
  const note = document.createElement("div");
  note.className = "held-note"; note.textContent = HELD_NOTE;
  el.appendChild(note);
  if (_waiting) _waiting.el.replaceWith(el);
  _waiting = { lines, el };
  const inp = $("chat-input");
  inp.value = ""; autoResize(inp); syncSend();
}
function sendHeld() {
  const { lines, el } = _waiting;
  _waiting = null;
  const note = el.querySelector(".held-note"); if (note) note.remove();
  sendText(lines.join("\n"), { drawn: el });
}

/* the +: before there is a part it opens the part's own file picker, after that the attachments' */
let _wantsPart = false;   // this page is a new part's (a run opened by its link is not, though its view is empty too)
const noPart = () => _wantsPart && startOn() && !getState.sessionId();
function pickPart() {
  if (!noPart()) return false;
  $("step-file-input").click();
  return true;
}
function clipSays() {
  const clip = document.querySelector("#input-inner .attach-clip");
  if (!clip) return;
  if (clip.dataset.tip === undefined) { clip.dataset.tip = clip.title; clip.dataset.name = clip.getAttribute("aria-label") || ""; }
  clip.title = noPart() ? "Add your part" : clip.dataset.tip;
  clip.setAttribute("aria-label", noPart() ? "Add your part" : clip.dataset.name);
}
/** The page has no part and waits for one: its box open, its + and its Browse opening the part's file picker. */
export function waitForPart() { _wantsPart = true; startAsks(); clipSays(); openForPart(); }
export function browseForPart() { $("step-file-input").click(); }

/* THE GEOMETRY CHECK. The worker scouts the upload as soon as it is stored and names the
   stickers once the user has answered the opening question; this polls until the named check is
   ready and hands it to the stage to show. A check that is off, or reads a file it cannot scout,
   simply never appears - the intake asks as it always did. A check that gave up is said so, with
   the way on: try again, or carry on in the chat. The wait is long on purpose: the naming waits
   for the user, and a user may take their time over the first answer. */
/* PROGRESS, NOT A CLOCK: the watch counts only the polls on which nothing is at work (no worker
   step running, nothing new) - a big file drawn and measured for half an hour is watched for as long
   as its worker beats (the server's time box ends a dead one), and an idle check stops after
   forty-five minutes */
const CHECK_POLL_MS = 3000, CHECK_POLL_MAX = 900;
/* THE AI MESH ENGINEER'S ANSWER (an FEA solid, addendum 1): the send answered at once with a key; the waiting mark
   stays, and the answer is asked for every few seconds until it comes - said where the conversation is then, and the
   plan card drawn again with the engineer's plan. A newer message's answer takes the slot: this mark simply goes. */
let ENGINEER_POLL_MS = 3000;
const ENGINEER_WAIT_MS = 12 * 60e3;
/* A MESSAGE SENT WHILE A RUN GOES (review 4): once answered, the same poll keeps asking - more slowly - until the
   server says what became of it at the run's end ("followup": "waiting" until then). A message the run did not build
   then gets its line here - the mesh handed over and a change run started (its box follows, as for a change typed on
   the result), or why it was not built - however long the run takes. A reload draws the line from the conversation. */
let FOLLOW_UP_POLL_MS = 10000;
/* support hook for the ui tier: a quicker pace for the engineer's reply poll and its follow-up wait */
export function setEngineerPoll(ms) { ENGINEER_POLL_MS = ms || 3000; FOLLOW_UP_POLL_MS = ms || 10000; }
/* THE CHAT'S PUSH (Areen, 15 Dec): one socket per conversation while a reply is owed - the engineer's status line
   and "reply ready" the moment they happen. LIVE (17 Dec: the chat should feel like Claude): its own thinking lines
   and the reply text as it is written come this way too (render/live_reply.js); the checked reply, always fetched
   from its route, takes their place. Without a socket (none offered, or it dropped) the poll below carries the
   states and the checked reply only. */
let _push = null;   // {sessionId, ws, keys: Map(key -> handler)}
const _keysSeen = new Set();   // every turn key this page asked about or drew: a late push for one draws nothing twice
async function pushFor(sessionId, key, handler) {
  _keysSeen.add(key);
  if (typeof WebSocket === "undefined") return false;
  if (_push && _push.sessionId !== sessionId) { try { _push.ws.close(); } catch { /* gone */ } _push = null; }
  if (_push) { _push.keys.set(key, handler); return _push.open; }
  const keys = new Map([[key, handler]]);
  _push = { sessionId, ws: null, keys, open: false };
  const mine = _push;
  const ticket = await chatTicket(sessionId);
  if (!ticket || _push !== mine) { if (_push === mine) _push = null; return false; }
  return await new Promise((resolve) => {
    let ws;
    try { ws = new WebSocket(chatStreamUrl(sessionId, ticket)); } catch { _push = null; resolve(false); return; }
    mine.ws = ws;
    ws.onopen = () => { mine.open = true; resolve(true); };
    ws.onmessage = (ev) => {
      let d = null;
      try { d = JSON.parse(ev.data); } catch { return; }
      // THE WORKSPACE'S PUSHES (contract 8.7: view, card, study, worker) go to the packages that listen
      // (workspace/registry.onPush), with or without the turn's key (a card Opus shows mid-turn carries it)
      if (d && d.status === "live_card") { refreshCard(mine.sessionId); return; }
      if (d && wsReg.emitPush(d)) return;
      const h = d && mine.keys.get(d.key);
      if (h) { h(d); return; }
      // a turn nobody typed on this page (a study's round, say) has ended: its reply is drawn as Opus's message
      if (d && d.key && d.status === "done" && !_keysSeen.has(d.key)) { _keysSeen.add(d.key); drawUnasked(mine.sessionId, d.key); }
    };
    ws.onclose = () => { mine.open = false; if (_push === mine) _push = null; resolve(false); };
    ws.onerror = () => { /* onclose follows */ };
  });
}
function pushDone(sessionId, key) {
  if (!_push || _push.sessionId !== sessionId) return;
  _push.keys.delete(key);
  if (!_push.keys.size) { try { _push.ws && _push.ws.close(); } catch { /* gone */ } _push = null; }
}
/* An Opus reply as the chat draws it: its words and the workspace's additions (steps, cards, answered, about), so
   the packages see it live as they do after a reload (registry.onHistoryMessage) */
function replyMsg(got) {
  const m = { role: "assistant", content: got.reply || "" };
  for (const k of ["steps", "cards", "answered", "about"]) if (got[k] != null) m[k] = got[k];
  return m;
}
async function drawUnasked(sessionId, key) {
  let got = null;
  try { got = await getEngineerReply(sessionId, key); } catch { return; }
  if (!got || got.status !== "done" || !got.reply || getState.sessionId() !== sessionId) return;
  deps.chat("assistant", got.reply, { msg: replyMsg(got) });
}
/** The workspace keeps the chat's push open while a study runs (its study and worker pushes), and lets it go after. */
export function holdPush(sessionId, on) {
  if (!sessionId) return;
  if (on) pushFor(sessionId, "__workspace__", () => {});
  else pushDone(sessionId, "__workspace__");
}
/* THE TALK TURN'S STATE for the workspace (registry.chat.turnRunning / onTurnState): running from a send until its
   answer is in - the reply itself, or the engineer's reply it promised. Each open turn closes once. */
let _turnsOpen = 0;
function openTurn() {
  let open = true;
  _turnsOpen += 1;
  wsReg.setTurnState("running");
  return () => {
    if (!open) return;
    open = false;
    _turnsOpen = Math.max(0, _turnsOpen - 1);
    if (!_turnsOpen) wsReg.setTurnState("idle");
  };
}
/* A RUN OPUS STARTED (pkg 05, 6ba088008): a typed yes to its plan makes Opus start the run, and the reply's poll names
   it (job_id, done). It opens exactly as after Proceed (main.js attachJob) - once: a run already this page's, or one
   opened before from this poll, a later poll of it or a reload's, is not opened again. */
const _runsOpened = new Set();
function openStartedRun(id) {
  const k = String(id || "");
  if (!k || _runsOpened.has(k) || k === String(getState.jobId() || "")) return false;
  _runsOpened.add(k);
  deps.onJobStarted(k);
  return true;
}

/* each reply is waited for once: a message that waited for an answer (pkg 05, 518ad6c4) is named again by that answer */
const _awaited = new Set();
function engineerLater(sessionId, key, waiting) {
  _awaited.add(String(key));
  const t0 = Date.now();
  let said = false, timer = null, live = false, asking = false;
  const drop = () => { if (waiting && waiting.remove) waiting.remove(); };
  const closeTurn = openTurn();
  const end = () => { clearTimeout(timer); pushDone(sessionId, key); closeTurn(); };
  // with the push open the poll is only the fallback (10 s); without it, the quick poll carries the reply
  const again = (ms) => { clearTimeout(timer); timer = setTimeout(ask, ms ?? (live ? FOLLOW_UP_POLL_MS : ENGINEER_POLL_MS)); };
  const ask = async () => {
    if (asking) return;
    if (getState.sessionId() !== sessionId) { drop(); end(); return; }
    asking = true;
    let got = null;
    try { got = await getEngineerReply(sessionId, key); } catch { /* asked again */ }
    asking = false;
    if (got && (got.status === "done" || got.status === "failed")) {
      if (!said) {
        said = true;
        if (got.reply && hasLiveText(waiting)) {
          // the answer already showed as it was written: the checked reply takes its place
          settleLive(waiting, deps.chat("assistant", got.reply, { msg: replyMsg(got) }));
        } else {
          drop();
          // the whole reply, checked on the server, typed out quickly now it is here
          if (got.reply) deps.chat("assistant", got.reply, { typed: true, msg: replyMsg(got) });
        }
        noteCard(got.card);
        if (got.brief) deps.brief(got.brief);
      }
      // WHAT THE REPLY SET GOING, in our own line under it (the part check's, or why it could not open)
      if (got.then && got.then.reply) deps.chat("assistant", got.then.reply);
      // A MESSAGE THAT WAITED FOR THIS ANSWER is with Opus now (after a reload nothing on the page waits for it yet)
      if (got.next_reply && !_awaited.has(String(got.next_reply))) engineerLater(sessionId, got.next_reply, deps.pending());
      // OPUS OPENED THE PART CHECK AGAIN (the analysis changed, or the openings are marked again): its stage opens
      if (got.restage) { end(); reopenStage(sessionId); return; }
      if (got.done && got.job_id) openStartedRun(got.job_id);
      const f = got.followup;
      if (f === "waiting") { again(FOLLOW_UP_POLL_MS); return; }
      if (f && typeof f === "object") {
        if (f.line) { deps.chat("assistant", f.line); refreshCard(sessionId); }
        if (f.job_id && f.change_of) deps.onChangeStarted(f.change_of, f.job_id, { sessionId });
        else if (f.job_id) openStartedRun(f.job_id);
      }
      end();
      return;
    }
    if (got && got.status === "gone") { drop(); end(); return; }
    if (said) { again(FOLLOW_UP_POLL_MS); return; }
    if (got && got.doing && waiting) sayDoing(waiting, got.doing);
    if (Date.now() - t0 > ENGINEER_WAIT_MS) { drop(); end(); return; }
    again();
  };
  again();
  pushFor(sessionId, key, (d) => {
    if (d.status === "live") { if (!said && waiting) showLive(waiting, d); return; }
    if (d.status === "thinking") { if (!said && d.doing && waiting) sayDoing(waiting, d.doing); return; }
    if (d.status === "done" || d.status === "failed") again(0);   // ready: fetch it now
  }).then((open) => { live = open; });
}
/* polls in a row with no answer before the live line says it cannot reach the server - and stops
   counting up: a line whose server is quiet must not look as if work were still going on */
const CHECK_OFFLINE_AFTER = 5;
/* AFTER THE CHECK IS CONFIRMED THE WAY ON IS NEVER SILENT (dev, 12 Dec: a yacht's screen went on by itself, the
   confirmation landed, and nothing came after it - no plan, no question, no Proceed). The confirm carries the intake's
   next turn; when that turn failed on the server (it keeps the confirmation and runs the turn on the next message) the
   same words are sent again here, after these waits, with the working mark standing where the answer will be. */
const CONTINUE_TEXT = "I confirmed the geometry check. Go on.";      // application/geometry_hold.CONTINUE_TEXT
const PICKUP_WAITS_MS = [2000, 8000, 20000];
/* ...and no try starts once this long has passed since Proceed: a turn that keeps running past the server's request
   limit (a 20,000-face yacht, 12 Dec: 503 after 300 s) is asked for once more, not three times over a quarter hour */
const PICKUP_BUDGET_MS = 6 * 60 * 1000;
const PICKUP_FAILED = "Your part is confirmed, but the plan did not come back. Type go to carry on.";
let _pickupWaits = PICKUP_WAITS_MS;
/* support hook for the ui tier: shorter waits between the tries */
export function setPickupWaits(ms) { _pickupWaits = ms || PICKUP_WAITS_MS; }
/** Whether a turn said anything the user can go on from: words, buttons, a run, or a reply on its way. */
function saysSomething(d) {
  return !!(d && (d.reply || startsRun(d) || (d.choices || []).length || d.reply_later || (d.then && d.then.reply)));
}
/** The confirmation the server holds for this session's check, or null: asked when the confirm request itself died. */
async function landedConfirmation(sessionId) {
  try { const d = await getGeometryCheck(sessionId); return d && d.confirmed ? d.confirmed : null; } catch { return null; }
}
async function pickUpAfterConfirm(sessionId, since) {
  for (const wait of _pickupWaits) {
    if (Date.now() - since > PICKUP_BUDGET_MS) return null;
    await new Promise((r) => setTimeout(r, wait));
    if (getState.sessionId() !== sessionId) return null;
    try {
      const d = await sendMessage(sessionId, CONTINUE_TEXT, {});
      if (saysSomething(d)) return d;
    } catch { /* tried again after the next wait */ }
  }
  return null;
}

/* THE CHAT STAYS OPEN (render first, Areen 10 Dec; it used to close from "drawing your part" until Proceed). The
   server keeps a message typed while the part is checked (application/geometry_hold) and the route's screen goes on
   by itself, so nothing typed can run the intake past it. INFO-ONLY (Areen, 17 Dec): no panel holds the box - a
   thermal model's included - since every panel is information only and the chat is the one place to type. */
const DRAWING_PREFIX = "GEOMETRY CHECK (drawing your part):";
let _holdTimer = null, _held = false;
// what the poll last saw of the check, so a chat reply that arrives late installs the hold that
// matches: none once the check gave up or was confirmed, the stage's once the stage is open
let _checkState = null;
// what the stage waits on: the openings of a part, or the detail level of a thermal model
let _checkMode = "";
let _stageOpen = false;
// the last refusal of the confirm said in the chat, so a stage trying again says it once
let _refusalSaid = "";
// the open stage, so a flow the user says in the chat (the flow-kind question's buttons) reaches its form
let _stage = null;
let _holdMs = 0;
/* D1: how long a words-opened flow screen waits on the naming before it goes on by itself with the measured part
   (the model's names are an improvement, not a gate) */
export const NAMING_GRACE_MS = 45 * 1000;
let _namingGraceMs = NAMING_GRACE_MS;
/* support hook for the ui tier: a short grace (null: back to NAMING_GRACE_MS) */
export function setNamingGrace(ms) { _namingGraceMs = ms == null ? NAMING_GRACE_MS : ms; }
/* a hold whose check is still at work (its worker beating) is not let go on the clock: each live
   poll starts its wait again, so a big file is not released into the chat mid-drawing */
function keepHolding() {
  if (!_held || !_holdMs) return;
  clearTimeout(_holdTimer); _holdTimer = setTimeout(releaseHold, _holdMs);
}
export function holdForDrawing() {
  if (_checkState === "done" || _checkState === "over") return enableInput();
  // RENDER FIRST (Areen, 10 Dec): the chat stays open the whole time - while the part is drawn and while the route's
  // screen is up (INFO-ONLY: no panel holds it)
  if (_held) return releaseHold();
  return enableInput();
}
export function releaseHold() {
  if (!_held) return;
  _held = false; clearTimeout(_holdTimer); _holdTimer = null;
  setPlaceholder("Message Opus"); enableInput();
}
export function isHeld() { return _held; }
/* support hook for the ui tier: what the poll has seen and whether the box is held */
export function holdState() { return { held: _held, check: _checkState, stage: _stageOpen }; }
/** The stage opened (true) or went (false). The box stays open either way (INFO-ONLY). */
export function noteStageOpen(open) {
  _stageOpen = !!open;
}
export function noteCheckState(s) { _checkState = s; }

/** The stage told what the check now says - and a stage that cannot redraw a line never ends the
 *  watch: the next poll tries again (an exception here used to end the loop, leaving the stage as it
 *  first opened). */
function safeUpdate(stage, d) {
  try { stage.update(d); } catch (e) { console.warn("geometry stage: update failed", e); }
}

/** WORDS AFTER THE PART WENT ON ("it's in inches"): the watch is quiet once the part is answered, so after each reply
 *  the part's open screen is told the check as it now stands - its unit and sizes follow, and the stage sends the
 *  change on. Nothing is drawn or opened here. */
function followCheckAfterWords(sessionId) {
  const stage = _stage;
  if (!stage || !intakeBox()) return;
  getGeometryCheck(sessionId).then((c) => {
    if (c && stage === _stage && getState.sessionId() === sessionId) safeUpdate(stage, c);
  }).catch(() => { /* the next message tries again */ });
}

/** THE STAGE OPENS AGAIN (the analysis changed after it, or the openings are marked again): the part is checked on the
 *  new route's stage. Also after a reload of a finished run's page (chat history's `restage`). */
export function reopenStage(sessionId) {
  _checkState = null; _stageOpen = false; holdForDrawing();
  return watchGeometryCheck(sessionId);
}

/** Exported for the ui tier only (it drives the watch over a stood-in network); the upload starts it. */
export async function watchGeometryCheck(sessionId) {
  // THE STAGE OPENS AS SOON AS THE PART IS MEASURED, with the measuring step's own labels under
  // a banner that says what is happening, and takes the model's labels when they arrive. The
  // user is already turning the part while the model thinks - and can proceed without it.
  let stage = null, stageFailed = false, told = "", stageKind = "", viewFailed = false;
  // THE STAGE FOLLOWS THE ANALYSIS THE USER CHOSE: a check served for another analysis than the
  // open stage's (the purpose settled, or changed, after it opened) re-opens it as that one, so an
  // FEA part never keeps the flow form, its far field and its stickers (shared dev, 3 Nov)
  // ("view": RENDER FIRST - nothing said yet, the part alone with the chat open beside it)
  const kindOf = (d) => (d.thermal ? "thermal" : d.fea || d.route === "fea" ? "fea" : d.route ? "flow" : "view");
  // RENDER FIRST (Areen, 10 Dec) + INFO-ONLY (Areen, 17 Dec): every route's own screen (FEA, internal or external
  // CFD, a thermal model) is the part and one read-only panel - the same screen however the timing fell; it goes on
  // by itself with what the check measured (viewer/geometry_stage autoGo) and the chat stays open; the chat's words
  // change anything, and its plan bar is the one Proceed
  const holds = () => false;
  // a flow screen goes on once the part is named and the chat has nothing waiting on the user (through or around)
  // D1 (the yacht, 11 Dec: "Naming what it sees" for 9 min): past NAMING_GRACE_MS of naming it goes on by itself
  // with the measured part; the model's names, when they land later, reach it as an amendment
  let namingSince = 0;
  const pace = (d) => {
    if (!stage || stageKind !== "flow" || !stage.hold || !d) return;
    if (d.status !== "ready" || d.named === false) {
      if (d.status === "scouted" && !namingSince) namingSince = Date.now();
      if (namingSince && Date.now() - namingSince > _namingGraceMs) stage.goOn();
      else stage.hold("naming");
    }
    else if (d.ask && d.ask.reply) stage.hold("ask");
    else stage.goOn();
  };
  // THE WAY ON when a step gave up: the scout when the part was never measured, the naming when
  // it was. The watch goes on, so the fresh result lands where the old one would have.
  const retryFn = async (step) => { const d = await retryGeometryCheck(sessionId, step); told = ""; return d; };
  // THE LIVE LINE'S OWN "Try again": the step the check last reported, run again, and the line
  // follows the fresh check at once rather than at the next poll
  let retryAs = null, misses = 0, readySeen = false, confirmedSeen = false, fullDone = false, askedOnce = "";
  // SHSTAGE-2: THE SHELL CHECK runs on its own and lands after the check: the stage is told each time its view moves
  // (and the choice settled at Proceed), and only then
  // (WORD-tmp2: the size line too - "Sizing the mesh..." lands as sizes after the check is ready)
  const shellSigOf = (d) => JSON.stringify((d && d.fea && d.fea.shell) || null) + "|"
    + JSON.stringify((d && d.fea && d.fea.plan) || null) + "|"
    + ((d && d.confirmed && d.confirmed.fea_mesh_as) || "");
  let shellSig = "";
  // after Proceed the watch goes on, quietly, only for what the open stage still waits on: its mid-surface, or its plan
  const awaitsAfter = () => !!stage && (stage.awaitsShell() || (!!stage.awaitsViews && stage.awaitsViews()));
  const followShell = (d) => {
    if (!d || !stage) return;
    const sig = shellSigOf(d);
    if (sig !== shellSig) { shellSig = sig; safeUpdate(stage, d); }
  };
  const rowRetry = async () => {
    deps.notice.clear?.();
    let d;
    try { d = await retryFn(retryAs); } catch (e) {
      deps.notice.show("Could not run the geometry check again: " + e.message, "error");
      throw e;
    }
    if (d && d.progress) deps.checkProgress(d.progress, { retry: rowRetry });
    return d;
  };
  // `edits` is the stage's (or the card's) one line saying what the user changed on the form. It
  // is said once the server holds the answers, before the declaration that carries them all.
  const confirmFn = async (body, edits) => {
    // the confirm runs the intake's next turn on the server and can take a while on a big part: the working mark
    // stands in the chat meanwhile (a change sent after the confirmation moves nothing on, and shows nothing)
    let waiting = body && body.amend ? null : deps.pending();
    const clear = () => { if (waiting && waiting.remove) waiting.remove(); waiting = null; };
    const since = Date.now();
    let reply;
    try { reply = await confirmGeometryCheck(sessionId, body); } catch (e) {
      // THE REQUEST DIED BUT THE CONFIRMATION LANDED (dev, 12 Dec: the turn it carries ran past the server's request
      // limit, 503 after 300 s, with the confirmation already kept): the check says so, and the way on is that of a
      // turn that came back empty - never an error on a panel that has already gone
      const held = body && body.amend ? null : await landedConfirmation(sessionId);
      if (!held) {
        clear();
        // INFO-ONLY: a refusal that does not clear by itself is a question for the user, and the chat is where it is
        // asked - said once per wording (the stage sends the same facts again only after the chat's words moved them)
        const why = (e && e.message) || "";
        if (!(body && body.amend) && why && !goesOnLater(why) && why !== _refusalSaid) {
          _refusalSaid = why; deps.chat("assistant", why);
        }
        throw e;
      }
      reply = { ok: true, message: held.message || "", next: null };
    }
    clear();
    // the confirmation's short card says what stands; a second line listing the edits only repeated it
    void edits;
    if (reply.message) deps.chat("assistant", reply.message);
    // THE INTAKE PICKS UP: the confirm ran one chat turn for the user, and its reply is the next
    // question - or the dispatch, when nothing was left to ask. The turn's own words are the
    // application's ("continued_with"), never the user's: the Confirmed card above already says it.
    _checkState = "done"; _stageOpen = false;
    releaseHold();
    let next = reply.next;
    if (!reply.amended && !saysSomething(next)) {
      // NOTHING CAME WITH THE CONFIRMATION: the turn is asked for again, and if it still does not come the chat says
      // so with the way on - the screen never sits with no plan, no question and nothing to press
      waiting = deps.pending();
      const again = await pickUpAfterConfirm(sessionId, since);
      clear();
      if (getState.sessionId() !== sessionId) return reply;
      if (again) next = again;
      else if (!next || !next.brief) deps.chat("assistant", PICKUP_FAILED);
    }
    if (next) {
      if (next.reply && !startsRun(next)) deps.chat("assistant", next.reply);
      deps.choices(next.choices || [], sendText);
      if (next.card !== undefined) noteCard(next.card); else refreshCard(sessionId);
      deps.brief(next.brief);
      // ONE MORE MESSAGE AFTER THE PLAN (CFDREQ-37): the flow conditions the plan assumed, asked under the card
      if (next.then && next.then.reply) {
        deps.chat("assistant", next.then.reply); deps.choices(next.then.choices || [], sendText); }
      // NOTE-19: the reply comes later, with the card's poll of the reading - the mark waits where it will be
      if (next.engineer_reply) engineerLater(sessionId, next.engineer_reply, deps.pending());
      else if (next.reply_later && !next.reply) deps.replyLater(deps.pending());
      if (next.done && next.job_id) { disableInput(); deps.onJobStarted(next.job_id); }
    }
    return reply;
  };
  for (let n = 0; n < CHECK_POLL_MAX; n++) {
    if (getState.sessionId() !== sessionId) return;
    let d = null;
    try { d = await getGeometryCheck(sessionId); } catch { /* transient; try again */ }
    const status = d && d.status;
    if (d) _checkMode = d.check_mode || (d.route === "fea" ? "fea" : "");
    if (d && d.progress && d.progress.live) { n = 0; keepHolding(); }   // at work: not idle
    if (confirmedSeen) {
      // AFTER PROCEED THE WATCH IS QUIET: no live line, only the mid-surface the stage still waits on
      followShell(d);
      if (!awaitsAfter()) return;
      await new Promise((r) => setTimeout(r, CHECK_POLL_MS));
      continue;
    }
    if (d) {
      misses = 0; retryAs = d.retry || null;
      deps.checkProgress(d.progress || null, { retry: rowRetry });
    } else if (++misses >= CHECK_OFFLINE_AFTER) {
      deps.checkProgress(null, { offline: true, retry: rowRetry });
    }
    if (d && d.confirmed) {
      // A RELOAD AT THE PLAN STEP: the check was answered before this page was opened - the part is drawn again,
      // settled, so it is beside the plan and its faces can be picked (without it the parts model alone was drawn,
      // and a click on it could only turn it)
      if (!stage && !stageFailed && d.skin && (d.thermal || d.route)) {
        stageKind = kindOf(d);
        stage = _stage = await deps.geometryCheck(sessionId, d, confirmFn, retryFn);
        if (stage === null) stageFailed = true;
      }
      // answered, on the stage or the card, whatever the naming did afterwards
      // the part stays on the stage, settled, beside the rest of the intake (viewer/intake_view.js)
      _checkState = "done"; _stageOpen = false; releaseHold(); if (stage) (stage.settle || stage.release)();
      // THE SHELL CHECK TAKES MINUTES and the user may answer in seconds: an FEA stage whose settled choice is a
      // shell is told the check as it lands, until its mid-surface is drawn (or the run starts)
      // VIEW-2: so is one whose plan is still sizing - it goes on by itself, and the plan lands after Proceed: told it,
      // the stage puts its Sizes switch on the part (12 Dec, V2 live: the watch stopped here and the switch never came)
      if (stage && stage.awaitsShell) { safeUpdate(stage, d); shellSig = shellSigOf(d); confirmedSeen = awaitsAfter(); }
      // THE NAMES CAN LAND AFTER THE PART WENT ON (past the naming's grace, D1): a flow screen is told the named check
      // once it is in and sends the names on as an amendment (geometry_stage update); until then the watch waits
      if (stage && stageKind === "flow" && !confirmedSeen) {
        if (d.status === "scouted" || d.named === false) { await new Promise((r) => setTimeout(r, CHECK_POLL_MS)); continue; }
        if (d.status === "ready") safeUpdate(stage, d);
      }
      if (!confirmedSeen) return;
      await new Promise((r) => setTimeout(r, CHECK_POLL_MS));
      continue;
    }
    if (stage && d && d.skin && (d.thermal || d.route) && kindOf(d) !== stageKind) {
      try { stage.release(); } catch (e) { console.warn("geometry stage: release failed", e); }
      stageKind = kindOf(d);
      stage = _stage = await deps.geometryCheck(sessionId, d, confirmFn, retryFn);
      if (stage === null) stageFailed = true;
      noteStageOpen(!!stage && holds()); pace(d);
    }
    // RENDER FIRST (Areen, 10 Dec): THE PART IS DRAWN THE MOMENT IT IS MEASURED, before anything is said - no
    // question first. The chat stays open and a click on the part picks a face; the words then open the stage for
    // what they asked (the block above, on the next poll that carries the route)
    if (!stage && !stageFailed && !viewFailed && d && d.skin && !d.thermal && !d.route && !d.confirmed
        && (status === "scouted" || status === "ready")) {
      stageKind = "view";
      stage = _stage = await deps.geometryCheck(sessionId, { ...d, view: true }, confirmFn, retryFn);
      if (stage === null) viewFailed = true;
    }
    if (status === "off" || status === "unsupported" || (status === "failed" && !stage && !d.retry)) {
      if (status === "failed" && d.reason) {
        deps.notice.show("The geometry check could not read this file; the questions will "
          + "cover it instead.", "warn");
      }
      _checkState = "over"; _stageOpen = false;
      startSays(NOT_DRAWN);
      releaseHold();                               // nothing to wait for any more
      return;
    }
    if (status === "failed" && !stage) {
      // THE CHECK GAVE UP BEFORE THE PART WAS DRAWN - a drawing that took too long, a worker
      // that died - and can be run again. Said once per outcome, with the way on: try again, or
      // carry on in the chat, which asks what the picture would have settled. The watch goes on:
      // a retry, or a slow worker landing after all, brings the check back.
      const key = "failed|" + (d.reason || "");
      if (told !== key) {
        told = key;
        deps.notice.show("The geometry check did not finish: " + (d.reason || "it gave up")
          + ". Try again, or carry on in the chat.", "warn",
          { sticky: true, action: "Try again", onAction: () => {
            deps.notice.clear();
            retryFn(d.retry).catch((e) => deps.notice.show("Could not run the geometry check again: " + e.message, "error"));
          } });
      }
      _checkState = "over"; _stageOpen = false;
      startSays(NOT_DRAWN);
      releaseHold();
    } else if (status === "failed" && stage) {
      // the naming gave up after the stage opened: the code's labels stand, the user proceeds -
      // or runs the naming again from the stage, so the watch goes on
      safeUpdate(stage, d); _checkState = "ready";
      noteStageOpen(holds());
      if (!d.retry) return;
    } else if (status === "scouted") {
      // THE STAGE OPENS ONCE THE PURPOSE IS KNOWN (`route`: what the user said the mesh is for):
      // an FEA part gets its own stage, never the flow form with its stickers. A thermal model's
      // file says it all by itself, so it opens at once.
      if (d.skin && !stage && !stageFailed && (d.thermal || d.route)) {
        stageKind = kindOf(d);
        stage = _stage = await deps.geometryCheck(sessionId, d, confirmFn, retryFn);   // null: cannot draw
        if (stage === null) stageFailed = true;
        // the part is on the stage (a preview while a big file is still measured): a thermal panel holds the box
        else { noteStageOpen(holds()); pace(d); }
      }
      if (stage) { safeUpdate(stage, d); pace(d); }   // the banner: waiting on the chat, the unit, or the naming
    } else if (status === "ready" && d.named !== false && (!stage || stageKind === "view") && !stageFailed
               && !(d.thermal || d.route)) {
      // NAMED BEFORE THE PURPOSE WAS SAID: the stage waits for the user's words, as it does on a scouted check. It
      // used to open here anyway - as the flow form, whatever the user then said ("fea" in the chat, 5 Dec: the
      // chat said "an FEA mesh" beside the fluid, far field and flow rows) - and the watch then stopped, so no
      // later poll could turn it into the FEA stage
    } else if (status === "ready" && d.named !== false) {
      // NAMED ON THE PREVIEW (a big file whose full reading is still running): the watch goes on
      // until that reading lands, and the stage is handed the check once more when it does - not
      // on every poll, which would re-draw the form under the user
      const waitingFull = !!d.named_on_preview;
      if (fullDone) {
        // THE SHELL CHECK LANDS AFTER THE CHECK IS READY (it starts with the FEA naming): the stage is told
        // only when the shell view moves, never the whole check on every poll
        followShell(d);
      } else if (!readySeen || !waitingFull) {
        _checkState = "ready";
        if (stage) safeUpdate(stage, d);
        else if (!readySeen) {
          stageKind = kindOf(d); stage = _stage = await deps.geometryCheck(sessionId, d, confirmFn, retryFn); }
        if (stage) { noteStageOpen(holds()); pace(d); }
        else if (isHeld()) releaseHold();
      }
      // THROUGH OR AROUND, still undecided once the part is named (FLOW-4): the server asked its one question,
      // drawn here with its two buttons beside the stage; a press sets the stage's form (sendText)
      // (asked once: the watch goes on below, and the same question is never said twice)
      if (d.ask && d.ask.reply && d.ask.reply !== askedOnce) {
        askedOnce = d.ask.reply; deps.chat("assistant", d.ask.reply); deps.choices(d.ask.choices || [], sendText);
      }
      readySeen = true; pace(d);
      if (!waitingFull && !fullDone) { fullDone = true; shellSig = shellSigOf(d); }
      // THE WATCH GOES ON UNTIL PROCEED. An FEA stage waits on its shell check and its size line (dev, 7 Nov; WORD-
      // tmp2) - and any open stage can still be the wrong analysis: the user may say "fea" (or "CFD") in the chat
      // before Proceed, and only a later poll re-opens the stage as that one (above). A confirmed check ends it.
    }
    // the part could not be drawn on this page: the view says so rather than "Reading" for good
    if (stageFailed || viewFailed) startSays(NOT_DRAWN);
    await new Promise((r) => setTimeout(r, CHECK_POLL_MS));
  }
  // the watch gave up: the line says so and stops, instead of counting up for good - unless the check was done and
  // the watch was only keeping the open stage on the analysis the user said
  if (getState.sessionId() === sessionId && !fullDone) deps.checkProgress(null, { ended: true });
}

/* AFTER A RUN ENDS THE CONVERSATION GOES ON. The next message starts another run on the same
   geometry, with the last requirements as the proposal - the server takes it from there. The two
   common answers get a chip each so they are one click; anything typed works the same way. The
   offer is made only while this page holds the session: a deep-linked run has no conversation
   here to continue. */
const RUN_AGAIN_TEXT = "Run it again with the same requirements.";
let _offerEl = null;

export function offerNewRun() {
  clearNewRunOffer();
  const inner = $("input-inner");
  if (!getState.sessionId() || !inner) return;
  const row = document.createElement("div");
  row.className = "rerun"; row.id = "rerun";
  const lead = document.createElement("span");
  lead.className = "rerun-lead"; lead.textContent = "Next:";
  const again = document.createElement("button");
  again.type = "button"; again.className = "rerun-chip"; again.id = "rerun-again";
  again.textContent = "Run again";
  again.onclick = () => sendText(RUN_AGAIN_TEXT);
  // ONE PLACE TO TYPE (14 Dec): the old second button only pointed at this box - the box itself is that
  row.append(lead, again);
  inner.parentElement.insertBefore(row, inner);
  _offerEl = row;
}

export function clearNewRunOffer() {
  if (_offerEl) { _offerEl.remove(); _offerEl = null; }
}

/* A REPLY THAT STARTS A RUN is answered by the run's box, drawn next. Its words ("accepted and queued … Job ID: …")
   are not kept in the conversation, so a reload could never draw them again: live and reloaded read the same. */
function startsRun(d) {
  // (a reply that names the run already going - a message sent during it - starts nothing: its words are said)
  return !!(d && d.done && d.job_id && !(String(d.job_id) === String(getState.jobId() || "") && !isTerminal()));
}

async function send() {
  const inp = $("chat-input");
  // a file still uploading: the send waits for it (its chip shows it going)
  if (chips.busy("chat")) await idle("chat");
  // a workspace package may take typed words itself (registry.chat.interceptSend): then nothing is sent
  const typed = inp.value.trim();
  if (typed && wsReg.interceptSend(typed)) { inp.value = ""; autoResize(inp); syncSend(); return; }
  // THE ONE SEND: the words, the faces picked and the pictures attached - all of it to the AI mesh engineer
  await sendText(typed, { extra: chips.payload("chat") });
}

/* THE ONE SEND is ready when there are words, a picked face or an attached picture - a picture still going up too:
   Send pressed then waits for it (send), as Enter does, so a picture sent on its own is never a click that does
   nothing. */
export function syncSend() {
  const btn = $("send-btn"), inp = $("chat-input");
  if (!btn || !inp || inp.disabled) return;
  const p = chips.payload("chat");
  btn.disabled = !(inp.value.trim() || p.attachments.length || p.faces.length || chips.busy("chat"));
}

/* `extra`: what the message carries beside its words - the files attached and faces picked under the box
   (shell/chips.js payload); with either, the words may be empty. A button's own words carry nothing. */
async function sendText(txt, { extra = null, drawn = null } = {}) {
  const sessionId = getState.sessionId();
  if (txt && noPart()) { holdWords(txt); return; }
  // "About #7" goes with every message while it is set, a button's words too (data for Opus, never words); a card's
  // own context (registry.chat.send(text, {context})) goes instead when it names one
  const context = extra && extra.context && Object.keys(extra.context).length ? extra.context : wsReg.getContext();
  if (Object.keys(context).length) extra = { attachments: [], faces: [], ...(extra || {}), context };
  else if (extra && extra.context) { extra = { ...extra }; delete extra.context; }
  const carries = !!(extra && ((extra.attachments || []).length || (extra.faces || []).length));
  if ((!txt && !carries) || !sessionId) return;
  const closeTurn = openTurn();
  try { await sendTurn(txt, sessionId, extra, carries, drawn); } finally { closeTurn(); }
}

/* `drawn`: the bubble these words already stand in (typed before the part): they are sent, never drawn twice, and what
   is being typed now stays in the box. */
async function sendTurn(txt, sessionId, extra, carries, drawn = null) {
  const inp = $("chat-input");
  // the chips this message carries (chips.payload's own rule): only they go once it is in
  const carried = carries ? chips.items("chat").filter((i) => !i.pending && i.value != null).map((i) => i.key) : [];
  clearNewRunOffer();
  if (!drawn) { inp.value = ""; autoResize(inp); }
  // the user's bubble shows what they attached, as the conversation will show it after a reload
  const shown = carries ? { attachments: sentRows("chat"), faces: extra.faces, sid: sessionId } : null;
  const bubble = drawn || deps.chat("user", txt, shown);
  disableInput();
  // THE REPLY IS ON ITS WAY (NOTE-18): a requirement at the plan step is read before it is answered - a quiet
  // "Reading…" stands where the reply will be, and goes whatever comes back
  const waiting = deps.pending();
  try {
    // NOTE-19: a reading that takes longer than the send waits: the send answers at once, "Reading…" stays, and
    // the reply comes with the card's poll of the reading (no request is held open for it)
    // a change on the part's panel still on its way goes first: "Proceed" then runs with it
    await flushIntake();
    const d = await sendMessage(sessionId, txt, extra || {}).then(
      (r) => { if (waiting && waiting.remove && !(r && r.reply_later)) waiting.remove(); return r; },
      (err) => { if (waiting && waiting.remove) waiting.remove(); throw err; });
    // the chips go only once the message is in: a refused send keeps the pictures, files and faces - and a face
    // picked while "Reading…" stood stays under the box for the next message
    if (carries) { chips.clear("chat", { keys: carried }); sayUnder("chat", ""); }
    if (!startsRun(d) && (!d.reply_later || (d.engineer_reply && d.reply))) deps.chat("assistant", d.reply);
    deps.choices(d.choices || [], sendText);
    noteCard(d.card);
    deps.brief(d.brief);
    followCheckAfterWords(sessionId);
    // NOTE-spec1: the words go into "Your model" on the part; its one question, when it has one, is asked here once
    if (!d.done) modelAfterWords(sessionId).then((ask) => { if (ask && getState.sessionId() === sessionId) deps.chat("assistant", ask); });
    // ONE MORE MESSAGE AFTER THE PLAN (CFDREQ-37): the flow conditions the plan assumed, asked under the card
    if (d.then && d.then.reply) { deps.chat("assistant", d.then.reply); deps.choices(d.then.choices || [], sendText); }
    if (d.engineer_reply) {
      // (a reply said now - the plan step's first line - goes above the mark: the engineer's answer comes under it)
      let w = waiting;
      if (d.reply && !startsRun(d)) { if (w && w.remove) w.remove(); w = deps.pending(); }
      engineerLater(sessionId, d.engineer_reply, w);
    } else if (d.reply_later) deps.replyLater(waiting);
    // THE FLOW THE USER SAID (the flow-kind question's buttons): the open stage's form takes it before Proceed
    if (d.stage_flow && _stage && _stage.preset) _stage.preset(d.stage_flow);
    if (d.restage) {
      reopenStage(sessionId);
      return;
    }
    // (a message answered while ITS run goes names that run: its box is drawn already - never a second one; the box
    // stays open and says again that the run is going)
    const ofThisRun = !!(d.done && d.job_id && String(d.job_id) === String(getState.jobId() || ""));
    if (ofThisRun && !isTerminal()) holdForRun();
    else if (d.done && d.job_id && !ofThisRun) deps.onJobStarted(d.job_id);
    // A CHANGE ASKED HERE ON THE DELIVERED MESH (CHAT-llm13): its reply is said above; the run is a change - that mesh
    // held as "being changed", its faces ringed on the new one
    else if (d.change_of && d.job_id) deps.onChangeStarted(d.change_of, d.job_id, { faces: d.change_faces || [], sessionId });
    else if (_stageOpen || String(d.reply || "").startsWith(DRAWING_PREFIX)) holdForDrawing();
    else enableInput();
  } catch (e) {
    if (carries) {
      // A SEND THAT CARRIED SOMETHING, REFUSED: the words go back in the box, the chips stay, the server's one line
      // under the box - the user fixes it and sends again (no bubble left for a message that was not taken)
      if (bubble && bubble.remove) bubble.remove();
      inp.value = txt; autoResize(inp);
      if (e.status !== 401) sayUnder("chat", (e && e.message) || "That was not sent. Try again.");
    } else if (e.status !== 401) {
      deps.chat("assistant", "Could not send that: " + e.message + ". Try again.");
    }
    if (_stageOpen) holdForDrawing(); else enableInput();
  }
}

/* NOTE-spec17: the plan card is drawn again from the server each time the "Your model" card is read from new words or
   edited, so both say the same thing without a reload. Only before a run: a running or finished job's card stands. */
export async function planAfterModel(sessionId) {
  if (!sessionId || getState.sessionId() !== sessionId) return false;
  let h = null;
  try { h = await getChatHistory(sessionId); } catch (e) { h = null; }
  if (!h || !h.brief || h.job_id || getState.sessionId() !== sessionId) return false;
  noteCard(h.card);
  deps.brief(h.brief);
  return true;
}
onModelChanged(planAfterModel);

/** AN UNFINISHED CONVERSATION, REOPENED (a reload mid-intake): the session is this page's again, the upload is
 *  done, the open step's buttons and the plan card are drawn as the history serves them, and the box is open on
 *  that step. The geometry check is watched again, so a stage still waiting on Proceed opens where it was. */
export function resumeSession(sessionId, history, { watch = true } = {}) {
  setState.sessionId(sessionId);
  const lbl = $("file-label");
  if (lbl && history && history.geometry_filename) { lbl.textContent = lbl.title = history.geometry_filename; lbl.className = "ready"; }
  const inp = $("step-file-input"); if (inp) inp.disabled = true;
  startSays("");
  clipSays();
  deps.choices((history && history.choices) || [], sendText);
  _reading = null;
  noteCard(history && history.card);
  refreshCard(sessionId);              // (how the part's reading goes is the card read's, not the history's)
  if (history && history.brief) deps.brief(history.brief);
  enableInput();
  if (watch) watchGeometryCheck(sessionId);
}

/** A REPLY OPUS WAS STILL WRITING WHEN THE PAGE WAS RELOADED (chat history's engineer_reply, pkg 05 0d819a92b): the
 *  page waits for it again exactly as after a send - the mark under the last message, then the reply in its place
 *  (session 4605dd21: the poll stopped at a reload and Areen's message looked unanswered). */
export function resumeEngineerReply(sessionId, key) {
  if (!sessionId || !key || getState.sessionId() !== sessionId) return;
  engineerLater(sessionId, key, deps.pending());
}

/** A FINISHED RUN'S CONVERSATION, REOPENED BY LINK (R-01): the session is this page's again, so a question or a change
 *  goes to it. Its upload is done: no second upload into it. The caller opens the box for the next word. */
export function continueSession(sessionId) {
  setState.sessionId(sessionId);
  const inp = $("step-file-input"); if (inp) inp.disabled = true;
}

/* Where the chat's own controls sit (Stop / Send now / Send, package 02): a box right before Send, laid out as if its
   children were the row's own (display: contents), so an empty one changes nothing. */
function controlsHost() {
  let host = $("chat-controls");
  const btn = $("send-btn");
  if (!host && btn) {
    host = document.createElement("div");
    host.id = "chat-controls";
    host.style.display = "contents";
    btn.insertAdjacentElement("beforebegin", host);
  }
  return host || null;
}

/** Say something in the chat for the user, as if typed (a note that chooses the engine). */
export function say(text) { return sendText(String(text || "").trim()); }

export function mountComposer() {
  // Fill the picker's advisory accept list from the backend, so what the browser OFFERS and what
  // the server ACCEPTS cannot drift. Left empty when capabilities are unavailable: the picker
  // then offers every file and the server refuses anything unsupported.
  loadIntakeFormats().then((intake) => {
    const input = $("step-file-input");
    if (input) input.setAttribute("accept", acceptAttribute(intake));
    // The same response drives the empty view's format line, so the picker's accept list and
    // the sentence a user reads can never name different formats.
    if (intake) startFormats(supportedCopy(intake), shortSupportedCopy(intake));
  });
  // several files picked together are one assembly (each part its own file)
  $("step-file-input").multiple = true;
  $("step-file-input").addEventListener("change", function () {
    uploadFiles(this.files);
    this.value = "";          // the same file can be picked again after a refusal
  });

  document.body.addEventListener("dragover", (e) => {
    e.preventDefault(); document.body.classList.add("dragover");
  });
  document.body.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget) document.body.classList.remove("dragover");
  });
  document.body.addEventListener("drop", (e) => {
    e.preventDefault(); document.body.classList.remove("dragover");
    uploadFiles(e.dataTransfer.files);
  });

  $("send-btn").addEventListener("click", send);
  // THE CHIP ROW under the chat box: files attached and faces picked, empty and hidden until there is one
  chips.mount("chat", $("input-inner"), { input: $("chat-input") });
  // the "About #7" chip sits above the box (empty and hidden until a build, a point or an input is clicked)
  chips.mountAbout($("input-inner"));
  // THE CHAT FOR THE WORKSPACE PACKAGES (workspace/registry.chat): their sends go the one way a typed message goes
  wsReg._bindChat({
    send: (text, { context } = {}) => sendText(String(text || "").trim(), { extra: context ? { context } : null }),
    press: (of, tell) => pressCard(of || {}, tell || undefined),
    repair: (choice) => chooseRepair(choice),
    card: () => ({ card: _card, part_reading: _reading }),
    stopTurn: () => { const sid = getState.sessionId(); return sid ? stopTalk(sid) : Promise.resolve(null); },
    controlsHost,
  });
  // the one Send follows the words and the chips
  $("chat-input").addEventListener("input", syncSend);
  chips.listen((name) => { if (name === "chat") syncSend(); });
  // the paper-clip, Ctrl+V of a picture and a drop on the box (shell/attach.js), for the chat box and the notes box
  mountAttach();
  // a part file in the chat box after the run ended is the next part (newPartFrom); and a fresh page takes one over
  // (and before there is a part, it is the part: whatever kind it is, the server's list says if it opens)
  onPartFiles((files) => { if (!noPart()) return newPartFrom(files); uploadFiles(files); return true; });
  onPickPart(pickPart);
  watch("sessionId", clipSays);
  takeNextPart();
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  });
  $("chat-input").addEventListener("input", function () { autoResize(this); });
}
