// Responsibility: Present the delivered mesh - its surface, its deliverables, and the controls on it.
// Owns: the vtk.js boundary - the surface fetch, the render loop, the camera, and the cleanup after them.
// Boundaries: it starts no run and reassigns no shared state; the dispute modals belong to dispute.js.

/* THE VIEWER: the delivered mesh, its deliverables, and the controls attached to it.
 *
 * One boundary for everything vtk.js-shaped. It fetches the surface, builds the panel, owns the
 * render loop and the camera, and cleans up after itself.
 *
 * What it no longer does: reach for `startPipeline`, mutate `UI.proc/nodes/tl`, or reassign
 * `jobId`. The dispute modals moved to viewer/dispute.js - they were a different concern that
 * happened to live here.
 */
import { esc, fmtBytes } from "../core/format.js";
import { getSurface } from "../api/endpoints.js";
import { attachWorkspace } from "./ws_viewer.js";
// a limit as every screen writes it ("limit 0.10", "limit 70°"): 07's shared rule
import { fmtValue } from "../workspace/measures/ramp.js";
import { headers } from "../api/client.js";
import { acceptMesh } from "./dispute.js";
import { bindMeshPick } from "./mesh_pick.js";
import { crinkle, polysOf, readSection } from "./section_volume.js";

/** Where a boundary is, in plain words, from its name - never the name itself. */
function placeWords(patch) {
  const n = String(patch || "").toLowerCase();
  if (/inlet|intake|inflow/.test(n)) return "the inlet";
  if (/outlet|exhaust|outflow/.test(n)) return "the outlet";
  if (/symm/.test(n)) return "the symmetry plane";
  if (/far.?field|free.?stream|tunnel|domain|ground|floor|^sides?$|^top$|^bottom$/.test(n)) return "the outer boundary";
  return "the part";
}
// a boundary named in plain words, as a line starts: "The part", "The inlet" - never "wall" or "walls_3"
const placeLine = (patch) => { const w = placeWords(patch); return w.charAt(0).toUpperCase() + w.slice(1); };
import { VIEWER_FALLBACK } from "./config.js";
// which conversation this run came from: the scope the way up is remembered against
import { get as getState } from "../core/state.js";
// vtk.js itself, loaded once for the page, and the decoders for the buffers it is handed
import { b64f32, b64u32, b64u8, loadVtk } from "./scene/vtk_load.js";
import { mountCanvas } from "./scene/canvas.js";
import { fitBounds, validBounds } from "./scene/fit.js";
import { makeOverlay } from "./scene/overlay.js";
import { bindFreshDownloads } from "../render/download.js";
import { MOUSE_HINT, UP_AXES, VIEW_PRESETS, isUpAxis, orient, presetView, saveUp, savedUp, shield, upScope, upVector } from "./view_controls.js";
// the floating toolbar (View, Section, Parts, Measure, Snapshot) and the part's theme colours
import { ICONS, axesHtml, bindSeg, bindToolbar, cssRgb, drawAxes, onTheme, optRow, savePng, segHtml, setSeg, snapshotPng, themeRgb, toolbarHtml } from "./toolbar.js";
// a delivered thermal model (an ECXML upload) is read part by part, with slices and its own files
import { bindThermalResults, sliceColour, thermalDownloads, thermalResultsHtml } from "./thermal_results.js";
// a delivered FEA mesh (a structural solid) is read face by face, with its quality against each
// solver limit, its plan and its hot spots (FEA build step 5)
import { bindFeaResults, feaResultsHtml } from "./fea_results.js";
import { bindDownloadMenu, bindResultPanel, countLabel, three, downloadsHtml, hotSpotsHtml, keyNumbers, keyNumbersHtml, meshLine, namedSolver, notesHtml, pastRows, pastWords, presetRows, signoffHtml, solverChecks, checkChoiceHtml, verdictHtml, verdictOf, LAYER_RGB, whereGroups } from "./result_panel.js";

/* THE MESH VIEWPORT READS LIKE A PRE-PROCESSOR (14 Dec, Areen: "like ANSA", with its pictures): a charcoal
   gradient behind the part, one solid copper body, and on an assembly each part its own muted colour the way a
   pre-processor colours its property ids - so parts read apart at a glance; dark mesh lines on every cell and a soft
   sheen. Values from the theme (tokens.css --viewer-*, --part-body, --part-tint-1..7); these are the fallback. */
const _PATCH_FALLBACK=[[0.690,0.396,0.227],[0.773,0.561,0.639],[0.741,0.718,0.518],[0.561,0.749,0.749],
                       [0.831,0.678,0.235],[0.541,0.659,0.227],[0.557,0.353,0.651],[0.659,0.624,0.569]];
function patchColours(){
  return _PATCH_FALLBACK.map((c,i)=>themeRgb(i?`--part-tint-${i}`:'--part-body',c));}
const _AMB=0.20,_DIF=0.85,_SPEC=0.22;
const _EDGE=[0.11,0.09,0.08];          /* dark mesh lines on every cell, as a pre-processor draws them */
/* darker while the faces carry colour, so every cell still reads against the data (the original
   heatmap's edge, lightened with the calm end of its scale so a whole part does not read dark) */
const _EDGE_HEAT=[0.24,0.23,0.22];
const _SEL=[0.886,0.173,0.173],_SEL_EDGE=[0.50,0.07,0.08];   /* the site's mesh accent, 226 44 44 */
const HEAT_HINT='Click a face to see its numbers · Drag still rotates';
const MEASURE_HINT='Click two points on the part · Drag still rotates';
// the page's own controls laid over the canvas: a click on one is never a click on the part
const ON_CANVAS_UI='.v-pin,.v-legend,.v-probe,.v-heatctl,.vt,.v-ov,.v-picked,.v-mlabel';

/* the reviewer's full reasoning, whole and folded away - it used to be cut at 600 characters */
function reasonDetails(text){
  const t=String(text||'').trim();
  return t?`<details class="oc-more"><summary>Why the reviewer said this</summary><p>${esc(t)}</p></details>`:'';
}

/* THE TOOLS ON THE CANVAS: one toolbar floating at the top - View, Section, Parts, Measure,
   Snapshot - each opening one small overlay; the axes in the corner; the part the user picked as
   a small chip along the bottom. Every control a tool needs is in its overlay, so nothing is a
   column of buttons beside the part. */
function viewerToolsHtml(job,upAxis){
  const upOpts=UP_AXES.map(([v,l])=>`<option value="${v}"${v===upAxis?' selected':''}>${l}</option>`).join('');
  const view=`<div class="vo-list">
      <button type="button" class="vo-item" id="v-fitbtn-${job}">Fit to screen<span class="vo-kbd">F</span></button>
      <button type="button" class="vo-item" id="v-fitall-${job}" hidden>Fit all<span class="vo-kbd">ground and all</span></button>
      ${Object.entries(VIEW_PRESETS).map(([k,v])=>`<button type="button" class="vo-item" data-view="${k}">${v.label}</button>`).join('')}
    </div>
    ${optRow('Up',`<select class="vo-select" id="v-up-${job}" aria-label="Which axis points up">${upOpts}</select>`)}
    ${optRow('Camera',segHtml('camera',[['persp','Perspective'],['flat','Flat']],'persp','Camera'))}
    ${optRow('Axes',segHtml('axes',[['on','On'],['off','Off']],'on','Axes'))}`;
  const section=`${optRow('Cut across',segHtml('cut-axis',[['x','X'],['y','Y'],['z','Z']],'x','Cut across'))}
    ${optRow('Where',`<input type="range" class="vo-range" id="v-cut-at-${job}" min="0" max="100" value="50" aria-label="Where the cut is">`)}
    <div class="vo-foot"><button type="button" class="vo-pill" id="v-cut-on-${job}" aria-pressed="false">Section off</button>
      <button type="button" class="vo-pill" id="v-cut-flip-${job}">Flip</button></div>`;
  const parts=`<label class="vo-search">${ICONS.search}<input type="search" id="v-parts-q-${job}" placeholder="Find a part" aria-label="Find a part" autocomplete="off"></label>
    <div class="vo-h"><span id="v-bnd-count-${job}">Parts</span><button type="button" class="vo-link" id="v-bnd-restore-${job}">Show all</button></div>
    <div class="vo-rows" id="v-bnd-chips-${job}"></div>
    <div class="vo-h"><span>Show</span></div>
    ${optRow('Surface',segHtml('surface',[['solid','Solid'],['edges','Solid + edges'],['wire','Wire']],'edges','Surface'))}
    <div class="vo-colour-row" hidden><div class="vo-h"><span>Colour by</span></div>
      <div class="vo-list" id="v-colour-${job}" role="group" aria-label="Colour by"></div></div>
    <p class="vo-note">Click a part to find it. Esc closes.</p>`;
  const measure=`<p class="vo-tag">Distance between two points</p>
    ${optRow('Distance',`<span class="vo-num" id="v-meas-val-${job}">-</span>`)}
    <div class="vo-foot"><span class="vo-note" id="v-meas-note-${job}">Click two points on the part.</span>
      <button type="button" class="vo-pill" id="v-meas-clear-${job}">Clear</button></div>`;
  const snapshot=`${optRow('Background',segHtml('snap-bg',[['scene','Scene'],['transparent','Transparent'],['white','White']],'scene','Background'))}
    ${optRow('Size',segHtml('snap-scale',[['1','1×'],['2','2×'],['4','4×']],'2','Size'))}
    ${optRow('Colour bar',segHtml('snap-bar',[['yes','Include'],['no','Leave out']],'yes','Colour bar'),{cls:'vo-snap-bar',hidden:true})}
    <button type="button" class="vo-save" id="v-snap-save-${job}">Save picture</button>`;
  return toolbarHtml('v-'+job,[{key:'view',body:view},{key:'section',body:section},{key:'parts',body:parts},
                               {key:'measure',body:measure},{key:'snapshot',body:snapshot}])
    +axesHtml('v-axes')
    // the measured line is drawn over the part, so it still shows where it passes behind a face
    +`<svg class="v-mline" aria-hidden="true" hidden><line x1="0" y1="0" x2="0" y2="0"/></svg>`
    +`<div class="v-picked" id="v-picked-${job}" role="status" hidden>
        <span class="vp-n"></span><span class="vp-t"></span>
        <button type="button" class="vp-b" data-a="iso" aria-pressed="false">Show only this</button>
        <button type="button" class="vp-b" data-a="hide">Hide</button>
        <button type="button" class="vp-x" data-a="clear" aria-label="Clear the pick">${ICONS.close}</button></div>`;
}

/* WHICH WAY UP, AND WHERE IT IS REMEMBERED. The choice belongs to the conversation the run came
   from, so the part and its delivered mesh agree; a run opened by link knows no conversation and
   falls back to its own job, as every run used to. */
const upStore = (job) => upScope(job, getState.runOrigin(job));

/* A REVISED MESH TAKES THE OLD ONE'S PLACE: each open view lends its camera, and the run that
   revised it opens on that camera, the old view going as it opens (openViewer opts.replaces). */
const _views={},_carried={},_openOpts={},_wsOpts={};
// RESULT-7: the solver each open result is checked against ("": the run's own limits)
const _checks={};
/** The camera of the open view of `job`, or null. */
export function viewCamera(job){const v=_views[job];return v?v.camera():null;}

export async function openViewer(job,anchorEl,opts){
  opts=opts||{};
  if(document.getElementById('viewer-'+job)){document.getElementById('viewer-'+job).scrollIntoView({behavior:'smooth'});return;}
  const box=document.createElement('div');box.className='viewer';box.id='viewer-'+job;
  // THE RESULT SCREEN (revamp 5/5) reads top to bottom the way a glance does: is it good, how big
  // and how good, take it away, then two folded lists. Everything long is in the Mesh report.
  const notesFor=(surf,extra=[],only=null,where=[])=>{
    const fea=surf&&surf.fea;
    const fromRun=(opts.withNotes||[]).length||(opts.concerns||[]).length;
    // a mesh opened without the run's own notes still lists the figures past a limit, in the server's words
    // RESULT-4: a QUALITY row past its limit is always listed, with its count and the way to its elements -
    // the chat says it, the panel takes the user to it; any other row the run already said stays the chat's alone
    // RESULT-7: a solver chosen in "Check against" lists that solver's checks instead (`only`)
    const feaRows=only?only.rows:fea&&fea.check?pastRows(surf).filter(r=>!fromRun||r.quality):[];
    // SAID ONCE (S05-16): the run's concerns and its figures past a limit are the chat's closing message, listed there
    // in full - the panel lists only what the chat does not say (a figure this page measured, or the check's own rows
    // on a mesh opened without its run's notes), and the quality rows' counts. The reviewer's notes are the panel's:
    // the chat points here (C-15).
    return notesHtml([
      {kind:'Why it was not signed off',items:opts.unreviewed?(opts.findings||[]):[],serious:true},
      {kind:only?only.kind:'Past a limit',items:(only?feaRows.filter(r=>!r.met):feaRows).concat(only?[]:extra),past:true},
      {kind:only?only.within:'',items:only?feaRows.filter(r=>r.met):[]},
      // RESULT-9: where on a flow mesh - its wall layers, the openings placed and not meshed
      ...where,
      {kind:'Reviewer notes',items:opts.notes||[]}],
      opts.unreviewed?reasonDetails(opts.reasoning):'');};
  const _up=upStore(job);
  const upAxis=savedUp(_up.scope,_up.id)||'+z';
  box.innerHTML=`<div class="v-bar">
      <div class="v-sec v-head rp-head">
        ${opts.noMesh?'':verdictHtml(verdictOf(opts))}
        <div class="v-row"><span class="v-status" id="v-status-${job}">loading…</span></div>
      </div>
      ${opts.unreviewed?`<div class="v-why">
        <p class="v-why-p">Look at it yourself. If it is good enough for your study, say so: it is checked
        again against <i>your</i> standard and delivered.</p>
        <div class="v-why-act"><button class="v-btn primary" id="v-accept-${job}">This is acceptable →</button></div>
        </div>`:''}
      <div class="v-sec rp-shape" id="v-shape-${job}" hidden></div>
      <div class="v-sec rp-mesh"><h3 class="rp-h">Mesh</h3><div class="rp-keys-host" id="v-keys-${job}">${keyNumbersHtml(keyNumbers({},opts))}</div></div>
      ${opts.noMesh?'':`<div class="v-sec v-dl">${downloadsHtml(job,opts.files||[],{report:signoffHtml(job,opts.files||[],
        // RESULT-5: never while a run is going
        {live:['pending','queued','running'].includes(getState.jobStatus())})})}<div class="rp-check-host" id="v-checkh-${job}"></div></div>`}
      <div class="v-fea" id="v-fea-${job}"></div>
      <div class="v-sec rp-lists" id="v-lists-${job}">
        <div class="rp-notes-host" id="v-notes-${job}">${notesFor(null)}</div>
        <div class="rp-spots-host" id="v-spots-${job}"></div></div>
      <div class="v-thermal" id="v-thermal-${job}"></div>
      </div>
    <div class="v-canvas" id="v-canvas-${job}">
      <div class="v-loading" id="v-load-${job}"><svg class="v-spin" viewBox="0 0 24 24" aria-hidden="true"><circle class="sp-arm" cx="12" cy="12" r="7.2"/><path class="sp-hd" d="M19.20 8.16L22.40 14.56L16.00 14.56Z"/><path class="sp-hd" d="M4.80 15.84L1.60 9.44L8.00 9.44Z"/></svg><div>Loading mesh…</div></div>
      ${viewerToolsHtml(job,upAxis)}
      <div class="v-hint" id="v-hint-${job}">${MOUSE_HINT}</div>
      <div class="v-count" id="v-count-${job}"></div></div>`;
  _openOpts[job]=opts;
  // each Download click asks the API for a fresh link, so one read long after the page loaded -
  // or a large file's retry - never meets an expired one
  // RESULT-7: with a solver chosen, the Report is the stored page with that solver's table shown (the API's copy)
  box.addEventListener('click',async e=>{const a=e.target&&e.target.closest&&e.target.closest('.rp-signoff');
    const k=_checks[job];if(!a||!k)return;
    e.preventDefault();e.stopImmediatePropagation();
    if(a.dataset.busy)return;a.dataset.busy='1';
    try{const r=await fetch(`/api/v1/simulation/${job}/signoff.html?check=${encodeURIComponent(k)}`,{headers:headers()});
      if(!r.ok)throw new Error('signoff '+r.status);
      const url=URL.createObjectURL(await r.blob()),d=document.createElement('a');
      d.href=url;d.download=`signoff_${String(job).slice(0,8)}_${k}.html`;document.body.appendChild(d);d.click();d.remove();
      setTimeout(()=>URL.revokeObjectURL(url),10000);}
    catch(err){a.title="The report with this solver's table isn't available; choose Hexera limits under Check against to download it.";
      console.warn('signoff report',err);}
    finally{delete a.dataset.busy;}},true);
  bindFreshDownloads(box);
  bindDownloadMenu(box);
  bindResultPanel(box,job,{fetchReport:async j=>{
    const r=await fetch(`/api/v1/simulation/${j}/report.html`,{headers:headers()});
    if(!r.ok)throw new Error('report '+r.status);
    return r.blob();}});
  // once the mesh is read: its key numbers, and for an FEA mesh its notes and its hot spots by kind
  const fillResult=(surf)=>{
    const keys=document.getElementById('v-keys-'+job);
    // CLEAN SCREEN (14 Dec): one table - each figure a row. The count is the viewport's own count line, never said twice;
    // what the mesh is made of is a row of the same table, named for what it says ("Element type  10-node tets · ≈ 0.14 mm",
    // "Cell type" for CFD) - it carries no count, so it never wears the count's name
    // (the engineer's mesh says what its elements are on its count row: no second row for it)
    const made=surf&&surf.fea&&surf.fea.panel?'':meshLine(surf||{}).replace(/^[\d,]+\s+/,'').replace(/\babout (?=\d)/g,'≈ ');
    const card=!!(surf&&surf.fea&&surf.quality_fields&&surf.quality_fields.metrics&&surf.quality_fields.metrics.scaled_jacobian);
    const kl=keyNumbers(surf||{},opts).filter(x=>(!x.count||(surf&&surf.fea))&&!(card&&/^(Worst (scaled Jacobian|element)|Growth)$/.test(x.k)))
      .map(x=>card&&x.k==='Element sizes'?{...x,k:'Sizes'}:x);
    if(keys)keys.innerHTML=keyNumbersHtml(kl).replace(/<\/dl>$/,'')
      +(made?`${kl.length?'':'<dl class="rp-keys">'}<div class="rp-made"><dt>${surf&&surf.fea?'Element type':'Cell type'}</dt><dd>${esc(made.charAt(0).toUpperCase()+made.slice(1))}</dd></div>`:'')
      +(kl.length||made?'</dl>':'');
    const fea=surf&&surf.fea;
    // RESULT-4: a row past its limit takes the view to its elements; a second click (or Esc) comes back
    const bindPast=(rows)=>{const notes=document.getElementById('v-notes-'+job);if(!notes)return;
      const heat0=(window._vdbg||{})[job+':heat'];
      notes.querySelectorAll('.rp-past').forEach(b=>{const r=rows.find(x=>x.key===b.dataset.row);
        // no view to take the user to (no heatmap on this mesh): the row stays, as words and its count, never a dead button
        if(!r||!heat0||!heat0.select||(r.view==='layers'&&!heat0.layers())){const d=document.createElement('div');d.className='rp-kind';d.innerHTML=b.innerHTML;b.replaceWith(d);return;}
        b.onclick=()=>{const heat=(window._vdbg||{})[job+':heat'];if(!heat||!heat.select)return;
          heat.select({key:r.key,metric:r.metric,test:r.test||undefined,places:r.places,layers:r.view==='layers',ring:r.ring||0,
                       ask:r.ask||null,spread:r.spread||null,
                       words:r.hint||r.countText||(r.count!=null?pastWords(r.count,r.noun,!!r.yours):'')},
            on=>notes.querySelectorAll('.rp-past').forEach(x=>x.setAttribute('aria-pressed',String(on&&x===b))));};});};
    // RESULT-7: CHECK AGAINST a solver's own default limits - the same stored elements, counted on the worker against
    // that solver's table; the verdict stays the run's. Starts on the solver the user's own notes named.
    const said0=(opts.withNotes||[]).concat(opts.concerns||[]);
    const solvers=solverChecks(surf||{});
    if(_checks[job]===undefined)_checks[job]=namedSolver(said0.concat(opts.notes||[]),solvers);
    const drawNotes=()=>{const notes=document.getElementById('v-notes-'+job);if(!notes)return [];
      const p=solvers.find(s=>s.key===_checks[job]);let rows;
      if(p){rows=presetRows(p);const where=fea?[]:whereGroups(surf||{});
        notes.innerHTML=notesFor(fea?surf:null,[],{kind:`Past ${p.name}'s limits`,within:`Within ${p.name}'s limits`,rows},where);
        rows=rows.concat(...where.map(g=>g.items));
        const d=notes.querySelector('details');if(d)d.open=true;}
      else if(fea){rows=pastRows(surf||{},said0);notes.innerHTML=notesFor(surf);}
      else{rows=pastRows(surf||{},said0);const where=whereGroups(surf||{});
        notes.innerHTML=notesFor(null,rows,null,where);rows=rows.concat(...where.map(g=>g.items));}
      bindPast(rows);return rows;};
    const drawChoice=()=>{const h=document.getElementById('v-checkh-'+job);if(!h)return;
      h.innerHTML=checkChoiceHtml(job,solvers,_checks[job]||'');
      const sel=h.querySelector('select');if(!sel)return;
      sel.onchange=()=>{_checks[job]=sel.value;const heat=(window._vdbg||{})[job+':heat'];
        if(heat&&heat.selection&&heat.selection())heat.clear();
        drawChoice();drawNotes();};};
    drawChoice();
    if(!fea){
      // a CFD figure past its limit is a note, as the Mesh report says (dev-areen 2026-10-30: the
      // screen said "Passed." with the non-orthogonality in orange, the report "Passed with notes")
      const past=pastRows(surf||{},said0);
      drawNotes();
      if(!past.length)return;
      // (a figure the run already said is the run's note, not one only this page found: the verdict reads as before)
      const fresh=past.filter(r=>!r.said).length;
      const head=box.querySelector('.rp-verdict');
      if(head&&fresh)head.outerHTML=verdictHtml(verdictOf({...opts,pageNotes:fresh}));
      return;}
    drawNotes();
    const head=box.querySelector('.rp-verdict');
    // THE HEAD SAYS THE RUN'S OWN COUNT (the approved mock, 16 Dec): elements past the shape limit make a passed mesh
    // "Needs review", with how many and in how many areas - the same figures as the card under it
    let v=verdictOf(opts,fea);
    const sh=((window._vdbg||{})[job+':heat']||{}).shape;const s=sh?sh():null;
    if(s&&s.n>0&&(v.cls==='pass'||v.cls==='notes'))
      v={cls:'warn',review:true,head:'Needs review',
         sub:`${s.n.toLocaleString('en-US')} ${s.noun}${s.n===1?' is':'s are'} past the shape limit, in ${s.areas} area${s.areas===1?'':'s'}.`};
    if(head)head.outerHTML=verdictHtml(v).replace('class="rp-verdict warn"',v.review?'class="rp-verdict warn rp-review"':'class="rp-verdict warn"');
    const host=document.getElementById('v-spots-'+job),spots=fea.hot_spots||[];
    if(!host||!spots.length)return;
    host.innerHTML=hotSpotsHtml(spots);
    const dbg=()=>(window._vdbg||{})[job+':fea']||{};
    bindResultPanel(host,job,{spots,point:at=>dbg().point&&dbg().point(at),
                              isolate:face=>dbg().isolate&&dbg().isolate(face)});};
  // THE MESH TAKES THE STAGE. With a workbench on the page the delivered mesh fills it and the
  // conversation becomes the drawer beside it; an earlier result stays in the DOM, hidden, so
  // its context is not torn down under a still-running render. Without one (an embedding
  // page) the viewer opens inline after its anchor, as it always did.
  const _wb=document.getElementById('workbench'),_app=document.getElementById('app');
  if(opts.replaces){const was=viewCamera(opts.replaces);if(was)_carried[job]=was;
    delete _views[opts.replaces];document.getElementById('viewer-'+opts.replaces)?.remove();
    // its "Mesh | Repair" switch and repair result go with it: left behind, the new mesh showed two tab bars (10 Dec)
    ['rr-tabs-','repair-'].forEach(p=>document.getElementById(p+opts.replaces)?.remove());}
  if(_wb&&_app&&opts.takeover!==false){
    _wb.querySelectorAll('.viewer').forEach(v=>{v.hidden=true;});
    _wb.appendChild(box);
    _app.classList.add('wb');_app.classList.remove('wb-collapsed');
    const _tg=document.getElementById('wb-toggle');
    if(_tg){_tg.hidden=false;
      _tg.onclick=()=>{const on=_app.classList.toggle('wb-collapsed');
        _tg.textContent=on?'Show chat':'Hide chat';
        _tg.setAttribute('aria-pressed',on?'true':'false');};}
  } else anchorEl.after(box);
  // CASE B - "this is acceptable": the user amends the ACCEPTANCE CRITERIA, not the
  // mesh. Their statement joins the review brief, the SAME mesh is re-reviewed against
  // it, and the verdict is honoured (it can still fail). Validity is never overridden.
  const _acc=document.getElementById('v-accept-'+job);
  if(_acc)_acc.onclick=()=>acceptMesh(job,opts.findings||[]);

  // lazy: fetch + init only once the panel is actually on screen - until
  // then (and while fetching) the viewport shows the loading screen
  const start=async()=>{
    // A BUILD WITH NO MESH TO SHOW (still building, or not delivered: its mesh was not kept): the canvas says so in
    // words, and the head has no verdict (it read "Passed." over a build still building). A build still building
    // shows the part's CAD meanwhile (opts.cadSkin: the check's skin), its words on the status line; a part with no
    // skin to draw keeps the words on the canvas
    if(opts.noMesh){const l=document.getElementById('v-load-'+job);if(l)l.innerHTML=`<div>${esc(opts.noMesh)}</div>`;
      const st=document.getElementById('v-status-'+job);if(st)st.textContent='';
      if(!opts.cadSkin)return;
      try{
        await loadVtk();
        const uiCfg={...VIEWER_FALLBACK};
        const cr=await fetch('/api/v1/client-config',{headers:headers()}).catch(()=>null);
        if(cr&&cr.ok)Object.assign(uiCfg,(await cr.json()).viewer||{});
        const skin=await opts.cadSkin();
        if(!skin||!box.isConnected)return;
        initViewer(job,skin,uiCfg);
        document.getElementById('v-load-'+job)?.remove();
        // the badge counted the CAD skin's faces as if they were the build's: under a build with no mesh it names the part
        const cnt=document.getElementById('v-count-'+job);if(cnt)cnt.textContent='Your part (CAD)';
        const st2=document.getElementById('v-status-'+job);
        if(st2){st2.textContent=`${opts.noMesh} This is your part.`;st2.title=st2.textContent;}
      }catch(e){console.warn('the part is not drawn under a build still building:',e&&e.message);}
      return;}
    try{
      await loadVtk();
      // policy values come from the backend (single source of truth in settings, served by
      // api/v1/client_config.py); VIEWER_FALLBACK is only the degraded-mode default
      const uiCfg={...VIEWER_FALLBACK};
      const cr=await fetch('/api/v1/client-config',{headers:headers()}).catch(()=>null);
      if(cr&&cr.ok)Object.assign(uiCfg,(await cr.json()).viewer||{});
      // a build of the workspace reads its own surface through api/workspace.js (opts.loadSurface: buildSurface)
      const surf=opts.loadSurface?await opts.loadSurface():await getSurface(job);
      if(!surf)throw new Error('surface 404');
      // another result took this one's place while it loaded (a build picked from the list): nothing left to draw into
      if(!box.isConnected)return;
      _wsOpts[job]={sid:opts.sid||null,build:opts.build==null?null:opts.build};
      initViewer(job,surf,uiCfg);
      fillResult(surf);
      document.getElementById('v-load-'+job)?.remove();
    }catch(e){
      // SAY WHY. A copy of the delivered-mesh figures block used to sit here, pasted into the
      // failure path where its `surf` is not in scope; it threw a ReferenceError before this
      // line could run, so a viewer that failed showed a stuck panel and no reason at all -
      // and the owner-scoped 404 hint below had never once reached a user. The figures belong
      // to the SUCCESS path and are rendered by initViewer, which is where the copy that works
      // has always been.
      if(!box.isConnected)return;
      const l=document.getElementById('v-load-'+job);
      if(l)l.innerHTML='<div>The 3D view could not load</div>';
      // PLAIN WORDS, never a status code; and with no view there is nothing to mark or pick on
      const vst=document.getElementById('v-status-'+job);
      if(vst)vst.textContent=String(e.message).includes('404')
        ? 'The 3D view could not load. This run may belong to another account.'
        : 'The 3D view could not load. The downloads have the full mesh.';}};
  const io=new IntersectionObserver(es=>{
    if(es.some(x=>x.isIntersecting)){io.disconnect();start();}},{threshold:0.05});
  io.observe(box);
}

function initViewer(job,surf,uiCfg){
  const host=document.getElementById('v-canvas-'+job);
  // the scene: a vertical gradient, near-black at the top to warm charcoal at the foot (--viewer-canvas-top / --viewer-canvas)
  // (re-read when Settings changes the theme or the viewport: the snapshot paints them under the part, a selection dims toward them)
  let sceneBg=themeRgb('--viewer-canvas',[0.220,0.200,0.180]),sceneTop=themeRgb('--viewer-canvas-top',[0.078,0.075,0.067]);
  // THE SHARED BOOT. Two things change here for the delivered mesh, both deliberate:
  //  - THE LIGHTS. This viewer rode vtk's default headlight while the geometry stage used a
  //    three-camera-light rig, so the same part was lit two ways depending on which panel it was
  //    in. It now gets the rig: a key from the upper left, a fill from the right, a faint rim.
  //  - THE RESIZE POLICY. This viewer never re-framed on a size change, and the workbench grid
  //    gives the panel its real size a tick AFTER the first fit - so the opening framing was the
  //    one computed against a placeholder box. It now re-frames until the user takes the camera
  //    (canvas.fit, assigned once the camera envelope is live), and never after.
  const canvas=mountCanvas(host,{background:sceneBg,background2:sceneTop,ignore:ON_CANVAS_UI});
  const {ren,rw,apiRW}=canvas;
  const overlay=makeOverlay(canvas);
  // SETTINGS CHANGED (Dark / Light, Charcoal / Neutral): the page's gradient follows by itself; the scene re-reads it
  let themeReads=0;
  onTheme(host,()=>{
    sceneBg=themeRgb('--viewer-canvas',sceneBg);sceneTop=themeRgb('--viewer-canvas-top',sceneTop);
    canvas.sceneBg=sceneBg;themeReads++;rw.render();});

  /* one IMMUTABLE actor per patch - real polygon cells */
  const entries=[];let totalFaces=0;
  const _PATCH_COLS=patchColours();
  // one patch as an actor in the part's look (also the old mesh a change replaced, for Before / After)
  function patchActor(p,i){
    let pts,polys,nCells;
    if(p.polys_b64){pts=b64f32(p.points_b64);polys=b64u32(p.polys_b64);
      // Count the polygons ACTUALLY in this connectivity array. face_count is the
      // patch's face count in the MESH, which a decimated preview surface does not
      // ship one-for-one; trusting it walks the offsets table off the end of polys.
      nCells=0;for(let q=0;q<polys.length;q+=polys[q]+1)nCells++;}
    else{pts=b64f32(p.positions_b64);nCells=pts.length/9;    // STL fallback: tri soup
      polys=new Uint32Array(nCells*4);
      for(let t=0;t<nCells;t++){polys[t*4]=3;polys[t*4+1]=t*3;polys[t*4+2]=t*3+1;polys[t*4+3]=t*3+2;}}
    const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts,3);
    pd.getPolys().setData(polys);
    const mapper=vtk.Rendering.Core.vtkMapper.newInstance();
    mapper.setInputData(pd);
    const actor=vtk.Rendering.Core.vtkActor.newInstance();
    actor.setMapper(mapper);
    const base=_PATCH_COLS[colourSlot(p.name,i)%_PATCH_COLS.length];
    const pr=actor.getProperty();
    pr.setColor(base[0],base[1],base[2]);
    pr.setEdgeVisibility(true);pr.setEdgeColor(_EDGE[0],_EDGE[1],_EDGE[2]);pr.setLineWidth(1);
    pr.setAmbient(_AMB);pr.setDiffuse(_DIF);
    pr.setSpecular(_SPEC);pr.setSpecularPower(28);pr.setSpecularColor(1,1,1);
    // DOUBLE-SIDED. An OpenFOAM boundary face points out of the FLUID, so a car's wall faces point
    // into the car; with back faces culled the near side vanished and the viewer drew the inside of
    // the body (a car read as an open tray). The depth test does the hiding instead.
    if(pr.setBackfaceCulling)pr.setBackfaceCulling(false);
    return {actor,pd,pts,polys,nCells};}
  /* ONE COLOUR PER PART, as a pre-processor colours a property: every CAD face of a part (Face_j on one part,
     Part_k_Face_j on an assembly) takes its part's colour, so a part reads as one body, not a quilt of faces.
     A patch that is not a CAD face (a CFD inlet, wall, outlet) keeps a colour of its own. */
  const _slotOf=new Map();
  function colourSlot(name,i){
    const n=String(name||''),k=n.lastIndexOf('_Face_'),key=k>=0?n.slice(0,k):(/^Face_\d+$/.test(n)?'':'#'+n);
    if(!_slotOf.has(key))_slotOf.set(key,_slotOf.size);
    return _slotOf.get(key);}
  // a CFD wall is the body: it takes the body colour (copper) whatever order the patches come in, as the chat's
  // pictures do (render/user_look.py)
  {const w=(surf.patches||[]).find(p=>/^wall/i.test(String(p.name||'')));if(w)colourSlot(w.name,0);}
  (surf.patches||[]).forEach((p,i)=>{
    const {actor,pd,pts,polys,nCells}=patchActor(p,i);
    ren.addActor(actor);
    const b=pd.getBounds();
    entries.push({actor,pd,patch:p.name,polys,pts,nCells,offsets:null,
      diag:Math.hypot(b[1]-b[0],b[3]-b[2],b[5]-b[4])});
    totalFaces+=nCells;});

  let edgeCol=_EDGE;             // what paint() draws edges with; the heatmap darkens it
  // A DELIVERED THERMAL MODEL: its parts table shows one part alone through the parts panel
  // (partsApi), and a ready-made slice replaces the surfaces while it is on (sliceOn)
  const thermal=surf.thermal||null;
  let partsApi=null,sliceOn=null;
  // the parts panel's own repaint: the heatmap hands edges back through the panel, so a selected
  // part keeps its selection edge - and a listener on it, so the problem areas follow what is shown
  let repaintParts=null,onPartsPainted=null,partsShowOnly=null;
  // SECTION THROUGH A SOLID (section_volume.js): while it draws whole elements the surface actors step aside (volCut);
  // the parts panel says which parts are shown (patchShown), the heatmap how an element is coloured (heatTet), and
  // either repaints the cut when it changes (sectionRepaint)
  let volCut=false,patchShown=null,sectionRepaint=null,heatTet=null;
  const cam=canvas.cam;
  // CAD is z-up, and the geometry check already draws parts that way: start from a front-quarter
  // view looking slightly down with +z up. vtk's default camera is +y-up, which laid cars and
  // aircraft on their side in the mesh viewer. A part modelled another way up opens the way the
  // user last set it in this conversation (the "Up" control on the canvas).
  const VIEW_DIR=[1,-1,0.7];
  const upSel=document.getElementById('v-up-'+job);
  cam.setFocalPoint(0,0,0);cam.setPosition(...VIEW_DIR);cam.setViewUp(0,0,1);
  // with no choice stored for this conversation, the way up the check proposed (surf.up_axis)
  const upAt=upStore(job);
  if(upSel&&!savedUp(upAt.scope,upAt.id)&&isUpAxis(surf.up_axis))upSel.value=surf.up_axis;
  orient(cam,(upSel&&upSel.value)||'+z',VIEW_DIR);
  // one render for the opening view (below, once it is framed): a big model drawn twice in a row
  // held the page past a headless browser's patience
  ren.resetCamera();
  const _bs=ren.computeVisiblePropBounds();
  /* FRAMED ON THE PART. A CFD case's ground is a flat patch many body lengths across: a fit on
     everything shown opened on the ground with the body a speck (dev-areen 2026-10-30, an Ahmed
     body). The view frames the part - every shown patch but a flat one far bigger than the rest -
     and the ground stays drawn around it; "Fit all" takes in everything shown. Read from the
     patches' own shapes, never their names. */
  function partBounds(){
    if(surf.fea||surf.thermal)return null;
    const vis=entries.filter(e=>e.actor.getVisibility());
    const ext=e=>{const b=e.pd.getBounds();return [b[1]-b[0],b[3]-b[2],b[5]-b[4]];};
    const union=list=>{const b=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
      list.forEach(e=>{const a=e.pd.getBounds();for(let k=0;k<6;k+=2){b[k]=Math.min(b[k],a[k]);b[k+1]=Math.max(b[k+1],a[k+1]);}});
      return b;};
    const span=b=>Math.hypot(b[1]-b[0],b[3]-b[2],b[5]-b[4]);
    const flatBig=vis.filter(e=>{const x=ext(e).sort((a,c)=>a-c);
      if(!(x[2]>0)||x[0]>1e-3*x[2])return false;
      const rest=vis.filter(o=>o!==e);
      return rest.length>0&&Math.hypot(...x)>=3*span(union(rest));});
    const keep=vis.filter(e=>!flatBig.includes(e));
    /* AIR-tmp6: A FLOW AROUND A BODY opens on the body. Its walls are framed when the other shown patches (an inlet,
       an outlet, the sides of the box) reach three times past them; "Fit all" still takes in the box. Read from the
       patches' declared types, never their names. */
    const typeOf={};(surf.patches||[]).forEach(p=>{typeOf[p.name]=String(p.type||'').toLowerCase();});
    const walls=keep.filter(e=>typeOf[e.patch]==='wall');
    const around=vis.filter(e=>typeOf[e.patch]&&typeOf[e.patch]!=='wall');
    if(walls.length&&around.length&&span(union(vis))>=3*span(union(walls)))return union(walls);
    return flatBig.length&&keep.length?union(keep):null;}
  const fitAllBtn=document.getElementById('v-fitall-'+job);
  // the distance the last fit stood at (the zoom-out stop never holds the camera inside it), and
  // the clamp's own re-entry guard - both read by frameCam, so both live above its first call
  let _fitDist=1,_clamping=false;
  // frame the part (or everything shown when there is no ground to set aside); the clipping range
  // still takes in all that is shown, so the ground is drawn to its edge. The whole box is put on
  // screen with a margin for the canvas's real shape (scene/fit.js): resetCamera fitted the part's
  // sphere to the view's height, so a long pipe or a tall canvas ran off the sides (live walk 3 Dec).
  // The clamp is held off while the camera is set: a half-set camera is clamped against itself.
  // THE GAP THE USER SEES (refit, 16 Dec): the canvas runs under the glass chat and result panels, so a fit frames the
  // part in the gap between them, in any pane shape - never under a panel. [left, right] insets in CSS pixels; [0, 0]
  // when nothing lies over the canvas (an embedding page, panels beside the canvas, both folded away)
  const vbox=document.getElementById('viewer-'+job);
  function seenInset(){const c=host.getBoundingClientRect();if(!(c.width>0&&c.height>0))return [0,0];
    const over=el=>{if(!el||el.hidden)return null;const b=el.getBoundingClientRect();
      return b.width>0&&b.height>0&&b.bottom>c.top+1&&b.top<c.bottom-1&&getComputedStyle(el).visibility!=='hidden'?b:null;};
    const chat=over(document.getElementById('stage')),bar=over(vbox&&vbox.querySelector(':scope>.v-bar'));
    let l=c.left,r=c.right;
    if(chat&&chat.left<=c.left+1&&chat.right>l)l=Math.min(chat.right,c.right);
    if(bar&&bar.right>=c.right-24&&bar.left<r)r=Math.max(bar.left,c.left);
    return r-l<0.25*c.width?[0,0]:[l-c.left,c.right-r];}
  // the drawing-surface size of that gap (the canvas's own size is apiRW.getSize())
  const seenSize=()=>{const s=apiRW.getSize(),W=host.clientWidth||1,[il,ir]=seenInset();
    return [Math.round(s[0]*(W-il-ir)/W),s[1]];};
  function frameCam(all){
    // a fit frames in the middle of the gap (a jump may have moved the centre aside): the view's centre is shifted
    // by the panels' difference, in vtk's window units (2 across the canvas)
    const [il,ir]=seenInset(),W=host.clientWidth||1;
    cam.setWindowCenter((ir-il)/W,0);
    const pb=all?null:partBounds();
    if(fitAllBtn)fitAllBtn.hidden=!(all||pb);
    const was=_clamping;_clamping=true;
    try{const b=pb||ren.computeVisiblePropBounds();
      const d=validBounds(b)?fitBounds(cam,b,canvas.aspect()*(W-il-ir)/W):0;
      if(!d)ren.resetCamera();
      const f=cam.getFocalPoint(),q=cam.getPosition();
      _fitDist=Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2])||1;}
    finally{_clamping=was;}
    ren.resetCameraClippingRange();}
  frameCam();rw.render();
  const diag=Math.max(Math.hypot(_bs[1]-_bs[0],_bs[3]-_bs[2],_bs[5]-_bs[4]),1e-9);
  // The viewer renders the BOUNDARY surface, so `totalFaces` is boundary faces - not
  // cells. Say the real cell count when the backend knows it, and name what we counted
  // when it does not. (This badge used to call 8,260 boundary faces "8,260 cells".)
  // The count in the route's own word for one, as the run box says it (narration.count_noun): a shell mesh's
  // "shell elements", an FEA mesh's "elements", a flow mesh's "cells" (live walk 3 Dec: "685 cells" on a shell)
  document.getElementById('v-count-'+job).textContent=countLabel(surf,totalFaces);

  function fit(){frameCam();clampCam();ren.resetCameraClippingRange();rw.render();}
  document.getElementById('v-fitbtn-'+job).onclick=fit;
  // the zoom-out stop learns the distance everything needs, as the parts panel's refit does
  if(fitAllBtn)fitAllBtn.onclick=()=>{_clamping=true;
    try{frameCam(true);const f=cam.getFocalPoint(),q=cam.getPosition();
      _refitDist=Math.max(_refitDist,Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2])||0);}
    finally{_clamping=false;}
    clampCam();ren.resetCameraClippingRange();rw.render();};
  // WHICH WAY IS UP: turn the camera to the chosen axis, re-frame, and remember the choice
  function setUp(axis){
    orient(cam,axis,VIEW_DIR);frameCam();clampCam();ren.resetCameraClippingRange();rw.render();
    if(upSel&&upSel.value!==axis)upSel.value=axis;
    saveUp(upAt.scope,upAt.id,axis);}
  if(upSel)upSel.onchange=()=>setUp(upSel.value);
  // a press or a scroll on the toolbar, an overlay or the picked chip is not an orbit or a zoom
  host.querySelectorAll('.vt,.v-ov,.v-picked').forEach(shield);

 /* camera envelope: adaptive zoom caps computed from the real cells
     Full fidelity always - edges always on, full resolution. Instead of
     degrading quality in useless regimes, the camera cannot enter them:
     zoom-out stops where a TYPICAL cell (area-weighted median, shipped in
     cell_stats) hits ~2.5px so the grid never dissolves; zoom-in stops when
     ~8 of the FINEST cells fill the view (nothing more to resolve); the
     orbit target cannot leave the model box. STL fallback (no real cells)
     uses bbox-derived caps instead. */
  const stats=surf.cell_stats||null;
  const GRID_PX=uiCfg.grid_px, FINE_FILL=uiCfg.fine_fill,
        FRAME_FRAC=uiCfg.frame_frac, MAX_FLAGS=uiCfg.max_flags;
  const setRenderScale=canvas.setRenderScale;
  function capRange(){
    const t=Math.tan(cam.getViewAngle()*Math.PI/360);
    if(stats&&stats.typ>0&&stats.p10>0){
      // zoom-out: the farther of (a) grid clearly visible - typical cell at
      // GRID_PX - and (b) framing ~the whole model (85% of the fit distance),
      // so huge refined meshes can still be seen "as a whole"
      const dGrid=stats.typ*(apiRW.getSize()[1]/(2*t))/GRID_PX;
      // The stop is never inside the fit itself: at 85% of it the opening view (which clamps once)
      // came up zoomed in past the part's edges.
      const dMax=Math.max(dGrid,_fitDist*FRAME_FRAC,_fitDist*FIT_ROOM,_refitDist,_selDist);
      const dMin=Math.min(FINE_FILL*stats.p10/(2*t),dMax*0.05);
      return [dMin,dMax];}
    return [diag*0.02,Math.max(_fitDist*FIT_ROOM,_refitDist,_selDist)];}
  // set by refit(): the distance the CURRENT visible set needs. The zoom-out cap
  // must not hold the camera closer than this, or re-showing a large enclosing
  // boundary leaves the viewer stuck inside it.
  let _refitDist=0;
  // RESULT-6: the distance the elements a row or a bar chose need to be framed clear of the card and of every edge -
  // while they are chosen the zoom-out stop is never closer (elements all round a part on a narrow canvas need the
  // camera farther than the usual stop); back to 0 once the view has come back
  let _selDist=0,_selTok=0;
  // how far past the fit a user may still zoom out
  const FIT_ROOM=1.25;
  function clampCam(){
    if(_clamping)return;_clamping=true;
    try{
      // pan clamp: the orbit target stays inside the model box (+10%)
      const fp=cam.getFocalPoint(),cp=cam.getPosition(),m=0.1*diag;
      const cl=[Math.min(Math.max(fp[0],_bs[0]-m),_bs[1]+m),
                Math.min(Math.max(fp[1],_bs[2]-m),_bs[3]+m),
                Math.min(Math.max(fp[2],_bs[4]-m),_bs[5]+m)];
      const dx=cl[0]-fp[0],dy=cl[1]-fp[1],dz=cl[2]-fp[2];
      if(dx||dy||dz){cam.setFocalPoint(cl[0],cl[1],cl[2]);
        cam.setPosition(cp[0]+dx,cp[1]+dy,cp[2]+dz);}
      // zoom clamp
      const f=cam.getFocalPoint(),q=cam.getPosition();
      const vx=q[0]-f[0],vy=q[1]-f[1],vz=q[2]-f[2];
      const d=Math.hypot(vx,vy,vz)||1e-12;
      const r=capRange();
      const k=d<r[0]?r[0]/d:(d>r[1]?r[1]/d:1);
      if(k!==1)cam.setPosition(f[0]+vx*k,f[1]+vy*k,f[2]+vz*k);
      // a camera the clamp moved keeps the part between its near and far planes: a mesh of a few
      // large cells (its zoom-in stop is past the fit distance) otherwise opened with nothing drawn
      if(k!==1||dx||dy||dz)ren.resetCameraClippingRange();
    }finally{_clamping=false;}}

 /* region markers: one click = one concern
     Cell painting was scrapped: on a 235k-cell mesh a drag selects hundreds
     of cells only to be collapsed into {centroid, span} for the reviewer
     anyway. A marker IS that payload - it scales to any cell count. */
  const hintEl=document.getElementById('v-hint-'+job);
  const units=surf.mesh_units||'m';
  // picking faces for the chat (viewer/mesh_pick.js): bound once the scene helpers exist; no pointing mode of its own
  let chg=null,downXY=null;
  const pointing=()=>false;
  // THE TOOLBAR'S STATE, declared before the frame loop below reads it: the toolbar itself, the
  // two-point measurement, the axes in the corner, and the colour bar a snapshot can carry
  let tb=null,measuring=false,measureLabel=null,axesOn=true,barSpec=null,onMetric=null,heatApi=null;
  const measurePts=[],measureActors=[];
  const axesEl=host.querySelector('.v-axes'),mlineEl=host.querySelector('.v-mline');

/* /
     BOUNDARY SELECTION - operate on the patch actors that already exist.
     Each named patch is one immutable actor (built above), so selecting,
     hiding and isolating are property changes on those actors: no geometry is
     rebuilt, and the mesh the user is judging is never swapped for a picture.
     Orange is reserved for the SELECTED boundary, per the token contract.
/ */
/* /
     MESH PARTS - every selectable entity the LOADED CASE declares.

     The list is discovered from the mesh payload: boundary patches, mesh
     regions, cellZones, faceZones and layer groups all arrive as `parts`, each
     with its own OpenFOAM name, type and statistics. Nothing here knows that
     this sample happens to contain "aircraft" and "farfield" - those appear
     because the case has them, and a case with different parts lists those.

     Parts that carry surface geometry are bound to the immutable patch actors
     built above, so highlight / hide / isolate / opacity are property changes
     on real actors. Parts the payload describes but does not ship geometry for
     (regions, cell shape groups, slice planes) are listed and inspectable, and
     say so rather than pretending to be renderable.
/ */
  // THE SURFACE STYLE (Parts > Show) and the way a click on the part picks it: both are the parts
  // panel's, set from the toolbar
  let surfaceMode='edges',selectPart=null;
  (function meshParts(){
    const rowsEl=document.getElementById('v-bnd-chips-'+job);
    if(!rowsEl)return;
    const bRest=document.getElementById('v-bnd-restore-'+job),
          cntEl=document.getElementById('v-bnd-count-'+job),
          qEl=document.getElementById('v-parts-q-'+job),
          chip=document.getElementById('v-picked-'+job);

    const actorOf={};entries.forEach(en=>{actorOf[en.patch]=en;});

    // DISCOVERY. The payload DECLARES its parts - identity, label, kind, whether
    // geometry was shipped for it, and how it should open. The viewer renders what
    // is declared and decides nothing about which entities exist. A payload without
    // a parts list still lists the geometry it shipped, so an older mesh degrades
    // to its patches rather than to nothing.
    const declared=Array.isArray(surf.parts)&&surf.parts.length;
    let parts=(declared?surf.parts:(surf.patches||[]).map(p=>({
        id:'boundary:'+p.name,label:p.name,kind:'boundary',selectable:true,
        renderable:true,default_visibility:'visible',
        metadata:{name:p.name,role:p.type||'',faces:p.face_count}})))
      .map(p=>{
        const md=p.metadata||{};
        // the mesh ENTITY this part maps back to - carried by the backend, because
        // a label is for reading and an entity name is for looking up an actor
        const entity=md.name||p.label;
        return {id:p.id,label:p.label,kind:p.kind,meta:md,entity:entity,
                role:md.role||'',
                // declared renderable AND actually present in this payload
                renderable:p.renderable!==false&&!!actorOf[entity],
                hiddenByDefault:p.default_visibility==='hidden'};});

    const KIND=thermal
      // a thermal model's regions are the file's parts, its boundary the sides of the air box
      ?{boundary:'Sides of the air box',region:'Parts',cellGroup:'Cell types',inspection:'Slices'}
      :{boundary:'Patches',region:'Regions',cellGroup:'Cell types',
        inspection:'Inspection structures'};
    // a thermal model's slices are drawn from the thermal panel, so they are not listed twice
    if(thermal)parts=parts.filter(p=>p.kind!=='inspection');
    const kindLabel=k=>KIND[k]||String(k).replace(/([A-Z])/g,' $1')
                                         .replace(/^./,c=>c.toUpperCase());

    // A part the backend opens HIDDEN is one that encloses everything else: shown
    // solid it is a wall of colour with the body trapped inside. It opens hidden AND
    // translucent, so one click brings it back as a shell you can see through. The
    // BACKEND decides which parts those are - from the case's own declared roles.
    const dflt=p=>({hidden:!!(p.renderable&&p.hiddenByDefault),
                    opacity:p.hiddenByDefault?0.18:1});
    const st={};parts.forEach(p=>{
      const en=actorOf[p.entity],d=dflt(p);
      st[p.id]={hidden:d.hidden,opacity:d.opacity,entity:p.entity,
                // the colour SET on the part: getColor() is the lit mix with the white shine,
                // and painting that back lightened every part a step
                base:en?en.actor.getProperty().getDiffuseColor().slice():null};});
    let sel=null,isolated=false;

    // Re-frame on what is VISIBLE. Without this, hiding the enclosing outer
    // boundary leaves the body a speck inside a fit computed for the whole box.
    // The zoom clamp runs on every camera change, so it would drag resetCamera()
    // back to the PREVIOUS framing before the new distance is even known. Re-frame
    // with the clamp suspended, publish the distance the visible set needs, then
    // clamp once against the widened envelope.
    function refit(){try{
        _clamping=true;
        frameCam();
        const f=cam.getFocalPoint(),q=cam.getPosition();
        _refitDist=Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2])||0;
        _clamping=false;
        clampCam();
        rw.render();
      }catch(e){_clamping=false;}}

    function paint(){
      const selPart=sel?parts.find(x=>x.id===sel):null;
      entries.forEach(en=>{
        const p=parts.find(x=>x.renderable&&x.entity===en.patch);
        const s=p?st[p.id]:null;if(!s)return;
        const pr=en.actor.getProperty(),isSel=!!(selPart&&selPart.entity===en.patch);
        en.actor.setVisibility(!sliceOn&&!volCut&&!s.hidden&&(!isolated||isSel));
        pr.setOpacity(s.opacity);
        // Solid, Solid + edges, or Wire (Parts > Show > Surface)
        pr.setEdgeVisibility(surfaceMode!=='solid');
        if(surfaceMode==='wire')pr.setRepresentationToWireframe();else pr.setRepresentationToSurface();
        if(isSel){pr.setColor(_SEL[0],_SEL[1],_SEL[2]);
                  pr.setEdgeColor(_SEL_EDGE[0],_SEL_EDGE[1],_SEL_EDGE[2]);pr.setAmbient(0.40);}
        else{pr.setColor(s.base[0],s.base[1],s.base[2]);
             pr.setEdgeColor(edgeCol[0],edgeCol[1],edgeCol[2]);pr.setAmbient(_AMB);}
      });
      if(sectionRepaint)sectionRepaint();
      rw.render();
      rowsEl.querySelectorAll('.vo-row').forEach(r=>{
        const s=st[r.dataset.p],off=!!(s&&s.hidden);
        r.classList.toggle('sel',r.dataset.p===sel);
        r.classList.toggle('off',off);
        const eye=r.querySelector('.vo-eye');
        if(eye){eye.setAttribute('aria-pressed',String(!off));eye.innerHTML=off?ICONS.eyeOff:ICONS.eyeOn;
          eye.setAttribute('aria-label',(off?'Show ':'Hide ')+r.dataset.label);}
      });
      showChip(selPart);
      if(onPartsPainted)onPartsPainted();
    }
    repaintParts=paint;
    // a package's region (viewerApi.showPatches): the eyes of every other part go off, as if pressed; null: all on
    partsShowOnly=names=>{let any=false;
      parts.forEach(p=>{const s=p.renderable?st[p.id]:null;if(!s)return;any=true;s.hidden=!!(names&&!names.has(p.entity));});
      if(any)paint();return any;};
    // a part hidden (or left out of an isolated view) keeps its faces out of the section too
    patchShown=name=>{const p=parts.find(x=>x.renderable&&x.entity===name),s=p?st[p.id]:null;if(!s)return true;
      const selPart=sel?parts.find(x=>x.id===sel):null;
      return !s.hidden&&(!isolated||!!(selPart&&selPart.entity===name));};

    // THE PICKED PART is a small chip along the bottom: what it is, its size, and the two things
    // to do with it. Everything else the case says about it is in the chip's tooltip.
    function showChip(p){
      if(!chip)return;
      chip.hidden=!p;
      if(!p)return;
      const md=p.meta||{},n=md.faces||md.cells;
      const size=n?`${Number(n).toLocaleString()} ${md.faces?'face':'cell'}${Number(n)!==1?'s':''}`:'';
      chip.querySelector('.vp-n').textContent=p.label;
      chip.querySelector('.vp-t').textContent=p.renderable
        ?[size,p.role&&p.role!==p.label?p.role:''].filter(Boolean).join(' · ')
        :'Listed by the case, with no surface to show';
      chip.title=Object.entries(md).filter(([k,v])=>k!=='name'&&v!==null&&v!==undefined&&v!=='')
        .map(([k,v])=>`${k.replace(/_/g,' ')}: ${Array.isArray(v)?v.join(', '):(typeof v==='number'?v.toLocaleString():v)}`).join('\n');
      const iso=chip.querySelector('[data-a=iso]'),hide=chip.querySelector('[data-a=hide]');
      iso.hidden=hide.hidden=!p.renderable;
      iso.setAttribute('aria-pressed',String(isolated));
      iso.textContent=isolated?'Show everything':'Show only this';
      hide.textContent=st[p.id].hidden?'Show':'Hide';
    }
    if(chip)chip.addEventListener('click',e=>{
      const b=e.target.closest('[data-a]');if(!b)return;
      const a=b.dataset.a,was=isolated;
      if(a==='clear'){sel=null;isolated=false;paint();if(was)refit();return;}
      if(!sel)return;
      if(a==='hide'){const s=st[sel];s.hidden=!s.hidden;if(s.hidden&&isolated)isolated=false;paint();refit();}
      if(a==='iso'){isolated=!isolated;if(isolated)st[sel].hidden=false;paint();refit();}});

    // THE LIST, in the Parts overlay: grouped by kind in discovery order when the case has more
    // than one kind; each row picks its part, and its eye shows or hides it
    const seen=[];parts.forEach(p=>{if(!seen.includes(p.kind))seen.push(p.kind);});
    cntEl.textContent=(seen.length===1?kindLabel(seen[0]):'Parts')+' · '+parts.length;
    seen.forEach(k=>{
      if(seen.length>1){const g=document.createElement('div');g.className='vo-gl';g.textContent=kindLabel(k);rowsEl.appendChild(g);}
      parts.filter(p=>p.kind===k).forEach(p=>{
        const r=document.createElement('div');
        r.className='vo-row'+(p.renderable?'':' meta');r.dataset.p=p.id;
        r.dataset.label=p.label;r.dataset.q=String(p.label).toLowerCase();
        const md=p.meta||{},n=md.faces||md.cells,base=st[p.id].base;
        r.innerHTML=`<button type="button" class="vo-pick" title="${esc(p.label)}">`
          +`<span class="sw"${base?` style="background:${cssRgb(base)}"`:''}></span>`
          +`<span class="n">${esc(p.label)}</span>`
          +`<span class="c">${n?`${Number(n).toLocaleString()} ${md.faces?'face':'cell'}${Number(n)!==1?'s':''}`:''}</span></button>`
          +(p.renderable?'<button type="button" class="vo-eye" aria-pressed="true"></button>':'<span class="vo-eye-none"></span>');
        r.querySelector('.vo-pick').onclick=()=>{sel=(sel===p.id)?null:p.id;
          if(!sel||!p.renderable)isolated=false;paint();};
        const eye=r.querySelector('.vo-eye');
        if(eye)eye.onclick=()=>{const s=st[p.id];s.hidden=!s.hidden;
          if(s.hidden&&isolated&&sel===p.id)isolated=false;paint();refit();};
        rowsEl.appendChild(r);});});
    // FIND A PART: the list narrows as the user types; a group with nothing left loses its title
    const none=document.createElement('p');none.className='vo-empty';none.hidden=true;rowsEl.appendChild(none);
    qEl.addEventListener('input',()=>{
      const q=qEl.value.trim().toLowerCase();let shown=0,group=null,inGroup=0;
      const closeGroup=()=>{if(group)group.hidden=!inGroup;};
      [...rowsEl.children].forEach(el=>{
        if(el.classList.contains('vo-gl')){closeGroup();group=el;inGroup=0;return;}
        if(!el.classList.contains('vo-row'))return;
        el.hidden=!!q&&!el.dataset.q.includes(q);
        if(!el.hidden){shown++;inGroup++;}});
      closeGroup();
      none.hidden=shown>0;none.textContent=`No part is called "${qEl.value.trim()}".`;});

    // THE THERMAL TABLE shows a part alone (or the whole model again) through the same state
    partsApi={isolate:(entity)=>{
      const p=entity?parts.find(x=>x.renderable&&x.entity===entity):null;
      if(p){sel=p.id;isolated=true;st[p.id].hidden=false;}else{sel=null;isolated=false;}
      paint();refit();},
      repaint:()=>{paint();refit();}};
    // a click on the part picks it, as a row in the list does
    selectPart=(entity)=>{const p=entity?parts.find(x=>x.renderable&&x.entity===entity):null;
      if(p&&sel===p.id)return;
      sel=p?p.id:null;if(!sel)isolated=false;paint();};
    // SHOW ALL: every part back on screen, nothing isolated
    bRest.onclick=()=>{isolated=false;parts.forEach(p=>{st[p.id].hidden=false;});paint();refit();};
    paint();refit();          // open framed on what the defaults actually show
  })();

  const selector=apiRW.getSelector();
  selector.setCaptureZValues(false);
  selector.setFieldAssociation(1);   // FieldAssociations.FIELD_ASSOCIATION_CELLS

  function cellOffsets(en){          // cell id → offset into the [n, ids...] array
    if(!en.offsets){const off=new Uint32Array(en.nCells);let q=0;
      for(let c=0;c<en.nCells;c++){off[c]=q;q+=en.polys[q]+1;}en.offsets=off;}
    return en.offsets;}
  function cellCenter(en,cid){const o=cellOffsets(en)[cid],n=en.polys[o];
    let x=0,y=0,z=0;for(let j=1;j<=n;j++){const q=en.polys[o+j]*3;
      x+=en.pts[q];y+=en.pts[q+1];z+=en.pts[q+2];}
    return [x/n,y/n,z/n];}
  function spherePd(cx,cy,cz,r){     // UV sphere as plain polydata (no source dep)
    const la=12,lo=16,pts=[],polys=[];
    for(let i=0;i<=la;i++){const th=Math.PI*i/la;
      for(let j=0;j<=lo;j++){const ph=2*Math.PI*j/lo;
        pts.push(cx+r*Math.sin(th)*Math.cos(ph),cy+r*Math.cos(th),
                 cz+r*Math.sin(th)*Math.sin(ph));}}
    const W=lo+1;
    for(let i=0;i<la;i++)for(let j=0;j<lo;j++){
      const a=i*W+j;polys.push(4,a,a+1,a+W+1,a+W);}
    const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(Float32Array.from(pts),3);
    pd.getPolys().setData(Uint32Array.from(polys));
    return pd;}



  function pickCell(e,cb){
    const rect=host.getBoundingClientRect(),size=apiRW.getSize();
    const x=Math.round((e.clientX-rect.left)*(size[0]/rect.width));
    const y=Math.round((rect.height-(e.clientY-rect.top))*(size[1]/rect.height));
    selector.getSourceDataAsync(ren,x,y,x,y).then(src=>{
      if(!src)return;
      const sels=src.generateSelection(x,y,x,y);
      if(!sels||!sels.length)return;
      const pr=sels[0].getProperties();
      const en=entries.find(t=>t.actor===pr.prop);if(!en)return;
      const ids=(pr.selectionList&&pr.selectionList.length)?pr.selectionList
               :(pr.attributeID!=null&&pr.attributeID>=0?[pr.attributeID]:[]);
      const cid=Number(ids[0]);
      if(cid>=0&&cid<en.nCells)cb(en,cid);}).catch(()=>{});}

  function newell(en,cid){              // twice the polygon's area vector, in its own vertex order
    const o=cellOffsets(en)[cid],n=en.polys[o],P=en.pts;let nx=0,ny=0,nz=0;
    for(let j=1;j<=n;j++){const a=en.polys[o+j]*3,b=en.polys[o+(j%n)+1]*3;
      nx+=(P[a+1]-P[b+1])*(P[a+2]+P[b+2]);ny+=(P[a+2]-P[b+2])*(P[a]+P[b]);
      nz+=(P[a]-P[b])*(P[a+1]+P[b+1]);}
    return [nx,ny,nz];}
  // WHICH WAY IS OUT of a part. OpenFOAM turns a boundary face out of the fluid - into a car body -
  // and an STL points wherever it was drawn, so each part's sense is read off the part itself: for a
  // closed body the faces' reach from its centre is all one sign. A flat or open part (an inlet
  // disc) reads near zero and keeps its own order.
  function outSign(en){
    if(en.outSign===undefined){const b=en.pd.getBounds(),c=[(b[0]+b[1])/2,(b[2]+b[3])/2,(b[4]+b[5])/2];
      let s=0,a=0;const step=Math.max(1,Math.floor(en.nCells/4000));
      for(let k=0;k<en.nCells;k+=step){const p=cellCenter(en,k),v=newell(en,k);
        const d=(p[0]-c[0])*v[0]+(p[1]-c[1])*v[1]+(p[2]-c[2])*v[2];s+=d;a+=Math.abs(d);}
      en.outSign=a>0&&s/a<-0.3?-1:1;en.outFirm=a>0&&Math.abs(s/a)>=0.3;}
    return en.outSign;}
  function cellNormal(en,cid){          // unit normal of the polygon, pointing out of its part
    const v=newell(en,cid),s=outSign(en)/(Math.hypot(v[0],v[1],v[2])||1);
    return [v[0]*s,v[1]*s,v[2]*s];}
  /* The panel's one overlay loop: the axes gizmo and the two-ended measure line. */
  overlay.each((aspect,rect)=>{
    if(axesOn)drawAxes(axesEl,cam);
    // the measured line, over the part, with its distance at the middle
    if(mlineEl){const two=measureLabel&&measurePts.length===2;
      const ends=two?measurePts.map(p=>ren.worldToNormalizedDisplay(p[0],p[1],p[2],aspect)):null;
      const ok=two&&ends.every(nd=>nd[2]>0&&nd[2]<1);
      mlineEl.toggleAttribute('hidden',!ok);if(measureLabel)measureLabel.style.display=ok?'':'none';
      if(ok){const ln=mlineEl.firstElementChild,xy=nd=>[nd[0]*rect.width,(1-nd[1])*rect.height];
        const [a,b]=ends.map(xy);
        ln.setAttribute('x1',a[0]);ln.setAttribute('y1',a[1]);ln.setAttribute('x2',b[0]);ln.setAttribute('y2',b[1]);
        measureLabel.style.left=((a[0]+b[0])/2)+'px';measureLabel.style.top=((a[1]+b[1])/2)+'px';}}});

  // the press a click starts from, for the toolbar's and the heatmap's own clicks below
  host.addEventListener('pointerdown',e=>{downXY=[e.clientX,e.clientY];},true);

  /* PICKING FOR THE CHAT (addendum 2: the main chat is the only place to ask): a plain click on a face lights it and
     puts it in the chat box as a chip; the words sent with it say what to do. Nothing is drawn in the result panel. */
  chg=bindMeshPick({job,host,ren,rw,entries,pickCell,cellCenter,cellNormal,units,maxFlags:MAX_FLAGS,
    ignore:ON_CANVAS_UI,noFaces:!!surf.thermal,
    // a plain click picks a face only when no other tool has the click
    clickFree:()=>!measuring&&!activeMetric,
    hint:t=>{hintEl.textContent=t||(activeMetric?HEAT_HINT:MOUSE_HINT);}});
  document.addEventListener('keydown',e=>{
    if(e.key!=='Escape'||!host.isConnected)return;
    if(chg.escape(e))e.preventDefault();});
  // the camera this view holds, for a revised mesh to open on
  _views[job]={camera:()=>({position:cam.getPosition().slice(),focal:cam.getFocalPoint().slice(),
    up:cam.getViewUp().slice(),angle:cam.getViewAngle(),scale:cam.getParallelScale(),
    parallel:!!cam.getParallelProjection()})};

  // engage the camera envelope (the fit distance, _fitDist, is kept by every frameCam)
  setRenderScale();
  // only now is the camera envelope live (`fit` runs clampCam, which reads _fitDist): from here
  // a size change re-frames the part until the user first presses on the canvas
  canvas.fit=fit;
  // folding the chat or the result panel opens or closes the gap with no resize: re-fit until the user takes the camera
  if(window.MutationObserver){const app=document.getElementById('app');let was=seenInset().join();
    if(app){const mo=new MutationObserver(()=>{if(canvas.disposed()){mo.disconnect();return;}
        const now=seenInset().join();if(now===was)return;was=now;if(!canvas.touched)requestAnimationFrame(()=>{if(!canvas.disposed())fit();});});
      mo.observe(app,{attributes:true,attributeFilter:['class']});}}
  cam.onModified(clampCam);
  frameCam();clampCam();         // opening view = the fit, against the canvas's real drawing size
  // A REVISED MESH OPENS WHERE THE LAST ONE WAS LOOKED AT: the same camera, kept from then on
  const _was=_carried[job];delete _carried[job];
  // (set whole, the clamp held off until it is: a half-set camera is clamped against itself)
  if(_was){_clamping=true;
    try{cam.setParallelProjection(_was.parallel);cam.setFocalPoint(..._was.focal);
      cam.setPosition(..._was.position);cam.setViewUp(..._was.up);
      cam.setViewAngle(_was.angle);cam.setParallelScale(_was.scale);}finally{_clamping=false;}
    clampCam();canvas.touched=true;ren.resetCameraClippingRange();}
  rw.render();

  const statusEl=document.getElementById('v-status-'+job);
  statusEl.textContent=thermal&&surf.is_mesh
    // a thermal model says what it is in its own words: its parts, its cells, its power
    ?'your delivered thermal mesh · '+(thermal.summary||'')
    // so does an FEA mesh: its elements, its level and its named faces
    :surf.fea&&surf.is_mesh?'your delivered FEA mesh · '+(surf.fea.summary||'')
    :(surf.is_mesh?'your delivered mesh · '
                :'input surface - the mesh itself could not be rendered · ')
    +(surf.patches||[]).map(p=>`${p.name}: ${(p.face_count||p.tri_count||0).toLocaleString()} faces`).join(' · ');
  statusEl.title=statusEl.textContent;   // one line on screen; the whole of it on hover
  // A DELIVERED mesh says what it is on hover over the verdict: the line itself only repeated the
  // key numbers. A surface that is not the mesh keeps its line - that is news.
  if(surf.is_mesh){statusEl.closest('.v-row')?.classList.add('rp-quiet');
    const head=document.querySelector('#viewer-'+job+' .rp-head');
    if(head)head.title=statusEl.textContent.charAt(0).toUpperCase()+statusEl.textContent.slice(1)
      +(surf.quality&&surf.quality.engine?` · ${surf.quality.engine}`:'')+(surf.quality&&surf.quality.units?` · ${surf.quality.units}`:'');}

  /* A DELIVERED THERMAL MODEL - its parts table, its quality in words, its ready-made slices
     and its own files (viewer/thermal_results.js). A slice is the delivered mesh cut by a plane,
     region by region, as the payload ships it: shown, it stands in for the surfaces, each part in
     its own colour and the air in grey, the camera square to it. */
  const sliceActors={};
  (function thermalResults(){
    const host=document.getElementById('v-thermal-'+job);
    if(!thermal||!host)return;
    (thermal.slices||[]).forEach(s=>{
      sliceActors[s.name]=(s.pieces||[]).map(pc=>{
        const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
        pd.getPoints().setData(b64f32(pc.points_b64),3);
        pd.getPolys().setData(b64u32(pc.polys_b64));
        const mapper=vtk.Rendering.Core.vtkMapper.newInstance();mapper.setInputData(pd);
        const actor=vtk.Rendering.Core.vtkActor.newInstance();actor.setMapper(mapper);
        const c=sliceColour(thermal,pc.region);
        const pr=actor.getProperty();pr.setColor(c[0],c[1],c[2]);
        pr.setEdgeVisibility(true);pr.setEdgeColor(0.16,0.16,0.15);pr.setLineWidth(1);
        pr.setAmbient(0.55);pr.setDiffuse(0.55);
        if(pr.setBackfaceCulling)pr.setBackfaceCulling(false);
        actor.setVisibility(false);if(actor.setPickable)actor.setPickable(false);
        ren.addActor(actor);
        return {actor,region:pc.region};});});
    function showSlice(name){
      sliceOn=name&&sliceActors[name]?name:null;
      Object.entries(sliceActors).forEach(([n,list])=>list.forEach(a=>a.actor.setVisibility(n===sliceOn)));
      if(!sliceOn){
        // back to the model's own view, framed on what the parts panel shows
        orient(cam,(upSel&&upSel.value)||'+z',VIEW_DIR);
        if(partsApi)partsApi.repaint();else rw.render();
        return;}
      if(partsApi)partsApi.repaint();
      const s=(thermal.slices||[]).find(x=>x.name===sliceOn);
      // square to the cut: looking along its normal, up the model's z (or y for a level cut),
      // framed on the window the slice was made for (around a hot part), else the whole cut
      const b=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
      sliceActors[sliceOn].forEach(a=>{const ab=a.actor.getBounds();
        for(let k=0;k<6;k+=2){b[k]=Math.min(b[k],ab[k]);b[k+1]=Math.max(b[k+1],ab[k+1]);}});
      const clip=Array.isArray(s.clip_box)&&s.clip_box.length===6?s.clip_box:null;
      if(clip)for(let k=0;k<6;k+=2){
        const lo=Math.max(b[k],clip[k]),hi=Math.min(b[k+1],clip[k+1]);
        if(hi>lo){b[k]=lo;b[k+1]=hi;}}
      const c=[(b[0]+b[1])/2,(b[2]+b[3])/2,(b[4]+b[5])/2],n=s.normal||[0,0,1];
      cam.setFocalPoint(c[0],c[1],c[2]);
      cam.setPosition(c[0]+n[0],c[1]+n[1],c[2]+n[2]);
      cam.setViewUp(...(Math.abs(n[2])>0.9?[0,1,0]:[0,0,1]));
      _clamping=true;ren.resetCamera(b);_clamping=false;rw.render();}
    host.innerHTML=thermalResultsHtml(job,thermal);
    thermalDownloads(document.querySelector('#viewer-'+job+' .rp-dlmenu')||document.querySelector('#viewer-'+job+' .v-dl'),job,thermal);
    const api=bindThermalResults(host,job,thermal,{
      isolate:name=>{if(sliceOn)showSlice(null);if(partsApi)partsApi.isolate(name);},
      slice:name=>showSlice(name)});
    window._vdbg=window._vdbg||{};
    window._vdbg[job+':thermal']={slice:name=>{api&&api.slice(name);showSlice(name);},
      sliceOn:()=>sliceOn,slices:()=>Object.fromEntries(Object.entries(sliceActors).map(([n,l])=>[n,l.length])),
      isolate:name=>{if(partsApi)partsApi.isolate(name);api&&api.pick(name);},
      visible:()=>entries.filter(e=>e.actor.getVisibility()).map(e=>e.patch),
      text:()=>host.innerText};
  })();

  /* A DELIVERED FEA MESH - its quality against each solver limit, the through-wall check, the
     plan in words, its hot spots and every named face (viewer/fea_results.js). A face picked there
     is shown alone through the parts panel; a hot spot also gets a marker where it is. */
  (function feaResults(){
    const fea=surf.fea||null,host=document.getElementById('v-fea-'+job);
    if(!fea||!host)return;
    let marker=null;
    let markerR=0;
    const dropMarker=()=>{if(marker){ren.removeActor(marker);marker=null;}};
    // the marker is sized to what is on screen: a face shown alone is framed close, and a ball sized
    // to the whole model then covered the very place it marks (dev-areen 2026-10-30, job 94b8c76d)
    function shownDiag(){
      const b=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
      entries.forEach(e=>{if(!e.actor.getVisibility())return;const ab=e.actor.getBounds();
        if(!ab||!(ab[1]>=ab[0]))return;
        for(let k=0;k<6;k+=2){b[k]=Math.min(b[k],ab[k]);b[k+1]=Math.max(b[k+1],ab[k+1]);}});
      const d=Math.hypot(b[1]-b[0],b[3]-b[2],b[5]-b[4]);
      return Number.isFinite(d)&&d>0?d:diag;}
    function point(at){
      dropMarker();
      const S=vtk.Filters&&vtk.Filters.Sources&&vtk.Filters.Sources.vtkSphereSource;
      if(at&&at.length===3&&S){
        const r=Math.min(diag*0.012,shownDiag()*0.04);markerR=r;
        const src=S.newInstance({center:at,radius:Math.max(r,1e-9),thetaResolution:20,phiResolution:14});
        const mapper=vtk.Rendering.Core.vtkMapper.newInstance();mapper.setInputConnection(src.getOutputPort());
        marker=vtk.Rendering.Core.vtkActor.newInstance();marker.setMapper(mapper);
        const pr=marker.getProperty();pr.setColor(_SEL[0],_SEL[1],_SEL[2]);pr.setAmbient(0.6);
        if(marker.setPickable)marker.setPickable(false);
        ren.addActor(marker);}
      rw.render();}
    host.innerHTML=feaResultsHtml(job,fea);
    const api=bindFeaResults(host,job,fea,{
      isolate:name=>{if(partsApi)partsApi.isolate(name);},
      point:at=>point(at)});
    window._vdbg=window._vdbg||{};
    // the old marker goes before the view is refitted to the face, so the camera frames the face alone
    window._vdbg[job+':fea']={isolate:name=>{dropMarker();if(partsApi)partsApi.isolate(name);api&&api.pick(name);},
      point:at=>point(at),marker:()=>!!marker,markerSize:()=>marker?{r:markerR,shown:shownDiag()}:null,
      visible:()=>entries.filter(e=>e.actor.getVisibility()).map(e=>e.patch),
      text:()=>host.innerText};
  })();

  /* support/debug hook (read-only-ish; used by headless verification) */
  window._vdbg=window._vdbg||{};
  window._vdbg[job]={
    caps:()=>capRange(),
    dist:()=>{const f=cam.getFocalPoint(),q=cam.getPosition();
      return Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2]);},
    gridPx:()=>{const f=cam.getFocalPoint(),q=cam.getPosition();
      const d=Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2])||1e-12;
      return stats?stats.typ*(apiRW.getSize()[1]/(2*Math.tan(cam.getViewAngle()*Math.PI/360)))/d:null;},
    fitDist:()=>_fitDist,stats:stats,diag:diag,size:()=>apiRW.getSize(),seen:()=>seenSize(),
    colours:()=>Object.fromEntries(entries.map(e=>[e.patch,e.actor.getProperty().getColor().map(c=>+c.toFixed(3))])),
    markers:()=>chg?chg.count():0,up:()=>cam.getViewUp().slice(),
    upAxis:()=>upSel?upSel.value:'+z',setUp:axis=>setUp(axis),
    view:()=>({focal:cam.getFocalPoint().slice(),position:cam.getPosition().slice(),
               dir:cam.getDirectionOfProjection().slice()}),
    scene:()=>({top:sceneTop.slice(),foot:sceneBg.slice(),reads:themeReads}),
    render:()=>rw.render()};

  /* PARAVIEW EXPORT - the same boundary and the same per-face numbers as a legacy VTK file,
     built by the API from the stored payload. Fetched with the API headers (a plain link would
     carry none) and handed to the browser as a download; the button says what it is doing. */
  (function vtkExport(){
    // a polyMesh, or the triangle surface of a tetrahedral engine's DELIVERED mesh (VMTK, Gmsh)
    if(surf.kind!=='polymesh'&&!(surf.kind==='stl'&&surf.is_mesh===true))return;
    const bar=document.querySelector('#viewer-'+job+' .rp-dlmenu')||document.querySelector('#viewer-'+job+' .v-dl');if(!bar)return;
    const a=document.createElement('a');a.className='v-dlbtn rp-dl';a.href='#';a.id='v-vtk-'+job;a.setAttribute('role','menuitem');
    a.title='The boundary with its quality fields (.vtk), for ParaView';
    a.innerHTML='<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M4 2h5l3 3v9H4z"/></svg><b>ParaView</b><span>.vtk</span>';
    a.onclick=async e=>{e.preventDefault();if(a.dataset.busy)return;a.dataset.busy='1';
      const lbl=a.querySelector('span'),was=lbl.textContent;lbl.textContent='building…';
      try{const r=await fetch(`/api/v1/simulation/${job}/surface.vtk`,{headers:headers()});
        if(!r.ok)throw new Error('export '+r.status);
        const blob=await r.blob(),url=URL.createObjectURL(blob);
        const dl=document.createElement('a');dl.href=url;dl.download=`mesh_quality_${String(job).slice(0,8)}.vtk`;
        document.body.appendChild(dl);dl.click();dl.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
        lbl.textContent=fmtBytes(blob.size);}
      catch(err){lbl.textContent='export failed';console.warn('vtk export',err);}
      finally{delete a.dataset.busy;setTimeout(()=>{lbl.textContent=was;},4000);}};
    bar.insertBefore(a,bar.querySelector(':scope>.rp-report'));   // above the Mesh report (none: at the end)
    window._vdbg[job].vtk=()=>a;
  })();

  /* QUALITY HEATMAP - the boundary coloured by the quality of the cell behind each face.
     The payload carries one float per drawn polygon (render/face_quality.py, aligned with the
     surface reader's own filter) and the bar the engine's gate judges against. One plain line on
     the canvas, "Colour by ...", names each measure that has a field; clicking one shows where it
     lives. Nothing here touches the geometry: colouring is cell scalars on the same immutable
     actors, and turning it off restores exactly the property colours the parts panel set. */
  let activeMetric=null,lastProbe=null;
  (function heatmap(){
    const qf=surf.quality_fields;
    if(!qf||!qf.patches||!qf.metrics||!window.vtk)return;
    /* every measure the payload carries, in its order (a flow mesh's three; an FEA mesh's own).
       A measure where LOWER is worse (`low`: a scaled Jacobian, an angle) is turned over once here -
       held as its distance from a perfect element (`best` minus the value) - so the one ramp, the
       areas and "Only bad cells" read every measure the same way; fmt() turns it back for the eye. */
    const M={};
    Object.keys(qf.metrics).forEach(m=>{const md=qf.metrics[m];if(!md||typeof md.limit!=='number')return;
      M[m]=md.low?{...md,limit:md.best-md.limit,max:md.best-(md.min==null?md.limit:md.min),floor:0,scale_to:0}:md;});
    const avail=Object.keys(M);
    const flip=(m,v)=>M[m].low?M[m].best-v:v;
    const HOT=(qf.hotspots||[]).filter(h=>M[h.metric]).map(h=>({...h,value:flip(h.metric,h.value)}));
    // the word for what one coloured face stands for: a flow mesh's face, an FEA mesh's element
    const NOUN=qf.noun||'face';
    // decode once. An array that does not match the polygon count is dropped, not trusted:
    // a misaligned field would paint every face with its neighbour's number.
    entries.forEach(en=>{const p=qf.patches[en.patch];en.q={};
      // RESULT-9: each wall face's layers against the count asked (one byte a face), when the run counted them
      const lp=qf.layers&&qf.layers.patches&&qf.layers.patches[en.patch];
      if(lp&&lp.state_b64){const a=b64u8(lp.state_b64);if(a.length===en.nCells)en.lay=a;}
      if(!p)return;
      avail.forEach(m=>{const k=m+'_b64';if(!p[k])return;const a=b64f32(p[k]);
        if(M[m].low)for(let i=0;i<a.length;i++)a[i]=M[m].best-a[i];
        if(a.length===en.nCells)en.q[m]=a;});
      if(p.cell_faces_b64){const cf=b64u8(p.cell_faces_b64);if(cf.length===en.nCells)en.cellFaces=cf;}});
    if(!entries.some(en=>Object.keys(en.q).length))return;

    /* one ramp per metric: calm below the bar, warm approaching it, red past it. The colours
       are computed here and handed to the mapper as direct per-face RGB, and the legend is
       built from the SAME stops - so the bar on screen is the bar in the colours, and nothing
       depends on which lookup-table classes the vendored bundle happens to export. */
    /* the ramp in the theme's inks: dim stone below, the wireframe stone through the calm range,
       warming to amber as it nears the bar, crimson at the bar and a deep crimson past it. The
       colour is the surface's own - nothing is drawn on top of the mesh. */
    const STOPS=[[0,[110,109,101]],[0.5,[175,174,162]],[0.8,[236,180,92]],[1.0,[226,44,44]]];
    const PAST=[140,14,18];
    function ramp(m){const md=M[m],lim=md.limit||1,lo=md.floor||0;
      // a metric whose bar sits far above everything the mesh has (aspect ratio: checkMesh's
      // 1000 against layers at 10 to 50) spans its colours over the mesh's own range instead,
      // and the bar is drawn as a tick only when it falls inside that range
      const open=md.scale_to>0&&lim>md.scale_to;
      const hi=open?md.scale_to:Math.max(lim*1.3,md.max||0);
      const span=open?(hi-lo):(lim-lo);
      const pts=STOPS.map(([f,c])=>[lo+f*span,c]).concat(open?[]:[[hi,PAST]]);
      const color=(v,out,o)=>{
        if(!(v>lo)){out[o]=pts[0][1][0];out[o+1]=pts[0][1][1];out[o+2]=pts[0][1][2];return;}
        let i=1;while(i<pts.length-1&&v>pts[i][0])i++;
        const [a,ca]=pts[i-1],[b,cb]=pts[i],t=Math.min(1,Math.max(0,(v-a)/((b-a)||1)));
        out[o]=ca[0]+(cb[0]-ca[0])*t;out[o+1]=ca[1]+(cb[1]-ca[1])*t;out[o+2]=ca[2]+(cb[2]-ca[2])*t;};
      const pc=v=>(100*(v-lo)/((hi-lo)||1)).toFixed(1)+'%';
      const css='linear-gradient(0deg,'+pts.map(([v,c])=>`rgb(${c}) ${pc(v)}`).join(',')+')';
      // the same stops as fractions of the bar, for the colour bar a snapshot draws
      const stops=pts.map(([v,c])=>[(v-lo)/((hi-lo)||1),c]);
      return {color,hi,lo,open,css,stops,limitPct:pc(lim),limitFrac:(lim-lo)/((hi-lo)||1)};}
    function fmt(m,v){const u=M[m].unit||'';v=flip(m,v);return (u==='°'?v.toFixed(1):three(v))+u;}
    /* THE COLOUR KEY'S ENDS ARE THE PANEL'S SPREAD'S OWN (Areen, dev, 18 Dec: an angle key read -14.7 deg at its top - a
       third past the limit, counted from a perfect element - beside a spread drawn 5-70 deg). The key reads the numbers the
       spread under the card draws (histHtml): the field's own lowest and highest, widened only to take in the limit, and
       0 to 1 for a 0-1 measure where 1 is ideal, in the same words. Only the key changes: its bar shows the ramp's own
       colours over that range, so every face keeps exactly the colour it had. A size field (no limit, the mesh's own
       range) keeps its ends, and a measure whose limit sits far above the whole mesh (rp.open: aspect ratio's 1000) is
       coloured over the mesh's own range, so its key is the field's own lowest to highest, with no limit on it.
       Returns the ends in the ramp's terms with the bar, the stops a snapshot draws and the words. */
    function keySpec(m,rp){const md=M[m],u=md.unit||'';
      const nat=x=>(u==='°'?x.toFixed(0):String(Number(x.toPrecision(3))))+u;
      let lo=rp.lo,hi=rp.hi;
      if(!md.sizeOnly){const s=SPREAD(m),E=(s&&s.edges)||[],nb=s&&Array.isArray(s.counts)?s.counts.length:0;
        const limN=flipNat(m,md.limit),raw=qf.metrics[m]||{};
        let mn=null,mx=null;
        if(nb>=2&&E.length===nb+1){mn=Math.min(E[0],E[nb]);mx=Math.max(E[0],E[nb]);}
        else if(isFinite(raw.min)&&isFinite(raw.max)){mn=Math.min(raw.min,raw.max);mx=Math.max(raw.min,raw.max);}
        if(mn!=null){const unit01=!rp.open&&!!md.low&&md.best===1&&mn>=0&&mx<=1;
          const a=unit01?0:rp.open?mn:Math.min(mn,limN),b=unit01?1:rp.open?mx:Math.max(mx,limN);
          lo=Math.min(flip(m,a),flip(m,b));hi=Math.max(flip(m,a),flip(m,b));}}
      const span=(hi-lo)||1,at=v=>{const o=[0,0,0];rp.color(v,o,0);return o.map(Math.round);};
      // the ramp's own stops inside the key's range, and its colours at the two ends
      const inner=rp.stops.map(([f,c])=>[rp.lo+f*(rp.hi-rp.lo),c]).filter(([v])=>v>lo&&v<hi);
      const list=[[lo,at(lo)],...inner,[hi,at(hi)]];
      const stops=list.map(([v,c])=>[(v-lo)/span,c]);
      const limIn=!md.sizeOnly&&!rp.open&&isFinite(md.limit)&&md.limit>=lo-1e-9&&md.limit<=hi+1e-9;
      const limFrac=(md.limit-lo)/span;
      const word=v=>md.sizeOnly?fmt(m,v):nat(flipNat(m,v));
      return {lo,hi,stops,limIn,limFrac,limPct:(100*limFrac).toFixed(1)+'%',
        css:'linear-gradient(0deg,'+stops.map(([f,c])=>`rgb(${c}) ${(100*f).toFixed(1)}%`).join(',')+')',
        top:word(hi),foot:word(lo),lim:md.sizeOnly?'':fmtValue(flipNat(m,md.limit),u.trim())};}
    // a measure where lower is worse is past its limit UNDER it: the words follow the measure
    const pastWord=m=>M[m].low?'under':'over',insideWord=m=>M[m].low?'over':'under';

    /* PROBLEM AREAS. The faces over the bar, and those near it (80% of it and up), gathered into
       places, so a mesh with three bad corners reads as three areas and not as a few hundred faces.
       The worst face left seeds an area and every bad face within a radius of it joins: ten typical
       faces of what is on screen, or 2% of its size, whichever is larger - so the same rule groups a
       nozzle's lip and an airliner's wing root. A grid of that radius keeps it one pass however many
       faces there are, and seeding worst first puts the list in order as it is built. A payload
       hotspot (a face over the bar) that no drawn area holds - a bad cell inside the volume - still
       makes an area of its own. Nothing here is drawn on the mesh: a click glides the camera there
       and the heatmap's own colour shows the cells. */
    const NEAR=0.8,SHOW_AREAS=5,MAX_AREAS=200;
    const NEUTRAL=[84,87,92];        // "only bad cells": the flat grey every face below 80% rests in
    const shown=()=>entries.filter(en=>en.actor.getVisibility());
    const shownSig=()=>shown().map(en=>en.patch).join('|')+'#'+(upSel?upSel.value:'');
    const faceSize=(en,cid)=>{const v=newell(en,cid);return Math.sqrt(0.5*Math.hypot(v[0],v[1],v[2]));};
    const dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
    const unit=v=>{const l=Math.hypot(v[0],v[1],v[2])||1;return [v[0]/l,v[1]/l,v[2]/l];};
    const tanHalf=()=>Math.tan(cam.getViewAngle()*Math.PI/360);
    function camDist(){const f=cam.getFocalPoint(),q=cam.getPosition();
      return Math.hypot(q[0]-f[0],q[1]-f[1],q[2]-f[2])||1e-12;}
    function unionBounds(list){if(!list.length)return null;
      const b=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
      list.forEach(en=>{const e=en.pd.getBounds();
        for(let k=0;k<6;k+=2){b[k]=Math.min(b[k],e[k]);b[k+1]=Math.max(b[k+1],e[k+1]);}});
      return b;}
    function diagOf(list){const b=unionBounds(list);if(!b)return diag;
      return Math.max(Math.hypot(b[1]-b[0],b[3]-b[2],b[5]-b[4]),1e-9);}
    function faceTyp(vis){            // the median drawn face of the parts on screen, sampled
      const tot=vis.reduce((a,en)=>a+en.nCells,0),step=Math.max(1,Math.floor(tot/3000)),s=[];
      vis.forEach(en=>{for(let c=0;c<en.nCells;c+=step)s.push(faceSize(en,c));});
      s.sort((a,b)=>a-b);
      return (s.length&&s[s.length>>1])||(stats&&stats.typ)||diag*0.005;}
    /* SIZE (S03-11 / S05-11: no way to check the sizes asked for): each drawn face's mean edge length, measured
       here from the polygons already on screen, in mm. It has no limit - the colours span the mesh's own range,
       smallest to largest - so it names no problem areas and greys nothing out. */
    /* ...and on an FEA solid whose result measured each ELEMENT's size (its mean corner edge, the panel's own figure:
       engines/fea_view_quality), every face takes the size of the element behind it, and the range is the elements' -
       the same numbers as the panel and the section's cut (live run 3: the faces' own edges read 0.18-2.34 mm beside a
       panel saying 0.243-3.71). */
    (function sizeField(){
      const k=units==='m'?1000:1;let lo=Infinity,hi=0,got=false;
      const el=qf.element_size;
      if(el&&isFinite(el.min)&&isFinite(el.max)&&el.max>el.min){
        entries.forEach(en=>{const p=qf.patches[en.patch];if(!p||!p.size_b64)return;const a=b64f32(p.size_b64);
          if(a.length!==en.nCells)return;for(let i=0;i<a.length;i++)a[i]*=k;en.q.size=a;got=true;});
        if(got){lo=el.min*k;hi=el.max*k;
          M.size={label:'size',unit:' mm',sizeOnly:true,limit:Infinity,floor:lo,scale_to:hi,max:hi};
          avail.push('size');return;}}
      entries.forEach(en=>{if(!en.nCells||!en.polys)return;const a=new Float32Array(en.nCells),off=cellOffsets(en),P=en.pts;
        for(let c=0;c<en.nCells;c++){const o=off[c],n=en.polys[o];let s=0;
          for(let j=1;j<=n;j++){const p=en.polys[o+j]*3,q=en.polys[o+(j%n)+1]*3;s+=Math.hypot(P[p]-P[q],P[p+1]-P[q+1],P[p+2]-P[q+2]);}
          const v=n?k*s/n:0;a[c]=v;if(v>0){lo=Math.min(lo,v);hi=Math.max(hi,v);}}
        en.q.size=a;got=true;});
      if(!got||!(hi>lo))return;
      M.size={label:'size',unit:' mm',sizeOnly:true,limit:Infinity,floor:lo,scale_to:hi,max:hi};
      avail.push('size');})();
    const roleOf=en=>(((surf.patches||[]).find(p=>p.name===en.patch)||{}).type||'')+' '+en.patch;
    const isIn=en=>/inlet|inflow/i.test(roleOf(en)),isOut=en=>/outlet|outflow|exit/i.test(roleOf(en));

    /* WHERE IT IS, in words a person would use, read from the drawn parts' own box and the up axis
       the viewer is using - nothing is guessed past what the case says. Ahead and behind are said
       only when the case names an inlet and an outlet: between them the walls of an internal flow
       read "inlet end" / "outlet end", and a body standing in the stream reads "front" (toward the
       inlet) / "rear". "tip" is the far end of something only a small share of the part reaches - a
       wing tip, a fin top, a probe's point. "upper" / "lower" are thirds along the up axis. */
    function placeFrame(vis){
      const box=en=>/farfield|freestream|symmetry/i.test(roleOf(en));
      let ref=vis.filter(en=>!isIn(en)&&!isOut(en)&&!box(en));if(!ref.length)ref=vis;
      const tot=ref.reduce((a,en)=>a+en.pts.length/3,0),step=Math.max(1,Math.floor(tot/20000)),P=[];
      ref.forEach(en=>{const n=en.pts.length/3;for(let i=0;i<n;i+=step)P.push([en.pts[i*3],en.pts[i*3+1],en.pts[i*3+2]]);});
      const range=ax=>{let lo=Infinity,hi=-Infinity;P.forEach(p=>{const d=dot(p,ax);if(d<lo)lo=d;if(d>hi)hi=d;});
        return [lo,hi];};
      const mid=list=>{const b=unionBounds(list);return [(b[0]+b[1])/2,(b[2]+b[3])/2,(b[4]+b[5])/2];};
      const up=upVector(upSel?upSel.value:'+z');
      const ins=entries.filter(isIn),outs=entries.filter(isOut);
      let stream=null,internal=false,stR=null;
      if(ins.length&&outs.length&&P.length){const a=mid(ins),b=mid(outs),d=[b[0]-a[0],b[1]-a[1],b[2]-a[2]];
        if(Math.hypot(d[0],d[1],d[2])>0){stream=unit(d);stR=range(stream);const span=(stR[1]-stR[0])||1;
          // the inlet and the outlet close the walls' own ends: the flow runs inside them
          internal=dot(a,stream)>=stR[0]-0.15*span&&dot(b,stream)<=stR[1]+0.15*span;}}
      const axes=[[1,0,0],[0,1,0],[0,0,1]].filter(ax=>!stream||Math.abs(dot(ax,stream))<0.9)
        .map(ax=>({ax,r:range(ax),isUp:Math.abs(dot(ax,up))>0.9}));
      const big=Math.max(1e-30,...axes.map(a=>a.r[1]-a.r[0]),stR?stR[1]-stR[0]:0);
      return {P,up,upR:P.length?range(up):null,stream,stR,internal,axes,big};}
    function hintOf(c,F,nrm,port){
      if(!F.P.length)return '';
      const t=(r,v)=>(v-r[0])/((r[1]-r[0])||1);
      const words=[];
      if(F.stream&&!port){const s=t(F.stR,dot(c,F.stream));
        if(s<0.3)words.push(F.internal?'inlet end':'front');
        else if(s>0.7)words.push(F.internal?'outlet end':'rear');}
      let tipUp=false;
      for(const a of F.axes){const s=t(a.r,dot(c,a.ax));if(s>0.05&&s<0.95)continue;
        // the bottom of the part along the up axis is where it rests, not a tip
        if(a.isUp&&(dot(a.ax,F.up)>0?s<=0.08:s>=0.92))continue;
        const span=(a.r[1]-a.r[0])||1,hi=s>=0.92,cut=hi?a.r[1]-0.08*span:a.r[0]+0.08*span;
        let n=0;F.P.forEach(p=>{const d=dot(p,a.ax);if(hi?d>=cut:d<=cut)n++;});
        if(n<0.04*F.P.length){words.push('tip');tipUp=a.isUp;break;}}
      // a level patch says which way it faces; anything else, which third of the height it is in
      const fu=nrm?dot(nrm,F.up):0;
      if(Math.abs(fu)>0.85)words.push(fu>0?'top side':'underside');
      // (a part with no height to speak of - a flat plate - has no upper or lower)
      else if(!tipUp&&F.upR&&F.upR[1]-F.upR[0]>0.05*F.big){const s=t(F.upR,dot(c,F.up));
        if(s>0.67)words.push('upper');else if(s<0.33)words.push('lower');}
      return words.slice(0,2).join(' · ')||'middle';}

    function buildAreas(m){
      const md=M[m],lim=md.limit,out={list:[],total:0,offScreen:false};
      if(!(lim>0))return out;
      const cut=NEAR*lim,vis=shown(),vi=new Set(vis);
      // a part that is not on screen still decides whether the whole mesh is clear
      entries.forEach(en=>{if(vi.has(en)||out.offScreen)return;const v=en.q[m];
        if(v)for(let i=0;i<v.length;i++)if(v[i]>=cut){out.offScreen=true;break;}});
      const onScreen=h=>!h.patch||vis.some(en=>en.patch===h.patch);
      // RESULT-4: ONE NUMBER. A measure that stores its spread counts its areas by the elements the worker placed
      // past the limit (the same count as the line under the scale, the row in the Notes and the chat) - the drawn
      // faces only gather them into places. Without a spread, the drawn faces and the payload's hotspots count.
      const SP=countedPlaces(m);
      const hot=SP||HOT.filter(h=>h.metric===m&&h.value>lim);
      if(!SP&&hot.some(h=>!onScreen(h)))out.offScreen=true;
      const hs=SP?hot:hot.filter(onScreen);
      let n=0;vis.forEach(en=>{const v=en.q[m];if(v)for(let i=0;i<v.length;i++)if(v[i]>=cut)n++;});
      if(!n&&!hs.length)return out;
      const typ=faceTyp(vis),R=Math.max(10*typ,0.02*diagOf(vis)),R2=R*R;
      // the candidates, flat: value, part, face, centre
      const val=new Float32Array(n),ent=new Uint16Array(n),cid=new Uint32Array(n),pos=new Float64Array(n*3);
      let k=0;vis.forEach(en=>{const v=en.q[m];if(!v)return;const ei=entries.indexOf(en);
        for(let i=0;i<v.length;i++)if(v[i]>=cut){const p=cellCenter(en,i);
          val[k]=v[i];ent[k]=ei;cid[k]=i;pos[k*3]=p[0];pos[k*3+1]=p[1];pos[k*3+2]=p[2];k++;}});
      // a grid of the radius: an area's members all sit in the 27 grid cells around its seed
      const b=unionBounds(vis)||[0,0,0,0,0,0];
      const cellOf=(x,y,z)=>[Math.floor((x-b[0])/R),Math.floor((y-b[2])/R),Math.floor((z-b[4])/R)];
      const key=(i,j,l)=>((i+2)*4099+(j+2))*4099+(l+2);
      const grid=new Map();
      for(let q=0;q<n;q++){const g=cellOf(pos[q*3],pos[q*3+1],pos[q*3+2]),kk=key(g[0],g[1],g[2]);
        let a=grid.get(kk);if(!a){a=[];grid.set(kk,a);}a.push(q);}
      const order=Array.from({length:n},(_,q)=>q).sort((a,c)=>val[c]-val[a]);
      const taken=new Uint8Array(n),areas=[];
      const fresh=(seed,worst,inside)=>({seed,worst,over:0,near:0,red:0,hot:0,sum:[0,0,0],nrm:[0,0,0],nabs:0,
                                         firm:!inside,sizes:[],by:{},m:[]});
      for(const s of order){if(taken[s])continue;if(areas.length>=MAX_AREAS)break;
        const sx=pos[s*3],sy=pos[s*3+1],sz=pos[s*3+2],g=cellOf(sx,sy,sz),a=fresh([sx,sy,sz],val[s],false);
        for(let i=-1;i<=1;i++)for(let j=-1;j<=1;j++)for(let l=-1;l<=1;l++){
          const cell=grid.get(key(g[0]+i,g[1]+j,g[2]+l));if(!cell)continue;
          for(const q of cell){if(taken[q])continue;
            const dx=pos[q*3]-sx,dy=pos[q*3+1]-sy,dz=pos[q*3+2]-sz;if(dx*dx+dy*dy+dz*dz>R2)continue;
            taken[q]=1;a.m.push(q);
            if(val[q]>lim){if(SP)a.red++;else a.over++;}else a.near++;
            a.sum[0]+=pos[q*3];a.sum[1]+=pos[q*3+1];a.sum[2]+=pos[q*3+2];
            const en=entries[ent[q]],nv=newell(en,cid[q]),sg=outSign(en),nm=Math.hypot(nv[0],nv[1],nv[2]);
            a.nrm[0]+=nv[0]*sg;a.nrm[1]+=nv[1]*sg;a.nrm[2]+=nv[2]*sg;a.nabs+=nm;
            if(!en.outFirm)a.firm=false;
            if(a.sizes.length<400)a.sizes.push(Math.sqrt(0.5*nm));
            a.by[en.patch]=(a.by[en.patch]||0)+1;}}
        areas.push(a);}
      // the hotspots: one inside a drawn area tells it its worst cell; the rest make their own
      const loose=[];
      hs.forEach(h=>{
        // (the nearest area that reaches it: a place between two areas is counted once, by the closer)
        let a=null,bd=R2*1.44;
        areas.forEach(x=>{const dd=(h.x-x.seed[0])**2+(h.y-x.seed[1])**2+(h.z-x.seed[2])**2;if(dd<=bd){bd=dd;a=x;}});
        if(!a){loose.push(h);return;}
        if(h.value>a.worst)a.worst=h.value;
        a.hot++;});
      if(SP)areas.forEach(a=>{a.over=a.hot;});
      else areas.forEach(a=>{if(a.worst>lim&&!a.over)a.over=a.hot||1;});
      loose.sort((x,y)=>y.value-x.value);
      const used=new Uint8Array(loose.length);
      loose.forEach((h,i)=>{if(used[i]||areas.length>=MAX_AREAS)return;
        const a=fresh([h.x,h.y,h.z],h.value,true);
        loose.forEach((g,j)=>{if(used[j])return;
          if((g.x-h.x)**2+(g.y-h.y)**2+(g.z-h.z)**2>R2)return;used[j]=1;a.over++;
          a.sum[0]+=g.x;a.sum[1]+=g.y;a.sum[2]+=g.z;const pn=g.patch||'inside the mesh';a.by[pn]=(a.by[pn]||0)+1;});
        areas.push(a);});
      // worst first; between equals, the one with more cells over
      areas.sort((x,y)=>(y.worst-x.worst)||(y.over-x.over)||(y.near-x.near));
      const F=placeFrame(vis);
      out.total=areas.length;
      // the areas holding elements past the limit, all of them (the list shows SHOW_AREAS): the head's "in N areas"
      out.past=areas.filter(a=>a.over>0).length;
      out.list=areas.slice(0,SHOW_AREAS).map((a,i)=>{
        const cnt=a.m.length||a.over||1,c=[a.sum[0]/cnt,a.sum[1]/cnt,a.sum[2]/cnt];
        // the place the camera centres: the area's own face nearest its middle, so the focus sits on
        // the surface even when the area curves round a corner
        let r=0,best=-1,bd=Infinity;
        a.m.forEach(q=>{const dd=Math.hypot(pos[q*3]-c[0],pos[q*3+1]-c[1],pos[q*3+2]-c[2]);
          if(dd>r)r=dd;if(dd<bd){bd=dd;best=q;}});
        if(best<0)bd=0;
        const at=best>=0?[pos[best*3],pos[best*3+1],pos[best*3+2]]:c;
        a.sizes.sort((x,y)=>x-y);
        const size=a.sizes.length?a.sizes[a.sizes.length>>1]:typ;
        // the part it is on: the one holding most of it, and a second one holding a fair share
        const parts=Object.entries(a.by).sort((x,y)=>y[1]-x[1]);
        const patch=parts.length>1&&parts[1][1]>=0.25*cnt?`${parts[0][0]}, ${parts[1][0]}`
                                                           :(parts[0]||['inside the mesh'])[0];
        const nl=Math.hypot(a.nrm[0],a.nrm[1],a.nrm[2]),flat=a.nabs?nl/a.nabs:0;
        let normal=flat>0.3?[a.nrm[0]/nl,a.nrm[1]/nl,a.nrm[2]/nl]:null;
        if(!normal&&best>=0)normal=cellNormal(entries[ent[best]],cid[best]);
        const port=parts.length&&entries.some(en=>en.patch===parts[0][0]&&(isIn(en)||isOut(en)));
        return {index:i,patch,hint:hintOf(c,F,a.firm&&flat>0.6?normal:null,port),
                over:a.over,near:a.near,red:a.red,worst:a.worst,centre:at,radius:Math.max(r+bd,size),size,
                normal,firm:a.firm};});
      return out;}

    /* THE GLIDE. The camera glides to an area over FLY_MS - focal point straight, distance
       geometric so a long zoom feels even, direction turned about one axis - rather than jumping,
       so the viewer keeps their bearings. Any drag, wheel, Fit or change of the up axis takes the
       camera back at once. */
    const FLY_MS=1000;
    let fly=null;
    function cancelFly(){if(fly){const f=fly;fly=null;f.resolve(false);}}
    const ease=t=>t<0.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2;
    // wc: where on the canvas the target lands, as the camera's window centre (0,0 the middle; a jump to chosen
    // elements lands them beside the measure's card) - glided there with the rest
    function flyTo(tf,dir,dist,wc){
      cancelFly();
      const w0=cam.getWindowCenter().slice(),w1=wc||[0,0];
      const f0=cam.getFocalPoint().slice(),p0=cam.getPosition().slice();
      const v0=[p0[0]-f0[0],p0[1]-f0[1],p0[2]-f0[2]],d0=Math.hypot(v0[0],v0[1],v0[2])||1e-9;
      for(let k=0;k<3;k++)v0[k]/=d0;
      // the turn: about the axis square to both directions (about the view-up for a half turn)
      const ang=Math.acos(Math.max(-1,Math.min(1,dot(v0,dir))));
      let ax=[v0[1]*dir[2]-v0[2]*dir[1],v0[2]*dir[0]-v0[0]*dir[2],v0[0]*dir[1]-v0[1]*dir[0]];
      if(Math.hypot(ax[0],ax[1],ax[2])<1e-6){const u=cam.getViewUp(),d=dot(u,v0);
        ax=[u[0]-d*v0[0],u[1]-d*v0[1],u[2]-d*v0[2]];}
      ax=unit(ax);
      const kx=[ax[1]*v0[2]-ax[2]*v0[1],ax[2]*v0[0]-ax[0]*v0[2],ax[0]*v0[1]-ax[1]*v0[0]];
      const calm=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const dur=calm?0:FLY_MS,t0=performance.now();
      const me={};me.done=new Promise(r=>{me.resolve=r;});fly=me;
      const place=e=>{
        const co=Math.cos(ang*e),si=Math.sin(ang*e),d=d0*Math.pow(dist/d0,e);
        const v=[0,1,2].map(k=>v0[k]*co+kx[k]*si),f=[0,1,2].map(k=>f0[k]+(tf[k]-f0[k])*e);
        _clamping=true;
        try{cam.setWindowCenter(w0[0]+(w1[0]-w0[0])*e,w0[1]+(w1[1]-w0[1])*e);
            cam.setFocalPoint(f[0],f[1],f[2]);cam.setPosition(f[0]+v[0]*d,f[1]+v[1]*d,f[2]+v[2]*d);
            cam.orthogonalizeViewUp();}
        finally{_clamping=false;}
        clampCam();ren.resetCameraClippingRange();rw.render();};
      const land=()=>{if(fly!==me)return;place(1);fly=null;me.resolve(true);};
      const step=()=>{if(fly!==me)return;const t=dur?(performance.now()-t0)/dur:1;
        if(t>=1){land();return;}place(ease(t));requestAnimationFrame(step);};
      setTimeout(land,dur+300);      // a backgrounded tab gets no animation frames: land anyway
      step();
      return me.done;}
    host.addEventListener('pointerdown',e=>{
      if(!(e.target&&e.target.closest&&e.target.closest('.v-legend,.v-probe')))cancelFly();},true);
    host.addEventListener('wheel',()=>cancelFly(),{capture:true,passive:true});
    document.getElementById('v-fitbtn-'+job).addEventListener('click',()=>cancelFly());
    if(fitAllBtn)fitAllBtn.addEventListener('click',()=>cancelFly());
    host.querySelectorAll('.vo-item[data-view]').forEach(b=>b.addEventListener('click',()=>cancelFly()));

    /* WHERE THE CAMERA STOPS: the area in the middle of the view, close enough that its own faces
       read as cells - 20 px across when the area is small, never under 12 px when it is wide - and
       seen from the side it faces, keeping the bearing the viewer already has. */
    function areaDist(a){
      const H=host.clientHeight||600,t=tanHalf(),at=px=>a.size*H/(2*t*px);
      const d=Math.min(at(12),Math.max(at(20),1.3*a.radius/t)),r=capRange();
      return Math.max(r[0],Math.min(r[1],d));}
    // never straight down the up axis: the view would lose which way is up
    function offUp(v){const u=cam.getViewUp(),du=dot(v,u);
      if(Math.abs(du)<=0.94)return v;
      let h=[v[0]-du*u[0],v[1]-du*u[1],v[2]-du*u[2]];
      if(Math.hypot(h[0],h[1],h[2])<1e-3){const fw=cam.getDirectionOfProjection(),df=dot(fw,u);
        h=[-(fw[0]-df*u[0]),-(fw[1]-df*u[1]),-(fw[2]-df*u[2])];}
      h=unit(h);return unit(v.map((x,k)=>Math.sign(du)*0.94*u[k]+0.34*h[k]));}
    // the drawn faces' centres and reach (centre to farthest corner), once per part, for the
    // line-of-sight test
    function geom(en){if(!en.geo){const C=new Float32Array(en.nCells*3),Rr=new Float32Array(en.nCells),off=cellOffsets(en);
        for(let c=0;c<en.nCells;c++){const p=cellCenter(en,c),o=off[c],n=en.polys[o];let r=0;
          C[c*3]=p[0];C[c*3+1]=p[1];C[c*3+2]=p[2];
          for(let j=1;j<=n;j++){const q=en.polys[o+j]*3;
            r=Math.max(r,Math.hypot(en.pts[q]-p[0],en.pts[q+1]-p[1],en.pts[q+2]-p[2]));}
          Rr[c]=r;}
        en.geo={C,R:Rr};}
      return en.geo;}
    // does the sight line p + t v, t0 < t < t1, pass through drawn face c? (its triangle fan)
    function hits(en,c,p,v,t0,t1){
      const o=cellOffsets(en)[c],n=en.polys[o],P=en.pts,a=en.polys[o+1]*3;
      for(let j=2;j<n;j++){const b=en.polys[o+j]*3,e=en.polys[o+j+1]*3;
        const e1=[P[b]-P[a],P[b+1]-P[a+1],P[b+2]-P[a+2]],e2=[P[e]-P[a],P[e+1]-P[a+1],P[e+2]-P[a+2]];
        const h=[v[1]*e2[2]-v[2]*e2[1],v[2]*e2[0]-v[0]*e2[2],v[0]*e2[1]-v[1]*e2[0]],det=dot(e1,h);
        if(det===0)continue;
        const w=[p[0]-P[a],p[1]-P[a+1],p[2]-P[a+2]],u=dot(w,h)/det;if(u<0||u>1)continue;
        const q=[w[1]*e1[2]-w[2]*e1[1],w[2]*e1[0]-w[0]*e1[2],w[0]*e1[1]-w[1]*e1[0]],k=dot(v,q)/det;
        if(k<0||u+k>1)continue;
        const t=dot(e2,q)/det;if(t>t0&&t<t1)return true;}
      return false;}
    // would a part on screen stand between the area and a camera d along v? The line starts a
    // hair off the area's own face, so only something in front of it counts
    function blocked(p,v,d,keep){
      const q=[p[0]+v[0]*d,p[1]+v[1]*d,p[2]+v[2]*d],pad=0.05*diag;
      for(const en of shown()){const b=en.pd.getBounds();
        if(Math.max(p[0],q[0])+pad<b[0]||Math.min(p[0],q[0])-pad>b[1]||Math.max(p[1],q[1])+pad<b[2]
           ||Math.min(p[1],q[1])-pad>b[3]||Math.max(p[2],q[2])+pad<b[4]||Math.min(p[2],q[2])-pad>b[5])continue;
        const {C,R}=geom(en);
        for(let c=0;c<en.nCells;c++){
          const x=C[c*3]-p[0],y=C[c*3+1]-p[1],z=C[c*3+2]-p[2],t=x*v[0]+y*v[1]+z*v[2],r=R[c];
          if(t+r<=keep||t-r>=d)continue;
          const ex=x-t*v[0],ey=y-t*v[1],ez=z-t*v[2];
          if(ex*ex+ey*ey+ez*ez>r*r)continue;
          if(hits(en,c,p,v,keep,d))return true;}}
      return false;}
    function areaDir(a,d){
      const f=cam.getFocalPoint(),p=cam.getPosition();
      let v=unit([p[0]-f[0],p[1]-f[1],p[2]-f[2]]),nrm=a.normal?a.normal.slice():null;
      if(nrm){let dp=dot(v,nrm);
        // a part with no firm outside (a flat inlet disc) is seen from whichever side faces us
        if(dp<0&&!a.firm){nrm=nrm.map(x=>-x);dp=-dp;}
        if(dp<0){v=v.map((x,k)=>x-2*dp*nrm[k]);dp=-dp;}
        if(dp<0.7)v=unit(v.map((x,k)=>x+(0.7-dp)*nrm[k]));}
      // the bearing the viewer has, unless something stands in the way: then the clear view
      // nearest to it, turning about the area's face - over to its other side too when the part
      // has no firm outside
      const ring=n=>{const t1=unit(Math.abs(n[0])<0.9?[0,-n[2],n[1]]:[-n[2],0,n[0]]);
        const t2=[n[1]*t1[2]-n[2]*t1[1],n[2]*t1[0]-n[0]*t1[2],n[0]*t1[1]-n[1]*t1[0]],out=[n];
        [30,60].forEach(deg=>{const ca=Math.cos(deg*Math.PI/180),sa=Math.sin(deg*Math.PI/180);
          for(let k=0;k<8;k++){const ph=k*Math.PI/4;
            out.push(unit([0,1,2].map(i=>n[i]*ca+(t1[i]*Math.cos(ph)+t2[i]*Math.sin(ph))*sa)));}});
        return out;};
      const n=nrm||v,cands=ring(n).concat(nrm&&a.firm?[]:ring(n.map(x=>-x)));
      cands.sort((x,y)=>dot(y,v)-dot(x,v));
      const keep=0.05*a.size;
      for(const c of [v].concat(cands)){const w=offUp(c);if(!blocked(a.centre,w,d,keep))return w;}
      return offUp(v);}

    let legend=null,probeEl=null,selArea=-1,onlyBad=false,curRp=null,sel=null,selecting=false;
    // THE ELEMENT SHAPE CARD (the approved mock, 16 Dec): the panel always shows the element shape (or the measure the
    // part is coloured by), its worst against its limit, its spread, the count past the limit and the worst areas;
    // `legend` is that card, in the panel. On the canvas only a slim colour key (`keyEl`), while a measure colours it.
    const SHAPE=M.scaled_jacobian?'scaled_jacobian':null;
    let keyEl=null;
    let areaSet={list:[],total:0,offScreen:false},areaSig='';
    function hideProbe(){if(probeEl){probeEl.remove();probeEl=null;}}
    function goArea(i){
      if(!activeMetric&&SHAPE)setMetric(SHAPE);          // an area of the card, chosen: the part coloured by it
      const a=areaSet.list[i];if(!activeMetric||!a)return Promise.resolve(false);
      selArea=i;markArea();hideProbe();
      const d=areaDist(a);
      return flyTo(a.centre,areaDir(a,d),d);}
    function markArea(){if(!legend)return;
      legend.querySelectorAll('.v-area').forEach(b=>{
        b.setAttribute('aria-pressed',String(Number(b.dataset.index)===selArea));});}

    // the worst value, to the precision that tells it apart from the limit
    function fmtWorst(m,v){const md=M[m],u=md.unit||'',x=flip(m,v);
      const dv=Math.abs(v-md.limit),dp=u==='°'?(dv<0.01?3:dv<0.1?2:1):(dv<0.001?4:dv<0.01?3:2);
      return x.toFixed(dp)+u;}
    function areasHtml(m){
      if(M[m].sizeOnly)return '';
      const S=areaSet;
      if(!S.list.length)return S.offScreen?`<div class="v-areas"><p class="ar-none">No problem areas on the parts shown</p></div>`:'';
      // RESULT-4: an area's count, in the Notes row's own words, is its tooltip; the row is its number, place and worst
      const SPD=spreadOf(m),capped=!!(SPD&&SPD.past>(SPD.worst||[]).length);
      const count=SPD?(a=>a.over?`${capped?'at least ':''}${pastWords(a.over,SPD.noun||NOUN,yoursOf(m))}`
                                :a.red&&capped?'past the limit':a.near||a.red?'near the limit':'')
        :(a=>[a.over?`${a.over.toLocaleString()} ${pastWord(m)} the limit`:'',
              a.near?`${a.near.toLocaleString()} near`+(a.over?'':' the limit'):''].filter(Boolean).join(' · '));
      // with elements past the limit, the areas holding them, each once (the head's "in 3 areas"); else those near it
      const pastOnly=S.list.some(a=>a.over>0),rows=pastOnly?S.list.filter(a=>a.over>0):S.list,all=pastOnly?(S.past||0):S.total;
      // ONE AREA, ONE NAME (the mock: "Spline, mid-length"): rows that would read alike say where along the parts shown
      // they sit - "near one end", "a third along", "mid-length", "two thirds along", "near the far end"
      const said=a=>placeLine(a.patch)+'|'+(a.hint||''),seen={};rows.forEach(a=>{seen[said(a)]=(seen[said(a)]||0)+1;});
      let along=()=> '';
      if(rows.some(a=>seen[said(a)]>1)){const bb=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
        shown().forEach(en=>{const q=en.pd.getBounds();for(let k=0;k<6;k+=2){bb[k]=Math.min(bb[k],q[k]);bb[k+1]=Math.max(bb[k+1],q[k+1]);}});
        const ax=[0,1,2].sort((i,j)=>(bb[2*j+1]-bb[2*j])-(bb[2*i+1]-bb[2*i]))[0],lo=bb[2*ax],span=(bb[2*ax+1]-lo)||1;
        const W=['near one end','a third along','mid-length','two thirds along','near the far end'];
        along=a=>seen[said(a)]>1&&a.centre?W[Math.min(4,Math.max(0,Math.floor((a.centre[ax]-lo)/span*5)))]:'';}
      // ...and two that still read alike are numbered, the second "(2)": never one name for two places
      const nm={},kth={};rows.forEach(a=>{const w=said(a)+'|'+along(a);nm[w]=(nm[w]||0)+1;kth[a.index]=nm[w];});
      const where=a=>[a.hint,along(a)].filter(Boolean).join(', ')+(kth[a.index]>1?` (${kth[a.index]})`:'');
      return `<div class="v-areas" role="group" aria-label="Problem areas">`
        +rows.map((a,k)=>`<button class="v-area" type="button" data-index="${a.index}" aria-pressed="${a.index===selArea}" `
            +`title="${esc(['Go to area '+(a.index+1),count(a)].filter(Boolean).join(': '))}">`
          +`<span class="ar-i">${k+1}</span>`
          +`<span class="ar-p">${esc(placeLine(a.patch))}${where(a)?`<span class="ar-w"> · ${esc(where(a))}</span>`:''}</span>`
          +`<span class="ar-v">${esc(three3(m,a.worst))}</span></button>`).join('')
        +(all>rows.length?`<p class="ar-more">The ${rows.length} worst of ${all.toLocaleString('en-US')} areas</p>`:'')
        +`</div>`;}
    function wireAreas(){if(!legend)return;
      legend.querySelectorAll('.v-area').forEach(b=>{b.onclick=()=>goArea(Number(b.dataset.index));});
      const ob=legend.querySelector('.v-only');
      if(ob)ob.onclick=()=>{if(!activeMetric&&SHAPE)setMetric(SHAPE);setOnlyBad(!onlyBad);};}
    // what is on screen changed (a part hidden, shown or isolated; the up axis): the areas follow
    function refreshAreas(){const m=activeMetric||SHAPE;if(!m)return;
      const sig=m+'#'+shownSig();if(sig===areaSig)return;
      cancelFly();areaSet=buildAreas(m);areaSig=sig;selArea=-1;
      if(!areaSet.list.length&&onlyBad){onlyBad=false;paintFaces(m,curRp);}
      drawCard(m);
      rw.render();}
    onPartsPainted=refreshAreas;
    if(upSel)upSel.addEventListener('change',()=>{cancelFly();refreshAreas();});

    /* ONLY BAD CELLS: every face below 80% of the bar goes one flat grey, so the clusters stand
       out at full view; off, the scale's colours come back. A viewer's preference - nothing in
       the payload changes. */
    function setRgb(en,rgb){const mp=en.actor.getMapper();
      en.pd.getCellData().setScalars(vtk.Common.Core.vtkDataArray.newInstance(
        {name:'quality',values:rgb,numberOfComponents:3}));
      mp.setScalarModeToUseCellData();mp.setColorModeToDirectScalars();
      if(mp.setInterpolateScalarsBeforeMapping)mp.setInterpolateScalarsBeforeMapping(false);
      mp.setScalarVisibility(true);}
    // RESULT-4: while elements are chosen (a row past its limit, a bar of the spread) every other face sinks a
    // little toward the canvas, so the chosen ones stand out in their own colours
    const DIM=0.45;let BG=sceneBg.map(x=>x*255);
    const dimAt=(rgb,o)=>{for(let k=0;k<3;k++)rgb[o+k]=rgb[o+k]*(1-DIM)+BG[k]*DIM;};
    // (Settings may have changed the backdrop since the last paint: the faces sink toward the one on screen now)
    function paintFaces(m,rp){const cut=m?NEAR*M[m].limit:0;BG=sceneBg.map(x=>x*255);
      // RESULT-9: the walls by their layers while that view is on (every other face sinks)
      if(sel&&sel.colors){entries.forEach(en=>{const c=sel.colors.get(en);if(c){setRgb(en,c.slice());return;}
        const pc=en.actor.getProperty().getColor(),rgb=new Uint8Array(en.nCells*3);
        for(let i=0;i<en.nCells;i++){rgb[i*3]=pc[0]*255;rgb[i*3+1]=pc[1]*255;rgb[i*3+2]=pc[2]*255;dimAt(rgb,i*3);}
        setRgb(en,rgb);});return;}
      entries.forEach(en=>{const mp=en.actor.getMapper(),mk=sel?sel.mask.get(en):null;
        if(rp&&en.q[m]){
          const v=en.q[m],rgb=new Uint8Array(v.length*3);
          for(let i=0;i<v.length;i++){
            if(onlyBad&&!(v[i]>=cut)){rgb[i*3]=NEUTRAL[0];rgb[i*3+1]=NEUTRAL[1];rgb[i*3+2]=NEUTRAL[2];}
            else rp.color(v[i],rgb,i*3);
            if(sel&&!(mk&&mk[i]))dimAt(rgb,i*3);}
          setRgb(en,rgb);}
        else if(sel){const c=en.actor.getProperty().getColor(),rgb=new Uint8Array(en.nCells*3);
          for(let i=0;i<en.nCells;i++){rgb[i*3]=c[0]*255;rgb[i*3+1]=c[1]*255;rgb[i*3+2]=c[2]*255;
            if(!(mk&&mk[i]))dimAt(rgb,i*3);}
          setRgb(en,rgb);}
        else mp.setScalarVisibility(false);});}
    // a selection dims the rest toward the backdrop: when Settings changes the backdrop, the dimmed faces follow
    onTheme(host,()=>{if(activeMetric&&curRp&&sel){paintFaces(activeMetric,curRp);rw.render();}});
    function setOnlyBad(b){
      onlyBad=!!b&&!!activeMetric&&areaSet.list.length>0;
      if(activeMetric&&curRp){paintFaces(activeMetric,curRp);rw.render();}
      const bt=legend&&legend.querySelector('.v-only');
      if(bt)bt.setAttribute('aria-pressed',String(onlyBad));
      return onlyBad;}

    /* RESULT-4: THE WORST, GONE TO. A row past its limit (the Notes list) or a bar of the spread (the histogram
       under the scale) chooses elements: the mesh is coloured by that measure, the chosen drawn faces are outlined,
       the chosen elements no face shows (inside the volume; the worst stored with the result) are small rings over the
       view, everything else sinks a little, and the camera glides to frame them, keeping its bearing. The same row
       or bar again, or Esc, goes back: the colouring and the camera the user had. Nothing here changes the mesh. */
    const SEL_LINE=themeRgb('--part-cut',[0.886,0.878,0.831]),MAX_OUTLINED=20000;
    // RESULT-4: while a row of a limit the user typed is chosen, its measure's spread is that limit's (its line there)
    let ownSpread=null;
    // the limit is the user's: a typed limit's own spread, or a measure the worker coloured at the user's limit
    const yoursOf=(m,s)=>!!(ownSpread&&(s?ownSpread.s===s:ownSpread.m===m))||!!(m&&qf.metrics[m]&&qf.metrics[m].from==='your limit');
    const SPREAD=m=>(ownSpread&&ownSpread.m===m?ownSpread.s:null)||(m&&qf.metrics[m]&&qf.metrics[m].spread)||null;
    // RESULT-6: the most elements ringed one by one, and how far apart (px) two rings must be to read as two
    const RINGS_MAX=24,RING_APART=8;
    // ONE NUMBER (RESULT-4): the spread a measure stores, when it carries its count; its places past the limit as
    // the areas read them (turned over like every value here for a measure where lower is worse)
    const spreadOf=m=>{const s=SPREAD(m);return s&&typeof s.past==='number'?s:null;};
    const countedPlaces=m=>{const s=spreadOf(m);if(!s||!Array.isArray(s.worst))return null;
      return s.worst.filter(p=>Array.isArray(p)&&p.length>=4&&p.slice(0,4).every(Number.isFinite))
        .map(p=>({x:p[0],y:p[1],z:p[2],value:flip(m,p[3])}));};
    const flipNat=(m,x)=>M[m].low?M[m].best-x:x;
    const camNow=()=>({f:cam.getFocalPoint().slice(),p:cam.getPosition().slice()});
    function dropSel(){const s=sel;if(!s)return null;sel=null;
      if(s.actor){ren.removeActor(s.actor);s.actor.delete&&s.actor.delete();}
      if(s.release)s.release();if(s.svg)s.svg.remove();
      if(s.own){if(ownSpread&&ownSpread.md0)M[s.own]=ownSpread.md0;ownSpread=null;
        if(activeMetric===s.own&&legend){selecting=true;try{setMetric(s.own);setMetric(s.own);}finally{selecting=false;}}}
      return s;}
    function clearSel(){const s=dropSel();if(!s)return false;
      if(activeMetric!==s.prev.metric){selecting=true;try{setMetric(s.prev.metric);}finally{selecting=false;}}
      else paintFaces(activeMetric,curRp);
      const c=s.prev.cam,v=[c.p[0]-c.f[0],c.p[1]-c.f[1],c.p[2]-c.f[2]],d=Math.hypot(v[0],v[1],v[2])||1e-9;
      // (the usual zoom-out stop again once the view is back - or the user took the camera on the way)
      const tok=_selTok;
      flyTo(c.f,unit(v),d).then(()=>{if(tok===_selTok&&!sel)_selDist=0;});
      if(!pointing()&&!measuring)hintEl.textContent=activeMetric?HEAT_HINT:MOUSE_HINT;
      if(s.onState)s.onState(false);
      rw.render();return true;}
    /* RESULT-9: THE WALL LAYERS, WHERE. Each wall face in its layers' colour (LAYER_RGB), and the largest place with
       none - the faces without a layer that touch, by area - to frame. Built once. */
    let layerCache;
    const faceArea=(en,off,i)=>{const o=off[i],n=en.polys[o],P=en.pts,q0=en.polys[o+1]*3;let ax=0,ay=0,az=0;
      for(let j=2;j<n;j++){const q1=en.polys[o+j]*3,q2=en.polys[o+j+1]*3;
        const ux=P[q1]-P[q0],uy=P[q1+1]-P[q0+1],uz=P[q1+2]-P[q0+2],vx=P[q2]-P[q0],vy=P[q2+1]-P[q0+1],vz=P[q2+2]-P[q0+2];
        ax+=uy*vz-uz*vy;ay+=uz*vx-ux*vz;az+=ux*vy-uy*vx;}
      return 0.5*Math.hypot(ax,ay,az);};
    function layerSpec(){if(layerCache!==undefined)return layerCache;
      const withLay=entries.filter(en=>en.lay);
      if(!withLay.length)return (layerCache=null);
      const colors=new Map(),counts={none:0,fewer:0,all:0};let best=null;
      withLay.forEach(en=>{const a=en.lay,rgb=new Uint8Array(a.length*3),pc=en.actor.getProperty().getColor();
        for(let i=0;i<a.length;i++){const c=LAYER_RGB[a[i]];
          if(a[i]===0)counts.none++;else if(a[i]===1)counts.fewer++;else if(a[i]===2)counts.all++;
          if(c){rgb[i*3]=c[0];rgb[i*3+1]=c[1];rgb[i*3+2]=c[2];}
          else{rgb[i*3]=pc[0]*255;rgb[i*3+1]=pc[1]*255;rgb[i*3+2]=pc[2]*255;}}
        colors.set(en,rgb);
        // the faces without a layer that share a corner are one place (union-find over the patch's own points)
        const off=cellOffsets(en),par=new Int32Array(a.length).fill(-1),first=new Int32Array(en.pts.length/3).fill(-1);
        const find=i=>{while(par[i]!==i){par[i]=par[par[i]];i=par[i];}return i;};
        for(let i=0;i<a.length;i++){if(a[i]!==0)continue;par[i]=i;const o=off[i],n=en.polys[o];
          for(let j=1;j<=n;j++){const q=en.polys[o+j];
            if(first[q]<0)first[q]=i;else{const x=find(i),y=find(first[q]);if(x!==y)par[x]=y;}}}
        const area=new Map();
        for(let i=0;i<a.length;i++)if(a[i]===0){const r=find(i);area.set(r,(area.get(r)||0)+faceArea(en,off,i));}
        area.forEach((A,r)=>{if(!best||A>best.A)best={en,r,A,find};});});
      const mask=new Map();let bare=0;
      if(best){const a=best.en.lay,mk=new Uint8Array(a.length);
        for(let i=0;i<a.length;i++)if(a[i]===0&&best.find(i)===best.r){mk[i]=1;bare++;}
        mask.set(best.en,mk);}
      return (layerCache={colors,mask,bare,counts});}
    function select(spec,onState){
      spec=spec||{};
      if(sel&&spec.key&&sel.key===spec.key){clearSel();return false;}
      const prev=sel?sel.prev:{metric:activeMetric,cam:camNow()};
      const was=dropSel();if(was&&was.onState)was.onState(false);
      const m=spec.metric&&M[spec.metric]?spec.metric:null;
      // a typed limit's own spread: the histogram's line at the user's limit while this row is chosen
      // ...and the colours graded at that limit too, so the scale, the red and the line say one limit
      if(m&&spec.spread){const md0=M[m],L=Number(spec.ask&&spec.ask.limit);ownSpread={m,s:spec.spread,md0};
        if(Number.isFinite(L))M[m]={...md0,limit:md0.low?md0.best-L:L};
        if(activeMetric===m){selecting=true;try{setMetric(m);}finally{selecting=false;}}}
      if(m&&activeMetric!==m){selecting=true;try{setMetric(m);}finally{selecting=false;}}
      // RESULT-9: the walls by their layers - the measure's colouring (and its card) goes while they show
      const L=spec.layers?layerSpec():null;
      if(L&&activeMetric){selecting=true;try{setMetric(activeMetric);}finally{selecting=false;}}
      hideProbe();
      // past the row's own limit: a typed one when the row is the user's (a value at it, to one part in a million, is
      // inside it - the report's rule); the stored values of a lower-is-worse measure are turned over (flip)
      const askTest=a=>{const L=Number(a.limit),e=1e-5*Math.max(1,Math.abs(L));/* AT a limit: contracts/solver_limits.AT_PART */
        return M[m].low?(v=>flipNat(m,v)<L-e):a.op==='>='?(v=>v<L-e):(v=>v>L+e);};
      const test=spec.test||(m&&spec.ask?askTest(spec.ask):m?(v=>v>M[m].limit):null);
      const mask=new Map(),box=[Infinity,-Infinity,Infinity,-Infinity,Infinity,-Infinity];
      const grow=p=>{for(let k=0;k<3;k++){box[2*k]=Math.min(box[2*k],p[k]);box[2*k+1]=Math.max(box[2*k+1],p[k]);}};
      let faces=0;
      if(m&&test)shown().forEach(en=>{const v=en.q[m];if(!v)return;let mk=null;
        for(let i=0;i<v.length;i++)if(test(v[i])){if(!mk)mk=new Uint8Array(v.length);mk[i]=1;faces++;grow(cellCenter(en,i));}
        if(mk)mask.set(en,mk);});
      if(L)L.mask.forEach((mk,en)=>{mask.set(en,mk);for(let i=0;i<mk.length;i++)if(mk[i]){faces++;grow(cellCenter(en,i));}});
      // the elements stored with the result (worst first): those of a row, or those of the bar's range
      let pts=(spec.places&&spec.places.worst)||(m&&SPREAD(m)?SPREAD(m).worst:null)||[];
      if(spec.pointTest)pts=pts.filter(spec.pointTest);
      pts=pts.filter(p=>Array.isArray(p)&&p.length>=3&&p.slice(0,3).every(Number.isFinite));
      pts.forEach(grow);
      // an opening's ring is its own size on the mesh (world units), and the frame holds all of it
      const ringR=spec.ring>0?spec.ring:0;
      if(ringR)pts.forEach(p=>{grow([p[0]-ringR,p[1]-ringR,p[2]-ringR]);grow([p[0]+ringR,p[1]+ringR,p[2]+ringR]);});
      // the outline: each chosen face's own edges, a line strip per face
      const lp=[],ll=[];let outlined=0;
      mask.forEach((mk,en)=>{const off=cellOffsets(en);
        for(let i=0;i<mk.length&&outlined<MAX_OUTLINED;i++){if(!mk[i])continue;
          const o=off[i],n=en.polys[o],base=lp.length/3;
          for(let j=1;j<=n;j++){const q=en.polys[o+j]*3;lp.push(en.pts[q],en.pts[q+1],en.pts[q+2]);
            grow([en.pts[q],en.pts[q+1],en.pts[q+2]]);}
          ll.push(n+1);for(let j=0;j<n;j++)ll.push(base+j);ll.push(base);outlined++;}});
      let actor=null;
      if(outlined){const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
        pd.getPoints().setData(Float32Array.from(lp),3);pd.getLines().setData(Uint32Array.from(ll));
        const mp=vtk.Rendering.Core.vtkMapper.newInstance();mp.setInputData(pd);
        if(mp.setRelativeCoincidentTopologyLineOffsetParameters)mp.setRelativeCoincidentTopologyLineOffsetParameters(-2,-6);
        if(mp.setResolveCoincidentTopology)mp.setResolveCoincidentTopology(1);
        actor=vtk.Rendering.Core.vtkActor.newInstance();actor.setMapper(mp);actor.setPickable(false);
        const pr=actor.getProperty();pr.setColor(SEL_LINE[0],SEL_LINE[1],SEL_LINE[2]);pr.setLineWidth(2);pr.setLighting(false);
        ren.addActor(actor);}
      // the elements no drawn face holds: a small ring each, over the view - RESULT-6: only while rings help find them
      // (RINGS_MAX at most, not piled on one another where the view lands); past that the outlines and the dimmed
      // rest carry them - or, where no face of theirs is outlined (a solver's check), the RINGS_MAX worst are ringed
      // (the places come worst first) - and the hint, the card and the problem areas still say the full count
      let svg=null,release=null;
      const rp=ringR?pts:pts.length<=RINGS_MAX?pts:outlined?[]:pts.slice(0,RINGS_MAX);
      if(rp.length){svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
        svg.setAttribute('class','v-selpts');svg.setAttribute('aria-hidden','true');
        svg.innerHTML=rp.map(()=>`<circle r="4"${ringR?' class="v-ring"':''}/>`).join('');host.appendChild(svg);
        const cs=svg.children;
        release=overlay.each((aspect,rect)=>{const xy=[];for(let i=0;i<rp.length;i++){const c=cs[i];
          const nd=ren.worldToNormalizedDisplay(rp[i][0],rp[i][1],rp[i][2],aspect);
          if(!(nd[2]>0&&nd[2]<1)){c.setAttribute('visibility','hidden');continue;}
          const x=nd[0]*rect.width,y=(1-nd[1])*rect.height;xy.push([x,y]);
          c.setAttribute('visibility','visible');c.setAttribute('cx',x);c.setAttribute('cy',y);
          if(ringR)c.setAttribute('r',Math.max(8,ringR*rect.height/(2*camDist()*tanHalf())).toFixed(1));}
          if(ringR)return;              // (an opening's ring is drawn at its own size: always shown)
          // piled up (most rings within a ring's width of another): a blob finds nothing - the outlines carry it
          // (with no outline the rings are the only mark, and stay)
          if(!outlined)return;
          let near=0;for(let i=0;i<xy.length;i++)for(let j=0;j<xy.length;j++)
            if(i!==j&&Math.hypot(xy[i][0]-xy[j][0],xy[i][1]-xy[j][1])<RING_APART){near++;break;}
          svg.style.visibility=xy.length>1&&near*2>xy.length?'hidden':'';});}
      sel={key:spec.key||null,metric:m,mask,faces,outlined,points:pts.length,pts,actor,svg,release,prev,onState:onState||null,
           words:spec.words||'',colors:L?L.colors:null,ring:ringR,own:m&&spec.spread?m:null};
      paintFaces(activeMetric,curRp);
      // fewer ringed than counted (no face of theirs outlined): the hint says the rings are only the worst
      // (no number: elements stacked one behind another share a ring on screen - dev 14 Dec, "24" said, 12 seen)
      const fewer=!ringR&&rp.length&&rp.length<pts.length?'the worst ringed':'';
      // (each part whole on its line: a long hint wraps between the parts, never inside one)
      if(!pointing()&&!measuring)hintEl.replaceChildren(...[spec.words||'',fewer,'Esc to go back'].filter(Boolean)
        .flatMap((t,i)=>{const e=document.createElement('span');e.className='v-hp';e.textContent=t;return i?[' · ',e]:[e];}));
      if(onState)onState(true);
      // the glide: the chosen places framed, from the bearing the user has - inside the part of the canvas the
      // measure's card does not cover, so the chosen elements are never under it
      if(box[0]<=box[1]){const c=[(box[0]+box[1])/2,(box[2]+box[3])/2,(box[4]+box[5])/2];
        const r=Math.max(0.5*Math.hypot(box[1]-box[0],box[3]-box[2],box[5]-box[4]),4*faceTyp(shown()));
        const f=cam.getFocalPoint(),p=cam.getPosition(),v=offUp(unit([p[0]-f[0],p[1]-f[1],p[2]-f[2]]));
        const W=host.clientWidth||800,H=host.clientHeight||600,F=freeRect(),t=tanHalf();
        // the places' reach fits half the free box's shorter side, with a quarter to spare
        const need=1.25*r*H/(t*Math.max(40,Math.min(F.w,F.h)));
        // RESULT-6: as far out as that needs - never held closer by the zoom-out stop, so no chosen element is past an edge
        _selTok++;_selDist=need*1.001;
        const rg=capRange(),d=Math.max(rg[0],Math.min(rg[1],need));
        // the camera turns about the places (the orbit stays on them) and the view slides so their middle lands in
        // the free box's middle, not the canvas's: a lens shift, which the pan clamp never pulls back
        const nx=(F.x+F.w/2)/(W/2)-1,ny=1-(F.y+F.h/2)/(H/2);
        flyTo(c,v,d,[-nx,-ny]);}
      rw.render();
      return true;}
    /* the part of the canvas (host px) the measure's card leaves free: the larger clear strip beside, above or below
       it, less the tools along the top and the hint along the foot */
    function freeRect(){const W=host.clientWidth||800,H=host.clientHeight||600;let F={x:0,y:0,w:W,h:H};
      const lg=keyEl&&keyEl.getBoundingClientRect(),hr=host.getBoundingClientRect();
      if(lg&&lg.width&&lg.height){const L={x:lg.left-hr.left,y:lg.top-hr.top,w:lg.width,h:lg.height},g=8;
        const strips=[{x:0,y:0,w:L.x-g,h:H},{x:L.x+L.w+g,y:0,w:W-L.x-L.w-g,h:H},
                      {x:0,y:0,w:W,h:L.y-g},{x:0,y:L.y+L.h+g,w:W,h:H-L.y-L.h-g}];
        F=strips.reduce((a,b)=>Math.min(b.w,b.h)>Math.min(a.w,a.h)?b:a,{x:0,y:0,w:0,h:0});}
      const top=F.y<70?70-F.y:0,foot=F.y+F.h>H-34?F.y+F.h-(H-34):0;
      return {x:F.x+10,y:F.y+top,w:Math.max(40,F.w-20),h:Math.max(40,F.h-top-foot)};}
    document.addEventListener('keydown',function onEsc(e){
      if(!document.body.contains(host)){document.removeEventListener('keydown',onEsc);return;}
      if(e.key!=='Escape'||!sel||!host.offsetParent)return;
      clearSel();});

    /* THE SPREAD under the scale: a bar per band of the measure, best on the left, the limit one line, the part of
       a bar past the limit in the warning colour, and one line of words. A bar chooses its elements. */
    const natFmt=(m,x)=>fmt(m,flipNat(m,x));
    function histWords(s,m){const noun=String(s.noun||NOUN);
      return `${(s.n-s.past).toLocaleString('en-US')} of ${s.n.toLocaleString('en-US')} ${noun}${s.n===1?'':'s'} within ${yoursOf(m,s)?'your':'the'} limit`
        +(s.measured_on==='surface'?' (on the surface)':'');}
    function binWords(m,s,i){const c=s.counts[i],noun=String(s.noun||NOUN),last=i===s.counts.length-1;
      return `${c.toLocaleString('en-US')} ${noun}${c===1?'':'s'} `
        +(last&&s.open_top?`${M[m].low?'at':'from'} ${natFmt(m,s.edges[i])} ${M[m].low?'or under':'and up'}`
                          :`from ${natFmt(m,s.edges[i])} to ${natFmt(m,s.edges[i+1])}`);}
    function histHtml(m){const s=SPREAD(m);if(!s||!Array.isArray(s.counts)||!s.counts.length)return '';
      const md=M[m],nb=s.counts.length,mx=Math.max(...s.counts)||1,E=s.edges||[];
      // every element at one value (a mesh of perfect cubes) has no spread to draw: the words alone
      if(nb<2||E.length!==nb+1)return `<div class="v-hist rc-hist"><p class="hw">${esc(histWords(s,m))}</p></div>`;
      const e0=E[0],e1=E[nb],mn=Math.min(e0,e1),mxE=Math.max(e0,e1),limN=flipNat(m,md.limit);
      const unit01=!!md.low&&md.best===1&&mn>=0&&mxE<=1;
      const lo=unit01?0:Math.min(mn,limN),hi=unit01?1:Math.max(mxE,limN),span=(hi-lo)||1,pc=x=>100*(x-lo)/span;
      const band=i=>{const c=flipNat(m,(E[i]+E[i+1])/2);
        return (s.past_counts&&s.past_counts[i]>0)||c>=md.limit?'past':c>=NEAR*md.limit?'near':'in';};
      const nat=x=>{const u=md.unit||'';return (u==='°'?x.toFixed(0):String(Number(x.toPrecision(3))))+u;};
      const bars=s.counts.map((c,i)=>{const h=c?Math.max(8,100*Math.sqrt(c/mx)):0;
        return `<button type="button" class="hb ${band(i)}" data-i="${i}" style="height:${h.toFixed(1)}%"${c?'':' disabled'} aria-pressed="false" `
          +`title="${esc(binWords(m,s,i))}" aria-label="${esc(binWords(m,s,i))}"></button>`;}).join('');
      return `<div class="v-hist rc-hist" role="group" aria-label="How the ${esc(md.label)} is spread">`
        +`<div class="rc-bars"><div class="hbars${e0>e1?' rev':''}" style="left:${pc(mn).toFixed(2)}%;width:${(pc(mxE)-pc(mn)).toFixed(2)}%">${bars}</div>`
        +`<span class="hl" style="left:${pc(limN).toFixed(2)}%" aria-hidden="true"></span></div>`
        +`<div class="rc-axis"><span>${esc(nat(lo))}</span><span>limit ${esc(fmtValue(limN,(md.unit||'').trim()))}</span><span>${esc(nat(hi))}${unit01?' ideal':''}</span></div>`
        // a pressed bar says what it holds here
        +`<p class="hw" aria-live="polite"></p></div>`;}
    // a number to three figures, as the card says its worst ("0.153", "4.2", "171°")
    const three3=(m,v)=>{const u=M[m].unit||'',x=flip(m,v);return (u==='°'?x.toFixed(1):x.toPrecision(3))+u;};
    function drawCard(m){const sh=document.getElementById('v-shape-'+job);
      if(legend){legend.remove();legend=null;}
      if(!sh)return;
      if(!m||!M[m]){sh.hidden=true;return;}
      const md=M[m],SPD=spreadOf(m);
      const n=SPD?SPD.past:(md.n_over||0),noun=String((SPD&&SPD.noun)||NOUN);
      legend=document.createElement('div');legend.className='rp-card';
      legend.innerHTML=`<h3 class="rp-h">${m===SHAPE&&NOUN==='element'?'Element shape':esc(md.label.charAt(0).toUpperCase()+md.label.slice(1))}</h3>`
        +(md.sizeOnly?'':`<div class="rc-big"><b>${esc(three3(m,md.max||0))}</b><span>${md.low?'worst':'max'} · limit ${esc(fmtValue(flip(m,md.limit),(M[m].unit||'').trim()))}</span></div>`)
        +histHtml(m)
        // the count in the mock's words ("18 elements under the limit"); the same number as the Notes row and the hint
        +(md.sizeOnly?'':`<div class="rc-count">`
          +(n?`<span class="rc-over">${n.toLocaleString('en-US')} ${esc(noun)}${n===1?'':'s'} ${pastWord(m)} ${yoursOf(m)?'your':'the'} limit</span>`
             :`<span class="rc-none">None ${pastWord(m)} ${yoursOf(m)?'your':'the'} limit</span>`)
          +(areaSet.list.length?`<button class="v-only" type="button" aria-pressed="${onlyBad}" `
            +`title="Grey out every ${NOUN} ${md.low?'above':'below'} ${esc(fmt(m,NEAR*md.limit))} (80% of the way to the limit)">Only bad cells</button>`:'')
          +`</div>`)
        +areasHtml(m);
      sh.replaceChildren(legend);sh.hidden=false;
      wireAreas();wireHist(m);}
    function selectBar(m,i){const s=SPREAD(m);if(!s||!s.counts[i])return false;
      const nb=s.counts.length,a=flipNat(m,s.edges[i]),b=flipNat(m,s.edges[i+1]);
      const inBin=w=>(i===0||w>a)&&(i===nb-1||w<=b);
      const words=binWords(m,s,i);
      return select({key:`bar:${m}:${i}`,metric:m,test:inBin,pointTest:p=>inBin(flipNat(m,p[3])),words},on=>{
        if(!legend)return;
        legend.querySelectorAll('.v-hist .hb').forEach(x=>x.setAttribute('aria-pressed',String(on&&Number(x.dataset.i)===i)));
        const hw=legend.querySelector('.v-hist .hw');if(!hw)return;
        if(!on){hw.textContent=legend.querySelector('.hb')?'':histWords(s,m);return;}
        const shown=sel?sel.faces+sel.points:0;
        hw.textContent=words+(shown<s.counts[i]?` · ${shown.toLocaleString('en-US')} shown`:'');});}
    function wireHist(m){if(!legend)return;
      legend.querySelectorAll('.v-hist .hb').forEach(b=>{b.onclick=()=>selectBar(m,Number(b.dataset.i));});}

    function setMetric(m){
      if(m===activeMetric)m=null;
      // another measure chosen while elements are chosen: the choice goes (the camera stays where it is)
      if(sel&&!selecting){const s=dropSel();if(s.onState)s.onState(false);}
      cancelFly();
      activeMetric=m;onlyBad=false;selArea=-1;
      const rp=m?ramp(m):null;curRp=rp;
      paintFaces(m,rp);
      if(sectionRepaint)sectionRepaint();
      if(keyEl){keyEl.remove();keyEl=null;}
      hideProbe();
      const cm=m||SHAPE;
      areaSet=cm?buildAreas(cm):{list:[],total:0,offScreen:false};
      areaSig=cm?cm+'#'+shownSig():'';
      // the edges darken while the faces carry the data, so every cell still reads, and are handed
      // back through the parts panel when it is switched off, so a selected part keeps its
      // selection edge
      edgeCol=rp?_EDGE_HEAT:_EDGE;
      if(repaintParts)repaintParts();
      else entries.forEach(en=>{en.actor.getProperty().setEdgeColor(edgeCol[0],edgeCol[1],edgeCol[2]);});
      const ks=rp?keySpec(m,rp):null;
      if(rp){const md=M[m];
        // the colour key: an instrument scale upright on the canvas, the limit a tick with its value; its ends are the
        // panel's spread's own (keySpec), its name and numbers the panel's card
        keyEl=document.createElement('div');keyEl.className='v-legend v-key';
        keyEl.setAttribute('aria-label',`Colour key: ${md.label}`);
        keyEl.innerHTML=`<span class="scale"><span class="ticks">`
            // (an end gives way to a limit sitting on it: the limit's words say that number)
            +(ks.limIn&&ks.limFrac>0.9?'':`<span style="bottom:100%">${esc(ks.top)}</span>`)
            +(ks.limIn?`<span class="lim" style="bottom:${ks.limPct}">${esc(ks.lim)}</span>`:'')
            +(ks.limIn&&ks.limFrac<0.1?'':`<span style="bottom:0">${esc(ks.foot)}</span>`)+`</span>`
          +`<span class="bar" style="background:${ks.css}">${ks.limIn?`<i style="bottom:${ks.limPct}"></i>`:''}</span></span>`;
        // a press or a scroll on the scale is not the start of an orbit or a zoom
        shield(keyEl);
        host.appendChild(keyEl);}
      drawCard(cm);
      if(!pointing()&&!measuring)hintEl.textContent=rp?HEAT_HINT:MOUSE_HINT;
      // the colour bar a snapshot can carry: the same name, stops and limit as the one on screen
      barSpec=rp?{label:M[m].label.replace(/^./,c=>c.toUpperCase()),stops:ks.stops,
        ticks:[[1,ks.top]].concat(ks.limIn?[[ks.limFrac,ks.lim+' limit',true]]:[])
          .concat([[0,ks.foot]])}:null;
      if(onMetric)onMetric(m);
      document.querySelectorAll(`#v-heatctl-${job} a`).forEach(c=>{
        const on=c.dataset.metric===m;c.classList.toggle('on',on);c.setAttribute('aria-pressed',String(on));});
      rw.render();}

    // the one control: a plain line on the canvas, one word per measure that has a field
    if(avail.length){
      const ctl=document.createElement('div');ctl.className='v-heatctl';ctl.id='v-heatctl-'+job;
      // tabindex: a link with no href is never a Tab stop; Enter and Space work it (main.js, role="button")
      ctl.innerHTML='Colour by '+avail.map(m=>
        `<a data-metric="${m}" role="button" tabindex="0" aria-pressed="false">${esc(M[m].label)}</a>`).join('');
      ctl.querySelectorAll('a').forEach(a=>{a.onclick=()=>setMetric(a.dataset.metric);});
      shield(ctl);host.appendChild(ctl);}
    if(SHAPE){areaSet=buildAreas(SHAPE);areaSig=SHAPE+'#'+shownSig();drawCard(SHAPE);}

    /* CLICK TO EXPLAIN. A click on a coloured face says what its number is, whether it clears
       the gate's bar, what the cell behind it is, and the likely reason - then offers to mark
       the spot, which is the existing dispute path: the reviewer re-inspects there and the mesh
       is rebuilt. The reason is a reading of the cell's shape and place, and says "likely". */
    function why(cf,role){
      const at=/inlet|outlet|port/i.test(role||'')?'at an opening, ':'';
      if(cf>6)return at+'cells are split where a finer size meets a coarser one, and the split cells sit at an angle';
      if(cf===5)return at+'a thin wall-layer cell squeezed where the surface bends';
      if(cf===6)return at+'a cell bent while it was fitted to the curved surface here';
      return at+'an oddly shaped cell';}
    function probeActs(){
      probeEl.innerHTML+=`<div class="acts"><button class="v-btn" data-a="close">Close</button></div>`;
      probeEl.querySelector('[data-a=close]').onclick=hideProbe;
      shield(probeEl);                 // a press on the card is not the start of an orbit
      host.appendChild(probeEl);}
    function showProbe(en,cid){
      hideProbe();
      const role=((surf.patches||[]).find(p=>p.name===en.patch)||{}).type||'';
      const cf=en.cellFaces?en.cellFaces[cid]:null;
      const have=avail.filter(m=>en.q[m]&&Number.isFinite(en.q[m][cid]));
      const over=have.filter(m=>en.q[m][cid]>M[m].limit);
      lastProbe={patch:en.patch,cell:cid,cellFaces:cf,over,
                 values:Object.fromEntries(have.map(m=>[m,flip(m,en.q[m][cid])]))};
      const rows=have.map(m=>probeRow(m,en.q[m][cid])).join('');
      probeEl=document.createElement('div');probeEl.className='v-probe';
      probeEl.innerHTML=`<div class="pk">On ${esc(placeWords(en.patch))}</div>`
        +`<div class="pr-rows">${rows}</div>`
        +(over.length&&cf!=null?`<div class="why">likely: ${esc(why(cf,role))}</div>`:'');
      probeActs();}
    // one reading: what it is, its value, and where it sits against the gate's bar
    function probeRow(m,v){const md=M[m],bad=v>md.limit;
      return `<div class="pr"><span class="pr-k">${esc(md.label)}</span><span class="pr-v">${esc(fmt(m,v))}</span>`
        +(Number.isFinite(md.limit)?`<span class="pr-s ${bad?'over':'ok'}">${bad?pastWord(m):insideWord(m)} the ${esc(fmt(m,md.limit))} limit</span>`:'<span class="pr-s"></span>')+'</div>';}
    host.addEventListener('pointerup',e=>{
      if(pointing()||measuring||!activeMetric||!downXY)return;
      if(e.target&&e.target.closest&&e.target.closest(ON_CANVAS_UI))return;
      if(Math.hypot(e.clientX-downXY[0],e.clientY-downXY[1])>6)return;
      pickCell(e,(en,cid)=>showProbe(en,cid));},true);

    /* support/debug hook - lets the browser tier drive the heatmap without pixel picking; the demo
       recorder clicks the real buttons. `extras` counts what is drawn besides the mesh's own parts
       and the user's marks: the heatmap draws nothing on top of the mesh, so it stays 0.
       areas() is the problem-area list on screen (index i is the button with data-index i, shown
       as number i+1); goArea(i) glides there and resolves true when the camera lands (false when a
       drag, wheel, Fit or another area took it first); only(b) sets "Only bad cells". */
    const areaOut=a=>({index:a.index,patch:a.patch,hint:a.hint,over:a.over,near:a.near,worst:a.worst,
                       centre:a.centre.slice(),radius:a.radius,cellSize:a.size});
    // the section's elements in the same colours: an element's own figure on the same ramp (turned over as the skin's)
    heatTet=()=>{if(!activeMetric||!curRp)return null;const m=activeMetric,md=M[m],rp=curRp;
      return {key:m,color:(v,out,o)=>rp.color(md.low?md.best-v:v,out,o)};};
    window._vdbg[job+':heat']={metrics:avail,set:setMetric,active:()=>activeMetric,
      // the shape card's count and its areas past the limit, for the panel's head (null with no shape measure)
      shape:()=>{if(!SHAPE)return null;const SPD=spreadOf(SHAPE),S=buildAreas(SHAPE);
        return {n:SPD?SPD.past:(M[SHAPE].n_over||0),areas:S.past||0,
                noun:String((SPD&&SPD.noun)||NOUN)};},
      areas:()=>areaSet.list.map(areaOut),totalAreas:()=>areaSet.total,goArea:i=>goArea(i),
      selected:()=>selArea,only:b=>setOnlyBad(b===undefined?!onlyBad:b),onlyBad:()=>onlyBad,
      flying:()=>!!fly,focal:()=>cam.getFocalPoint().slice(),dist:()=>camDist(),
      // how many CSS pixels area i's typical face spans at the camera's distance now
      cellPx:i=>{const a=areaSet.list[i];if(!a)return null;
        return a.size*(host.clientHeight||600)/(2*camDist()*tanHalf());},
      probe:(patch,cid)=>{const en=entries.find(t=>t.patch===patch);if(en)showProbe(en,cid);return lastProbe;},
      // RESULT-4: choose elements as a row past its limit does ({key, metric, places, words}); the same key
      // again, or clear(), goes back. selection(): what is chosen; spread(m): the bars stored with the result
      select:(spec,onState)=>select(spec,onState),clear:()=>clearSel(),selectBar:(m,i)=>selectBar(m,i),
      selection:()=>sel?{key:sel.key,metric:sel.metric,faces:sel.faces,outlined:sel.outlined,points:sel.points,
                          words:sel.words,layers:!!sel.colors,ring:sel.ring||0,
                          rings:sel.svg&&!sel.svg.style.visibility?sel.svg.children.length:0,
                          ringPx:sel.svg&&sel.svg.firstChild?Number(sel.svg.firstChild.getAttribute('r')):null}:null,
      // RESULT-9: the walls' layers face by face ({counts by kind, bare: faces of the largest place with none}), or null
      layers:()=>{const L=layerSpec();return L?{counts:{...L.counts},bare:L.bare}:null;},
      spread:m=>SPREAD(m),
      // the chosen elements' box on screen and the card's (host px), to check the one never covers the other
      selBox:()=>{if(!sel)return null;const W=host.clientWidth,H=host.clientHeight,b=[Infinity,Infinity,-Infinity,-Infinity];
        const put=(x,y,z)=>{const nd=ren.worldToNormalizedDisplay(x,y,z,W/H);const px=nd[0]*W,py=(1-nd[1])*H;
          b[0]=Math.min(b[0],px);b[1]=Math.min(b[1],py);b[2]=Math.max(b[2],px);b[3]=Math.max(b[3],py);};
        sel.mask.forEach((mk,en)=>{const off=cellOffsets(en);for(let i=0;i<mk.length;i++){if(!mk[i])continue;
          const o=off[i],n=en.polys[o];for(let j=1;j<=n;j++){const q=en.polys[o+j]*3;put(en.pts[q],en.pts[q+1],en.pts[q+2]);}}});
        (sel.pts||[]).forEach(p=>put(p[0],p[1],p[2]));
        return b[0]<=b[2]?{x0:b[0],y0:b[1],x1:b[2],y1:b[3],W,H}:null;},
      free:()=>freeRect(),
      cardBox:()=>{if(!keyEl)return null;const l=keyEl.getBoundingClientRect(),h=host.getBoundingClientRect();
        return {x0:l.left-h.left,y0:l.top-h.top,x1:l.right-h.left,y1:l.bottom-h.top};},
      last:()=>lastProbe,legend:()=>!!keyEl,card:()=>!!legend,
      extras:()=>ren.getActors().filter(a=>!entries.some(en=>en.actor===a)
        &&!(chg&&chg.owns(a))).length,
      edges:()=>{const pp=entries[0].actor.getProperty();return {on:!!pp.getEdgeVisibility(),color:pp.getEdgeColor()};},
      colorOf:(patch,cid)=>{const en=entries.find(t=>t.patch===patch);if(!en)return null;
        const sc=en.pd.getCellData().getScalars();if(!sc||!en.actor.getMapper().getScalarVisibility())return null;
        const a=sc.getData();return [a[cid*3],a[cid*3+1],a[cid*3+2]];}};
    heatApi={metrics:avail.map(m=>[m,String(M[m].label||m).replace(/^./,c=>c.toUpperCase())]),set:setMetric};
  })();

  /* THE TOOLBAR. View, Section, Parts, Measure and Snapshot each open one small overlay over the
     canvas (viewer/toolbar.js draws and opens them); what each one does to the scene is here. */
  (function tools(){
    tb=bindToolbar(host,{
      onOpen:(k,byKey)=>{
        if(k==='measure')setMeasuring(true);
        if(k==='snapshot')snapRow.hidden=!barSpec;
        // the search box takes the typing at once; elsewhere focus follows only the keyboard
        if(k==='parts'){const q=document.getElementById('v-parts-q-'+job);if(q)q.focus();}
        else if(byKey){const f=host.querySelector(`.v-ov[data-tool="${k}"] button,.v-ov[data-tool="${k}"] input`);if(f)f.focus();}},
      onClose:k=>{if(k==='measure')setMeasuring(false);}});
    const ov=k=>host.querySelector(`.v-ov[data-tool="${k}"]`);

    /* VIEW: fit, the set views, which way is up, the camera, the axes. F fits from anywhere on
       the page that is not a text box, while this viewer is the one on screen. */
    ov('view').querySelectorAll('.vo-item[data-view]').forEach(b=>{
      b.onclick=()=>{presetView(cam,(upSel&&upSel.value)||'+z',b.dataset.view);fit();};});
    bindSeg(ov('view'),'camera',v=>{cam.setParallelProjection(v==='flat');frameCam();clampCam();ren.resetCameraClippingRange();rw.render();});
    bindSeg(ov('view'),'axes',v=>{axesOn=v==='on';if(axesEl)axesEl.style.display=axesOn?'':'none';});
    const onKey=e=>{
      if(!document.body.contains(host)){document.removeEventListener('keydown',onKey);return;}
      if(e.key!=='f'&&e.key!=='F')return;
      if(e.ctrlKey||e.metaKey||e.altKey||e.defaultPrevented)return;
      const t=e.target;
      if(t&&(t.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)))return;
      if(!host.offsetParent)return;          // hidden behind another result
      e.preventDefault();fit();};
    document.addEventListener('keydown',onKey);

    /* SECTION: a plane across X, Y or Z cuts the part away on one side, so the inside reads;
       the line where it cuts is drawn on the part. The mesh itself is never changed.
       AN FEA SOLID (Areen, 15 Dec) is cut through its ELEMENTS, as ANSA and Abaqus do: every element whose centre is
       on the kept side stays whole, and the faces where kept elements meet cut-away ones fill the plane with real
       element shapes (edges drawn), so the elements across a wall can be counted; "Colour by" colours them. The
       elements are read once, the first time Section is turned on; until they are here, and for a surface-only
       mesh (a shell, a surface), the surface is clipped as before. */
    const cut={on:false,axis:'x',at:0.5,flip:false,lines:[]};
    const cutOn=document.getElementById('v-cut-on-'+job),cutAt=document.getElementById('v-cut-at-'+job);
    const CUT_LINE=themeRgb('--part-cut',[0.886,0.878,0.831]);
    let cutQueued=false;
    const VOL=!!(surf.section&&surf.section.volume);
    const vs={state:VOL?'idle':'none',vol:null,buf:null,skin:null,inner:null,polysS:null,polysC:null,nSkin:0,nCut:0,ms:0};
    function loadVol(){if(vs.state!=='idle')return;vs.state='loading';
      fetch(`/api/v1/simulation/${job}/section.bin`,{headers:headers()})
        .then(r=>{if(!r.ok)throw new Error('section '+r.status);return r.arrayBuffer();})
        .then(b=>{vs.vol=readSection(b);
          // the elements' sizes come in the mesh's own unit: the colours and the legend are in mm
          const sz=vs.vol.values.size;if(sz&&units==='m')for(let i=0;i<sz.length;i++)sz[i]*=1000;
          vs.state='ready';applyCut();})
        .catch(err=>{console.warn('section view: the elements could not be read',err);vs.state='none';applyCut();});}
    function volActor(edges){const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
      pd.getPoints().setData(vs.vol.pts,3);
      const mp=vtk.Rendering.Core.vtkMapper.newInstance();mp.setInputData(pd);
      const ac=vtk.Rendering.Core.vtkActor.newInstance();ac.setMapper(mp);ac.setPickable(false);
      const pr=ac.getProperty();pr.setEdgeVisibility(edges);pr.setEdgeColor(edgeCol[0],edgeCol[1],edgeCol[2]);
      pr.setLineWidth(1);pr.setAmbient(_AMB);pr.setDiffuse(_DIF);pr.setSpecular(_SPEC);pr.setSpecularPower(28);
      if(pr.setBackfaceCulling)pr.setBackfaceCulling(false);
      return {ac,pd};}
    function colourVol(a,n,tetOf,patchOf,ht,vals,cutRgb){const rgb=new Uint8Array(Math.max(3,n*3));
      const byName={};entries.forEach(en=>{byName[en.patch]=en;});
      const pc=vs.vol.patches.map(nm=>{const en=byName[nm];const c=en?en.actor.getProperty().getColor():cutRgb;
        return [c[0]*255,c[1]*255,c[2]*255];});
      for(let i=0;i<n;i++){
        if(vals){ht.color(vals[tetOf[i]],rgb,i*3);continue;}
        const c=patchOf&&patchOf[i]>=0&&pc[patchOf[i]]?pc[patchOf[i]]:[cutRgb[0]*255,cutRgb[1]*255,cutRgb[2]*255];
        rgb[i*3]=c[0];rgb[i*3+1]=c[1];rgb[i*3+2]=c[2];}
      a.pd.getCellData().setScalars(vtk.Common.Core.vtkDataArray.newInstance({name:'section',values:rgb,numberOfComponents:3}));
      const mp=a.ac.getMapper();mp.setScalarModeToUseCellData();mp.setColorModeToDirectScalars();mp.setScalarVisibility(true);}
    function drawVol(){
      const t0=performance.now(),v=vs.vol,k={x:0,y:1,z:2}[cut.axis],lo=_bs[2*k],hi=_bs[2*k+1],at=lo+(hi-lo)*cut.at;
      const shownArr=v.patches.map(nm=>patchShown?patchShown(nm):true);
      const out=crinkle(v,k,at,cut.flip,p=>p<0||shownArr[p]!==false,vs.buf);vs.buf=out;
      vs.polysS=polysOf(out.skinTri,out.nSkin,vs.polysS);vs.polysC=polysOf(out.cutTri,out.nCut,vs.polysC);
      vs.skin.pd.getPolys().setData(vs.polysS.subarray(0,out.nSkin*4));
      vs.inner.pd.getPolys().setData(vs.polysC.subarray(0,out.nCut*4));
      const ht=heatTet?heatTet():null,vals=ht?v.values[ht.key]||null:null;
      // the plane's own faces a step lighter than the part, so the cut reads as a cut
      const base=entries.length?entries[0].actor.getProperty().getColor():[0.6,0.6,0.6];
      const cutRgb=base.map(c=>c*0.72+0.28);
      colourVol(vs.skin,out.nSkin,out.skinTet,out.skinPatch,ht,vals,cutRgb);
      colourVol(vs.inner,out.nCut,out.cutTet,null,ht,vals,cutRgb);
      vs.skin.ac.getProperty().setEdgeVisibility(surfaceMode!=='solid');
      [vs.skin,vs.inner].forEach(a=>{a.ac.getProperty().setEdgeColor(edgeCol[0],edgeCol[1],edgeCol[2]);a.pd.modified();});
      vs.nSkin=out.nSkin;vs.nCut=out.nCut;vs.ms=performance.now()-t0;}
    sectionRepaint=()=>{if(volCut&&vs.vol)drawVol();};
    function applyCut(){
      cutQueued=false;
      if(cut.on&&vs.state==='idle'&&window.vtk)loadVol();
      const vol=cut.on&&vs.state==='ready';
      if(vol&&!vs.skin){vs.skin=volActor(true);vs.inner=volActor(true);}
      if(vs.skin){[vs.skin.ac,vs.inner.ac].forEach(a=>{if(vol)ren.addActor(a);else ren.removeActor(a);});}
      if(vol!==volCut){volCut=vol;
        if(repaintParts)repaintParts();else entries.forEach(en=>en.actor.setVisibility(!vol));}
      entries.forEach(en=>en.actor.getMapper().removeAllClippingPlanes());
      cut.lines.forEach(a=>ren.removeActor(a));cut.lines=[];
      if(vol)drawVol();
      else if(cut.on){
        const k={x:0,y:1,z:2}[cut.axis],lo=_bs[2*k],hi=_bs[2*k+1];
        const o=[(_bs[0]+_bs[1])/2,(_bs[2]+_bs[3])/2,(_bs[4]+_bs[5])/2];o[k]=lo+(hi-lo)*cut.at;
        // the part on the low side stays; Flip keeps the other side
        const n=[0,0,0];n[k]=cut.flip?1:-1;
        entries.forEach(en=>{
          const plane=vtk.Common.DataModel.vtkPlane.newInstance({origin:o,normal:n});
          en.actor.getMapper().addClippingPlane(plane);
          if(!en.actor.getVisibility())return;
          const cutter=vtk.Filters.Core.vtkCutter.newInstance();
          cutter.setCutFunction(vtk.Common.DataModel.vtkPlane.newInstance({origin:o,normal:n}));
          cutter.setInputData(en.pd);
          const mp=vtk.Rendering.Core.vtkMapper.newInstance();mp.setInputConnection(cutter.getOutputPort());
          const ac=vtk.Rendering.Core.vtkActor.newInstance();ac.setMapper(mp);ac.setPickable(false);
          const pp=ac.getProperty();pp.setColor(...CUT_LINE);pp.setLineWidth(2);pp.setLighting(false);
          ren.addActor(ac);cut.lines.push(ac);});}
      cutOn.setAttribute('aria-pressed',String(cut.on));
      cutOn.textContent=cut.on?'Section on':'Section off';
      rw.render();}
    // the slider moves many times a second: one cut per frame
    const queueCut=()=>{if(!cutQueued){cutQueued=true;requestAnimationFrame(applyCut);}};
    bindSeg(ov('section'),'cut-axis',v=>{cut.axis=v;cut.on=true;applyCut();});
    cutAt.addEventListener('input',()=>{cut.at=(+cutAt.value)/100;cut.on=true;queueCut();});
    cutOn.onclick=()=>{cut.on=!cut.on;applyCut();};
    document.getElementById('v-cut-flip-'+job).onclick=()=>{cut.flip=!cut.flip;cut.on=true;applyCut();};

    /* PARTS > SHOW: the surface style, and - when the mesh carries quality fields - what the part
       is coloured by. The colour choices are the heatmap's own switch, so the "Colour by" line on
       the canvas and this list always agree. */
    bindSeg(ov('parts'),'surface',v=>{surfaceMode=v;if(repaintParts)repaintParts();else rw.render();});
    const colourBox=document.getElementById('v-colour-'+job);
    if(heatApi&&heatApi.metrics.length&&colourBox){
      colourBox.closest('.vo-colour-row').hidden=false;
      colourBox.innerHTML=[['part','Part']].concat(heatApi.metrics).map(([v,l])=>
        `<button type="button" class="vo-item" data-colour="${v}" aria-pressed="${String(v==='part')}">${esc(l)}</button>`).join('');
      colourBox.addEventListener('click',e=>{const b=e.target.closest('[data-colour]');if(!b)return;
        const v=b.dataset.colour;
        if(v==='part'){if(activeMetric)heatApi.set(activeMetric);}
        else if(v!==activeMetric)heatApi.set(v);});
      onMetric=m=>{colourBox.querySelectorAll('[data-colour]').forEach(b=>{
        b.setAttribute('aria-pressed',String(b.dataset.colour===(m||'part')));});};}

    /* THE WORKSPACE'S VIEW OF THIS VIEWER (workspace/registry: onViewer, registerColourBy, viewer/ws_viewer.js): the
       Colour by rows packages registered join both lists, and every onViewer listener gets this viewer's viewerApi.
       The built-in measures above are untouched; with no package nothing is added. */
    attachWorkspace({job,surf,host,entries,rw,cam,colourBox,opts:_wsOpts[job]||{},
      metrics:()=>heatApi?heatApi.metrics.map(x=>x[0]):[],activeMetric:()=>activeMetric,
      setMetric:m=>{if(heatApi)heatApi.set(m);},sceneBg:()=>sceneBg,
      setCamera:c=>{_clamping=true;
        try{cam.setParallelProjection(!!c.parallel);cam.setFocalPoint(...c.focal);cam.setPosition(...c.position);
          cam.setViewUp(...c.up);if(c.angle)cam.setViewAngle(c.angle);if(c.scale)cam.setParallelScale(c.scale);}
        finally{_clamping=false;}
        clampCam();canvas.touched=true;ren.resetCameraClippingRange();rw.render();},
      chainMetric:fn=>{const prev=onMetric;onMetric=m=>{try{fn(m);}catch(e){console.warn('colour by',e);}if(prev)prev(m);};},
      // a package's region (viewerApi.showPatches): only the patches named are drawn and picked; the Parts panel's own
      // hide/isolate still applies on top
      showPatches:names=>{const next=names?new Set(names):null;
        // through the Parts panel's own eyes; a patch with no row there is hidden directly. Hidden ones are not picked.
        const viaParts=partsShowOnly?partsShowOnly(next):false;
        entries.forEach(en=>{const on=!next||next.has(en.patch);en.actor.setPickable(on);
          if(viaParts)return;
          if(!on){en.actor.setVisibility(false);en._wsHid=true;}else if(en._wsHid){en.actor.setVisibility(true);en._wsHid=false;}});
        rw.render();},
      // Parts > Show > Surface, and the Section switch, as if pressed
      surface:()=>surfaceMode,
      setSurface:m=>{if(!['solid','edges','wire'].includes(m)||m===surfaceMode)return;surfaceMode=m;
        setSeg(ov('parts'),'surface',m);if(repaintParts)repaintParts();else rw.render();},
      section:()=>cut.on,
      setSection:on=>{if(!!on===cut.on)return;cut.on=!!on;applyCut();}});

    /* MEASURE: two clicks on the part draw a thin line between the points, a dot at each end and
       the distance beside it, in the mesh's own unit. A third click starts again. It changes
       nothing about the mesh - a ruler, not an edit. */
    const measVal=document.getElementById('v-meas-val-'+job),measNote=document.getElementById('v-meas-note-'+job);
    const MEASURE_COL=_SEL;
    function setMeasuring(on){
      measuring=on;
      host.style.cursor=on||pointing()?'crosshair':'';
      hintEl.textContent=on?MEASURE_HINT:(pointing()?hintEl.textContent:(activeMetric?HEAT_HINT:MOUSE_HINT));}
    function fmtLen(d){
      const nice=v=>Number(v.toPrecision(4)).toLocaleString(undefined,{maximumFractionDigits:6});
      if(units==='m'&&d<1)return nice(d*1000)+' mm';
      return nice(d)+' '+units;}
    function measuredNow(){
      if(measurePts.length<2)return {points:measurePts.map(p=>p.slice()),distance:null,label:null};
      const [a,b]=measurePts,d=Math.hypot(b[0]-a[0],b[1]-a[1],b[2]-a[2]);
      return {points:measurePts.map(p=>p.slice()),distance:d,label:fmtLen(d)};}
    function clearMeasure(){
      measurePts.length=0;measureActors.splice(0).forEach(a=>ren.removeActor(a));
      if(measureLabel){measureLabel.remove();measureLabel=null;}
      measVal.textContent='-';measNote.textContent='Click two points on the part.';
      rw.render();}
    function addMeasurePoint(pt){
      if(measurePts.length>=2)clearMeasure();
      measurePts.push(pt);
      const mp=vtk.Rendering.Core.vtkMapper.newInstance();mp.setInputData(spherePd(pt[0],pt[1],pt[2],0.004*diag));
      const ac=vtk.Rendering.Core.vtkActor.newInstance();ac.setMapper(mp);ac.setPickable(false);
      ac.getProperty().setColor(...MEASURE_COL);ac.getProperty().setLighting(false);
      ren.addActor(ac);measureActors.push(ac);
      if(measurePts.length===2){
        const pd=vtk.Common.DataModel.vtkPolyData.newInstance();
        pd.getPoints().setData(Float32Array.from([...measurePts[0],...measurePts[1]]),3);
        pd.getLines().setData(Uint32Array.from([2,0,1]));
        const lm=vtk.Rendering.Core.vtkMapper.newInstance();lm.setInputData(pd);
        const la=vtk.Rendering.Core.vtkActor.newInstance();la.setMapper(lm);la.setPickable(false);
        const lp=la.getProperty();lp.setColor(...MEASURE_COL);lp.setLineWidth(1.5);lp.setLighting(false);
        ren.addActor(la);measureActors.push(la);
        const m=measuredNow();
        measureLabel=document.createElement('div');measureLabel.className='v-mlabel';measureLabel.textContent=m.label;
        host.appendChild(measureLabel);
        measVal.textContent=m.label;measNote.textContent='Click again to start a new one.';}
      else measNote.textContent='Now click the second point.';
      rw.render();
      return measuredNow();}
    // the point under the click: on the picked face, where the line of sight meets it
    function surfacePoint(en,cid,clientX,clientY){
      const c=cellCenter(en,cid);
      try{
        const rect=host.getBoundingClientRect(),size=apiRW.getSize();
        const x=(clientX-rect.left)*(size[0]/rect.width),y=(rect.height-(clientY-rect.top))*(size[1]/rect.height);
        const a=apiRW.displayToWorld(x,y,0,ren),b=apiRW.displayToWorld(x,y,1,ren);
        const d=[b[0]-a[0],b[1]-a[1],b[2]-a[2]],n=newell(en,cid),q=en.polys[cellOffsets(en)[cid]+1]*3;
        const den=n[0]*d[0]+n[1]*d[1]+n[2]*d[2];
        if(!(Math.abs(den)>1e-30))return c;
        const t=(n[0]*(en.pts[q]-a[0])+n[1]*(en.pts[q+1]-a[1])+n[2]*(en.pts[q+2]-a[2]))/den;
        const p=[a[0]+t*d[0],a[1]+t*d[1],a[2]+t*d[2]];
        // a point that lands off the face (an edge-on face) falls back to the face's centre
        const o=cellOffsets(en)[cid];let reach=0;
        for(let j=1;j<=en.polys[o];j++){const v=en.polys[o+j]*3;
          reach=Math.max(reach,Math.hypot(en.pts[v]-c[0],en.pts[v+1]-c[1],en.pts[v+2]-c[2]));}
        return Math.hypot(p[0]-c[0],p[1]-c[1],p[2]-c[2])<=reach*1.05?p:c;
      }catch(err){return c;}}
    function measureAt(clientX,clientY){
      return new Promise(res=>{let done=false;
        pickCell({clientX,clientY},(en,cid)=>{done=true;res(addMeasurePoint(surfacePoint(en,cid,clientX,clientY)));});
        setTimeout(()=>{if(!done)res(null);},1500);});}
    document.getElementById('v-meas-clear-'+job).onclick=clearMeasure;
    // a click on the part (not a drag) measures while Measure is open; with no tool armed and no
    // colour on, it picks the part it lands on
    host.addEventListener('pointerup',e=>{
      if(!downXY||pointing())return;
      if(e.target&&e.target.closest&&e.target.closest(ON_CANVAS_UI))return;
      if(Math.hypot(e.clientX-downXY[0],e.clientY-downXY[1])>6)return;
      if(measuring){measureAt(e.clientX,e.clientY);return;}
      // a plain click picks the FACE it lands on when faces can be picked (viewer/mesh_pick.js): choosing the whole part
      // as well lit the part and opened its menu over the selection (14 Dec) - parts are chosen in Parts then
      if(!activeMetric&&selectPart&&!(chg&&chg.picksFaces&&chg.picksFaces()))pickCell(e,en=>selectPart(en.patch));},true);

    /* SNAPSHOT: the view as a PNG - on the scene's background, a transparent one or white, at
       1x, 2x or 4x the canvas, with the colour bar when the part is coloured by a figure. */
    const snapRow=ov('snapshot').querySelector('.vo-snap-bar');
    const snap={bg:'scene',scale:'2',bar:'yes'};
    bindSeg(ov('snapshot'),'snap-bg',v=>{snap.bg=v;});
    bindSeg(ov('snapshot'),'snap-scale',v=>{snap.scale=v;});
    bindSeg(ov('snapshot'),'snap-bar',v=>{snap.bar=v;});
    async function takeSnapshot(o){
      o=Object.assign({},snap,o||{});
      return snapshotPng({ren,rw,apiRW,background:o.bg,scale:Number(o.scale)||1,sceneBg,sceneTop,
                          bar:o.bar==='yes'?barSpec:null});}
    const saveBtn=document.getElementById('v-snap-save-'+job);
    saveBtn.onclick=async()=>{
      if(saveBtn.disabled)return;
      saveBtn.disabled=true;saveBtn.textContent='Saving…';
      try{const r=await takeSnapshot();savePng(r.blob,`mesh_${String(job).slice(0,8)}.png`);
        saveBtn.textContent='Saved';}
      catch(err){console.warn('snapshot',err);saveBtn.textContent='Could not save. Try 1×.';}
      finally{setTimeout(()=>{saveBtn.disabled=false;saveBtn.textContent='Save picture';},1600);}};

    /* support/debug hook - the browser tier drives the toolbar through it */
    window._vdbg[job+':tools']={open:k=>tb.open(k),close:()=>tb.close(),current:()=>tb.current(),
      measureAt,measured:()=>measuredNow(),measuring:()=>measuring,clearMeasure,
      cut:()=>({on:cut.on,axis:cut.axis,at:cut.at,flip:cut.flip,lines:cut.lines.length,
        planes:entries.map(en=>en.actor.getMapper().getClippingPlanes().length),
        // an FEA solid's section: whole elements (mode volume), the faces drawn at the plane and on the skin
        mode:volCut?'volume':'clip',elements:vs.state,cutFaces:volCut?vs.nCut:0,skinFaces:volCut?vs.nSkin:0,
        ms:vs.ms,surfaceShown:entries.filter(en=>en.actor.getVisibility()).length}),
      surface:()=>{const pp=entries[0].actor.getProperty();
        return {mode:surfaceMode,edges:!!pp.getEdgeVisibility(),rep:pp.getRepresentation()};},
      parallel:()=>!!cam.getParallelProjection(),axes:()=>axesOn&&!!axesEl&&axesEl.style.display!=='none',
      visible:()=>entries.filter(en=>en.actor.getVisibility()).map(en=>en.patch),
      selected:()=>{const c=document.getElementById('v-picked-'+job);return c&&!c.hidden?c.querySelector('.vp-n').textContent:null;},
      colourOf:patch=>{const en=entries.find(t=>t.patch===patch);return en?en.actor.getProperty().getDiffuseColor().slice():null;},
      material:()=>{const pp=entries[0].actor.getProperty();return {ambient:pp.getAmbient(),specular:pp.getSpecular()};},
      background:()=>ren.getBackground().slice(),
      // where a point of the part is on the page, in client pixels - for real clicks in the tests
      screenOf:pt=>{const size=apiRW.getSize(),rect=host.getBoundingClientRect();
        const nd=ren.worldToNormalizedDisplay(pt[0],pt[1],pt[2],size[0]/size[1]);
        return [rect.left+nd[0]*rect.width,rect.top+(1-nd[1])*rect.height];},
      dir:()=>cam.getDirectionOfProjection().slice(),
      // the whole camera, so a test can say a control left it exactly where it was
      camera:()=>({position:cam.getPosition().slice(),focal:cam.getFocalPoint().slice(),up:cam.getViewUp().slice(),
        angle:cam.getViewAngle(),scale:cam.getParallelScale(),parallel:!!cam.getParallelProjection()}),
      snapshot:async o=>{const r=await takeSnapshot(o);const g=r.canvas.getContext('2d');
        const px=(x,y)=>Array.from(g.getImageData(x,y,1,1).data);
        // o.points: the colour the picture has where each point of the part is drawn
        const sz=apiRW.getSize(),at=(o&&o.points||[]).map(pt=>{const nd=ren.worldToNormalizedDisplay(pt[0],pt[1],pt[2],sz[0]/sz[1]);
          return px(Math.round(nd[0]*(r.width-1)),Math.round((1-nd[1])*(r.height-1)));});
        return {width:r.width,height:r.height,bytes:r.blob.size,corner:px(1,1),at,
                canvas:apiRW.getSize().slice(),png:o&&o.png?r.canvas.toDataURL():undefined};}};
  })();
}
