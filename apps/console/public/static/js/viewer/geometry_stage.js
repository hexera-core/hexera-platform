// Responsibility: Show the geometry check as a stage the user can orient in - the part in 3D drawn
// the way a CAD viewer draws it, a numbered sticker on every opening, and the panel beside it: a
// read-only card of what the check found (INFO-ONLY, Areen 17 Dec). A whole thermal model (an ECXML
// upload) gets its own mode instead: the parts in the colours of the panel's list, picked from
// either side, the case seen through, the file's air box as faint lines - and no stickers.
// Owns: its vtk.js scene (the skin, its edges, the lights), which marks are shown on it (the marks
// themselves are drawn by scene/marks.js), the naming state of the panel, the measuring ruler, and the takeover of the
// workbench while the check is open.
// Boundaries: it decides nothing about the geometry - positions, sizes and proposals arrive from
// the check - and it starts no run: it sends the measured facts on by itself (the callback it was
// handed), and the chat's plan bar is the one Proceed. Every decision is made in the chat.

/* THE GEOMETRY STAGE.
 *
 * The stage opens the moment the part is measured, with the measuring step's own labels, and fills
 * in the model's labels when they arrive - the user is already turning the part while the model
 * thinks. Its panel only says what was found; once the facts are in, the stage sends them on by
 * itself and the chat's plan carries the one Proceed. The part stays beside the conversation for
 * the rest of the intake, and goes when the run starts (viewer/intake_view.js).
 */
import { amendGeometryCheck, getEdgeHealth, getGeometrySkin, getPlanSizes, getShellSurface, getThickness } from "../api/endpoints.js";
import { esc } from "../core/format.js";
import { applyFlow, bindAxis, bindUnit, changedAnswers, CLOSED, extentAlong, followOpenings, followSuggestion,
  followUnit, formHtml, goesOnLater, noteDrawn, markConfirmed, readExternal, readForm, rowHtml, shown, sizeWords, tableHead, unitOf } from "../render/geometry_form.js";
import { bindFeaPanel, bindMeasure, bindOffers, dropPlan, effectiveMeshAs, feaHolds, feaPanelHtml, followAssembly, followClean, followMeasure, followMeshAs, followOffers, followPlan, readFeaForm, settlePlan, interfaceMarks,
  lightSpotRow, shellLegendHtml, shellMarks, showsShell, wallColour } from "../render/fea_form.js";
import { bindThermalPanel, partDetails, thermalPanelHtml, watts } from "../render/thermal_form.js";
import { modelWaits, mountModelCard, refreshModel } from "../render/model_panel.js";
import { circleThrough, clickIndex, firstHit, snapAt } from "./open_ends.js";
import { KEPT_TOKEN, attachView, bindStage, hitOn, isClick, pickAt, ready as facePickReady } from "./face_pick.js";
import { b64f32, b64u32, loadVtk } from "./scene/vtk_load.js";
import { mountCanvas } from "./scene/canvas.js";
import { fitBounds } from "./scene/fit.js";
import { keepGap } from "./scene/gap.js";
import { makeOverlay } from "./scene/overlay.js";
import { makeMarks } from "./scene/marks.js";
// the intake keeps ONE viewer: the stage takes the workbench through it and stays, settled, once answered
import { endIntake, holdIntake, intakeBox, settleIntake, takeOver } from "./intake_view.js";
import { UP_AXES, VIEW_PRESETS, isUpAxis, orient, presetView, saveUp, savedUp, shield, upVector } from "./view_controls.js";
// the viewer's floating toolbar (View, Measure, Snapshot here) and the part's theme colours
import { addSwitch, bindSeg, bindToolbar, onTheme, optRow, savePng, segHtml, snapshotPng, themeRgb, toolbarHtml } from "./toolbar.js";
// VIEW-1: the part's open and branching edges and its loose faces, on a switch on the bar
import { hasProblems, mountHealth } from "./health_view.js";
// VIEW-2: the plan's element size face by face, before Proceed, on a switch beside it
import { mountFacePaint, mountSizes } from "./sizes_view.js";
// VIEW-3: the wall the check measured under every face, before the run, on a third switch
import { mountThickness } from "./thick_view.js";

// the loader and the decoders moved to the one module every scene shares; they are re-exported
// here because this file is where the progressive mesh and the review view have always imported
// them from, and the move is not meant to be a change to anyone's imports
export { b64f32, b64u32, loadVtk } from "./scene/vtk_load.js";

/* the console's own palette: the theme's viewer canvas behind a matte mid-tone grey part (the
   theme's --part-body: soft on the eyes, so the crimson selection and the dark edges stand out),
   darker hairlines on the sharp corners. The marks on the part are not drawn in 3D at all: they are
   small flat marks of a fixed size on screen (scene/marks.js, styled in theme.css), in the page's
   stone ink, the chosen one in the product's crimson. The two theme colours are read when a stage
   opens; the values here are only the fallback. */
/* VER-hold: the stage waits while the part is still measured (the preview is nobody's answer), at most HOLD_MS */
export const HOLD_MS = 60 * 1000;
export const HOLD_WORDS = "Still measuring your part: its openings and the clean check. It goes on when they land, or in a minute at most.";
const BACKGROUND_FALLBACK = [0.02, 0.02, 0.02], BODY_FALLBACK = [0.53, 0.52, 0.49];
const background = () => themeRgb("--viewer-canvas", BACKGROUND_FALLBACK);
// the top of the viewport gradient (near-black charcoal), the same backdrop as the delivered mesh (14 Dec)
const backgroundTop = () => themeRgb("--viewer-canvas-top", [0.078, 0.075, 0.067]);
const body = () => themeRgb("--part-body", BODY_FALLBACK);
const AMBIENT = 0.22, DIFFUSE = 0.76, SPECULAR = 0.06;
const EDGE = [0.31, 0.31, 0.29];
const SEL = [0.886, 0.173, 0.173];
// SHSTAGE-4: where the plates do not meet, along the mid-surface's open edges (a muted red)
const SHELL_OPEN = [0.85, 0.33, 0.29];

/** One flat dot of a fixed size on screen at a point: a ruler's end, a rim point being traced. A
 *  dot, never a ball sized to the part, so it stays the same size at any zoom. */
function dotActor(pt, color, px = 6) {
  const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
  pd.getPoints().setData(Float32Array.from(pt), 3);
  pd.getVerts().setData(Uint32Array.from([1, 0]));
  const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
  const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
  const pp = ac.getProperty(); pp.setColor(color[0], color[1], color[2]); pp.setPointSize(px); pp.setLighting(false);
  return ac;
}

/** The words a mark says when it is pointed at or chosen: "hole", "parts touch", "plates do not meet". */
function markWords(h) {
  if (h.type === "sharp_corner") return h.angle_deg != null ? `${Math.round(Number(h.angle_deg))}° inside corner` : "inside corner";
  return String(h.shape || h.type || "").replace(/_/g, " ");
}
/** A mark's kind, for its look: a hot spot, a join (where parts touch, or across a small gap), or a
 *  problem the user should see (parts that pass into each other, plates that do not meet), or a
 *  region the shell leaves out. */
function markKind(type) {
  const t = String(type || "");
  if (t === "interface_overlap" || t === "shell_open") return "k-problem";
  if (t.startsWith("interface_")) return "k-join";
  if (t === "shell_solid") return "k-solid";
  return "k-spot";
}

/* THE STAGE'S TOOLBAR - the mesh viewer's own pattern (viewer/toolbar.js): one bar floating at the
   top of the canvas, each button opening one small overlay, Esc or a click outside closing it.
   View always (fit, set views, which way is up, the camera, and for a thermal model whether the
   case is see-through), Measure where the part is measured by clicking it, Snapshot always. The
   ids the stage has always used (gs-up-, gs-fit-) live on inside the View overlay. */
function stageToolsHtml(sessionId, upAxis, { measure = false, xray = false } = {}) {
  const upOpts = UP_AXES.map(([v, l]) => `<option value="${v}"${v === upAxis ? " selected" : ""}>${l}</option>`).join("");
  const view = `<div class="vo-list">
      <button type="button" class="vo-item" id="gs-fit-${sessionId}">Fit to screen<span class="vo-kbd">F</span></button>
      ${Object.entries(VIEW_PRESETS).map(([k, v]) => `<button type="button" class="vo-item" data-view="${k}">${v.label}</button>`).join("")}
    </div>
    ${optRow("Up", `<select class="vo-select" id="gs-up-${sessionId}" aria-label="Which axis points up">${upOpts}</select>`)}
    ${optRow("Camera", segHtml("camera", [["persp", "Perspective"], ["flat", "Flat"]], "persp", "Camera"))}
    ${xray ? optRow("See inside the case", segHtml("xray", [["on", "On"], ["off", "Off"]], "on", "See inside the case")) : ""}`;
  const tools = [{ key: "view", body: view }];
  if (measure) tools.push({ key: "measure", body: `<p class="vo-tag">Distance between two points</p>
    ${optRow("Distance", `<span class="vo-num" id="gs-meas-val-${sessionId}">-</span>`)}
    <div class="vo-foot"><span class="vo-note" id="gs-meas-note-${sessionId}">Click two points on the part. A hole's edge pulls the click onto it.</span>
      <button type="button" class="vo-pill" id="gs-meas-clear-${sessionId}">Clear</button></div>` });
  tools.push({ key: "snapshot", body: `${optRow("Background", segHtml("snap-bg", [["scene", "Scene"], ["transparent", "Transparent"], ["white", "White"]], "scene", "Background"))}
    ${optRow("Size", segHtml("snap-scale", [["1", "1×"], ["2", "2×"], ["4", "4×"]], "2", "Size"))}
    <button type="button" class="vo-save" id="gs-snap-save-${sessionId}">Save picture</button>` });
  return toolbarHtml("gs-" + sessionId, tools)
    + (measure ? `<svg class="v-mline" aria-hidden="true" hidden><line x1="0" y1="0" x2="0" y2="0"/></svg>` : "")
    + `<svg class="gc-axes" viewBox="0 0 84 84" aria-hidden="true">
        ${["x", "y", "z"].map((k) => `<line class="ax ax-${k}" x1="42" y1="42" x2="42" y2="42"/><text class="ax-l ax-${k}" x="42" y="42">${k.toUpperCase()}</text>`).join("")}
      </svg>`;
}

/** Wire the stage's toolbar. `s` is the scene: {ren, rw, apiRW, cam, sceneBg, upAxis(), fit(),
 *  iso(), measure(on)?, xray(on)?}. Returns the toolbar ({open, close, current, snapshot}). */
function bindStageTools(box, sessionId, s) {
  const host = box.querySelector(".v-canvas");
  host.querySelectorAll(".vt,.v-ov").forEach(shield);
  const tb = bindToolbar(host, {
    onOpen: (k) => { if (k === "measure" && s.measure) s.measure(true); },
    onClose: (k) => { if (k === "measure" && s.measure) s.measure(false); },
  });
  const ov = (k) => host.querySelector(`.v-ov[data-tool="${k}"]`);
  ov("view").querySelectorAll(".vo-item[data-view]").forEach((b) => {
    b.onclick = () => {
      if (b.dataset.view === "corner") s.iso();
      else { presetView(s.cam, s.upAxis(), b.dataset.view); s.fit(); }
    };
  });
  bindSeg(ov("view"), "camera", (v) => { s.cam.setParallelProjection(v === "flat"); s.fit(); });
  if (s.xray) bindSeg(ov("view"), "xray", (v) => s.xray(v === "on"));
  // F frames the whole part from anywhere on the page that is not a text box
  const onKey = (e) => {
    if (!document.body.contains(host)) { document.removeEventListener("keydown", onKey); return; }
    if ((e.key !== "f" && e.key !== "F") || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    if (!host.offsetParent) return;
    e.preventDefault();
    const fitBtn = document.getElementById("gs-fit-" + sessionId);
    if (fitBtn) fitBtn.click();
  };
  document.addEventListener("keydown", onKey);
  // SNAPSHOT: the part as a PNG, on the scene's background, a transparent one or white, 1x to 4x
  const snap = { bg: "scene", scale: "2" };
  bindSeg(ov("snapshot"), "snap-bg", (v) => { snap.bg = v; });
  bindSeg(ov("snapshot"), "snap-scale", (v) => { snap.scale = v; });
  const shoot = (o) => {
    o = Object.assign({}, snap, o || {});
    return snapshotPng({ ren: s.ren, rw: s.rw, apiRW: s.apiRW, background: o.bg, scale: Number(o.scale) || 1, sceneBg: background(), sceneTop: backgroundTop() });
  };
  const save = document.getElementById("gs-snap-save-" + sessionId);
  save.onclick = async () => {
    if (save.disabled) return;
    save.disabled = true; save.textContent = "Saving…";
    try { const r = await shoot(); savePng(r.blob, `part_${String(sessionId).slice(0, 8)}.png`); save.textContent = "Saved"; }
    catch (err) { console.warn("snapshot", err); save.textContent = "Could not save. Try 1×."; }
    finally { setTimeout(() => { save.disabled = false; save.textContent = "Save picture"; }, 1600); }
  };
  // the browser tier reads a picture through this
  tb.snapshot = async (o) => {
    const r = await shoot(o), g = r.canvas.getContext("2d");
    return { width: r.width, height: r.height, corner: Array.from(g.getImageData(1, 1, 1, 1).data), canvas: s.apiRW.getSize().slice() };
  };
  return tb;
}

/** The panel's header: the file as it was uploaded (the part's name when the server has no file name), its size
 *  in one sensible unit, and - only when the part carries stickers - one short muted hint. */
function leadHtml(p) {
  const tip = (p.openings || []).length ? `<p class="gc-tip">Click a sticker on the part to edit it.</p>` : "";
  const size = sizeWords(p);
  return `<div class="gc-part"><b class="gc-file">${esc(p.file || p.part || "the part")}</b>`
    + `${size ? `<span class="gc-size">${esc(size)}</span>` : ""}</div>${tip}`;
}

/* THE PART IS DRAWN WHEN IT CAN BE (Areen, 17 Dec: same part, same route, same panel - every time). The panel and its
   going-on never wait on the picture, and nothing else stands in for it: a skin not stored yet, or a slow load, is
   tried again a few times with a quiet line on the canvas; a part that cannot be drawn here at all says so there, its
   facts beside it as always. `draw(surf)` builds the scene. Resolves after the first try. */
const DRAW_AGAIN_MS = [3000, 6000, 12000, 24000, 48000];
async function drawWhenAble(box, sessionId, draw, what = "part", again = DRAW_AGAIN_MS) {
  const sayLoad = (text) => {
    const el = document.getElementById("gs-load-" + sessionId);
    if (el) el.innerHTML = `<div>${esc(text)}</div>`;
  };
  let tries = 0;
  const attempt = async () => {
    if (!box.isConnected) return;
    let surf = null;
    try {
      await loadVtk();
      surf = await getGeometrySkin(sessionId);
    } catch (e) {
      console.warn(`the ${what} is not drawn yet:`, e && e.message);
      if (!box.isConnected) return;
      if (tries >= again.length) { sayLoad(`The ${what} could not be drawn here. Its facts are beside it.`); return; }
      sayLoad(`Drawing the ${what}…`);
      setTimeout(attempt, again[tries++]);
      return;
    }
    if (!box.isConnected) return;
    try {
      draw(surf);
      document.getElementById("gs-load-" + sessionId)?.remove();
    } catch (e) {
      console.warn(`the ${what} could not be drawn:`, e && e.message);
      sayLoad(`The ${what} could not be drawn here. Its facts are beside it.`);
    }
  };
  await attempt();
}

/** Open the check as a stage. `d` is the check the API served (its `proposal` is what is shown;
 *  `named: false` opens the stage with the measuring step's labels under a banner that says what
 *  is happening, and `update` brings the model's when they arrive), `confirm(body)` records the
 *  answer, `opts.retry(step)` runs a step of the check again and resolves to the check as it then
 *  stands. Every route opens the same way: the part (drawn when it can be) and one read-only panel beside it. */
export async function openGeometryStage(sessionId, d, confirm, opts) {
  opts = opts || {};
  // A WHOLE THERMAL MODEL (an ECXML upload) is shown as the file's own model, not as a part with
  // openings to name: its own panel and scene, below
  if (d && d.thermal) return openThermalStage(sessionId, d, confirm, opts);
  // AN FEA PART (the user's words said structural) is shown as itself: its size, unit, bodies and
  // clean check - no flow form, no openings, no stickers
  if (d && (d.fea || d.route === "fea")) return openFeaStage(sessionId, d, confirm, opts);
  // RENDER FIRST: nothing said yet - the part alone, ready to be clicked on, the chat open beside it
  if (d && d.view) return openPartView(sessionId, d, opts);
  const p = d.proposal || {};
  const id = "gstage-" + sessionId;
  document.getElementById(id)?.remove();
  // the panel is the information tab - what we found, no questions (INFO_TAB, INFO-ONLY): one layout, every time
  const box = document.createElement("div"); box.className = "viewer gc-stage info-tab"; box.id = id;
  box.innerHTML = `<div class="v-bar gc-panel">
      <div class="v-row v-titlerow"><b class="v-title">Geometry check</b></div>
      <div class="gc-lead">${leadHtml(p)}</div>
      <div class="gc-info" role="status"></div>
      <div class="gc-form">${formHtml(p)}</div>
      <div class="gc-amend fea-line" role="status" hidden></div>
    </div>
    <div class="v-canvas gc-canvas" id="gs-canvas-${sessionId}">
      <div class="v-loading" id="gs-load-${sessionId}"><div>Loading the part…</div></div>
      ${stageToolsHtml(sessionId, savedUp("session", sessionId) || (isUpAxis(p.up_axis) ? p.up_axis : "+z"), { measure: true })}
    </div>`;
  const taken = takeOver(box, opts.anchorEl);
  // THE INTAKE'S ONE VIEWER: the stage stays, settled, once the facts are sent on, until the run starts (intake_view.js)
  const stopAll = () => { clearTimeout(stallTimer); clearTimeout(holdTimer); if (scene) scene.stop(); taken(); };
  holdIntake(box, stopAll);
  const release = () => { if (intakeBox() === box) endIntake(); else stopAll(); };
  const panel = box.querySelector(".gc-panel");
  const form = panel.querySelector(".gc-form");
  const redraw = () => {
    panel.querySelector(".gc-lead").innerHTML = leadHtml(p);
    form.innerHTML = formHtml(p);
    applyFlow(form); bindUnit(panel, p); bindAxis(form, p); noteDrawn(form); bindPerforated();
    if (scene) scene.rebind();
  };
  applyFlow(form); bindUnit(panel, p); bindAxis(form, p); noteDrawn(form);
  /* THE INFO LINE says what is happening, in plain words and never a question: whether the file said its unit,
     whether the openings are still being named, whether the part is still measured - the answers are the chat's. */
  let naming = false, stalled = false, failedWhy = "", unitNeeded = !!d.unit_needed;
  // the stage opened on the quick preview of a big file: the full reading is still to land
  let previewShown = d.preview === "running", holdOver = false, holdTimer = null;
  const STALL_MS = opts.stallMs || 3 * 60 * 1000;
  let askedAt = null, stallTimer = null, said = "", go = null;
  const info = panel.querySelector(".gc-info");
  function drawInfo() {
    if (!info) return;
    const line = said ? esc(said)
      : naming ? `<span class="gc-spin" aria-hidden="true"></span> Naming the openings…`
      : previewShown && !holdOver ? esc(HOLD_WORDS)
      : stalled ? "The naming is taking longer than usual: the measured names below are used."
      : failedWhy ? esc(`The naming step gave up${failedWhy === "-" ? "" : ` (${failedWhy})`}: the measured names below are used.`)
      : unitNeeded ? esc(`The file does not say its unit: ${unitOf(p) === "mm" ? "millimetres" : unitOf(p)} assumed. Say the unit in the chat if it is another.`)
      : "";
    if (info.innerHTML !== line) info.innerHTML = line;
  }
  function say(text) { said = text || ""; drawInfo(); }
  drawInfo();
  if (previewShown) holdTimer = setTimeout(() => { holdOver = true; drawInfo(); }, opts.holdMs || HOLD_MS);
  /* WORDS AFTER THE FACTS WENT ON (the chat changes a flow, a unit, an opening after the stage sent them): the answer
     is sent again as an amendment - the server replaces the answer it holds, in place, with no chat turn - and one
     quiet line under the panel says it was kept. Once the run has started the server refuses it, and the line says
     the change was not used. */
  let saved = null, amendTimer = null;            // the answer the server holds (JSON), once sent
  const amendLine = panel.querySelector(".gc-amend");
  function sayAmend(text, state) {
    amendLine.hidden = !text; amendLine.textContent = text || ""; amendLine.dataset.state = state || "";
  }
  function queueAmend() {
    if (saved === null) return;
    clearTimeout(amendTimer);
    amendTimer = setTimeout(amend, opts.amendMs == null ? 700 : opts.amendMs);
  }
  async function amend() {
    if (!box.isConnected || saved === null) return;
    const blank = [...form.querySelectorAll(".gc-table tbody tr:not([hidden]) .gc-dia")].find((i) => !(Number(i.value) > 0));
    if (blank) { sayAmend(`Type how many ${unitOf(p)} across opening ${blank.closest("tr").dataset.id} is to keep it.`, "warn"); return; }
    const body = readForm(form, p), text = JSON.stringify(body);
    if (text === saved) return;
    sayAmend("Saving your change…", "busy");
    try {
      await (opts.amend || amendGeometryCheck)(sessionId, body);
      saved = text;
      sayAmend("Change saved. The mesh will use it.", "ok");
    } catch (e) {
      const why = (e && e.message) || "";
      sayAmend(/dispatched|already started/i.test(why)
        ? "The run has already started, so this change was not used. Say it in the chat to change the next run."
        : `Not saved: ${why || "try again"}`, "warn");
    }
  }
  // A CHANGE ON THE PANEL (a name, a role, an opening added or removed, the flow direction, the far field, the ground)
  // is sent as an amendment a moment later, as the chat's words are: no Proceed here - the chat's plan bar is the one
  form.addEventListener("change", queueAmend);
  form.addEventListener("input", queueAmend);
  // the chat's next message (its Proceed above all) waits for a change still on its way (intake_view.flushIntake)
  box.flushChanges = async () => { clearTimeout(amendTimer); amendTimer = null; await amend(); };
  // A NAMING THAT NEVER COMES: once the model was asked, if nothing has arrived after a while the line says so and
  // the measured names are used. The model's names still fill the rows when they do arrive.
  function noteAsked(d1) {
    if (!(d1 && d1.naming_requested) || askedAt !== null) return;
    askedAt = Date.now();
    clearTimeout(stallTimer);
    stallTimer = setTimeout(() => {
      if (!naming) return;
      naming = false; stalled = true; drawInfo();
      if (box.dataset.wait === "naming") { delete box.dataset.wait; if (go) go.kick(); }   // the measured names go on
    }, STALL_MS);
  }
  if (d.named === false) { naming = !!d.naming_requested; noteAsked(d); drawInfo(); }

  let scene = null;
  await drawWhenAble(box, sessionId, (surf) => { scene = initScene(sessionId, box, surf, p); }, "part", opts.drawAgainMs);

  /* A PERFORATED PLATE OR A GRILLE (INS-23): the three answers to "Flow goes through the holes?". Yes keeps the
     plate's two sides (or the grille's one lid) as the openings; "each hole is its own passage" brings back the
     openings as read hole by hole; "around it" turns the flow to around the part. The pins follow the rows. */
  function bindPerforated() {
    const pf = p.perforated;
    if (!pf) return;
    if (!plateOpenings) plateOpenings = (p.openings || []).map((o) => ({ ...o }));
    form.querySelectorAll(".gc-perf-a").forEach((r) => { r.onchange = () => {
      const k = Number(r.value);
      p.perforated_answer = k;
      const flowSel = form.querySelector(".gc-flow");
      if (k === 2) {
        if (flowSel) { flowSel.value = "external"; flowSel.dispatchEvent(new Event("change", { bubbles: true })); }
        return;
      }
      const want = (k === 1 ? pf.holes_openings || [] : plateOpenings).map((o) => ({ ...o }));
      p.flow = "internal";
      if (p.user_set && "flow" in p.user_set) p.user_set.flow = "internal";
      p.openings = [];
      form.innerHTML = formHtml(p);
      if (scene) scene.rebind();               // the pins of the openings swapped out go first
      p.openings = want;
      redraw();
      queueAmend();
    }; });
  }
  let plateOpenings = null;
  bindPerforated();

  /* GOING ON BY ITSELF (INFO-ONLY): the facts are sent the moment nothing is still to come - not the part still being
     measured (the preview, at most HOLD_MS), not the naming the chat waits on, not the chat's one open question.
     Nothing here waits on a button: there is none. */
  // a part still being named waits for the names (or the chat's grace, composer NAMING_GRACE_MS) before it goes on
  if (!d.confirmed && (d.status !== "ready" || d.named === false) && d.status !== "failed") box.dataset.wait = "naming";
  // answered already (a reload after the facts went on): nothing is sent again
  go = d.confirmed ? null : autoGo(box, {
    ready: () => ((previewShown && !holdOver) || box.dataset.wait ? null : ""),
    body: () => readForm(form, p),
    send: async (body) => {
      await confirm(body, "");
      saved = JSON.stringify(body);
      markConfirmed(form);
      settleIntake(box);               // the part stays beside the conversation
      if (JSON.stringify(readForm(form, p)) !== saved) queueAmend();   // words that landed while it was on its way
    },
    say,
  });

  /** The check moved on. Scouted: only the info line follows it. Ready: the panel is re-drawn from the model's
   *  proposal. Failed: the naming gave up, or never answered - the measuring step's labels stand (the chat's live
   *  line offers the naming again). Positions and sizes are the code's and do not move. */
  function update(d2) {
    if (!d2) return;
    if (scene && d2.preview !== "running") scene.loadHealth();    // VIEW-1: stored with the full reading
    unitNeeded = !!d2.unit_needed;
    const q = d2.proposal || {};
    followUnit(panel, p, q.unit, q.unit_basis);      // a unit settled in the chat reaches the panel
    followSuggestion(panel, p, q.unit_suggestion);   // the other reading, as the server now sees it
    if ((d2.status === "scouted" || d2.status === "ready") && previewShown && d2.preview !== "running"
        && !d2.named_on_preview) {
      // THE FULL READING LANDED on a stage opened on the quick preview of a big file: its openings, flat faces and
      // holes come in - unless openings already stand, which stay
      previewShown = false;
      clearTimeout(holdTimer); holdTimer = null;
      const p2 = d2.proposal || {};
      if (!(p.openings || []).length) {
        // THE SKIN WAS DRAWN AT THE PREVIEW'S SCALE: a naming that re-read the part in another unit serves lengths
        // at the new one, so they are read back at the drawing's (the server re-reads every length from
        // `scale_to_m` on confirm, as for every length on this stage)
        const mine = p.scale_to_m || 0.001, theirs = p2.scale_to_m || mine;
        const back = Math.abs(theirs - mine) > 1e-12 ? mine / theirs : 1;
        const incoming = back === 1 ? p2 : Object.fromEntries(Object.entries(p2)
          .filter(([k]) => !/^(scale_to_m|unit|unit_basis|unit_assumed)$/.test(k))
          .map(([k, v]) => [k, atScale(k, v, back)]));
        const answered = {};
        if (p.flow_axis_touched) Object.assign(answered, { flow_axis: p.flow_axis, flow_axis_guessed: false, flow_axis_touched: true });
        if (p.reference_length_typed) Object.assign(answered, { reference_length_mm: p.reference_length_mm, reference_length_typed: true });
        p.user_set = { ...(p.user_set || {}), ...changedAnswers(form) };
        Object.assign(p, incoming, answered, p.user_set);
        redraw();
      } else {
        if (p2.faces) p.faces = p2.faces;
        if (p2.holes) p.holes = p2.holes;
      }
    }
    if (d2.status === "scouted") {
      if (d2.naming_requested && !stalled) naming = true;
      noteAsked(d2);
      drawInfo();
      return;
    }
    clearTimeout(stallTimer);
    naming = false; stalled = false;
    const p2 = d2.proposal || {};
    if (d2.status !== "failed") {
      failedWhy = "";
      // keep the code's measurements, take the model's words - IN PLACE: the scene holds the same object
      const byId = new Map((p2.openings || []).map((o) => [o.id, o]));
      // a row the user already changed keeps the user's words
      const typedRows = new Map([...form.querySelectorAll(".gc-table tbody tr")].map((tr) => [Number(tr.dataset.id),
        { name: (tr.querySelector(".gc-name") || {}).value, role: (tr.querySelector(".gc-role") || {}).value }]));
      const merged = (p.openings || []).map((o) => {
        const m = byId.get(o.id), u = typedRows.get(Number(o.id));
        if (u && u.name !== undefined && (u.name !== (o.name || "") || u.role !== o.role)) return { ...o, name: u.name, role: u.role };
        return m ? { ...o, name: m.name, role: m.role, confidence: m.confidence } : o; });
      // THE STAGE KEEPS THE SCOUT'S OWN NUMBERS. A naming that re-read the facts in the confirmed unit serves them
      // re-read, but the scene and its skin were drawn from the scout's reading, so every length here stays in it:
      // the unit row says which unit that is, and the server re-reads every length from `scale_to_m`. Only the
      // words move.
      const mine = p.scale_to_m || 0.001, theirs = p2.scale_to_m || mine;    // a missing scale is the display's default
      const rescaled = Math.abs(theirs - mine) > 1e-12;
      const words = rescaled ? Object.fromEntries(Object.entries(p2).filter(([k]) => !/_mm$|_m$|^faces$|^holes$/.test(k))) : p2;
      const answered = {};
      if (p.flow_axis_touched) Object.assign(answered, { flow_axis: p.flow_axis, flow_axis_guessed: false });
      if (p.reference_length_typed) answered.reference_length_mm = p.reference_length_mm;
      // ...and every other answer the user changed on the panel - the kind, the flow, the far field, the ground
      p.user_set = { ...(p.user_set || {}), ...changedAnswers(form) };
      Object.assign(p, words, { openings: merged }, answered, p.user_set);
      if (p.flow_axis_touched && !p.reference_length_typed) {
        const along = extentAlong(p, p.flow_axis); if (along !== null) p.reference_length_mm = along;
      }
      redraw();
    } else {
      failedWhy = d2.reason || "-";
      if (box.dataset.wait === "naming") delete box.dataset.wait;   // the naming gave up: the measured names go on
    }
    drawInfo();
    if (scene) scene.refresh();
    if (saved !== null) queueAmend();
    if (go) go.kick();
  }

  /** THE FLOW THE USER SAID IN THE CHAT (the flow-kind question's buttons, or their words): the proposal takes it,
   *  the panel is drawn again, and the facts go on with it - or, already sent, go again as an amendment. */
  function preset(saidNow) {
    const s2 = saidNow || {};
    const set = {};
    if (s2.input_kind && s2.input_kind !== p.input_kind) set.input_kind = s2.input_kind;
    if ((s2.flow === "internal" || s2.flow === "external") && s2.flow !== p.flow) set.flow = s2.flow;
    if (Object.keys(set).length) {
      // the names and roles typed on the panel outlive the re-draw
      form.querySelectorAll(".gc-table tbody tr").forEach((tr) => {
        const o = (p.openings || []).find((x) => Number(x.id) === Number(tr.dataset.id)); if (!o) return;
        const n = tr.querySelector(".gc-name"), r = tr.querySelector(".gc-role");
        if (n) o.name = n.value; if (r) o.role = r.value;
      });
      p.user_set = { ...(p.user_set || {}), ...changedAnswers(form), ...set };
      Object.assign(p, set);
      redraw(); if (scene) scene.refresh();
      if (saved !== null) queueAmend();
    }
    box.dataset.answered = "1"; delete box.dataset.wait;   // answered in the chat: the screen goes on by itself
    if (go) go.kick();
  }

  return { release, settle: () => settleIntake(box), update, preset, isNaming: () => naming,
    // RENDER FIRST: the screen goes on by itself once the part is named ("naming") and the chat has its answer to the
    // one question asked there ("ask"; answered, `preset` lets it go)
    hold: (why) => { if (!(why === "ask" && box.dataset.answered)) box.dataset.wait = why; },
    goOn: () => { if (box.dataset.wait === "naming") delete box.dataset.wait; if (go) go.kick(); } };
}

/** A sticker's words: its number and name, with the role when the name does not already say it. */
/* THE FLOW ARROW (the yacht, 11 Dec: drawn through the middle of the part, only its ends showed - four red lines out
   of the stern and one through the bow, read as marks). ONE ARROW, AHEAD OF THE PART: it ends a gap short of the face
   the flow meets first and points along the flow, clear of the part's box, sized from the box so it reads on a 32 m
   hull and a 40 mm bracket alike - a shaft and a flat two-line head. `bounds` [x0, x1, y0, y1, z0, z1] (metres),
   `axis` "+x" .. "-z". {pts: flat xyz, lines: vtk cells, dir}. Pure. */
export function flowArrow(bounds, axis) {
  const k = { x: 0, y: 1, z: 2 }[String(axis || "+x")[1]] ?? 0, sign = String(axis || "+x")[0] === "-" ? -1 : 1;
  const dir = [0, 0, 0]; dir[k] = sign;
  const size = [bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]];
  const diag = Math.hypot(size[0], size[1], size[2]) || 1;
  const len = 0.4 * Math.max(size[k], 0.3 * diag), gap = 0.1 * len, h = 0.15 * len;   // near enough to frame with it
  const mid = [(bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2, (bounds[4] + bounds[5]) / 2];
  const face = sign > 0 ? bounds[2 * k] : bounds[2 * k + 1];          // where the flow meets the part
  const tip = mid.slice(); tip[k] = face - sign * gap;
  const tail = mid.slice(); tail[k] = tip[k] - sign * len;
  const u = [0, 0, 0]; u[k === 2 ? 0 : 2] = 1;                        // the head lies in the upright plane
  const back = tip.map((v, i) => v - dir[i] * 2 * h);
  const pts = [...tail, ...tip, ...back.map((v, i) => v + u[i] * h), ...back.map((v, i) => v - u[i] * h)];
  return { pts, lines: [2, 0, 1, 2, 1, 2, 2, 1, 3], dir };
}

/* WHAT THE CAMERA FRAMES (dev, 12 Dec, the yacht: the arrow sat ahead of the bow but its tail was cut off by the
   viewer's edge - the camera framed the part only): the part's box grown to hold the flow arrow, when one is drawn.
   `bounds` [x0, x1, y0, y1, z0, z1], `arrow` flowArrow's result or null. Pure. */
export function frameBounds(bounds, arrow) {
  const out = bounds.slice();
  const pts = arrow && arrow.pts ? arrow.pts : [];
  for (let i = 0; i + 2 < pts.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      out[2 * k] = Math.min(out[2 * k], pts[i + k]);
      out[2 * k + 1] = Math.max(out[2 * k + 1], pts[i + k]);
    }
  }
  return out;
}

export function pinText(id, name, role) {
  const n = String(name || "").trim(), r = String(role || "");
  const said = r === "not_an_opening" ? "not an opening" : r;
  if (!n) return said ? `${id} ${said}` : String(id);
  return said && !n.toLowerCase().includes(said) ? `${id} ${n} (${said})` : `${id} ${n}`;
}

/** The names of a thermal model's placed parts beside their colours, in the stage's corner. */
function partsLegend(patches) {
  const el = document.createElement("div"); el.className = "gc-legend";
  el.style.cssText = "position:absolute;left:8px;bottom:8px;max-height:45%;overflow:auto;padding:6px 8px;"
    + "border-radius:6px;background:rgba(255,255,255,0.88);color:#161615;font-size:11px;line-height:1.5;z-index:2";
  const named = patches.filter((pt) => pt.name), rows = named.slice(0, 40);
  el.innerHTML = rows.map((pt) => {
    const c = (Array.isArray(pt.color) ? pt.color : body()).map((v) => Math.round(v * 255)).join(",");
    return `<div><span style="display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:6px;background:rgb(${c})"></span>${esc(pt.name)}</div>`;
  }).join("") + (named.length > rows.length ? `<div>and ${named.length - rows.length} more</div>` : "");
  return el;
}

function initScene(sessionId, box, surf, p) {
  const host = document.getElementById("gs-canvas-" + sessionId);
  const sceneBg = background();
  // the boot, the DPR, the resize policy, the mouse and the three-light rig all live in one
  // module now; this file keeps only what is about a PART
  // a press on a mark is a click on it, not the user taking the camera
  const canvas = mountCanvas(host, { background: sceneBg, background2: backgroundTop(), ignore: ".vt,.v-ov,.vm,.vm-group,.gs-legend" });
  const { ren, rw, apiRW, cam } = canvas;
  // SETTINGS CHANGED (Dark / Light, Charcoal / Neutral): the gradient behind the clear scene follows by itself; the
  // scene re-reads it for its snapshot and draws again
  onTheme(host, () => { canvas.sceneBg = background(); rw.render(); });
  const setRenderScale = canvas.setRenderScale;
  const overlay = makeOverlay(canvas);

  /* THE SKIN - shared vertices, smooth normals broken at sharp corners, from the worker; the
     older soup form still draws, flat */
  const skins = [], BODY = body();
  (surf.patches || []).forEach((pt) => {
    let pts, polys, normals = null;
    if (pt.polys_b64) { pts = b64f32(pt.points_b64); polys = b64u32(pt.polys_b64);
      if (pt.normals_b64) normals = b64f32(pt.normals_b64); }
    else { pts = b64f32(pt.positions_b64); const n = pts.length / 9;
      polys = new Uint32Array(n * 4);
      for (let t = 0; t < n; t++) { polys[t * 4] = 3; polys[t * 4 + 1] = t * 3; polys[t * 4 + 2] = t * 3 + 1; polys[t * 4 + 3] = t * 3 + 2; } }
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
    if (normals && normals.length === pts.length) {
      pd.getPointData().setNormals(vtk.Common.Core.vtkDataArray.newInstance({ name: "Normals", values: normals, numberOfComponents: 3 }));
    }
    const mapper = vtk.Rendering.Core.vtkMapper.newInstance(); mapper.setInputData(pd);
    const actor = vtk.Rendering.Core.vtkActor.newInstance(); actor.setMapper(mapper); actor.setPickable(true);
    const pr = actor.getProperty();
    // a thermal model's placed parts each carry a colour of their own; any other skin is one body
    const col = Array.isArray(pt.color) && pt.color.length === 3 ? pt.color : BODY;
    pr.setColor(col[0], col[1], col[2]); pr.setEdgeVisibility(false);
    pr.setInterpolationToPhong();
    pr.setAmbient(AMBIENT); pr.setDiffuse(DIFFUSE); pr.setSpecular(SPECULAR); pr.setSpecularPower(20);
    ren.addActor(actor);
    skins.push({ actor, pd, pts, polys });
  });
  /* THE PARTS - a thermal model drawn as its placed parts: the legend names each colour */
  if (surf.parts) host.appendChild(partsLegend(surf.patches || []));
  /* THE SHARP EDGES - dark hairlines where faces meet at an angle, and along open rims */
  let edgeCount = 0;
  if (surf.edges && surf.edges.lines_b64) {
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(b64f32(surf.edges.points_b64), 3);
    const lines = b64u32(surf.edges.lines_b64); pd.getLines().setData(lines); edgeCount = lines.length / 3;
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pp = ac.getProperty(); pp.setColor(...EDGE); pp.setLineWidth(1); pp.setLighting(false); pp.setOpacity(0.9);
    ren.addActor(ac);
  }
  cam.azimuth(45); cam.elevation(25);
  ren.resetCamera(); rw.render();
  const bs = ren.computeVisiblePropBounds();
  const diag = Math.max(Math.hypot(bs[1] - bs[0], bs[3] - bs[2], bs[5] - bs[4]), 1e-9);
  // THE FIT IS THE PART'S. The far-field box, when drawn, is many part-lengths wide; framing on
  // it would leave the part a speck in the middle.
  const partBounds = bs.slice();
  // what is framed: the part, and the flow arrow ahead of it on an external flow (frameBounds; set by refreshExternal)
  let frame = partBounds.slice();
  const centre = [(bs[0] + bs[1]) / 2, (bs[2] + bs[3]) / 2, (bs[4] + bs[5]) / 2];

  // THE FRAMING FOLLOWS THE CANVAS. The workbench grid gives the canvas its size a tick after
  // the stage is appended, so the first fit is made against a placeholder box; every size change
  // until the user has moved the camera re-fits, and after that only "Fit" does.
  // The whole part on screen with a margin, for the canvas's real shape (scene/fit.js).
  // (the see-through chat lies over the canvas's left once the part is shown: the part is framed in the room beside it)
  const gap = keepGap(host, cam, apiRW, () => rw.render());
  function fit() {
    if (!fitBounds(cam, frame, gap.aspect())) ren.resetCamera(frame);
    ren.resetCameraClippingRange();
    rw.render(); }
  /* THE OPENING VIEW: the drawing-office three-quarter view, framed on the part, with the axis the
     user says is up pointing up - the one they set for this check, else the one the check
     proposes (p.up_axis), else +Z */
  const upSel = box.querySelector("#gs-up-" + sessionId);
  let upAxis = (upSel && upSel.value) || "+z";
  function iso() {
    cam.setPosition(centre[0] - diag, centre[1] - diag, centre[2] + 0.8 * diag);
    cam.setFocalPoint(...centre); cam.setViewUp(0, 0, 1);
    orient(cam, upAxis, [-1, -1, 0.8]);
    fit();
  }
  canvas.fit = fit;             // re-frame on a size change until the user takes the camera
  if (upSel) upSel.onchange = () => { upAxis = upSel.value; saveUp("session", sessionId, upAxis); iso(); };
  const fitBtn = box.querySelector("#gs-fit-" + sessionId);
  if (fitBtn) fitBtn.onclick = () => iso();
  // THE TOOLBAR: View and Snapshot here, Measure wired below where the ruler is
  const tb = bindStageTools(box, sessionId, { ren, rw, apiRW, cam, sceneBg, upAxis: () => upAxis, fit, iso,
    measure: (on) => { if (on !== measuring) setMeasure(on); } });

  /* THE MARKS - small flat marks of a fixed size on screen (scene/marks.js), never balls sized to the
     part; marks that would overlap at this zoom are one mark with their count, which splits as the
     user zooms in. ONLY WHAT THE STEP IS ABOUT IS SHOWN: the openings of a flow part always (naming
     them is the step); an FEA part's marks only while their lines show in the panel - the joins and
     small gaps in their always-open section, the hot spots once their type is opened (they are
     refined automatically: nothing to answer), what is not in the shell once its fold is opened - and
     any line pointed at or chosen. Pointing at a type's line shows that type's marks for as long. */
  const panel = box.querySelector(".gc-panel");
  const form = panel.querySelector(".gc-form");
  let rowsShown = null;                 // the ids of the tagged lines the panel shows now, read lazily
  function shownRows() {
    if (!rowsShown) {
      rowsShown = new Set();
      panel.querySelectorAll(".fea-spot-row").forEach((r) => { if (!r.closest("[hidden]")) rowsShown.add(r.dataset.spot); });
    }
    return rowsShown;
  }
  const marks = makeMarks(canvas, overlay, {
    diag, shown: (key) => key.startsWith("o:") || key.startsWith("m:") || (panel.isConnected && shownRows().has(key.slice(2))) });
  // a fold opened or closed, a list drawn again, the panel gone after Proceed: the marks follow
  const watch = new MutationObserver(() => { rowsShown = null; marks.bump(); });
  watch.observe(panel, { subtree: true, childList: true, attributes: true, attributeFilter: ["hidden"] });
  panel.addEventListener("mouseover", (e) => {
    const b = e.target && e.target.closest && e.target.closest(".fea-fold-btn");
    const w = b && panel.contains(b) && b.closest("[data-fold]");
    if (!w) return;
    const ids = [w, ...w.querySelectorAll(".fea-spot-row")].filter((r) => r.matches(".fea-spot-row")).map((r) => "s:" + r.dataset.spot);
    if (ids.length) marks.hover(ids);
  });
  panel.addEventListener("mouseout", (e) => {
    const b = e.target && e.target.closest && e.target.closest(".fea-fold-btn");
    if (b && !(e.relatedTarget && b.contains(e.relatedTarget))) marks.hover(null);
  });

  /* THE STICKERS - a numbered mark on every opening, at the position the check measured. It is the
     thing to click: never hidden by the part, only dimmed when its mouth faces away from the camera,
     and gone entirely on an external case. */
  const pins = [];
  let sel = null;
  function centreOf(o) {
    return o.centroid_m && o.centroid_m.length === 3 ? o.centroid_m : (o.centroid_mm || [0, 0, 0]).map((v) => v / 1000);
  }
  function addPin(o) {
    const c = centreOf(o), n = o.normal || [0, 0, 1];
    const el = document.createElement("div"); el.className = "gc-pin vm-chip"; el.textContent = pinText(o.id, o.name, o.role);
    el.title = "opening " + o.id + " - click to select";
    el.onclick = (ev) => { ev.stopPropagation(); select(o.id); };
    const pn = { id: o.id, o: { id: o.id, c, n }, el };
    // a hole that is not an opening has no sticker (Areen, 11 Dec), and a body in a flow has none at all
    marks.add({ id: "o:" + o.id, el, at: () => pn.o.c, normal: () => pn.o.n,
      hidden: () => (form.querySelector(".gc-flow") || {}).value === "external" || roleOf(o.id) === CLOSED });
    pins.push(pn);
  }
  function roleOf(id) { return (form.querySelector(`.gc-table tr[data-id="${Number(id)}"] .gc-role`) || {}).value || ""; }
  function removePin(id) {
    const k = pins.findIndex((pn) => pn.id === id); if (k < 0) return;
    marks.remove("o:" + id); pins.splice(k, 1);
    if (sel === id) sel = null;
    rw.render();
  }
  function rows() { return [...form.querySelectorAll(".gc-table tbody tr")]; }
  /* WHICH IS WHICH ON THE PICTURE (CHECK-2): every sticker says its opening's name and, when the name does not
     say it, its role - "2 outlet_1", "3 feed (inlet)" - and follows the table as the user renames or flips it */
  function labelPins() {
    rows().forEach((tr) => {
      const pn = pins.find((x) => x.id === Number(tr.dataset.id)); if (!pn) return;
      const name = tr.querySelector(".gc-name"), role = tr.querySelector(".gc-role");
      pn.el.textContent = pinText(pn.id, name ? name.value : "", role ? role.value : "");
    });
  }
  // a role set to "not an opening" (the keyboard can still reach it) is a Remove: its line and sticker go
  const followRows = () => { followOpenings(form); if (sel != null && roleOf(sel) === CLOSED) select(sel); marks.bump(); rw.render(); };
  form.addEventListener("input", labelPins);
  form.addEventListener("change", (e) => { labelPins(); if (e.target && e.target.classList && e.target.classList.contains("gc-role")) followRows(); });
  function select(id) {
    sel = sel === id ? null : id;
    pins.forEach((pn) => pn.el.classList.toggle("sel", pn.id === sel));
    marks.select(sel == null ? null : "o:" + sel);
    rows().forEach((tr) => { const on = Number(tr.dataset.id) === sel; tr.classList.toggle("sel", on);
      if (on) { tr.scrollIntoView({ block: "nearest" }); const inp = tr.querySelector(".gc-name"); if (inp && !inp.disabled) inp.focus({ preventScroll: true }); } });
    rw.render();
  }
  /* AN FEA PART'S MARKS (the server's fea.measure, FEA build step 3, with the assembly's joins and the
     shell's regions in the same shape): a mark on every hole, fillet, notch and sharp inside corner
     the mesh will be refined at, every place two parts meet, every region not in the shell. Shown
     only - a mark lights its line in the panel and nothing more. Its tag and what it is show beside
     it when it is pointed at or chosen. */
  let spots = [];
  function setSpots(list) {
    spots.forEach((s) => marks.remove("s:" + s.id));
    spots = [];
    (list || []).forEach(addSpot);
    bindMeasure(panel, lightSpot);
    rw.render();
  }
  function addSpot(h) {
    if (!h.at_mm || h.at_mm.length !== 3) return;
    const c = h.at_mm.map((v) => v / 1000);
    const type = String(h.type || "");
    const el = document.createElement("div");
    el.className = "fea-spot " + markKind(type) + (type.startsWith("interface_") ? " fea-itf" : "")
      + (type.startsWith("shell_") ? " fea-shell-pin " + type : "");
    el.dataset.spot = String(h.id);
    el.setAttribute("aria-label", `${h.id}: ${markWords(h)}`);
    const words = markWords(h) + (h.capped ? ", refinement capped" : "");
    el.innerHTML = `<span class="vm-l">${esc(String(h.id))}<i>${esc(words)}</i></span>`;
    el.onclick = (ev) => { ev.stopPropagation(); lightSpot(h.id); };
    marks.add({ id: "s:" + h.id, el, at: c });
    spots.push({ id: h.id, c, el });
  }
  /** A tagged line pointed at (`how` "hover": its mark shows while the pointer stays, null ends it)
   *  or chosen, on the part or in the panel (its mark and its line light up). */
  function lightSpot(id, how) {
    if (how === "hover") { marks.hover(id == null ? null : "s:" + id); return; }
    spots.forEach((s) => s.el.classList.toggle("sel", s.id === id));
    marks.select(id == null ? null : "s:" + id);
    lightSpotRow(panel, id);
  }
  if (p.hot_spots) setSpots(p.hot_spots);

  /* SHSTAGE-4: THE MID-SURFACE over the part (cad/shell_preview overlay.json), each triangle coloured by
     the wall it stands for on the muted ramp the panel's legend shows, and the open edges as red marks.
     Shown while the effective choice is Shell: the part turns see-through so the surface inside reads. */
  let shellActors = [], shellOn = false;
  function clearShell() { shellActors.forEach((a) => ren.removeActor(a)); shellActors = []; }
  function setShell(ov, k) {
    clearShell();
    if (!ov || !ov.xyz) { rw.render(); return; }
    const s = (Number(k) || 1) / 1000;
    const xyz = b64f32(ov.xyz), tri = b64u32(ov.tri), wall = b64f32(ov.wall);
    const pts = new Float32Array(xyz.length); for (let i = 0; i < xyz.length; i++) pts[i] = xyz[i] * s;
    const nt = tri.length / 3, polys = new Uint32Array(nt * 4), cols = new Uint8Array(nt * 3);
    for (let t = 0; t < nt; t++) {
      polys[t * 4] = 3; polys[t * 4 + 1] = tri[t * 3]; polys[t * 4 + 2] = tri[t * 3 + 1]; polys[t * 4 + 3] = tri[t * 3 + 2];
      const c = wallColour(wall[t], ov.t_min, ov.t_max);
      cols[t * 3] = Math.round(c[0] * 255); cols[t * 3 + 1] = Math.round(c[1] * 255); cols[t * 3 + 2] = Math.round(c[2] * 255);
    }
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
    pd.getCellData().setScalars(vtk.Common.Core.vtkDataArray.newInstance({ name: "wall", values: cols, numberOfComponents: 3 }));
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    mp.setScalarModeToUseCellData(); mp.setColorModeToDirectScalars();
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pr = ac.getProperty(); pr.setAmbient(0.35); pr.setDiffuse(0.7); pr.setSpecular(0.05);
    ren.addActor(ac); shellActors.push(ac);
    const open = (ov.open_at_mm || []).filter((q) => q && q.length === 3);
    if (open.length) {
      const opd = vtk.Common.DataModel.vtkPolyData.newInstance();
      opd.getPoints().setData(Float32Array.from(open.flat().map((v) => v * s)), 3);
      const verts = new Uint32Array(open.length * 2); open.forEach((_q, i) => { verts[i * 2] = 1; verts[i * 2 + 1] = i; });
      opd.getVerts().setData(verts);
      const omp = vtk.Rendering.Core.vtkMapper.newInstance(); omp.setInputData(opd);
      const oac = vtk.Rendering.Core.vtkActor.newInstance(); oac.setMapper(omp); oac.setPickable(false);
      // flat dots of a fixed size on screen, like every other mark (never shaded balls)
      const op = oac.getProperty(); op.setColor(...SHELL_OPEN); op.setPointSize(4); op.setLighting(false);
      ren.addActor(oac); shellActors.push(oac);
    }
    showShell(shellOn);
  }
  function showShell(on) {
    shellOn = !!on;
    const drawn = shellOn && shellActors.length > 0;
    shellActors.forEach((a) => a.setVisibility(drawn));
    skins.forEach((sk) => sk.actor.getProperty().setOpacity(drawn ? 0.22 : 1));
    rw.render();
  }

  /* LOOK INTO A MOUTH - the close-up the pictures had, now a camera move: from outside, straight
     down the opening's normal, framed on it */
  function look(id) {
    const pn = pins.find((x) => x.id === id); if (!pn) return;
    const { c, n } = pn.o;
    cam.setFocalPoint(c[0], c[1], c[2]);
    cam.setPosition(c[0] + n[0] * 0.9 * diag, c[1] + n[1] * 0.9 * diag, c[2] + n[2] * 0.9 * diag);
    // the chosen up stays up, unless the mouth faces straight along it
    const u = upVector(upAxis), along = Math.abs(n[0] * u[0] + n[1] * u[1] + n[2] * u[2]);
    cam.setViewUp(...(along < 0.9 ? u : (Math.abs(u[2]) > 0.5 ? [0, 1, 0] : [0, 0, 1])));
    ren.resetCameraClippingRange(); cam.zoom(1.6); rw.render();
    canvas.touched = true;
    if (sel !== id) select(id);
  }

  /* ADDING A STICKER: click the part where the opening is. The click is a ray through the clicked
     pixel, read against the check's own holes (cad/open_ends on the server - the same holes the
     upload's stickers come from), in this order: the hole the ray looks into - through it, where
     there is no surface to click, or onto the end face around it - else the measured flat face
     the click lands on, else the hole nearest the spot clicked. Each carries a real centre, size
     and direction. When none is there the sticker is never dropped on the wall: the stage asks
     for the hole's edge instead - two more clicks on its rim - and the circle through the three
     points is the opening. Esc cancels. When the user says the file is the fluid volume itself,
     its mouths are faces, not holes, and only the measured faces are read. */
  let addMode = false, downXY = null;
  let trace = null;                                  // the rim points clicked so far, while tracing
  const traceDots = [];
  const ADD_HINT = "then click the part where it is";
  const TRACE_HINT = "Couldn't find a hole here: click 2 more points around its edge";
  function hint(text) { const th = form.querySelector(".gc-tools-hint"); if (th) th.textContent = text; }
  function setAddMode(on, said) {
    addMode = on;
    endTrace();
    if (on && measuring) setMeasure(false);
    const b = form.querySelector(".gc-add"); if (b) { b.classList.toggle("armed", on); b.textContent = on ? "Click the part…" : "Add an opening"; }
    host.style.cursor = on ? "crosshair" : "";
    hint(on ? "click the spot on the part where the opening is (dragging still turns it)" : (said || ADD_HINT));
    if (on) setTimeout(clicksNow, 30);               // read the skin while the user aims, not on the click
  }
  // what a click is read against: the skin's triangles and the check's holes, read once
  let clicks = null;
  function clicksNow() {
    if (!clicks) clicks = clickIndex(skins.map((s) => ({ pts: s.pts, polys: s.polys })), p.holes || []);
    return clicks;
  }
  /** The ray through a point on the canvas, from the camera into the scene, in the skin's units.
   *  It starts at the camera, not at the near clipping plane, which a camera moved without a
   *  re-fit can leave beyond the part. */
  function rayAt(clientX, clientY) {
    const rect = host.getBoundingClientRect(), size = apiRW.getSize();
    const x = (clientX - rect.left) / rect.width, y = 1 - (clientY - rect.top) / rect.height;
    const aspect = size[0] / Math.max(size[1], 1);
    const a = ren.normalizedDisplayToWorld(x, y, 0, aspect), b = ren.normalizedDisplayToWorld(x, y, 1, aspect);
    const dir = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], L = Math.hypot(dir[0], dir[1], dir[2]) || 1;
    const cp = cam.getPosition();
    const back = ((a[0] - cp[0]) * dir[0] + (a[1] - cp[1]) * dir[1] + (a[2] - cp[2]) * dir[2]) / L;
    return { origin: [a[0] - dir[0] / L * back, a[1] - dir[1] / L * back, a[2] - dir[2] / L * back], dir };
  }
  const r6 = (v) => Math.round(v * 1e6) / 1e6, r2 = (v) => Math.round(v * 100) / 100;
  /** The measured flat face that is this hole, when the measuring step measured it: the same
   *  direction, centre and size. A STEP file's faces are exact, so theirs are the numbers. */
  function measuredAs(h) {
    const n = h.normal, c = h.centroid_m, d = (h.diameter_mm || 0) / 1000;
    return (p.faces || []).find((f) => {
      const fn = f.normal || [0, 0, 1], fc = f.centroid_m || (f.centroid_mm || [0, 0, 0]).map((v) => v / 1000);
      const fd = (f.diameter_mm || 0) / 1000;
      return Math.abs(fn[0] * n[0] + fn[1] * n[1] + fn[2] * n[2]) >= 0.95 && Math.abs(fd - d) <= 0.1 * d
        && Math.hypot(fc[0] - c[0], fc[1] - c[1], fc[2] - c[2]) <= 0.1 * d;
    }) || null;
  }
  /** A new opening on a hole, as the check measured it: centre, size, which way it faces. */
  function addHole(h) {
    const f = measuredAs(h);
    if (f) return place(fromFace(f, { open_end: true }));
    const id = nextId();
    return place({ id, name: `opening_${id}`, role: "outlet", shape: h.shape, kind: h.kind, confidence: 0.5,
      centroid_m: h.centroid_m, centroid_mm: h.centroid_mm, normal: h.normal,
      diameter_mm: h.diameter_mm, width_mm: h.width_mm, height_mm: h.height_mm,
      // an annular mouth: the centre body standing in it, so the opening confirmed is the ring
      inner_diameter_mm: h.inner_diameter_mm, flow_area_mm2: h.flow_area_mm2,
      added: true, snapped: true, open_end: true });
  }
  /** What a click does, along the ray through the clicked pixel (see above): the opening it
   *  added, or null - nothing met, or the stage now asking for the hole's edge. */
  function addAt(ray) {
    const idx = clicksNow();
    if (trace) return traceAt(snapAt({ ...idx, holes: [] }, ray).hit, ray.origin);
    const fluid = (form.querySelector(".gc-kind") || {}).value === "fluid-domain";
    const s = snapAt(fluid ? { ...idx, holes: [] } : idx, ray);
    if (s.through) return done(addHole(s.through), "Snapped to the hole there.");
    if (!s.hit) return null;
    const face = faceAt(s.hit.point, s.hit.normal);
    if (face) return done(place(fromFace(face)), "");
    if (s.near) return done(addHole(s.near), "Snapped to the hole there.");
    trace = [];
    return traceAt(s.hit, ray.origin);
  }
  function done(o, said) { setAddMode(false, said); return o; }
  /** TRACING A HOLE the check did not find: each click is a point on its rim; at the third, the
   *  circle through them is the opening - its centre, its diameter, and the three points' plane
   *  turned to face the viewer, who clicked from outside the part. */
  function traceAt(hit, viewer) {
    if (!hit) return null;
    trace.push(hit.point);
    const dot = dotActor(hit.point, SEL, 7);
    ren.addActor(dot); traceDots.push(dot); rw.render();
    if (trace.length < 3) {
      hint(trace.length === 1 ? TRACE_HINT : "click 1 more point around its edge (Esc cancels)");
      return null;
    }
    const c = circleThrough(trace[0], trace[1], trace[2], viewer);
    if (!c) {                                        // three points in a line make no circle
      trace.pop(); ren.removeActor(traceDots.pop()); rw.render();
      hint("Those points lie in a line: click another point around the edge");
      return null;
    }
    const id = nextId();
    const o = place({ id, name: `opening_${id}`, role: "outlet", shape: "circle", kind: "traced", confidence: 0.5,
      centroid_m: c.centre.map(r6), centroid_mm: c.centre.map((v) => r2(v * 1000)), normal: c.normal.map((v) => Math.round(v * 1e5) / 1e5),
      diameter_mm: r2(c.diameter * 1000), added: true, snapped: true, traced: true });
    return done(o, "Placed on the circle through your three points.");
  }
  function endTrace() {
    trace = null;
    if (traceDots.length) { traceDots.splice(0).forEach((a) => ren.removeActor(a)); rw.render(); }
  }
  function onKey(e) {
    if (e.key !== "Escape") return;
    if (addMode) setAddMode(false);
    if (measuring) setMeasure(false);
  }
  document.addEventListener("keydown", onKey);
  function nextId() { return Math.max(0, ...(p.openings || []).map((o) => Number(o.id) || 0)) + 1; }
  function fromFace(f, extra) {
    const id = nextId();
    return { id, name: `opening_${id}`, role: "outlet", shape: f.shape, kind: f.kind, confidence: 0.5,
      centroid_m: f.centroid_m, centroid_mm: f.centroid_mm, normal: f.normal,
      diameter_mm: f.diameter_mm, width_mm: f.width_mm, height_mm: f.height_mm,
      inner_diameter_mm: f.inner_diameter_mm, flow_area_mm2: f.flow_area_mm2,
      added: true, snapped: true, ...extra };
  }
  /** The measured flat face a point on the part lies on, or null. Of concentric faces - a coaxial
   *  fitting's inner and outer port share a centre - the smallest one that still reaches the
   *  point is the one clicked; a face turned away from the clicked surface is never it. */
  function faceAt(point, normal) {
    let best = null, bestHalf = Infinity, bestD = Infinity;
    (p.faces || []).forEach((f) => {
      const fn = f.normal || [0, 0, 1];
      if (normal && (fn[0] * normal[0] + fn[1] * normal[1] + fn[2] * normal[2]) < 0.5) return;
      const fc = f.centroid_m || (f.centroid_mm || [0, 0, 0]).map((v) => v / 1000);
      const half = Math.max(f.width_mm || 0, f.height_mm || 0, f.diameter_mm || 0) / 1000 / 2;
      const dd = Math.hypot(point[0] - fc[0], point[1] - fc[1], point[2] - fc[2]);
      if (dd > 1.1 * half + 0.003) return;                // the point is not on this face (a tenth of slack)
      if (half < bestHalf || (half === bestHalf && dd < bestD)) { best = f; bestHalf = half; bestD = dd; }
    });
    return best;
  }
  /** A new opening at a point on the part (the support hook's way in): on the measured flat face
   *  there, else the point itself, with its size left for the user to type. Returns the opening. */
  function add(point, normal) {
    const face = faceAt(point, normal);
    if (face) return place(fromFace(face));
    const id = nextId();
    return place({ id, name: `opening_${id}`, role: "outlet", shape: "unknown", kind: "picked", confidence: 0.3,
      centroid_m: point.slice(), centroid_mm: point.map((v) => r2(v * 1000)), normal: normal.slice(), added: true });
  }
  /** The new opening's row and pin, selected - or, when the place clicked is a hole already read as not an
   *  opening, THAT opening brought back (its own number, an outlet again) rather than a second one beside it. */
  function place(o) {
    const back = closedAt(o);
    if (back) return revive(back);
    p.openings = [...(p.openings || []), o];
    const tbody = form.querySelector(".gc-table tbody");
    if (tbody) { tbody.insertAdjacentHTML("beforeend", rowHtml(o, p)); }
    else {
      // the first opening on a part that had none: the table takes the "no openings" note's
      // place, and the Add button beside it stays
      const table = `<div class="fea-sub-h gc-open-h">Openings <span class="fea-spot-n gc-open-n">1</span></div>
        <table class="gc-table">${tableHead()}<tbody>${rowHtml(o, p)}</tbody></table><div class="gc-closed-note" hidden></div>`;
      const note = form.querySelector(".gc-int .gc-note");
      if (note) note.outerHTML = table; else form.querySelector(".gc-int").insertAdjacentHTML("afterbegin", table);
    }
    addPin(o); rebind(); select(o.id); rw.render();
    edited();
    return o;
  }
  /** A hidden opening (not an opening) at the place of a new one: the same hole - their centres closer than half
   *  the larger of the two - or null. */
  function closedAt(o) {
    const c = centreOf(o), size = (q) => Math.max(q.diameter_mm || 0, q.width_mm || 0, q.height_mm || 0) / 1000;
    let best = null, bestD = Infinity;
    (p.openings || []).forEach((q) => {
      if (roleOf(q.id) !== CLOSED) return;
      const qc = centreOf(q), dd = Math.hypot(c[0] - qc[0], c[1] - qc[1], c[2] - qc[2]);
      const reach = Math.max(0.5 * Math.max(size(o), size(q)), 1e-3 * diag);
      if (dd <= reach && dd < bestD) { best = q; bestD = dd; }
    });
    return best;
  }
  function revive(q) {
    const role = form.querySelector(`.gc-table tr[data-id="${Number(q.id)}"] .gc-role`);
    if (role) role.value = "outlet";
    q.role = "outlet";
    followOpenings(form); labelPins(); marks.bump();
    if (sel !== Number(q.id)) select(Number(q.id));
    rw.render();
    edited();
    return q;
  }
  /** REMOVE: an opening the user added goes altogether; one the check found becomes "not an opening" - its line and
   *  its sticker go at once, and the confirm still sends it as such (a hole the fluid does not pass). */
  function remove(id) {
    const tr = form.querySelector(`.gc-table tr[data-id="${id}"]`);
    if (tr && !tr.dataset.added) {
      const role = tr.querySelector(".gc-role"); if (role) role.value = CLOSED;
      if (sel === Number(id)) select(Number(id));
      followOpenings(form); marks.bump(); rw.render();
      edited();
      return;
    }
    p.openings = (p.openings || []).filter((o) => Number(o.id) !== Number(id));
    tr?.remove();
    removePin(Number(id));
    followOpenings(form);
    edited();
  }
  // an opening added, removed or brought back is a change to the answer, as a typed one is (amend, after Proceed)
  function edited() { form.dispatchEvent(new Event("change")); }
  host.addEventListener("pointerdown", (e) => { downXY = [e.clientX, e.clientY]; }, true);
  host.addEventListener("pointerup", (e) => {
    if (!(addMode || measuring) || !downXY) return;
    if (e.target && e.target.closest && e.target.closest(".vm,.vm-group,.vt,.v-ov,.gs-legend")) return;
    if (Math.hypot(e.clientX - downXY[0], e.clientY - downXY[1]) > 6) return;
    if (measuring) measureAt(e.clientX, e.clientY);
    else addAt(rayAt(e.clientX, e.clientY));
  }, true);
  /* THE FACE PICK (viewer/face_pick.js): once the stage is settled, a plain click on the part names the face there
     and lights it; adding an opening and measuring keep the click while they are on */
  bindStage(sessionId, box, () => skins.map((s) => s.pd));
  const detachPick = attachView({ ren, rw, skin: () => skins.map((s) => s.pd) });
  let toolAtDown = false;              // read at the press: the click that ends adding an opening is not a pick
  host.addEventListener("pointerdown", () => { toolAtDown = addMode || measuring; }, true);
  host.addEventListener("pointerup", (e) => {
    if (toolAtDown || addMode || measuring || !facePickReady() || e.button > 0 || !isClick(downXY, [e.clientX, e.clientY])) return;
    if (e.target && e.target.closest && e.target.closest(".vm,.vm-group,.vt,.v-ov,.gs-legend")) return;
    pickAt(hitOn(clicksNow(), rayAt(e.clientX, e.clientY)));
  }, true);

  /* MEASURING: two clicks on the part draw a thin line between them, a dot at each end and the
     distance beside it, in the unit the sizes are shown in. A click within a few pixels of a
     hole's edge lands on that edge, so a hole's width across is two clicks. A third click starts
     a new measurement; Esc or the button ends it. It sends nothing and changes nothing the user
     confirms - a ruler, not an answer. */
  let measuring = false;
  const measurePts = [], measureActors = [];
  let measureLabel = null;
  const RIM_SNAP_PX = 8;
  const measVal = box.querySelector("#gs-meas-val-" + sessionId), measNote = box.querySelector("#gs-meas-note-" + sessionId);
  const MEASURE_NOTE = measNote ? measNote.textContent : "";
  function setMeasure(on) {
    measuring = on;
    clearMeasure();
    if (on && addMode) setAddMode(false);
    // the toolbar's Measure is the switch: ending the ruler any other way closes its overlay too
    if (!on && tb && tb.current() === "measure") tb.close();
    if (on && tb && tb.current() !== "measure") tb.open("measure");
    host.style.cursor = on ? "crosshair" : "";
    hint(ADD_HINT);
  }
  function clearMeasure() {
    measurePts.length = 0;
    measureActors.splice(0).forEach((a) => ren.removeActor(a));
    if (measureLabel) { measureLabel.remove(); measureLabel = null; }
    showMeasured();
    rw.render();
  }
  /** The overlay says the distance, and what to click next. */
  function showMeasured() {
    if (!measVal) return;
    const m = measuredNow();
    measVal.textContent = m.label || "-";
    if (measNote) measNote.textContent = m.label ? "Click again to start a new one." : (measurePts.length ? "Now click the second point." : MEASURE_NOTE);
  }
  const measClear = box.querySelector("#gs-meas-clear-" + sessionId);
  if (measClear) measClear.onclick = () => clearMeasure();
  /** Whether a point is in front of the camera (whatever the clipping planes say). */
  function inFront(pt) {
    const cp = cam.getPosition(), dop = cam.getDirectionOfProjection();
    return (pt[0] - cp[0]) * dop[0] + (pt[1] - cp[1]) * dop[1] + (pt[2] - cp[2]) * dop[2] > 0;
  }
  /** Where a point of the part is on the screen, in client pixels; null when it is behind the camera. */
  function screenOf(pt) {
    if (!inFront(pt)) return null;
    const size = apiRW.getSize(), rect = host.getBoundingClientRect();
    const nd = ren.worldToNormalizedDisplay(pt[0], pt[1], pt[2], size[0] / size[1]);
    return [rect.left + nd[0] * rect.width, rect.top + (1 - nd[1]) * rect.height];
  }
  /** The hole edge point nearest a click on the screen, within RIM_SNAP_PX, that the camera can
   *  see (nothing of the part stands between them), or null. */
  function rimPointNear(clientX, clientY) {
    let best = null, bestD = RIM_SNAP_PX;
    for (const h of p.holes || []) {
      for (const pt of [...(h.loop_m || []), ...(h.outer_m || [])]) {
        const sp = screenOf(pt);
        if (!sp) continue;
        const dd = Math.hypot(sp[0] - clientX, sp[1] - clientY);
        if (dd < bestD) { best = pt; bestD = dd; }
      }
    }
    if (!best) return null;
    const cp = cam.getPosition(), dir = [best[0] - cp[0], best[1] - cp[1], best[2] - cp[2]];
    const L = Math.hypot(dir[0], dir[1], dir[2]);
    const hit = snapAt({ ...clicksNow(), holes: [] }, { origin: cp, dir }).hit;
    return hit && hit.t < L - 1e-4 * diag ? null : best;      // hidden behind the part: not it
  }
  /** One measuring click at a point on the canvas: the point it lands on (a hole's edge when one
   *  is that close), and - at the second - the line, the dots and the distance. */
  function measureAt(clientX, clientY) {
    const pt = rimPointNear(clientX, clientY) || (snapAt({ ...clicksNow(), holes: [] }, rayAt(clientX, clientY)).hit || {}).point;
    if (!pt) return null;
    if (measurePts.length >= 2) clearMeasure();               // a third click starts again
    measurePts.push(pt);
    showMeasured();
    const ac = dotActor(pt, SEL, 6);
    ren.addActor(ac); measureActors.push(ac);
    if (measurePts.length === 2) {
      const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
      pd.getPoints().setData(Float32Array.from([...measurePts[0], ...measurePts[1]]), 3);
      pd.getLines().setData(Uint32Array.from([2, 0, 1]));
      const lm = vtk.Rendering.Core.vtkMapper.newInstance(); lm.setInputData(pd);
      const la = vtk.Rendering.Core.vtkActor.newInstance(); la.setMapper(lm); la.setPickable(false);
      const lp = la.getProperty(); lp.setColor(SEL[0], SEL[1], SEL[2]); lp.setLineWidth(1.5); lp.setLighting(false);
      ren.addActor(la); measureActors.push(la);
      measureLabel = document.createElement("div");
      measureLabel.className = "gc-mlabel";
      measureLabel.textContent = measuredNow().label;
      host.appendChild(measureLabel);
    }
    rw.render();
    return measuredNow();
  }
  /** The measurement as it stands: its points, its length in the reading's millimetres, and the
   *  words beside the line - the number as the sizes on the form show it, in the file's unit. */
  function measuredNow() {
    if (measurePts.length < 2) return { points: measurePts.slice(), mm: null, label: null };
    const [a, b] = measurePts;
    const mm = Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]) * 1000;
    return { points: measurePts.slice(), mm, label: `${shown(mm, p)} ${unitOf(p)}` };
  }
  const mline = box.querySelector(".v-mline");
  function placeMeasureLabel(aspect, rect) {
    const two = !!measureLabel && measurePts.length === 2;
    const ok = two && measurePts.every(inFront);
    if (mline) mline.toggleAttribute("hidden", !ok);
    if (!measureLabel) return;
    measureLabel.style.display = ok ? "" : "none";
    if (!ok) return;
    const [a, b] = measurePts.map((pt) => { const nd = ren.worldToNormalizedDisplay(pt[0], pt[1], pt[2], aspect);
      return [nd[0] * rect.width, (1 - nd[1]) * rect.height]; });
    if (mline) { const ln = mline.firstElementChild;
      ln.setAttribute("x1", a[0]); ln.setAttribute("y1", a[1]); ln.setAttribute("x2", b[0]); ln.setAttribute("y2", b[1]); }
    measureLabel.style.left = ((a[0] + b[0]) / 2) + "px"; measureLabel.style.top = ((a[1] + b[1]) / 2) + "px";
  }

  /* the form is re-drawn when the model's labels arrive, so its controls are re-bound then */
  function rebind() {
    rows().forEach((tr) => {
      const n = tr.querySelector(".gc-n"); if (n) { n.title = "click to look into this opening"; n.onclick = () => look(Number(tr.dataset.id)); }
      const x = tr.querySelector(".gc-x"); if (x) x.onclick = () => remove(Number(tr.dataset.id));
      if (!tr.dataset.bound) {
        tr.dataset.bound = "1";
        tr.addEventListener("focusin", () => { const id = Number(tr.dataset.id); if (sel !== id) select(id); });
        // a line clicked anywhere opens it (its editor, in the information tab) and lights its sticker
        tr.addEventListener("click", (e) => {
          if (e.target.closest && e.target.closest(".gc-n,.gc-x")) return;
          const id = Number(tr.dataset.id); if (sel !== id) select(id);
        });
      }
    });
    const addBtn = form.querySelector(".gc-add"); if (addBtn) addBtn.onclick = () => setAddMode(!addMode);
    // pins follow the rows: a row without a pin gets one, a pin without a row goes
    const ids = new Set(rows().map((tr) => Number(tr.dataset.id)));
    pins.slice().forEach((pn) => { if (!ids.has(pn.id)) removePin(pn.id); });
    (p.openings || []).forEach((o) => { if (ids.has(Number(o.id)) && !pins.some((pn) => pn.id === Number(o.id))) addPin(o); });
    // the stickers say the names the rows hold now (a re-draw brings the model's names), and the rows that are not
    // openings go out of sight
    labelPins(); followOpenings(form); marks.bump();
  }
  rebind();

  /* A BODY IN A FLOW: an arrow for the way the fluid travels and the far-field box the mesh
     will be built in, both drawn from the form and redrawn as the user changes it. */
  let decor = [];
  let arrowNow = null;
  function clearDecor() { decor.forEach((a) => ren.removeActor(a)); decor = []; arrowNow = null; }
  function lineActor(pts, lines, color, width) {
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(Float32Array.from(pts), 3); pd.getLines().setData(Uint32Array.from(lines));
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pp = ac.getProperty(); pp.setColor(...color); pp.setLineWidth(width); pp.setLighting(false);
    ren.addActor(ac); decor.push(ac); return ac;
  }
  /* the framed box changed (the arrow drawn, moved or gone): re-fit while the user has not taken the camera */
  function reframe(next) {
    if (next.every((v, i) => v === frame[i])) return;
    frame = next;
    if (!canvas.touched) fit();
  }
  function refreshExternal() {
    clearDecor();
    const flowSel = form.querySelector(".gc-flow");
    const external = !!flowSel && flowSel.value === "external";
    marks.bump();                       // an external case hides the stickers (their `hidden`)
    if (!external) { reframe(partBounds.slice()); rw.render(); return; }
    const ex = readExternal(form, p);
    const axis = ex.flow_axis && ex.flow_axis !== "unknown" ? ex.flow_axis : "+x";
    const k = { x: 0, y: 1, z: 2 }[axis[1]], sign = axis[0] === "-" ? -1 : 1;
    const size = [partBounds[1] - partBounds[0], partBounds[3] - partBounds[2], partBounds[5] - partBounds[4]];
    const L = (ex.reference_length_mm || 0) > 0 ? ex.reference_length_mm / 1000 : (size[k] || diag);
    arrowNow = flowArrow(partBounds, axis);
    lineActor(arrowNow.pts, arrowNow.lines, SEL, 3);
    reframe(frameBounds(partBounds, arrowNow));       // the arrow is framed with the part, never cut off
    const e = ex.extents || {};
    const lo = partBounds.filter((_, i) => i % 2 === 0), hi = partBounds.filter((_, i) => i % 2 === 1);
    const up = (sign > 0 ? e.upstream : e.downstream) || 5, down = (sign > 0 ? e.downstream : e.upstream) || 5;
    lo[k] -= up * L; hi[k] += down * L;
    const vert = k === 2 ? 1 : 2, side = [0, 1, 2].find((i) => i !== k && i !== vert);
    lo[side] -= (e.lateral || 5) * L; hi[side] += (e.lateral || 5) * L;
    hi[vert] += (e.vertical || 5) * L;
    if (!ex.grounded) lo[vert] -= (e.vertical || 5) * L;
    const P = [[lo[0], lo[1], lo[2]], [hi[0], lo[1], lo[2]], [hi[0], hi[1], lo[2]], [lo[0], hi[1], lo[2]],
               [lo[0], lo[1], hi[2]], [hi[0], lo[1], hi[2]], [hi[0], hi[1], hi[2]], [lo[0], hi[1], hi[2]]];
    const E = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]];
    lineActor(P.flat(), E.flatMap(([a, b]) => [2, a, b]), [0.686, 0.682, 0.635], 1);
    if (ex.grounded) {
      const g = lo[vert], Q = P.filter((q) => q[vert] === g);
      lineActor(Q.flat(), [2, 0, 2, 2, 1, 3], [0.686, 0.682, 0.635], 1);
    }
    rw.render();
  }
  panel.addEventListener("change", (ev) => { if (ev.target.closest(".gc-flow,.gc-axis,.gc-ground,.gc-ext")) refreshExternal(); });
  panel.addEventListener("input", (ev) => { if (ev.target.closest(".gc-ref,.gc-extents")) refreshExternal(); });
  refreshExternal();

  /* THE AXES - bottom right, the X, Y and Z of the part turning with it, so the user always
     knows which way the part's coordinates run. Drawn as a small overlay from the camera's
     frame: an axis pointing away from the viewer is dimmed. */
  const axesEl = box.querySelector(".gc-axes");
  const axesLines = axesEl ? ["x", "y", "z"].map((k) => [axesEl.querySelector("line.ax-" + k), axesEl.querySelector("text.ax-" + k)]) : [];
  let axesNow = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };
  function drawAxes() {
    if (!axesEl) return;
    const dir = cam.getDirectionOfProjection(), up = cam.getViewUp();
    const right = [dir[1] * up[2] - dir[2] * up[1], dir[2] * up[0] - dir[0] * up[2], dir[0] * up[1] - dir[1] * up[0]];
    const rl = Math.hypot(right[0], right[1], right[2]) || 1;
    right[0] /= rl; right[1] /= rl; right[2] /= rl;
    const upp = [right[1] * dir[2] - right[2] * dir[1], right[2] * dir[0] - right[0] * dir[2], right[0] * dir[1] - right[1] * dir[0]];
    const C = 42, L = 28;
    axesNow = {};
    ["x", "y", "z"].forEach((k, i) => {
      // the world axis i on the screen: its parts along the camera's right, up and out
      const sx = right[i], sy = upp[i], sz = -dir[i];
      axesNow[k] = [sx, sy, sz];
      const [line, label] = axesLines[i];
      line.setAttribute("x2", (C + L * sx).toFixed(1)); line.setAttribute("y2", (C - L * sy).toFixed(1));
      label.setAttribute("x", (C + (L + 9) * sx).toFixed(1)); label.setAttribute("y", (C - (L + 9) * sy).toFixed(1));
      line.classList.toggle("back", sz < 0); label.classList.toggle("back", sz < 0);
    });
  }

  // the marks place themselves (scene/marks.js); what is left is the work that is not a single
  // point - the axes gizmo and the two-ended measure line
  overlay.each((aspect, rect) => { drawAxes(); placeMeasureLabel(aspect, rect); });

  setRenderScale(); iso();

  /* VIEW-1: THE PART'S HEALTH, the way a CAD pre-processor colours a part's edges on import - where the file is
     open (edges one face uses), badly joined (edges more than two faces meet at) and which faces are in no solid. One
     switch on the bar; on by itself only when the check found something, off otherwise, and off the stage is exactly
     as before. Read from what the check stored (cad/edge_health); a stage opened on the quick preview asks again when
     the full reading lands (`loadHealth`, from the stage's update). */
  let health = null, healthBusy = false, healthBtn = null, healthTimer = 0;
  /* A VIEW NOT THERE YET IS ASKED AGAIN BY ITSELF while the stage is open (12 Dec, V2 live: the stage went on by
     itself while the plan was still sizing, the watch stopped telling it anything after Proceed, and the Sizes
     switch never came): an answer of nothing, or one that says to wait, never ends the asking - only the stage
     going does, and a stage drawn again asks for itself. Slowly: one small read every few seconds. */
  const VIEW_SLOW_MS = 5000;
  /* THE PACE OF ASKING AGAIN for a view the route has nothing for (no answer, or one that cannot be drawn - not a
     wait), one rule for Health, Sizes and Thickness: three times every 5 s, three times every 15 s, then every 30 s -
     a part that will never have it (a surface model's walls, a part with no plan face by face, a check that stored
     no edge health) costs one small read every half minute. Only an ask the view's own timer made moves the pace on,
     so it says how long the view has been missing: an ask the watch poked (each time the check moves) asks at once
     and goes on at the pace in force, never slower for a busy watch. Any answer starts it again. */
  const VIEW_PACE = [VIEW_SLOW_MS, VIEW_SLOW_MS, VIEW_SLOW_MS, 15000, 15000, 15000, 30000];
  function viewPace() {
    let n = 0;
    const now = () => VIEW_PACE[Math.min(n, VIEW_PACE.length - 1)];
    return { now, reset: () => { n = 0; }, missed: (byTimer) => { if (byTimer) n += 1; return now(); } };
  }
  const healthPace = viewPace(), sizesPace = viewPace(), thickPace = viewPace();
  /* AN ANSWER THAT CANNOT BE DRAWN IS NOTHING THERE (local fix, never fatal): a view is never thrown into the page -
     an answer without the faces' paint, or one that will not decode, gives no switch and is asked again at the
     slow pace, as an answer of nothing is. `paintable`: the served faces a face paint needs (sizes_view). */
  const paintable = (got) => !!got && typeof got === "object"
    && ["points_b64", "tris_b64", "face_b64"].every((k) => typeof got[k] === "string" && got[k].length > 0);
  const drawn = (what, mount) => {
    try { return mount(); } catch (e) { console.warn(`stage: the ${what} view could not be drawn:`, e && e.message); return null; }
  };
  let sizes = null, sizesBtn = null, sizesBusy = false, sizesGot = null;     // VIEW-2 (below)
  let thick = null, thickBtn = null, thickBusy = false, thickTimer = 0;     // VIEW-3 (below)
  /* THE PARTS MODEL OVER THE PART (the notes' rows: intake_view.partsHost lays it on this viewer): the switches stay
     on the bar above it. A view pressed: the painted part shows and the parts model steps aside, kept exactly as it
     is, picks and marks too; every view off: it is back. A face is picked while a view is on as on the plain part
     (viewer/face_pick: one set of picks, drawn on both). A VIEW IS NEVER LEFT ON OUT OF SIGHT: the parts model back
     in front, or the bar gone from the screen, turns it off - and a view never comes on by itself behind it. */
  const viewPressed = () => [healthBtn, sizesBtn, thickBtn].some((b) => b && b.getAttribute("aria-pressed") === "true");
  const partsInFront = () => box.classList.contains("iv-parts-on") && !box.classList.contains("iv-parts-aside");
  const barShown = () => { const bar = host.querySelector(".vt"); return !!bar && bar.getClientRects().length > 0; };
  // an offer's faces lit while its line is pointed at show on the part too (lightFaces)
  const syncAside = () => box.classList.toggle("iv-parts-aside", viewPressed() || !!lit);
  const owned = (b) => { if (b) { const set = b.set; b.set = (on) => { set(on); syncAside(); }; } return b; };
  const sight = new MutationObserver(() => {
    if (!host.isConnected) { sight.disconnect(); return; }
    if (partsInFront() || !barShown()) { lightFaces(null); offHealth(); offSizes(); offThick(); }
  });
  sight.observe(box, { attributes: true, attributeFilter: ["class", "hidden"] });
  async function loadHealth(byTimer = false) {
    if (health || healthBusy) return;     // asked on open, as the reading lands, and again by itself until it is there
    healthBusy = true;
    let got = null;
    try { got = await getEdgeHealth(sessionId); } catch { got = null; }
    healthBusy = false;
    if (health || !host.isConnected) return;
    clearTimeout(healthTimer); healthTimer = 0;
    const h = got && typeof got === "object" && got.counts
      ? drawn("Health", () => mountHealth({ ren, rw, apiRW, cam, canvas, host, diag }, got)) : null;
    if (!h) { healthTimer = setTimeout(() => { if (host.isConnected) loadHealth(true); }, healthPace.missed(byTimer)); return; }
    health = h;
    shield(health.legend);
    healthBtn = owned(addSwitch(host, "health", "Health", (on) => { if (on) { offSizes(); offThick(); } health.set(on); }));
    const start = hasProblems(got.counts) && !(sizes && sizes.on()) && !(thick && thick.on()) && !partsInFront();
    healthBtn.set(start); health.set(start);
  }
  loadHealth();

  /* VIEW-2: THE PLANNED SIZES, before Proceed - each face painted by the size the plan puts there, the plan's
     thinnest walls and smallest holes marked, one line under the pointer saying the size and why. Read from the plan
     the next run would make (application/plan_sizes); asked for when the stage's plan is ready (`loadSizes`, from the
     FEA stage) and again each time it is turned on, so a plan the user's notes changed is the one shown: the paint
     comes on only with the answer of that asking, and while the plan with the notes is still worked out the stage
     says so and asks again - the sizes from before the notes are never shown as the plan. No plan face by face (a
     flow part): no switch. Off by itself; Health and Sizes are never on together. */
  const sizeScene = { ren, rw, host, diag, skins: skins.map((k) => k.actor), rayAt };
  function offSizes() {
    if (sizesBtn && (sizesBtn.getAttribute("aria-pressed") === "true" || (sizes && sizes.on()))) {
      clearTimeout(sizesTimer); sizesTimer = 0; sizesTries = 0; sizesWait.hidden = true;
      if (sizes) sizes.set(false);
      sizesBtn.set(false);
    }
  }
  function offHealth() { if (health && health.on()) { health.set(false); if (healthBtn) healthBtn.set(false); } }
  function offThick() { if (thick && thick.on()) { thick.set(false); if (thickBtn) thickBtn.set(false); } }
  const sizesWait = document.createElement("div");      // said while the plan with the notes is worked out
  sizesWait.className = "gs-legend gs-sizes-wait"; sizesWait.hidden = true; sizesWait.setAttribute("role", "status");
  sizesWait.innerHTML = '<p class="gs-lg-note"></p>';
  host.appendChild(sizesWait);
  const SIZES_WAIT_WORDS = "Working out the sizes with your notes…";   // when the route gives no words of its own
  const SIZES_ASKS = 40, SIZES_ASK_MS = 1500;           // a minute of asking again, then the switch lets go
  const SIZES_QUIET_ASKS = 90, SIZES_QUIET_MS = 2000;   // before there is a switch: three minutes, then slowly
  // CHAT-N8: sizes typed before the part check is confirmed go into the plan only once it is - that can be minutes:
  // asked again slowly for as long as the stage is open, the line kept up, and the switch never let go for it
  const SIZES_TYPED = "typed";
  let sizesTries = 0, sizesTimer = 0, sizesQuiet = 0;
  const sizesPressed = () => !!(sizesBtn && sizesBtn.getAttribute("aria-pressed") === "true");
  function sizesIdle() { clearTimeout(sizesTimer); sizesTimer = 0; sizesTries = 0; sizesWait.hidden = true; }
  async function loadSizes(show = false, byTimer = false) {
    if (sizesBusy) return;
    sizesBusy = true;
    let got = null;
    try { got = await getPlanSizes(sessionId); } catch { got = null; }
    if (got && (got.pending || paintable(got))) sizesPace.reset();
    sizesBusy = false;
    if (!host.isConnected) return;
    const wanted = show && sizesPressed();          // turned on, and still on now the answer is here
    if (got && got.pending) {
      // the plan with the user's notes is not ready: nothing from before them is painted; asked again while it is on,
      // the route's own words on the line (why it waits)
      const typed = got.pending_why === SIZES_TYPED;
      sizesWait.firstElementChild.textContent = String(got.words || "").trim() || SIZES_WAIT_WORDS;
      if (sizes && sizes.on()) sizes.set(false);
      if (!wanted) {
        // the stage opened while notes typed with the upload were still costed: there is no switch to press yet, so
        // it is asked again out of sight until the plan is there - the switch then appears by itself (past three
        // minutes more slowly, never given up while the stage is open)
        if (!sizes) {
          const slow = typed || ++sizesQuiet > SIZES_QUIET_ASKS;
          clearTimeout(sizesTimer);
          sizesTimer = setTimeout(() => { if (host.isConnected) loadSizes(false); }, slow ? VIEW_SLOW_MS : SIZES_QUIET_MS);
        }
        return;
      }
      if (!typed && ++sizesTries > SIZES_ASKS) { sizesIdle(); sizesBtn.set(false); return; }
      sizesWait.hidden = false;
      clearTimeout(sizesTimer);
      sizesTimer = setTimeout(() => { if (host.isConnected && sizesPressed()) loadSizes(true); else sizesIdle(); },
                              typed ? VIEW_SLOW_MS : SIZES_ASK_MS);
      return;
    }
    sizesIdle(); sizesQuiet = 0;
    const next = paintable(got) ? drawn("Sizes", () => mountSizes(sizeScene, got, p)) : null;
    if (!next) {
      if (wanted) { sizesBtn.set(false); return; }   // no answer: the switch does not stay on over nothing
      // NO PLAN YET (the part still sized, its faces not kept yet, the route not answering, or an answer that cannot
      // be drawn): with no switch, asked again by itself - after Proceed nothing else tells the stage the plan landed
      if (!sizes) sizesTimer = setTimeout(() => { if (host.isConnected) loadSizes(false, true); }, sizesPace.missed(byTimer));
      return;
    }
    const was = !!(sizes && sizes.on());
    if (sizes) sizes.stop();
    sizesGot = got;
    sizes = next;
    shield(sizes.legend);
    sizesBtn = owned(addSwitch(host, "sizes", "Sizes", (on) => {
      if (!on) { sizesIdle(); sizes.set(false); return; }
      offHealth(); offThick();
      loadSizes(true);                 // the plan may have moved with the user's notes: shown as it stands now
    }));
    if (wanted || was) { offHealth(); offThick(); sizes.set(true); sizesBtn.set(true); }
  }

  /* VIEW-3: THE WALLS, before the run - every face painted by the wall the check measured under it (the reading
     the plan sizes by), its thin spots dotted, one line under the pointer ("1.52 mm wall"); a face with no wall
     measured keeps the part's grey and the legend counts it. Read from what the check stored (application/wall_map);
     asked for once the part is measured (`loadThickness`, from the FEA stage) and again each time it is turned on (a
     unit confirmed later re-reads the lengths). No wall measured (a surface model): no switch. Off by itself; one of
     Health, Sizes and Thickness at a time. */
  async function loadThickness(show = false, byTimer = false) {
    if (thickBusy) return;
    thickBusy = true;
    let got = null;
    try { got = await getThickness(sessionId); } catch { got = null; }
    thickBusy = false;
    if (!host.isConnected) return;
    clearTimeout(thickTimer); thickTimer = 0;
    // NO WALLS YET (the measurement stored after the stage opened, after Proceed too), or walls that cannot be drawn:
    // with no switch, asked again by itself - nothing else tells an answered stage the walls have landed
    const next = paintable(got) ? drawn("Thickness", () => mountThickness({ ...sizeScene, plain: BODY }, got, p)) : null;
    if (!next) { if (!thick) thickTimer = setTimeout(() => { if (host.isConnected) loadThickness(false, true); }, thickPace.missed(byTimer)); return; }
    thickPace.reset();
    const was = !!(thick && thick.on());
    if (thick) thick.stop();
    thick = next;
    shield(thick.legend);
    thickBtn = owned(addSwitch(host, "thickness", "Thickness", (on) => {
      if (!on) { thick.set(false); return; }
      offHealth(); offSizes(); thick.set(true);
      loadThickness(true);
    }));
    if (show || was) { offHealth(); offSizes(); thick.set(true); thickBtn.set(true); }
  }

  /* PLAN-fea-46: AN OFFER'S FACES LIT while its line is pointed at - the Sizes payload's own faces (the face paint
     VIEW-2 and VIEW-3 use), those faces in the quiet light a picked face keeps (face_pick KEPT_TOKEN: an offer is no
     fault, never the accent red) and the rest the part's grey; the view that was on comes back after. Nothing when
     the plan's faces are not loaded. */
  let lit = null, litKey = "", litHid = null;
  function lightFaces(ids) {
    const key = (ids || []).join(",");
    if (key === litKey) return;
    litKey = key;
    if (lit) { lit.set(false); lit.stop(); lit = null; }
    if (litHid) { litHid.set(true); litHid = null; }
    if (!ids || !ids.length || !sizesGot || !host.isConnected) { syncAside(); rw.render(); return; }
    const want = new Set(ids.map(String));
    const acc = themeRgb(KEPT_TOKEN[0], KEPT_TOKEN[1]);
    litHid = [sizes, thick].find((v) => v && v.on()) || null;
    if (litHid) litHid.set(false);
    lit = drawn("offer", () => mountFacePaint({ ...sizeScene, plain: BODY }, sizesGot, {
      colour: (f) => (want.has(String(f.id)) ? acc : null), legendHtml: "", cls: "gs-lit", label: "", p, quiet: true }));
    if (!lit) { if (litHid) { litHid.set(true); litHid = null; } syncAside(); rw.render(); return; }
    lit.set(true);
    syncAside();                       // with the rows shown, the parts model steps aside while they are lit
  }

  /* support/debug hook - the browser tier drives the stage through it, without pixel picking */
  window._vdbg = window._vdbg || {};
  window._vdbg["gstage:" + sessionId] = {
    pins: () => pins.length, spots: () => spots.map((s) => s.id), selected: () => sel,
    shell: () => ({ actors: shellActors.length, shown: shellOn && shellActors.length > 0 }), select, look, diag, add, addAt, rayAt, remove, iso,
    tracing: () => (trace ? trace.length : null), adding: () => addMode, arm: (on) => setAddMode(!!on),
    measuring: () => measuring, measured: () => measuredNow(), measureAt, screenOf,
    openings: () => (p.openings || []).map((o) => Number(o.id)),
    external: () => ({ arrow: decor.length >= 1, box: decor.length >= 2, actors: decor.length,
                       arrowPts: arrowNow ? Array.from(arrowNow.pts) : null, partBounds: partBounds.slice(),
                       frame: frame.slice() }),
    visible: () => { marks.layout(); return pins.filter((pn) => pn.el.style.display !== "none").length; },
    // what the marks draw now: {marks, single (drawn on their own), merged: [count of each merged mark]}
    marks: () => { marks.layout(); return marks.state(); },
    lightSpot,
    camera: () => cam.getPosition(), cam: () => cam, edges: () => edgeCount, axes: () => { drawAxes(); return axesNow; },
    smooth: () => skins.some((s) => !!s.pd.getPointData().getNormals()),
    upAxis: () => upAxis, setUp: (a) => { if (upSel) { upSel.value = a; upSel.onchange(); } },
    render: () => rw.render(), tools: tb, dir: () => cam.getDirectionOfProjection().slice(),
    material: () => { const pp = skins[0].actor.getProperty(); return { color: pp.getDiffuseColor().slice(), ambient: pp.getAmbient(), specular: pp.getSpecular() }; },
    background: () => ren.getBackground().slice(),
    here: () => hereActors.length,
    // VIEW-1: the Health view as drawn - {on, rows, actors: {class: visible}} - its switch, and a row's framing
    health: () => (health ? { on: health.on(), rows: health.rows(), actors: health.actors(),
      legend: health.legend.hidden ? "" : health.legend.textContent.trim(), button: !!healthBtn,
      focal: cam.getFocalPoint().slice(),
      pressed: healthBtn ? healthBtn.getAttribute("aria-pressed") === "true" : false } : null),
    setHealth: (on) => { if (healthBtn) healthBtn.click(); return health ? health.on() === !!on : false; },
    // VIEW-2: the Sizes view as drawn, and the line a screen point would show
    sizes: () => (sizes ? { on: sizes.on(), button: !!sizesBtn, marks: sizes.marks(),
      pressed: sizesBtn ? sizesBtn.getAttribute("aria-pressed") === "true" : false,
      legend: sizes.legend.hidden ? "" : sizes.legend.textContent.trim(),
      waiting: sizesWait.hidden ? "" : sizesWait.textContent.trim(),
      skinShown: skins.every((k) => k.actor.getVisibility()) } : null),
    // the pace each view is asked again at now, and the pace's steps (ms)
    pace: () => ({ health: healthPace.now(), sizes: sizesPace.now(), thickness: thickPace.now(), steps: VIEW_PACE.slice() }),
    sizesLineAt: (x, y) => (sizes ? sizes.lineAt(x, y) : ""),
    // VIEW-3: the Thickness view as drawn, and the line a screen point would show
    thickness: () => (thick ? { on: thick.on(), button: !!thickBtn, marks: thick.marks(),
      pressed: thickBtn ? thickBtn.getAttribute("aria-pressed") === "true" : false,
      legend: thick.legend.hidden ? "" : thick.legend.textContent.trim(),
      skinShown: skins.every((k) => k.actor.getVisibility()) } : null),
    thickLineAt: (x, y) => (thick ? thick.lineAt(x, y) : ""),
    // PLAN-fea-46: the faces an offer lights now, and each face's colour while lit
    lit: () => (lit ? litKey.split(",") : []), litColour: (id) => (lit ? lit.colourOf(id) : null),
    thickColour: (id) => (thick ? thick.colourOf(id) : null),
    sizesColour: (id) => (sizes ? sizes.colourOf(id) : null),
    screenOf: (xyz) => { const r = host.getBoundingClientRect(), sz = apiRW.getSize(), a = sz[0] / Math.max(sz[1], 1);
      const v = ren.worldToNormalizedDisplay(xyz[0], xyz[1], xyz[2], a);
      return [r.left + v[0] * r.width, r.top + (1 - v[1]) * r.height]; },
    zoomHealth: (k) => (health ? health.zoom(k) : false),
    healthColour: (k) => (health ? health.colour(k) : null),
  };
  let hereActors = [];               // the row pointed at: its tint and outline (pointAt, below)
  return {
    stop: () => { clearTimeout(sizesTimer); clearTimeout(healthTimer); clearTimeout(thickTimer); detachPick(); watch.disconnect(); marks.stop(); overlay.stop(); canvas.ro.disconnect(); clearDecor(); clearMeasure(); if (health) health.stop(); if (sizes) sizes.stop(); if (thick) thick.stop(); if (lit) lit.stop(); document.removeEventListener("keydown", onKey); delete window._vdbg["gstage:" + sessionId]; },
    rebind, refresh: refreshExternal, setSpots, setShell, showShell, pointAt, loadHealth, loadSizes,
    hasSizes: () => !!sizes, loadThickness, hasThickness: () => !!thick, lightFaces,
  };
  /** NOTE-spec1: the place a "Your model" row is about, while the row is pointed at (none: gone) - each box it is
   *  about tinted in the accent with a clear accent outline, and its name in an accent tag. */
  function pointAt(atMm, name, boxesMm) {
    marks.remove("m:here");
    hereActors.forEach((a) => ren.removeActor(a)); hereActors = [];
    const boxes = (boxesMm || []).filter((b) => Array.isArray(b) && b.length === 2 && b[0].length === 3 && b[1].length === 3);
    if (boxes.length) {
      const acc = themeRgb("--accent", [0.886, 0.173, 0.173]);
      const pad = diag * 0.004;          // just proud of the part, so the outline never sinks into its faces
      const pts = [], quads = [], lines = [];
      for (const [lo, hi] of boxes) {
        const a = lo.map((v) => v / 1000 - pad), b = hi.map((v) => v / 1000 + pad), o = pts.length / 3;
        for (let k = 0; k < 8; k++) pts.push(k & 1 ? b[0] : a[0], k & 2 ? b[1] : a[1], k & 4 ? b[2] : a[2]);
        [[0, 1, 3, 2], [4, 5, 7, 6], [0, 1, 5, 4], [2, 3, 7, 6], [0, 2, 6, 4], [1, 3, 7, 5]]
          .forEach((f) => quads.push(4, ...f.map((i) => o + i)));
        [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]
          .forEach((e) => lines.push(2, o + e[0], o + e[1]));
      }
      const draw = (cells, isLine) => {
        const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
        pd.getPoints().setData(Float32Array.from(pts), 3);
        (isLine ? pd.getLines() : pd.getPolys()).setData(Uint32Array.from(cells));
        const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
        const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
        const pr = ac.getProperty(); pr.setColor(...acc); pr.setLighting(false);
        if (isLine) pr.setLineWidth(2); else pr.setOpacity(0.18);
        ren.addActor(ac); hereActors.push(ac);
      };
      draw(quads, false); draw(lines, true);
    }
    if (atMm && atMm.length === 3) {
      const el = document.createElement("div");
      el.className = "fea-spot ms-here";
      el.innerHTML = `<span class="vm-l">${esc(String(name || ""))}</span>`;
      marks.add({ id: "m:here", el, at: atMm.map((v) => v / 1000) });
    }
    rw.render();
  }
}

/* ======================================================================================
 * THE FEA PART STAGE - a part for structural analysis, shown as itself.
 *
 * The part in 3D, drawn as the flow stage draws it but with no stickers, no flow arrow and no far
 * field; beside it its size in the file's unit, the unit box, how many bodies the file has and
 * what the clean check found, and the one question: "Is this your part and are the units right?"
 * A file of several bodies is an assembly: its parts are listed, the places they touch are marked,
 * and it asks how the parts are connected (bonded or contact). Once the part
 * is measured, its thinnest wall and its hot spots (holes, fillets, notches, sharp inside corners)
 * are listed and tagged on the part - shown only, as version 1 refines them all automatically.
 * ====================================================================================== */
/* RENDER FIRST (Areen, 10 Dec): THE PART THE MOMENT IT LANDS. Before the user has said anything the part is drawn
   alone - no form, no Proceed, nothing asked - and a click on it picks a face at once, so "this one solid, the rest a
   shell" can be the very first thing said. "Your model" sits on it as the words are read. Once the words settle what
   the mesh is for, the watch opens the stage for that (composer.watchGeometryCheck) in this one viewer's place. */
export async function openPartView(sessionId, d, opts) {
  opts = opts || {};
  const p = { ...(d.proposal || {}), openings: [], hot_spots: [] };
  const id = "gstage-" + sessionId;
  document.getElementById(id)?.remove();
  const box = document.createElement("div"); box.className = "viewer gc-stage part-view"; box.id = id;
  // the scene reads a panel and its form: here they are empty and stay hidden
  box.innerHTML = `<div class="v-bar gc-panel" hidden><div class="gc-form"></div></div>
    <div class="v-canvas gc-canvas" id="gs-canvas-${sessionId}">
      <div class="v-loading" id="gs-load-${sessionId}"><div>Loading the part…</div></div>
      ${stageToolsHtml(sessionId, savedUp("session", sessionId) || (isUpAxis(p.up_axis) ? p.up_axis : "+z"), { measure: true })}
    </div>`;
  let scene = null;
  const taken = takeOver(box, opts.anchorEl);
  const stopAll = () => { if (scene) scene.stop(); taken(); };
  holdIntake(box, stopAll);
  const release = () => { if (intakeBox() === box) endIntake(); else stopAll(); };
  // settled from the start: a plain click on the part is a face pick (face_pick.ready)
  settleIntake(box);
  await drawWhenAble(box, sessionId, (surf) => { scene = initScene(sessionId, box, surf, p); }, "part", opts.drawAgainMs);
  return {
    release, settle: () => settleIntake(box), awaitsShell: () => false,
    // VIEW-1: the part drawn before the check landed asks for its Health once the full reading is stored
    update: (d2) => { if (scene && d2 && d2.preview !== "running") scene.loadHealth(); },
    preset: (v) => scene && scene.preset && scene.preset(v), isNaming: () => false, view: true,
  };
}

/* RENDER FIRST (Areen, 10 Dec) + INFO-ONLY (Areen, 17 Dec): THE ROUTE'S OWN SCREEN ASKS NOTHING AND HAS NO BUTTON TO
   PRESS. Opened once the words say what the mesh is for, it sends what the check measured - the measured unit, the proposed
   openings, the recommended plan - the moment `ready()` says nothing is still to come ("" ready; null: something is,
   which the info line shows). The chat's plan bar is then the one Proceed,
   and the chat's words change anything ("it's in metres", "flow around it", "use the finer mesh").
   A refusal that clears by itself (still measuring) is sent again a little later; any other is the chat's - said
   there by the composer - and the same facts are not sent again until the proposal has moved (the user's words).
   It never waits on a button and holds no timer keyed on one: only on the data. */
const TRY_AGAIN_MS = [1500, 3000, 6000, 10000, 15000];
function autoGo(box, { ready, body, send, say }) {
  let busy = false, done = false, refused = null, tries = 0, timer = null;
  const later = (ms) => { if (!timer && !done) timer = setTimeout(tick, ms); };
  async function tick() {
    timer = null;
    if (done || busy || !box.isConnected || box.classList.contains("iv-plain")) return;
    if (ready() !== "") { later(500); return; }
    const b = body(), key = JSON.stringify(b);
    if (refused !== null && key === refused) { later(800); return; }
    busy = true;
    try {
      await send(b);
      done = true; say("");
    } catch (e) {
      const why = (e && e.message) || "";
      busy = false;
      if (goesOnLater(why)) {
        say(/still measuring/i.test(why) ? HOLD_WORDS : "Sending the facts on again in a moment…");
        later(TRY_AGAIN_MS[Math.min(tries++, TRY_AGAIN_MS.length - 1)]);
        return;
      }
      refused = key; tries = 0;
      say("Waiting on your answer in the chat.");
      later(800);
      return;
    }
    busy = false;
  }
  later(0);
  return { done: () => done, kick: () => { if (!done && !busy) { clearTimeout(timer); timer = null; later(0); } } };
}

async function openFeaStage(sessionId, d, confirm, opts) {
  const f = d.fea || {};
  // the scene draws stickers from the proposal's openings: an FEA part has none, but it has the
  // hot spots its measurement found (shown, never edited)
  const marks = () => [...((f.measure && f.measure.hot_spots) || []), ...interfaceMarks(f.assembly), ...shellMarks(f.shell)];
  const p = { ...(d.proposal || {}), openings: [], hot_spots: marks() };
  const id = "gstage-" + sessionId;
  document.getElementById(id)?.remove();
  const box = document.createElement("div"); box.className = "viewer gc-stage fea-stage info-tab";
  box.id = id;
  /* ONE PANEL (17 Dec): the one right-hand column - what we found on the part (short: its facts, the hot spots and
     joins folded by type) first, then "Your model" (what you told us, what we propose) as a section of the same
     panel, read-only, growing with every message. Nothing else sits on the part or beside it. */
  box.innerHTML = `<div class="v-bar gc-panel fea-panel">${feaPanelHtml(f, p)}<section class="ms-card" aria-label="Your model" hidden></section></div>
    <div class="v-canvas gc-canvas" id="gs-canvas-${sessionId}">
      <div class="v-loading" id="gs-load-${sessionId}"><div>Loading the part…</div></div>
      ${stageToolsHtml(sessionId, savedUp("session", sessionId) || (isUpAxis(p.up_axis) ? p.up_axis : "+z"), { measure: true })}
    </div>`;
  let scene = null, closed = false;
  // THE INTAKE'S ONE VIEWER: answered, the panel goes and the part stays until the run starts
  const taken = takeOver(box, opts.anchorEl);
  // NOTE-spec1: "Your model", the panel's last section - the words said after the part went on land here
  mountModelCard(sessionId, box.querySelector(".ms-card"));
  const stopAll = () => { if (scene) scene.stop(); taken(); };
  holdIntake(box, stopAll);
  const release = () => { if (intakeBox() === box) endIntake(); else stopAll(); };
  const panel = box.querySelector(".fea-panel");
  /* SHSTAGE-4: the mid-surface is fetched once the shell check is ready, and shown only when the user's words
     asked for a shell (the server's view says "shell"; a plain solid has no view and draws nothing). THE CHECK
     TAKES MINUTES and the user may have pressed Proceed long before: the part stays in this one viewer until
     the run starts, so the surface is drawn there whenever it lands - by the choice SETTLED at Proceed (the
     confirmation's fea_mesh_as). Its legend is the panel's shell section. */
  let overlay = null, fetching = false, missed = false, settledAs = "";
  const effective = () => (closed && settledAs ? settledAs : effectiveMeshAs(f.shell));
  const meshAsChanged = () => { if (scene) scene.showShell(showsShell(effective())); };
  async function loadOverlay() {
    const s = f.shell;
    if (overlay || fetching || !s || s.state !== "ready" || !s.overlay) return;
    fetching = true;
    try { overlay = await getShellSurface(sessionId); } catch (e) { missed = true; console.warn("mid-surface not drawn:", e && e.message); }
    fetching = false;
    if (overlay && scene && box.isConnected) { scene.setShell(overlay, s.scale); meshAsChanged(); }
  }
  /* PLAN-fea-47: ANSWERED BEFORE THE OFFERS LANDED, THEY ARE STILL SHOWN UNTIL THE RUN STARTS - under the settled size
     line of the one panel. The stage goes when the run starts, and the offers with it. */
  const drawOffers = () => (closed ? followOffers(panel, f.plan, p) : false);
  const fea = bindFeaPanel(panel, f, p, {
    confirm: (body, edits) => confirm(body, edits),
    done: () => { closed = true; settleIntake(box); drawOffers(); refreshModel(sessionId, { read: true }); },
  });
  // PLAN-fea-46: an offer is information on the panel - said in the chat, it is the user's own ask; pointed at, its
  // faces light on the part
  const offerHooks = { light: (faces) => { if (scene && scene.lightFaces) scene.lightFaces(faces); } };
  bindOffers(panel, () => f.plan, p, offerHooks);
  await drawWhenAble(box, sessionId, (surf) => {
    scene = initScene(sessionId, box, surf, p);
    loadOverlay();
    // VIEW-2: a plan already made when the stage opens can be shown on the part at once
    if (f.plan && f.plan.state !== "sizing") scene.loadSizes();
    // VIEW-3: so can the walls of a part already measured
    if (f.measure && f.measure.measured) scene.loadThickness();
    // NOTE-spec1: a "Your model" row pointed at marks its place on the part
    const onHover = (e) => {
      if (!box.isConnected) { window.removeEventListener("hexera:model-hover", onHover); return; }
      const d = (e && e.detail) || {};
      if (scene && scene.pointAt) scene.pointAt(d.at_mm || null, d.name || "", d.boxes_mm || []);
    };
    window.addEventListener("hexera:model-hover", onHover);
  }, "part", opts.drawAgainMs);
  /* GOING ON BY ITSELF (INFO-ONLY): the measured part is sent the moment nothing holds it - a part only one body of
     which can be meshed, or a file still being read as a surface, says why on the panel and waits on the chat */
  const panelLine = panel.querySelector(".fea-end");
  let unitSent = null;
  box.flushChanges = async () => { if (unitSent) await unitSent; };
  // answered already (a reload after the part went on): nothing is sent again
  const go = d.confirmed ? null : autoGo(box, {
    ready: () => (feaHolds(f) ? null : ""),
    // the body is the panel's own (readFeaForm), read again as it is sent; a refused one goes again once it moved
    body: () => readFeaForm(panel.querySelector(".fea-form") || panel, p),
    send: () => fea.goOn(),
    say: (text) => { if (panelLine) { panelLine.textContent = text || ""; panelLine.hidden = !text; } },
  });
  return {
    release, settle: () => settleIntake(box),
    // a unit settled in the chat reaches the panel; nothing else moves
    update: (d2) => {
      const q = (d2 && d2.proposal) || {};
      const unitWas = p.unit;
      followUnit(panel, p, q.unit, q.unit_basis);
      // A UNIT THE CHAT CHANGED AFTER THE PART WENT ON ("it's in inches"): sent again as an amendment, sizes re-read
      // in it, so the run meshes it in that unit; the chat's next message waits for it (intake_view.flushIntake)
      if (p.unit !== unitWas && (closed || (d2 && d2.confirmed) || d.confirmed)) {
        const body = readFeaForm(panel.querySelector(".fea-form") || panel, p);
        unitSent = Promise.resolve((opts.amend || amendGeometryCheck)(sessionId, body))
          .catch((e) => console.warn("FEA stage: the unit was not sent", e && e.message));
      }
      if (scene && d2 && d2.preview !== "running") scene.loadHealth();   // VIEW-1: stored with the full reading
      // THE MEASUREMENT CAN LAND AFTER THE STAGE OPENED (the check was still naming): its lines and
      // tags are drawn then
      const m = d2 && d2.fea && d2.fea.measure;
      const a = d2 && d2.fea && d2.fea.assembly;
      // the bodies, the clean check and whether it can go on, when the full reading lands after a
      // preview opened the stage: Proceed reads the same view (`f`), so a stop found late is shown
      // with its way on rather than met as a refusal
      // each line followed on its own: one that cannot be drawn never keeps the others stale (26 Oct: the
      // clean check was redrawn and the parts' joints were not)
      const follow = (fn) => { try { return !!fn(); } catch (e) { console.warn("FEA stage: not redrawn", e); return false; } };
      // ANSWERED (here, on the card or in the chat): what was settled at Proceed is what the run meshes
      const was = settledAs;
      if (d2 && d2.confirmed) { closed = true; settledAs = String(d2.confirmed.fea_mesh_as || "") || settledAs; }
      if (d2 && d2.fea) { Object.assign(f, d2.fea); follow(() => followClean(panel, f)); }
      const movedA = !!a && follow(() => followAssembly(panel, a));
      // PLAN-fea-22: the size choice, once the check has sized the mesh
      if (d2 && d2.fea && d2.fea.plan) follow(() => followPlan(panel, d2.fea.plan, p));
      else if (d2 && d2.fea && d2.fea.plan === null) follow(() => dropPlan(panel));
      // VIEW-2: the plan is ready - its sizes can be shown on the part, answered or not (the stage goes on by itself
      // while the plan is still sizing: the plan lands after Proceed, and the part stays on this viewer till the run)
      if (scene && !scene.hasSizes() && d2 && d2.fea && d2.fea.plan && d2.fea.plan.state !== "sizing") scene.loadSizes();
      // VIEW-3: the part is measured - its walls can be shown on it, answered or not
      if (scene && !scene.hasThickness() && m && m.measured) scene.loadThickness();
      // WORD-tmp2: answered while the mesh was still being sized (here, on a reload or in the chat): the "Sizing..."
      // line says what the run does now, never "Sizing" for good
      if (closed) { follow(() => settlePlan(panel)); follow(drawOffers); }
      // SHSTAGE-2: the shell check lands minutes after the stage opened (or a shell is asked for later) - the
      // shell row and its marks follow
      const movedS = !!(d2 && d2.fea && d2.fea.shell) && follow(() => followMeshAs(panel, d2.fea.shell, meshAsChanged));
      const moved = (!!m && follow(() => followMeasure(panel, m, p, null))) || movedA || movedS;
      if (moved) {
        p.hot_spots = marks();
        if (scene) scene.setSpots(p.hot_spots);
      }
      if (movedS) { loadOverlay(); meshAsChanged(); } else if (settledAs !== was) meshAsChanged();
      // NOTE-spec1: the card waits on the parts' measurement (or a newer reading of the words): read once it lands
      if (modelWaits(sessionId)) refreshModel(sessionId, { read: true });
      if (go) go.kick();
    },
    isNaming: () => false,
    /** Whether the watch should go on once the check itself is done: a shell asked for, its check still at work (or
     *  its surface still to fetch) and the viewer still on the page - while the panel is open, for the shell row to
     *  follow it; after Proceed, only when the settled choice draws the mid-surface. */
    awaitsShell: () => {
      const s = f.shell;
      if (!box.isConnected || !s || !showsShell(effectiveMeshAs(s))) return false;
      const pending = s.state === "measuring" || (s.state === "ready" && !!s.overlay && !overlay && !missed);
      return pending && (!closed || showsShell(effective()));
    },
    /** WORD-tmp2: whether the watch should go on for the size line: the panel still open and the check still sizing
     *  the mesh - so "Sizing the mesh..." is replaced by the sizes when they land, not left standing. */
    awaitsPlan: () => !closed && box.isConnected && !!f.plan && f.plan.state === "sizing",
    /** Whether the watch should go on after Proceed for a view the stage cannot ask for yet: the Sizes view while the
     *  plan is still sizing, the Thickness view while the part's measurement is still to come, with the part still on the page -
     *  the stage asks once they land, and only the watch can tell it so (once asked, the stage keeps asking by itself
     *  until the view is there). */
    awaitsViews: () => box.isConnected && !!scene && (
      (!scene.hasSizes() && !!f.plan && f.plan.state === "sizing")
      || (!scene.hasThickness() && !f.measure)),
  };
}

/* ======================================================================================
 * THE THERMAL MODEL STAGE - an ECXML upload, shown the way a thermal tool opens a model.
 *
 * The file already says what every part is, what it is made of, how much heat it gives off and
 * where the fans and vents sit, so there is nothing here to name, no openings, no flow arrow and
 * no far-field box. The parts are drawn in the colours the panel's list wears; clicking a row (or
 * a part) lights that part and fades the rest, hovering says what it is, the case can be seen
 * through, and the air box the file sets is drawn as faint lines. Nothing is asked here: the model
 * goes on by itself (INFO-ONLY), and the detail level is the chat's to say.
 * ====================================================================================== */
const AIRBOX = [0.686, 0.682, 0.635], OUTLINE = [0.886, 0.173, 0.173];
const FADED = 0.12, XRAY = 0.18;

async function openThermalStage(sessionId, d, confirm, opts) {
  const t = d.thermal || {};
  const id = "gstage-" + sessionId;
  document.getElementById(id)?.remove();
  const box = document.createElement("div"); box.className = "viewer gc-stage tm-stage info-tab"; box.id = id;
  const hasCase = (t.tree || []).some((r) => r.kind === "enclosure" && r.region);
  box.innerHTML = `<div class="v-bar gc-panel tm-panel">${thermalPanelHtml(t)}</div>
    <div class="v-canvas gc-canvas" id="gs-canvas-${sessionId}">
      <div class="v-loading" id="gs-load-${sessionId}"><div>Loading the model…</div></div>
      ${stageToolsHtml(sessionId, savedUp("session", sessionId) || "+z", { xray: hasCase })}
      <button type="button" class="vp-b v-showall" id="gs-all-${sessionId}" hidden>Show every part</button>
      <div class="tm-tip" hidden></div>
    </div>`;
  let scene = null, closed = false;
  // THE INTAKE'S ONE VIEWER: answered, the panel goes and the model stays until the run starts
  const taken = takeOver(box, opts.anchorEl);
  const stopAll = () => { if (scene) scene.stop(); taken(); };
  holdIntake(box, stopAll);
  const release = () => { if (intakeBox() === box) endIntake(); else stopAll(); };
  const panelEl = box.querySelector(".tm-panel");
  const panel = bindThermalPanel(panelEl, t, {
    select: (region) => scene && scene.select(region),
    hover: (region) => scene && scene.hover(region),
    frame: (region) => scene && scene.frame(region),
    probe: (name) => scene && scene.probe(name),
    confirm: async (body) => {
      await confirm(body, "");
      closed = true;
      settleIntake(box);                 // the model stays beside the conversation
    },
  });

  await drawWhenAble(box, sessionId, (surf) => { scene = initThermalScene(sessionId, box, surf, t, panel); }, "model",
    opts.drawAgainMs);
  // GOING ON BY ITSELF (INFO-ONLY): the file says it all - the model is sent the moment the stage is up (answered
  // already, a reload: nothing is sent again)
  const go = d.confirmed ? null : autoGo(box, { ready: () => "", body: () => panel.body(), send: () => panel.goOn(), say: panel.say });
  return {
    release, settle: () => settleIntake(box),
    // the file's model does not move while the page waits: nothing to follow
    update: () => { if (go) go.kick(); },
    isNaming: () => false,
  };
}

function initThermalScene(sessionId, box, surf, t, panel) {
  const host = document.getElementById("gs-canvas-" + sessionId);
  const sceneBg = background();
  // the same shared boot the flow stage gets; the showall chip is on-canvas furniture, so a
  // press on it is not the user taking the camera
  const canvas = mountCanvas(host, { background: sceneBg, background2: backgroundTop(), ignore: ".vt,.v-ov,.v-showall" });
  const { ren, rw, apiRW, cam } = canvas;
  onTheme(host, () => { canvas.sceneBg = background(); rw.render(); });   // Settings changed: as the flow stage does
  const setRenderScale = canvas.setRenderScale;
  const overlay = makeOverlay(canvas);
  const rows = new Map((t.tree || []).filter((r) => r.region).map((r) => [r.region, r]));

  /* THE PARTS - one actor each, under the region name the list's rows carry */
  const parts = new Map();
  (surf.patches || []).forEach((pt) => {
    let pts, polys, normals = null;
    if (pt.polys_b64) { pts = b64f32(pt.points_b64); polys = b64u32(pt.polys_b64);
      if (pt.normals_b64) normals = b64f32(pt.normals_b64); }
    else { pts = b64f32(pt.positions_b64); const n = pts.length / 9;
      polys = new Uint32Array(n * 4);
      for (let q = 0; q < n; q++) { polys[q * 4] = 3; polys[q * 4 + 1] = q * 3; polys[q * 4 + 2] = q * 3 + 1; polys[q * 4 + 3] = q * 3 + 2; } }
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
    if (normals && normals.length === pts.length) {
      pd.getPointData().setNormals(vtk.Common.Core.vtkDataArray.newInstance({ name: "Normals", values: normals, numberOfComponents: 3 }));
    }
    const mapper = vtk.Rendering.Core.vtkMapper.newInstance(); mapper.setInputData(pd);
    const actor = vtk.Rendering.Core.vtkActor.newInstance(); actor.setMapper(mapper);
    const row = rows.get(pt.name) || {};
    // the list's colour is the part's colour: the same table on both sides (ecxml_place.PART_COLOURS)
    const col = Array.isArray(row.color) ? row.color : Array.isArray(pt.color) ? pt.color : body();
    const pr = actor.getProperty();
    pr.setColor(col[0], col[1], col[2]); pr.setInterpolationToPhong();
    pr.setAmbient(AMBIENT); pr.setDiffuse(DIFFUSE); pr.setSpecular(SPECULAR); pr.setSpecularPower(20);
    ren.addActor(actor);
    parts.set(pt.name, { actor, pd, pts, polys, index: null, isCase: (row.kind || "") === "enclosure" || pt.kind === "enclosure", row });
  });
  let edges = null;
  if (surf.edges && surf.edges.lines_b64) {
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(b64f32(surf.edges.points_b64), 3); pd.getLines().setData(b64u32(surf.edges.lines_b64));
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    edges = vtk.Rendering.Core.vtkActor.newInstance(); edges.setMapper(mp); edges.setPickable(false);
    const pp = edges.getProperty(); pp.setColor(...EDGE); pp.setLineWidth(1); pp.setLighting(false); pp.setOpacity(0.9);
    ren.addActor(edges);
  }
  ren.resetCamera(); rw.render();
  const bs = ren.computeVisiblePropBounds();
  const partBounds = bs.slice();
  const diag = Math.max(Math.hypot(bs[1] - bs[0], bs[3] - bs[2], bs[5] - bs[4]), 1e-9);
  const centre = [(bs[0] + bs[1]) / 2, (bs[2] + bs[3]) / 2, (bs[4] + bs[5]) / 2];

  function lines(P, E, color, width, opacity) {
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(Float32Array.from(P.flat()), 3);
    pd.getLines().setData(Uint32Array.from(E.flatMap(([a, b]) => [2, a, b])));
    const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
    const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
    const pp = ac.getProperty(); pp.setColor(...color); pp.setLineWidth(width); pp.setLighting(false); pp.setOpacity(opacity);
    ren.addActor(ac); return ac;
  }
  const BOX_E = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]];
  function boxPts(b) {
    return [[b[0], b[2], b[4]], [b[1], b[2], b[4]], [b[1], b[3], b[4]], [b[0], b[3], b[4]],
            [b[0], b[2], b[5]], [b[1], b[2], b[5]], [b[1], b[3], b[5]], [b[0], b[3], b[5]]];
  }
  /* THE AIR BOX the file sets: faint lines only, so it frames the model without hiding it. A box
     the file does not set (Hexera's box around the parts) is not drawn: there is no room air. */
  const dom = t.domain || {};
  let airbox = null;
  if (dom.source === "solutionDomain" && dom.box_mm && dom.box_mm.min && dom.box_mm.max) {
    const lo = dom.box_mm.min.map((v) => v / 1000), hi = dom.box_mm.max.map((v) => v / 1000);
    airbox = lines(boxPts([lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]]), BOX_E, AIRBOX, 1, 0.55);
  }

  /* SEE INSIDE: a case is drawn see-through, so the board and the chips in it show, and a click
     goes through it to them. Its own row still lights it fully. */
  let xray = [...parts.values()].some((p) => p.isCase);
  // `selected`: the one part picked; `lit`: every part shown (that part, or a whole group)
  let selected = null, lit = null, hovered = null, outline = null;
  function paint() {
    parts.forEach((p, region) => {
      const pr = p.actor.getProperty();
      let op = 1;
      // a faded case is fainter still: its walls are many layers deep between the eye and the part
      if (lit) op = lit.has(region) ? 1 : (p.isCase ? FADED / 2.5 : FADED);
      else if (xray && p.isCase) op = XRAY;
      pr.setOpacity(op);
      pr.setAmbient(region === hovered || region === selected ? 0.55 : AMBIENT);
      p.actor.setPickable(op >= 0.5);
    });
    if (edges) edges.getProperty().setOpacity(lit ? 0.12 : (xray ? 0.55 : 0.9));
    if (outline) { ren.removeActor(outline); outline = null; }
    if (lit) {
      // one box around what is shown: the part, or the whole group
      const b = [Infinity, -Infinity, Infinity, -Infinity, Infinity, -Infinity];
      lit.forEach((r) => { const q = parts.get(r).pd.getBounds();
        for (let i = 0; i < 6; i += 2) { b[i] = Math.min(b[i], q[i]); b[i + 1] = Math.max(b[i + 1], q[i + 1]); } });
      const pad = 0.004 * diag;
      outline = lines(boxPts([b[0] - pad, b[1] + pad, b[2] - pad, b[3] + pad, b[4] - pad, b[5] + pad]), BOX_E, OUTLINE, 1.5, 1);
    }
    const all = box.querySelector("#gs-all-" + sessionId); if (all) all.hidden = !lit;
    rw.render();
  }
  /** Light one part (a region name), a group of them (a list), or none (null). */
  function select(what) {
    const list = (Array.isArray(what) ? what : what ? [what] : []).filter((r) => parts.has(r));
    selected = !Array.isArray(what) && list.length ? list[0] : null;
    lit = list.length ? new Set(list) : null;
    paint();
  }
  function hover(region) { hovered = region && parts.has(region) ? region : null; paint(); }
  function frame(region) {
    const p = parts.get(region); if (!p) return;
    select(region); panel.select(region);
    ren.resetCamera(p.pd.getBounds()); cam.zoom(0.7); ren.resetCameraClippingRange(); rw.render();
    canvas.touched = true;
  }

  /* PICKING: the ray through the pixel, against each part the user can see (a faded or
     see-through part lets the click through). Parts are boxes and cylinders: a plain ray cast. */
  function rayAt(clientX, clientY) {
    const rect = host.getBoundingClientRect(), size = apiRW.getSize();
    const x = (clientX - rect.left) / rect.width, y = 1 - (clientY - rect.top) / rect.height;
    const aspect = size[0] / Math.max(size[1], 1);
    const a = ren.normalizedDisplayToWorld(x, y, 0, aspect), b = ren.normalizedDisplayToWorld(x, y, 1, aspect);
    const dir = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], L = Math.hypot(dir[0], dir[1], dir[2]) || 1;
    const cp = cam.getPosition();
    const back = ((a[0] - cp[0]) * dir[0] + (a[1] - cp[1]) * dir[1] + (a[2] - cp[2]) * dir[2]) / L;
    return { origin: [a[0] - dir[0] / L * back, a[1] - dir[1] / L * back, a[2] - dir[2] / L * back],
             dir: [dir[0] / L, dir[1] / L, dir[2] / L] };
  }
  function pickAt(clientX, clientY) {
    const ray = rayAt(clientX, clientY);
    let best = null, bestT = Infinity;
    parts.forEach((p, region) => {
      if (!p.actor.getPickable()) return;
      if (!p.index) p.index = clickIndex([{ pts: p.pts, polys: p.polys }], []);
      const hit = firstHit(p.index, ray.origin, ray.dir);
      if (hit && hit.t < bestT) { bestT = hit.t; best = region; }
    });
    return best;
  }
  const tip = host.querySelector(".tm-tip");
  function showTip(region, clientX, clientY) {
    const r = region && rows.get(region);
    if (!r) { tip.hidden = true; return; }
    const rect = host.getBoundingClientRect();
    tip.innerHTML = `<b>${esc(r.name)}</b><span>${esc([r.kind, r.material || "no material", watts(r.power_W)].filter(Boolean).join(" · "))}</span>`;
    tip.title = partDetails(r);
    tip.hidden = false;
    tip.style.left = Math.max(8, Math.min(clientX - rect.left + 14, rect.width - 240)) + "px";
    tip.style.top = Math.min(clientY - rect.top + 14, rect.height - 60) + "px";
  }
  let downXY = null, moveAt = null;
  host.addEventListener("pointerdown", (e) => { downXY = [e.clientX, e.clientY]; }, true);
  host.addEventListener("pointerup", (e) => {
    if (!downXY || (e.target.closest && e.target.closest(".vt,.v-ov,.v-showall,.tm-probe"))) return;
    if (Math.hypot(e.clientX - downXY[0], e.clientY - downXY[1]) > 6) return;
    const region = pickAt(e.clientX, e.clientY);
    const next = region && region === selected ? null : region;
    select(next); panel.select(next);
  }, true);
  host.addEventListener("pointermove", (e) => {
    if (e.buttons) { tip.hidden = true; return; }      // turning the model: no hover reading
    const queued = moveAt !== null;
    moveAt = [e.clientX, e.clientY];
    if (queued) return;
    requestAnimationFrame(() => {
      if (!moveAt) return;
      const [x, y] = moveAt; moveAt = null;
      const region = pickAt(x, y);
      if (region !== hovered) { hovered = region; panel.hover(region); paint(); }
      showTip(region, x, y);
    });
  });
  host.addEventListener("pointerleave", () => {
    moveAt = null; tip.hidden = true;
    if (hovered) { hovered = null; panel.hover(null); paint(); }
  });

  /* THE PROBES the engineer will read temperatures at: small pins, named on hover */
  const probes = (t.probes || []).filter((p) => (p.at_mm || []).length === 3).map((p) => {
    const el = document.createElement("div"); el.className = "tm-probe"; el.title = p.name;
    el.setAttribute("aria-label", "probe " + p.name);
    host.appendChild(el);
    return { name: p.name, c: p.at_mm.map((v) => v / 1000), el };
  });
  function probe(name) {
    probes.forEach((p) => p.el.classList.toggle("sel", p.name === name && !p.el.classList.contains("sel")));
  }

  /* THE CAMERA - the three-quarter view framed on the parts, re-fitted as the canvas settles */
  const gap = keepGap(host, cam, apiRW, () => rw.render());   // (beside the see-through chat, as the flow stage)
  function fit() {
    if (!fitBounds(cam, partBounds, gap.aspect())) ren.resetCamera(partBounds);
    ren.resetCameraClippingRange();
    rw.render(); }
  const upSel = box.querySelector("#gs-up-" + sessionId);
  let upAxis = (upSel && upSel.value) || "+z";
  function iso() {
    cam.setPosition(centre[0] - diag, centre[1] - diag, centre[2] + 0.8 * diag);
    cam.setFocalPoint(...centre); cam.setViewUp(0, 0, 1);
    orient(cam, upAxis, [-1, -1, 0.8]);
    fit();
  }
  canvas.fit = fit;             // re-frame on a size change until the user takes the camera
  if (upSel) upSel.onchange = () => { upAxis = upSel.value; saveUp("session", sessionId, upAxis); iso(); };
  const fitBtn = box.querySelector("#gs-fit-" + sessionId); if (fitBtn) fitBtn.onclick = () => { canvas.touched = false; iso(); };
  const allBtn = box.querySelector("#gs-all-" + sessionId);
  if (allBtn) { shield(allBtn); allBtn.onclick = () => { select(null); panel.select(null); }; }
  // THE TOOLBAR: View (with "See inside the case" when the model has one) and Snapshot
  const tb = bindStageTools(box, sessionId, { ren, rw, apiRW, cam, sceneBg, upAxis: () => upAxis, fit, iso,
    xray: (on) => { xray = on; paint(); } });

  const axesEl = box.querySelector(".gc-axes");
  const axesLines = ["x", "y", "z"].map((k) => [axesEl.querySelector("line.ax-" + k), axesEl.querySelector("text.ax-" + k)]);
  function drawAxes() {
    const dir = cam.getDirectionOfProjection(), up = cam.getViewUp();
    const right = [dir[1] * up[2] - dir[2] * up[1], dir[2] * up[0] - dir[0] * up[2], dir[0] * up[1] - dir[1] * up[0]];
    const rl = Math.hypot(right[0], right[1], right[2]) || 1;
    right[0] /= rl; right[1] /= rl; right[2] /= rl;
    const upp = [right[1] * dir[2] - right[2] * dir[1], right[2] * dir[0] - right[0] * dir[2], right[0] * dir[1] - right[1] * dir[0]];
    const C = 42, L = 28;
    ["x", "y", "z"].forEach((k, i) => {
      const sx = right[i], sy = upp[i], sz = -dir[i];
      const [line, label] = axesLines[i];
      line.setAttribute("x2", (C + L * sx).toFixed(1)); line.setAttribute("y2", (C - L * sy).toFixed(1));
      label.setAttribute("x", (C + (L + 9) * sx).toFixed(1)); label.setAttribute("y", (C - (L + 9) * sy).toFixed(1));
      line.classList.toggle("back", sz < 0); label.classList.toggle("back", sz < 0);
    });
  }
  probes.forEach((pr) => overlay.anchor(pr.el, () => pr.c));
  overlay.each(() => drawAxes());

  setRenderScale(); iso(); paint();

  /* support/debug hook - the browser tier drives the stage through it, without pixel picking */
  window._vdbg = window._vdbg || {};
  window._vdbg["gstage:" + sessionId] = {
    tools: tb,
    thermal: true, parts: () => [...parts.keys()], selected: () => selected, lit: () => (lit ? [...lit] : []),
    select: (r) => { select(r); panel.select(r); },
    opacity: (r) => (parts.get(r) ? parts.get(r).actor.getProperty().getOpacity() : null),
    color: (r) => (parts.get(r) ? parts.get(r).actor.getProperty().getColor() : null),
    pickAt,
    screenOf: (pt) => {
      const size = apiRW.getSize(), rect = host.getBoundingClientRect();
      const nd = ren.worldToNormalizedDisplay(pt[0], pt[1], pt[2], size[0] / size[1]);
      return [rect.left + nd[0] * rect.width, rect.top + (1 - nd[1]) * rect.height];
    },
    centreOf: (r) => { const b = parts.get(r).pd.getBounds(); return [(b[0] + b[1]) / 2, (b[2] + b[3]) / 2, b[5]]; },
    airbox: () => !!airbox, xray: () => xray, setXray: (on) => { xray = !!on; paint(); },
    probes: () => probes.length, pins: () => 0, outline: () => !!outline,
    iso, frame, cam: () => cam, render: () => rw.render(),
  };
  return {
    select, hover, frame, probe,
    stop: () => { overlay.stop(); canvas.ro.disconnect(); delete window._vdbg["gstage:" + sessionId]; },
  };
}


/** A proposal's value with every length re-read by `f`, by the server's own rule
 *  (application/geometry_check.rescaled_lengths): keys ending _mm or _m by f, areas (_mm2, _m2) by
 *  f squared, at any depth; keys with no unit are left alone. */
function atScale(key, v, f) {
  const by = /_mm2$|_m2$/.test(key) ? f * f : /_mm$|_m$/.test(key) ? f : 0;
  const scale = (x) => (Array.isArray(x) ? x.map(scale) : typeof x === "number" ? x * by : x);
  if (by) return scale(v);
  if (Array.isArray(v)) return v.map((x) => atScale("", x, f));
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, atScale(k, x, f)]));
  return v;
}
