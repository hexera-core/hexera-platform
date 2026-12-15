// Responsibility: Picking faces on a delivered mesh for the chat: a plain click on a face lights it and puts it in the
//   chat box as a chip ("Face 8 on Board:1"); a second click, or the chip's ✕, drops it. The chat's Send carries it:
//   the chip leaves the box with the message, and the face keeps a quiet mark on this mesh until the next one comes.
// Boundaries: the scene (renderer, picking, camera) is viewer.js's, handed in as `ctx`; which CAD face is under a click
//   is the server's (endpoints.faceOnMesh); the chip row is shell/chips.js. Nothing here draws in the result panel.

import { faceOnMesh } from "../api/endpoints.js";
import * as chips from "../shell/chips.js";
import { KEPT_TOKEN, bindDelivered, lightOn } from "./face_pick.js";
import { b64f32, b64u32 } from "./scene/vtk_load.js";
import { themeRgb } from "./toolbar.js";

/* THE MAIN CHAT IS THE ONLY PLACE TO ASK (addendum 2, Areen 14 Dec): "the same sort of interface as Claude". A pick is
 * a chip in the chat box in plain words - nothing appears on the right, there is no per-face ask and no per-face
 * result row. The words sent with the chips say what to do; the AI mesh engineer reads them with the picked faces
 * (their ids and a picture with them highlighted) and answers in the chat. */

const accentRgb = () => themeRgb("--mesh-selection", [0xe2 / 255, 0x2c / 255, 0x2c / 255]);
/* a face already sent: the quiet mark (--pick-kept), as at the plan step (face_pick.js KEPT_TOKEN) */
const keptRgb = () => themeRgb(KEPT_TOKEN[0], KEPT_TOKEN[1]);
export const OFF_FACE = "That click wasn't on a face of the part. Try again.";
export const FACE_FAILED = "I couldn't read that face just now. Try again.";

const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

/** A picked face in plain words, from the server's label: "Board:1 face 8 · round Ø2 mm" reads "Face 8 on Board:1",
 *  "Face 4 · flat 100 × 60 mm" reads "Face 4", a bare id ("Region_3") reads "A face". */
export function pickWords(label) {
  const s = String(label || "").replace(/\s+/g, " ").trim();
  const name = (s.split(" · ")[0] || "").trim();
  const onPart = name.match(/^(.+?)\s+face\s*(\d+)$/i);
  if (onPart) return `Face ${onPart[2]} on ${onPart[1]}`;
  const bare = name.match(/^(?:face|region)[\s_#-]*(\d+)$/i);
  if (bare) return /^face/i.test(name) ? `Face ${bare[1]}` : "A face";
  return cap(name) || "A face";
}

/**
 * Wire face picking on one delivered mesh. `ctx`: {job, host, ren, rw, entries, pickCell(e, cb), cellCenter(en, cid),
 * cellNormal(en, cid), units, maxFlags, ignore, noFaces, clickFree(), hint(text|null)}.
 * Returns {count, picksFaces, owns, escape}.
 */
export function bindMeshPick(ctx) {
  const { job, host, ren, rw } = ctx;
  const toM = /^mm$/i.test(ctx.units || "") ? 1e-3 : 1;       // the mesh's own unit -> metres, for the server
  const items = [];
  const sent = new Map();          // face id -> its actors: a face already sent, marked quietly on this mesh
  let faces = !ctx.noFaces;
  const say = (text) => { if (ctx.hint) ctx.hint(text || null); };

  function lightOf(f) {
    const h = (f && f.highlight) || {};
    if (!h.points_b64 || !h.tris_b64) return null;
    const ptsM = b64f32(h.points_b64), pts = new Float32Array(ptsM.length);
    for (let i = 0; i < ptsM.length; i++) pts[i] = ptsM[i] / toM;
    return { pts, tris: b64u32(h.tris_b64) };
  }

  function add(f, light) {
    if (items.length >= ctx.maxFlags) { say(`${ctx.maxFlags} picked faces is the most. Remove one to add another.`); return null; }
    // the face in the accent at 30% with a fine accent outline: the part shows through
    const actors = lightOn(ctx.entries.map((e) => e.pd), light.pts, light.tris, accentRgb(), { opacity: 0.3, outline: true });
    actors.forEach((a) => ren.addActor(a));
    const it = { id: String(f.id), actors, chip: null };
    // a face sent before and picked again: lit, its mark hidden under the light until it goes again or is dropped
    (sent.get(it.id) || []).forEach((a) => a.setVisibility(false));
    const label = String(f.label || f.id).slice(0, 120);
    // like Claude's chat: the chip goes with the message (the user's bubble shows it); its ✕ drops the face
    it.chip = chips.add("chat", { kind: "face", label: pickWords(label), title: label,
      value: { id: f.id, label }, onRemove: () => { it.chip = null; drop(it); } });
    items.push(it);
    rw.render();
    return it;
  }
  function drop(it) {
    const i = items.indexOf(it);
    if (i < 0) return;
    items.splice(i, 1);
    if (it.chip) { const k = it.chip; it.chip = null; chips.clear("chat", { keys: [k] }); }
    it.actors.forEach((a) => ren.removeActor(a));
    (sent.get(it.id) || []).forEach((a) => a.setVisibility(true));
    rw.render();
  }
  /* SENT: the chip left the box with a message (a send takes it off the row without a word to it). The face keeps its
   * light in the quiet colour - the same triangles - until the next mesh comes (this viewer goes with this mesh). A
   * face sent again keeps one mark. */
  function keep(it) {
    const i = items.indexOf(it);
    if (i < 0) return;
    items.splice(i, 1);
    it.chip = null;
    (sent.get(it.id) || []).forEach((a) => ren.removeActor(a));
    const c = keptRgb();
    it.actors.forEach((a) => a.getProperty().setColor(c[0], c[1], c[2]));
    sent.set(it.id, it.actors);
    rw.render();
  }
  const unlisten = chips.listen((box, now) => {
    if (!host.isConnected) { unlisten(); return; }
    if (box !== "chat") return;
    for (const it of [...items]) if (it.chip && !now.some((c) => c.key === it.chip)) keep(it);
  });
  const pickedOf = (id) => items.find((it) => it.id === String(id)) || null;

  /** A face under a click: picked, or dropped when it already was. */
  async function toggle(f) {
    if (!f) { say(OFF_FACE); return null; }
    if (f.unavailable) { faces = false; return null; }
    const had = pickedOf(f.id);
    if (had) { drop(had); return { dropped: f.id }; }
    const light = lightOf(f);
    if (!light) { say(FACE_FAILED); return null; }
    say(null);
    return add(f, light) ? { picked: f.id } : { full: true };
  }
  async function pickCellFace(en, cid) {
    const c = ctx.cellCenter(en, cid), nrm = ctx.cellNormal(en, cid);
    let f = null;
    try { f = await faceOnMesh(job, c.map((v) => v * toM), nrm, en.patch || ""); } catch { say(FACE_FAILED); return null; }
    return toggle(f);
  }
  /** A pick at a point on the mesh (metres), for the browser tier's window._vdbg.facepick.pickAt on this screen. */
  async function pickAtPoint(hit) {
    if (!host.isConnected || !faces || !hit || !hit.point) return null;
    let f = null;
    try { f = await faceOnMesh(job, hit.point, hit.normal || null, hit.patch || ""); } catch { say(FACE_FAILED); return null; }
    return toggle(f);
  }
  bindDelivered(pickAtPoint, () => host.isConnected);

  /* a click (not a drag): capture phase, as vtk's interactor stops the bubble; the view's own clicks go first */
  let down = null;
  host.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; }, true);
  host.addEventListener("pointerup", (e) => {
    if (!faces || !down || e.button > 0 || (ctx.clickFree && !ctx.clickFree())) return;
    if (e.target && e.target.closest && e.target.closest(ctx.ignore)) return;
    if (Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return;
    ctx.pickCell(e, (en, cid) => { pickCellFace(en, cid); });
  }, true);

  window._vdbg = window._vdbg || {};
  window._vdbg[job + ":pick"] = {
    faceAt: (entry, cid) => pickCellFace(ctx.entries[entry], cid),
    picked: () => items.map((it) => it.id), marked: () => [...sent.keys()], faces: () => faces,
  };

  return {
    count: () => items.length,
    picksFaces: () => faces && (!ctx.clickFree || ctx.clickFree()),
    owns: (a) => items.some((it) => it.actors.includes(a)) || [...sent.values()].some((as) => as.includes(a)),
    /** Escape drops nothing: the chips are the user's to remove. */
    escape: () => false,
  };
}
