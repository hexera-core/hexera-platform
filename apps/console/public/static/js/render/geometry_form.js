// Responsibility: Build the geometry-check panel - what the file is, which way the fluid goes, and
// one editable row per numbered opening - and read the answer back out of it.
// Boundaries: markup and a reading of it. It fetches nothing, draws no scene, and decides nothing
// about what is right. Areen, 17 Dec: the panel has NO Proceed or confirm - the stage sends the facts
// on its own and every later change as an amendment; the chat's plan bar is the only Proceed. The CFD
// set-up stays the user's to change here: opening names, roles, add/remove, the flow direction, the
// far field and the ground. The unit is a fact; the chat changes it.
import { esc, realName } from "../core/format.js";

/* the two prefixes the conversation carries for the intake's sake; people see the words after them */
export const DRAWING_MARK = "GEOMETRY CHECK (drawing your part):";
export const CONFIRMED_MARK = "GEOMETRY CHECK (confirmed by the user):";
/* how a whole thermal model's declaration begins after the mark (application/geometry_confirmation
   THERMAL_LEAD): it was confirmed on the thermal model panel, not on a picture */
export const THERMAL_LEAD = "the thermal model";
/* how an FEA part's declaration begins after the mark (application/geometry_confirmation FEA_LEAD):
   it was confirmed on the FEA stage, with no fluid, openings or flow */
export const FEA_LEAD = "a solid part for structural analysis (FEA)";

/** A stored message as a person should read it: the marks the intake reads are taken off - and,
    for a thermal model, the intake's own enum words (input_kind, mesh_fidelity) too. `mark`: the mark the server
    already took off the text (the history's `check_mark`, contracts/user_notes.for_browser) - a confirmed check's
    declaration is read as one all the same, its first letter as the declaration has it. */
export function displayText(text, mark = "") {
  let t = String(text == null ? "" : text);
  if (mark === "confirmed" && !t.startsWith(CONFIRMED_MARK)) t = `${CONFIRMED_MARK} ${t.charAt(0).toLowerCase()}${t.slice(1)}`;
  if (t.startsWith(DRAWING_MARK)) { const r = t.slice(DRAWING_MARK.length).trim(); return r.charAt(0).toUpperCase() + r.slice(1); }
  if (t.startsWith(CONFIRMED_MARK)) {
    const r = t.slice(CONFIRMED_MARK.length).trim();
    if (r.startsWith(THERMAL_LEAD + " ") || r === THERMAL_LEAD)
      return "Confirmed on the thermal model panel: " + r.slice(THERMAL_LEAD.length).trim()
        .replace(/, input_kind [a-z-]+/g, "").replace(/ \(mesh_fidelity [a-z]+\)/g, "");
    if (r.startsWith(FEA_LEAD))
      return feaConfirmedCard(r) || "Confirmed on the stage: " + r.replace(/, input_kind solid-body:/, ":");
    return flowConfirmedCard(r);
  }
  return t;
}

/** A FLOW PART CONFIRMED ON THE PICTURE, as a person reads it: a title and a few short lines (its size, how
 *  the fluid goes, the ground or the openings), never the declaration the intake reads (application/
 *  geometry_confirmation.confirmation_message) with its input_kind and far-field margins. */
export function flowConfirmedCard(r) {
  const head = r.match(/^the file is (.+?), input_kind [a-z-]+; the fluid flows (around|through) it\./);
  let name = "";
  // VER-mark24: the file's part name only when it is a real name - never "Confirmed: ID_1"
  if (head) { const m = head[1].match(/\(([^()]*)\)$/); if (m) name = realName(m[1]); }
  const lines = [];
  const size = r.match(/Part size: (\d+) x (\d+) x (\d+) mm/);
  const unit = (r.match(/The file is in ([a-z]+)/) || [])[1];
  if (size) lines.push(`- ${size[1]} × ${size[2]} × ${size[3]} mm${unit && unit !== "millimetres" ? ` (file in ${unit})` : ""}`);
  const around = head ? head[2] === "around" : /No openings: the fluid flows around/.test(r);
  if (around) {
    const axis = (r.match(/The fluid travels along ([+-][xyz])/) || [])[1];
    lines.push(`- Flow around it${axis ? `, along ${axis}` : ""}`);
    if (/The part stands on the ground/.test(r)) lines.push("- On the ground");
    else if (/free in the flow/.test(r)) lines.push("- Free in the air, no ground");
  } else {
    lines.push("- Flow through it");
    const ports = (r.match(/Openings: (.*?)\.(?: [A-Z]|$)/) || [])[1];
    if (ports) {
      const by = { inlet: [], outlet: [] };
      ports.split("; ").forEach((row) => {
        const m = row.match(/^(.+?) \((inlet|outlet)\)/);
        if (m) by[m[2]].push(m[1]);
      });
      const bits = [];
      if (by.inlet.length) bits.push(`In: ${by.inlet.join(", ")}`);
      if (by.outlet.length) bits.push(`Out: ${by.outlet.join(", ")}`);
      if (bits.length) lines.push(`- ${bits.join(" · ")}`);
    } else if (/No openings were confirmed/.test(r)) {
      lines.push("- No openings marked yet");
    }
    const regions = (r.match(/Its (\d+) regions/) || [])[1];
    if (regions) lines.push(`- ${regions} regions, each its own`);
  }
  const renamed = (r.match(/so (opening \d+ is called [^;]+(?:, opening \d+ is called [^;]+)*);/) || [])[1];
  if (renamed) lines.push(`- Renamed to keep names apart: ${renamed}`);
  return `**✓ Confirmed${name ? `: ${name}` : ""}**${lines.length ? "\n" + lines.join("\n") : ""}`;
}

/** AN FEA PART CONFIRMED ON THE STAGE, as a person reads it: a title and a few short lines (what it is meshed
 *  as, its size, its parts and joins, the clean check), never the paragraph the intake reads. The words come
 *  from the declaration itself (application/geometry_confirmation.fea_confirmation_message); "" when its size
 *  cannot be found, so the caller shows the declaration whole. */
export function feaConfirmedCard(r) {
  const size = r.match(/Part size: (\d+) x (\d+) x (\d+) mm/);
  if (!size) return "";
  const afterLead = r.slice(FEA_LEAD.length);
  const cut = afterLead.indexOf(", input_kind");
  const nameRaw = (cut > 0 ? afterLead.slice(0, cut) : "").trim();
  const name = nameRaw.startsWith("(") && nameRaw.endsWith(")") ? realName(nameRaw.slice(1, -1)) : "";
  const as = /Meshed as: shell where thin/.test(r) ? "shell where thin, solid where thick"
    : /Meshed as: a shell/.test(r) ? "shell (mid-surface, plate elements)" : "solid";
  const unit = (r.match(/The file is in ([a-z]+)/) || [])[1];
  const lines = [`- **FEA** · ${as} mesh`,
    `- ${size[1]} × ${size[2]} × ${size[3]} mm${unit && unit !== "millimetres" ? ` (file in ${unit})` : ""}`];
  const bodies = Number((r.match(/(\d+) bodies\./) || [])[1]) || 0;
  const apart = /Parts connected: not joined/.test(r);
  const conn = apart ? "not touching - not joined"
    : { bonded: "bonded where they touch", contact: "contact where they touch" }[
      (r.match(/Parts connected: (bonded|contact)/) || [])[1]];
  const joints = (r.match(/Where the parts meet: (\d+) joints?/) || [])[1];
  if (bodies > 1 || conn) {
    const bits = [`${bodies || "Several"} parts`];
    if (conn) bits.push(conn);
    if (joints) bits.push(`${joints} joint${joints === "1" ? "" : "s"}`);
    lines.push(`- ${bits.join(" · ")}`);
  }
  const clean = (r.match(/Clean check: ([^.]*)/) || [])[1] || "";
  // THE STAGE'S OWN VERDICT, never a guess: clean, not checked (a check that did not run is no "not clean"),
  // a surface (its open edges are what make it one), else not clean - the server leads with the stage's line
  if (clean) lines.push(/^the geometry is clean/i.test(clean) ? "- ✓ Geometry clean"
    : /^(not checked|the clean check did not run|the geometry was not checked)/i.test(clean) ? "- Not checked"
    : /^the file is a surface/i.test(clean) ? "- A surface, meshed as a shell"
    : "- ⚠ Not clean - we'll still try");
  lines.push("- Every face kept as a named group: set loads and supports in your solver");
  return `**✓ Confirmed${name ? `: ${name}` : ""}**\n${lines.join("\n")}`;
}

/** A reason the check gives in lower case ("the file declares ...") as a sentence on the stage. */
export function sentence(text) {
  const t = String(text == null ? "" : text).trim().replace(/\.+$/, "");
  return t ? t.charAt(0).toUpperCase() + t.slice(1) + "." : "";
}

export const KIND = [["body-surface", "hollow wall, fluid inside"],
                     ["fluid-domain", "fluid volume"],
                     ["solid-body", "solid body"],
                     ["solid-assembly", "assembly of solids"]];
/* LOOSE-2 (the yacht, 11 Dec: "File: solid body" on a model whose faces are 99% in no solid): a body the fluid flows
   around that is mostly loose surfaces is called that */
export function kindWords(p) {
  const lf = (p && p.loose_faces) || {};
  const mostly = Number(lf.faces) > 0 && Number(lf.loose) / Number(lf.faces) > 0.5;
  return mostly ? KIND.map(([k, l]) => [k, k === "solid-body" ? "loose surfaces" : l]) : KIND;
}
export const ROLES = [["inlet", "inlet"], ["outlet", "outlet"], ["not_an_opening", "not an opening"]];
export const AXES = [["+x", "+x"], ["-x", "-x"], ["+y", "+y"], ["-y", "-y"], ["+z", "+z"], ["-z", "-z"],
                     ["unknown", "not sure"]];
const EXTENTS = [["upstream", "upstream"], ["downstream", "downstream"], ["lateral", "to each side"],
                 ["vertical", "above"]];
// the far-field boxes' own labels, one word each
const SHORT_EXTENT = { upstream: "ahead", downstream: "behind", lateral: "sides", vertical: "above" };
/* how the check's direction note begins (application/geometry_check.direction_note): the form's
   "Flow along" row says the same with its "check" tag, so the panel leaves the note out */
const DIRECTION_NOTE_LEAD = "The flow is proposed along";
/** One short muted tag beside a control - "check" where the user must look - never a sentence. */
const tag = (t, cls = "") => `<span class="gc-guess${cls ? " " + cls : ""}">${esc(t)}</span>`;
// a blank box is a box the user has not answered, never a zero
const num = (v, d) => (v == null || v === "" || isNaN(v)) ? d : Number(v);

/* THE NUMBERS ON THE FORM ARE THE FILE'S OWN. The check reads them under a declared or assumed
   unit (`scale_to_m`, metres per file unit) and serves them as millimetres of that reading; here
   they are shown as the file wrote them, with the unit the user has chosen beside every one, so
   "117" is 117 mm or 117 m as the unit box says - and a blade drawn in metres but read as
   millimetres is corrected where the sizes are, not discovered after the run. The server
   re-reads every length in the unit that stands when the form is confirmed. */
export const UNITS = [["mm", "millimetres"], ["cm", "centimetres"], ["m", "metres"], ["in", "inches"]];
const SCALE = { mm: 0.001, cm: 0.01, m: 1.0, in: 0.0254 };
const raw = (v, p) => v * (0.001 / ((p && p.scale_to_m) || 0.001));
function fmt3(v) { const a = Math.abs(v); return a >= 100 ? String(Math.round(v)) : a === 0 ? "0" : String(Number(v.toPrecision(3))); }
// a length typed in the file's units, back in the reading's millimetres
const typed = (v, p) => v * (((p && p.scale_to_m) || 0.001) / 0.001);
const exact = (v) => String(Number(v.toFixed(6)));
export const shown = (v, p) => (v == null || isNaN(v)) ? "?" : fmt3(raw(v, p));
export const unitOf = (p) => (p && SCALE[p.unit] ? p.unit : "mm");
const sym = (p) => `<span class="gc-u">${unitOf(p)}</span>`;
/** A length a person can picture, from metres: 2.66 cm, 1.05 m, 117 m, 1.05 km. */
export function lengthWords(metres) {
  let v, u;
  if (metres >= 1000) { v = metres / 1000; u = "km"; } else if (metres >= 1) { v = metres; u = "m"; }
  else if (metres >= 0.01) { v = metres * 100; u = "cm"; } else { v = metres * 1000; u = "mm"; }
  return `${fmt3(v)} ${u}`;
}
const UNIT_WORDS = Object.fromEntries(UNITS);
/** The other reading the server proposes, while it still stands: the part is implausible in the
 *  unit in effect ("117 mm" for a wind turbine blade) and the user has not picked a unit yet. */
export function unitChoiceNeeded(p) {
  const s = p && p.unit_suggestion;
  return !!(s && SCALE[s.unit] && !p.unit_fixed && !p.unit_touched && p.unit_basis !== "user_confirmed" && s.unit !== unitOf(p));
}
/** What the unit row says beside the box: on whose word the unit is, and how long the part then
 *  is - and, when the size makes that unit doubtful, how long it would be in the other one. A unit
 *  the upload's converter fixed (an ECXML model's millimetres) says so, and is never doubted. */
export function unitHint(p) {
  // ONE SHORT TAG, never a sentence: the part's size in words is in the panel's header, and the two
  // readings to pick from are buttons beside the box
  // UNITS AS A FACT (17 Dec): on whose word the unit is - the file's, the user's, or a guess (said as one)
  if (p.unit_fixed) return "set by the file";
  if (unitChoiceNeeded(p)) return "guessed: the size makes it doubtful";
  if (p.unit_basis === "file_declared") return "stated by the file";
  if (p.unit_basis === "user_confirmed" || p.unit_basis === "chosen") return "as you said";
  return "guessed: the file has no units";
}
/** Whether the unit hint asks the user to look (a guessed or doubtful unit). */
const unitNeedsLook = (p) => !p.unit_fixed && (unitChoiceNeeded(p)
  || !["file_declared", "user_confirmed", "chosen"].includes(p.unit_basis));

/** The part's size as a person reads it, in one sensible unit under the unit in effect:
 *  "182 × 182 × 25 mm", "1.05 × 0.43 × 0.34 m". "" with no size. */
export function sizeWords(p) {
  const metres = (p && p.size_mm || []).map((v) => raw(Number(v), p) * SCALE[unitOf(p)]);
  if (metres.length !== 3 || !metres.every((v) => Number.isFinite(v))) return "";
  const longest = Math.max(...metres.map(Math.abs));
  const [k, u] = longest >= 1000 ? [0.001, "km"] : longest >= 1 ? [1, "m"] : [1000, "mm"];
  const one = (v) => { const x = v * k; return Math.abs(x) >= 10 ? String(Math.round(x)) : fmt3(x); };
  return `${metres.map(one).join(" × ")} ${u}`;
}
/** The part's length under one unit: the server's words for the two readings it compared ("117 mm",
 *  "117 m"), else this form's own. */
function readingOf(p, unit) {
  const said = p.unit_suggestion && p.unit_suggestion.sizes && p.unit_suggestion.sizes[unit];
  if (said) return said;
  const longest = Math.max(0, ...(p.size_mm || []).map((v) => raw(v, p)));
  return lengthWords(longest * (SCALE[unit] || 0));
}
/* a name lands inside a double-quoted attribute; `esc` covers text, this covers the quote too,
   so a model-given label like 2" inlet neither ends the value early nor smuggles markup in */
export const attr = (v) => esc(v).replace(/"/g, "&quot;");

/** THE UNIT AS A FACT: the unit in effect, on whose word, and - when the part's size makes it doubtful - the
 *  other reading as information ("or 300 m long, if the file is in metres"). The run goes on with the unit in
 *  effect; a word in the chat changes it. */
function sel(cls, opts, cur, disabled) {
  return `<select class="${cls}"${disabled ? " disabled" : ""}>${opts.map(([v, l]) =>
    `<option value="${v}"${cur === v ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
}

export function unitFactHtml(p) {
  const hint = unitHint(p);
  const s = p.unit_suggestion || {};
  const other = unitChoiceNeeded(p)
    ? `<span class="gc-unit-other">${esc(readingOf(p, unitOf(p)))} long, or ${esc(readingOf(p, s.unit))} if the file is in ${esc(UNIT_WORDS[s.unit])}: say so in the chat</span>`
    : "";
  // "Read as millimetres · 120 × 60 × 38 mm": the unit in force and the part's size read in it (inches add the metric
  // size), then on whose word - a guess said as one. A word in the chat changes it, sizes and all, before the run.
  const dims = (p.size_mm || []).map((v) => Number(v));
  const read = dims.length === 3 && dims.every((v) => Number.isFinite(v))
    ? `${dims.map((v) => fmt3(raw(v, p))).join(" × ")} ${unitOf(p)}${unitOf(p) === "in" && sizeWords(p) ? ` (${sizeWords(p)})` : ""}` : "";
  return `<span class="gc-unit-fact">Read as <span class="gc-unit-v">${esc(UNIT_WORDS[unitOf(p)])}</span>${
    read ? ` · <span class="gc-unit-size">${esc(read)}</span>` : ""}${
    hint ? `<span class="gc-unit-hint"${unitNeedsLook(p) ? ' data-check="1"' : ""}>${esc(hint)}</span>` : ""}${other}</span>`;
}

/** One row of the openings table. An opening the user added off any measured face has no size
 *  yet: its size cell is a box to type the diameter into. */
export function rowHtml(o, p) {
  const id = Number(o.id);
  const size = o.shape === "unknown"
    ? `<input class="gc-num gc-dia" type="number" min="0" step="any" placeholder="${unitOf(p)} across" aria-label="diameter of opening ${id}">`
    : o.shape === "circle" ? `${esc(shown(o.diameter_mm, p))} ${sym(p)} across` : `${esc(shown(o.width_mm, p))} x ${esc(shown(o.height_mm, p))} ${sym(p)}`;
  const at = (o.centroid_mm || []).map((v) => shown(v, p)).join(", ");
  // NOT AN OPENING IS NOT SHOWN (Areen, 11 Dec): its row stays, hidden, so the confirm still sends it as it was
  return `<tr data-id="${id}"${o.added ? ' data-added="1"' : ""}${o.role === CLOSED ? " hidden" : ""}><td class="gc-n" title="opening ${id}"><span class="gc-badge">${id}</span></td>
      <td><input class="gc-name" value="${attr(o.name || "")}" maxlength="40" aria-label="name of opening ${id}"></td>
      <td>${sel("gc-role", ROLES, o.role)}${o.role_reason && o.role_reason.guess ? `<span class="gc-guess" title="${attr(o.role_reason.reason || "")}">a guess - check it</span>` : ""}</td>
      <td class="gc-dim">${size}</td><td class="gc-dim gc-pos">(${esc(at)}) ${sym(p)}</td>
      <td class="gc-conf" title="how sure the check is">${o.added ? "you" : Math.round((o.confidence || 0) * 100) + "%"}</td>
      <td class="gc-del"><button class="gc-x" type="button" title="remove this opening" aria-label="remove opening ${id}"><span class="gc-x-i" aria-hidden="true">×</span><span class="gc-x-w">Remove</span></button></td></tr>`;
}

/* A HOLE THAT IS NOT AN OPENING IS NOT MARKED (Areen, 11 Dec: "if its not an opening it shudnt be marked"). An
   opening the check (or the user's Remove) calls "not an opening" has no sticker and no line - its row stays in the
   form, hidden, so the confirm sends it as before - and "Add an opening" on that hole brings it back. */
export const CLOSED = "not_an_opening";
const closedWords = (n, none) => (none ? `No openings yet: ${n} hole${n === 1 ? " is" : "s are"} treated as closed.`
  : `${n} other hole${n === 1 ? " is" : "s are"} treated as closed.`) + " Add an opening to change one.";

/** Hide the rows that are not openings, and say how many are shown and how many holes are treated as closed. Call
 *  after the form is drawn and whenever a role or a row changes. Returns the number of openings shown. */
export function followOpenings(root) {
  const trs = [...root.querySelectorAll(".gc-table tbody tr")];
  let n = 0;
  trs.forEach((tr) => {
    const off = (tr.querySelector(".gc-role") || {}).value === CLOSED;
    if (tr.hidden !== off) tr.hidden = off;
    if (!off) n += 1;
  });
  const head = root.querySelector(".gc-open-n"); if (head) head.textContent = String(n);
  const note = root.querySelector(".gc-closed-note");
  if (note) {
    const k = trs.length - n, words = k ? closedWords(k, n === 0) : "";
    if (note.textContent !== words) note.textContent = words;
    note.hidden = !k;
  }
  return n;
}

/** The openings table's header row - one copy, for the form and for the first opening added. */
export function tableHead() {
  return `<thead><tr><th>#</th><th>Name</th><th>Role</th><th>Size</th><th class="gc-pos">Position</th><th>Sure</th><th></th></tr></thead>`;
}

/** THE LEAKS (INS-8): the gaps the check found in the surface, each with its width and place, and
 *  the one switch that closes every one up to the size beside it - for the mesh only, never in the
 *  file. On by default at the check's own size; the user can switch it off or change the size. */
export function leaksHtml(p) {
  const lk = p && p.leaks;
  if (!lk || !Number(lk.found)) return "";
  const shown = (lk.leaks || []).slice(0, 5);
  const at = (x) => (x.at_mm || []).map((v) => fmt3(raw(Number(v), p))).join(", ");
  const rows = shown.map((x) => `${fmt3(raw(num(x.width_mm, 0), p))} ${unitOf(p)} wide at (${at(x)})`).join("; ");
  const more = Number(lk.found) > shown.length ? `; and ${Number(lk.found) - shown.length} more` : "";
  const n = Number(lk.found);
  return `<div class="rc-row gc-leaks"><div class="rc-k">Leaks</div><div class="rc-v">
      <label><input class="gc-leak-on" type="checkbox" checked> close every leak up to</label>
      <input class="gc-num gc-leak-size" type="number" min="0" step="any" value="${exact(raw(num(lk.close_up_to_mm, 0), p))}" aria-label="the widest leak to close"> ${sym(p)}
      <div class="gc-note">${esc(`${n} leak${n === 1 ? "" : "s"} in the surface: ${rows}${more}. They are closed for the mesh only; your file is not changed.`)}</div>
    </div></div>`;
}

/** The leak size the form holds, in the reading's millimetres: 0 when switched off, undefined when
 *  the check found no leaks (the server then takes nothing). */
export function readLeaks(root, p) {
  const on = root.querySelector(".gc-leak-on"), size = root.querySelector(".gc-leak-size");
  if (!on || !size) return undefined;
  return on.checked ? Math.max(0, typed(num(size.value, 0), p)) : 0;
}

/** A PERFORATED PLATE OR A GRILLE (INS-23): the check proposes the plate's two sides (or one lid over the
 *  grille) as the openings and asks, in one line with three answers, whether the flow goes through the holes.
 *  The stage swaps the openings for the answer (geometry_stage: bindPerforated). */
export function perforatedHtml(p) {
  const pf = p && p.perforated;
  if (!pf || !pf.question) return "";
  const k = Number(p.perforated_answer || 0);
  const opts = (pf.answers || []).map((a, i) =>
    `<label><input class="gc-perf-a" type="radio" name="gc-perf" value="${i}"${i === k ? " checked" : ""}> ${esc(a)}</label>`).join(" ");
  return `<div class="rc-row gc-perf"><div class="rc-k">Holes</div><div class="rc-v"><div class="gc-note">${esc(pf.question)}</div>${opts}</div></div>`;
}

/** A FILE READ AS THE AIR AROUND A PART (AIR-tmp4): the line that says so, the question when the reading is not
 *  sure, and two answers - mesh the part inside it (checked) or mesh the file as it is. */
export function airRegionHtml(p) {
  const a = p && p.air_region;
  if (!a || !a.line) return "";
  const opts = (a.answers || []).map((t, i) =>
    `<label><input class="gc-air-a" type="radio" name="gc-air" value="${i}"${i === 0 ? " checked" : ""}> ${esc(t)}</label>`).join(" ");
  const ask = a.question ? `<div class="gc-ask">${esc(a.question)}</div>` : "";
  return `<div class="rc-row gc-air"><div class="rc-k">Air region</div><div class="rc-v">${ask}<div class="gc-note">${esc(a.line)}</div>${opts}</div></div>`;
}

/** The form for one proposal: the kind and flow selects, the openings table, the notes, and the
 *  one action. Every row carries its opening id so the reader can find it again. */
export function formHtml(p) {
  const rows = (p.openings || []).map((o) => rowHtml(o, p)).join("");
  const closed = (p.openings || []).filter((o) => o.role === CLOSED).length;
  const shownOpenings = (p.openings || []).length - closed;
  // the direction's own note says what the "Flow along" row and its "check" tag already say
  const notes = (p.notes || []).filter((n) => !String(n).startsWith(DIRECTION_NOTE_LEAD))
    .map((n) => `<div class="gc-note">${esc(n)}</div>`).join("");
  const ext = p.extents || {};
  const row = (k, v) => `<div class="rc-row"><div class="rc-k">${k}</div><div class="rc-v">${v}</div></div>`;
  // A BODY IN A FLOW: which way the fluid travels, the part's length along it, how far the far
  // field reaches in those lengths, and whether it stands on the ground. Shown only when the
  // flow is around the part; the openings table only when it is through. One label and one
  // control a row; a short "check" tag only where the user must look.
  const external = `<div class="gc-ext"${p.flow === "external" ? "" : " hidden"}>
      ${setupHtml(p)}
      ${row("Flow along", `${sel("gc-sel gc-axis", AXES, p.flow_axis || "unknown")}${p.flow_axis_guessed || p.flow_axis_check ? tag("check") : ""}`)}
      ${row("Ref. length", `<input class="gc-num gc-ref" type="number" min="0" step="any" value="${p.reference_length_mm == null ? 0 : exact(raw(num(p.reference_length_mm, 0), p))}" aria-label="reference length along the flow"> ${sym(p)}`)}
      <div class="rc-row"><div class="rc-k" title="in part lengths">Far field</div><div class="rc-v gc-extents">${EXTENTS.map(([k, l]) =>
        `<label>${esc(SHORT_EXTENT[k])}<input class="gc-num gc-ext-${k}" data-k="${k}" type="number" min="0.5" step="0.5" value="${num(ext[k], 5)}" aria-label="${attr(l)}, in part lengths"></label>`).join("")}</div></div>
      ${row("On the ground", `<input class="gc-ground" type="checkbox"${p.grounded ? " checked" : ""} aria-label="the part stands on the ground">`)}
      ${p.yaw_deg != null && !isNaN(p.yaw_deg) ? row("Yaw", `${esc(String(Number(p.yaw_deg)))}° ${tag("set in your solver", "gc-muted")}`) : ""}
    </div>`;
  return `${row("File", sel("gc-sel gc-kind", kindWords(p), p.input_kind))}
    ${row("Unit", unitFactHtml(p))}
    ${row("Flow", sel("gc-sel gc-flow", [["internal", "through the part"], ["external", "around the part"]], p.flow))}
    ${perforatedHtml(p)}
    ${airRegionHtml(p)}
    <div class="gc-int"${p.flow === "external" ? " hidden" : ""}>
    ${p.openings_reason ? `<div class="gc-note gc-why">${esc(sentence(p.openings_reason))}</div>` : ""}
    ${p.part_doubt ? `<div class="gc-ask gc-doubt">${esc(p.part_doubt)}</div>` : ""}
    ${p.roles_question && rows ? `<div class="gc-ask gc-roles-ask">${esc(p.roles_question)}</div>` : ""}
    ${rows ? `<div class="fea-sub-h gc-open-h">Openings <span class="fea-spot-n gc-open-n">${shownOpenings}</span></div>
      <table class="gc-table">${tableHead()}<tbody>${rows}</tbody></table>
      <div class="gc-closed-note"${closed ? "" : " hidden"}>${closed ? esc(closedWords(closed, !shownOpenings)) : ""}</div>`
           : `<div class="gc-note">No openings found. Add one below if the fluid flows through this part.</div>`}
    ${p.fitting_note ? `<div class="gc-note gc-fitting">${esc(p.fitting_note)}</div>` : ""}
    <div class="gc-tools"><button class="gc-add v-btn" type="button">Add an opening</button><span class="gc-tools-hint">then click the part where it is</span></div>
    ${leaksHtml(p)}
    </div>
    ${external}
    ${notes}
    <div class="gc-hint" aria-live="polite"></div>`;
}

/** What the user confirmed, read from a rendered form: the body the confirm endpoint takes. A
 *  flow around the part has no openings whatever the table says. */
/** Show the part of the form that applies to the chosen flow, and keep it so as the user
 *  changes the select. Call once after the form is in the document. */
export function applyFlow(root) {
  const flowSel = root.querySelector(".gc-flow");
  if (!flowSel) return;
  const show = () => {
    const ext = flowSel.value === "external";
    root.querySelectorAll(".gc-int").forEach((el) => { el.hidden = ext; });
    root.querySelectorAll(".gc-ext").forEach((el) => { el.hidden = !ext; });
  };
  flowSel.addEventListener("change", show);
  show();
}

/** Keep every size on the panel in step with the unit in effect, and say what the part then is. */
function showUnit(root, p) {
  root.querySelectorAll(".gc-u").forEach((el) => { el.textContent = unitOf(p); });
  root.querySelectorAll(".gc-unit-fact").forEach((el) => {
    const box = document.createElement("span"); box.innerHTML = unitFactHtml(p);
    if (box.firstElementChild && el.outerHTML !== box.innerHTML) el.replaceWith(box.firstElementChild);
  });
  // the header's size in words follows the unit: the same numbers, read in the unit now in effect
  root.querySelectorAll(".gc-size").forEach((el) => { el.textContent = sizeWords(p); });
}
/** Draw the unit as it stands. Call once after the panel is in the document. */
export function bindUnit(root, p) { showUnit(root, p); }

/** A unit settled elsewhere - the chat - reaches the panel. */
export function followUnit(root, p, unit, basis) {
  if (!unit || !SCALE[unit] || p.unit_fixed) return;
  // the same unit, now on the user's word, is said so ("as you said" where it read "guessed")
  if (unit === p.unit && (!basis || basis === p.unit_basis)) return;
  p.unit = unit; p.unit_basis = basis || "user_confirmed";
  showUnit(root, p);
}

/** The other reading, as the server now proposes it (the user's words arrived, the naming
 *  answered, or the unit was settled and there is none) - redrawn on the unit row only. */
export function followSuggestion(root, p, suggestion) {
  const next = suggestion || null, was = p.unit_suggestion || null;
  if (JSON.stringify(next) === JSON.stringify(was)) return;
  p.unit_suggestion = next;
  showUnit(root, p);
}

/** The part's length along a flow axis ("+x", "-y", ...), in the reading's millimetres, from the
 *  proposal's size; null for "not sure" or a part with no size. */
export function extentAlong(p, axis) {
  const k = { x: 0, y: 1, z: 2 }[String(axis || "").slice(-1)];
  const s = p && p.size_mm;
  if (k === undefined || !/^[+-][xyz]$/.test(String(axis)) || !s || s.length !== 3) return null;
  const v = Number(s[k]);
  return v > 0 ? v : null;
}

/* THE REFERENCE LENGTH FOLLOWS THE FLOW AXIS. The check fills it with the part's length along the
   axis it guessed; when that guess is wrong and the user turns the axis, the old length must not
   stay behind - the far field is sized in reference lengths, so the NASA CRM read along its span
   got a box half the size, with nothing on the form to say so. It follows the axis until the user
   types a length of their own, which is theirs from then on (a blank box follows again). A turn
   along the same line (+x to -x) is the same length and leaves the box as it stands. */

/** Turn the form to a flow axis as the select does: the axis is the user's, and an untyped
 *  reference length becomes the part's length along it. */
export function followAxis(root, p, axis) {
  const axisEl = root.querySelector(".gc-axis"), refEl = root.querySelector(".gc-ref");
  if (axisEl && axisEl.value !== axis) axisEl.value = axis;
  const was = String(p.flow_axis || "");
  p.flow_axis = axis; p.flow_axis_guessed = false; p.flow_axis_touched = true;
  if (p.reference_length_typed || was.slice(-1) === String(axis).slice(-1)) return;
  const along = extentAlong(p, axis);
  if (along === null) return;                  // "not sure" keeps the length that stands
  p.reference_length_mm = along;
  if (refEl) refEl.value = exact(raw(along, p));
}

/* THE SET-UP IS THE FORM ITSELF (SETUP-5, cleaned 5 Dec). The server's plain lines ("Air flows along
   ...", "In free air", "Far field: ...") and its direction question only repeated the rows below them -
   "Flow along" with its "check" tag, the far-field boxes, the ground box - so the panel draws neither.
   What stays is a disagreement in the user's own words (`setup_conflicts`: "along +z, but the part is
   on the ground"), which no row can show: one short line, kept until the words are settled. */
export function setupHtml(p) {
  const ask = p && (p.setup_conflicts || []).length && p.setup_question;
  return ask ? `<div class="gc-ask">${esc(p.setup_question)}</div>` : "";
}

function bindSetup(root) {
  // CHECK-2: the roles question is answered by setting a role in the table
  root.addEventListener("change", (e) => {
    if (!e.target.classList || !e.target.classList.contains("gc-role")) return;
    const q = root.querySelector(".gc-roles-ask"); if (q) q.hidden = true;
  });
}

/** Keep the reference length in step with the axis select, and mark it the user's once they
 *  type one. Call once after the form is in the document. */
export function bindAxis(root, p) {
  const axisEl = root.querySelector(".gc-axis"), refEl = root.querySelector(".gc-ref");
  if (axisEl) axisEl.addEventListener("change", () => followAxis(root, p, axisEl.value));
  bindSetup(root);
  if (!refEl) return;
  refEl.addEventListener("input", () => {
    const v = num(refEl.value, 0);
    p.reference_length_typed = v > 0;
    if (v > 0) p.reference_length_mm = typed(v, p);
  });
  // a box left blank is the part's length along the flow again, shown as soon as the user leaves it
  refEl.addEventListener("change", () => {
    if (num(refEl.value, 0) > 0) return;
    const along = extentAlong(p, axisEl ? axisEl.value : p.flow_axis);
    if (along === null) return;
    p.reference_length_mm = along;
    refEl.value = exact(raw(along, p));
  });
}

/** The external-flow answers as the form holds them now; the reference length typed in the
 *  file's units, read back in the reading's millimetres. */
export function readExternal(root, p) {
  const ext = {};
  // a margin below half a body length is no far field at all; a blank box keeps the default
  root.querySelectorAll(".gc-extents input[data-k]").forEach((el) => { ext[el.dataset.k] = Math.max(0.5, num(el.value, 5)); });
  const axisEl = root.querySelector(".gc-axis"), refEl = root.querySelector(".gc-ref"), gEl = root.querySelector(".gc-ground");
  const axis = axisEl ? axisEl.value : "unknown", ref = refEl ? num(refEl.value, 0) : 0;
  // AIR-tmp4: the answer to "the air around a part?" - the first answer keeps the reading, the second meshes the file as is
  const airEl = root.querySelector(".gc-air-a:checked");
  return { flow_axis: axis, air_region: airEl ? airEl.value === "0" : undefined,
           // a blank box is the part's length along the flow, never no length at all
           reference_length_mm: ref > 0 ? typed(ref, p) : extentAlong(p, axis),
           // the server corrects a length left behind by a turned axis, never one the user typed
           reference_length_typed: !!(p && p.reference_length_typed),
           extents: ext, grounded: !!(gEl && gEl.checked) };
}

export function readForm(root, p) {
  const flow = root.querySelector(".gc-flow").value;
  const openings = flow === "external" ? [] : [...root.querySelectorAll("tbody tr")].map((tr) => {
    const id = Number(tr.dataset.id), o = (p.openings || []).find((x) => x.id === id) || {};
    const body = { id, name: tr.querySelector(".gc-name").value.trim() || o.name || `opening_${id}`,
                   role: tr.querySelector(".gc-role").value, centroid_mm: o.centroid_mm || null };
    // which way the mouth faces, out of the part - measured, never typed - when it is known
    if (Array.isArray(o.normal) && o.normal.length === 3 && o.normal.every((v) => Number.isFinite(Number(v)))) {
      body.normal = o.normal.map(Number);
    }
    const dia = tr.querySelector(".gc-dia");
    if (dia) { const v = num(dia.value, 0); if (v > 0) body.diameter_mm = typed(v, p); }    // typed in the file's units
    else if (o.shape === "circle") body.diameter_mm = o.diameter_mm;
    else { body.width_mm = o.width_mm; body.height_mm = o.height_mm; body.diameter_mm = o.diameter_mm; }
    // AN ANNULUS, as the check measured it: the centre body standing in the bore, and the area the
    // flow crosses round it - sent back so the declaration is the ring, not the whole bore. The
    // area is the measured one only while the bore is the measured one too.
    if (Number(o.inner_diameter_mm) > 0) body.inner_diameter_mm = Number(o.inner_diameter_mm);
    const sameBore = !(body.diameter_mm > 0 && o.diameter_mm > 0)
      || Math.abs(body.diameter_mm - o.diameter_mm) <= 0.01 * o.diameter_mm;
    if (Number(o.flow_area_mm2) > 0 && sameBore) body.flow_area_mm2 = Number(o.flow_area_mm2);
    return body;
  });
  const body = { input_kind: root.querySelector(".gc-kind").value, flow, part: p.part || "",
                 openings, seed_point_mm: p.seed_point_mm || null, size_mm: p.size_mm || null,
                 // the scale the numbers were read under and the unit the user says the file is
                 // in, for the server to record the unit and re-read every length in it
                 scale_to_m: p.scale_to_m == null ? null : Number(p.scale_to_m), unit: unitOf(p) };
  if (flow === "external") Object.assign(body, readExternal(root, p));
  else { const leaks = readLeaks(root, p); if (leaks !== undefined) body.close_leaks_mm = leaks; }
  // WHICH WAY IS UP: the stage's Up control where it has one, else what the check proposed
  const upSel = root.closest ? root.closest(".gc-stage")?.querySelector(".v-up select") : null;
  const up = (upSel && upSel.value) || p.up_axis;
  if (up) body.up_axis = up;
  return body;
}

/* WHAT THE FORM WAS DRAWN WITH. The model's names land while the user may already be editing, and
   the form is drawn again from the proposal: a select or a box the user changed went back to the
   check's value, and Proceed then confirmed the check's far field, not theirs. `noteDrawn` keeps
   what a fresh form shows; `changedAnswers` says which answers the user has changed since, as
   proposal fields a re-draw can keep. Names, roles, the unit, the flow axis and a typed reference
   length are kept by their own rules where the form is re-drawn. */
function formAnswers(root) {
  const v = (s) => { const el = root.querySelector(s); return el ? el.value : undefined; };
  const extents = {};
  root.querySelectorAll(".gc-extents input[data-k]").forEach((el) => { extents[el.dataset.k] = el.value; });
  const g = root.querySelector(".gc-ground");
  return { input_kind: v(".gc-kind"), flow: v(".gc-flow"), extents, grounded: g ? g.checked : undefined };
}
export function noteDrawn(root) { if (root) root._drawn = formAnswers(root); }
export function changedAnswers(root) {
  const was = root && root._drawn;
  if (!was) return {};
  const now = formAnswers(root), out = {};
  if (now.input_kind !== was.input_kind) out.input_kind = now.input_kind;
  if (now.flow !== was.flow) out.flow = now.flow;
  if (Object.keys(now.extents).some((k) => now.extents[k] !== was.extents[k])) {
    out.extents = Object.fromEntries(Object.entries(now.extents).map(([k, x]) => [k, Math.max(0.5, num(x, 5))]));
  }
  if (now.grounded !== was.grounded) out.grounded = now.grounded;
  return out;
}

/** Mark a panel whose facts were sent on. */
export function markConfirmed(root) {
  root.dataset.confirmed = "1";          // nothing more is said here: the chat says the facts went on, the panel stays
}

/** A refusal of the confirm that clears by itself - the part still measured, its open ends still being found, the
 *  network gone a moment: the stage sends the same facts again a little later, and nothing is said in the chat. Any
 *  other refusal is a question for the user, said in the chat; their words there move the proposal on. */
export function goesOnLater(message) {
  return /still measuring|still being found|failed to fetch|networkerror|load failed|timed? ?out|\b50[234]\b/i
    .test(String(message == null ? "" : message));
}
