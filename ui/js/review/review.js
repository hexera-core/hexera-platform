// Responsibility: Give the meshing engineer the full-screen review of a parked repair run - the
//                 groups of unsure defects as a rail, one defect per screen with the part pinned
//                 and framed on it, three ways to answer, and "Run it" to resume the run.
// Owns: the review's screen state (which group, which item, which phase), its reduced 3D view,
//       and the words on every screen.
// Boundaries: it decides nothing about a defect and starts no run itself - every answer is a
//             POST the API judges, and "Run it" hands the ending back to the page that opened it.

/* THE REVIEW. The repair run parked itself because the rules were unsure about some defects. The
 * engineer sees them a group at a time: the first few of a group (its sample) one by one, then -
 * if the rest could be treated the same way - one question: fix all N the same way, or keep going.
 * Nothing is applied without an answer, and "Run it" is always there: whatever is unanswered
 * goes through unreviewed, and the screen says how many.
 *
 * WHAT THE API FORCES ON A REDIRECT. The route records a redirect the moment it is interpreted,
 * in the same call that returns the playback, so "confirm before it records" cannot be built
 * as asked. The screen says the interpretation back at once, says that it is recorded, and does
 * not move on until the engineer says "that's right"; "change it" reopens the box (a new redirect,
 * "Leave it" or "Do that" each overwrite the recorded one).
 */
import { getReview, postReviewDecision, postReviewRun } from "../api/endpoints.js";
import { getGeometrySkin } from "../api/endpoints.js";
import { esc } from "../core/format.js";
import { CHANGE_WORDS, PROBLEM_WORDS, changeGroupWords, changeRunSaid, deviationLegend, isChangeReview, isPlain }
  from "../core/repair_words.js";
import { deviationColour } from "../viewer/repair_view.js";
import { getRepairSurfaces } from "../api/endpoints.js";
import { b64f32, b64u32, loadVtk } from "../viewer/geometry_stage.js";
import { mountCanvas } from "../viewer/scene/canvas.js";
import { aspectOf, fitBounds } from "../viewer/scene/fit.js";
import { shield } from "../viewer/view_controls.js";
import { makeOverlay } from "../viewer/scene/overlay.js";

const BACKGROUND = [0.02, 0.02, 0.02], BODY = [0.77, 0.76, 0.72], SEL = "#e22c2c";

/* ---------- words ---------- */

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/* A REPAIR CHANGE WAITING FOR APPROVAL (CRS v5 beta, Decision 2, review row): its words and its test live in
   core/repair_words.js (CHANGE_WORDS, isChangeReview, changeRunSaid); this screen draws them. */
export { CHANGE_WORDS, changeRunSaid, isChangeReview };

/** What the parked run's page says: how many defects wait, and the promise. */
export function parkedCopy(review) {
  if (isChangeReview(review)) return CHANGE_WORDS.parked;
  const open = Number((review || {}).open || 0);
  const groups = ((review || {}).groups || []).length;
  // THE SERVER'S WORDS (final_result._render_parked): the repairs it was sure of were kept, so
  // "stopped before changing anything" would be false on any run that kept one.
  return `CAD Repair System is waiting on you: ${plural(open, "defect is", "defects are")} `
    + `waiting in ${plural(groups, "group", "groups")}. nothing was changed without you - your file `
    + "is as it was except for the repairs it was sure of.";
}

/* THE LANGUAGE RULE (core/repair_words.js): a defect is named in the customer's words and a proposed repair is said,
   never its operation's identifier. A code with no plain name is shown only if it reads as words. */
/* the older check's defect codes, in the spec's plain names (seen on slug crsv5ui: SELF_INTERSECTION, SMALL_EDGE) */
const CODE_WORDS = {
  self_intersection: "intersecting surfaces", small_edge: "tiny or sliver feature",
  small_face: "tiny or sliver feature", sliver_face: "tiny or sliver feature", free_edge: "hole or open surface",
  open_shell: "hole or open surface", gap: "thin gap", invalid_tolerance: "damaged geometry", seam: "seam problem",
};
/** A defect code's plain name; a code neither table knows is "problem" - a code is never shown, humanised or not. */
export function defectName(code) {
  const c = String(code || "").toLowerCase();
  return PROBLEM_WORDS[c] || CODE_WORDS[c] || "problem";
}
/* WHAT A PROPOSED REPAIR DOES, said: an operation is never named by its identifier, humanised or not */
const OP_WORDS = {
  sew: "sew the gap shut", heal_self_intersections: "separate the surfaces that cross",
  fix_small_faces: "remove the tiny faces", remove_small_edges: "remove the tiny edge",
  fill_planar_holes: "close the hole", fill_nonplanar_holes: "close the hole", close_wire_gaps: "close the gap",
};
function proposalLine(item) {
  const p = item.proposal;
  if (!p || !p.op) return "";
  const said = OP_WORDS[p.op] || (isPlain(p.words) ? p.words : "repair it");
  return `${said}${p.rationale && isPlain(p.rationale) ? " - " + p.rationale : ""}`;
}

/** A defect's measurements as a customer reads them: numbers only, under a plain name - never the face ids, the
 *  fingerprints or index lists the check keeps for the engineer (those stay on the admin's page). */
export function measurementRows(m) {
  return Object.entries(m || {}).filter(([k, v]) => typeof v === "number" && Number.isFinite(v)
    && !/(^|_)(id|ids|index|indices|fingerprint|fingerprints|count_internal)$/.test(k))
    .map(([k, v]) => {
      const mm = /_mm$/.test(k), name = k.replace(/_mm$/, "").replaceAll("_", " ");
      return isPlain(name) ? [name, `${Number(v.toPrecision(3))}${mm ? " mm" : ""}`] : null;
    }).filter(Boolean);
}

const ANSWER_WORDS = { accepted: "you accepted the fix", redirected: "you asked for something else",
  left: "you left it", unreviewed: "it went through unanswered" };

/** What became of this defect last time, when it has been put to the engineer before. "" if not. */
export function historyLine(item) {
  const h = (item || {}).decision_history || [];
  if (!h.length) return "";
  const last = h[h.length - 1] || {};
  const why = last.outcome_reason && last.outcome_reason !== "not_reached"
    ? ` (${last.outcome_reason === "discarded_with_result"
      ? "the final safety check threw the whole result away" : String(last.outcome_reason).replaceAll("_", " ")})` : "";
  if (last.outcome === "rolled_back" || last.outcome === "unplayable") {
    return `this was tried before and could not be done safely${why}.`;
  }
  if (last.outcome === "not_reached") return `this was answered before, but the run ended before it was tried${why}.`;
  if (last.outcome === "kept") return "this was fixed before and has come back.";
  return `this was put to you before: ${ANSWER_WORDS[last.state] || "it was answered"}.`;
}

/** The other rim(s) of a pairing: an item in this review when there is one, else its fingerprint
 *  from the pairing key (a short key lists the pair's fingerprints; a long one is a digest). */
function partnerOf(item, all) {
  if (!item.pairing_key) return null;
  const inReview = all.find((i) => i.id !== item.id && i.pairing_key === item.pairing_key);
  if (inReview) return { item: inReview, line: `paired with ${defectName(inReview.defect_code)} `
    + `${inReview.entity_type} ${inReview.entity_index} - it is pinned too, in the other colour.` };
  const named = item.pairing_key.startsWith("pair:") ? []
    : item.pairing_key.split(",").filter((f) => f && f !== item.fingerprint);
  return { item: null, line: named.length
    ? `paired with ${named.join(", ")}, which is not in this review.`
    : "paired with another defect that is not in this review." };
}

/** The size a defect is ordered by: its largest measurement. */
export function sizeOf(item) {
  const vals = Object.values(item.measurements || {}).filter((v) => typeof v === "number");
  return vals.length ? Math.max(...vals.map(Math.abs)) : 0;
}

const unanswered = (groups) => groups.reduce(
  (n, g) => n + g.items.filter((i) => i.state === "open").length, 0);

/** The mint cap's honesty line: the review holds the largest of a larger number. "" when not capped. */
export function truncatedCopy(review) {
  const cut = Number((review || {}).truncated || 0);
  if (!(cut > 0)) return "";
  const total = Number(review.total || 0), shown = Math.max(total - cut, 0);
  return `showing the ${shown} largest of ${total} - the other ${cut} were too many to put to you one by one.`;
}

const STANDING = '<p class="rv-standing">your earlier answer stays recorded until you replace it.</p>';

/** A waiting change's name: the problem it fixed, in plain words, or the whole part. */
function changeName(code) {
  return String(code || "").toLowerCase() === "whole_part" ? CHANGE_WORDS.part : defectName(code);
}

function changeUnansweredLine(n) {
  return n ? `${plural(n, "change", "changes")} still unanswered - an unanswered change keeps your original.`
    : "every change is answered.";
}

function unansweredLine(n) {
  return n ? `${plural(n, "defect", "defects")} still unanswered - they go through unreviewed.`
    : "every defect is answered.";
}

/* ---------- the reduced 3D view: the part, a pin, the camera on the defect ---------- */

/* The geometry stage's machinery in the small: the same skin, the same HTML pin that follows its
   point every frame, the same look-at-the-entity camera move. It has no openings, no form and no
   measuring - the bar is pin + camera-to-entity + orbit. */
async function mountView(host, sessionId, jobId) {
  if (!sessionId) return null;
  let surf;
  try { surf = await getGeometrySkin(sessionId); await loadVtk(); } catch { return null; }
  // THE SAME BOOT EVERY SCENE GETS, including the three-light rig the geometry stage has always
  // had and this view never did: until now the review rode vtk's default headlight, which lights
  // the part flat from dead ahead. The part is lit here the way it is lit on the stage.
  const canvas = mountCanvas(host, { background: BACKGROUND, ignore: ".vt,.v-ov,.rv-ba,.v-legend" });
  const { ren, rw, apiRW, cam } = canvas;
  const scale = canvas.setRenderScale;
  const overlay = makeOverlay(canvas);
  const addSkin = (skin) => (skin.patches || []).map((pt) => {
    let pts, polys, normals = null;
    if (pt.polys_b64) { pts = b64f32(pt.points_b64); polys = b64u32(pt.polys_b64);
      if (pt.normals_b64) normals = b64f32(pt.normals_b64); }
    else { pts = b64f32(pt.positions_b64); const n = pts.length / 9; polys = new Uint32Array(n * 4);
      for (let t = 0; t < n; t++) polys.set([3, t * 3, t * 3 + 1, t * 3 + 2], t * 4); }
    const pd = vtk.Common.DataModel.vtkPolyData.newInstance();
    pd.getPoints().setData(pts, 3); pd.getPolys().setData(polys);
    if (normals && normals.length === pts.length) {
      pd.getPointData().setNormals(vtk.Common.Core.vtkDataArray.newInstance(
        { name: "Normals", values: normals, numberOfComponents: 3 }));
    }
    const mapper = vtk.Rendering.Core.vtkMapper.newInstance(); mapper.setInputData(pd);
    const actor = vtk.Rendering.Core.vtkActor.newInstance(); actor.setMapper(mapper);
    const pr = actor.getProperty(); pr.setColor(...BODY); pr.setInterpolationToPhong();
    pr.setAmbient(0.32); pr.setDiffuse(0.76); pr.setSpecular(0.12); pr.setSpecularPower(20);
    ren.addActor(actor);
    return actor;
  });
  const beforeActors = addSkin(surf);
  /* BEFORE AND AFTER. When the repair's own surfaces are there (the part as it would be with the repairs it is
     asking about), the view switches between the part as uploaded and the part repaired, on the same camera. */
  const rs = await getRepairSurfaces(jobId).catch(() => null);
  const afterActors = rs && rs.repaired ? addSkin(rs.repaired) : [];
  afterActors.forEach((a) => a.setVisibility(false));
  /* HOW FAR FACES MOVED, on the part as repaired: the colouring the repair view draws (viewer/repair_view.js), against
     the review threshold - what the person is asked to approve, seen before they answer. */
  const dev = (rs && rs.deviation) || {};
  const legend = deviationLegend({ review_threshold_mm: dev.allowed_mm, max_change_mm: dev.max_mm });
  // where review starts, in the legend's words (`allowedText`, or its `markText` where the legend gives a mark)
  const reviewAt = legend.allowedText || (legend.markText ? `review over ${legend.markText}` : "");
  const allowed = Number(dev.allowed_mm) || Number(dev.max_mm) || 1;
  const moved = afterActors.map((a, i) => {
    const pt = ((rs && rs.repaired && rs.repaired.patches) || [])[i] || {};
    if (!pt.deviation_b64) return null;
    const n = a.getMapper().getInputData().getPoints().getNumberOfPoints(), d = b64f32(pt.deviation_b64);
    if (d.length !== n) return null;      // a field that does not match the points would colour the wrong faces
    const rgb = new Uint8Array(n * 3);
    for (let k = 0; k < n; k++) deviationColour(d[k], allowed, rgb, k * 3);
    return rgb;
  });
  const hasMoved = moved.some(Boolean);
  if (afterActors.length) {
    host.insertAdjacentHTML("beforeend", `<div class="rpv-ctl rv-ba"><div class="rpv-seg" role="group" aria-label="Before or after the repair">`
      + `<button type="button" class="rpv-opt on" data-v="before" aria-pressed="true">Before</button>`
      + `<button type="button" class="rpv-opt" data-v="after" aria-pressed="false">After</button>`
      + (hasMoved ? `<button type="button" class="rpv-opt" data-v="moved" aria-pressed="false">${esc(legend.title)}</button>` : "")
      + "</div></div>"
      + (hasMoved ? `<div class="v-legend rpv-dev rv-dev" hidden><span class="lg-h"><b>${esc(legend.title)}</b></span>`
        + (reviewAt ? `<span>${esc(reviewAt)}</span>` : "")
        + (legend.maxText ? `<span class="mxv">${esc(legend.maxText)}</span>` : "") + "</div>" : ""));
    // THE SWITCHES ARE THE PAGE'S, NOT THE CAMERA'S: vtk listens on `host`, and a press that reached it captured the
    // pointer there, so the release and the click landed on `host` - no switch answered a mouse (slug crsv5rv)
    shield(host.querySelector(".rv-ba"));
    host.querySelectorAll(".rv-ba .rpv-opt").forEach((b) => {
      b.onclick = () => {
        const v = b.dataset.v, after = v !== "before";
        beforeActors.forEach((a) => a.setVisibility(!after)); afterActors.forEach((a) => a.setVisibility(after));
        afterActors.forEach((a, i) => {
          const m = a.getMapper();
          if (v === "moved" && moved[i]) {
            m.getInputData().getPointData().setScalars(vtk.Common.Core.vtkDataArray.newInstance(
              { name: "moved", values: moved[i], numberOfComponents: 3 }));
            m.setScalarModeToUsePointData(); m.setColorModeToDirectScalars(); m.setScalarVisibility(true);
          } else m.setScalarVisibility(false);
        });
        const leg = host.querySelector(".rv-dev");
        if (leg) leg.hidden = v !== "moved";
        host.querySelectorAll(".rv-ba .rpv-opt").forEach((o) => {
          const on = o === b; o.classList.toggle("on", on); o.setAttribute("aria-pressed", on ? "true" : "false"); });
        rw.render();
      };
    });
  }
  cam.azimuth(45); cam.elevation(25); ren.resetCamera(); rw.render();
  const bs = ren.computeVisiblePropBounds();
  const diag = Math.max(Math.hypot(bs[1] - bs[0], bs[3] - bs[2], bs[5] - bs[4]), 1e-9);
  const bounds = bs.slice();

  const pin = document.createElement("div");
  pin.className = "rv-pin"; pin.style.display = "none";
  host.appendChild(pin);
  const mate = document.createElement("div");
  mate.className = "rv-pin rv-pin-partner"; mate.style.display = "none";
  host.appendChild(mate);
  // THE SKIN'S OWN SCALE. Cameras are minted in the kernel's millimetres; the stored skin is in
  // metres as the check read the file, and is rescaled when the user confirms another unit
  // (application/geometry_check._rescale_skin records the factor) - the same correction the
  // geometry stage gets from scale_to_m. Without it a re-unitted part's pin lands off the part.
  const toSkin = (mm) => (mm / 1000) * (Number(surf.rescaled_by) || 1);
  let at = null;                       // the defect's point, in the skin's units (metres)
  let mateAt = null;                   // its paired partner's, when it has one on screen
  // the whole part on screen with a margin, for the pane's real shape (viewer/scene/fit.js)
  const fit = () => {
    if (!fitBounds(cam, bounds, aspectOf(canvas.apiRW))) ren.resetCamera(bounds);
    ren.resetCameraClippingRange(); rw.render(); };
  // THE RESIZE POLICY IS THE SHARED ONE NOW. This view used "has a defect been pinned yet" as its
  // proxy for "has the camera been placed deliberately" - which was right about `show()` and
  // blind to the user: an orbit, then a resize, and the view snapped back to the whole part.
  // `canvas.touched` is set by a press on the canvas, and `show()` sets it for its own camera
  // move, so the proxy's correct behaviour is kept and the user's orbit is kept too.
  canvas.fit = fit;
  overlay.anchor(pin, () => at);
  overlay.anchor(mate, () => mateAt);
  const place = () => { overlay.tick(); return pin.style.display !== "none"; };

  /** Put the pin on the defect and bring the camera to it, looking down its normal; a paired
   *  partner's camera, when given, gets the second pin. */
  function show(camera, partner) {
    const pc = ((partner || {}).centroid_mm || []);
    mateAt = pc.length === 3 ? pc.map(toSkin) : null;
    const c = ((camera || {}).centroid_mm || []);
    if (c.length !== 3) { at = null; canvas.touched = false; fit(); place(); return; }
    at = c.map(toSkin);
    // a camera placed on a defect is a deliberate framing: a later resize must not undo it
    canvas.touched = true;
    let n = (camera.normal || [0, 0, 0]).slice();
    const L = Math.hypot(n[0], n[1], n[2]);
    n = L > 1e-9 ? n.map((v) => v / L) : [-0.5, -0.5, 0.7];
    const reach = Math.max(toSkin(camera.extent_mm || 0) * 4, 0.3 * diag);
    cam.setFocalPoint(...at);
    cam.setPosition(at[0] + n[0] * reach, at[1] + n[1] * reach, at[2] + n[2] * reach);
    cam.setViewUp(...(Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [0, 1, 0]));
    ren.resetCameraClippingRange(); rw.render(); place();
  }
  scale(); fit();
  window._vdbg = window._vdbg || {};
  window._vdbg["review:" + jobId] = {
    focal: () => cam.getFocalPoint(), pin: () => at, partner: () => mateAt,
    visible: () => (place() ? 1 : 0),
    beforeAfter: () => afterActors.length > 0,
    moved: () => hasMoved,
    coloured: () => afterActors.some((a) => a.getMapper().getScalarVisibility()),
    camera: () => cam.getPosition(),
  };
  return { show, stop() { overlay.stop(); canvas.ro.disconnect(); delete window._vdbg["review:" + jobId]; } };
}

/* ---------- the review ---------- */

/** Open the full-screen review for a job. Resolves to a controller once the review is drawn.
 *  `opts.onRun({ok, unanswered, said})` hears "Run it" succeed; `opts.onLost({said})` hears that the
 *  repair being approved is no longer stored (the caller offers a fresh run); `opts.onClose()` the way back to
 *  the run page. An `offered` review (the run was delivered) is read, not decided. */
export async function openReview(jobId, opts = {}) {
  document.getElementById("rv-" + jobId)?.remove();
  const review = await getReview(jobId);
  const readonly = review.status !== "open";
  const groups = review.groups || [];
  const itemById = new Map(groups.flatMap((g) => g.items.map((i) => [i.id, i])));
  const change = isChangeReview(review);

  const root = document.createElement("div");
  root.className = "rv"; root.id = "rv-" + jobId;
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-label", change ? CHANGE_WORDS.title : "Review the unsure defects");
  root.innerHTML = `<header class="rv-head">
      <b class="rv-title">${change ? esc(CHANGE_WORDS.title) : "Review before CAD Repair System runs"}</b>
      <span class="rv-unanswered"></span>
      ${truncatedCopy(review) ? `<span class="rv-truncated">${esc(truncatedCopy(review))}</span>` : ""}
      <button type="button" class="rv-back">Back to the run</button>
      ${readonly ? "" : `<button type="button" class="rv-run">${change ? esc(CHANGE_WORDS.finish) : "Run it"}</button>`}
    </header>
    <aside class="rv-rail"><ol></ol></aside>
    <main class="rv-main"><div class="rv-view"></div><section class="rv-panel"></section></main>
    <footer class="rv-note" role="status"></footer>`;
  document.body.appendChild(root);
  const $ = (s) => root.querySelector(s);
  const panel = $(".rv-panel"), note = $(".rv-note");

  let gi = -1, phase = "sample", queue = [], shownIdx = 0, shownTotal = 0, view = null, closed = false, busy = false;
  let pendingCamera = null, pendingPartner = null;

  mountView($(".rv-view"), review.geometry_session_id, jobId).catch(() => null).then((v) => {
    if (closed) { v?.stop(); return; }       // the review was closed while the part loaded
    view = v;
    if (!v) $(".rv-view").innerHTML = '<p class="rv-noview">the part can\'t be shown here - '
      + "you can still decide; the defect is described beside it.</p>";
    else if (pendingCamera) v.show(pendingCamera, pendingPartner);
  });

  /* ONE ANSWER IN FLIGHT. A second click while a POST is out would send a second decision and
     skip a defect; the controls are held until the server has answered, and a request that never
     arrives leaves the defect on screen with a note. */
  async function guarded(fn) {
    if (busy) return;
    busy = true;
    const held = [...root.querySelectorAll(".rv-panel button, .rv-panel textarea, .rv-run")];
    held.forEach((b) => { b.disabled = true; });
    try { await fn(); }
    catch { say("that didn't reach the server - try again."); }
    finally { busy = false; held.forEach((b) => { b.disabled = false; }); }
  }
  const frame = (camera, partner = null) => {
    pendingCamera = camera; pendingPartner = partner; if (view) view.show(camera, partner); };
  const everyItem = [...itemById.values()];

  const say = (t) => { note.textContent = t || ""; };
  function paintRail() {
    $(".rv-rail ol").innerHTML = groups.map((g, i) => {
      const cls = i < gi || (phase === "done") ? "done" : i === gi ? "current" : "todo";
      return `<li class="${cls}" data-group="${esc(g.group_key)}">`
        + `<b>${esc(change ? changeName(g.defect_code) : defectName(g.defect_code))}</b>`
        + `<span>${change ? plural(g.count, "change", "changes") : plural(g.count, "defect", "defects")}</span></li>`;
    }).join("");
    $(".rv-unanswered").textContent = change ? changeUnansweredLine(unanswered(groups))
      : unansweredLine(unanswered(groups));
  }

  function finishedScreen() {
    phase = "done"; paintRail(); frame(null);
    panel.innerHTML = change ? `<h2>That is every change</h2><p>${esc(CHANGE_WORDS.done)}</p>`
      : `<h2>that is every group</h2><p>${esc(unansweredLine(unanswered(groups)))}
      ${readonly ? "" : "run it whenever you are ready."}</p>`;
  }
  function enterGroup(i) {
    gi = i;
    if (gi >= groups.length) return finishedScreen();
    const g = groups[gi];
    // a read-only review (offered, closed) asks nothing, so it shows EVERY member - the sample
    // first, then the rest - or most leftovers could never be opened
    const ids = readonly
      ? [...g.sampled_item_ids, ...g.items.map((i) => i.id).filter((id) => !sampleIds(g).has(id))]
      : g.sampled_item_ids;
    queue = ids.map((id) => itemById.get(id))
      .filter((it) => it && (readonly || it.state === "open"));
    phase = "sample"; shownIdx = 0; shownTotal = queue.length;
    advance();
  }
  const sampleIds = (g) => new Set(g.sampled_item_ids);
  const restOf = (g) => g.items.filter((i) => !sampleIds(g).has(i.id) && i.state === "open");

  function advance() {
    const g = groups[gi];
    // a defect answered meanwhile (a group redirect covered it) is not asked again
    if (!readonly) while (queue.length && queue[0].state !== "open") queue.shift();
    if (queue.length) { shownIdx += 1; return itemScreen(queue[0]); }
    if (phase === "sample" && !readonly && restOf(g).length) return applyAllScreen();
    enterGroup(gi + 1);
  }

  function itemScreen(item) {
    if (change) return changeScreen(item);
    const partner = partnerOf(item, everyItem), seen = historyLine(item);
    paintRail(); frame(item.camera, partner && partner.item ? partner.item.camera : null); say("");
    const meas = measurementRows(item.measurements).map(([k, v]) => `<li>${esc(k)}: <b>${esc(v)}</b></li>`).join("");
    const prop = proposalLine(item);
    panel.innerHTML = `<div class="rv-step">${shownIdx} of ${shownTotal}</div>
      <article class="rv-item">
        <h2>${esc(defectName(item.defect_code))} <small>${esc(item.entity_type)} ${esc(item.entity_index)}</small></h2>
        <p class="rv-msg">${esc(isPlain(item.message) ? item.message : "We found a problem here.")}</p>
        ${meas ? `<ul class="rv-meas">${meas}</ul>` : ""}
        ${prop ? `<p class="rv-prop">the repair would ${esc(prop)}</p>`
          : "<p class=\"rv-prop\">nothing was proposed for this one.</p>"}
        ${seen ? `<p class="rv-history">${esc(seen)}</p>` : ""}
        ${partner ? `<p class="rv-paired">this defect is paired with another; its answer changes what the other means. <span class="rv-partner">${esc(partner.line)}</span></p>` : ""}
      </article>
      ${readonly ? '<div class="rv-controls"><button type="button" class="rv-next">Next</button></div>'
        : `<div class="rv-controls">
          ${prop ? '<button type="button" class="rv-do">Do that</button>' : ""}
          <button type="button" class="rv-leave">Leave it</button>
        </div>
        <div class="rv-redirect"><label>or say what to try instead
          <textarea class="rv-redirect-text" rows="2" placeholder="e.g. leave the fillet alone"></textarea></label>
          <button type="button" class="rv-redirect-go">Try this instead</button>
          <div class="rv-playback-slot"></div></div>`}`;
    if (readonly) { panel.querySelector(".rv-next").onclick = () => { queue.shift(); advance(); }; return; }
    panel.querySelector(".rv-do")?.addEventListener("click", () => guarded(() => decide(item, "accept", "accepted")));
    panel.querySelector(".rv-leave").onclick = () => guarded(() => decide(item, "leave", "left"));
    panel.querySelector(".rv-redirect-go").onclick = () => guarded(() => redirect(item));
    if (item.state === "redirected") panel.querySelector(".rv-playback-slot").innerHTML = STANDING;
  }

  /* ONE CHANGE, ONE QUESTION: approve it, or keep the original. No "try this instead": the change is the repair's own,
     and the only answers that mean anything here are yes and no. */
  function changeScreen(item) {
    paintRail(); frame(item.camera); say("");
    const meas = measurementRows({ "largest change_mm": (item.measurements || {}).change_mm })
      .map(([k, v]) => `<li>${esc(k)}: <b>${esc(v)}</b></li>`).join("");
    panel.innerHTML = `<div class="rv-step">${shownIdx} of ${shownTotal}</div>
      <article class="rv-item rv-change">
        <h2>${esc(changeName(item.defect_code))}</h2>
        <p class="rv-msg">${esc(isPlain(item.message) ? item.message : "This fix changes your part.")}</p>
        ${meas ? `<ul class="rv-meas">${meas}</ul>` : ""}
        <p class="rv-prop">${esc(CHANGE_WORDS.item)}</p>
      </article>
      ${readonly ? '<div class="rv-controls"><button type="button" class="rv-next">Next</button></div>'
        : `<div class="rv-controls">
          <button type="button" class="rv-do">${esc(CHANGE_WORDS.approve)}</button>
          <button type="button" class="rv-leave">${esc(CHANGE_WORDS.keep)}</button>
        </div>`}`;
    if (readonly) { panel.querySelector(".rv-next").onclick = () => { queue.shift(); advance(); }; return; }
    panel.querySelector(".rv-do").onclick = () => guarded(() => decide(item, "accept", "accepted"));
    panel.querySelector(".rv-leave").onclick = () => guarded(() => decide(item, "leave", "left"));
  }

  /* A GROUP REDIRECT ANSWERS THE MEMBERS IT COVERED (never a paired one - the server leaves those
     out and says so), and a new answer on the same defect hands them back: the server reopens
     them, and so does the screen. */
  function cover(item, ids) {
    const now = new Set(ids || []);
    (item.covered || []).filter((id) => !now.has(id)).forEach((id) => {
      const m = itemById.get(id); if (m && m.state === "redirected") { m.state = "open"; m.coveredBy = null; } });
    now.forEach((id) => { const m = itemById.get(id); if (m) { m.state = "redirected"; m.coveredBy = item.id; } });
    item.covered = [...now];
  }

  async function decide(item, action, state) {
    const r = await postReviewDecision(jobId, { item_id: item.id, action });
    if (!r.ok) return say(failure(r, "that answer was not saved"));
    item.state = state; item.decided_at = new Date().toISOString(); cover(item, []);
    queue.shift(); advance();
  }

  async function redirect(item) {
    const box = panel.querySelector(".rv-redirect-text");
    const text = (box.value || "").trim();
    if (!text) return say("say what you want tried instead, then send it.");
    const r = await postReviewDecision(jobId, { item_id: item.id, action: "redirect", text });
    if (!r.ok) return say(failure(r, "that was not understood by the server"));
    const slot = panel.querySelector(".rv-playback-slot");
    if (r.data.kind === "directive") {
      item.state = "redirected"; item.decided_at = new Date().toISOString();
      cover(item, r.data.covered); paintRail();
      slot.innerHTML = `<div class="rv-playback"><p>${esc(r.data.playback)}</p>
        <p class="rv-recorded">that is recorded as your answer for this defect.</p>
        <button type="button" class="rv-confirm">That's right</button>
        <button type="button" class="rv-change">Change it</button></div>`;
      slot.querySelector(".rv-confirm").onclick = () => { queue.shift(); advance(); };
      slot.querySelector(".rv-change").onclick = () => { slot.innerHTML = STANDING; box.value = ""; box.focus(); };
      slot.querySelector(".rv-confirm").focus();
    } else {
      slot.innerHTML = `<div class="rv-playback rv-refused"><p>${esc(r.data.playback || r.data.reason || "that cannot be done")}</p>
        <p>${item.state === "redirected" ? "your earlier answer still stands."
          : "nothing was recorded; leave it, or say it another way."}</p></div>`;
    }
  }

  /* THE SAMPLE'S SETTLED DIRECTION, as the server reads it: every sampled answer "leave it" means
     leave the rest; otherwise the latest answer that was not a leave (an accept, or a redirect
     whose operation the rest receive). A defect a group redirect covered is not a sample answer. */
  const STATE_DIRECTION = { accepted: "accept", redirected: "redirect", left: "leave" };
  function sampleDirection(g) {
    const answered = g.sampled_item_ids.map((id) => itemById.get(id))
      .filter((i) => i && STATE_DIRECTION[i.state] && !i.coveredBy && !(i.decision || {}).covered_by)
      .sort((a, b) => (Date.parse(a.decided_at) || 0) - (Date.parse(b.decided_at) || 0));
    if (!answered.length) return null;
    const acted = answered.filter((i) => i.state !== "left");
    return acted.length ? STATE_DIRECTION[acted[acted.length - 1].state] : "leave";
  }

  function applyAllScreen() {
    const g = groups[gi], rest = restOf(g);
    paintRail(); frame(null); say("");
    const direction = g.apply_all_allowed ? sampleDirection(g) : null;
    const fixable = direction === "redirect" || (direction === "accept" && !!g.proposed_op);
    const leaveable = direction === "leave";
    // A CHANGE REVIEW's one answer for the rest approves them or keeps the original - never "fix" or "leave"
    const cw = change ? changeGroupWords(rest.length) : null;
    const why = cw ? (!g.apply_all_allowed ? `<p class="rv-why">${esc(cw.paired)}</p>`
        : leaveable ? `<p class="rv-why">${esc(cw.kept)}</p>` : "")
      : !g.apply_all_allowed
      ? "<p class=\"rv-why\">these defects come in pairs, and the answer for one changes what its partner means, so each one needs its own answer - there is no fix-all for this group.</p>"
      : leaveable ? "<p class=\"rv-why\">you left every one in the sample as it is, so the one answer on offer for the rest is the same: leave them.</p>"
      : direction === "redirect" ? "<p class=\"rv-why\">the rest get what you asked for in the sample, each one tried on its own.</p>"
      : !g.proposed_op ? "<p class=\"rv-why\">nothing was proposed for this group, so there is nothing to apply to all of it.</p>" : "";
    const fixWord = cw ? esc(cw.approveRest) : `Fix all ${rest.length} the same way`;
    const leaveWord = cw ? esc(cw.keepRest) : "Leave the rest";
    panel.innerHTML = `<h2>${cw ? esc(cw.heading) : `${plural(rest.length, "more", "more")} like these`}</h2>
      <p>${cw ? (fixable || leaveable ? esc(cw.lead) : "")
        : `that was the sample. ${fixable || leaveable ? "if the rest are the same, one answer covers them." : ""}`}</p>${why}
      <div class="rv-controls">
        ${fixable ? `<button type="button" class="rv-fixall">${fixWord}</button>` : ""}
        ${leaveable ? `<button type="button" class="rv-leaverest">${leaveWord}</button>` : ""}
        <button type="button" class="rv-onebyone">Keep reviewing one by one</button>
        <button type="button" class="rv-largest">Show me the largest first</button>
      </div>`;
    const go = (items) => { queue = items; phase = "rest"; shownIdx = 0; shownTotal = items.length; advance(); };
    panel.querySelector(".rv-onebyone").onclick = () => go(rest);
    panel.querySelector(".rv-largest").onclick = () => go(rest.slice().sort((a, b) => sizeOf(b) - sizeOf(a)));
    const applyAll = () => guarded(async () => {
      const r = await postReviewDecision(jobId, { group_key: g.group_key, action: "apply_all" });
      if (!r.ok) return say(failure(r, "that was not applied"));
      const state = { leave: "left", redirect: "redirected", accept: "accepted" }[(r.data || {}).direction || direction];
      const at = new Date().toISOString();
      rest.forEach((i) => { i.state = state; i.decided_at = at; });
      queue = []; phase = "rest"; advance();
    });
    panel.querySelector(".rv-fixall")?.addEventListener("click", applyAll);
    panel.querySelector(".rv-leaverest")?.addEventListener("click", applyAll);
  }

  function failure(r, lead) {
    const d = (r.data || {}).detail;
    return `${lead}${d ? ": " + (typeof d === "string" ? d : "see the server's reply") : ""}. try again.`;
  }

  /* ---------- the way out ---------- */
  function close() { closed = true; view?.stop(); root.remove(); document.removeEventListener("keydown", onKey); }
  const onKey = (e) => {
    const t = e.target, typing = t && /^(TEXTAREA|INPUT)$/.test(t.tagName || "");
    if (e.key === "Escape" && !typing && !busy) { close(); opts.onClose?.(); } };
  document.addEventListener("keydown", onKey);
  $(".rv-back").onclick = () => { close(); opts.onClose?.(); };

  /* AFTER A 410 the one answer left is KEEP MY ORIGINAL: every approved change is answered "keep" and the review
     finishes - the run goes on with the original, nothing is repaired again. */
  function lostScreen(text) {
    phase = "done"; paintRail(); frame(null);
    panel.innerHTML = `<h2>The repaired part is no longer stored</h2><p class="rv-lost">${esc(text)}</p>
      <div class="rv-controls"><button type="button" class="rv-keep-lost">${esc(CHANGE_WORDS.keep)}</button></div>`;
    panel.querySelector(".rv-keep-lost").onclick = () => guarded(async () => {
      for (const it of everyItem.filter((i) => i.state === "accepted" || i.state === "open")) {
        const r = await postReviewDecision(jobId, { item_id: it.id, action: "leave" });
        if (!r.ok) return say(failure(r, "that answer was not saved"));
        it.state = "left"; it.decided_at = new Date().toISOString();
      }
      await finish();
    });
  }

  async function finish() {
    const left = unanswered(groups);
    const r = await postReviewRun(jobId).catch(() => ({ ok: false, status: 0, data: {} }));
    if (r.ok) {
      const said = change ? changeRunSaid(groups)
        : `running it. ${left ? plural(left, "defect", "defects") + " unanswered went through unreviewed."
        : "every defect was answered."} nothing was changed without you.`;
      close();
      return opts.onRun?.({ ok: true, unanswered: left, said });
    }
    if (r.status === 503) return say("the run could not be resumed just now. your answers are kept - try again in a moment.");
    /* THE REPAIR THEY APPROVED IS GONE (missing or expired): said plainly, and a fresh run offered -
       never started for them. The review stays open on one answer: keep the original. */
    if (r.status === 410) {
      const text = (r.data || {}).detail || "The repaired part you reviewed is no longer stored, so we can't apply it.";
      say(text); lostScreen(text);
      return opts.onLost?.({ said: text });
    }
    if (r.status === 409) return say(((r.data || {}).detail || "this run is not waiting for a review")
      + " - if it was delivered, run it again from the chat.");
    say("the run could not be started. try again.");
  }
  const runBtn = $(".rv-run");
  if (runBtn) runBtn.onclick = () => guarded(finish);

  paintRail();
  if (!groups.length) finishedScreen(); else enterGroup(0);
  return { close, root, groups };
}

/** A quiet way into the review beside a finished run's panel: asks whether this run has an
 *  offered review and, if so, draws one line that opens it. Draws nothing otherwise. */
/* A DEPLOYMENT WITH REVIEW SWITCHED OFF answers every review GET with the same 409; once it has
   said so, no finished run asks again. */
let reviewDisabled = false;
export async function offerReview(jobId, anchorEl, opts = {}) {
  if (!anchorEl || reviewDisabled || document.getElementById("rv-offer-" + jobId)) return null;
  let review;
  try { review = await getReview(jobId); } catch (e) {
    if (/not enabled/i.test((e && e.message) || "")) reviewDisabled = true;
    return null;
  }
  if (!review || review.status !== "offered" || !review.open) return null;
  const el = document.createElement("div");
  el.className = "rv-offer"; el.id = "rv-offer-" + jobId;
  el.innerHTML = `<span>${esc(plural(review.open, "defect", "defects"))} the repair was unsure about.</span>
    <button type="button" class="rv-offer-open">Look at them</button>`;
  el.querySelector("button").onclick = () => openReview(jobId, opts);
  anchorEl.appendChild(el);
  return el;
}

/** The parked run's page: the count and the promise, with the way into the review. */
export async function openParked(jobId, anchorEl, opts = {}) {
  if (!anchorEl) return null;
  document.getElementById("rv-parked-" + jobId)?.remove();
  let review;
  try { review = await getReview(jobId); } catch { return null; }
  if (!review || review.status !== "open") return null;
  const el = document.createElement("div");
  el.className = "rv-parked"; el.id = "rv-parked-" + jobId;
  el.innerHTML = `<p>${esc(parkedCopy(review))}</p><button type="button" class="rv-parked-open">`
    + `${isChangeReview(review) ? esc(CHANGE_WORDS.open) : "Review them"}</button>`;
  el.querySelector("button").onclick = () => openReview(jobId, opts);
  anchorEl.appendChild(el);
  return el;
}
