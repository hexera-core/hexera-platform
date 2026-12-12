// Responsibility: The "Your model" card on the FEA part's viewer (NOTE-spec1, NOTE-spec5): every requirement the user
// gave - said in words, clicked on the part or the card - and every default we propose, as ROWS grouped by what they
// are about (the whole model, a hole group, a body, several bodies, a face). Each row says what will be done, whether
// it is done as asked, the next best way (and why) or not possible yet (and why), and where it came from; most rows
// can be changed or removed in place (NOTE-spec3). Key rows first; proposed defaults, each part's own controls and the
// deck's lines under one "More" fold. Hovering a row points at its place on the part.
// Owns: the card's markup, its edits (sent to the server as paths and values) and the one card per session.
// Boundaries: reads and edits through api/endpoints only; it decides nothing - the server builds the rows from the
// spec and checks every edit, and the card draws what it answers. Plain words, no tool names.
import { editModelSpec, getModelSpec, readModelSpec } from "../api/endpoints.js";
import { esc, plainName } from "../core/format.js";

const attr = (s) => esc(s).replace(/"/g, "&quot;");

export const TREATMENTS = [["", "Auto"], ["shell", "Shell"], ["solid", "Solid"], ["solid_hex", "Solid (hex)"],
  ["leave_out", "Leave out"]];
export const MATERIALS = [["", "Material"], ["aluminium", "Aluminium"], ["steel", "Steel"],
  ["stainless_steel", "Stainless steel"], ["titanium", "Titanium"], ["copper", "Copper"], ["cfrp", "Carbon fibre"],
  ["plastic", "Plastic"]];
export const ORDERS = [["", "Order"], ["1", "1st"], ["2", "2nd"]];
const SHELL_KINDS = [["quads", "Quad shells"], ["triangles", "Triangle shells"]];
const EMPTY_HEAD = "Say what it is for, or set each part under More.";
const SOURCE = { said: "said", clicked: "set by you", proposed: "proposed" };
// NOTE-spec6 / P3 (11 Dec): an ask the user insisted on reads "said" like the rest - a red "stressed" beside it read
// as an error; how much it weighs only decides which of two rows wins (contracts/model_spec.fold)
const WEIGHT = { stressed: "said", stated: "said", passing: "in passing" };
const STATUS = { next_best: "Next best", not_possible: "Not possible yet" };

function options(list, value) {
  const v = value == null ? "" : String(value);
  const known = list.some(([k]) => k === v);
  const own = known ? "" : `<option value="${attr(v)}" selected>${esc(v)}</option>`;
  return own + list.map(([k, l]) => `<option value="${attr(k)}"${k === v ? " selected" : ""}>${esc(l)}</option>`).join("");
}

/** The control that changes one row in place, by what the row sets. */
function controlHtml(r) {
  const e = r.edit;
  if (!e) return "";
  const lab = `${r.target.name}: ${r.what}`;
  const sel = (list, v) => `<select class="ms-ctl gc-sel" aria-label="${attr(lab)}">${options(list, v)}</select>`;
  const num = (v) => `<input class="ms-ctl gc-num ms-num" type="number" min="0" step="0.1" inputmode="decimal"
      value="${v == null ? "" : attr(v)}" aria-label="${attr(lab + " (mm)")}">`;
  switch (e.kind) {
    case "treatment": return sel(TREATMENTS.slice(1), e.value);
    case "material": return sel(MATERIALS.slice(1), e.value);
    case "order": return sel(ORDERS.slice(1), e.value);
    case "shell_elements": return sel(SHELL_KINDS, e.value);
    case "thickness": case "size": return num(e.value);
    case "ways": return `<span class="ms-seg" role="radiogroup" aria-label="How it is held">
        <button type="button" class="ms-way${e.now === "centre" ? " on" : ""}" data-way="centre" aria-pressed="${e.now === "centre"}">One centre node</button>
        <button type="button" class="ms-way${e.now === "bolts" ? " on" : ""}" data-way="bolts" aria-pressed="${e.now === "bolts"}">At each bolt</button></span>`;
    default: return "";
  }
}

function rowHtml(r) {
  const st = STATUS[r.status];
  const why = st ? `<div class="ms-why"><b>${esc(st)}:</b> ${esc(r.why || "")}</div>` : "";
  const x = r.remove ? `<button type="button" class="ms-x" aria-label="Remove: ${attr(r.what)}" title="Remove">×</button>` : "";
  const ctl = controlHtml(r), kind = r.edit && r.edit.kind;
  // a choice is the row itself (its value shown in the box); a number sits beside the words; the two ways go below
  const inline = ctl && kind !== "ways";
  // (a row read from the user's words keeps their point as its words, the control beside it)
  const words = inline && !r.quote && !["thickness", "size", "order"].includes(kind)
    ? `<span class="ms-what ms-what-ctl" title="${attr(r.what)}">${ctl}</span>`
    : `<span class="ms-what">${esc(r.what)}</span>${inline ? ctl : ""}`;
  // NOTE-spec6: a row read from what the user gave says how much they weighed it, and shows their words on hover
  const tag = r.weight && r.source === "said" ? WEIGHT[r.weight] || "said" : SOURCE[r.source] || "";
  const quote = r.quote ? `<div class="ms-quote">“${esc(r.quote)}”${r.from ? ` <span>— ${esc(r.from)}</span>` : ""}</div>` : "";
  const tip = r.quote ? ` title="${attr(`“${r.quote}”${r.from ? ` — ${r.from}` : ""}`)}"` : "";
  const noted = r.status === "noted" ? `<span class="ms-noted">noted</span>` : "";
  return `<div class="ms-req ms-st-${attr(r.status)} ms-src-${attr(r.source)}${r.weight ? ` ms-w-${attr(r.weight)}` : ""}" data-row="${attr(r.id)}"${tip}>
      <div class="ms-line">${words}${noted}<span class="ms-tag">${esc(tag)}</span>${x}</div>
      ${ctl && !inline ? `<div class="ms-ctls">${ctl}</div>` : ""}${why}${quote}</div>`;
}

/** Rows grouped by what they are about, in the server's order. */
function groupsHtml(rows) {
  const groups = [];
  for (const r of rows) {
    const key = r.target.name;
    let g = groups.find((x) => x.key === key);
    if (!g) { g = { key, target: r.target, rows: [] }; groups.push(g); }
    g.rows.push(r);
  }
  // VER-mark24: an id-only name ("PART_1") is said as "Your part" (one) or "Part 1" (several)
  return groups.map((g) => `<div class="ms-group" data-row="${attr(g.rows[0].id)}">
      <div class="ms-gname">${esc(plainName(g.target.name, { alone: groups.length === 1 }))}</div>${g.rows.map(rowHtml).join("")}</div>`).join("");
}

function bodyHtml(b, _i, all) {
  const t = b.treatment || "";
  const label = (k) => attr(`${b.name || b.id}: ${k}`);
  return `<div class="ms-body" data-id="${attr(b.id)}">
      <div class="ms-name" title="${attr(b.id)}">${esc(plainName(b.name || b.id, { alone: !all || all.length === 1 }))}</div>
      <div class="ms-ctrls">
        <select class="ms-in gc-sel" data-k="treatment" aria-label="${label("mesh as")}">${options(TREATMENTS, t)}</select>
        ${t === "leave_out" ? "" : `<select class="ms-in gc-sel" data-k="material" aria-label="${label("material")}">${options(MATERIALS, b.material)}</select>`}
        ${t === "shell" ? `<label class="ms-wall"><input class="ms-in gc-num" data-k="thickness_mm" type="number" min="0" step="0.1"
            inputmode="decimal" placeholder="wall" title="Wall thickness, mm" value="${b.thickness_mm == null ? "" : attr(b.thickness_mm)}"
            aria-label="${label("wall thickness in mm")}"></label>` : ""}
        ${t === "leave_out" ? "" : `<select class="ms-in gc-sel" data-k="element_order" aria-label="${label("element order")}">${options(ORDERS, b.element_order)}</select>`}
      </div></div>`;
}

/** The card's markup for the server's view `v` ("" when there is nothing to show). */
export function modelCardHtml(v) {
  if (!v || (v.status !== "ready" && v.status !== "stale") || !((v.bodies || []).length || (v.rows || []).length)) return "";
  const rows = v.rows || [];
  const key = rows.filter((r) => r.key_row), more = rows.filter((r) => !r.key_row);
  const told = rows.some((r) => r.quote);
  const head = told ? "What you told us, and what we propose. Change any line."
    : v.said_anything ? "What you asked, and what we propose. Change any line." : EMPTY_HEAD;
  const passing = more.filter((r) => r.source !== "proposed"), proposed = more.filter((r) => r.source === "proposed");
  const parts = (v.bodies || []).length ? `<div class="ms-sub2">Each part</div><div class="ms-bodies">${v.bodies.map(bodyHtml).join("")}</div>` : "";
  const deck = (v.deck || []).length ? `<div class="ms-sub2">The solver file</div>
      <ul class="ms-list ms-deck">${v.deck.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : "";
  const n = more.length + (v.bodies || []).length;
  // the last resort (NOTE-spec6): the AI reading did not come through, so fixed word rules read the words - said plainly
  const simple = v.by === "rules"
    ?`<div class="ms-simple" role="note" title="${esc(v.by_why || "")}">Simple reading: the AI reading did not come through, so only plain word rules were used. Check each line.</div>` : "";
  return `<div class="ms-head"><b class="ms-title">Your model</b>${v.status === "stale" ? '<span class="ms-busy">Reading…</span>' : ""}</div>
    ${simple}<div class="ms-sub">${esc(head)}</div>
    ${groupsHtml(key)}
    <details class="ms-fold ms-more"><summary>More (${n})</summary>
      ${passing.length ? `<div class="ms-sub2">Mentioned in passing</div>${groupsHtml(passing)}` : ""}
      ${proposed.length ? `<div class="ms-sub2">Proposed</div>${groupsHtml(proposed)}` : ""}${parts}${deck}</details>
    <div class="ms-err" role="status" hidden></div>`;
}

/* THE CARD OF EACH SESSION: drawn on the part's viewer, redrawn whenever the server answers */
const cards = new Map();   // sessionId -> {el, view, busy, lit}

function draw(c) {
  const open = !!c.el.querySelector("details.ms-more[open]");
  const html = modelCardHtml(c.view);
  c.el.innerHTML = html;
  c.el.hidden = !html;
  if (open) { const d = c.el.querySelector("details.ms-more"); if (d) d.open = true; }
  if (c.lit) light(c, c.lit);
}

function light(c, pid) {
  c.lit = pid;
  const rows = (c.view && c.view.rows) || [];
  const on = new Set(rows.filter((r) => r.target.ids.includes(pid)).map((r) => r.id));
  c.el.querySelectorAll(".ms-req").forEach((el) => el.classList.toggle("lit", on.has(el.dataset.row)));
  c.el.querySelectorAll(".ms-body").forEach((r) => r.classList.toggle("lit", r.dataset.id === pid));
  const first = c.el.querySelector(".ms-req.lit") || c.el.querySelector(".ms-body.lit");
  if (first && first.scrollIntoView) first.scrollIntoView({ block: "nearest" });
}

/* NOTE-spec17: THE PLAN CARD FOLLOWS THE MODEL. The plan card was drawn before the words were read into the model, so
   "this one solid, everything else a shell" showed on this card and not on the plan until the page was loaded again.
   Whoever draws the plan asks to be told each time the model is read from new words or edited here. */
let changed = () => {};
export function onModelChanged(fn) { changed = typeof fn === "function" ? fn : () => {}; }
function tell(sessionId) { try { changed(sessionId); } catch (e) { console.warn("your model: the plan was not told", e && e.message); } }

async function send(sessionId, edits) {
  const c = cards.get(sessionId);
  if (!c || !edits.length) return;
  const err = c.el.querySelector(".ms-err");
  try {
    c.view = await editModelSpec(sessionId, edits);
    draw(c);
    tell(sessionId);
  } catch (e) {
    if (err) { err.hidden = false; err.textContent = (e && e.message) || "That change was not kept. Try again."; }
  }
}

const rowOf = (c, el) => {
  const box = el && el.closest ? el.closest("[data-row]") : null;
  return box && c.view ? (c.view.rows || []).find((r) => r.id === box.dataset.row) : null;
};

function valueOf(kind, raw) {
  if (raw === "") return null;
  if (kind === "thickness" || kind === "size" || kind === "order") return Number(raw);
  return raw;
}

/** NOTE-spec1: a row pointed at says where it is: the stage marks that place on the part. */
function point(r) {
  window.dispatchEvent(new CustomEvent("hexera:model-hover", {
    detail: r ? { ids: r.target.ids, name: r.target.name, at_mm: r.at_mm || null, boxes_mm: r.boxes_mm || [] }
      : { ids: [] } }));
}

function bind(sessionId, el) {
  el.addEventListener("change", (e) => {
    const t = e.target, c = cards.get(sessionId);
    if (!t || !t.classList || !c) return;
    if (t.classList.contains("ms-ctl")) {
      const r = rowOf(c, t);
      if (!r || !r.edit) return;
      const value = valueOf(r.edit.kind, t.value);
      if ((r.edit.kind === "thickness" || r.edit.kind === "size") && value != null && !(value > 0)) return;
      send(sessionId, (r.edit.paths || []).map((path) => ({ path, value })));
      return;
    }
    if (!t.classList.contains("ms-in")) return;
    const row = t.closest(".ms-body");
    if (!row) return;
    const k = t.dataset.k;
    let value = t.value === "" ? null : t.value;
    if (k === "thickness_mm" || k === "element_order") value = value == null ? null : Number(value);
    if (k === "thickness_mm" && value != null && !(value > 0)) return;
    send(sessionId, [{ path: `bodies.${row.dataset.id}.${k}`, value }]);
  });
  el.addEventListener("click", (e) => {
    const t = e.target && e.target.closest ? e.target.closest("button") : null;
    const c = cards.get(sessionId);
    if (!t || !c || !c.view) return;
    const r = rowOf(c, t);
    if (!r) return;
    if (t.classList.contains("ms-x") && r.remove) send(sessionId, r.remove.edits || []);
    else if (t.dataset.way && r.edit && r.edit.kind === "ways" && r.edit.now !== t.dataset.way) {
      send(sessionId, [{ path: "constraints", value: r.edit[t.dataset.way] }]);
    }
  });
  el.addEventListener("mouseover", (e) => {
    const c = cards.get(sessionId);
    const r = c ? rowOf(c, e.target) : null;
    if (r && r.id !== c.hover) { c.hover = r.id; point(r); }
  });
  el.addEventListener("mouseleave", () => { const c = cards.get(sessionId); if (c) c.hover = null; point(null); });
}

/** Put the card for `sessionId` in `el` (on the part's viewer) and draw what the server has. */
export function mountModelCard(sessionId, el) {
  if (!el) return null;
  const c = { el, view: null, busy: false, lit: null, hover: null };
  cards.set(sessionId, c);
  el.hidden = true;
  bind(sessionId, el);
  refreshModel(sessionId);
  return c;
}

/** Draw the card again: `read` reads the user's words into the model first (after a message, after Proceed).
 *  Resolves to the view (null when the card is not up or the server could not answer). */
export async function refreshModel(sessionId, { read = false } = {}) {
  const c = cards.get(sessionId);
  if (!c) return null;
  if (!c.el.isConnected) { cards.delete(sessionId); return null; }
  if (c.busy) return c.view;
  c.busy = true;
  try {
    c.view = await (read ? readModelSpec(sessionId) : getModelSpec(sessionId));
    draw(c);
    if (read) tell(sessionId);
    return c.view;
  } catch (e) {
    console.warn("your model: not drawn", e && e.message);
    return null;
  } finally { c.busy = false; }
}

/** The user said something: their words are read into the model; resolves to the one question to ask in the chat
 *  ("" when there is none, or it was asked before). */
export async function modelAfterWords(sessionId) {
  if (!cards.has(sessionId)) return "";
  const v = await refreshModel(sessionId, { read: true });
  return (v && v.ask) || "";
}

/** Whether the card still waits on the part's measurement or on a reading of newer words. */
export function modelWaits(sessionId) {
  const c = cards.get(sessionId);
  return !!(c && c.el.isConnected && (!c.view || c.view.status === "waiting" || c.view.status === "stale"));
}

/** A face picked on the part: the rows about its body are lit ("Part_3_Face_7" -> Part_3; a one-body part's
 *  "Face_2"). */
export function lightBodyOf(faceId) {
  const m = /^(Part_\d+)_Face_\d+$/.exec(String(faceId || ""));
  for (const c of cards.values()) {
    if (!c.el.isConnected || !c.view) continue;
    const pid = m ? m[1] : (c.view.bodies || []).length === 1 ? c.view.bodies[0].id : null;
    if (pid) light(c, pid);
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("hexera:face-picked", (e) => lightBodyOf(e.detail && e.detail.id));
}
