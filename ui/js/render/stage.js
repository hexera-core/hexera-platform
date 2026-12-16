// Responsibility: Render everything inside the stage - the conversation, the brief, the timeline, the result.
// Owns: the lane registry, the shared mutable DOM state every event card attaches to.
// Boundaries: it renders; it does not fetch, open a socket, read an event's meaning, or open the viewer.

/* THE STAGE: everything that renders inside #stage - the conversation, the structured brief,
 * the process timeline and its event cards, and the final result.
 *
 * One module because it is one surface with one reason to change ("what the timeline shows"),
 * and because the lane registry is shared mutable DOM state that would have to be passed
 * around if the cards were split into separate files for their own sake.
 *
 * It renders. It does not fetch, does not open sockets, and does not decide what an event
 * means - `core/events.js` does that and calls in. When the run finishes it ANNOUNCES the
 * result through `onResult`; it does not open the viewer itself, which is what removed the old
 * stage <-> viewer cycle.
 */
import { esc, fmtDur, mdBlock, mdChat, plainName } from "../core/format.js";
import { typeOut } from "./reveal.js";
import * as chips from "../shell/chips.js";
import { prettyText } from "../core/engineering_text.js";
import { attemptsLabel, reasoningHeader } from "../core/events.js";
// the run box's four rows and which backend stage feeds which: the one table, for every route
import { DESIGNS_IN, ROWS, ROW_KEYS, STAGE_ROW, engineWords, rowDef, rowFor, startsBuild } from "../core/run_rows.js";
import { applyFlow, bindAxis, bindUnit, displayText, followAxis, followSuggestion, followUnit, formHtml, markConfirmed,
  readForm, shown, sizeWords, unitChoiceHint, unitChoiceNeeded, unitOf } from "./geometry_form.js";
// the card keeps the user's answers through a re-draw and says back what they changed
import { changedAnswers, editsLine, noteDrawn, servedProposal } from "./geometry_form.js";
// a thermal model (an ECXML upload) has its own panel, card or stage alike
import { bindThermalPanel, thermalPanelHtml } from "./thermal_form.js";
// an FEA part has its own panel too: its size, unit, bodies and clean check, and no flow form
import { bindFeaPanel, dropPlan, feaPanelHtml, followAssembly, followClean, followMeasure, followMeshAs, followPlan } from "./fea_form.js";
// the run box's live line: what the running row is doing now, in plain words
import { createRunProgress } from "./run_progress.js";
// THE ONE FORMAT: the five build steps, the one caption under the one bar, each section's fixed facts
import { BUILD_KEYS, RUNNING, attemptHeading, caption, designFacts, elapsedWords, engineFacts, engineLabel, isMended, isNewTry, stepOf,
  stepTitle, verdictWords } from "../core/run_format.js";
// the repair lane's words: every line it shows is built there, from the typed event
import { foundWords, headlineOf, meshersLine, progressLine, statusOf } from "../core/repair_words.js";
// the lane's last line for a repair parked for a person: the API's own words (pipeline/repair_attempt._WAITING_LINE)
const WAITING_LINE="Some fixes change your part more than is applied without your approval: they are waiting for your review";
import { barWidth } from "./check_progress.js";
// the closing message of a finished run, as a summary rather than a wall of lines
import { asksWords, outcomeHtml } from "./outcome.js";
// the "Reviewing the mesh" row's words in view, as one story with the run's verdict
import { NUMBERS_ONLY, pictureSrc, reviewEnd, reviewHtml, reviewMark } from "./review_row.js";
// the empty stage seats the upload button in its drop zone, and hands it back when it fills
import { returnUploadButton, seatUploadButton } from "./dropzone.js";
// the plan card's mesh rows in plain words, and the checks a user can act on
import { cardChecks, planRows } from "./plan_card.js";
import { runThinking, thinkingHtml } from "./thinking.js";
const Run = createRunProgress();
/* the progress box's header while a change to a delivered mesh is applied (Stage.changeRun) */
export const CHANGE_TITLE = "Applying your change";

/* The lightbox is its own DOM region (#lb) but too small to be its own module. */
export function openLightbox(src, look = false) {
  const im = document.getElementById("lb-img");
  im.src = src;
  im.classList.toggle("e-look", !!look);   // a see-through user's copy: the viewport's gradient behind it
  document.getElementById("lb").classList.add("open");
}
export function closeLightbox() {
  document.getElementById("lb").classList.remove("open");
}

/* Installed by the entrypoint. The stage tells the application a run finished and hands over
   the data; the application decides whether that means opening a viewer. */
let onResult = () => {};
export function setResultHandler(fn) { onResult = fn || (() => {}); }

/* Installed by the entrypoint. The card's Cancel control only says the user asked to stop the
   run; asking them to confirm and calling the API belong to the application, not the renderer. */
let onCancel = () => {};
export function setCancelHandler(fn) { onCancel = fn || (() => {}); }
/* NOTE-42: THE PLAN CARD'S NUMBERS FOLLOW WHAT WAS TYPED. The card was drawn with the reply, before the typed sizes
   were costed (the cost lands with the checklist's poll), and never drawn again: it showed "Base size 11.5 mm: our
   default ... about 360k" while the run built 103k at the 5 mm typed (K01, 11 Dec). Told each time the cost lands or
   changes, whoever draws the plan draws it again from the server. */
let onPlanCost = () => {};
export function setPlanCostHandler(fn) { onPlanCost = fn || (() => {}); }
const costKey = (m) => (m && m.cost && m.cost.after ? JSON.stringify(m.cost.after) : "");

/* What each lane mark means, in words: the dot's title and its name for a screen reader. The
   marks themselves are drawn by css/theme.css; `Stage.markOf` decides which one a lane earns. */
/* how many design decisions the design row shows folded: the rest open with the row */
const DESIGN_SHOWN = 4;
/* how many of the mesher's steps the build row shows folded: the NEWEST, the older ones open with the row (a shell
   run says a line per quality pass, and a long run says many) */
const BUILD_SHOWN = 4;
/* WORD-tmp3: what a numbered step is a step OF: "Quality pass 4: worst warpage ..." -> "Quality pass #", "Mesh 3 is the
   best so far: ..." -> "Mesh # is the best so far"; null for a step with no number before its colon ("First mesh done:
   9,412 elements") */
export const stepKind = (t) => {
  const m = String(t || "").match(/^([A-Za-z][^:]{0,60}?):/);
  return m && /\d/.test(m[1]) ? m[1].replace(/\d[\d,.]*/g, "#") : null;
};

const MARKS = {
  done: "finished", bad: "did not pass", back: "sent back for a rebuild",
  warn: "finished with a warning", nomesh: "no mesh was built here", ended: "stopped",
  skip: "nothing to do here",
};

/* THE RUN HEADER'S MARK ONCE IT ENDED, by how it ended (the header's `r-` class): drawn in the ring's place */
const TICK = '<path class="end-glyph" d="M7.5 12.4l3 3 6-6.6"/>';
const END_GLYPH = {
  pass: TICK, notes: TICK,
  concerns: '<path class="end-glyph" d="M12 7.2v6"/><path class="end-glyph" d="M12 16.6v.2"/>',
  "repair-warn": '<path class="end-glyph" d="M12 7.2v6"/><path class="end-glyph" d="M12 16.6v.2"/>',
  fail: '<path class="end-glyph" d="M8.6 8.6l6.8 6.8M15.4 8.6l-6.8 6.8"/>',
  cancelled: '<path class="end-glyph" d="M8 12h8"/>', "repair-info": TICK,
};

/** A tool call in words: the backend's public label, else its name with the underscores gone
 *  ("zoom_to_region" -> "Zoom to region"). */
export function toolWords(ev){
  const s=String((ev&&(ev.public_label||ev.tool_name))||'').replace(/[_-]+/g,' ').trim();
  return s?s.charAt(0).toUpperCase()+s.slice(1):'';}
/** True for text that is a JSON object or list, whole or in part - never shown as reasoning. */
export function looksLikeJson(text){
  const t=String(text||'').trim();
  return /^[\[{]/.test(t)||(t.match(/"[^"\n]{1,60}"\s*:/g)||[]).length>=2;}
/** Reasoning as a person reads it: no JSON drafts, no markdown stars. '' when nothing is left. */
export function plainReasoning(text){
  if(!text||looksLikeJson(text))return '';
  return String(text).replace(/\*\*([^*]+)\*\*/g,'$1').trim();}

/** WHAT A MESSAGE OR A NOTE CARRIES, as the user sees it: a small thumbnail per picture and a chip per file, each
 *  opening the stored file (shell/attach.js fills the thumbnail and opens it), then a chip per face picked. `sid` is
 *  the conversation the files belong to (a run's page shows its own session's). '' with none. */
export function attHtml(rows,faces,sid){
  const sidA=sid?` data-sid="${esc(sid)}"`:'';
  const a=(rows||[]).filter(r=>r&&r.id).map(r=>r.kind==='image'
    ?`<a class="att att-img" href="#" data-att="${esc(r.id)}"${sidA} title="${esc(r.name||'')}"><img alt="${esc(r.name||'picture')}"></a>`
    :`<a class="box-chip att att-file" href="#" data-att="${esc(r.id)}"${sidA}><span class="box-chip-label">${esc(r.name||'file')}</span></a>`);
  const f=(faces||[]).filter(x=>x&&(x.label||x.id)).map(x=>`<span class="box-chip box-chip-face att-face" title="${esc(x.label||x.id)}"><span class="box-chip-label">${esc(x.label||x.id)}</span></span>`);
  return a.length+f.length?`<div class="att-list">${a.join('')}${f.join('')}</div>`:'';}

export const Stage = {
  // The empty state names no formats. It used to say "(STL or STEP)" while the server accepted
  // four, so a user holding a .vtp or .iges read that their file was unsupported and never tried
  // it - the picker offered it, the server accepted it, and only this sentence disagreed. The
  // list now comes from the capability response through `setSupportedCopy`, and until that
  // arrives the copy stays format-neutral rather than guessing.
  // The empty stage is a drop zone: one invitation, the upload button (seated by dropzone.js) and
  // the server's own format line in small type.
  mount(){returnUploadButton();document.getElementById('stage').innerHTML='<div class="scroll"><div class="chat-col" id="cc"><div id="empty" class="drop"><div class="drop-box">'
      +'<svg class="drop-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 15V4M8 8l4-4 4 4M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/></svg>'
      +'<p id="empty-lead">Drop a CAD or mesh file here</p><p class="empty-sub">It shows up right away. Click on it and say what you need.</p>'
      +'<span class="drop-slot"></span><p id="empty-formats"></p></div></div></div></div>';
    seatUploadButton();
    this._followScroll();
    clearInterval(this._tick);this.proc=null;this._briefEl=null;this._briefSig='';
    const bar=document.getElementById('plan-bar');if(bar)bar.remove();
    this._reset();},
  /* A RUN STARTS IN THE CONVERSATION. Nothing said so far is cleared: the last run's box (if any) stays where it
     is, finished, and gives up the live ids; the plan card stays as approved, without the notes box the run can
     no longer take. The next box is drawn at the end of the conversation (ensureProc), under the message that
     started the run - live and on a reload alike (core/conversation.js). */
  newRun(){
    clearInterval(this._tick);
    const p=this.proc;
    if(p){p.querySelectorAll('[id]').forEach(e=>e.removeAttribute('id'));
      const cb=p.querySelector('.proc-cancel');if(cb){cb.hidden=true;cb.onclick=null;}}
    // the plan bar (the list and Proceed) belongs to the plan step: the run's own account says what was applied
    const bar=document.getElementById('plan-bar');if(bar)bar.remove();
    this.proc=null;this._briefEl=null;this._briefSig='';
    this._reset();},
  // what belongs to one run, cleared for the next
  _reset(){
    this.nodes={};this.rows=null;this._activeKey=null;this._building=false;this._ev=null;this._unit='';this.proc=null;this.tl=null;
    // the run started (or a new conversation): the card's model gives its GL context back
    clearTimeout(this._pmTimer);if(this._pmDrop)this._pmDrop();this._pm=null;
    if(this._pmWaiting&&this._pmWaiting.remove)this._pmWaiting.remove();this._pmWaiting=null;this._pmOpen=null;this._pmHover=null;this._pmHoverPart=null;this._pm3dFailed=false;
    if(this._pmSaves){this._pmSaves.forEach(t=>clearTimeout(t));this._pmSaves.clear();}
    // A NEW RUN STARTS CLEAN. The attempt the last run ended on, the attempts that built and a
    // mesh bar a run left open when it ended mid-mesh all belonged to that run: kept, the next
    // run's "Attempt 1" header went missing and its mesh bar never appeared (the old, detached
    // one still counted as open).
    this._att=null;this._attSep=null;this._built=new Set();this._seq=0;this.meshBar=null;this._ended=false;
    // the build's attempts (each with its steps), the machine sentence and a switch of engine waiting for its attempt
    this._tries=[];this._triesOf=0;this._machine='';this._switchWhy='';this._noun='';
    // ...and so did the stopped clock and the last event's time
    this.finished=false;this._evt=0;this._t1=0;this._shownMax=0;Run.reset();
    // the repair lane and a repair-only run's shape are the run's own
    this._rr=null;this._repairOnly=false;
    // a change to a delivered mesh names its box so (changeRun)
    this._changeRun=false;},
  // Fill the empty state's format line from the SERVER's capability description. Advisory and
  // best-effort: when capabilities are unavailable the line stays empty and the neutral lead
  // sentence still invites an upload, because the server is the authority on what it accepts.
  // one short line (e.g. "STEP, IGES, STL, OBJ and 20 more"); the full list opens under it
  setSupportedCopy(text,short){const el=document.getElementById('empty-formats');if(!el)return;
    const esc=t=>String(t).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
    el.innerHTML=!text?'':short?`<details class="drop-formats"><summary>${esc(short)}</summary>${esc(text)}</details>`:esc(text);},
  col(){return document.getElementById('cc');},
  /* THE CONVERSATION FOLLOWS THE NEWEST LINE ONLY WHILE THE READER IS AT IT. Scrolled up to read, it stays where
     they put it however the run updates; back at the bottom, it follows again. `force` is for what the user just
     did or must see: their own message, a run's box appearing. */
  scrollBottom(force){const s=document.querySelector('#stage .scroll');if(!s)return;
    if(!force&&this._follow===false)return;
    s.scrollTop=s.scrollHeight;this._follow=true;this._ownTop=s.scrollTop;},
  // a scroll the page made itself is not the reader's: only theirs decides whether it follows
  _followScroll(){const s=document.querySelector('#stage .scroll');this._follow=true;this._ownTop=null;if(!s)return;
    s.addEventListener('scroll',()=>{if(s.scrollTop===this._ownTop)return;this._ownTop=null;
      this._follow=s.scrollHeight-s.scrollTop-s.clientHeight<48;},{passive:true});},
  clearEmpty(){returnUploadButton();document.getElementById('empty')?.remove();},
  // There is ONE assistant identity in this product and it is Hexera - the same
  // one that took the request also delivers the result, so the default names it
  // rather than leaving a generic "Assistant" to sign off the run. `who` only
  // overrides that when some other party is speaking.
  // Assistant text is shown as an engineer prints it (prettyText): y⁺ = 30–300 rather than the
  // \(y^+=30\text{–}300\) an older stored reply may carry, and 40 m/s never split across a line.
  // The user's own words are shown exactly as they typed them.
  // `extra`: what a user's message carried ({attachments, faces, sid}) - drawn above their words, or alone
  chat(role,text,who,extra){this.clearEmpty();const g=document.createElement('div');g.className='im '+(role==='user'?'user':'assistant');
    if(role==='user'){const att=extra?attHtml(extra.attachments,extra.faces,extra.sid):'';
      g.innerHTML=`<div class="who">${esc(who||'You')}</div>${att}${String(text||'').trim()||!att?`<div class="bub">${mdBlock(text)}</div>`:''}`;}
    // A REPLY AS FORMATTED TEXT (core/format.mdChat): paragraphs, lists, bold and tables, never raw HTML
    else g.innerHTML=`<div class="who">${esc(who||'Hexera')}</div><div class="txt md">${mdChat(prettyText(displayText(text)))}</div>`;
    this.col().appendChild(g);this.scrollBottom(role==='user');
    // a reply that just arrived, whole and checked, is typed out quickly (render/reveal.js); a reopened one shows whole
    if(role!=='user'&&extra&&extra.typed)typeOut(g.querySelector('.txt'));
    return g;},
  // A REPLY ON ITS WAY (NOTE-18): the working mark where it will be (render/thinking.js); the composer removes it
  // when the reply comes
  pending(){this.clearEmpty();const g=document.createElement('div');g.className='im assistant im-pending';
    g.innerHTML=`<div class="who">Hexera</div><div class="txt" role="status">${thinkingHtml()}</div>`;
    this.col().appendChild(g);runThinking(g);this.scrollBottom(true);return g;},
  // THE CLOSING ACCOUNT of a finished run, in the same voice as every other turn (render/outcome.js)
  outcome(text,opts){this.clearEmpty();const g=document.createElement('div');g.className='im assistant';
    g.innerHTML=`<div class="who">Hexera</div><div class="txt">${outcomeHtml(displayText(text),opts)}</div>`;
    this.col().appendChild(g);this.scrollBottom();},
  // THE FINALIZED BRIEF, as the application settled it - not the model's prose
  // re-read here. Rendered once and then updated in place, because a later turn
  // re-sends the same brief and a conversation should not accumulate copies of it.
  brief(b,addNote,parts,go){
    if(!b)return;
    const sig=JSON.stringify(b);
    if(this._briefSig===sig)return;
    this._briefSig=sig;
    // THE AI MESH ENGINEER'S SESSION (an FEA solid, addendum 1 section 2): no old "Mesh plan" card - no engine, input or
    // check rows the engineer did not decide (live run 1, 15 Dec: "Engine: tetrahedral or shell mesh", and on a reload
    // the card sat under the latest result). Its plan is its own chat message; Proceed stays in the bar when a plan
    // waits for it.
    if(b.mesh_plan&&b.mesh_plan.engineer){
      if(this._briefEl){this._briefEl.remove();this._briefEl=null;}
      this._briefRepairOnly=false;
      this._planBar(!!b.proceed_ask,b.proceed_ask&&go?go:null);
      this.scrollBottom();
      return;}
    // A WHOLE THERMAL MODEL reads as an engineer's job sheet: the job in one paragraph from the
    // file's own numbers, then only what the sheet does not already say
    const thermal=b.check_mode==='thermal'&&b.job_sheet;
    const ROWS=thermal?[['engine','Engine'],['mesh_fidelity','Detail level'],['label','Case']]
      :[['purpose','Purpose'],['engine','Engine'],['mesh_as','Mesh as'],['input_kind','Input'],
        ['dimensionality','Dimensions'],['mesh_fidelity','Detail level'],
        ['label','Case']];
    // Prefer the server's display label. A field may be label-ONLY: the fidelity tier always
    // applies, even when the user stated no preference and there is no raw value.
    // AN FEA PART has no detail level to show: its mesh is the rules-based recommended one
    const fea=b.purpose==='structural';
    let rows=ROWS.filter(([k])=>(b[k]||b[k+'_label'])&&!(fea&&k==='mesh_fidelity')).map(([k,l])=>
      `<div class="rc-row"><div class="rc-k">${esc(l)}</div><div class="rc-v">${esc(k==='label'?plainName(b[k+'_label']||b[k],{strip:true}):(b[k+'_label']||b[k]))}</div></div>`).join('');
    // THE MESH ITSELF, in plain words (live walk 3 Dec: the FEA card said only "element order: 2" and the size and
    // count came after Proceed): the elements, the base and finest sizes and the planned count, from the plan the
    // server sends with the card (`b.mesh_plan`) - each row only when it is there, and redrawn when an ask changes it
    const mp=planRows(b);
    rows+=mp.map(([k,v])=>`<div class="rc-row"><div class="rc-k">${esc(k)}</div><div class="rc-v">${esc(v)}</div></div>`).join('');
    // the server's words when it has them (a shell run: the plates are linear, the order is the solid's beside them);
    // an element order already said as the elements is not said again
    const params=Object.entries(b.engine_params||{}).filter(([k])=>!(k==='element_order'&&mp.some(([l])=>l==='Elements')));
    if(params.length)
      rows+=`<div class="rc-row"><div class="rc-k">Engine settings</div>`
           +`<div class="rc-v">${esc(b.engine_params_label||params.map(([k,v])=>
             `${String(k).replace(/_/g,' ')}: ${typeof v==='object'?JSON.stringify(v):v}`).join(', '))}</div></div>`;
    // THE BOUNDARIES IN ONE ROW, in plain words: a patch named after its role is said once ("wall", not
    // "wall wall"), any other with its role beside it ("ground (wall)") - the Windsor run read "farfield farfield"
    const ROLE_WORDS={farfield:'far field',wall:'wall',inlet:'inlet',outlet:'outlet',symmetry:'symmetry plane'};
    const bnd=(b.boundary_assignments||[]).map(p=>{
      const role=String(p.role||''),name=String(p.name||''),said=ROLE_WORDS[role]||role.replace(/_/g,' ');
      return name.toLowerCase().replace(/[_\s-]/g,'')===role.toLowerCase().replace(/[_\s-]/g,'')||!role?(said||name):`${name} (${said})`;});
    if(bnd.length)rows+=`<div class="rc-row"><div class="rc-k">Boundaries</div><div class="rc-v">${esc(bnd.join(', '))}</div></div>`;
    // WHAT THE CHECK TOLD THE USER (CHECK-1, CHECK-3), one plain line each: a doubt about the part never vanishes
    // between the check and the run
    (b.check_said||[]).forEach(t=>{rows+=`<div class="rc-row"><div class="rc-k">From the check</div><div class="rc-v">${esc(t)}</div></div>`;});
    // why the boundaries have these roles, when the uploaded file declares them
    if(b.boundaries_reason)
      rows+=`<div class="rc-row"><div class="rc-k">Why</div>`
           +`<div class="rc-v">${esc(b.boundaries_reason.charAt(0).toUpperCase()+b.boundaries_reason.slice(1))}</div></div>`;
    // THE CHECKS A USER CAN ACT ON: the plumbing's own (requirements captured, dimensionality supported, names
    // unique, submission authorized) is not a line of their plan unless it failed (A2 / R-17)
    const ck=cardChecks(b).map(c=>{
      const good=c.status==='pass',unknown=c.status==='unknown';
      return `<div class="rc-ck${good?'':(unknown?' unk':' bad')}">`
        +`<span class="ic">${good?'✓':(unknown?'?':'✕')}</span>`
        +`<span>${esc(c.label)}${c.detail?` <span class="rc-d">${esc(c.detail)}</span>`:''}</span></div>`;}).join('');
    // THE PLAN STEP IS A CONVERSATION (NOTE-18): requirements are typed in the chat box, each answered there, and
    // the card keeps ONE live list of what will be applied (the checklist, `.rc-pm`) - the user's own words are
    // already in the conversation, so they are not listed again here
    const live=!!(b.proceed_ask||(b.user_notes||[]).length);
    // "REPAIR CAD ONLY" IS A REPAIR PLAN, NOT A MESH PLAN (CRS v5 beta, Decision 1): what we check, what we may change,
    // when a change waits for you and what you get - no engine, detail level or boundary rows, none of which it uses
    const repairOnly=b.repair_goal==='standalone'&&Array.isArray(b.repair_plan)&&b.repair_plan.length>0;
    this._briefRepairOnly=repairOnly;
    if(repairOnly)rows=b.repair_plan.filter(r=>r&&r.label&&r.text).map(r=>
      `<div class="rc-row"><div class="rc-k">${esc(r.label)}</div><div class="rc-v">${esc(r.text)}</div></div>`).join('');
    const html=repairOnly?`<div class="who">Hexera · your request, as understood</div>
      <div class="req-card ok rc-repair"><div class="rc-h">Repair plan</div>${rows}</div>`
      :`<div class="who">Hexera · your request, as understood</div>
      <div class="req-card${(b.checks||[]).every(c=>c.status==='pass')?' ok':''}">
        ${thermal?`<div class="rc-h">Job sheet</div><p class="rc-sheet">${esc(b.job_sheet)}</p>`
          :'<div class="rc-h">Mesh plan</div>'}${rows}
        ${ck?`<div class="rc-h rc-h2">Checked</div>${ck}`:''}
      </div>`;
    if(this._briefEl){this._briefEl.innerHTML=html;}
    else{this.clearEmpty();
      const g=document.createElement('div');g.className='im assistant';g.innerHTML=html;
      // ONE CARD, WHERE IT WAS: live it follows the plan line; a reload draws the conversation first, so the card
      // goes back under that line, not under the last reply - and so does a run's approved card (`plan_line`)
      const ask=b.proceed_ask||b.plan_line;
      const line=ask&&[...this.col().querySelectorAll(':scope > .im.assistant .txt')].reverse()
        .find(t=>t.textContent.trim()===String(ask).trim());
      const at=line&&line.closest('.im');
      if(at)at.after(g);else this.col().appendChild(g);
      this._briefEl=g;}
    // WHAT WILL BE APPLIED, AND PROCEED, STAY IN REACH: one slim bar pinned just above the chat box at this step
    // (`_planBar`) holds the live list and the plan's one Proceed - not the card, which scrolls away
    this._planBar(live,b.proceed_ask&&go?go:null);
    this._partMatches(b.part_matches,parts,'');
    this.scrollBottom();},

  /* A RUN'S APPROVED PLAN CARD, on a reopened run (the history serves it naming its run): drawn under its plan line, as
     it stood when Proceed was pressed - no plan bar, no Proceed. A card for another run of the conversation is not drawn
     (the history keeps the last run's only). */
  approvedCard(b,runId){
    // (never the old card on the AI mesh engineer's session: its plan is its own chat message - live run 2, 15 Dec)
    if(!b||(b.mesh_plan&&b.mesh_plan.engineer)||!b.plan_line||(b.job_id&&runId&&String(b.job_id)!==String(runId)))return;
    this._briefEl=null;this._briefSig='';
    const{proceed_ask:_a,...card}=b;
    this.brief(card,null,null,null);
    this._briefEl=null;this._briefSig='';},

  /* THE PLAN BAR (NOTE-18): a quiet hint and Proceed, pinned above the chat box while the plan stands. No list and no
     count of what was read (Areen, 14 Dec: "it still feels like a checklist ... if the person wants to see what the
     AI has in mind can't they just ask?") - what is meant is said in the chat, and asked in the chat. The list's
     element stays, hidden: the reading's poll that brings the chat's replies lives on it. `go`: Proceed's press, or
     null (no Proceed). */
  _planBar(live,go){
    let bar=document.getElementById('plan-bar');
    if(!live){if(bar)bar.remove();return;}
    if(!bar){
      bar=document.createElement('div');bar.id='plan-bar';
      bar.innerHTML='<div class="pb-list" hidden><div class="rc-pm"></div></div>'
        +'<div class="pb-line"><span class="pb-hint"></span><button type="button" class="gc-proceed rc-go">Proceed</button></div>';
      const host=document.getElementById('input-bar');
      if(host)host.insertBefore(bar,host.firstChild);else document.body.appendChild(bar);}
    const goBtn=bar.querySelector('.rc-go');
    goBtn.hidden=!go;goBtn.disabled=false;
    goBtn.onclick=()=>{if(goBtn.disabled||!go)return;goBtn.disabled=true;go();};
    this._pbLine();},

  // the bar's line: "Reading…" while what was typed is read, else one quiet hint (the list stays hidden: no checklist)
  _pbLine(){
    const bar=document.getElementById('plan-bar');if(!bar)return;
    const m=this._pm,hint=bar.querySelector('.pb-hint'),list=bar.querySelector('.pb-list');
    list.hidden=true;
    hint.textContent=m&&m.status==='reading'?'Reading…':this._briefRepairOnly?'Press Proceed to start the repair.'
      :'Tell me anything about the mesh, or press Proceed.';},

  // the plan bar's list element (the checklist lives there at the plan step)
  _pmEl(){const bar=document.getElementById('plan-bar');return bar&&bar.querySelector('.rc-pm');},

  /* A REPLY THAT COMES LATER (NOTE-19): the send answered before the reading landed; "Reading…" stays where the
     reply will be, and the card's poll of the reading brings the reply, which takes its place */
  replyLater(el){
    if(this._pmWaiting&&this._pmWaiting!==el&&this._pmWaiting.remove)this._pmWaiting.remove();
    this._pmWaiting=el||null;
    if(this._pmPoll)this._pmPoll();},
  _pmSay(text){
    const w=this._pmWaiting;this._pmWaiting=null;
    if(!text){if(w&&w.remove)w.remove();return;}
    const g=this.chat('assistant',text);
    if(w&&w.parentNode){w.parentNode.insertBefore(g,w);w.remove();}},

  /* THE PARTS YOUR NOTES MEAN, under the notes, before the yes: a row per size request ("frame rail · 3–4 mm")
     in its colour with its parts as small chips ("Part 7 · Bracket ✕"), and a row per phrase that could not be
     placed. The model is drawn on the intake's one viewer beside the conversation (`parts.host()`), each row's
     parts in its colour with their numbers. Hovering a row lights its parts and fades the rest; clicking a row
     makes it the active one, and a click on a part of the model then adds it to that row or takes it out - the
     chip follows at once, and the pick is kept at once (no save button: the yes takes it). ✕ on a chip takes that
     part out. Without WebGL the picture is shown in the card instead. Nothing at all when the notes name no part.
     `parts`: {get(), pick(phrase, ids), picture(name), model(), mount(host, model, opts), host(), drop(host)}. */
  _partMatches(m,parts,ask){
    clearTimeout(this._pmTimer);
    const el=this._pmEl();
    if(!el)return;
    this._pm=m||null;this._pmParts=parts||null;this._pmAskLine=ask||'';
    // the faces the requirements hold, once the reading is done: a sent face's mark on the model goes with its row
    const marks=()=>{const m=this._pm,p=this._pmParts;
      if(m&&m.status==='done'&&p&&p.faces)p.faces([...(m.rows||[]),...(m.unsure||[])].flatMap(r=>(r.faces||[]).map(f=>f.id)));};
    const draw=()=>{this._pmDrawIn(el);this._pmPaint(el);this._pbLine();marks();};
    this._pmDraw=draw;
    draw();
    // WHILE THE NOTES ARE READ the list follows the reading; a reply still owed to the user's last requirement
    // (NOTE-19) comes with the poll once the reading lands, and takes the place of "Reading…". NOTE-26: while what
    // the requirements cost is still being worked out (`cost_pending`) the poll goes on, and the count line comes
    // with it as its own message under the reply
    this._pmPoll=()=>{
      clearTimeout(this._pmTimer);
      if(!parts)return;
      const t0=Date.now();
      let tries=0;
      const poll=async()=>{
        let got=null;try{got=await parts.get();}catch{/* try again */}
        const costBefore=costKey(this._pm);
        if(got)this._pm=got.status==='none'?null:got;
        // NOTE-42: the cost of what was typed landed (or changed): the plan card is drawn again with its numbers
        if(got&&!(this._pm&&this._pm.cost_pending)&&costKey(this._pm)!==costBefore){try{onPlanCost();}catch{/* the card stands */}}
        if(got&&got.reply)this._pmSay(got.reply);
        if(got&&got.count_line)this.chat('assistant',got.count_line);
        draw();
        const busy=this._pm&&(this._pm.status==='reading'||this._pm.status==='waiting'||!!this._pm.cost_pending);
        // the reading landed but its reply is not in yet: asked a few more times, then "Reading…" goes
        const owed=!busy&&got&&this._pmWaiting&&++tries<4;
        if((busy||!got||owed)&&Date.now()-t0<8*60e3){this._pmTimer=setTimeout(poll,busy?3000:1500);return;}
        if(this._pmWaiting)this._pmSay('');
        this._pmAsked();};
      this._pmTimer=setTimeout(poll,2500);};
    if(((m&&(m.status==='reading'||m.status==='waiting'||m.cost_pending))||this._pmWaiting)&&parts)this._pmPoll();
    const rowOf=(i)=>{const m=this._pm;return m&&[...(m.rows||[]),...(m.unsure||[])].find(x=>x.phrase===i);};
    // a part put in or taken out of a row: the chip follows at once, the pick is kept at once (one save per row),
    // and the card is redrawn from the server's checked answer once every row's save is in
    this._pmSaves=this._pmSaves||new Map();
    this._pmToggle=(id,phrase)=>{
      const i=phrase==null?this._pmOpen:phrase,r=rowOf(i);if(!r||!parts||!id)return;
      const on=new Set(r.parts||[]);
      if(on.has(id))on.delete(id);else on.add(id);
      // the row lights its parts and the areas inside them no row names, as the server will say
      r.parts=[...on];
      const named=new Set([...(this._pm.rows||[]),...(this._pm.unsure||[])].flatMap(x=>x.parts||[]));
      const areas=Object.entries(this._pm.inside||{}).filter(([f,p])=>on.has(p)&&!named.has(f)).map(([f])=>f);
      if(areas.length)r.lit=[...on,...areas];else delete r.lit;
      const rowsEl=el.querySelector('.rc-pm-rows');if(rowsEl)rowsEl.innerHTML=this._pmRowsHtml(this._pm);
      this._pmPaint(el);
      clearTimeout(this._pmSaves.get(i));
      this._pmSaves.set(i,setTimeout(async()=>{
        try{const got=await parts.pick(i,[...on]);
          this._pmSaves.delete(i);
          if(got&&!this._pmSaves.size){this._pm=got;draw();}}
        catch(err){this._pmSaves.delete(i);const msg=el.querySelector('.rc-pm-msg');if(msg)msg.textContent=(err&&err.message)||'Not saved.';}},450));};
    // a part clicked on the model or the picture: put in or taken out of the active row, else its own row is made active
    this._pmClick=(raw)=>{
      const id=this._pmResolve(raw);
      if(!id)return;
      if(this._pmOpen!=null){this._pmToggle(id);return;}
      const r=(this._pm&&this._pm.rows||[]).find(x=>(x.parts||[]).includes(id));
      if(r){this._pmOpen=r.phrase;this._pmHoverPart=null;draw();}};
    el.onclick=(e)=>{
      const m=this._pm;if(!m||m.status!=='done')return;
      const item=e.target.closest('.rc-pm-item');if(!item||item.classList.contains('face'))return;
      const i=Number(item.dataset.phrase);
      const x=e.target.closest('.rc-pm-x');
      if(x){this._pmToggle(x.dataset.part,i);return;}
      if(!e.target.closest('.rc-pm-row'))return;
      this._pmOpen=this._pmOpen===i?null:i;draw();};
    el.onkeydown=(e)=>{
      const row=e.target.closest&&e.target.closest('.rc-pm-row');
      if(row&&(e.key==='Enter'||e.key===' ')){e.preventDefault();row.click();}};
    el.onmouseover=(e)=>{const it=e.target.closest('.rc-pm-item');const i=it?Number(it.dataset.phrase):null;
      if(i!==this._pmHover){this._pmHover=i;this._pmPaint(el);}};
    el.onmouseleave=()=>{if(this._pmHover!=null){this._pmHover=null;this._pmPaint(el);}};},

  // the rows' colours: muted, distinct, the same order every time
  _PM_COL:['#5B9BD5','#E3A23B','#62B66C','#D9675F','#A37FCB','#4FB0AC','#CDB447','#E08DB0'],

  /* the block's frame: Finalize notes (or "Reading your notes…", then on a flow mesh the lines the notes were read
     as), then - only when the reading found parts - the
     heading and the rows. The model goes on the intake's viewer (kept across redraws: not re-made when a row is
     made active or the card is redrawn for a new note); only without one does it sit in the card. Rows of an
     older reading stay, quiet, until the new one lands. */
  _pmDrawIn(el){
    const m=this._pm;
    if(!m){el.innerHTML='';this._pmDrop();return;}     // nothing to read: nothing at all
    if(!el.querySelector('.rc-pm-top'))
      el.innerHTML='<div class="rc-pm-top"></div><div class="rc-pm-body" hidden><div class="rc-pm-h">What will be applied</div><div class="rc-pm-rows"></div><span class="rc-pm-msg" role="status"></span></div>';
    const top=el.querySelector('.rc-pm-top'),body=el.querySelector('.rc-pm-body'),rowsEl=el.querySelector('.rc-pm-rows');
    top.innerHTML=this._pmHtml(m);
    const has=!!m&&((m.rows||[]).length+(m.unsure||[]).length>0);
    body.hidden=!has;body.classList.toggle('stale',!!(m&&m.stale));
    if(!has){this._pmDrop();rowsEl.innerHTML='';return;}
    const key=(m.order||[]).join('|');
    const want=!!(m.model||(m.views||[]).length);
    if(this._pmFig&&this._pmFigKey!==key)this._pmDrop();
    if(want&&!this._pmFig){
      const parts=this._pmParts;
      // THE ONE VIEWER: the model is drawn where the part already is, beside the conversation
      // only there: the list it used to fall back to is never shown (no checklist, Areen 14 Dec), and a viewer
      // already on screen keeps its place (intake_view.partsHost says null)
      const out=m.model&&parts&&parts.host&&parts.mount&&parts.model&&!this._pm3dFailed?parts.host():null;
      if(out){
        out.setAttribute('aria-label','Your model; the parts each note means are in its colour');
        this._pmFig=out;this._pmFigOut=true;this._pmFigKey=key;}}
    rowsEl.innerHTML=this._pmRowsHtml(m);},

  // the approval question, said once under the card when a reading the user waited on has landed
  _pmAsked(){
    if(!this._pmAskDue)return;
    this._pmAskDue=false;
    if(this._pmAskLine)this.chat('assistant',this._pmAskLine);},

  // the model given up: its GL context released, and the viewer back to the plain part (a new file, the run
  // started, or the notes no longer name a part)
  _pmDrop(){
    if(this._pm3d&&this._pm3d.dispose)try{this._pm3d.dispose();}catch{/* gone already */}
    if(this._pmFig){
      if(this._pmFigOut&&this._pmParts&&this._pmParts.drop)try{this._pmParts.drop(this._pmFig);}catch{/* gone already */}
      else this._pmFig.remove();}
    this._pm3d=null;this._pm3dP=null;this._pmFig=null;this._pmFigOut=false;this._pmFigKey=null;this._pmCache=null;},

  _pmHtml(m){
    if(m&&m.status==='reading')return '<div class="rc-pm-wait" role="status">Reading your notes…</div>';
    // NOTE-18: nothing to press - each message is read as it is sent, and a "go" reads what is left first
    // what the notes were read as on a flow mesh (NOTES-CFD-1): the CFD reader's own lines, "From your notes: ..."
    if(m&&m.status==='done'&&(m.lines||[]).length)
      return `<ul class="rc-pm-lines">${m.lines.map(l=>`<li>${esc(l)}</li>`).join('')}</ul>`;
    return '';},

  // what a part is called on a chip and under the cursor: "Part 9 · Rail", an area inside a part "F3 · 4 holes"
  _pmName(id){
    const m=this._pm||{},p=(m.parts||[]).find(q=>q.id===id),n=String(id).split('_').pop();
    if(this._isArea(id))return `F${n}${p&&p.name?` · ${p.name}`:''}`;
    return `Part ${n}${p&&p.name?` · ${p.name}`:''}`;},

  /* the rows: one per size request with its parts as chips, then one per phrase no part could be found for. The
     active row says how to change it; a phrase with no parts says how to give it some. */
  _pmRowsHtml(m){
    const open=this._pmOpen;
    const onModel=!!this._pmFig;
    const row=(r,k,unsure)=>{
      // A ROW FOR A PICKED FACE (NOTE-17): the size and the face's own chip; it is the face's, never re-tied to parts
      if(r.faces&&r.faces.length)return `<div class="rc-pm-item face" data-phrase="-1" style="--pm-c:${this._PM_COL[k%this._PM_COL.length]}">`
        +`<div class="rc-pm-row"><span class="rc-pm-dot"></span><span class="rc-pm-q" title="${esc(r.quote||'')}">${esc(r.words)}</span>`
        +`${r.size?`<span class="rc-pm-s">${esc(r.size)}</span>`:''}</div>`
        +`<div class="rc-pm-chips">${attHtml(null,r.faces,'')}</div></div>`;
      // A COUNT FOR THE WHOLE MESH (NOTE-24): its words and the count; no parts to pick for it
      if(r.count)return `<div class="rc-pm-item face" data-phrase="-1" style="--pm-c:${this._PM_COL[k%this._PM_COL.length]}">`
        +`<div class="rc-pm-row"><span class="rc-pm-dot"></span><span class="rc-pm-q" title="${esc(r.quote||'')}">${esc(r.words)}</span>`
        +`${r.size?`<span class="rc-pm-s">${esc(r.size)}</span>`:''}</div>`
        // NOTE-26: the element estimate the run would plan with what is on the checklist
        +`${r.estimate?`<div class="rc-pm-est">${esc(r.estimate)}</div>`:''}</div>`;
      const i=r.phrase,act=open===i,c=unsure?'#E3A23B':this._PM_COL[k%this._PM_COL.length];
      const ids=r.parts||[];
      const head=`<div class="rc-pm-row" role="button" tabindex="0" aria-pressed="${act}">`
        +`<span class="rc-pm-dot${unsure&&!ids.length?' none':''}"></span>`
        +`<span class="rc-pm-q" title="${esc(r.quote||r.text||'')}">${esc(unsure?r.text:r.words)}</span>`
        +`${r.size?`<span class="rc-pm-s">${esc(r.size)}</span>`:''}</div>`;
      const chips=ids.map(id=>{const nm=this._pmName(id);
        return `<span class="rc-pm-chip" data-part="${esc(id)}">${esc(nm)}`
          +`<button type="button" class="rc-pm-x" data-part="${esc(id)}" aria-label="Take ${esc(nm)} out" title="Take it out">✕</button></span>`;}).join('');
      const hint=!onModel?'':act?'Click parts on the model to add or take them out.'
        :(unsure&&!ids.length?'Click here, then click its parts on the model.':'');
      return `<div class="rc-pm-item${act?' active':''}${unsure?' unk':''}" data-phrase="${i}" style="--pm-c:${c}">${head}`
        +`${chips?`<div class="rc-pm-chips">${chips}</div>`:''}${hint?`<div class="rc-pm-hint">${hint}</div>`:''}</div>`;};
    return (m.rows||[]).map((r,k)=>row(r,k,false)).join('')+(m.unsure||[]).map(r=>row(r,0,true)).join('');},

  _pmColour(m,r){const k=(m.rows||[]).indexOf(r);return k>=0?this._PM_COL[k%this._PM_COL.length]:'#E3A23B';},

  _isArea:(id)=>String(id).startsWith('Feature_'),
  // a row about areas inside a part (holes, fillets): it holds one, or the model is a single part
  _pmAreaRow(m,r){
    const solids=(m.order||(m.parts||[]).map(p=>p.id)).filter(id=>!this._isArea(id)).length;
    return solids===1||!!(r&&(r.parts||[]).some(id=>this._isArea(id)));},
  /* WHAT A POINT ON THE MODEL MEANS: an area inside a part is itself where the active row is about areas (or, with
     no row active, where a row names it); anywhere else it is the part it is in */
  _pmResolve(id){
    const m=this._pm;if(!id||!m||!this._isArea(id))return id||null;
    const open=this._pmOpen!=null?[...(m.rows||[]),...(m.unsure||[])].find(r=>r.phrase===this._pmOpen):null;
    const own=open?this._pmAreaRow(m,open):(m.rows||[]).some(r=>(r.parts||[]).includes(id));
    return own?id:((m.inside||{})[id]||id);},

  /* WHAT THE MODEL SHOWS NOW: each row's parts in its colour, the row looked at (a row hovered, the row of the
     part under the cursor, else the open row) lit and the rest faded, and the numbers of the parts the rows name -
     never a single part's own "1" */
  _pmLook(){
    const m=this._pm,rows=m.rows||[],col=this._PM_COL;
    const colour={},tags=[],tagged=new Set();
    const num=(id)=>{const n=String(id).split('_').pop();return String(id).startsWith('Feature_')?'F'+n:n;};
    const onePart=(m.order||(m.parts||[]).map(p=>p.id)).filter(id=>!String(id).startsWith('Feature_')).length===1;
    rows.forEach((r,k)=>{const c=col[k%col.length];
      (r.lit||r.parts||[]).forEach(id=>{if(!(id in colour))colour[id]=c;});
      (r.parts||[]).forEach(id=>{if(tagged.has(id)||(onePart&&!String(id).startsWith('Feature_')))return;
        tagged.add(id);tags.push({part:id,n:num(id),colour:c,row:r.phrase});});});
    // an area no row names is seen as part of its part: its pixels count for that part's number
    const owner={};
    Object.entries(m.inside||{}).forEach(([f,p])=>{if(!tagged.has(f))owner[f]=p;});
    const hp=this._pmResolve(this._pmHoverPart);
    // the part under the cursor lights its row - unless a row is open, which stays the one shown
    const hpRow=hp!=null&&this._pmOpen==null?rows.find(r=>(r.lit||r.parts||[]).includes(hp)):null;
    const active=this._pmHover!=null?this._pmHover:hpRow?hpRow.phrase:this._pmOpen;
    const act=active!=null?[...rows,...(m.unsure||[])].find(r=>r.phrase===active):null;
    const hoverSet=hp?new Set([hp,...Object.keys(m.inside||{}).filter(f=>owner[f]===hp)]):null;
    return {colour,tags,owner,hover:hoverSet,picking:this._pmOpen!=null,focusRow:act?act.phrase:null,
      active:act?new Set(act.lit||act.parts||[]):null,activeColour:act?this._pmColour(m,act):null,hpRow};},

  /* the model (or, without one, the picture) drawn as the user is looking at it */
  async _pmPaint(el){
    const m=this._pm,fig=this._pmFig,parts=this._pmParts;
    if(!m||m.status!=='done'||!fig||!parts)return;
    const look=this._pmLook();
    // the row of the part under the cursor answers it
    el.querySelectorAll('.rc-pm-item').forEach(b=>b.classList.toggle('hot',!!look.hpRow&&Number(b.dataset.phrase)===look.hpRow.phrase));
    if(m.model&&parts.model&&parts.mount&&!this._pm3dFailed){
      if(!this._pm3dP){
        if(!this._pmFigOut)fig.classList.add('rc-pm-3d');
        fig.innerHTML='';
        this._pm3dP=(async()=>{
          const model=await parts.model();
          if(this._pmFig!==fig)return null;
          return parts.mount(fig,model,{label:(id)=>this._pmName(this._pmResolve(id)),
            onHover:(id)=>{if(id!==this._pmHoverPart){this._pmHoverPart=id;this._pmPaint(el);}},
            onClick:(id)=>this._pmClick(id)});})().then(v=>{
            // dropped while it was mounting (the run started, the rows went): its context goes too
            if(v&&this._pmFig!==fig){try{v.dispose();}catch{/* gone */}return null;}
            this._pm3d=v;return v;}).catch(e=>{
            // no WebGL: the picture, in the card
            console.warn('parts model unavailable, showing the picture:',e&&e.message);
            this._pmDrop();this._pm3dFailed=true;
            if(this._pmDraw)this._pmDraw();return null;});}
      const v=await this._pm3dP;
      if(v&&this._pmFig===fig)v.set(this._pmLook());
      return;}
    if((m.views||[]).length&&parts.picture)return this._pmPicture(fig,look);},

  /* THE FALLBACK PICTURE: the neutral shaded side, each pixel's part read off its id picture, tinted by what the
     user is looking at; the numbers only where a part is seen (placed on the server, clear of each other) */
  async _pmPicture(fig,look){
    const m=this._pm;
    let cv=fig.querySelector('.rc-pm-pic');
    if(!cv){fig.innerHTML='<canvas class="rc-pm-pic"></canvas>';cv=fig.querySelector('.rc-pm-pic');}
    const view=m.views[0];
    this._pmCache=this._pmCache||{};
    const load=async(name)=>{
      if(!this._pmCache[name])this._pmCache[name]=this._pmParts.picture(name).then(b=>createImageBitmap(b));
      return this._pmCache[name];};
    let shaded,idsImg;
    try{[shaded,idsImg]=await Promise.all([load(view.name),load(view.name+'_ids')]);}
    catch{delete this._pmCache[view.name];delete this._pmCache[view.name+'_ids'];return;}
    if(!cv.isConnected)return;
    const w=shaded.width,h=shaded.height;
    cv.width=w;cv.height=h;
    const g=cv.getContext('2d');
    const key=view.name+'#ids';
    if(!this._pmCache[key]){
      const c2=new OffscreenCanvas(w,h).getContext('2d');c2.drawImage(idsImg,0,0);
      const d=c2.getImageData(0,0,w,h).data,ids=new Int32Array(w*h);
      for(let p=0;p<w*h;p++){const o=p*4;ids[p]=(d[o+3]>0&&Math.abs(d[o+2]-200)<=1)?d[o]+256*d[o+1]-1:-1;}
      this._pmCache[key]=ids;}
    const ids=this._pmCache[key];
    g.clearRect(0,0,w,h);g.drawImage(shaded,0,0);
    const img=g.getImageData(0,0,w,h),px=img.data;
    const order=m.order||(m.parts||[]).map(p=>p.id);
    const actSet=look.active,actCol=look.activeColour||'#E3A23B';
    const rgb=(hex)=>[parseInt(hex.slice(1,3),16),parseInt(hex.slice(3,5),16),parseInt(hex.slice(5,7),16)];
    const tint=order.map(id=>actSet?(actSet.has(id)?rgb(actCol):null):(look.colour[id]?rgb(look.colour[id]):null));
    for(let p=0;p<w*h;p++){
      const k=ids[p];if(k<0)continue;
      const o=p*4,L=px[o]/255,t=tint[k];
      if(t){const f=0.28+0.9*L;px[o]=Math.min(255,t[0]*f);px[o+1]=Math.min(255,t[1]*f);px[o+2]=Math.min(255,t[2]*f);}
      else{const v=actSet?60+70*L:85+95*L;px[o]=px[o+1]=px[o+2]=v;}}
    g.putImageData(img,0,0);
    if(actSet){
      g.strokeStyle=actCol;g.lineWidth=2;g.fillStyle=actCol;
      for(const r of view.rings||[]){
        if(!actSet.has(r.part)||!String(r.part).startsWith('Feature_'))continue;
        g.globalAlpha=0.16;g.beginPath();g.arc(r.x,r.y,r.r,0,2*Math.PI);g.fill();
        g.globalAlpha=0.9;g.beginPath();g.arc(r.x,r.y,r.r,0,2*Math.PI);g.stroke();}
      g.globalAlpha=1;}
    const named=new Set(look.tags.map(t=>t.part));
    const shown=(view.tags||[]).filter(t=>actSet?actSet.has(t.part)&&named.has(t.part):named.has(t.part));
    g.font='600 14px Geist, system-ui, sans-serif';g.textAlign='center';g.textBaseline='middle';
    const boxes=[];
    for(const t of shown){
      const tw=12+9*String(t.n).length,th=22;
      const ring=actSet&&(view.rings||[]).find(r=>r.part===t.part);
      const tx=ring?ring.x:t.x,ty=ring?ring.y-ring.r-th/2-2:t.y;
      const x=Math.min(Math.max(tx,tw/2+1),w-tw/2-1),y=Math.min(Math.max(ty,th/2+1),h-th/2-1);
      const b=[x-tw/2-3,y-th/2-3,x+tw/2+3,y+th/2+3];
      if(boxes.some(o=>!(b[2]<=o[0]||o[2]<=b[0]||b[3]<=o[1]||o[3]<=b[1])))continue;
      boxes.push(b);
      g.fillStyle='rgba(255,255,255,0.92)';g.strokeStyle='rgba(0,0,0,0.55)';g.lineWidth=1;
      g.beginPath();g.roundRect(x-tw/2,y-th/2,tw,th,6);g.fill();g.stroke();
      g.fillStyle='#111';g.fillText(String(t.n),x,y+0.5);}
    const at=(e)=>{const r=cv.getBoundingClientRect();
      const x=Math.floor((e.clientX-r.left)*w/r.width),y=Math.floor((e.clientY-r.top)*h/r.height);
      const k=(x>=0&&y>=0&&x<w&&y<h)?ids[y*w+x]:-1;return k>=0?order[k]:null;};
    const name=(id)=>id?this._pmName(id):'';
    cv.onmousemove=(e)=>{const id=at(e);cv.title=id?name(id):'';cv.style.cursor=id&&this._pmOpen!=null?'pointer':'';};
    cv.onclick=(e)=>{e.stopPropagation();this._pmClick(at(e));};},

  /* THE GEOMETRY CHECK AS A CARD: the fallback when the 3D stage cannot open (no skin stored,
     no WebGL). The hero is the solid angled view - the translucent overview is drawn for the
     vision model, not for people - and the form is the same one the stage shows. One card per
     session, replaced if the check is shown again. */
  geometryCheck(d,confirm){
    // the card follows the analysis the user chose: geometryCheckUpdate re-draws it as another kind
    this._gcConfirm=confirm;this._gcKind=d&&d.thermal?'thermal':d&&d.fea?'fea':'flow';
    if(d&&d.thermal)return this.thermalCheck(d,confirm);
    if(d&&d.fea)return this.feaCheck(d,confirm);
    const p=d.proposal||{},pics=d.pictures||[];
    // what the check proposed, kept apart from the card the user edits: Proceed says back what changed
    this._gcServed=servedProposal(null,p);
    // WHAT WAS TYPED ON THE CARD BEFORE outlives its re-draw (the model's labels arriving): a
    // name or role the user set, a typed diameter, the kind, the flow, the far-field box, the
    // ground, the unit box - read before the new form is built, so it is drawn with the user's
    // answers. Only what the user CHANGED is carried: an answer they left as drawn takes the
    // model's word, where it used to put the measuring step's back over it.
    const was=this._gcEl&&!this._gcEl.querySelector('.gc-done')?this._gcTyped(this._gcEl,this._gcP):null;
    if(was&&was.unit){p.unit=was.unit;p.unit_basis='chosen';p.unit_touched=true;}
    if(was&&Object.keys(was.answers).length){p.user_set=was.answers;Object.assign(p,was.answers);}
    const hero=pics.find(x=>x.name==='iso')||pics.find(x=>x.name!=='overview')||pics[0];
    const thumbs=pics.filter(x=>x!==hero&&x.name!=='overview').slice(0,8).map(x=>
      `<img class="gc-thumb" src="${x.url}" alt="${esc(x.name)}" title="${esc(x.name)}" loading="lazy">`).join('');
    // the file as uploaded and its size in one sensible unit (the unit box below keeps the size in step)
    const size=sizeWords(p);
    const html=`<div class="who">Geometry check</div>
      <div class="req-card gc-card">
        <div class="rc-h"><span class="gc-file">${esc(p.file||p.part||'the part')}</span>${size?` · <span class="gc-size">${esc(size)}</span>`:''}</div>
        ${hero?`<img class="gc-overview" src="${hero.url}" alt="the part, with a numbered sticker on each opening" title="click to enlarge">`:''}
        ${thumbs?`<div class="gc-thumbs">${thumbs}</div>`:''}
        ${formHtml(p)}
      </div>`;
    this.clearEmpty();
    const was0=this._gcEl;
    const g=document.createElement('div');g.className='im assistant';g.innerHTML=html;
    this._gcPut(was0,g);this._gcEl=g;this._gcP=p;
    if(was)this._gcRestore(g,was,p);
    applyFlow(g);bindUnit(g,p);bindAxis(g,p);noteDrawn(g);
    g.querySelectorAll('.gc-overview,.gc-thumb').forEach(im=>{im.onclick=()=>openLightbox(im.src);});
    const btn=g.querySelector('.gc-proceed');
    btn.onclick=async()=>{
      // the unit is picked, never passed, while the size makes it doubtful
      if(unitChoiceNeeded(p)){g.querySelector('.gc-hint').textContent=unitChoiceHint(p);return;}
      const body=readForm(g,p);
      btn.disabled=true;btn.textContent='Confirming…';
      try{
        await confirm(body,editsLine(this._gcServed,body,p));     // the chat says back what the user changed
        markConfirmed(g);
        g.querySelector('.gc-card').classList.add('ok');
      }catch(e){
        btn.disabled=false;btn.textContent='Proceed';
        g.querySelector('.gc-hint').textContent='Could not confirm: '+(e&&e.message||'try again');
      }
      this.scrollBottom();};
    this.scrollBottom();},

  _gcTyped(g,p){
    const v=(sel)=>{const el=g.querySelector(sel);return el?el.value:undefined;};
    const rows={};
    g.querySelectorAll('.gc-table tbody tr').forEach(tr=>{const id=Number(tr.dataset.id),o=((p&&p.openings)||[]).find(x=>Number(x.id)===id)||{};
      const name=(tr.querySelector('.gc-name')||{}).value,role=(tr.querySelector('.gc-role')||{}).value,dia=(tr.querySelector('.gc-dia')||{}).value;
      // each field on its own: a row whose role was changed keeps the model's name when it lands
      const r={};if(name!==undefined&&name!==(o.name||''))r.name=name;if(role!==undefined&&role!==o.role)r.role=role;if(dia)r.dia=dia;
      if(Object.keys(r).length)rows[id]=r;});
    // the kind, the flow, the far field and the ground: only those the user changed, on top of
    // what they changed before an earlier re-draw
    return {answers:{...((p&&p.user_set)||{}),...changedAnswers(g)},unit:p&&p.unit_touched?p.unit:undefined,rows,
            // the flow axis the user turned, and a reference length they typed (as typed, in the file's units)
            axis:p&&p.flow_axis_touched?p.flow_axis:undefined,ref:p&&p.reference_length_typed?v('.gc-ref'):undefined};},
  _gcRestore(g,was,p){
    const set=(sel,val)=>{const el=g.querySelector(sel);if(el&&val!==undefined)el.value=val;};
    if(was.ref!==undefined){set('.gc-ref',was.ref);p.reference_length_typed=true;}
    if(was.axis)followAxis(g,p,was.axis);        // an untyped reference length follows the user's axis
    Object.entries(was.rows).forEach(([id,r])=>{const tr=g.querySelector(`.gc-table tr[data-id="${id}"]`);if(!tr)return;
      const name=tr.querySelector('.gc-name'),role=tr.querySelector('.gc-role'),dia=tr.querySelector('.gc-dia');
      if(name&&r.name!==undefined)name.value=r.name;if(role&&r.role!==undefined)role.value=r.role;if(dia&&r.dia)dia.value=r.dia;});},

  /* THE CARD FOLLOWS THE CHECK IN PLACE: a unit settled in the chat reaches its unit box when the
     user has not set it themselves. The card is never drawn again for that, so what the user
     typed on it stays. A confirmed card is left as it is. */
  /* A THERMAL MODEL AS A CARD: the same panel the stage shows, without the picture - the parts,
     the file's numbers, the detail level and "Mesh this model". */
  /* IN TIME ORDER: a re-drawn part card (the model's labels arriving, a unit changed) takes the
     old card's place in the conversation; only a first card is added at the foot. Areen, 13 Dec:
     nothing in the chat may jump down past what was said after it. */
  _gcPut(old,g){if(old&&old.isConnected&&old.parentNode===this.col())old.replaceWith(g);else this.col().appendChild(g);},
  thermalCheck(d,confirm){
    this.clearEmpty();
    const was0=this._gcEl;
    const g=document.createElement('div');g.className='im assistant';
    g.innerHTML=`<div class="who">Thermal model · what Hexera read from the file</div>
      <div class="req-card tm-card">${thermalPanelHtml(d.thermal)}</div>`;
    this._gcPut(was0,g);this._gcEl=g;this._gcP=null;
    bindThermalPanel(g.querySelector('.tm-card'),d.thermal,{confirm:async(body)=>{
      await confirm(body,'');g.querySelector('.tm-card').classList.add('ok');this.scrollBottom();}});
    this.scrollBottom();},

  /* AN FEA PART AS A CARD: the same panel the FEA stage shows, without the picture - the size, the
     unit box, the bodies, the clean check and the one question. No flow form, no stickers. */
  feaCheck(d,confirm){
    this.clearEmpty();
    const was0=this._gcEl;
    const p={...(d.proposal||{}),openings:[]};
    const g=document.createElement('div');g.className='im assistant';
    g.innerHTML=`<div class="who">Your part · for structural analysis</div>
      <div class="req-card fea-card">${feaPanelHtml(d.fea||{},p)}</div>`;
    this._gcPut(was0,g);this._gcEl=g;this._gcP=p;
    bindFeaPanel(g.querySelector('.fea-card'),d.fea||{},p,{confirm:(body,edits)=>confirm(body,edits),
      done:()=>{g.querySelector('.fea-card').classList.add('ok');this.scrollBottom();}});
    this.scrollBottom();},

  /* THE BUTTONS UNDER AN APPLICATION QUESTION (application/purpose_map): what the mesh is for when
     the words did not say, and an FEA part's analysis type. A click sends the button's words as the
     user's own answer. A "coming soon" choice is greyed but still clickable: the part is then
     meshed as for static stress, and the chat says so. One row per open question; the next reply
     retires it. */
  choices(list,pick){
    const old=this._qcEl;
    if(old){old.querySelectorAll('button').forEach(b=>{b.disabled=true;});old.classList.add('done');this._qcEl=null;}
    if(!list||!list.length)return;
    this.clearEmpty();
    const g=document.createElement('div');g.className='im assistant qc';
    g.innerHTML=`<div class="qc-row" role="group" aria-label="Pick an answer">${list.map((c,i)=>
      `<button type="button" class="qc-btn${c.soon?' soon':''}" data-i="${i}"${c.soon?' title="Coming soon: meshed as for static stress for now"':''}>${esc(c.label)}</button>`).join('')}</div>`;
    g.querySelectorAll('.qc-btn').forEach(b=>b.addEventListener('click',()=>{
      const c=list[Number(b.dataset.i)]||{};
      g.querySelectorAll('.qc-btn').forEach(x=>{x.disabled=true;});
      b.classList.add('picked');g.classList.add('done');this._qcEl=null;
      if(pick)pick(c.send||c.label);}));
    this.col().appendChild(g);this._qcEl=g;this.scrollBottom();},

  geometryCheckUpdate(d){
    const g=this._gcEl,p=this._gcP;if(!g||!p||g.querySelector('.gc-done'))return;
    // AN FEA PART NEVER KEEPS THE FLOW CARD: a check served for another analysis re-draws the card
    if(d&&(d.route||d.thermal)&&this._gcConfirm&&(d.thermal?'thermal':d.fea?'fea':'flow')!==this._gcKind)
      return this.geometryCheck(d,this._gcConfirm);
    const q=(d&&d.proposal)||{};
    if(d&&d.proposal)this._gcServed=servedProposal(this._gcServed,d.proposal);
    followUnit(g,p,q.unit,q.unit_basis);followSuggestion(g,p,q.unit_suggestion);
    // an FEA part's measurement, when it lands after the card was drawn
    // the bodies, the clean check and the parts' joints follow too, each on its own
    const fol=(fn)=>{try{fn();}catch(e){console.warn('FEA card: not redrawn',e);}};
    if(d&&d.fea){fol(()=>followClean(g,d.fea));if(d.fea.assembly)fol(()=>followAssembly(g,d.fea.assembly));}
    if(d&&d.fea&&d.fea.measure)fol(()=>followMeasure(g,d.fea.measure,p,null));
    // SHSTAGE-2: the shell check lands minutes later; "Mesh as" follows in place, the pick kept
    if(d&&d.fea&&d.fea.plan)fol(()=>followPlan(g,d.fea.plan));
    else if(d&&d.fea&&d.fea.plan===null)fol(()=>dropPlan(g));
    if(d&&d.fea&&d.fea.shell)fol(()=>followMeshAs(g,d.fea.shell));},

  /* THE RUN BOX: a header (what the run is doing, its one total time, Cancel) and FOUR ROWS - choosing the
     engine, designing the mesh, creating it, reviewing it - the same four for every route (core/run_rows.js
     holds the one table that says which backend stage feeds which row). Each row has ONE time (how long it
     ran, summed over rebuilds), a few plain lines that are always in view (what was chosen, the design's
     decisions, what was built, what the review found), the live line while it runs, and its steps folded
     away under it. */
  ensureProc(){if(this.proc)return;this.clearEmpty();
    const p=document.createElement('div');p.className='proc';
    p.innerHTML=`<div class="proc-head"><svg class="proc-orb" viewBox="0 0 24 24" aria-hidden="true"><circle class="sp-arm" cx="12" cy="12" r="7.2"/><path class="sp-hd" d="M19.20 8.16L22.40 14.56L16.00 14.56Z"/><path class="sp-hd" d="M4.80 15.84L1.60 9.44L8.00 9.44Z"/></svg>
      <span class="proc-title">Generating mesh</span>
      <span class="proc-sub" id="proc-sub"></span>
      <span class="proc-clock" id="proc-clock">0:00</span>
      <span class="proc-chev" hidden aria-hidden="true"></span>
      <button class="proc-cancel" id="proc-cancel" type="button" hidden>Cancel run</button></div>
      <div class="tl rr-box" id="tl"></div>`;
    this.col().appendChild(p);this.proc=p;this.tl=p.querySelector('#tl');
    this.rows={};ROWS.forEach(d=>{this.rows[d.key]=this._row(d);});this.nodes=this.rows;
    p.querySelector('#proc-cancel').onclick=()=>onCancel();
    // A FINISHED, DELIVERED RUN FOLDS TO ITS HEADER (final): the header opens and closes its steps, by click or key
    const head=p.querySelector('.proc-head'),flip=()=>{if(!p.classList.contains('proc-fold'))return;
      head.setAttribute('aria-expanded',String(p.classList.toggle('proc-open')));};
    head.addEventListener('click',e=>{if(!e.target.closest('button'))flip();});
    head.addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&e.target===head){e.preventDefault();flip();}});
    this.t0=this.serverNow();
    // one ticker drives every live time - the run's total and the running row's
    clearInterval(this._tick);
    this._tick=setInterval(()=>{
      const c=p.querySelector('.proc-clock');
      if(c&&!this.finished)c.textContent=fmtDur(this._shownMs(this.serverNow()-this.t0));
      Object.values(this.rows||{}).concat(this._rr?[this._rr]:[]).forEach(r=>{if(r.state==='active')r.dur.textContent=fmtDur(this._capped(r.spent+Math.max(0,this.serverNow()-r.t0)));});
      if(!this.finished&&(this._lineTick=(this._lineTick||0)+1)%2===0){this.drawLive();
        if(this._rr&&this._rr.state==='active')this._drawRepairLive();}
    },500);
    this.drawLive();
    // the box appears where the run started: in view, whatever the reader was looking at
    this.scrollBottom(true);},
  _row(d){
    const n=document.createElement('div');n.className='tl-node rr';n.dataset.row=d.key;
    n.innerHTML=`<div class="tl-dot"></div>
      <div class="tl-name"><span class="nm">${esc(d.title)}</span><span class="ct"></span>
        <span class="dur"></span><span class="tl-chev" hidden title="Show the steps">∨</span></div>
      <div class="rr-said"></div><div class="rr-live" hidden></div>
      <div class="tl-body"><div class="tl-inner"></div></div>`;
    const row={key:d.key,agent:d.key,el:n,body:n.querySelector('.tl-inner'),dot:n.querySelector('.tl-dot'),
      ct:n.querySelector('.ct'),dur:n.querySelector('.dur'),chev:n.querySelector('.tl-chev'),
      saidEl:n.querySelector('.rr-said'),liveEl:n.querySelector('.rr-live'),
      state:'todo',t0:null,tEnd:null,spent:0,count:0,worst:0,seq:0,built:false,
      lines:new Map(),receipt:null,checks:{n:0,bad:[]}};
    // the steps are there when wanted and folded by default: the row's name opens them
    n.querySelector('.tl-name').onclick=()=>{if(row.count||row.hasMore)n.classList.toggle('open');};
    // ..."and N more" opens them too: a fold that looks like a link is one (A19)
    row.saidEl.addEventListener('click',e=>{if(e.target.closest('.rr-open'))n.classList.add('open');});
    this.tl.appendChild(n);
    return row;},

  // WAITING FOR A WORKER. The poller hands every status here; a non-empty `text` is the wait (with the
  // backend's estimate), an empty one means a worker has it. It is said ONCE, on the run's live line, and only until
  // the first step starts (S03-10 / S05-10: the header still said it beside a finished "Choosing the engine").
  // `sub` is the header's own line (the live steps not reaching the page). A finished run is left alone.
  waiting(text,sub){if(!this.proc||this.proc.classList.contains('done'))return;
    const s=this.proc.querySelector('#proc-sub');if(!s)return;
    s.textContent=sub||'';
    const started=Object.values(this.rows||{}).some(r=>r.state&&r.state!=='todo');
    Run.waiting(started?'':text);this.drawLive();},
  // The Cancel control is shown ONLY for a run this page is attached to live. A replayed run
  // renders the same card, and a control that could stop nothing must not be on it.
  showCancel(){const b=this.proc?.querySelector('#proc-cancel');if(b)b.hidden=false;},

  // THE RUN'S CLOCK IS THE SERVER'S. It counts from when the job was created, not from when this
  // page opened it, and it stops at the time the job ended. A start ahead of this machine's own
  // clock is held at now, so the clock never runs backwards.
  clock(createdAt,endedAt){
    const t0=Date.parse(createdAt||''),t1=Date.parse(endedAt||'');
    if(this.finished&&!(t1>0))return;
    this._learn(t0);
    if(t0>0)this.t0=Math.min(t0,this.serverNow());
    if(t1>0){this.finished=true;this._t1=t1;}
    const c=this.proc&&this.proc.querySelector('.proc-clock');
    // ...AND AT THE END IT IS THE RUN'S OWN TIME (live run 4, 16 Dec: the box read 1-3 s more than the panel's "Time"
    // and the review's "Took ... in all" - the end's way to the page counted too): once the job's end time is known
    // the clock settles on it, the same number the panel says
    if(c&&this.t0&&t1>0&&t1>this.t0){this._shownMax=t1-this.t0;c.textContent=fmtDur(this._shownMax);return;}
    if(c&&this.t0)c.textContent=fmtDur(this._shownMs((t1>0?t1:this.serverNow())-this.t0));},
  // THE CLOCK NEVER GOES BACK (S03-16: 4:00 live, then 3:57 once the end time arrived): the run's time is the larger
  // of what it read and what it reads now - the few seconds between are the end's own way to the page
  _shownMs(ms){this._shownMax=Math.max(this._shownMax||0,ms||0);return this._shownMax;},
  // WHEN, BY THE SERVER'S CLOCK. Every event says when it happened; a row opens and closes at those
  // times, so a replayed run's rows last as long as they did - not the instant the replay took.
  at(ts){const t=Date.parse(ts||'');this._learn(t);this._evt=t>0?Math.min(t,this.serverNow()):0;},
  now(){return this._evt||this.serverNow();},
  /* ONE CLOCK, THE SERVER'S. A browser whose clock is behind the server's used to hold the run's start at its own
     "now" while the steps counted from when their events arrived - two clocks a skew apart, so a step could read
     longer than its run (22:23 against 21:40, 16 Nov). How far ahead the server is shows in any time it sends that
     is still in this page's future; every live time is read on the server's clock from then on. */
  _learn(t){if(!(t>0))return;const a=t-Date.now();if(a>(this._ahead||0)&&a<36e5)this._ahead=a;},
  serverNow(){return Date.now()+(this._ahead||0);},
  // ...and a step's time is never shown longer than its run's
  _capped(ms){const tot=this.t0?(this._t1||this.serverNow())-this.t0:0;return tot>0?Math.min(ms,tot):ms;},

  /* WHICH ROW. The dispatch shows the renderer every event first (`seen`); the one table
     (core/run_rows.js) says which row its stage feeds, and the builder's work is its design until
     the mesher starts. */
  seen(ev,stage){this._ev=ev;
    if(ev&&ev.type!=='attempt'&&stage===DESIGNS_IN&&startsBuild(ev))this._building=true;},
  rowKey(agent){return ROW_KEYS.includes(agent)?agent:rowFor(agent,this._ev,this._building,this._activeKey||'engine');},
  // the row an event of `agent` goes to, open and running
  node(agent){this.ensureProc();return this._activate(this.rowKey(agent),agent);},
  stage(agent){return this.node(agent);},
  _activate(key,agent){
    const row=this.rows[key],i=ROW_KEYS.indexOf(key);
    // A LATE WORD FOR A FINISHED ROW (the design's receipt said again once the mesh is built) joins
    // that row without opening it again: the run does not step backwards
    if(row.state==='done'&&ROW_KEYS.slice(i+1).some(k=>this.rows[k].state!=='todo'&&!this.rows[k].skipped))return row;    ROW_KEYS.forEach((k,j)=>{const r=this.rows[k];if(k===key)return;
      if(r.state==='active')this._close(r);
      // a row the run went past without a word (a pinned engine, an engine that designs nothing)
      // still shows, as done with nothing to do; its own words come from ROWS[].none at the end
      else if(j<i&&r.state==='todo'){r.state='done';r.skipped=true;r.tEnd=this.now();this.paint(r);this._drawSaid(r);}});
    // the mesh rows start once the repair is over: its lane closes as the first of them opens
    if(this._rr&&this._rr.state==='active'&&key!=='engine')this._repairClose();
    if(row.state!=='active'){
      // the lane is known before the caption is drawn: "Reviewing the mesh against your brief" from its first frame
      Object.assign(row,{state:'active',t0:this.now(),tEnd:null,skipped:false,seq:++this._seq,lane:agent||row.lane});
      if(row.mark==='back')row.mark=null;
      row.dot.className='tl-dot active';this._activeKey=key;
      if(key!=='build')Run.lane(agent||key,this.now());this.drawLive();}
    else if(agent&&agent!==row.lane&&key!=='build'){row.lane=agent;Run.lane(agent,this.now());this.drawLive();}
    row.lane=agent||row.lane;
    return row;},
  _close(r){if(!r||r.state!=='active')return;
    r.spent+=Math.max(0,this.now()-r.t0);r.state='done';r.tEnd=this.now();
    r.dur.textContent=fmtDur(this._capped(r.spent));if(this._activeKey===r.key)this._activeKey=null;
    this.paint(r);this._drawSaid(r);this.drawLive();},
  done(a){const r=this.rows&&this.rows[ROW_KEYS.includes(a)?a:(STAGE_ROW[a]||'')];if(r)this._close(r);},

  /* THE REPAIR LANE. A run whose choice includes a CAD repair says, above the mesh's rows, what the repair is doing
     - in the customer's words, from the typed `repair_progress` events (core/repair_words.js): the problems it
     found, the one it is on ("Repairing a thin gap — problem 3 of 12") with a count and a bar, and how it ended.
     It is a row like the others (the same dot, name, time, lines in view and steps folded), drawn only when a
     repair runs, so a mesh-only run's box is the four rows it always was. */
  _repairRow(){this.ensureProc();if(this._rr)return this._rr;
    const d={key:'repair',title:'Repairing your CAD'};
    const row=this._row(d);
    // the lane leads the box: the repair runs before the mesh is designed
    this.tl.insertBefore(row.el,this.tl.firstChild);
    row.el.classList.add('rr-repair');
    Object.assign(row,{agent:'repair',index:null,total:null,fixed:null,later:0,now:''});
    this._rr=row;return row;},
  repairProgress(ev){
    const L=progressLine(ev);if(!L.text&&!L.step)return;
    const row=this._repairRow();
    if(L.total!=null)row.total=L.total;
    if(L.index!=null)row.index=L.index;
    if(L.fixed!=null)row.fixed=L.fixed;
    if(row.state==='todo'&&!L.done){
      // a mesh row the run had already opened (the engine chosen first) gives way to the repair
      ROW_KEYS.forEach(k=>{const r=this.rows[k];if(r.state==='active')this._close(r);});
      Object.assign(row,{state:'active',t0:this.now(),tEnd:null,seq:++this._seq});
      row.dot.className='tl-dot active';}
    row.worked=true;
    // THE STANDING COUNT is every problem found so far, as the result will list them: a later check that found more
    // grows it and says how many came later (prod, 0057_00578564: "Found 1 problem to fix", the result said 5)
    if(L.step==='checking'&&L.total!=null){if(L.more>0)row.later=(row.later||0)+L.more;
      this._line(row,'found',foundWords(L.total,row.later));}
    // the closing count is the result's own: the standing count follows it
    if(L.done&&L.total&&row.lines.has('found'))this._line(row,'found',foundWords(L.total,row.later));
    if(L.result&&L.result!=='fixed')row.worst=Math.max(row.worst,1);
    // every word the repair said is a folded step; the same word twice is said once
    if(L.text&&row.lastStep!==L.text){row.lastStep=L.text;this._step(row,`<div class="e-info">${esc(L.text)}</div>`);}
    if(L.done){
      if(row.total!=null&&row.fixed!=null&&row.fixed<row.total)row.worst=Math.max(row.worst,1);
      this._line(row,'end',L.text);this._repairClose();}
    else row.now=L.text||row.now;
    this._repairCount(row);this._drawRepairLive();},
  // the count beside the lane's name: the problem it is on while it runs, how many it fixed once it ended
  _repairCount(row){
    const t=row.total,i=row.index,f=row.fixed;
    row.ct.textContent=row.state==='done'&&t!=null&&f!=null?`${f} of ${t} fixed`
      :t?`${Math.min(i||0,t)} of ${t}`:'';},
  /* THE LANE AGREES WITH THE RESULT once the run ends: the problems the result lists are the count, the ones it
     fixed are the fixed, a repair that left problems or a part some meshers refuse marks the lane with a warning,
     and a part that may still not mesh is said so. Returns the result's headline (its class says the tone). */
  _repairEnded(r,meshed=false){const row=this._rr;if(!r)return null;
    const v=headlineOf(r,{meshed});if(!row)return v;
    const probs=r.problems||[];
    if(probs.length){
      row.total=probs.length;row.fixed=probs.filter(p=>statusOf(p)==='fixed').length;
      if(row.lines.has('found'))this._line(row,'found',foundWords(row.total,row.later));
      if(row.lines.has('end'))this._line(row,'end',r.waiting_for_review?WAITING_LINE:`Repair finished: ${row.fixed} of ${row.total} fixed`);}
    else if(r.waiting_for_review&&row.lines.has('end'))this._line(row,'end',WAITING_LINE);
    if(v.cls==='warn'||v.cls==='fail')row.worst=Math.max(row.worst,1);
    const m=meshersLine(r,{meshed});if(m)this._line(row,'mesh',m);
    this._repairCount(row);this.paint(row);
    return v;},
  _repairClose(){const r=this._rr;if(!r||r.state!=='active')return;
    r.spent+=Math.max(0,this.now()-r.t0);r.state='done';r.tEnd=this.now();
    r.dur.textContent=fmtDur(this._capped(r.spent));
    this.paint(r);this._drawSaid(r);this._repairCount(r);this._drawRepairLive();},
  // the lane's live line: what it is doing now, and a bar of problems done out of found
  _drawRepairLive(){const r=this._rr;if(!r)return;const el=r.liveEl;
    const on=r.state==='active'&&!this._ended&&!!r.now;
    if(!on){el.hidden=true;el.innerHTML='';return;}
    // the same one bar and caption as every other section: "<doing> · 3 of 12 problems · 40 s"
    // ...the count said once, in the caption: "Repairing a thin gap · 3 of 12 problems", never "problem 3 of 12" twice
    const cap=caption({doing:String(r.now).replace(/\s+—\s+problem \d+ of \d+$/,''),
      n:r.total?Math.min(r.index||0,r.total):null,of:r.total,unit:'problems',
      elapsed:(this.serverNow()-(r.t0||this.serverNow()))/1000});
    el.hidden=false;
    el.innerHTML=`<span class="rr-bar${cap.frac==null?' moving':''}" role="progressbar" aria-label="Problems worked through"${r.total?` aria-valuemin="0" aria-valuemax="${r.total}" aria-valuenow="${Math.min(r.index||0,r.total)}"`:''}><i style="width:${cap.frac==null?'':barWidth(cap.frac)}"></i></span>`
      +`<span class="rr-now" role="status">${esc(cap.text)}</span>`;},
  /* A REPAIR-ONLY RUN ("Repair CAD only"): no mesh is built, so the box is the repair's lane alone, under a header
     that says so. Said by the job's own choice (main.js, from the status poll or the result). */
  repairOnly(){this.ensureProc();if(this._repairOnly)return;this._repairOnly=true;
    this._repairRow();
    ROW_KEYS.forEach(k=>{this.rows[k].el.hidden=true;});
    const t=this.proc.querySelector('.proc-title');if(t&&!this._ended)t.textContent='Repairing your CAD';},
  /* A CHANGE TO A DELIVERED MESH (asked in the chat on the result): the same one progress box, under a header that says it is
     the user's change being applied - never a bare "Generating mesh" that reads as starting over. */
  isChangeRun(){return !!this._changeRun;},
  changeRun(){this.ensureProc();this._changeRun=true;
    const t=this.proc.querySelector('.proc-title');if(t&&!this._ended)t.textContent=CHANGE_TITLE;
    const cb=this.proc.querySelector('#proc-cancel');if(cb)cb.textContent='Cancel change';},
  /* A RUN WAITING FOR YOUR REVIEW (status pending_review): the repair stopped for an approval. The header says so - never
     "Repair failed", never a running title - and the clock holds, because nothing runs while it waits. `on` false is the
     review answered: the same job runs on, under its running title again, and `live` gives Cancel run back to it. */
  awaitingReview(on=true,{live=false}={}){
    if(!on&&!(this.proc&&this.proc.classList.contains('r-review')))return;
    this.ensureProc();if(!this.proc||this._ended)return;
    this.proc.classList.toggle('r-review',!!on);
    const t=this.proc.querySelector('.proc-title');
    if(t)t.textContent=on?'Waiting for your review':this._repairOnly?'Repairing your CAD':this._changeRun?CHANGE_TITLE:'Generating mesh';
    const s=this.proc.querySelector('#proc-sub');if(s)s.textContent='';
    const cb=this.proc.querySelector('#proc-cancel');if(cb&&(on||live))cb.hidden=!!on;
    this.finished=!!on;
    this.drawLive();},

  /* WHAT A ROW SAYS, always in view: a few plain lines, each kept under a key so a newer word on the
     same thing replaces the older one instead of piling up. */
  _line(row,key,text){const t=String(text||'').trim();if(!t)return;row.lines.set(key,t);this._drawSaid(row);},
  _drawSaid(row){
    // THE REVIEW ROW is its own story (render/review_row): the checks and what fell short, the pictures, what the
    // reviewer noted and the verdict - the grid of pictures is moved into its slot, never redrawn
    if(row.key==='review')return this._drawReview(row);
    const lines=[...row.lines.values()];
    let html='';
    if(row.key==='design'){
      // THE DESIGN'S FOUR FACTS (core/run_format.designFacts): element type, base size, finest size and where, the
      // planned count and machine - from the design receipt's rows and the design's own lines; the rest (the notes,
      // other decisions) open with "and N more". Nothing is said while the design is still being made.
      const rec=(row.receipt&&row.receipt.rows)||[];
      const says=[...row.lines.entries()].filter(([k])=>k!=='plan').map(([,t])=>t);
      if(!rec.length&&!says.length&&row.lines.has('plan'))says.push(row.lines.get('plan'));
      if(row.state!=='active'||rec.length){const f=designFacts(rec,says,this._machine);html+=this._factsHtml(row,f.facts,f.more);}}
    else if(row.key==='engine'){
      // THE ENGINE'S THREE FACTS: the engine in plain words, why, and what the CAD check found; a warning opens below
      const f=engineFacts(row.lines.get('engine'),row.lines.get('repair'));
      const rest=[...row.lines.entries()].filter(([k])=>k!=='engine'&&k!=='repair').map(([,t])=>t);
      html+=this._factsHtml(row,f,rest);}
    else{
      if(row.key==='build')html+=this._buildHtml(row);
      html+=lines.map(t=>`<p class="rr-line">${esc(t)}</p>`).join('');}
    if(!html&&row.state==='done'&&(this._ended||row.skipped||row.key==='design')){
      // a row with steps folded under it did its work there: never "Nothing to design here" over the AI mesh
      // engineer's own plan and builds (live run 3, 15 Dec)
      const d=row.key==='repair'?{none:''}:rowDef(row.key),none=(row.worked||row.count)&&d.quiet?d.quiet:d.none;
      if(none)html=`<p class="rr-line none">${esc(none)}</p>`;}
    row.saidEl.innerHTML=html;},
  /* A LINE FOLDED UNDER THE ROW, said once: never one the row already shows in view, nor the row's own name
     ("Designing the mesh" under "Designing the mesh"), nor the builder's closing "Mesh built" under a row that says
     what was built in view (dev-areen job 735f7acb: every line of the build row came twice once it was opened) */
  _fold(row,text,cls=''){const t=String(text||'').trim();if(!t)return;
    const title=row.key==='repair'?'':rowDef(row.key).title;
    if(t===title||[...row.lines.values()].includes(t)||(row.key==='build'&&/^Mesh built\b/.test(t)))return;
    this._step(row,`<div class="e-info${cls}">${esc(t)}</div>`);},
  /* THE FINISHED BOX, FOLDED: its header (the verdict and the time) is the whole box until opened; the reviewer's
     pictures move to one row of small thumbnails under it, the same buttons (a click enlarges one) */
  _foldBox(){const p=this.proc;if(!p||p.classList.contains('proc-fold'))return;
    p.classList.add('proc-fold');p.classList.remove('proc-open');
    const head=p.querySelector('.proc-head'),chev=p.querySelector('.proc-chev');
    head.setAttribute('role','button');head.tabIndex=0;head.setAttribute('aria-expanded','false');
    head.title='Show the steps';if(chev)chev.hidden=false;
    const rv=this.rows&&this.rows.review;
    if(rv&&rv.gallery){rv.picsOut=true;
      const strip=document.createElement('div');strip.className='proc-pics';
      strip.appendChild(rv.gallery.el);p.appendChild(strip);this._drawReview(rv);}},
  _drawReview(row){
    const r=reviewHtml(row);
    row.saidEl.innerHTML=r.html;
    if(r.more){row.hasMore=true;row.chev.hidden=false;}
    const slot=row.saidEl.querySelector('.rr-pics-slot');
    // a folded finished box holds the pictures in its own row under the header (final): never twice
    if(slot){if(row.gallery&&!row.picsOut)slot.replaceWith(row.gallery.el);else slot.remove();}},
  /* THE FACTS OF A FINISHED SECTION: at most four lines, always the same kinds in the same order; anything else opens
     with the row under "and N more" (core/run_format.js decides which is which). */
  _factsHtml(row,facts,more){
    // a section none of whose lines is one of its fixed facts shows its own first lines, never a lone "and N more"
    if(!facts.length){facts=more.slice(0,4);more=more.slice(4);}
    const items=facts.slice(0,4).map(t=>`<li>${esc(t)}</li>`).concat(more.map(t=>`<li class="rr-more">${esc(t)}</li>`));
    row.hasMore=more.length>0;if(row.hasMore)row.chev.hidden=false;
    return items.length?`<ul class="rr-dec rr-facts">${items.join('')}`
      +(more.length?`<li class="rr-count"><button type="button" class="rr-open">and ${more.length} more</button></li>`:'')+'</ul>':'';},
  // the route's word for one: a flow mesh counts cells, every other mesh elements
  noun(){return this._noun||(/^(cells)$/.test(this._unit||'')?'cells':'elements');},
  _learnNoun(text){const m=String(text||'').match(/\b(cells|elements)\b/);if(m&&!this._noun)this._noun=m[1];},
  /* THE BUILD'S ATTEMPTS. Every attempt has the same five steps (core/run_format BUILD_STEPS); a new one says in one line
     why the last did not do and what happens next, and its steps start again under "Attempt N" - a count never resets
     silently. */
  _try(){if(!this._tries.length)this._tries.push({k:1,of:null,why:'',steps:[],t0:this.now()});return this._tries[this._tries.length-1];},
  _newTry(row,why,of){
    const was=this._try(),last=was.steps[was.steps.length-1],now=this.now();
    if(last&&last.t1==null){last.t1=now;last.failed=true;}
    was.t1=now;
    // THE MOST ATTEMPTS THIS BUILD MAY MAKE, once known, heads every attempt ("Attempt 2 of 3")
    if(Number(of)>0)this._triesOf=Math.max(Number(of),was.k+1);
    this._tries.push({k:was.k+1,of:this._triesOf||null,why:String(why||'').trim(),steps:[],t0:now});
    this._fold(row,attemptHeading(was.k+1,this._triesOf));
    this._drawSaid(row);},
  _buildStep(row,ev){
    const t=String(ev.text||'').trim(),tr=this._try(),now=this.now(),key=stepOf(ev);
    let cur=tr.steps[tr.steps.length-1];
    // THE STEPS ONLY GO FORWARD: work that belongs to an earlier step (the hex core fills again after its layers) is
    // what the running step is doing, said in its caption
    if(key&&(!cur||BUILD_KEYS.indexOf(key)>BUILD_KEYS.indexOf(cur.key))){
      if(cur&&cur.t1==null)cur.t1=now;
      cur={key,t0:now,t1:null};tr.steps.push(cur);}
    if(!cur){cur={key:'ready',t0:now,t1:null};tr.steps.push(cur);}
    const fresh=cur.doing!==t;
    if(fresh){cur.n=null;cur.of=null;cur.unit='';this._fold(row,t);}
    Object.assign(cur,{doing:t,n:ev.n??cur.n,of:ev.of??(ev.n!=null?null:cur.of),unit:ev.unit||cur.unit||''});
    if(fresh)this._drawSaid(row);},
  _endBuildSteps(row){
    const tr=this._tries[this._tries.length-1],last=tr&&tr.steps[tr.steps.length-1];
    if(last&&last.t1==null){last.t1=this.now();if(tr)tr.t1=last.t1;if(row)this._drawSaid(row);}},
  // the build row's lines in view: earlier attempts in one line each, the reason for this one, its heading and steps
  _buildHtml(row){
    const tries=this._tries;if(!tries.length&&row.state!=='active')return '';
    const noun=this.noun(),cfd=noun==='cells',out=[],live=row.state==='active'&&!this._ended;
    const cur=tries.length?tries[tries.length-1]:{k:1,steps:[],why:''};
    const of=this._triesOf||cur.of;
    tries.slice(0,-1).forEach(tr=>out.push(`<p class="rr-try-old">${esc(attemptHeading(tr.k,of))} · ${esc(elapsedWords(((tr.t1||this.now())-tr.t0)/1000))}</p>`));
    if(cur.why)out.push(`<p class="rr-try-why">${esc(cur.why)}</p>`);
    if(tries.length>1)out.push(`<p class="rr-try-h">${esc(attemptHeading(cur.k,of))}</p>`);
    const steps=cur.steps.length||!live?cur.steps:[{key:'ready',t0:row.t0||this.now(),t1:null}];
    const li=steps.map(s=>s.t1==null&&live
      ?`<li class="now" data-step="${s.key}"><span class="rs-t">${esc(stepTitle(s.key,noun))}</span><span class="rs-live"></span></li>`
      :`<li class="${s.failed?'bad':'done'}" data-step="${s.key}"><span class="rs-t">${esc(stepTitle(s.key,noun))}</span><span class="rs-d">${esc(elapsedWords(((s.t1||this.now())-s.t0)/1000))}</span></li>`);
    // a flow mesh that built no boundary layers says so once its volume is done; no other route has the step
    const has=k=>steps.some(s=>s.key===k);
    if(cfd&&!live&&has('volume')&&!has('layers')&&this._built.size)
      li.splice(steps.findIndex(s=>s.key==='volume')+1,0,`<li class="skip" data-step="layers"><span class="rs-t">${esc(stepTitle('layers',noun))}</span><span class="rs-d">not needed</span></li>`);
    if(li.length)out.push(`<ul class="rr-steps">${li.join('')}</ul>`);
    // A PASS MENDED IN PLACE, not thrown away: one line under its steps ("Mended 113 elements in place near face 14")
    if(cur.mended)out.push(`<p class="rr-try-why rr-mended">${esc(cur.mended)}</p>`);
    return out.join('');},
  // a step under the row, folded away: the row's name opens them
  _step(row,html){this.bump(row);const r=document.createElement('div');r.className='row';r.innerHTML=html;
    row.body.appendChild(r);this.scroll(row);return r;},
  bump(n){n.count++;n.chev.hidden=false;},
  scroll(n){n.body.scrollTop=n.body.scrollHeight;this.scrollBottom();},

  // what the running run is doing now, in the live line's words ('' when no run is drawn)
  liveNow(){return this.rows&&!this._ended?String(Run.view().current||''):'';},
  /* THE LIVE LINE, inside the row that is running: what it is doing now in plain words, a note when it
     runs long, and a hairline bar when the mesher's count has an estimate beside it (render/run_progress). */
  drawLive(){if(!this.rows)return;
    const v=Run.view(),ended=this._ended;
    // a repair-only run has no mesh rows in view: the wait is said on the repair lane until it starts
    if(this._repairOnly){const r=this._rr;
      // its own words: the mesh's live line names mesh rows ("Reviewing the mesh…") a repair-only run never has
      if(r&&r.state==='todo'){r.now=!ended&&v.live?(v.state==='queued'?'Waiting for a worker':'Getting ready to check your CAD'):'';
        r.liveEl.hidden=!r.now;r.liveEl.innerHTML=r.now?`<span class="rr-now" role="status">${esc(r.now)}…</span>`:'';}
      return;}
    let key=null;
    // a review whose verdict is in is not "Reviewing the mesh…" any more (verdict below)
    if(!ended&&v.live)key=this._activeKey&&this.rows[this._activeKey].state==='active'
      &&!this.rows[this._activeKey].reviewed?this._activeKey
      :(v.state==='queued'?(ROW_KEYS.find(k=>this.rows[k].state==='todo')||null):null);
    // THE ONE BAR: while a section runs it carries exactly one bar and one caption, the same on every route
    // (core/run_format.caption) - inside the running step for the build, under the section's facts for the others
    const t=this.serverNow(),noun=this.noun();
    ROW_KEYS.forEach(k=>{const r=this.rows[k],el=r.liveEl;
      const off=()=>{if(!el.hidden){el.hidden=true;el.innerHTML='';el.dataset.sig='';}};
      if(k!==key){off();return;}
      let cap,host=el;
      if(k==='build'&&v.state!=='queued'){
        const tr=this._try(),st=tr.steps[tr.steps.length-1]||{key:'ready',t0:r.t0||t};
        if(!r.saidEl.querySelector('.rs-live'))this._drawSaid(r);
        host=r.saidEl.querySelector('.rs-live')||el;if(host!==el)off();
        cap=caption({doing:st.doing||stepTitle(st.key,noun),n:st.n,of:st.of,unit:st.unit,noun,elapsed:(t-st.t0)/1000});}
      else{
        const s=r.now&&r.state==='active'&&r.now.t0>=(r.t0||0)?r.now:null;
        const doing=v.state==='queued'?(String(v.current||'').replace(/…$/,'')||'Waiting for a mesh machine')
          :s?s.doing:k==='review'&&r.lane==='reviewer'?'Reviewing the mesh against your brief'
          :k==='engine'&&r.lane==='repair'?'Checking your part for repair':RUNNING[k];
        cap=caption({doing,n:s&&s.n,of:s&&s.of,unit:s&&s.unit,noun,elapsed:(t-((s&&s.t0)||r.t0||this.t0||t))/1000});}
      const sig=JSON.stringify([cap.text,cap.frac==null]);
      host.hidden=false;
      if(host.dataset.sig!==sig){host.dataset.sig=sig;
        host.innerHTML=`<span class="rr-bar${cap.frac==null?' moving':''}" aria-hidden="true"><i style="width:${cap.frac==null?'':barWidth(cap.frac)}"></i></span>`
          +`<span class="rr-now" role="status">${esc(cap.text)}</span>`;}});},

  // MESH RUN: the mesher started, in this attempt. What the row's mark and the attempt count are about.
  startMesh(engine,budget,history){
    const n=this.node('builder');
    n.built=true;this._built.add(this._att||1);
    // a pinned engine opens no engine lane: the engine row still names the engine that ran
    const e=this.rows.engine;
    // ...in its plain label: the event carries the engine's id ("gmsh", "bodyfit"), never shown as it is
    const label=engineLabel(engine);
    if(label&&(!e.lines.has('engine')||this._tries.length>1&&engineFacts(e.lines.get('engine'))[0]!==label)){
      this._line(e,'engine',label+(this._switchFor&&e.lines.has('engine')?` - ${this._switchFor}`:''));this.paint(e);}
    if(this.meshBar)return;
    this.meshBar={t0:this.now(),engine};
    Run.meshing(engine,budget,history,this.now());this.drawLive();},
  // WHAT THE RUNNING MESHER SAYS IT IS DOING ("adding wall layers"), on the live line
  meshStage(label){Run.meshStage(label,this.now());this.drawLive();},
  // THE RUN'S NARRATION: a decision said in plain words is a line of its row; work being done is a
  // folded step and the live line
  narrate(agent,ev){if(!ev||!ev.text)return;
    const row=this.node(agent),t=String(ev.text).trim();
    if(/^(cells|elements|shell elements)$/.test(String(ev.unit||'')))this._unit=String(ev.unit);
    if(/^(cells|elements)$/.test(String(ev.unit||''))&&!this._noun)this._noun=String(ev.unit);
    // A NEW ATTEMPT INSIDE THE BUILD (contracts/narration.atry): its words are the reason and what happens next
    if(row.key==='build'&&isNewTry(ev)){this._newTry(row,t,ev.of);Run.narrate({...ev,kind:'say'},this.now());this.drawLive();return;}
    // ...and a pass mended in place (contracts/narration.amended): said once, under the attempt's steps
    if(row.key==='build'&&isMended(ev)){this._try().mended=t;this._drawSaid(row);Run.narrate(ev,this.now());this.drawLive();return;}
    // the machine the mesh runs on joins the design's planned count
    if(ev.kind==='machine'&&/^Meshing on /.test(t)&&this._machine!==t){this._machine=t;this._drawSaid(this.rows.design);}
    // WHAT A SECTION OTHER THAN THE BUILD IS DOING NOW, for its caption ("Measuring your part · 120 of 925 faces")
    if(row.key!=='build'&&ev.kind!=='say'&&!/^Still /.test(t)){
      const was=row.now&&row.now.doing===t;
      row.now={doing:t,n:ev.n,of:ev.of,unit:ev.unit||'',t0:was?row.now.t0:this.now()};}
    if(row.key==='build'&&ev.kind!=='say'){
      if(!/^Still /.test(t)){if(row.lastStep!==t){row.lastStep=t;}this._buildStep(row,{...ev,text:t});}
      Run.narrate(ev,this.now());this.drawLive();return;}
    // the build's commentary is folded: its steps and its attempts' reasons are what it shows
    // ...and a line another row already shows is not folded under it again (WORD-tmp3, S09-15)
    if(row.key==='build'&&ev.kind==='say'){
      if(!(this.rows&&ROW_KEYS.some(k=>this.rows[k]!==row&&[...this.rows[k].lines.values()].includes(t))))this._fold(row,t);
      Run.narrate(ev,this.now());this.drawLive();return;}
    if(ev.kind==='say'){
      // WORD-tmp3: a line another row already shows is not said again under this one (S09-15: the design's "From
      // your flow conditions: y+ of about 50..." repeated under Creating)
      if(this.rows&&ROW_KEYS.some(k=>this.rows[k]!==row&&[...this.rows[k].lines.values()].includes(t))){
        Run.narrate(ev,this.now());this.drawLive();return;}
      // the build keeps its latest word (why a pass runs again); the design and the review keep each one
      this._line(row,row.key==='build'?'say':'say:'+t,t);
      // the review's own lines give way to the run's verdict once it ends (render/review_row)
      if(agent==='reviewer'){row.reviewSaid=true;(row.rsay||(row.rsay=new Set())).add('say:'+t);}}
    else if(!/^Still /.test(t)&&row.lastStep!==t){row.lastStep=t;
      // the build row lists the mesher's steps in view (_buildStep): folded as well, each would show twice
      if(row.key==='build')this._buildStep(row,t);
      else this._fold(row,t);}
    Run.narrate(ev,this.now());this.drawLive();},
  /* WHAT THE MESHER IS DOING, AS STEPS (owner, 2026-12-01: "Creating the mesh" said only "Meshing on the cloud
     mesher…" for the whole build): each new step the mesher reports (contracts/narration's words) is a line under the
     row, like the design's bullets - a step that ended ticked with its own time, the one running now marked. A count
     moving inside a step stays on the live line under them. */
  // THE RECEIPT a phase published: deterministic rows. The design's is the row's decisions (in view);
  // any other row's is a folded step.
  receipt(agent,ev){if(!ev)return;
    const row=this.node(agent);
    const rows=(ev.rows||[]).filter(r=>r&&typeof r==='object').slice(0,12)
      .map(r=>({label:String(r.label??''),value:String(r.value??''),why:String(r.why??'')}));
    if(rows.length){
      rows.forEach(r=>this._learnNoun(r.why||r.value));
      if(row.key==='design'){row.receipt={title:String(ev.title||''),rows};this._drawSaid(row);}
      // THE MESH'S NUMBERS (pipeline/executor, contracts/narration.quality_facts): the review's four numbers
      else if(row.key==='review'){row.facts=rows;this._drawSaid(row);}
      else this._step(row,`<div class="e-rc"><div class="e-rc-h">${esc(String(ev.title||''))}</div>${rows.map(r=>
        `<div class="e-rc-r"><span class="rr-k">${esc(r.label)}</span>${esc([r.value,r.why].filter(Boolean).join(' - '))}</div>`).join('')}</div>`);}
    Run.receipt({...ev,stage:ev.stage||agent},this.now());this.drawLive();},
  // THE PLAN the run will build (cells, wall layers, where it refines): a line of the design
  plan(agent,summary){const row=this.node(agent);
    if(summary)this._line(row,'plan','Plan: '+summary);
    Run.plan(summary,this.now());this.drawLive();},
  endMesh(cells,unit){this.ensureProc();this._learnNoun(unit);
    const n=Number(cells);
    // the count in the route's own word for one (a shell mesh: "shell elements"); a step's count ("0 of 5 faces")
    // never names what the mesh is made of
    const noun=unit||(/^(cells|elements)$/.test(this._unit||'')?this._unit:'cells');
    // WORD-tmp7: the built count in full digits ("32,418", never "32k"): a measured number, not an estimate
    const words=Number.isFinite(n)&&n>0?`${Math.round(n).toLocaleString('en-US')} ${noun}`:'';
    this._endBuildSteps(this.rows.build);
    if(words)this._line(this.rows.build,'built',`Mesh built: ${words}.`);
    this.meshBar=null;
    // the count said again once the checks have started (the measured one) moves the line, not the run
    if(!this.rows||this.rows.build.state==='active')Run.meshed(words,this.now());
    this.drawLive();},

  /* THE ROW'S MARK SAYS HOW IT ENDED. A tick is earned:
       bad    ✕  a check failed, an error was reported, or the review failed the mesh
       back   ↺  the attempt was sent back for a rebuild from here (set by `attempt`)
       warn   !  it only warned - or a delivered mesh's review left points open
       nomesh –  the build row with no mesher run: nothing was built
       skip   –  a row the run had nothing to do in
       ended  –  the run was cancelled while it was open
       done   ✓  it finished and nothing in it went wrong
     The mark is read from what the row showed (failed checks, a note's tone, the verdict), never
     from the words of a note. */
  markOf(n){
    if(n.mark)return n.mark;
    // a FAIL while the run is open is no cross yet: the run may deliver this mesh or build again (each says so)
    if(n.verdict)return n.verdict==='PASS'?'done':this._ended?'bad':'warn';
    if(n.worst>=2)return 'bad';
    if(n.worst===1)return 'warn';
    if(n.agent==='build'&&!n.built)return 'nomesh';
    // a row the run went past, or a design that decided nothing it said, had nothing to do
    if((n.skipped||n.agent==='design')&&!n.lines.size&&!n.receipt&&!n.worked)return 'skip';
    return 'done';},
  paint(n){if(!n)return;
    if(n.state==='todo'){n.dot.className='tl-dot'+(n.mark?' '+n.mark:'');if(n.mark){n.dot.title=MARKS[n.mark];}return;}
    if(n.state==='active'&&!n.reviewed){n.dot.className='tl-dot active';return;}
    const m=this.markOf(n);
    n.dot.className='tl-dot '+m;n.dot.title=MARKS[m];
    n.dot.setAttribute('role','img');n.dot.setAttribute('aria-label',MARKS[m]);},

  // A REBUILD runs the design, the build and the review again. The rows stay the same four: their times
  // add up, the build row says in one line why it is building again, and the steps of each attempt are
  // set apart under a small "Attempt N" in the fold.
  attempt(n,of){
    if(this._att===n)return;
    this.ensureProc();
    // a run that said no first attempt still had one once anything was built
    const prev=this._att??(this._built.size||this._tries.length?1:null);
    if(prev!=null&&n>prev){
      const rv=this.rows.review,b=this.rows.build;
      const why=rv.verdict==='FAIL'?'the review asked for changes'
        :rv.checks.bad.length?'the mesh did not pass its checks'
          :!this._built.has(prev)?'nothing was built':'the last attempt did not finish';
      // THE SAME LINE AS EVERY OTHER NEW ATTEMPT: why, and what happens next; a switch of engine says its own reason
      const said=this._switchWhy||`The last try stopped: ${why} · building it again`;this._switchWhy='';
      // THE ROW THAT SENT THE RUN BACK - the review, or the build when the run never got that far
      const last=rv.state!=='todo'&&rv.seq>b.seq?rv:b;
      ['design','build','review'].forEach(k=>{const r=this.rows[k];this._close(r);
        Object.assign(r,{state:'todo',worst:0,verdict:null,reviewed:false,mark:null,lastStep:null});
        // the review of the next mesh starts clean: its checks, its words and its pictures are that mesh's
        if(k==='review'){r.checks={n:0,bad:[]};r.lines.clear();r.reviewSaid=false;r.rsay=null;r.rebuild=false;
          r.numbersOnly='';
          if(r.gallery){r.gallery.el.remove();r.gallery=null;r.shots=null;}}
        if(k==='build'){r.lines.delete('built');r.lines.delete('say');r.built=false;r.steps=[];}
        if(k==='design'){r.receipt=null;r.lines.clear();}
        const sep=document.createElement('div');sep.className='tl-att';sep.textContent=`Attempt ${n}`;
        r.body.appendChild(sep);});
      last.mark='back';
      // the build's attempts go on counting: the one that ended is one line, the new one starts its steps again
      if(this._tries.length||this._built.has(prev))this._newTry(b,said,Number(of)>=n?of:null);
      else this._tries=[{k:1,of:null,why:said,steps:[],t0:this.now()}];
      ['design','build','review'].forEach(k=>{this.paint(this.rows[k]);this._drawSaid(this.rows[k]);});}
    this._att=n;this._building=false;
    Run.attempt(n,this.now());this.drawLive();},
  // THE REVIEW'S VERDICT, kept on its row: it decides the row's mark while the run is open (a FAIL is never a
  // tick); once a delivered run ends, the run's verdict does (render/review_row.reviewMark). Its words are the
  // review's own line when the run said one, else the verdict's - said once, in view, never again in the fold.
  // `rebuild`: the review asked for one more pass; the row says so at the end only if none was run.
  verdict(agent,ok,text,rebuild){const n=this.node(agent);
    if(!n.reviewSaid)this._line(n,'verdict',text);
    n.verdict=ok?'PASS':'FAIL';n.rebuild=!ok&&!!rebuild;this.paint(n);
    Run.verdict(ok,this.now());
    // THE REVIEW IS OVER WHEN ITS VERDICT IS IN: the row stops turning and says "Reviewing the mesh…" no more
    // (s06, 3 Dec: "... and it passes." under a row still reviewing). Its time still runs to the run's end - the
    // packaging is this row's too - so the row stays open underneath, wearing its mark.
    if(n.key==='review'){n.reviewed=true;this.paint(n);this._drawSaid(n);}
    this.drawLive();},

  // a passed/failed CHECK - the evidence the user is owed. The STATEMENT comes from the engine; the row
  // says how many passed, and what did not - in the check's `detail` (its number) when the run sent one.
  // The same check said twice is one check (an older executor said a refusal twice: "2 of 10 checks failed"
  // for 1 of 9, dev-areen windsor, 3 Dec).
  check(agent,text,ok,detail){const n=this.node(agent);
    const st=String(text||''),said=String(detail||'').trim()||st,seen=n.checks.seen||(n.checks.seen=new Map());
    const was=seen.get(st);
    if(was&&was.ok===!!ok)return;
    if(was){n.checks.bad=n.checks.bad.filter(t=>t!==was.said);}else n.checks.n++;
    seen.set(st,{ok:!!ok,said});
    if(!ok){n.worst=2;n.checks.bad.push(said);}
    // the review's caption counts the checks said so far against the total the run gave ("Running the checks · 6 of 11")
    if(n.now&&n.now.unit==='checks'&&Number(n.now.of)>0)n.now.n=Math.min(Number(n.now.of),Math.max(Number(n.now.n)||0,n.checks.n));
    if(!was)this._step(n,`<div class="e-check${ok?'':' bad'}"><span class="ic">${ok?'✓':'✕'}</span><span class="ct">${esc(st)}</span></div>`);
    this._drawSaid(n);this.paint(n);},
  // `tone` is the note's own (info | warn | error): an error marks its row failed, a warning marks it
  // warned, and either is said on the row. The engine's sentence and the repair check's line are the
  // engine row's own words.
  info(agent,text,warn,tone){const n=this.node(agent);
    n.worst=Math.max(n.worst||0,tone==='error'?2:warn?1:0);
    const t=String(text||'').trim();
    // A REVIEW THAT LOOKED AT NO PICTURE says so where its pictures would be (render/review_row), never folded away
    if(agent==='reviewer'&&t===NUMBERS_ONLY&&!n.gallery){n.numbersOnly=t;this._drawSaid(n);this.paint(n);return;}
    // A SWITCH OF ENGINE after a mesh was tried is the next attempt's reason, said on the build; the engine fact
    // follows the engine that meshes next
    if(agent==='engine_select'&&!/^Mesh engine:/.test(t)&&(this._built.size||this._att>1)){
      // ...and the next engine's "why" is what the first could not do
      this._switchWhy=t;this._switchFor=t.split(' · ')[0].replace(/^./,c=>c.toLowerCase());
      this.paint(n);this.drawLive();return;}
    if(agent==='engine_select'){Run.engine(t,this.now());this._line(n,'engine',t);}
    else if(agent==='repair')this._line(n,'repair',t);
    else if(warn||tone==='error')this._line(n,'warn:'+t,t);
    if(agent!=='repair'&&agent!=='engine_select')this._fold(n,t,warn?' warn':'');
    this.paint(n);this.drawLive();},
  // `action` arrives already in plain words - the tool roster is named on the backend,
  // beside the tools themselves. The UI does not know what a tool is called.
  tool(agent,action,detail){const n=this.node(agent);this.bump(n);const r=document.createElement('div');r.className='row';
    r.innerHTML=`<div class="e-tool"><span class="tag">step</span><span class="call">${esc(action)}</span></div>`;
    n.body.appendChild(r);
    if(detail){const d=document.createElement('div');d.className='e-detail';d.textContent=detail;n.body.appendChild(d);}
    this.scroll(n);},
  mcp(agent,query){const n=this.node(agent);this.bump(n);const r=document.createElement('div');r.className='row';
    r.innerHTML=`<div class="e-mcp"><span class="ico" aria-hidden="true"><svg viewBox="0 0 16 16" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="7" cy="7" r="4.5"/><line x1="10.6" y1="10.6" x2="14" y2="14" stroke-linecap="round"/></svg></span><span class="lbl">web search · MCP</span>
      <span class="q">${esc(query||'')}</span><span class="hid">results hidden</span></div>`;
    n.body.appendChild(r);this.scroll(n);},
  // A file the run PRODUCED. The event is emitted after the write landed, so the verb
  // is past tense and comes from the backend - the UI does not decide what happened.
  // Delivery is at-least-once and a reconnect replays the backlog, so the same file at
  // the same size renders once however many times it arrives.
  file(agent,path,bytes,op){const n=this.node(agent);n.worked=true;
    const key=`${path}|${bytes}|${op||''}`;
    n.files=n.files||new Set();
    if(n.files.has(key))return;
    n.files.add(key);
    this.bump(n);const w=document.createElement('div');w.className='e-edit';
    w.innerHTML=`<div class="e-edit-h"><span class="ic"></span><span class="fname">${esc(path)}</span>
      <span class="act">${esc(op||'written')}</span><span class="badge">${esc(bytes||'')}</span></div>`;
    n.body.appendChild(w);this.scroll(n);},
  // REASONING - one card per reasoning id, updated across its lifecycle. The
  // backend decides whether there is any content to show; this only renders what
  // arrived. Nothing is estimated here: a duration or a token count that is not in
  // the event does not appear, because an invented "8.4s" is worse than silence.
  reasoning(agent,ev){
    const n=this.node(agent);n.worked=true;
    // THE REVIEW ROW SHOWS WHAT THE REVIEW DECIDED, never the model's own monologue ("I guess I should focus on ...
    // per the rubric", dev-areen windsor, 3 Dec): its reasoning stays in the run's log, off the page
    if(n.key==='review')return;
    n.think=n.think||{};
    const id=ev.id||('anon-'+n.count);
    let card=n.think[id];
    if(!card){
      card=document.createElement('div');card.className='row';
      card.innerHTML='<div class="e-think"><div class="lbl"></div><div class="body"></div></div>';
      n.body.appendChild(card);n.think[id]=card;this.bump(n);
    }
    // Three distinct states, and a fourth for a caller that declared none:
    //   started   -> "Thinking…"        (live, still running, marker pulses)
    //   completed -> "Thinking · 8.4s"  (measured values only, never invented)
    //   failed    -> "Thinking interrupted"
    //   no phase  -> "Thinking"         (prose with no lifecycle; claims nothing)
    const head=reasoningHeader(ev);
    card.querySelector('.lbl').textContent=head.text;
    // a terminal line is a statement about what happened, not a section label
    card.querySelector('.lbl').classList.toggle('measured',head.measured);
    // only an explicitly RUNNING card pulses; a phaseless one is static
    card.querySelector('.e-think').classList.toggle('active',head.running);
    const body=card.querySelector('.body');
    const said=plainReasoning(ev.content);
    if(said){body.textContent=said;body.style.display='';}
    else{body.textContent='';body.style.display='none';}
    this.scroll(n);},

  // TOOLS - the backend supplies the words. In safe mode that is an approved public
  // label and nothing else; in raw mode the real name, arguments and result come
  // too. The browser never maps a tool name to a label: a browser that could has
  // already been told the name.
  // NEVER RAW JSON ON THE PAGE (dev-areen 2026-10-30: the open Review lane showed the reviewer's
  // arguments, results and JSON drafts). A call shows its name in words; its arguments and its
  // result stay out of the page; a reasoning text that is a JSON draft shows only its header.
  toolCall(agent,ev){
    const n=this.node(agent);
    // the review row never shows a tool card ("tool call · Finalized review findings"): its pictures and its
    // findings say what the review did
    if(n.key==='review')return;
    this.bump(n);n.worked=true;
    n.tools=n.tools||{};
    if(ev.id&&n.tools[ev.id])return;                 // replay: one card per call
    const r=document.createElement('div');r.className='row';
    const blocked=ev.status==='blocked';
    r.innerHTML=`<div class="e-tool${blocked?' bad':''}"><span class="tag">${blocked?'blocked':'tool call'}</span>`
      +`<span class="call">${esc(toolWords(ev))}</span></div>`;
    n.body.appendChild(r);
    if(ev.id)n.tools[ev.id]={el:r};
    this.scroll(n);},
  toolResult(agent,ev){
    const n=this.node(agent);
    if(n.key==='review')return;
    n.tools=n.tools||{};
    const t=ev.tool_call_id&&n.tools[ev.tool_call_id];
    const bits=[];
    if(ev.status&&ev.status!=='success')bits.push(ev.status);
    if(typeof ev.duration_ms==='number')bits.push((ev.duration_ms/1000).toFixed(1)+'s');
    if(t&&t.el&&!t.done){
      t.done=true;
      if(bits.length){const m=document.createElement('span');m.className='tres';
        m.textContent=' · '+bits.join(' · ');t.el.querySelector('.e-tool').appendChild(m);}
    }else if(!t){
      this.bump(n);const r=document.createElement('div');r.className='row';
      r.innerHTML=`<div class="e-tool${ev.status==='success'?'':' bad'}"><span class="tag">result</span>`
        +`<span class="call">${esc(toolWords(ev))}</span>`
        +(bits.length?`<span class="tres"> · ${esc(bits.join(' · '))}</span>`:'')+`</div>`;
      n.body.appendChild(r);
    }
    this.scroll(n);},

  // RATIONALE - the application's own conclusion. Always shown: it was written for
  // the reader, in both modes, and it is never a paraphrase of hidden reasoning.
  rationale(agent,ev){
    const n=this.node(agent);
    // the review's conclusion is already its row's line (narration's review line): said once, not again here
    if(n.key==='review')return;
    // at-least-once delivery: the same conclusion replayed is the same conclusion
    const key=(ev.conclusion||'')+'|'+(ev.because||'');
    n.rats=n.rats||new Set();
    if(n.rats.has(key))return;
    n.rats.add(key);
    this.bump(n);
    const r=document.createElement('div');r.className='row';
    r.innerHTML=`<div class="e-rat"><div class="rat-c">${esc(ev.conclusion||'')}</div>`
      +(ev.because?`<div class="rat-w">${esc(ev.because)}</div>`:'')+`</div>`;
    n.body.appendChild(r);this.scroll(n);},
  // THE REVIEWER'S PICTURES: one small grid in the review row, three to a row, filled as the
  // pictures arrive. It sits IN VIEW, under the row's own lines and above its steps: the steps are
  // folded by default (.tl-body is hidden until the row is opened), and a grid put in there was
  // drawn but never seen. Past a few rows the grid scrolls on its own. Each picture says in a few words what it
  // shows ("Wall, front", "Middle slice, x"); the run's replay log keeps them (adapters/event_stream/redis), so a
  // finished run opened again shows them too. The grid sits in the row's lines (render/review_row.PICS_SLOT).
  // `look` "viewport" (PIC-look1): a user's copy, see-through - the viewport's own gradient is painted behind it
  // (img.e-look); an older run's white pictures carry no look and get none
  screenshot(b64,caption,look){const n=this.node('reviewer');
    // a live event can arrive twice; the same render must not stack up. A picture's last bytes hold
    // its checksum, so two different renders of the same size are still told apart.
    const s=String(b64),k=s.length+':'+s.slice(-64);
    n.shots=n.shots||new Set();
    if(n.shots.has(k))return;
    n.shots.add(k);
    if(!n.gallery){const g=document.createElement('div');g.className='e-shots';
      g.innerHTML='<div class="e-shots-h">Pictures<span class="e-shots-n"></span></div><div class="e-shots-grid"></div>';
      n.gallery={el:g,count:g.querySelector('.e-shots-n'),grid:g.querySelector('.e-shots-grid')};}
    const {grid,count}=n.gallery;
    // follow the newest picture only when the reader is not looking further up the grid
    const follow=grid.scrollHeight-grid.scrollTop-grid.clientHeight<8;
    const cap=String(caption||'').trim();
    const b=document.createElement('button');b.type='button';b.className='e-shot';
    b.setAttribute('aria-label',cap?`Enlarge: ${cap}`:`Enlarge picture ${n.shots.size}`);
    if(cap)b.title=cap;
    const im=document.createElement('img');im.alt=cap;im.src=pictureSrc(s);
    const own=look==='viewport';if(own)im.classList.add('e-look');
    b.onclick=()=>openLightbox(im.src,own);
    b.appendChild(im);
    if(cap){const c=document.createElement('span');c.className='e-shot-cap';c.textContent=cap;b.appendChild(c);}
    grid.appendChild(b);
    count.textContent=String(n.shots.size);
    if(!n.gallery.el.isConnected)this._drawSaid(n);
    if(follow)grid.scrollTop=grid.scrollHeight;
    this.scrollBottom();},
  final(data){
    // ONE ENDING PER RUN: two status polls in flight can both see the job end, and a second
    // ending drew a second closing message under the first.
    if(this._ended)return;this._ended=true;
    const cancelled=!!data.cancelled;
    // a delivered mesh whose review left points open is never stamped PASS
    const concerns=data.pass&&data.reviewOutcome==='delivered_with_concerns';
    // a valid mesh the measured limits passed with some figures past a limit: "Passed, with notes",
    // the same words its result screen uses
    const notes=data.pass&&data.reviewOutcome==='passed_with_notes';
    // WORD-tmp1: a typed ask the mesh did not meet - never a pass with notes: the warning mark and the count in words
    const asks=data.pass&&data.reviewOutcome==='asks_not_met'?(data.asks||{missed:1,total:0}):null;
    const missed=asks?(asksWords(asks)||'something you asked for was not met'):'';
    const failed=!data.pass&&!cancelled;
    const outcome=concerns||asks?'concerns':notes?'notes':data.pass?'pass':cancelled?'cancelled':'fail';
    // THE MARKS FOLLOW HOW THE RUN ENDED (see markOf). A cancelled run's open row stopped; a failed
    // run shows its failure where it stopped, unless a row already shows it; a delivered mesh whose
    // review left points open is a warning on that review, not a failure.
    const rows=this.rows?ROW_KEYS.map(k=>this.rows[k]):[];
    const open=rows.filter(n=>n.state==='active');
    // THE REPAIR LANE ends with the run: a lane still open when the run failed is where it stopped
    if(this._rr&&this._rr.state==='active'){if(cancelled)this._rr.mark='ended';else if(failed)this._rr.mark='bad';}
    if(data.repair&&data.repair.choice==='standalone')this.repairOnly();
    // a mesh was built from the repaired part when a repair-and-mesh run passed: its lane then says only how many
    // meshing tools accept the part, never "may still fail to mesh" under a mesh that is ready
    const repairSaid=data.repair?this._repairEnded(data.repair,!!data.pass&&data.repair.choice!=='standalone'):null;
    if(cancelled)open.forEach(n=>{n.mark='ended';});
    else if(failed&&!rows.some(n=>n.state!=='todo'&&this.markOf(n)==='bad'))open.forEach(n=>{n.mark='bad';});
    // A DELIVERED MESH'S REVIEW NEVER WEARS A CROSS when every check on it passed: a request for one more pass that was
    // not acted on is a quiet note under a tick (owner, 2026-12-01: an X over "All 11 checks passed"); with concerns,
    // the warning it always was
    // ONE STORY ON A DELIVERED MESH'S REVIEW ROW (owner, 3 Dec: a red cross, "asked for one more pass" and "left points
    // open" over a run that passed with notes): its words and its mark are the run's verdict (render/review_row) - an
    // amber mark when anything fell short or the result carries notes, else a tick; never a cross on a delivered mesh
    const rv=this.rows&&this.rows.review;
    if(rv&&rv.state!=='todo'&&(rv.end=reviewEnd(data,rv)))rv.mark=reviewMark(rv.end,rv);
    // THE REVIEW'S VERDICT AND ITS TIME, said the same way on every route (core/run_format.verdictWords)
    if(rv&&rv.state!=='todo'&&!cancelled){rv.verdictWord=verdictWords(data);
      const t0=Date.parse(data.createdAt||''),t1=Date.parse(data.endedAt||'');
      if(t0>0&&t1>t0)rv.tookWords=`Took ${elapsedWords((t1-t0)/1000)} in all`;}
    // a mesh still running when the run ended stops where it is
    this.meshBar=null;
    // the open rows close when the job ended, and the run's clock stops there
    this.at(data.endedAt);
    if(this.rows)this._endBuildSteps(this.rows.build);
    {const t0=Date.parse(data.createdAt||''),t1=Date.parse(data.endedAt||'');
     Run.final({...data,concerns,notes,asks,totalMs:t0>0&&t1>0?t1-t0:(this.t0?this.now()-this.t0:null)},this.now());}
    open.forEach(n=>this._close(n));
    this._repairClose();
    this.clock(data.createdAt,data.endedAt);
    if(!this.finished){this.finished=true;
      const c=this.proc&&this.proc.querySelector('.proc-clock');if(c&&this.t0)c.textContent=fmtDur(this.serverNow()-this.t0);}
    // the run's total is known now: no row reads longer than it
    rows.forEach(n=>{if(n.state==='done'&&n.spent)n.dur.textContent=fmtDur(this._capped(n.spent));});
    // HOW MANY ATTEMPTS, as the run counted them: only one that ran a mesher counts. Said on the build
    // row when there was more than one, or when none built anything.
    const opened=this._att!=null||this._built.size>0;
    const att=attemptsLabel(opened,this._built.size,data.attempts);
    const b=this.rows&&this.rows.build;
    // an engine that reports no final count still says it built one - never a live count passed off as it
    if(b&&b.built&&!b.lines.has('built')&&!failed&&!cancelled)this._line(b,'built','Mesh built.');
    if(b&&this._built.size>1)this._line(b,'attempts',`Took ${att}.`);
    // a row the run never reached says so; every other row says its own words (ROWS[].none when silent)
    rows.forEach(n=>{if(n.state==='todo'&&!n.lines.size&&(failed||cancelled)){n.saidEl.innerHTML='<p class="rr-line none">Not reached.</p>';}
      else this._drawSaid(n);this.paint(n);});
    // A REPAIR-ONLY RUN'S HEADER SAYS HOW THE REPAIR WENT, not just that the run passed: green only for a part
    // repaired outright (prod, 0057_00578564: a green "Repair finished" over "3 of 5 fixed" and a lane marked "!")
    const repairTone=this._repairOnly&&data.pass&&repairSaid&&repairSaid.cls!=='pass'
      ?({info:'repair-info',fail:'fail'}[repairSaid.cls]||'repair-warn'):'';
    const repairTitle=!repairTone||repairTone==='repair-info'?'Repair finished'
      :repairSaid.head==='CAD repaired.'?'CAD repaired, but it may not mesh':repairSaid.head.replace(/\.$/,'');
    if(this.proc){this.proc.classList.add('done','r-'+(repairTone||outcome));   // the header's mark takes the verdict's colour
      // A FINISHED RUN WEARS A FINISHED MARK - a tick, a cross, a "!" or a dash - never the running ring standing still
      const orb=this.proc.querySelector('.proc-orb'),end=repairTone||outcome;
      if(orb)orb.innerHTML='<circle class="end-ring" cx="12" cy="12" r="10"/>'+(END_GLYPH[end]||END_GLYPH.pass);
      // ONE STATEMENT OF THE ENDING: the title says it; the clock beside it is the run's one total time
      this.proc.querySelector('.proc-title').textContent=this._repairOnly?(data.pass?repairTitle:cancelled?'Run cancelled':'Repair failed')
        :concerns?'Mesh ready, with concerns':asks?`Mesh ready, but ${missed}`:notes?'Mesh ready, with notes':data.pass?'Mesh ready'
        // a change to a delivered mesh that did not come through: that mesh is still there, as it was
        :this._changeRun?(cancelled?'Change cancelled':'Change not made'):cancelled?'Run cancelled':'Run failed';
      this.proc.querySelector('#proc-sub').textContent=cancelled&&data.cancelReason?`reason: ${data.cancelReason}`:'';
      this.proc.dataset.attempts=att;
      // a cancelled change is said in its one line: nothing ran, so no step rows each saying "Not reached."
      if(this._changeRun&&cancelled&&this.tl){this.tl.style.display='none';this.proc.classList.add('proc-oneline');}
      const cb=this.proc.querySelector('#proc-cancel');if(cb)cb.hidden=true;
      // A DELIVERED MESH'S BOX FOLDS TO ITS ONE HEADER LINE (owner, 14 Dec: "so much text ... cut it down immensely"):
      // the verdict and the time; the steps and their figures open from the header, the reviewer's pictures stay in
      // view as one row of thumbnails. A failed or cancelled run, and a repair, keep their steps open: where it stopped
      // is the point.
      if(data.pass&&!this._repairOnly&&!cancelled)this._foldBox();}
    this.drawLive();
    if(opened)data={...data,attempts:this._built.size};    // the viewer says the same number

    // FINAL RESULT - one turn in the SAME conversation that took the request, so the
    // verified result reaches the user through the identity they have been talking to.
    // The text is rendered by application code from durable facts; nothing here reworks
    // it, and no second persona announces it.
    // A message of several lines is the backend's structured account (final_result.render_message):
    // drawn as a summary with its detail folded away. A one-line ending stays a plain chat line.
    if(data.text&&String(data.text).includes('\n'))this.outcome(data.text,{concerns,notes,asks,change:this._changeRun,
      engineer:data.leadBy==='mesh_engineer'});
    else if(data.text)this.chat('assistant',data.text);

    const anchor=document.createElement('div');this.col().appendChild(anchor);
    // The stage does not know what a viewer is. It states what happened and where the result
    // may be attached; the application decides whether that means opening one.
    onResult(data, anchor);
    this.scrollBottom();},
};
