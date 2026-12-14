// Responsibility: The Changes box on a delivered mesh - the faces picked and the spots marked, what to do at each
// (one click, or the user's own words), Send and Cancel, the mesh held as "being changed" while the change runs, and,
// on the mesh a change delivered, each changed region ringed with what was done there and a way back to "before".
// Owns: the marks' and picked faces' drawing on the mesh, and the panel rows that name them.
// Boundaries: the scene (renderer, picking, camera) is viewer.js's, handed in as `ctx`; sending and cancelling are
// dispute.js's; which CAD face is under a click is the server's (endpoints.faceOnMesh).

import { esc } from "../core/format.js";
import { faceOnMesh, getJob, getSurface } from "../api/endpoints.js";
import * as chips from "../shell/chips.js";
import { bindDelivered, lightOn } from "./face_pick.js";
import { b64f32, b64u32 } from "./scene/vtk_load.js";
import { draftChanged, registerChangeBox, registerDraft, sendChange } from "./dispute.js";
import { themeRgb } from "./toolbar.js";

/* WHAT THE USER SEES. Two ways to point: "Pick faces" (hover lights the face under the pointer, a click picks it, a
 * second click drops it) and "Mark a spot" (a round mark). The panel is the SELECTION: one quiet row per picked face or
 * spot - its number, its name, its shape in muted type, and one choice of Finer · Coarser · Fix quality. ONE PLACE TO
 * TYPE (Areen, 14 Dec): there is no text box here and no Send - the chat box is the one input and its Send the one
 * send. With a choice made on any row the chat's Send reads "Apply N changes" and sends the choices and the words as
 * one change; with none it is a chat message that carries the picked faces. Either way the mesh is held as
 * "being changed" - the run's one progress box in the chat is the only progress. Cancel stops that run and leaves this
 * mesh as it was. The new mesh opens with each changed place ringed, a plain sentence of what was done there, a Show
 * that flies to it and Before / After.
 * ONE SELECTION, TWO USES (CHAT-llm13): a plain click on a face of the mesh picks it too, with no button pressed, and
 * every picked face is also a chip above the chat box, as at the plan step - so "what's the size here?" carries that
 * face, and a change asked in words there goes the chat's way. The chip's ✕ drops the face; dropping the face drops
 * its chip. A chat message takes the chips and leaves the faces picked here. */

/* the choice's short label on the row, and the words it says in the user's message */
export const ASKS = [["finer", "Finer"], ["coarser", "Coarser"], ["quality", "Fix quality"]];
const ASK_WORDS = { finer: "Finer here", coarser: "Coarser here", quality: "Fix the quality here" };
const ASK_SHORT = { finer: "finer", coarser: "coarser", quality: "fix quality" };
/* ONE ACCENT: every picked face and spot wears the theme's accent - their numbers tell them apart, not a rainbow */
const ACCENT_HEX = "#e22c2c";   /* the theme's mesh selection colour (tokens.css --mesh-selection) */
const accentRgb = () => themeRgb("--mesh-selection", [0xe2 / 255, 0x2c / 255, 0x2c / 255]);
const HOVER_RGB = [1, 1, 1];

export const FACE_HINT = "Click a face to pick it · Click it again to drop it · Esc to stop";
export const SPOT_HINT = "Click the mesh to mark a spot · Drag still rotates · Esc to stop";
export const NO_FACES = "Faces can't be picked on this part. Mark a spot instead.";
export const OFF_FACE = "That click wasn't on a face of the part. Try again.";
export const FACE_FAILED = "I couldn't read that face just now. Try again, or mark a spot.";
export const BUSY_LINE = "Applying your change. This mesh stays here until the new one is ready.";
export const EMPTY_LINE = "Click faces in the viewport to refine them.";

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

/** The spot's size beside the slider, as the row says it: across (twice the radius). */
export function spotAcross(fmtR, r) { return `${fmtR(r * 2)} across`; }

/** One sentence as a person writes it: capital first letter, full stop at the end ("Not done. the face" - 10 Dec). */
export function sentence(s) {
  const t = String(s || "").replace(/\s+/g, " ").trim().replace(/[;,]+$/, "");
  if (!t) return "";
  return cap(t) + (/[.!?]$/.test(t) ? "" : ".");
}

/** A changed place's row in words: the lead, what was measured, the reason only when the line does not already say
 *  it, what to try when it was not done, and what moved elsewhere - each once (VER-mark24, VER-mark23). */
export function rowWords(r) {
  const st = String((r && r.status) || "");
  const lead = st === "not_done" ? "Not done." : st === "partly" ? "Partly done." : "";
  const said = sentence(r && r.said);
  let why = st !== "done" ? sentence(r && r.why_not) : "";
  if (why && said.toLowerCase().includes(why.replace(/\.$/, "").toLowerCase())) why = "";
  const main = [lead, said, why, st !== "done" ? sentence(r && r.try) : ""].filter(Boolean).join(" ");
  return { main, elsewhere: sentence(r && r.elsewhere && r.elsewhere.said), moved: !!(r && r.elsewhere && r.elsewhere.moved) };
}

/* a size as a row shows it: two figures under 10 ("0.39", "1.7"), whole numbers above */
const sizeFig = (v) => {
  const n = Number(v);
  if (!Number.isFinite(n)) return "";
  return Math.abs(n) >= 10 ? String(Math.round(n)) : String(Number(n.toPrecision(2)));
};

/** A changed place's name as a table row says it: "the flat face, 5 × 4.25 mm" reads "Flat face 5 × 4.25 mm". */
export function placeName(label) {
  const s = String(label || "").replace(/\s+/g, " ").trim().replace(/^the\s+/i, "")
    .replace(/^(.*?\b(?:face|hole|wall|surface|fillet|edge|pipe)),\s*/i, "$1 ");
  return s ? cap(s) : "A face";
}

/** CLEAN SCREEN (14 Dec): A CHANGED PLACE IN ONE ROW - what was asked in a word, the size before -> after as measured
 *  ("0.15 → 0.39 mm"; "now 0.39 mm" when the size before is not known), the state when it is not plainly done
 *  ("Partly done", "Not done", "Not measured" when the server measured neither), and the full sentence (the reason,
 *  what to try) kept for the state's small expand.
 *  `r`: the server's mark result (mark_results[i]) or null; `ask`: the button's key, `note`: the user's own words. */
export function changeFacts(r, { ask = "", note = "" } = {}) {
  const st = String((r && r.status) || "");
  const asked = (r && r.asked) || {};
  const own = String(asked.words || note || "").trim();
  const word = ASK_SHORT[asked.kind] || ASK_SHORT[ask]
    || (own ? (own.length > 40 ? own.slice(0, 39).trimEnd() + "…" : own).replace(/^./, (c) => c.toLowerCase()) : "");
  const m = (r && Array.isArray(r.measured) ? r.measured : []).find((x) => x && (x.before != null || x.after != null));
  const w = r ? rowWords(r) : { main: "", elsewhere: "", moved: false };
  let value = "", unmeasured = false;
  if (m) {
    const u = m.unit ? ` ${m.unit}` : "";
    // the size before and after; with no size before, the size now (never a made-up "before")
    value = m.before != null && m.after != null ? `${sizeFig(m.before)} → ${sizeFig(m.after)}${u}`
      : m.after != null ? `now ${sizeFig(m.after)}${u}` : `was ${sizeFig(m.before)}${u}`;
  } else if (r && /not measured|could not be measured|is not known/i.test(String(r.said || ""))) unmeasured = true;
  const state = st === "not_done" ? { word: "Not done", cls: "d-no" } : st === "partly" ? { word: "Partly done", cls: "d-part" }
    : unmeasured ? { word: "Not measured", cls: "d-unk" } : null;
  // the sentence under the expand: the server's, without the lead the state already says
  const why = w.main.replace(/^(?:Not done|Partly done)\.\s*/, "");
  // a done row with no figures says its own sentence on the row - the measure in words ("now about 1.7 mm, down from 3.3")
  const line = !value && !state && why ? why : "";
  return { ask: word, value, state, why: state ? why : "", line, words: w.main, elsewhere: w.elsewhere, moved: w.moved };
}

/** The elsewhere line as table rows: "Elsewhere: no change measured - 300,468 -> 295,325 elements." reads
 *  [["Elsewhere", "no change measured"], ["Elements", "300,468 → 295,325"]]. */
export function elsewhereRows(said) {
  const t = String(said || "").trim().replace(/^Elsewhere:\s*/i, "").replace(/\.$/, "");
  const n = t.match(/^(.*?)(?:\s*[-,]\s*|\s+)([\d,]+)\s*->\s*([\d,]+)\s+elements$/);
  if (n && n[1]) return [["Elsewhere", n[1]], ["Elements", `${n[2]} → ${n[3]}`]];
  return [["Elsewhere", t.replace(/\s*->\s*/g, " → ")]];
}

/** VER-mark23: the counts of two meshes, said when the server measured nothing elsewhere - measured, never assumed.
 *  CHAT-N3 (job 7208969d, 12 Dec): "Elsewhere: the mesh got finer, 19,005 -> 27,232" from the totals alone, while an
 *  untouched face kept its size - most of the rise was the marked face. Totals say nothing of elsewhere: totals only. */
export function countsWords(before, after) {
  const b = Math.round(Number(before) || 0), a = Math.round(Number(after) || 0);
  if (!b || !a) return "";
  const n = (v) => v.toLocaleString("en-US");
  return `The mesh went from ${n(b)} to ${n(a)} elements.`;
}

/** Where a boundary is, in plain words, from its name - never the name itself. */
export function placeWords(patch) {
  const n = String(patch || "").toLowerCase();
  if (/inlet|intake|inflow/.test(n)) return "the inlet";
  if (/outlet|exhaust|outflow/.test(n)) return "the outlet";
  if (/symm/.test(n)) return "the symmetry plane";
  if (/far.?field|free.?stream|tunnel|domain|ground|floor|^sides?$|^top$|^bottom$/.test(n)) return "the outer boundary";
  return "the part";
}

/** A picked face's name in plain words: the server's "Face 12 · round Ø15 mm" reads "Round Ø15 mm face"; a bare id
 *  ("Face 12", "Region_3") reads "A face" - the row's number tells two apart. */
export function faceWords(label) {
  const s = String(label || "").replace(/\s+/g, " ").trim();
  const m = s.match(/^(?:face|region)[\s_#-]*\d+\s*[·:,-]\s*(.+)$/i);
  if (m) { const rest = m[1].trim(); return cap(/\b(face|hole|wall|surface|fillet|edge|pipe)\b/i.test(rest) ? rest : rest + " face"); }
  if (!s || /^(?:face|region)[\s_#-]*\d+$/i.test(s) || /_\d+$/.test(s)) return "A face";
  return cap(s);
}

/** A picked face's name and its shape, apart: the server's "Board:1 face 8 · round Ø2 mm" reads
 *  ["Board:1 · face 8", "round Ø2 mm"]; "Face 4 · flat 100 × 60 mm" reads ["Face 4", "flat 100 × 60 mm"]. */
export function nameAndShape(label) {
  const s = String(label || "").replace(/\s+/g, " ").trim();
  const i = s.indexOf(" · ");
  let name = i < 0 ? s : s.slice(0, i), shape = i < 0 ? "" : s.slice(i + 3);
  name = name.replace(/^(.+?)\s+(face|region)\s*(\d+)$/i, (_, body, w, n) => `${body} · ${w.toLowerCase()} ${n}`)
    .replace(/^(face|region)[\s_#-]*(\d+)$/i, (_, w, n) => `${cap(w.toLowerCase())} ${n}`);
  return [name || "A face", shape];
}
/** The chip's short words for a row: its number and its name, "face 8" as "f8" when a body names it. */
export function chipWords(n, it) {
  const [name] = it.kind === "face" ? nameAndShape(it.raw || it.label) : [it.label];
  return `${n} ${name.replace(/ · face (\d+)$/i, " · f$1")}`;
}
/** What the pending choices add up to, in one line: "2 faces: finer · 1 face: fix quality". */
export function pendingWords(items) {
  const by = {};
  items.forEach((it) => { if (it.ask) (by[it.ask] = by[it.ask] || []).push(it); });
  return ASKS.filter(([k]) => by[k]).map(([k]) => {
    const list = by[k], spots = list.filter((it) => it.kind === "spot").length, faces = list.length - spots;
    const what = faces && spots ? `${list.length} places` : spots ? `${spots} spot${spots > 1 ? "s" : ""}` : `${faces} face${faces > 1 ? "s" : ""}`;
    return `${what}: ${ASK_SHORT[k]}`;
  }).join(" · ");
}

/** What a row asks, in words: its own words win, else the button's. */
function askOf(it) { return it.note || (it.ask ? ASK_WORDS[it.ask] : ""); }

/** The user's own message for the chat: one line per mark, then the words for everything. */
export function saidOf(items, comment) {
  const lines = items.map((it, i) => {
    // a button's words mid-line read as words, not a title ("Flat face: Coarser here" - 10 Dec)
    const a = it.note || (it.ask ? ASK_WORDS[it.ask].toLowerCase() : "");
    return `${i + 1}. ${it.label}${a ? ": " + a : ""}`;
  });
  if (comment) lines.push(comment);
  return lines.join("\n");
}

/** The Selection section's markup (inside the result panel). `faces`: picking faces is offered. No text box and no
 *  Send: the chat box is the one place to type. */
export function changesHtml(job, { faces = true } = {}) {
  return `<div class="v-sec v-done" id="v-done-${job}" hidden></div>
    <div class="v-sec v-review" id="v-review-${job}">
      <div class="v-sel-h"><span class="v-sec-l">Selection</span>
        <div class="v-pick" role="group" aria-label="Point at the mesh">
          <button type="button" class="v-btn v-ghost" id="v-facebtn-${job}" aria-pressed="false"${faces ? "" : " hidden"}>Pick faces</button>
          <button type="button" class="v-btn v-ghost" id="v-selbtn-${job}" aria-pressed="false">Mark a spot</button>
        </div></div>
      <span class="v-brush" id="v-brushrow-${job}" title="How big a marked spot is: it follows your zoom" hidden>Spot size
        <input type="range" id="v-brush-${job}" min="2" max="30" value="8" aria-label="Spot size">
        <span id="v-brushlbl-${job}" class="num"></span></span>
      <p class="v-empty" id="v-empty-${job}">${EMPTY_LINE}</p>
      <div class="v-flags" id="v-flags-${job}" hidden></div>
      <p class="v-cnote" id="v-cnote-${job}" role="status" hidden></p>
    </div>`;
}

/**
 * Wire the Changes section to the view. `ctx`: {job, box, host, ren, rw, cam, overlay, entries, pickCell(e, cb),
 * cellCenter(en, cid), cellNormal(en, cid), ringPd(c, n, r), spherePd(x, y, z, r), worldR(), fmtR(r), units,
 * maxFlags, spanF, hint(text|null), onArm(), settle(), buildBefore(surf) -> actors, opts}.
 * Returns {mode, stop, addSpot, count, owns, escape}.
 */
export function bindChanges(ctx) {
  const { job, host, ren, rw, cam } = ctx;
  const $ = (id) => document.getElementById(id + job);
  const faceBtn = $("v-facebtn-"), spotBtn = $("v-selbtn-"), brushRow = $("v-brushrow-"), sizeEl = $("v-brush-"),
    sizeLbl = $("v-brushlbl-"), listEl = $("v-flags-"), emptyEl = $("v-empty-"), noteEl = $("v-cnote-");
  const toM = /^mm$/i.test(ctx.units || "") ? 1e-3 : 1;       // the mesh's own unit -> metres, for the server
  const items = [];
  let mode = null, busy = false, faces = !faceBtn.hidden && !ctx.noFaces, lastR = 0;
  if (ctx.noFaces) faceBtn.hidden = true;

  /* ---------- pointing: which mode ---------- */
  function setMode(m) {
    if (m === "face" && !faces) m = null;
    if (m && busy) return;
    if (m) ctx.onArm();
    mode = m;
    faceBtn.classList.toggle("armed", m === "face"); faceBtn.setAttribute("aria-pressed", String(m === "face"));
    spotBtn.classList.toggle("armed", m === "spot"); spotBtn.setAttribute("aria-pressed", String(m === "spot"));
    brushRow.hidden = m !== "spot";
    host.style.cursor = m ? "crosshair" : "";
    if (m !== "face") clearHover();
    ctx.hint(m === "face" ? FACE_HINT : m === "spot" ? SPOT_HINT : null);
  }
  faceBtn.onclick = () => setMode(mode === "face" ? null : "face");
  spotBtn.onclick = () => setMode(mode === "spot" ? null : "spot");
  // the spot's size is said as its row says it - across, not the radius ("13 mm" beside "about 26 mm across", 10 Dec)
  sizeEl.oninput = () => { sizeLbl.textContent = spotAcross(ctx.fmtR, ctx.worldR()); };

  function facesOff() {
    faces = false; faceBtn.hidden = true;
    if (mode === "face") setMode("spot");
    say(NO_FACES);
  }
  function say(text) { noteEl.textContent = text || ""; noteEl.hidden = !text; }

  /* ---------- a picked face or a marked spot: one item ---------- */
  function pin(it) {
    const el = document.createElement("div"); el.className = "v-pin";
    el.onclick = (ev) => { ev.stopPropagation(); listEl.querySelector(`[data-i="${items.indexOf(it)}"] .f-ask`)?.focus(); };
    host.appendChild(el);
    it.el = el;
    it.off = ctx.overlay.anchor(el, () => [it.x, it.y, it.z], { normal: () => it.nrm || null });
  }
  function full() {
    if (items.length < ctx.maxFlags) return false;
    say(`${ctx.maxFlags} marks is the most. Remove one to add another.`);
    return true;
  }
  function addSpot(en, cid) {
    if (busy || full()) return null;
    const r = ctx.worldR(), c = ctx.cellCenter(en, cid), nrm = ctx.cellNormal(en, cid);
    const col = ACCENT_HEX, rgb = accentRgb(), actors = [];
    [ctx.ringPd(c, nrm, r), ctx.spherePd(c[0], c[1], c[2], r * 0.09)].forEach((pd) => {
      const mp = vtk.Rendering.Core.vtkMapper.newInstance(); mp.setInputData(pd);
      const ac = vtk.Rendering.Core.vtkActor.newInstance(); ac.setMapper(mp); ac.setPickable(false);
      const pp = ac.getProperty(); pp.setColor(...rgb); pp.setAmbient(1); pp.setDiffuse(0); pp.setLighting(false);
      ren.addActor(ac); actors.push(ac);
    });
    const it = { kind: "spot", x: c[0], y: c[1], z: c[2], nrm, r, span: r * ctx.spanF, patch: en.patch, col, actors,
      label: `Spot on ${placeWords(en.patch)}`, ask: "", note: "" };
    pin(it); items.push(it);
    rw.render(); render();
    return it;
  }
  function addFace(f, hit, light) {
    if (busy || full()) return null;
    if (chips.items("chat").filter((i) => i.kind === "face").length >= ctx.maxFlags) return null;
    const col = ACCENT_HEX;
    // the face in the accent at 30% with a fine accent outline: the part shows through, the numbered pin stands out
    const actors = lightOn(ctx.entries.map((e) => e.pd), light.pts, light.tris, accentRgb(), { opacity: 0.3, outline: true });
    actors.forEach((a) => ren.addActor(a));
    const it = { kind: "face", x: hit.c[0], y: hit.c[1], z: hit.c[2], nrm: hit.nrm, r: light.r, span: light.r * ctx.spanF,
      patch: hit.patch, col, actors, faces: [{ id: f.id, label: String(f.label || "").slice(0, 120) }],
      light, label: faceWords(f.label), raw: String(f.label || ""), ask: "", note: "" };
    chipFor(it, f);
    pin(it); items.push(it);
    rw.render(); render();
    return it;
  }
  /* the same chip the plan step puts above the chat box: the next message carries the face */
  function chipFor(it, f) {
    const label = String(f.label || f.id).slice(0, 80);
    // STICKY: a chat message carries the picked faces and leaves them picked - the chip and the row are one
    // selection, so a chip goes only when its face does (or when a change on them starts)
    it.chip = chips.add("chat", { kind: "face", label: chipWords(items.length + 1, it), title: label, sticky: true,
      value: { id: f.id, label }, onRemove: () => { it.chip = null; if (items.includes(it)) { drop(it); rw.render(); render(); } } });
  }
  const chipLive = (it) => !!it.chip && chips.items("chat").some((i) => i.key === it.chip);
  /** A click on a face already picked: its chip again when a message took it (asked about it again), else dropped. */
  function again(it, f) {
    if (!chipLive(it)) { chipFor(it, f); return { picked: f.id }; }
    drop(it); rw.render(); render();
    return { dropped: f.id };
  }
  function drop(it) {
    if (it.chip) { const k = it.chip; it.chip = null; chips.clear("chat", { keys: [k] }); }
    it.actors.forEach((a) => ren.removeActor(a));
    if (it.off) it.off();
    if (it.el) it.el.remove();
    items.splice(items.indexOf(it), 1);
  }
  function clearAll() {
    [...items].forEach(drop);
    say("");
    rw.render(); render();
  }

  /* ---------- faces: the server names the face, the skin's own triangles light it ---------- */
  const faceCache = new Map();          // face id -> {f, light}
  const cellFace = new Map();           // "entry:cell" -> face id | null (asked already)
  let hover = null, hoverTimer = 0, asking = false;

  function lightOf(f) {
    const h = (f && f.highlight) || {};
    if (!h.points_b64 || !h.tris_b64) return null;
    const ptsM = b64f32(h.points_b64), pts = new Float32Array(ptsM.length);
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i < ptsM.length; i++) {
      const v = ptsM[i] / toM; pts[i] = v; const k = i % 3;
      if (v < lo[k]) lo[k] = v; if (v > hi[k]) hi[k] = v;
    }
    return { pts, tris: b64u32(h.tris_b64), r: Math.max(Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2, 1e-9) };
  }
  /** The face under a cell of the mesh: from memory, or asked of the server once. */
  async function faceUnder(en, cid) {
    const key = ctx.entries.indexOf(en) + ":" + cid;
    if (cellFace.has(key)) { const id = cellFace.get(key); return id ? faceCache.get(id) : null; }
    const c = ctx.cellCenter(en, cid), nrm = ctx.cellNormal(en, cid);
    const f = await faceOnMesh(job, c.map((v) => v * toM), nrm, en.patch || "");
    if (f && f.unavailable) { facesOff(); return null; }
    if (!f) { cellFace.set(key, null); return null; }
    let got = faceCache.get(f.id);
    if (!got) { got = { f, light: lightOf(f) }; faceCache.set(f.id, got); }
    cellFace.set(key, f.id);
    return got;
  }
  function picked(id) { return items.find((it) => it.kind === "face" && it.faces[0].id === id) || null; }
  function clearHover() {
    clearTimeout(hoverTimer);
    if (hover) { hover.actors.forEach((a) => ren.removeActor(a)); hover = null; rw.render(); }
  }
  function showHover(got) {
    if (hover && got && hover.id === got.f.id) return;
    clearHover();
    if (!got || !got.light || picked(got.f.id) || mode !== "face") return;
    const actors = lightOn(ctx.entries.map((e) => e.pd), got.light.pts, got.light.tris, HOVER_RGB, { opacity: 0.15 });
    actors.forEach((a) => ren.addActor(a));
    hover = { id: got.f.id, actors };
    rw.render();
  }
  host.addEventListener("pointermove", (e) => {
    if (mode !== "face" || e.buttons) return;
    clearTimeout(hoverTimer);
    hoverTimer = setTimeout(() => {
      if (asking || mode !== "face") return;
      ctx.pickCell(e, async (en, cid) => {
        asking = true;
        try { showHover(await faceUnder(en, cid)); } catch { /* a hover that could not be read shows nothing */ }
        finally { asking = false; }
      });
    }, 110);
  });
  host.addEventListener("pointerleave", () => { if (mode === "face") clearHover(); });

  async function pickFace(en, cid) {
    let got = null;
    try { got = await faceUnder(en, cid); } catch { say(FACE_FAILED); return null; }
    if (!faces) return null;
    if (!got) { say(OFF_FACE); return null; }
    say("");
    const had = picked(got.f.id);
    if (had) return again(had, got.f);
    if (!got.light) { say(FACE_FAILED); return null; }
    clearHover();
    if (!addFace(got.f, { c: ctx.cellCenter(en, cid), nrm: ctx.cellNormal(en, cid), patch: en.patch }, got.light)) return { full: true };
    return { picked: got.f.id };
  }

  /** A pick at a point on the mesh (metres, as the plan step's pickAt takes it): the face there picked, or dropped
   *  when it already was - for the browser tier's window._vdbg.facepick.pickAt on this screen. */
  async function pickAtPoint(hit) {
    if (!host.isConnected || busy || !faces || !hit || !hit.point) return null;
    let f = null;
    try { f = await faceOnMesh(job, hit.point, hit.normal || null, hit.patch || ""); } catch { say(FACE_FAILED); return null; }
    if (f && f.unavailable) { facesOff(); return null; }
    if (!f) { say(OFF_FACE); return null; }
    say("");
    const had = picked(f.id);
    if (had) return again(had, f);
    const light = lightOf(f);
    if (!light) { say(FACE_FAILED); return null; }
    const c = hit.point.map((v) => v / toM);
    if (!addFace(f, { c, nrm: hit.normal || null, patch: null }, light)) return { full: true };
    return { picked: f.id };
  }
  bindDelivered(pickAtPoint, () => host.isConnected);

  /* a click (not a drag) while pointing: capture phase, as vtk's interactor stops the bubble */
  let down = null;
  host.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; }, true);
  host.addEventListener("pointerup", (e) => {
    // with no mode, a plain click on a face picks it (the view's own clicks - measuring, the heatmap's numbers - first)
    const plain = !mode && faces && !busy && (!ctx.clickFree || ctx.clickFree());
    if ((!mode && !plain) || !down || e.button > 0) return;
    if (e.target && e.target.closest && e.target.closest(ctx.ignore)) return;
    if (Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return;
    if (mode === "spot") ctx.pickCell(e, addSpot);
    else ctx.pickCell(e, (en, cid) => { pickFace(en, cid); });
  }, true);

  /* ---------- the Selection rows ---------- */
  function render() {
    listEl.hidden = !items.length;
    emptyEl.hidden = !!items.length || busy;
    listEl.innerHTML = "";
    items.forEach((it, i) => {
      if (it.el) { it.el.textContent = String(i + 1); it.el.title = it.label; }
      if (it.chip) chips.update("chat", it.chip, { label: chipWords(i + 1, it) });
      const [name, shape] = it.kind === "face" ? nameAndShape(it.raw || it.label)
        : [it.label, `about ${ctx.fmtR(it.r * 2)} across`];
      const d = document.createElement("div"); d.className = "v-flag"; d.dataset.i = String(i);
      d.innerHTML = `<span class="v-num num">${i + 1}</span>`
        + `<div class="f-body"><div class="f-title"><span class="f-name">${esc(name)}</span>`
        + (shape ? `<span class="f-shape num">${esc(shape)}</span>` : "") + `</div>`
        + `<div class="f-seg" role="group" aria-label="What to do at ${i + 1}">${ASKS.map(([k, t]) =>
          `<button type="button" class="f-ask${it.ask === k ? " on" : ""}" data-ask="${k}" aria-pressed="${it.ask === k}">${t}</button>`).join("")}</div>`
        + `</div><button type="button" class="fx fx-del" title="Remove" aria-label="Remove ${i + 1}">×</button>`;
      d.querySelectorAll(".f-ask").forEach((b) => {
        b.onclick = () => {
          if (busy) return;
          it.ask = it.ask === b.dataset.ask ? "" : b.dataset.ask;
          d.querySelectorAll(".f-ask").forEach((x) => {
            const on = x.dataset.ask === it.ask; x.classList.toggle("on", on); x.setAttribute("aria-pressed", String(on));
          });
          sync();
        };
        b.disabled = busy;
      });
      d.querySelector(".fx-del").onclick = () => { if (busy) return; drop(it); rw.render(); render(); };
      d.querySelector(".fx-del").disabled = busy;
      listEl.appendChild(d);
    });
    sync();
  }

  /* the chat box reads the selection's pending choices from here (its Send label, its one-line summary) */
  function sync() { draftChanged(); }
  const pendingOf = () => (busy || !host.isConnected ? [] : items.filter((it) => it.ask));

  /* ---------- send, the wait, and cancel ---------- */
  let pill = null;
  function setBusy(on) {
    busy = !!on;
    if (busy) setMode(null);
    ctx.box.classList.toggle("v-changing", busy);
    faceBtn.disabled = busy; spotBtn.disabled = busy;
    listEl.querySelectorAll("button,input").forEach((x) => { x.disabled = busy; });
    // A CHANGE ON THE SELECTION STARTED: the chips under the chat box are spent with it (the rows stay, held, as
    // what is being changed); a change that ends without a new mesh gives them back
    if (busy) {
      const spent = items.map((it) => it.chip).filter(Boolean);
      items.forEach((it) => { it.chip = null; });
      if (spent.length) chips.clear("chat", { keys: spent });
    } else items.forEach((it) => { if (it.kind === "face" && !it.chip && host.isConnected) chipFor(it, it.faces[0]); });
    emptyEl.hidden = !!items.length || busy;
    // the numbers at the top are the mesh on screen, not the change: they must not read as the change having passed
    const head = ctx.box.querySelector(".rp-head");
    if (head) {
      head.classList.toggle("rp-current", busy);
      let cur = head.querySelector(".rp-current-h");
      if (busy && !cur) { cur = document.createElement("p"); cur.className = "rp-current-h"; cur.textContent = "Current mesh"; head.prepend(cur); }
      else if (!busy && cur) cur.remove();
    }
    if (busy && !pill) {
      pill = document.createElement("div"); pill.className = "v-changing-pill"; pill.setAttribute("role", "status");
      pill.textContent = BUSY_LINE; host.appendChild(pill);
    } else if (!busy && pill) { pill.remove(); pill = null; }
    sync();
  }
  /** THE ONE SEND (the chat box's): the words and every picked place - with its choice - as one change. */
  function sendDraft(text) {
    if (busy || !items.length) return false;
    const comment = String(text || "").trim();
    const flags = items.map((it) => ({ x: it.x, y: it.y, z: it.z, span: it.span, patch: it.patch,
      ...(it.nrm ? { normal: Array.from(it.nrm) } : {}), ...(it.ask ? { ask: it.ask } : {}), ...(it.note ? { note: it.note } : {}),
      ...(it.kind === "face" ? { faces: it.faces } : {}) }));
    const marks = marksOf(items);
    say("");
    sendChange(job, flags, comment, { said: saidOf(items, comment), marks, busy: (on) => setBusy(on) });
    return true;
  }
  registerDraft(job, { pending: () => pendingOf().length, words: () => pendingWords(pendingOf()), send: sendDraft,
    count: () => (busy || !host.isConnected ? 0 : items.length),
    spots: () => (busy || !host.isConnected ? 0 : items.filter((it) => it.kind === "spot").length), live: () => host.isConnected });

  /* A CHANGE ASKED IN THE CHAT (CHAT-llm13) on faces picked here: held as Send holds it - its marks are the picked faces
     it went on, in the order sent (the server's mark order), so the new mesh rings them as it rings a sent change */
  const marksOf = (list) => list.map((it, i) => ({ n: i + 1, kind: it.kind, x: it.x, y: it.y, z: it.z, r: it.r,
    nrm: it.nrm ? Array.from(it.nrm) : null, label: it.label, ask: it.ask, note: it.note, col: it.col, light: it.light || null }));
  const takeFromChat = (ids) => {
    if (!host.isConnected) return null;
    const sent = (ids || []).map((id) => picked(String(id))).filter(Boolean);
    return { busy: (on) => setBusy(on), marks: marksOf(sent) };
  };
  registerChangeBox(job, takeFromChat);

  /** Escape: a pointing mode stops first; then, from inside the box, the change being written is dropped. */
  function escape(e) {
    if (mode) { setMode(null); return true; }
    const inBox = e && e.target && e.target.closest && e.target.closest("#v-review-" + job);
    if (inBox && !busy && items.length) { clearAll(); return true; }
    return false;
  }

  /* the size readout follows the zoom */
  ctx.overlay.each(() => {
    const r = ctx.worldR();
    if (!lastR || Math.abs(r - lastR) > lastR * 0.02) { lastR = r; sizeLbl.textContent = spotAcross(ctx.fmtR, r); }
  });

  /* ---------- the mesh a change delivered: what changed, where ---------- */
  showDone(ctx, { flyTo });

  function flyTo(c, r) {
    const f = cam.getFocalPoint(), p = cam.getPosition();
    const v = [p[0] - f[0], p[1] - f[1], p[2] - f[2]], L = Math.hypot(...v) || 1;
    const half = Math.max(r, 1e-9) * 2.5, d = half / Math.tan(cam.getViewAngle() * Math.PI / 360);
    const to = [c[0] + v[0] / L * d, c[1] + v[1] / L * d, c[2] + v[2] / L * d];
    const from = { f: f.slice(), p: p.slice(), s: cam.getParallelScale() };
    const t0 = performance.now(), T = 450;
    const step = (now) => {
      const k = Math.min(1, (now - t0) / T), e = k * k * (3 - 2 * k);
      const mix = (a, b) => a.map((x, i) => x + (b[i] - x) * e);
      cam.setFocalPoint(...mix(from.f, c)); cam.setPosition(...mix(from.p, to));
      if (cam.getParallelProjection()) cam.setParallelScale(from.s + (half - from.s) * e);
      ctx.settle();
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  window._vdbg = window._vdbg || {};
  window._vdbg[job + ":changes"] = {
    mode: () => mode, items: () => items.map((it) => ({ kind: it.kind, label: it.label, ask: it.ask, note: it.note })),
    spotAt: (entry, cid) => addSpot(ctx.entries[entry], cid),
    faceAt: (entry, cid) => pickFace(ctx.entries[entry], cid),
    hoverAt: async (entry, cid) => { setMode("face"); showHover(await faceUnder(ctx.entries[entry], cid)); return hover ? hover.id : null; },
    faces: () => faces, busy: () => busy,
  };

  return {
    mode: () => mode, stop: () => setMode(null), addSpot, count: () => items.length,
    picksFaces: () => faces && !busy && (!ctx.clickFree || ctx.clickFree()),
    owns: (a) => items.some((it) => it.actors.includes(a)) || !!(hover && hover.actors.includes(a)), escape,
  };
}

/* THE CHANGED PLACES on the mesh a change delivered: each one ringed (a face lit quietly) with its number, and a row
 * saying in plain words what was done there - the server's own sentence (mark_results) when it sent one, else what was
 * asked. A place that could not be changed says so, in the same row. Show flies there; Before / After swaps the old
 * mesh in, on the same camera, when it can still be read. */
/** RESULT-8: the most drawn faces a view holds for Before | After - past it the earlier mesh would be a second copy
 *  of a huge surface in the page, and the control is not offered. */
export const SPLIT_MAX_FACES = 3_000_000;

function showDone(ctx, { flyTo }) {
  const { job, ren, rw, opts } = ctx;
  const marks = (opts && opts.changes) || [];
  const results = (opts && Array.isArray(opts.markResults)) ? opts.markResults : [];
  const sec = document.getElementById("v-done-" + job);
  if (!sec || (!marks.length && !results.length)) return;
  const toMesh = /^mm$/i.test(ctx.units || "") ? 1e3 : 1;
  const rows = [];
  const n = Math.max(marks.length, results.length);
  for (let i = 0; i < n; i++) {
    const m = marks[i] || null, r = results.find((x) => Number(x.ordinal) === i + 1) || results[i] || null;
    const where = (r && r.where) || {};
    const c = m ? [m.x, m.y, m.z] : Array.isArray(where.center_m) ? where.center_m.map((v) => v * toMesh) : null;
    const rad = m ? m.r : Number(where.radius_m) * toMesh || 0;
    // a change sent in words alone is about the whole mesh: never "The place you marked" with no mark (c1, 10 Dec)
    const label = m ? m.label : where.whole ? "The whole mesh"
      : (where.faces && where.faces.length ? faceWords(where.faces[0].label || where.faces[0]) : "The place you marked");
    const asked = m ? (m.note || ASK_WORDS[m.ask] || "") : ((r && r.asked && (r.asked.words || ASK_WORDS[r.asked.kind])) || "");
    const facts = changeFacts(r, { ask: m ? m.ask : "", note: m ? m.note : "" });
    rows.push({ n: i + 1, c, rad, nrm: m && m.nrm, light: m && m.light, col: ACCENT_HEX, label, asked, r, facts });
  }
  const actors = [], pins = [];
  rows.forEach((row) => {
    if (!row.c) return;
    const rgb = accentRgb();
    // a quiet tint: the new cells on the face must still read through it
    if (row.light) lightOn(ctx.entries.map((e) => e.pd), row.light.pts, row.light.tris, rgb, { opacity: 0.3, outline: true })
      .forEach((a) => { ren.addActor(a); actors.push(a); });
    // NO RINGS (14 Dec, Areen: "what are these ugly circles"): a place with no lit face - a spot, or a face on a reloaded
    // page - is marked by its number alone; Show still flies there
    const el = document.createElement("div"); el.className = "v-pin v-pin-done";
    el.textContent = String(row.n); el.title = row.label; ctx.host.appendChild(el);
    pins.push(ctx.overlay.anchor(el, () => row.c, { normal: () => row.nrm || null }));
  });
  rw.render();
  // WHAT MOVED ELSEWHERE is one line under the rows when every row says the same (it is the whole mesh's), else each
  // row keeps its own under its expand
  const elses = [...new Set(rows.map((row) => row.facts.elsewhere).filter(Boolean))];
  const common = elses.length === 1 && rows.every((row) => !row.r || row.facts.elsewhere === elses[0]) ? elses[0] : "";
  const commonMoved = !!common && rows.some((row) => row.facts.moved);
  /* one row: the number, the place and what was asked, the size before -> after (or the state), Show; the reason and
     what to try under the state's own small expand */
  const rowHtml = (row) => {
    const f = row.facts;
    const own = !common && f.elsewhere ? f.elsewhere : "";
    const why = [f.why, own].filter(Boolean).join(" ");
    const l2 = row.r ? `${f.value ? `<span class="d-val num">${esc(f.value)}</span>` : ""}`
        + (f.line ? `<span class="d-line">${esc(f.line)}</span>` : "")
        + (f.state ? `<button type="button" class="d-st ${f.state.cls}" aria-expanded="false" title="Why">${esc(f.state.word)}</button>` : "")
      : `<span class="d-line">${row.asked ? "Asked: " + esc(sentence(row.asked).replace(/\.$/, "")) : "Changed as you asked"}</span>`;
    return `<div class="d-row" data-n="${row.n}"><span class="v-num num">${row.n}</span>
        <div class="d-body"><div class="d-l1"><span class="d-name">${esc(placeName(row.label))}</span>`
      + (row.r && f.ask ? `<span class="d-ask"> · ${esc(f.ask)}</span>` : "") + `</div>`
      + (l2 ? `<div class="d-l2">${l2}</div>` : "")
      + (why || (!f.state && own) ? `<p class="d-said d-why"${f.state ? " hidden" : ""}>${esc(why || own)}</p>` : "")
      + `</div>${row.c ? `<button type="button" class="v-btn v-quiet d-show" data-n="${row.n}">Show</button>` : ""}</div>`;
  };
  const elseRow = (k, v, moved) => `<div class="d-else"><span>${esc(k)}</span><span class="num${moved ? " d-part" : ""}">${esc(v)}</span></div>`;
  // RESULT-8: one control - the earlier mesh left of a line across the canvas, the new one right of it; not offered on
  // a mesh too big to hold twice in the page
  const drawn = ctx.entries.reduce((a, e) => a + (e.nCells || 0), 0);
  // the run this one changed: the page that sent the change knows it (replaces), a reloaded page reads it off the job
  const earlier = opts.replaces || opts.earlier || null;
  const canSplit = !!earlier && drawn <= SPLIT_MAX_FACES;
  sec.innerHTML = `<div class="v-sec-h d-head"><span>Your change</span>${canSplit
      ? `<button type="button" class="d-ba" aria-pressed="false" title="The earlier mesh and the new one side by side - drag the line to compare">Before | After</button>` : ""}</div>`
    + rows.map(rowHtml).join("")
    + (common ? `<div class="d-elses">${elsewhereRows(common).map(([k, v], i) => elseRow(k, v, commonMoved && !i)).join("")}</div>` : "");
  sec.hidden = false;
  // a state opens its reason in place
  sec.querySelectorAll(".d-st").forEach((b) => {
    b.onclick = () => {
      const p = b.closest(".d-body").querySelector(".d-why");
      if (!p) return;
      const on = b.getAttribute("aria-expanded") !== "true";
      b.setAttribute("aria-expanded", String(on)); p.hidden = !on;
    };
  });
  // VER-mark23: no measure from the server -> the two meshes' element counts, measured (the job records), when known
  if (opts.replaces && !rows.some((row) => row.r && row.r.elsewhere)) {
    const cells = (d) => d && d.final_result && d.final_result.mesh_size && d.final_result.mesh_size.cells;
    Promise.all([getJob(opts.replaces, { throwOnError: false }), getJob(job, { throwOnError: false })])
      .then(([a, b]) => {
        const x = Math.round(Number(cells(a)) || 0), y = Math.round(Number(cells(b)) || 0);
        if (!x || !y || sec.querySelector(".d-else")) return;
        const n0 = (v) => v.toLocaleString("en-US");
        sec.insertAdjacentHTML("beforeend", elseRow("Elements", `${n0(x)} → ${n0(y)}`, false));
      }).catch(() => {});
  }
  sec.querySelectorAll(".d-show").forEach((b) => {
    b.onclick = () => { const row = rows[Number(b.dataset.n) - 1]; flyTo(row.c, Math.max(row.rad, 1e-6)); };
  });
  /* BEFORE | AFTER (RESULT-8): the earlier mesh's surface (the server's, unchanged; read once, on the first press - the
     same read the old toggle made) drawn in this view on the same camera, cut by a plane through the eye and a line
     across the canvas: left of the line the earlier mesh, right of it the new one. The places marked stay drawn over
     both. The line drags; Esc or the control again closes it. */
  let before = null, loading = false, split = null;
  const ba = sec.querySelector(".d-ba");
  const planeAt = (fx) => {
    // three points on the screen's vertical line at fx (normalized 0..1), at two depths: the plane holds the eye's rays
    const asp = (ctx.host.clientWidth || 1) / (ctx.host.clientHeight || 1);
    const at = (x, y, z) => Array.from(ren.normalizedDisplayToWorld(x, y, z, asp)).slice(0, 3);
    const p1 = at(fx, 0.25, 0.2), p2 = at(fx, 0.75, 0.2), p3 = at(fx, 0.25, 0.8), q = at(Math.min(1, fx + 0.1), 0.5, 0.5);
    const a = [0, 1, 2].map((k) => p2[k] - p1[k]), b = [0, 1, 2].map((k) => p3[k] - p1[k]);
    let nrm = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const l = Math.hypot(...nrm) || 1; nrm = nrm.map((v) => v / l);
    if ([0, 1, 2].reduce((t, k) => t + nrm[k] * (q[k] - p1[k]), 0) < 0) nrm = nrm.map((v) => -v);   // towards the right
    return { origin: p1, normal: nrm };
  };
  const place = () => {
    if (!split) return;
    const { origin, normal } = planeAt(split.fx);
    // (a camera change asks again: the planes move only when the line or the view did - never a render loop)
    const key = origin.concat(normal).map((v) => v.toPrecision(9)).join(",");
    if (key === split.key) return;
    split.key = key;
    split.right.setOrigin(...origin); split.right.setNormal(...normal);
    split.left.setOrigin(...origin); split.left.setNormal(...normal.map((v) => -v));
    split.line.style.left = `${(split.fx * 100).toFixed(3)}%`;
    rw.render();
  };
  const close = () => {
    if (!split) return;
    const s0 = split; split = null;
    ctx.entries.forEach((e) => e.actor.getMapper().removeClippingPlane(s0.right));
    (before || []).forEach((a) => { a.getMapper().removeClippingPlane(s0.left); a.setVisibility(false); });
    s0.off.forEach((f) => f());
    s0.line.remove();
    ctx.box.classList.remove("v-split-on");
    ba.setAttribute("aria-pressed", "false");
    rw.render();
  };
  const open = async () => {
    if (!before) {
      if (loading) return;
      loading = true; ba.textContent = "Loading…";
      try { before = ctx.buildBefore(await getSurface(earlier)); before.forEach((a) => { a.setVisibility(false); a.setPickable(false); ren.addActor(a); }); }
      catch {
        // the earlier mesh is not kept (or too big to show): the control goes, and the section says so once
        ba.remove();
        const p = document.createElement("p"); p.className = "d-said d-nobefore"; p.textContent = "The earlier mesh can't be shown next to this one.";
        sec.querySelector(".d-head").after(p);
        loading = false; return;
      }
      loading = false; ba.textContent = "Before | After";
    }
    const vtkPlane = vtk.Common.DataModel.vtkPlane;
    split = { fx: 0.5, right: vtkPlane.newInstance(), left: vtkPlane.newInstance(), off: [] };
    ctx.entries.forEach((e) => e.actor.getMapper().addClippingPlane(split.right));
    before.forEach((a) => { a.getMapper().addClippingPlane(split.left); a.setVisibility(true); });
    const line = document.createElement("div");
    line.className = "v-split";
    line.innerHTML = `<span class="v-split-t v-split-b">Before</span><span class="v-split-t v-split-a">After</span>`
      + `<span class="v-split-h" role="slider" tabindex="0" aria-label="Before and after divider" aria-valuemin="0" aria-valuemax="100" aria-valuenow="50">`
      + `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M6 4 2 8l4 4M10 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg></span>`;
    ctx.host.appendChild(line); split.line = line;
    const handle = line.querySelector(".v-split-h");
    const to = (fx) => { split.fx = Math.max(0.02, Math.min(0.98, fx)); handle.setAttribute("aria-valuenow", String(Math.round(split.fx * 100))); place(); };
    const drag = (e) => { const r = ctx.host.getBoundingClientRect(); to((e.clientX - r.left) / (r.width || 1)); };
    // THE DRAG IS THE LINE'S, NEVER THE CAMERA'S (14 Dec: "it drags the whole thing"): the whole strip round the line
    // takes the press, caught on the viewer's box before the canvas's own handlers can see it, and the moves and the
    // release are kept from them until the button is up - so the part never turns while the line moves
    const down = (e) => {
      if (!split || !e.target || !e.target.closest || !e.target.closest(".v-split")) return;
      e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
      const id = e.pointerId;
      ctx.box.classList.add("v-split-drag");
      drag(e);
      const mv = (ev) => { if (ev.pointerId !== id) return; ev.stopPropagation(); ev.preventDefault(); drag(ev); };
      const up = (ev) => {
        if (ev.pointerId !== id) return;
        ev.stopPropagation();
        window.removeEventListener("pointermove", mv, true); window.removeEventListener("pointerup", up, true);
        window.removeEventListener("pointercancel", up, true);
        ctx.box.classList.remove("v-split-drag");
      };
      window.addEventListener("pointermove", mv, true); window.addEventListener("pointerup", up, true);
      window.addEventListener("pointercancel", up, true);
    };
    ctx.box.addEventListener("pointerdown", down, true);
    split.off.push(() => ctx.box.removeEventListener("pointerdown", down, true));
    handle.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); to(split.fx + (e.key === "ArrowLeft" ? -0.02 : 0.02)); }
    });
    const esc = (e) => { if (e.key === "Escape" && split) { e.stopPropagation(); e.preventDefault(); close(); } };
    document.addEventListener("keydown", esc, true);
    let raf = 0;
    const sub = ctx.cam.onModified(() => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; place(); }); });
    const ro = new ResizeObserver(() => place()); ro.observe(ctx.host);
    split.off.push(() => document.removeEventListener("keydown", esc, true), () => sub.unsubscribe(), () => ro.disconnect());
    ctx.box.classList.add("v-split-on");
    ba.setAttribute("aria-pressed", "true");
    place();
  };
  if (ba) ba.onclick = () => (split ? close() : open());
  window._vdbg = window._vdbg || {};
  window._vdbg[job + ":done"] = { rows: () => rows.map((r) => ({ n: r.n, label: r.label, said: r.facts.words || "",
      shown: sec.querySelector(`.d-row[data-n="${r.n}"]`)?.textContent.replace(/\s+/g, " ").trim() || "" })),
    rings: () => actors.length, pins: () => pins.length,
    // RESULT-8: the split - where the line is (0..1 across the canvas) and its two planes' normals, the earlier mesh's
    // actors shown; to(fx) moves the line as a drag does
    split: () => split ? { fx: split.fx, right: split.right.getNormal().slice(), left: split.left.getNormal().slice(),
      before: (before || []).filter((a) => a.getVisibility()).length, after: ctx.entries.filter((e) => e.actor.getVisibility()).length } : null,
    to: (fx) => { if (split) { split.fx = fx; place(); } } };
}
