// Responsibility: The FEA stage's "Simplify for faster solves" box - drawn where the deployment offers CAD simplification,
//                 read on confirm.
// Owns: the box's markup and how a form's answer becomes the confirm body's `simplify`.
// Boundaries: the proposal says whether it is offered (`simplify_available`) and what was confirmed (`simplify`);
//             render/fea_form.js places it and adds what it reads to the body it already sends. It removes nothing:
//             the worker decides what is safe to remove, feature by feature, with a local simulation check.

import { esc } from "../core/format.js";
import * as chips from "../shell/chips.js";
import { MARK_BOXES, markingRole, restoreMark, setMarking } from "../viewer/face_pick.js";

/** The words, kept in one place so the stage and its tests say the same thing. */
export const SIMPLIFY_WORDS = {
  label: "Simplify for faster solves",
  help: "Small holes and rounded or chamfered outside edges that barely change the result may be removed before "
    + "meshing (inside fillets and chamfers always stay: a sharp inside corner would spoil your stresses). Each one is checked "
    + "with a local simulation under a standard test load, or the supports and loads you mark below, and they are "
    + "removed only if all of them together change stiffness by under {budget}. "
    + "Loads you apply on or right next to a removed feature can move your result more. You get the simplified STEP too.",
  // the run routes past simplification when the file is meshed as uploaded (pipeline/graph.py), so the box stands aside
  asUploaded: "Not with “Mesh my file as uploaded”: your file is meshed exactly as you uploaded it.",
  // a repair of the CAD only ends with the fixed STEP and meshes nothing (pipeline/graph.py), so there is no solve to speed
  repairOnly: "Not with “Repair CAD only”: nothing is meshed, so there is nothing to simplify for.",
};

/** The help in the deployment's own budget (the proposal's `simplify_budget_pct`); the shipped 0.1% otherwise. The
 *  budget is a placeholder in the words ({budget}), never a phrase replaced - rewording the help cannot leave a number
 *  the deployment does not run. */
export function simplifyHelp(pct) {
  const ok = typeof pct === "number" && isFinite(pct) && pct > 0;
  return SIMPLIFY_WORDS.help.replace("{budget}", ok ? `${+pct.toFixed(4)}%` : "0.1%");
}

/** The optional supports and loads, marked on the part for the check (render below, read with the box). */
export const MARK_WORDS = {
  intro: "Optional: mark where the part is held and where it is loaded. The check then uses your loads instead of the "
    + "standard one, and never removes a feature on a face you mark. Marking only one of them keeps those faces and "
    + "uses the standard load.",
  held: "Mark where it's held",
  loaded: "Mark where it's loaded",
  marking: "Click faces on the part. Click a face again to unmark it.",
  done: "Done marking",
  // the confirmed marks are not shown again: the part was checked again since, and its faces may be numbered anew.
  // They are kept - confirmed again with the tick and none sent, too (api/v1/geometry._hidden_marks_kept). On the worker
  // each still protects the features where it was made, from what was stored of it (cad/simplify pick_boxes), and is
  // looked for on the part by its size and place to hold or load it there (resolve_picks); one not found is said on
  // the result (`marks_lost`) - never "meshed as uploaded", which only a mark with nothing stored of it brings
  // marking any face sends those marks and no others (they are checked on the map in force; the hidden ones were made
  // on another, and one record holds one map's marks): said, never a "kept" line beside marks that replace them
  lost: "The faces you marked before cannot be shown on the part as checked now, but they are kept: no feature where "
    + "they were made is removed, and the check looks for each face on the part by its size and place to hold or load "
    + "it there - if the part is simplified, the result says if one was not found. Marking faces again replaces them "
    + "all; untick the box to drop them.",
};
const ROLE_BOX = { held: "simp-held", loaded: "simp-loaded" };

/** Whether the stage offers the box, and whether it starts ticked (what was confirmed before; unticked otherwise). */
export function simplifyOf(p) {
  const q = p || {};
  return { offered: q.simplify_available === true, on: q.simplify === true };
}

/** The box as HTML, or "" where the deployment does not offer simplification. */
export function simplifyChoiceHtml(p) {
  const c = simplifyOf(p);
  if (!c.offered) return "";
  const marks = (p || {}).simplify_marks || {};
  // an attribute: esc() leaves double quotes, which would end it
  // NO FACE MAP TO CLICK ON (`simplify_can_mark` false): not kept yet, or never - followed on each poll
  const can = (p || {}).simplify_can_mark === false ? "0" : "1";
  return `<fieldset class="sc-choice" data-can-mark="${can}" data-marks="${esc(JSON.stringify(marks)).replace(/"/g, "&quot;")}">
      <legend class="rc-k">Simplification</legend>
      <label class="rc-auto sc-opt">
        <input type="checkbox" class="sc-box" name="fea-simplify" aria-describedby="sc-help"${c.on ? " checked" : ""}>
        <span>${esc(SIMPLIFY_WORDS.label)}
          <span class="rc-opt-h" id="sc-help">${esc(simplifyHelp((p || {}).simplify_budget_pct))}</span></span>
      </label>
      <div class="sc-marks"${c.on ? "" : " hidden"}>
        <p class="rc-opt-h sc-intro">${esc(MARK_WORDS.intro)}</p>
        ${["held", "loaded"].map((r) => `<div class="sc-role" data-role="${r}">
          <button type="button" class="v-btn v-quiet sc-mark" data-role="${r}" aria-pressed="false">${esc(MARK_WORDS[r])}</button>
          <div class="sc-row" data-role="${r}"></div></div>`).join("")}
        <p class="rc-opt-h sc-hint" aria-live="polite"></p>
        ${(p || {}).simplify_marks_lost ? `<p class="rc-opt-h sc-lost">${esc(MARK_WORDS.lost)}</p>` : ""}
      </div>
      <p class="rc-opt-h sc-asis" hidden>${esc(SIMPLIFY_WORDS.asUploaded)}</p>
    </fieldset>`;
}

/** End marking on the part: the role buttons back to their words and the hint cleared (marks kept). */
function endMarking(set) {
  setMarking(null);
  if (!set) return;
  for (const b of set.querySelectorAll(".sc-mark")) {
    b.setAttribute("aria-pressed", "false");
    b.textContent = MARK_WORDS[b.dataset.role];
  }
  const hint = set.querySelector(".sc-hint");
  if (hint) hint.textContent = "";
}

/** Drop every face marked for simplification: after a confirmation that carried them, and before another part's form,
 *  so a mark never outlives its part (a stale chip would catch the next click on the viewer, or be sent again). */
export function clearSimplifyMarks() {
  setMarking(null);
  for (const name of MARK_BOXES) chips.clear(name, { silent: false });
}

/** The marking buttons shown or hidden: none where there is no part to click (a chat card, off any stage) or no face
 *  map to click on (the check kept none, or not yet) - buttons that could only fail, or mark another part still bound.
 *  Marks confirmed before still come back, and can still be dropped. Hidden, the help no longer sends the customer to
 *  marking below; a marking under way on this form ends. */
function showMarking(set) {
  const can = set.dataset.part === "1" && set.dataset.canMark !== "0";
  for (const el of set.querySelectorAll(".sc-mark, .sc-intro, .sc-hint")) el.hidden = !can;
  if (!can && set.querySelector('.sc-mark[aria-pressed="true"]')) endMarking(set);
  const help = set.querySelector("#sc-help");
  if (help) {
    if (!help.dataset.full) help.dataset.full = help.textContent;
    help.textContent = can ? help.dataset.full
      : help.dataset.full.replace(", or the supports and loads you mark below,", ",");
  }
}

/** A face map landing after the form was drawn (the stage opens while the part is still being named), or one gone:
 *  the marking buttons follow the proposal's `simplify_can_mark`. True when they changed. */
export function followSimplifyChoice(root, p) {
  const set = root && root.querySelector ? root.querySelector(".sc-choice") : null;
  if (!set || !p || typeof p.simplify_can_mark !== "boolean") return false;
  const can = p.simplify_can_mark ? "1" : "0";
  if (set.dataset.canMark === can) return false;
  set.dataset.canMark = can;
  showMarking(set);
  return true;
}

let _markedFor = null;   // the stage whose faces the marks are on: its id, or the form's element when it has none

/** Wire the box: ticking it shows the marking, each role's button turns picking on the part on for that role (and
 *  off for the other), unticking it ends marking and drops the marks. */
export function bindSimplifyChoice(root, { sessionId = "" } = {}) {
  const set = root && root.querySelector ? root.querySelector(".sc-choice") : null;
  if (!set) {
    // a form without the box (not offered here): nothing may stay marking from another form
    if (markingRole()) clearSimplifyMarks();
    _markedFor = null;
    return;
  }
  // the stage's id when the form is on one; a form elsewhere (a chat card) is its own element - never "", which every
  // such card shares, so one card's marks would be sent with another part's confirmation
  const stage = (root.closest && root.closest("[id^='gstage-']")) || root;
  const key = stage.id || stage;
  if (key !== _markedFor) { clearSimplifyMarks(); _markedFor = key; }
  const box = set.querySelector('input[name="fea-simplify"]'), marks = set.querySelector(".sc-marks");
  const hint = set.querySelector(".sc-hint");
  set.dataset.part = sessionId ? "1" : "0";
  showMarking(set);
  for (const [role, name] of Object.entries(ROLE_BOX)) {
    const row = set.querySelector(`.sc-row[data-role="${role}"]`);
    if (row) chips.mount(name, row);
  }
  // THE CONFIRMED MARKS, back with the confirmed tick: a form drawn again and confirmed again keeps them
  if (box && box.checked && MARK_BOXES.every((n) => chips.items(n).length === 0)) {
    let kept = {};
    try { kept = JSON.parse(set.dataset.marks || "{}"); } catch { kept = {}; }
    for (const [role, name] of Object.entries(ROLE_BOX)) {
      for (const f of kept[role] || []) restoreMark(name, f, sessionId);
    }
  }
  const press = (role) => {
    for (const b of set.querySelectorAll(".sc-mark")) {
      const on = b.dataset.role === role;
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.textContent = on ? MARK_WORDS.done : MARK_WORDS[b.dataset.role];
    }
    setMarking(role ? ROLE_BOX[role] : null, (line) => { if (hint) hint.textContent = line || MARK_WORDS.marking; });
    if (hint) hint.textContent = role ? MARK_WORDS.marking : "";
  };
  set.addEventListener("click", (e) => {
    const b = e.target && e.target.closest ? e.target.closest(".sc-mark") : null;
    if (!b || !set.contains(b)) return;
    press(b.getAttribute("aria-pressed") === "true" ? null : b.dataset.role);
  });
  let following = false;   // the box is being unticked or ticked again for the other choice (follow), not by the user
  if (box) box.addEventListener("change", () => {
    if (marks) marks.hidden = !box.checked;
    if (!box.checked) {
      press(null);
      for (const name of MARK_BOXES) chips.clear(name, { silent: false });
      // UNTICKED BY THE USER, THE MARKS IT COULD NOT SHOW ARE DROPPED, as its line says: the line goes, so a tick again
      // never sends them back (readSimplifyChoice reads the line). A moment on the other choice keeps them (follow)
      if (!following) for (const el of set.querySelectorAll(".sc-lost")) el.remove();
    }
  });
  // "MESH MY FILE AS UPLOADED" (render/repair_choice.js) changes nothing in the file, and "REPAIR CAD ONLY" meshes
  // nothing, so neither is simplified: chosen, the box is unticked (its marks dropped) and disabled, with the line
  // saying why; chosen away from, it is back - TICKED AGAIN WITH ITS MARKS when it was ticked: a moment on the other
  // choice must not quietly lose the tick and every face marked (sent, the form says only what it shows)
  const asIs = root.querySelector(".rc-asis-box"), note = set.querySelector(".sc-asis");
  const repairOnly = () => {
    const r = root.querySelector('.rc-choice input[type="radio"][value="standalone"]');
    return !!(r && r.checked && !r.disabled);
  };
  let heldBack = null;   // {role: [{id, label, map}]} of a ticked box held by the other choice
  const follow = () => {
    const why = asIs && asIs.checked ? SIMPLIFY_WORDS.asUploaded : repairOnly() ? SIMPLIFY_WORDS.repairOnly : "";
    if (box && why && box.checked) {
      heldBack = Object.fromEntries(Object.entries(ROLE_BOX).map(([role, name]) =>
        [role, chips.items(name).map((i) => ({ ...i.value }))]));
      following = true;
      box.checked = false; box.dispatchEvent(new Event("change", { bubbles: true }));
      following = false;
    }
    if (box) box.disabled = !!why;
    if (note) { note.hidden = !why; note.textContent = why; }
    if (box && !why && heldBack) {
      const back = heldBack;
      heldBack = null;
      following = true;
      box.checked = true; box.dispatchEvent(new Event("change", { bubbles: true }));
      following = false;
      for (const [role, name] of Object.entries(ROLE_BOX)) for (const f of back[role] || []) restoreMark(name, f, sessionId);
    }
  };
  // the as-uploaded box's own listener runs before repair_choice's (on the document) gives the radios back: read again
  // once this change has been handled, so a "Repair CAD only" still chosen holds the box when it is unticked
  if (asIs) asIs.addEventListener("change", () => { follow(); setTimeout(follow, 0); });
  for (const r of root.querySelectorAll('.rc-choice input[type="radio"]')) r.addEventListener("change", follow);
  follow();
}

/** What the form says: `{simplify}` where the box is shown, with the marked faces (`simplify_held`,
 *  `simplify_loaded`, as {id, label, map}) when it is ticked and any were marked; {} where it is not shown. */
export function readSimplifyChoice(root) {
  const box = root && root.querySelector ? root.querySelector('input[name="fea-simplify"]') : null;
  if (!box) return {};
  // reading ends marking, and its buttons say so: a confirmation that fails leaves the form as it can be used
  endMarking(root.querySelector(".sc-choice"));
  const out = { simplify: !!box.checked && !box.disabled };
  const held = chips.payload(ROLE_BOX.held).faces, loaded = chips.payload(ROLE_BOX.loaded).faces;
  // one role alone is sent too: its faces are kept, under the standard load (the server says so in the declaration)
  if (out.simplify && (held.length || loaded.length)) Object.assign(out, { simplify_held: held, simplify_loaded: loaded });
  // THE MARKS THIS FORM COULD NOT SHOW (its "cannot be shown" line): sent with none, the server keeps them - said by the
  // form, never judged by the server from the map at confirm time (a re-check since the draw would bring back marks
  // the customer removed from a form that showed them)
  else if (out.simplify && root.querySelector(".sc-choice .sc-lost")) out.simplify_marks_lost = true;
  return out;
}
