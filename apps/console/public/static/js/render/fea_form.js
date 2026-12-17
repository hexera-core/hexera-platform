// Responsibility: Build the FEA part check - the "Your part" panel beside the part, READ ONLY (Areen, 17 Dec: "This
// panel should just show that general information. It shouldn't have a proceed button or anything."): a header (the
// part's or file's name and a purpose tag), a few key facts (size, the unit it was read in, how many parts, the clean
// check in one line, the thinnest wall), then sections that are always shown: the hot spots the mesh is refined at,
// the shell (only when the user's words asked for one) and, for an ASSEMBLY, its joins - how the parts are joined by
// the rule, each pair's type and the small gaps listed once. Only the extra detail folds. No Proceed, no input, no
// picker, no switch: every decision is said in the chat, and the chat's plan bar holds the one Proceed. It also builds
// the body the part's confirmation sends - the part as measured, every answer left to the server's rule.
// Boundaries: markup and the body. No fluid, no openings, no flow axis and no stickers: an FEA part is meshed as
// itself. It fetches nothing and starts no run; the stage and the card both use it, and confirming is the callback
// they were handed.
import { esc, realName } from "../core/format.js";
import { bindUnit, shown, unitFactHtml, unitOf } from "./geometry_form.js";

/* LENGTHS AS PEOPLE READ THEM: a part under about a metre in a file drawn in metres is shown in
   millimetres ("36.5 mm", not "0.0365 m"); the unit box still says the file's own unit. The served
   lengths are millimetres of the reading, so millimetres need no conversion. */
const MM_BELOW_MM = 1000;
function fmt3(v) { const a = Math.abs(v); return a >= 100 ? String(Math.round(v)) : a === 0 ? "0" : String(Number(v.toPrecision(3))); }
function inMm(p) {
  const longest = Math.max(0, ...(p.size_mm || []).map(Number).filter(Number.isFinite));
  return unitOf(p) === "m" && longest > 0 && longest < MM_BELOW_MM;
}
const lenUnit = (p) => (inMm(p) ? "mm" : unitOf(p));
const len = (v, p) => (v == null || isNaN(v) ? "?" : inMm(p) ? fmt3(Number(v)) : shown(v, p));
/** ONE UNIT ON THE STAGE: a served length (mm of the reading) said as the panel's own "Thinnest wall" row says it -
 *  the same unit and rounding ("1.18 mm", "0.0465 in", "36.5 mm" for a small part drawn in metres). `p` is read when
 *  called: a unit confirmed later is followed. */
export const lengthText = (v, p) => `${len(v, p || {})} ${lenUnit(p || {})}`;
/** The server's words with their lengths as tokens ("{mm:4.5} hole": application/plan_sizes.length), each said by
 *  `lengthText`. Pure. */
export const lengthsIn = (text, p) => String(text == null ? "" : text)
  .replace(/\{mm:([-+0-9.eE]+)\}/g, (_, v) => lengthText(Number(v), p));

/** Text for an attribute in double quotes (esc() leaves quotes alone: a reason or a JSON map has them). */
const attr = (s) => esc(s).replace(/"/g, "&quot;");
/** A number as the stage says it: three figures at most. */
const n3 = (v) => String(Number(Number(v).toPrecision(3)));
const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;

/* ======================================================================================
 * FOLDS: a header that opens its body on a click, closed at first. Every fold is an element with
 * `data-fold="<key>"`, its toggle a `.fea-fold-btn` and its body a direct `.fea-fold-body` child. The key
 * keeps a fold open when the stage draws its part again (a later poll says more).
 * ====================================================================================== */
const CHEV = `<span class="fea-chev" aria-hidden="true"></span>`;

/** A section that is always shown: its header and its body, no toggle. The main facts live in these; only the
 *  extra detail inside them folds. */
function secHtml(head, body, { aside = "", cls = "" } = {}) {
  return `<section class="fea-sec fea-sec-shown ${cls}">
      <div class="fea-sec-head"><div class="fea-sec-title">${head}</div>${aside}</div>
      <div class="fea-sec-body">${body}</div></section>`;
}

/** A small fold inside a section: a muted line that opens its rows (extra detail). */
function subFoldHtml(key, head, body, cls = "") {
  return `<div class="fea-subfold ${cls}" data-fold="${attr(key)}">
      <button type="button" class="fea-fold-btn fea-sub-h" aria-expanded="false">${CHEV}${head}</button>
      <div class="fea-fold-body" hidden>${body}</div></div>`;
}

const bodyOf = (w) => w && w.querySelector(":scope > .fea-fold-body");
const btnOf = (w) => [...w.querySelectorAll(".fea-fold-btn")].find((b) => b.closest("[data-fold]") === w);

/** Open or close one fold. */
export function setFold(w, open) {
  const body = bodyOf(w);
  if (!body) return;
  body.hidden = !open;
  w.classList.toggle("open", !!open);
  const b = btnOf(w);
  if (b) b.setAttribute("aria-expanded", open ? "true" : "false");
}

/** Open every fold an element sits in (a mark on the part was clicked: its line is shown). */
function reveal(el) {
  for (let w = el.parentElement && el.parentElement.closest("[data-fold]"); w;
    w = w.parentElement && w.parentElement.closest("[data-fold]")) setFold(w, true);
}

/** The folds open now, by key; and open them again after a redraw. */
const openFolds = (root) => new Set([...root.querySelectorAll("[data-fold].open")].map((w) => w.dataset.fold));
function reopen(root, keys) {
  root.querySelectorAll("[data-fold]").forEach((w) => { if (keys.has(w.dataset.fold)) setFold(w, true); });
}

/* ======================================================================================
 * KEY FACTS: size, unit, parts, the clean check.
 * ====================================================================================== */

/** The size row: the three sides, the unit beside them. */
function sizeHtml(p) {
  const s = (p.size_mm || []).map((v) => len(v, p));
  return s.length === 3 ? `${esc(s.join(" × "))} <span class="gc-u">${esc(lenUnit(p))}</span>` : "not measured";
}

function bodiesHtml(f) {
  const n = f.bodies;
  // a file of loose surfaces (an IGES of trimmed faces) has no solids to count: its bodies are the pieces
  // its faces sew into (cad/fea_measure.sewn_bodies)
  if (!n && f.bodies_sewn > 0) return `${f.bodies_sewn} (sewn from surfaces)`;
  // the clean check counts the pieces a solid is made of: one solid of two overlapping pieces is
  // said as such, so the two lines never disagree
  if (n === 1 && f.pieces > 1) return `1 solid, ${f.pieces} pieces that pass into each other`;
  if (n === 1) return "1";
  if (n > 1) return `${n} (an assembly)`;
  return "not counted";
}

/** What the clean check found, in one line ("✓ Clean", "⚠ Part_7 may have self-crossing faces - we'll still
 *  try"); the detail opens under it on a click. */
const cleanSig = (f) => `${f.clean}/${f.clean_short || ""}/${(f.clean_details || []).length}/${f.clean_summary || ""}`;
function cleanHtml(f) {
  const warned = (f.warnings || []).length > 0;
  const cls = f.clean === false || warned ? "bad" : f.clean === true ? "ok" : "unk";
  const mark = cls === "ok" ? "✓" : cls === "bad" ? "⚠" : "?";
  const short = f.clean_short
    || (cls === "ok" ? "Clean" : f.clean === false || warned ? "Not clean - we'll still try" : "Not checked");
  const details = (f.clean_details || (cls === "ok" ? [] : [f.clean_summary])).filter((d) => d && String(d).trim());
  const line = `<span class="ic">${mark}</span><span class="fea-clean-short">${esc(short)}</span>`;
  if (!details.length) return `<span class="fea-clean ${cls}" data-sig="${attr(cleanSig(f))}">${line}</span>`;
  return `<span class="fea-clean ${cls}" data-sig="${attr(cleanSig(f))}" data-fold="clean">
      <button type="button" class="fea-fold-btn fea-clean-btn" aria-expanded="false">${line}${CHEV}</button>
      <span class="fea-clean-more fea-fold-body" hidden>${details.map((d) => `<span class="fea-line">${esc(d)}</span>`).join("")}</span></span>`;
}

/** What reading the file says, under the check, always open (RHINO-2: a Rhino model's objects carried as
 *  their triangles or left out, and why). Nothing is drawn when the reading said nothing. */
const notesOf = (f) => (f.file_notes || []).filter((t) => t && String(t).trim());
const notesSig = (f) => notesOf(f).join("\n");
function fileNotesHtml(f) {
  const n = notesOf(f);
  const row = n.length ? `<div class="rc-row"><div class="rc-k">Note</div><div class="rc-v">${
    n.map((t) => `<span class="fea-line">${esc(t)}</span>`).join("")}</div></div>` : "";
  return `<div class="fea-file-notes" data-sig="${attr(notesSig(f))}"${n.length ? "" : " hidden"}>${row}</div>`;
}

/* ======================================================================================
 * THE ASSEMBLY: its parts and joins, the one answer in the fold's header.
 * ====================================================================================== */

/** An assembly's interfaces as marks on the part, in the hot spots' shape: one per place two parts
 *  touch (or pass into each other), tagged I1, I2, ... */
export function interfaceMarks(a) {
  return ((a && a.interfaces) || []).filter((i) => i.at_mm && i.at_mm.length === 3).map((i) => ({
    id: String(i.id || "").replace("Interface_", "I"), type: "interface_" + (i.kind || "touching"),
    shape: i.kind === "overlap" ? "parts overlap" : i.kind === "gap" ? "parts across a small gap" : "parts touch",
    at_mm: i.at_mm }));
}

/** What an assembly view shows, in one string: a later view that says more is drawn again. */
const assemblySig = (a) => `${(a.parts || []).length}/${(a.interfaces || []).length}/${(a.notes || []).length}/${a.measured === false ? 0 : 1}/${(a.pairs || []).length}`;

/** A length in millimetres as the stage says it: "0.19 mm". */
const mmWords = (v) => (v == null || isNaN(v) ? "a small gap" : `${Number(Number(v).toPrecision(2))} mm`);

/** PLAN-fea-19: what was measured of one pair, in words: "touch over 120 mm²", "sit 0.2 mm apart over
 *  45 mm²", "pass into each other (12% of the smaller part, about 0.4 mm deep)". */
export function pairMeasured(r) {
  const area = r.area_mm2 == null ? "" : ` over ${n3(r.area_mm2)} mm²`;
  if (r.kind === "gap") return `sit ${mmWords(r.gap_mm)} apart${area}`;
  if (r.kind === "overlap") {
    const bits = [];
    if (r.overlap_share != null) bits.push(`${n3(100 * r.overlap_share)}% of the smaller part`);
    if (r.depth_mm != null) bits.push(`about ${n3(r.depth_mm)} mm deep`);
    return `pass into each other${bits.length ? ` (${bits.join(", ")})` : ""}`;
  }
  return `touch${area}`;
}

/** The same in a word or two, for the pair's one line: "touch", "0.2 mm gap", "overlap 18%". */
function pairKind(r) {
  if (r.kind === "gap") return `${mmWords(r.gap_mm)} gap`;
  if (r.kind === "overlap") return `overlap${r.overlap_share != null ? ` ${Math.round(100 * r.overlap_share)}%` : ""}`;
  return "touch";
}

/** The type a pair takes by rule under the assembly's answers (the server's `defaults`, by
 *  "bonded|on" = Bonded with small gaps joined, ...). */
export function pairDefault(r, conn, gapOn) {
  const k = `${conn === "contact" ? "contact" : "bonded"}|${gapOn === false ? "off" : "on"}`;
  return ((r.defaults || {})[k]) || r.type || "bonded";
}

/** A pair's type in the panel's own word ("Bonded"), from the server's list of types. */
const typeWord = (key, types) => ((types || []).find((t) => t.key === key) || {}).label || String(key || "");

/** One pair's row: its tag, its two parts, what was measured in a word, how it is joined; behind the row (a click
 *  opens it) what was measured in full, the reason, which part keeps an overlap and the reach. Read only: a pair the
 *  user wants joined another way is said in the chat. */
function pairRowHtml(r, tag, label, types, k0) {
  const [a, b] = r.parts || ["?", "?"];
  const name = (id) => label[id] || id;
  const type = pairDefault(r, k0.split("|")[0], k0.split("|")[1] !== "off");
  const keep = r.keep ? `<span class="fea-pair-keep">${esc(name(r.keep))} keeps its full shape where they overlap.</span>` : "";
  const reach = type === "bonded" && r.reach_mm != null ? `<span class="fea-pair-reach">Joined across up to ${esc(n3(r.reach_mm))} mm.</span>` : "";
  return `<li class="fea-spot-row fea-itf-row fea-pair ${attr(r.kind || "touching")}" data-spot="${attr(tag)}" data-key="${attr(r.key)}" data-fold="pair:${attr(r.key)}">
      <div class="fea-pair-line"><span class="fea-spot-id">${esc(tag)}</span>
        <span class="fea-pair-name" title="${attr(`${name(a)} and ${name(b)}`)}">${esc(name(a))} – ${esc(name(b))}</span>
        <span class="fea-pair-kind">${esc(pairKind(r))}</span>
        <span class="fea-pair-type">${esc(typeWord(type, types))}</span>
        <button type="button" class="fea-fold-btn fea-pair-btn" aria-expanded="false" aria-label="${attr(`More about ${tag}`)}">${CHEV}</button></div>
      <div class="fea-pair-more fea-fold-body" hidden>
        <span class="fea-pair-what">${esc(name(a))} and ${esc(name(b))} ${esc(pairMeasured(r))}</span>
        <span class="fea-pair-why">${esc(((r.why || {})[k0]) || "")}</span>
        ${keep}${r.keep_why ? `<span class="fea-pair-why fea-keep-why">${esc(r.keep_why)}</span>` : ""}
        ${reach}</div></li>`;
}

/** AN ASSEMBLY MEASURED AFTER THE PANEL WAS DRAWN (the stage opened while the check was still
 *  measuring): its parts and interfaces are drawn in place, the folds that were open kept open. True
 *  when they changed. */
export function followAssembly(root, a) {
  if (!a) return false;
  const box = root.querySelector(".fea-assembly");
  if (box && box.dataset.sig === assemblySig(a)) return false;
  const folds = openFolds(root);
  const html = assemblyHtml(a);
  if (box) box.outerHTML = html;
  else {
    const before = root.querySelector(".fea-plan") || root.querySelector(".fea-blocked") || root.querySelector(".fea-end");
    if (!before) return false;
    before.insertAdjacentHTML("beforebegin", html);
  }
  reopen(root, folds);
  return true;
}

/** An assembly's fold: its parts, its joins and its one answer (bonded the default) in the header. `a` is the
 *  server's `fea.assembly`; nothing for a single part. */
export function assemblyHtml(a) {
  if (!a) return "";
  const label = {};
  (a.parts || []).forEach((p) => { if (p.name) label[p.id] = p.name; });
  const nParts = (a.parts || []).length;
  const parts = (a.parts || []).map((p) => `<li class="fea-part-row" data-part="${attr(p.id)}" title="${attr(p.id)}">${esc(p.name || p.id)}</li>`).join("");
  const types = a.pair_types || [{ key: "bonded", label: "Bonded" }, { key: "contact", label: "Contact" }, { key: "off", label: "Off" }];
  const k0 = `${a.default === "contact" ? "contact" : "bonded"}|${a.gap_default === false ? "off" : "on"}`;
  // PLAN-fea-18: THE SMALL GAPS are listed ONCE - as their own pairs, under the one switch that joins them
  const gaps = a.gap_joins || [];
  const gapIds = new Set(gaps.map((g) => g.id));
  const pairs = a.pairs || [];
  const row = (r) => pairRowHtml(r, String(r.id || "").replace("Interface_", "I"), label, types, k0);
  const joinRows = pairs.filter((r) => !gapIds.has(r.id)).map(row).join("");
  const gapRows = pairs.filter((r) => gapIds.has(r.id)).map(row).join("");
  // no pairs served (an older view): the interfaces themselves, one line each
  const itfRows = pairs.length ? "" : (a.interfaces || []).filter((i) => !gapIds.has(i.id)).map((i) => {
    const tag = String(i.id || "").replace("Interface_", "I");
    const ps = (i.parts || []).map((id) => label[id] || id);
    return `<li class="fea-spot-row fea-itf-row ${attr(i.kind || "touching")}" data-spot="${attr(tag)}"><span class="fea-spot-id">${esc(tag)}</span><span class="fea-pair-name">${esc(ps.join(" – "))}</span><span class="fea-pair-kind">${esc(pairKind(i))}</span></li>`;
  }).join("");
  const gapList = gapRows || gaps.map((g) => `<li class="fea-spot-row fea-itf-row gap" data-spot="${attr(String(g.id || "").replace("Interface_", "I"))}"><span class="fea-spot-id">${esc(String(g.id || "").replace("Interface_", "I"))}</span><span>${esc(g.words)}</span></li>`).join("");
  const nJoins = pairs.length || (a.interfaces || []).length;
  const joins = joinRows || itfRows;
  const joinsHtml = joins ? `<div class="fea-sub-h">Joins <span class="fea-spot-n">${nJoins - gaps.length}</span></div>
      <ul class="fea-spots fea-itfs" aria-label="Where the parts touch">${joins}</ul>` : "";
  // the small gaps as the rule leaves them: joined (welds and threads the CAD leaves out) unless the rule says not
  const gapHtml = gaps.length ? `<div class="fea-gaps">
      <div class="fea-gap-opt fea-sub-h" title="${attr(a.gap_question || "")}">${a.gap_default === false ? "Small gaps, left open" : "Small gaps, joined"} <span class="fea-spot-n">${gaps.length}</span> <span class="fea-muted">welds and threads the CAD leaves out</span></div>
      <ul class="fea-spots fea-itfs fea-gap-rows" aria-label="Small gaps">${gapList}</ul></div>` : "";
  // NOT MEASURED YET is not "nothing touches" (the stage can open before the measurement lands)
  const none = joins || gaps.length ? ""
    : `<div class="fea-line fea-muted">${a.measured === false ? "Where the parts touch is still being measured…" : "No two parts touch."}</div>`;
  const free = (a.free_parts || []).length
    ? `<div class="fea-line fea-muted">${esc(a.free_parts.map((id) => label[id] || id).join(", "))}: touches no other part.</div>` : "";
  // the measurement's own notes, under one fold: the small-gap note is the gap list again, so it is left out
  const notes = [...(a.join_notes || []).filter((n) => !(gaps.length && /across a small gap/.test(n))),
    ...(a.overlap_note ? [a.overlap_note] : [])];
  const notesHtml = notes.length ? `<div class="fea-notes" data-fold="asm-notes">
      <button type="button" class="fea-fold-btn fea-sub-h fea-notes-btn" aria-expanded="false">${CHEV}Notes <span class="fea-spot-n">${notes.length}</span></button>
      <div class="fea-fold-body" hidden>${notes.map((n) => `<div class="fea-line fea-muted">${esc(n)}</div>`).join("")}</div></div>` : "";
  // HOW THE PARTS ARE JOINED, by the rule: one line under the header, never a pick (a change is said in the chat, and
  // the server takes it from there)
  const dflt = a.default || "bonded";
  const picked = (a.options || []).find((o) => o.key === dflt);
  const head = `<span class="fea-sec-t">Parts &amp; joins</span><span class="fea-sec-sum">${esc(plural(nParts || parseInt(a.summary, 10) || 0, "part"))} · ${esc(plural(nJoins, "join"))}</span>`;
  const body = `${picked ? `<div class="fea-line fea-muted fea-conn-said">${esc(`${picked.label}: ${picked.words}.`)}</div>` : ""}
      ${joinsHtml}${gapHtml}${none}${free}
      ${subFoldHtml("asm-parts", `Parts <span class="fea-spot-n">${nParts}</span>`, `<ul class="fea-parts" aria-label="The parts of the assembly">${parts}</ul>`, "fea-parts-fold")}
      ${notesHtml}`;
  return `<div class="fea-assembly" data-sig="${attr(assemblySig(a))}">${secHtml(head, body, { cls: "fea-sec-asm" })}</div>`;
}

/* PLAN-fea-22: THE SIZE CHOICE. The check sizes the mesh once the part is shown: while it does, the
   panel says so; then, when the full-rules mesh needs a bigger machine than the standard one, the two
   meshes - full rules, and a quicker one sized to the standard machine - each with its size, machine
   and time, the one the evidence recommends picked, and why. `pl` is the server's `fea.plan`. */
// (the words too: a shell's count moves when a size is typed, SHSTAGE-n (card size); and each offer, taken or not)
const offersSig = (pl) => ((pl && pl.offers) || []).map((o) => `${o.id}:${o.taken ? 1 : 0}`).join(",");
const planSig = (pl) => (pl ? `${pl.state}/${(pl.options || []).length}/${pl.recommended || ""}/${pl.words || ""}/${offersSig(pl)}` : "none");

/* PLAN-fea-46: OFFERS TO MESH OVER SMALL FEATURES, WITH THEIR COST - one quiet line under "Mesh size" for the biggest
   ("14 fillets under 1 mm cost about 40% of the elements. Say so in the chat to mesh them at the size around them.").
   Information only (Areen, 17 Dec): the user takes an offer by saying it in the chat, never by a button here; keeping
   them fine is doing nothing. Taken (by words), the line says so. More than one: "and 1 more" opens the rest. Lengths
   as the panel says them. */
/* What the user gives up, said with every offer: the stress at those features reads less exactly (FIX B, 12 Dec). */
export const offerTradeOff = (n) => `Stress at ${n === 1 ? "it" : "them"} will read less exact.`;
/** Taken: the size its faces really get - the size around them, or finer where their elements would not build valid
 *  coarser (the tee's fillets asked 5 mm get 2.62 mm: said as that, never as 5). */
export function offerTakenText(o, p) {
  const n = Number(o.count) || 0, them = n === 1 ? "it" : "them";
  const size = Number(o.size_mm) || 0, held = Number(o.held_mm) || size;
  const why = held < size * 0.995 ? `the coarsest ${them === "it" ? "it meshes" : "they mesh"} validly` : `the size around ${them}`;
  return `${lengthsIn(o.short, p)}: meshed at ${lengthText(held, p)}, ${why}.`;
}
function oneOfferHtml(o, p) {
  const n = Number(o.count) || 0;
  if (o.taken) {
    return `<div class="fea-offer fea-offer-taken" data-offer="${attr(o.id)}"><span class="fea-offer-line">${esc(offerTakenText(o, p))}</span></div>`;
  }
  const line = `${lengthsIn(o.words, p)} ${n === 1 ? "costs" : "cost"} about ${Number(o.saving_pct) || 0}% of the elements. `
    + `Say so in the chat to mesh ${n === 1 ? "it" : "them"} at the size around ${n === 1 ? "it" : "them"}. ${offerTradeOff(n)}`;
  return `<div class="fea-offer" data-offer="${attr(o.id)}"><span class="fea-offer-line">${esc(line)}</span></div>`;
}
export function offerHtml(pl, p) {
  const offers = (pl && pl.state === "sized" && pl.offers) || [];
  if (!offers.length) return "";
  const [first, ...rest] = offers;
  return `<div class="fea-offers">${oneOfferHtml(first, p)}${rest.length
    ? `<button type="button" class="fea-offer-more" aria-expanded="false">and ${rest.length} more</button><div class="fea-offer-rest" hidden>${rest.map((o) => oneOfferHtml(o, p)).join("")}</div>`
    : ""}</div>`;
}

/** The offers' "and N more" and hover (PLAN-fea-46), once per panel. `getPlan()`: the plan as it stands; `h`:
 *  {light(faces | null)} - pointing at an offer lights its faces on the part. */
export function bindOffers(root, getPlan, p, h) {
  const offerOf = (el) => {
    const box = el && el.closest ? el.closest(".fea-offer") : null;
    const pl = getPlan();
    return box ? { box, o: ((pl && pl.offers) || []).find((x) => x.id === box.dataset.offer) } : null;
  };
  root.addEventListener("click", (ev) => {
    const more = ev.target.closest && ev.target.closest(".fea-offer-more");
    if (!more) return;
    const rest = more.nextElementSibling;
    if (rest) { rest.hidden = false; more.hidden = true; more.setAttribute("aria-expanded", "true"); }
  });
  root.addEventListener("pointerover", (ev) => {
    const got = offerOf(ev.target);
    if (got && got.o) h.light(got.o.faces || []);
  });
  root.addEventListener("pointerout", (ev) => {
    const got = offerOf(ev.target);
    if (got && !(ev.relatedTarget && got.box.contains(ev.relatedTarget))) h.light(null);
  });
}

export function planHtml(pl, p = null) {
  if (!pl) return "";
  const head = `<div class="rc-row"><div class="rc-k">Mesh size</div>`;
  if (pl.state !== "sized" || !pl.choice) {
    return `<div class="fea-plan" data-sig="${esc(planSig(pl))}">${head}<div class="rc-v fea-plan-words">${esc(pl.words || "")}</div></div>${offerHtml(pl, p)}${pl.why && pl.state === "sized" ? `<div class="gc-note">${esc(pl.why)}</div>` : ""}</div>`;
  }
  // TWO MESHES TO CHOOSE FROM (PLAN-fea-22): the one the evidence recommends, said as information - the other is
  // there to ask for in the chat, never a radio here (Areen, 17 Dec)
  const rec = (pl.options || []).find((o) => o.recommended) || (pl.options || [])[0];
  const other = (pl.options || []).filter((o) => o !== rec);
  const short = rec && (rec.short || []).length ? `<ul class="fea-plan-short">${rec.short.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : "";
  const said = rec ? `<b>${esc(rec.label)}</b> <span class="fea-plan-rec">recommended</span> <span class="fea-plan-words">${esc(rec.words)}</span>${short}` : esc(pl.words || "");
  const alt = other.length ? `<div class="gc-note fea-plan-alt">${esc(`Also possible: ${other.map((o) => `${o.label}, ${o.words}`).join("; ")}. Say so in the chat to use it.`)}</div>` : "";
  return `<div class="fea-plan" data-sig="${esc(planSig(pl))}">${head}<div class="rc-v">${said}</div></div>
      ${alt}${offerHtml(pl, p)}${pl.why ? `<div class="gc-note">${esc(pl.why)}</div>` : ""}</div>`;
}

/* WORD-tmp2: A "SIZING..." LINE NEVER OUTLIVES ITS STEP (S03-18, S05-05: "Sizing the mesh... You can go on" stood on a
   confirmed card for good). Once the part is confirmed while the mesh was still being sized, the line says what happens
   now - the run sizes it - and no later poll draws "Sizing" back. */
const SETTLED = "settled";
export const PLAN_SETTLED_WORDS = "The run sizes the mesh when it starts: the sizes you set, and our rules for the rest.";

/** The size line once the part is confirmed: a line still "sizing" is replaced by what the run does; a sized line
 *  (the user's pick, or nothing to choose) is left as it is. True when it changed. */
export function settlePlan(root) {
  const box = root && root.querySelector ? root.querySelector(".fea-plan") : null;
  if (!box || !String(box.dataset.sig || "").startsWith("sizing/")) return false;
  const words = box.querySelector(".fea-plan-words");
  if (words) words.textContent = PLAN_SETTLED_WORDS;
  box.dataset.sig = SETTLED;
  return true;
}

/* PLAN-fea-47: THE OFFER OUTLIVES PROCEED (dev 13 Dec: "FEA please" confirms the part in 2 s, the plan and its offers
   land minutes later, and no run starts before they do - the offer was never seen). A line settled at Proceed keeps
   its words; the offers are drawn under it while the run has not started. Keyed by the offers and their state, so a
   poll that brings nothing new redraws nothing. True when it changed. */
const followSig = (pl) => JSON.stringify(((pl && pl.state === "sized" && pl.offers) || []).map((o) => [o.id, o.taken || ""]));
export function followOffers(root, pl, p = null) {
  const box = root && root.querySelector ? root.querySelector(".fea-plan") : null;
  if (!box || box.dataset.sig !== SETTLED) return false;
  const sig = followSig(pl);
  if (box.dataset.offers === sig) return false;
  box.dataset.offers = sig;
  const was = box.querySelector(".fea-offers");
  const html = offerHtml(pl, p);
  if (was) was.remove();
  if (html) box.insertAdjacentHTML("beforeend", html);
  return true;
}

/** THE SIZE LINE TAKEN AWAY: the server's `fea.plan` is null on the AI mesh engineer's FEA solid (its plan is its own
 *  chat message, as targets) - a line drawn before the part was known to be one goes (live run 2, 15 Dec: "Mesh size:
 *  About 61,706 elements" stood beside the engineer's plan). True when it changed. */
export function dropPlan(root) {
  const box = root && root.querySelector ? root.querySelector(".fea-plan") : null;
  if (!box) return false;
  box.remove();
  return true;
}

/** The size line landing after the panel was drawn (the check sizes the mesh once the part is shown): drawn in
 *  place. True when it changed. */
export function followPlan(root, pl, p = null) {
  if (!pl) return false;
  const box = root.querySelector(".fea-plan");
  if (box && box.dataset.sig === planSig(pl)) return false;
  // a line settled when the part went on stays settled: the run sizes the mesh itself (settlePlan)
  if (box && box.dataset.sig === SETTLED) return false;
  const html = planHtml(pl, p);
  if (box) box.outerHTML = html;
  else {
    const after = root.querySelector(".fea-assembly") || root.querySelector(".fea-measure");
    if (!after) return false;
    after.insertAdjacentHTML("afterend", html);
  }
  return true;
}

/* ======================================================================================
 * THE HOT SPOTS: shown only - version 1 refines every one automatically.
 * ====================================================================================== */

/** One hot spot in a few words, its size in the file's numbers: "90° corner", "hole · r 7.5 mm". */
function spotWords(h, p) {
  const u = `<span class="gc-u">${esc(lenUnit(p))}</span>`;
  if (h.type === "sharp_corner") return `${esc(String(Math.round(h.angle_deg)))}° corner`;
  const name = { hole: "hole", fillet: "fillet", notch: "notch", groove: "groove", slot: "slot", "flanged hole": "flanged hole" }[h.shape] || "spot";
  return `${esc(name)} · r ${esc(len(h.radius_mm, p))} ${u}`;
}

/** One type's spots in one line: "160 · 14° to 149°, refinement capped" / "29 · radius 1.2 to 15 mm". */
export function groupSummary(type, rows, p) {
  const n = rows.length;
  if (type === "sharp_corner") {
    const a = rows.map((h) => Math.round(Number(h.angle_deg))).filter((v) => !isNaN(v));
    if (!a.length) return `${n}`;
    const lo = Math.min(...a), hi = Math.max(...a);
    return `${n} · ${lo === hi ? `${lo}°` : `${lo}° to ${hi}°`}, refinement capped`;
  }
  const r = rows.map((h) => Number(h.radius_mm)).filter((v) => !isNaN(v));
  // A HOLE IS ANY LOOP THROUGH THE WALL: holes of more than one shape say how many of each ("2 round, 3 slots")
  const kinds = type === "hole" ? holeKinds(rows) : "";
  if (!r.length) return kinds ? `${n} · ${kinds}` : `${n}`;
  const lo = Math.min(...r), hi = Math.max(...r);
  const u = lenUnit(p);
  return `${n} · ${kinds ? `${kinds} · ` : ""}radius ${lo === hi ? len(lo, p) : `${len(lo, p)} to ${len(hi, p)}`} ${u}`;
}

const HOLE_KINDS = [["hole", "round", "round"], ["slot", "slot", "slots"], ["flanged hole", "flanged", "flanged"]];
/** "2 round, 3 slots" - only when the holes are not all round. */
function holeKinds(rows) {
  const n = (s) => rows.filter((h) => (h.shape || "hole") === s).length;
  if (n("hole") === rows.length) return "";
  return HOLE_KINDS.map(([s, one, many]) => [n(s), one, many]).filter(([k]) => k)
    .map(([k, one, many]) => `${k} ${k === 1 ? one : many}`).join(", ");
}

const measureState = (m) => (!m ? "none" : m.measured ? "measured" : "unmeasured");
/** The hot spots are listed in groups, one per type, in the order the server sends them (sharpest
 *  and smallest first). */
const GROUP_WORDS = { sharp_corner: "Sharp inside corners", notch: "Notches and grooves", fillet: "Fillets", hole: "Holes" };

/** The hot spots in groups by type: [[type, [spot, ...]], ...], in the order the types first come. */
function spotGroups(spots) {
  const groups = new Map();
  spots.forEach((h) => {
    const k = GROUP_WORDS[h.type] ? h.type : "other";
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(h);
  });
  return [...groups.entries()];
}

/** What the measurement found (cad/fea_measure): the thinnest wall (a key fact) and the hot spots' fold, each
 *  type its own sub-row with its count and range. `m` is the server's `fea.measure`; nothing at all before the
 *  part was measured. */
export function measureHtml(m, p) {
  return `<div class="fea-measure" data-state="${measureState(m)}">${measureBody(m, p)}</div>`;
}

/** WORD-tmp8 (A4): a CAD face as the user reads it - "Face_25" -> "on face 25", "Part_2_Face_7" -> "on part 2, face 7";
 *  any other name as it is, with "on" before it. Never the engine's underscored id. */
export function faceWords(id) {
  const s = String(id || "").trim();
  const m = s.match(/^(?:Part_(\d+)_)?Face_(\d+)$/i);
  if (m) return `on ${m[1] ? `part ${m[1]}, ` : ""}face ${m[2]}`;
  return s ? `on ${s.replace(/_/g, " ")}` : "";
}

function measureBody(m, p) {
  if (!m) return "";
  if (!m.measured) {
    return `<div class="rc-row"><div class="rc-k">Hot spots</div><div class="rc-v fea-unmeasured">Not measured: ${esc(m.reason || "")}</div></div>`;
  }
  const u = `<span class="gc-u">${esc(lenUnit(p))}</span>`;
  // no wall measured: no row (a "not measured" line beside a shell card that names its walls reads as a contradiction)
  const wallRow = m.thickness_min_mm == null ? ""
    : `<div class="rc-row"><div class="rc-k">Thinnest wall</div><div class="rc-v fea-wall">${esc(len(m.thickness_min_mm, p))} ${u}${m.thickness_face ? ` <span class="fea-where">${esc(faceWords(m.thickness_face))}</span>` : ""}</div></div>`;
  const contacts = m.contacts ? `<div class="fea-line fea-muted fea-contacts">${esc(plural(Number(m.contacts), "place"))} where parts touch (not corners)</div>` : "";
  const spots = m.hot_spots || [];
  if (!spots.length) {
    return `${wallRow}<div class="rc-row"><div class="rc-k">Hot spots</div><div class="rc-v fea-spots-sum">none found</div></div>${contacts}`;
  }
  // EVERY hot spot is listed, in a group per type; each group opens on a click (a spot left out looks the same
  // as one never found)
  const list = spotGroups(spots).map(([type, rows]) => {
    const lines = rows.map((h) =>
      `<li class="fea-spot-row" data-spot="${attr(h.id)}"><span class="fea-spot-id">${esc(h.id)}</span><span>${spotWords(h, p)}</span></li>`).join("");
    const sum = groupSummary(type, rows, p).replace(/^\d+( · )?/, "").replace(", refinement capped", ", capped");
    return `<li class="fea-spot-group" data-type="${attr(type)}" data-fold="spots:${attr(type)}">
      <button type="button" class="fea-fold-btn fea-grp-btn" aria-expanded="false">${CHEV}<span class="fea-grp-t">${esc(GROUP_WORDS[type] || "Other hot spots")}</span><span class="fea-spot-n">${rows.length}</span><span class="fea-spot-sum">${esc(sum)}</span></button>
      <ul class="fea-spot-rows fea-fold-body" hidden>${lines}</ul></li>`;
  }).join("");
  // only a part past the record's own limit (thousands of hot spots) has any the server did not send
  const unsent = m.more ? `<div class="fea-line fea-muted fea-spot-unsent">${m.more} more found than the measurement keeps</div>` : "";
  const capped = spots.some((h) => h.capped)
    ? `<div class="fea-line fea-muted">Sharp corners: refinement stops at a set level (their stress never settles).</div>` : "";
  // what the chosen mesh does at them, in the server's words (a shell: its holes and bends, or the size the user typed)
  const head = `<span class="fea-sec-t">Hot spots</span><span class="fea-sec-n">${spots.length + (m.more || 0)}</span><span class="fea-sec-sum">${esc(m.refine_words || "refined automatically")}</span>`;
  return `${wallRow}${secHtml(head, `<ul class="fea-spots" aria-label="Hot spots the mesh will be refined at">${list}</ul>${unsent}${capped}${contacts}`, { cls: "fea-sec-spots" })}`;
}

/** Wire the hot-spot list (and every other tagged row): `light(id)` (if given) runs when a line is clicked, and
 *  `light(id, "hover")` while it is pointed at (`light(null, "hover")` when the pointer leaves): pointing shows
 *  the line's mark on the part, a click chooses it. */
export function bindMeasure(root, light) {
  if (!light) return;
  root.querySelectorAll(".fea-spot-row").forEach((r) => {
    if (r.dataset.lit === "1") return;
    r.dataset.lit = "1";
    r.addEventListener("mouseenter", () => light(r.dataset.spot, "hover"));
    r.addEventListener("mouseleave", () => light(null, "hover"));
    r.addEventListener("click", () => light(r.dataset.spot));
  });
}

/** Light one tagged line, opening every fold it sits in first (a mark on the part was clicked). */
export function lightSpotRow(root, id) {
  root.querySelectorAll(".fea-spot-row").forEach((r) => {
    const on = r.dataset.spot === id;
    if (on && r.closest("[hidden]")) { reveal(r); if (r.scrollIntoView) r.scrollIntoView({ block: "nearest" }); }
    r.classList.toggle("sel", on);
  });
}

/** A measurement that lands after the panel was drawn (the stage opened while the check was
 *  still naming): the wall and hot-spot lines are drawn in place. True when they changed. */
export function followMeasure(root, m, p, light) {
  const box = root.querySelector(".fea-measure");
  if (!box || box.dataset.state === measureState(m)) return false;
  const folds = openFolds(root);
  box.dataset.state = measureState(m);
  box.innerHTML = measureBody(m, p);
  reopen(box, folds);
  bindMeasure(box, light);
  return true;
}

/** THE FULL READING LANDED AFTER THE PANEL WAS DRAWN (the stage opened on the quick preview of a
 *  big file): its bodies and its clean check are said in place. True when they changed. */
export function followClean(root, f) {
  if (!f) return false;
  let moved = false;
  const bodies = root.querySelector(".fea-bodies");
  if (bodies && bodies.textContent !== bodiesHtml(f)) { bodies.textContent = bodiesHtml(f); moved = true; }
  const clean = root.querySelector(".fea-clean");
  if (clean && clean.dataset.sig !== cleanSig(f)) { clean.outerHTML = cleanHtml(f); moved = true; }
  const notes = root.querySelector(".fea-file-notes");
  if (notes && notes.dataset.sig !== notesSig(f)) { notes.outerHTML = fileNotesHtml(f); moved = true; }
  // A STOP THE FULL READING FOUND (a surface, not a closed solid): said with the way on - the part does not go on
  // (feaHolds); SURF-18: a file still being read as a surface waits, and the line says why
  const said = blockedText(f), end = root.querySelector(".fea-end");
  let box = root.querySelector(".fea-blocked");
  if (said && !box && end) {
    end.insertAdjacentHTML("beforebegin", `<div class="fea-blocked" role="alert"></div>`);
    box = root.querySelector(".fea-blocked");
  }
  if (box && !said) { box.remove(); moved = true; }
  else if (box && box.textContent !== said) { box.textContent = said; box.classList.toggle("fea-waiting", !f.single_part_only); moved = true; }
  return moved;
}

/** What the panel says when the part cannot go on yet: a stop with its way on, or a surface still being read. */
function blockedText(f) {
  if (f.single_part_only) return `${f.single_part_only} ${f.way_out || "Upload a single part to go on."}`.trim();
  return String(f.waiting || "");
}

/** Whether the FEA part waits before it goes on by itself: a stop the check found, or a file still being read. */
export const feaHolds = (f) => !!((f && f.single_part_only) || (f && f.waiting));

/* ======================================================================================
 * SHSTAGE-2..4: A SHELL, ONLY WHEN THE USER ASKED FOR ONE IN WORDS.
 *
 * A shell is the part's mid-surface meshed with plate elements. The stage never offers or suggests one:
 * the server sends a `shell` view only when the user's words asked for a shell, and the panel then shows
 * one fold - its header says how much of the part is a shell, or that it is still being made, or that no
 * shell can be made (the part is meshed solid); inside, what is not in the shell, where plates do not meet
 * (red on the part) and the legend of the mid-surface's colours, the wall in mm. No view: nothing at all.
 * ====================================================================================== */

/** The mid-surface's colours: a muted sequential ramp (cividis-like), thin walls dark blue to thick
 *  walls sand. Stops are [r, g, b] in 0..1. */
export const SHELL_RAMP = [[0.15, 0.24, 0.42], [0.30, 0.36, 0.45], [0.48, 0.48, 0.47], [0.68, 0.62, 0.45], [0.86, 0.79, 0.47]];

/** The colour of a wall `t` between `lo` and `hi` (mm), on SHELL_RAMP. A part of one wall takes the ramp's
 *  light end: the ramp's middle is the part's own grey, and its mid-surface could not be told from it. */
export function wallColour(t, lo, hi) {
  const span = Number(hi) - Number(lo);
  const u = !(span > 1e-9) ? 1 : Math.min(1, Math.max(0, (Number(t) - Number(lo)) / span));
  const x = u * (SHELL_RAMP.length - 1), i = Math.min(SHELL_RAMP.length - 2, Math.floor(x)), f = x - i;
  return SHELL_RAMP[i].map((a, k) => a + (SHELL_RAMP[i + 1][k] - a) * f);
}

const rgb = (c) => `rgb(${c.map((v) => Math.round(v * 255)).join(",")})`;
const mmText = (v) => (v == null || isNaN(v) ? "?" : `${Number(Number(v).toPrecision(3))} mm`);

/** The legend: the ramp from the thinnest wall to the thickest, in mm. */
export function shellLegendHtml(s) {
  const [lo, hi] = (s && s.legend_mm) || [];
  if (lo == null || hi == null) return "";
  const stops = SHELL_RAMP.map((c, i) => `${rgb(c)} ${Math.round(100 * i / (SHELL_RAMP.length - 1))}%`).join(", ");
  const one = Math.abs(hi - lo) <= 1e-6;
  return `<div class="fea-shell-legend" aria-label="Wall thickness on the mid-surface" title="The coloured surface on the part is the mid-surface the shell is meshed on">
      <span class="fea-shell-legend-k">Wall</span>
      <span class="fea-shell-ramp" style="background:linear-gradient(90deg, ${one ? `${rgb(wallColour(lo, lo, hi))}, ${rgb(wallColour(lo, lo, hi))}` : stops})"></span>
      <span class="fea-shell-legend-v">${one ? esc(mmText(lo)) : `${esc(mmText(lo))} – ${esc(mmText(hi))}`}</span>
    </div>`;
}

/** The marks on the part for what the shell leaves out (S1, S2 ...) and where plates do not meet (O1, O2 ...),
 *  in the hot spots' shape. */
export function shellMarks(s) {
  return ((s && s.not_shelled) || []).filter((r) => r.id && r.at_mm && r.at_mm.length === 3).map((r) => ({
    id: r.id, type: r.kind === "open" ? "shell_open" : "shell_solid",
    shape: r.kind === "open" ? "plates do not meet" : (r.kept ? "kept as solid" : "not in the mesh"), at_mm: r.at_mm }));
}

/** One string for what a shell view shows: a later view that says more is drawn again. */
const meshAsSig = (s) => `${s.state}/${s.mesh_as || ""}/${(s.not_shelled || []).length}/${s.reason || ""}/${s.overlay ? 1 : 0}/${(s.elements || {}).value || ""}`;

/** SHSTAGE-8: A SHELL'S ELEMENTS, said on the shell line - "Elements Quads" - as the server starts them (the notes or
 *  settings when either named an element kind, else Quads). Information only (Areen, 17 Dec): another kind is asked
 *  for in the chat. `e` is the shell view's `elements`; nothing without it (a solid, or a shell that cannot be made). */
export function elementsHtml(e) {
  const opts = (e && e.options) || [];
  if (!opts.length) return "";
  const v = e.value || opts[0].key;
  const o = opts.find((x) => x.key === v) || opts[0];
  const from = e.from && e.from !== "default" && e.from_words ? ` (${e.from_words})` : "";
  return `<div class="fea-el" title="${attr(`${o.words || o.label}${from}`)}"><span class="fea-el-k">Elements</span><span class="fea-el-v">${esc(o.label)}</span></div>`;
}

/** Whether the choice draws the mid-surface: a shell (or a shell + solid confirmed before it left the stage). */
export const showsShell = (eff) => eff === "shell" || eff === "mixed";

/** What the part is meshed as, by the server's view: "shell", "solid" (a shell asked for that cannot be made),
 *  or "" with no view (a plain solid). */
export function effectiveMeshAs(s) {
  return (s && s.mesh_as) || "";
}

/** The shell fold's header line: how much of the part is a shell. */
function shellSummary(s) {
  if (!showsShell(effectiveMeshAs(s))) return "not possible · meshed solid";
  if (s.state === "measuring") return `<span class="gc-spin" aria-hidden="true"></span> ${s.surface ? "reading the surface…" : "making the mid-surface…"}`;
  const bodies = s.bodies || [];
  const solid = (s.not_shelled || []).filter((r) => r.kind === "solid" && r.id).length;
  const open = Number(s.open_edges) > 0 ? (s.not_shelled || []).filter((r) => r.kind === "open" && r.id).length || Number(s.open_edges) : 0;
  const bits = [];
  if (bodies.length > 1) {
    const sh = bodies.filter((b) => b.verdict !== "solid").length;
    bits.push(`${sh} of ${bodies.length} parts as shell`, `${bodies.length - sh} not in the mesh`);
  } else {
    const kept = (s.not_shelled || []).some((r) => r.kind === "solid" && r.id && r.kept);
    bits.push(solid ? `${plural(solid, "region")} ${kept ? "kept as solid" : "left out"}` : "whole part");
  }
  if (open) bits.push(`${open} open`);
  return esc(bits.join(" · "));
}

function meshAsBody(s) {
  const shell = showsShell(effectiveMeshAs(s));
  const measuring = shell && s.state === "measuring"
    ? `<div class="fea-line fea-muted fea-meshas-measuring"><span class="gc-spin" aria-hidden="true"></span> ${esc(s.measuring_words || "")}</div>` : "";
  const reason = s.reason ? `<div class="fea-line fea-muted fea-meshas-why">${esc(s.reason)}</div>` : "";
  const rows = shell ? (s.not_shelled || []).map((r) => r.id
    ? `<li class="fea-spot-row fea-shell-row ${attr(r.kind)}" data-spot="${attr(r.id)}" title="${attr(r.words)}"><span class="fea-spot-id">${esc(r.id)}</span><span>${esc(r.short || r.words)}</span></li>`
    : `<li class="fea-shell-head ${attr(r.kind)}" title="${attr(r.words)}">${esc(r.short || r.words)}</li>`).join("") : "";
  const nRows = shell ? (s.not_shelled || []).filter((r) => r.id).length : 0;
  const list = rows ? subFoldHtml("shell-not", `Not in the shell${nRows ? ` <span class="fea-spot-n">${nRows}</span>` : ""}`,
    `<ul class="fea-spots fea-shell-rows" aria-label="Not in the shell">${rows}</ul>`, "fea-shell-list") : "";
  const legend = shell && s.overlay ? `<div class="fea-shell-show">${shellLegendHtml(s)}</div>` : "";
  const said = shell && s.said_words ? ` <span class="fea-muted fea-meshas-said" title="${attr(s.said_words)}">· as you asked</span>` : "";
  const head = `<span class="fea-sec-t">Shell</span><span class="fea-sec-sum">${shellSummary(s)}</span>`;
  return secHtml(head,`<div class="fea-line fea-meshas-v"><b>${esc(s.label || "")}</b>${said}</div>
    ${measuring}${reason}${legend}${list}`, { cls: "fea-sec-shell", aside: shell ? elementsHtml(s.elements) : "" });
}

/** The shell fold for the panel; nothing without a `shell` view (a solid, as before shell existed). */
export function meshAsHtml(s) {
  if (!s) return "";
  return `<div class="fea-meshas" data-sig="${attr(meshAsSig(s))}">${meshAsBody(s)}</div>`;
}

/** The purpose tag beside the title: "FEA", "FEA · shell", "FEA · solid" (a shell asked for that cannot be made). */
function purposeTag(s) {
  const eff = effectiveMeshAs(s);
  return showsShell(eff) ? "FEA · shell" : s ? "FEA · solid" : "FEA";
}

/** THE SHELL CHECK LANDS AFTER THE PANEL WAS DRAWN (it takes minutes): the shell fold is drawn again in place (or
 *  added, for a shell asked for after the stage opened). True when it changed. */
export function followMeshAs(root, s, changed) {
  if (!root || !s) return false;
  let box = root.querySelector(".fea-meshas");
  const folds = openFolds(root);
  if (!box) {
    const at = root.querySelector(".fea-assembly") || root.querySelector(".fea-plan") || root.querySelector(".fea-blocked")
      || root.querySelector(".fea-end");
    if (!at) return false;
    at.insertAdjacentHTML("beforebegin", meshAsHtml(s));
    box = root.querySelector(".fea-meshas");
  } else if (box.dataset.sig === meshAsSig(s)) return false;
  else {
    box.dataset.sig = meshAsSig(s);
    box.innerHTML = meshAsBody(s);
    reopen(box, folds);
  }
  const tag = root.querySelector(".fea-tag");
  if (tag) tag.textContent = purposeTag(s);
  if (changed) changed(effectiveMeshAs(s));
  return true;
}

/* ======================================================================================
 * THE PANEL
 * ====================================================================================== */

/** The panel's title: the part's own name; for an assembly the file's (a part's name would read as the whole). A
    name the CAD writer gave when nobody named the part ("UNIDENTIFIED_PRODUCT", live run 4) is never the title: the
    file's name is, without its extension. */
function titleOf(f, p) {
  const file = realName(String(f.file_name || "").replace(/\.[A-Za-z0-9]{1,5}$/, ""));
  if (f.title) return realName(f.title) || file || "Your part";
  if (f.assembly || f.bodies > 1) return file || "Your part";
  return realName(p.part) || file || "Your part";
}


/** The panel's body for one check: `f` is the server's `fea` view, `p` the proposal (size, unit). Read only: facts,
 *  and a stop or a wait said in words. Nothing on it to press. */
export function feaPanelHtml(f, p) {
  const said = blockedText(f);
  const title = titleOf(f, p);
  return `<div class="v-row v-titlerow fea-head"><b class="v-title fea-title" title="${attr(title)}">${esc(title)}</b>
      <span class="fea-tag" title="Every face is kept as a named group, so you set the supports, loads and materials in your own solver.">${esc(purposeTag(f.shell))}</span></div>
    <div class="gc-form fea-form">
      <div class="fea-facts">
        <div class="rc-row"><div class="rc-k">Size</div><div class="rc-v fea-size">${sizeHtml(p)}</div></div>
        <div class="rc-row fea-unit-row"><div class="rc-k">Unit</div><div class="rc-v">${unitFactHtml(p)}</div></div>
        <div class="rc-row"><div class="rc-k">Parts</div><div class="rc-v fea-bodies">${esc(bodiesHtml(f))}</div></div>
        <div class="rc-row fea-clean-row"><div class="rc-k">Check</div><div class="rc-v">${cleanHtml(f)}</div></div>
        ${fileNotesHtml(f)}
        ${measureHtml(f.measure, p)}
      </div>
      ${meshAsHtml(f.shell)}
      ${assemblyHtml(f.assembly)}
      ${planHtml(f.plan, p)}
      ${said ? `<div class="fea-blocked${f.single_part_only ? "" : " fea-waiting"}" role="alert">${esc(said)}</div>` : ""}
      <div class="fea-end" hidden></div>
    </div>`;
}

/** The body the part's confirmation sends: the part as measured - its name, size, the unit it was read in and the
 *  scale - and which way is up. Every answer the panel once held (joins, gaps, the mesh size, a shell's elements, the
 *  repair choice) is left out: the server takes its own rule for each, and the user's words in the chat change it. */
export function readFeaForm(root, p) {
  const body = { part: p.part || "", size_mm: p.size_mm || null, unit: unitOf(p),
                 scale_to_m: p.scale_to_m == null ? null : Number(p.scale_to_m) };
  const upSel = root && root.closest ? root.closest(".gc-stage")?.querySelector(".v-up select") : null;
  const up = (upSel && upSel.value) || p.up_axis;
  if (up) body.up_axis = up;
  return body;
}

/** Wire the panel: the folds open on a click, the unit and sizes follow the unit in force. Returns `{goOn}`: sends the
 *  part's confirmation (the measured part, `readFeaForm`) - called by the stage when the part goes on by itself, never
 *  by a button - and runs `done()` once the server holds it; it throws when the server refused it. */
export function bindFeaPanel(root, f, p, { confirm, done }) {
  bindUnit(root, p);
  const form = root.querySelector(".fea-form") || root;
  // THE FOLDS, one listener for the form, so a fold drawn again later opens too: a fold's button, or a pair's line
  form.addEventListener("click", (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    let btn = t.closest(".fea-fold-btn");
    if (!btn) {
      const line = t.closest(".fea-pair-line");
      if (line) btn = line.querySelector(".fea-fold-btn");
    }
    if (!btn || !form.contains(btn)) return;
    const w = btn.closest("[data-fold]");
    if (w) setFold(w, !w.classList.contains("open"));
  });
  let sent = false;
  return {
    goOn: async () => {
      if (sent) return;
      await confirm(readFeaForm(form, p), "");
      sent = true;
      settlePlan(form);
      if (done) done();
    },
    sent: () => sent,
  };
}
