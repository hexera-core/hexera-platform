// Responsibility: Turn the backend's closing message for a finished run into a summary a person can read.
// Boundaries: pure text in, HTML out - no DOM, no network. Every word of the message is kept: what is
// not on the short summary sits behind a "Details" toggle, never dropped.

/* THE CLOSING MESSAGE IS ONE STRING (application/final_result.py render_message): an account of
 * the outcome, then the lines the backend adds. Its shape is regular, and that is all this reads:
 *
 *   Delivered with the reviewer's concerns:          a heading for the rows under it
 *     - IMPORTANT - Cells degrade where ...          a row (two-space indent, a dash)
 *       Reviewer: The directly shown wall ...        the row's own detail (deeper indent)
 *   Every automatic check on the mesh passed - ...   a paragraph
 *   Mesh generation completed successfully.          the outcome itself
 *   Engine: cfmesh                                   a short "label: value" fact
 *
 * Shown as a chat line it was a wall of text: indented dashes, a paragraph per line, a 400-word
 * reviewer finding in the middle. Here it becomes a headline, the rows as a list (each row's
 * detail folded under it), the facts as a small table and long paragraphs cut to their first
 * sentence with the rest of each under one "Details" (never the lead again). A message that does not have this shape - a
 * one-line ending - comes out as that one line, exactly as it was said.
 */
import { esc, halfUp, sigHalfUp } from "../core/format.js";
import { prettyText } from "../core/engineering_text.js";

const SUCCESS = /^Mesh generation completed successfully\.?$/;
const FAILURE = /^Mesh generation did not complete successfully\.?$/;
const BULLET = /^[-*•]\s+(.*)$/;
const FACT = /^([A-Z][A-Za-z]*(?: [A-Za-z]+){0,3}): (\S.*)$/;
const IMPORTANT = /^IMPORTANT\s*[-–:]\s*/;
const NOTE_PREFIX = /^Reviewer note:\s*/;
/* a paragraph or a row longer than this is cut to its first sentence on the summary */
const SHORT = 170;
/* NOTE-spec32: what was built from the user's model is said whole - every line the builder told ("From your model:
 * ...", engines/model_route.outcome), never its first sentence with the rest folded under Details (dev, 12 Dec: two
 * told lines for one part showed only "Part_1: swept hex mesh (..., 48 wedges ...)." and not why) */
const WHOLE_PARA = /^From your model:/;

/** Plain words for the backend's fact labels; anything else keeps its own label. */
const FACT_LABELS = {
  "Mesh detail preference": "Detail level",
  "Required deliverable": "Download",
};

/** The message as blocks: {kind, blocks: [{type:"list", title, items:[{text, important, more}]}
 *  | {type:"para", text}], facts: [[label, value]]}. Pure; nothing is dropped. */
export function parseOutcome(text) {
  const out = { kind: "", blocks: [], facts: [] };
  let list = null, item = null;
  // `early`: a block said before the outcome line and before any list - the message's own lead (what was asked and
  // not made, SHSTAGE-7b), never the standing words that close a list
  const early = () => !out.kind && !out.blocks.some((b) => b.type === "list");
  // `pre`: said before the outcome line - with `opts.engineer`, the AI mesh engineer's own report (leanOutcome)
  const pre = () => !out.kind;
  for (const raw of String(text == null ? "" : text).replace(/\r/g, "").split("\n")) {
    const t = raw.trim();
    if (!t) { list = null; item = null; continue; }
    const indent = raw.length - raw.trimStart().length;
    const bullet = t.match(BULLET);
    if (SUCCESS.test(t)) { out.kind = out.kind || "done"; list = null; item = null; continue; }
    if (FAILURE.test(t)) { out.kind = out.kind || "failed"; list = null; item = null; continue; }
    // A ROW'S OWN DETAIL: anything indented deeper than the row it follows
    if (item && indent >= 4) { item.more.push(bullet ? bullet[1] : t); continue; }
    if (bullet) {
      if (!list) { list = { type: "list", title: "", items: [], pre: pre() }; out.blocks.push(list); }
      const words = bullet[1].replace(NOTE_PREFIX, "");
      item = { text: words.replace(IMPORTANT, ""), important: IMPORTANT.test(words), more: [] };
      list.items.push(item);
      continue;
    }
    item = null;
    if (t.endsWith(":") && t.length <= 160) {
      list = { type: "list", title: t.slice(0, -1), items: [], pre: pre() };
      out.blocks.push(list);
      continue;
    }
    list = null;
    // a FACT is short: "Engine: cfmesh", "Attempts used: 2/3." - never a sentence that has a colon
    const fact = t.length <= 90 ? t.match(FACT) : null;
    if (fact && (t.length <= 40 || !/[.!?]$/.test(fact[2].replace(/\)$/, "")))) {
      out.facts.push([FACT_LABELS[fact[1]] || fact[1], fact[2].replace(/\.$/, "")]);
      continue;
    }
    out.blocks.push({ type: "para", text: t, early: early(), pre: pre() });
  }
  return out;
}

/** A long decimal on the summary reads as an engineer would print it: 71.0953 -> 71.1,
 *  3.14159 -> 3.14, 0.000412 -> 0.000412 (three significant figures). The full number stays in
 *  the details. Only a plain decimal with three or more places is touched - never a version, a
 *  date or a run of digits. */
export function roundNumbers(s) {
  return String(s).replace(/(^|[^\d.])(\d+)\.(\d{3,})(?![\d.])/g, (m, pre, whole, frac) => {
    const v = Number(`${whole}.${frac}`);
    if (!Number.isFinite(v)) return m;
    const a = Math.abs(v);
    // (half up on the written digits, as the panel rounds: 1.065 -> 1.07 on both - core/format.halfUp)
    const r = a >= 10 ? halfUp(v, 1).toFixed(1) : a >= 1 ? halfUp(v, 2).toFixed(2) : String(sigHalfUp(v, 3));
    return pre + r;
  });
}

/** The first sentence of a long text, or the text itself when it is short. */
export function lead(text) {
  const t = String(text);
  if (t.length <= SHORT) return t;
  const m = t.match(/^(.{20,}?[.!?])\s+(?=[A-Z("'])/);
  if (m && m[1].length <= SHORT + 60) return m[1];
  // VER-mark24: no sentence end in reach - end on the last whole clause outside brackets, never mid-word with "…"
  // (case 6/7, 10 Dec: "From the plan you accepted: ... Re 955800 on the body's length along the flo…"); the whole
  // text is under Details (rest() gives it all, the lead not being its start)
  let depth = 0, best = -1;
  for (let i = 0; i < Math.min(t.length, SHORT + 60); i++) {
    const ch = t[i];
    if (ch === "(") depth++;
    else if (ch === ")") depth = Math.max(0, depth - 1);
    else if (!depth && i >= 40 && (ch === ";" || ch === ",") && t[i + 1] === " ") best = i;
  }
  if (best > 0) return t.slice(0, best).replace(/[\s,;:-]+$/, "") + ".";
  const cut = t.slice(0, SHORT);
  return cut.slice(0, Math.max(cut.lastIndexOf(" "), 40)).replace(/[\s,;:-]+$/, "") + "…";
}

/** What a long text says past its lead (`lead(text)`): the rest of it, never the lead again. A lead that was cut
 *  mid-sentence ("…") is not a sentence of the text, so the whole text is the rest. */
export function rest(text, short) {
  const t = String(text), s = String(short);
  if (s === t) return "";
  return !s.endsWith("…") && t.startsWith(s) ? t.slice(s.length).trim() : t;
}

/* escaped first, then the two marks the chat has always honoured: **bold** and `code` */
const fmt = (s) => esc(prettyText(String(s)))
  .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`(.+?)`/g, "<code>$1</code>");
const fmtShort = (s) => fmt(roundNumbers(s));
/* "Review: delivered with concerns (see above)" - the pointer is the summary itself now */
const factValue = (v) => String(v).replace(/\s*\(see above\)$/, "");

function detailsHtml(parts, label = "Details") {
  const body = parts.filter(Boolean).map((p) => `<p>${fmt(p)}</p>`).join("");
  return body ? `<details class="oc-more"><summary>${esc(label)}</summary>${body}</details>` : "";
}

const HEADLINE = { done: "Your mesh is ready.", failed: "No mesh this time." };

/** WORD-tmp1: THE TYPED ASKS A DELIVERED MESH MISSED, in the server's own words (engines/mesh_requirements
 *  .asks_missed_words): "1 of the 3 things you asked for was not met". `asks` is the job's `review_asks`
 *  ({missed, total}); "" when nothing typed was missed. One function for the result screen, the run box and the chat. */
export function asksWords(asks) {
  const n = Math.round(Number(asks && asks.missed) || 0), of = Math.round(Number(asks && asks.total) || 0);
  if (n <= 0) return "";
  // NOTE-33: asks the run could not check are said so - the same words as engines/mesh_requirements.asks_missed_words
  const u = Math.max(0, Math.min(Math.round(Number(asks && asks.unchecked) || 0), n));
  if (u) {
    if (u === n) {
      if (of === n) return n === 1 ? "the one thing you asked for could not be checked" : `the ${n} things you asked for could not be checked`;
      return of > n ? `${n} of the ${of} things you asked for could not be checked`
        : `${n} thing${n === 1 ? "" : "s"} you asked for could not be checked`;
    }
    const miss = n - u;
    const head = of >= n ? `${miss} of the ${of} things you asked for` : `${miss} thing${miss === 1 ? "" : "s"} you asked for`;
    return `${head} ${miss === 1 ? "was" : "were"} not met and ${u} could not be checked`;
  }
  const verb = n === 1 ? "was" : "were";
  if (of === 1 && n === 1) return "the one thing you asked for was not met";
  return of >= n ? `${n} of the ${of} thing${of === 1 ? "" : "s"} you asked for ${verb} not met`
    : `${n} thing${n === 1 ? "" : "s"} you asked for ${verb} not met`;
}

/** The closing message as HTML. `opts.concerns` marks a delivered mesh with points to weigh; `opts.asks` one with a
 *  typed ask not met (never "with notes" over it); `opts.change` a change to a delivered mesh (its places are on the
 *  result panel's "Your change"). A delivered mesh reads lean (leanOutcome); every other ending as it always has. */
export function outcomeHtml(text, opts = {}) {
  const o = parseOutcome(text);
  return o.kind === "done" ? leanHtml(leanOutcome(text, opts, o)) : fullHtml(o, opts);
}

/* ---------------------------------------------------------------------------------------------------------------
 * A DELIVERED MESH, LEAN (owner, 14 Dec: "so much text ... cut it down immensely, sleek and lean and easy to
 * interpret"). In view, at most about six short lines:
 *   the verdict with the count         "Mesh ready, with notes: 295,325 quadratic tets."
 *   what the user's model was built as ("From your model: ..." - said whole, NOTE-spec32)
 *   Needs a look                        each limit missed / concern / doubt, ONE line each, with its next step
 *   what was asked                      the tally, one line for every picked place, then the other asks
 * and ONE "Details" toggle under it with everything else, each thing said once. Nothing is dropped but the outcome
 * line itself ("Mesh generation completed successfully.") and a hint said again ("Give a size if ...").
 * ------------------------------------------------------------------------------------------------------------- */

/** The most lines the summary shows (the headline included); what does not fit is under Details. */
export const LEAN_LINES = 6;
/** The most "Needs a look" rows in view; past it the rest lead the Details. */
const LOOK_SHOWN = 4;
const NOTES_PREFIX = /^From your notes:\s*/i;
const CHECKED = /^Checked before meshing:/;
const TALLY = /^Of the \d+ things? you asked for:/;
const HINT = /\s*Give a size if you want it (finer|coarser) still\.?/;
const MARK = /^You asked for (finer|coarser) elements (.+?): (.+)$/;
const NEXT_STEP = /(?:^|\s)((?:Say "[^"]+"|To get a better mesh:)[^.]*\.)/;
/* the reviewer's list: its notes are in the panel beside the mesh, so here they are detail */
const REVIEWER_LIST = /^Reviewer notes\b/;
/* a verdict fact the headline already says in its own words: "Verdict: passed, with notes" under "Mesh ready, with
 *  notes" - said once, by the headline */
const saidByHead = (v, opts) => { const t = String(v).trim().toLowerCase();
  return t === "passed" ? !opts.concerns && !opts.asks : t === "passed, with notes" ? !!opts.notes
    : t === "delivered with concerns" ? !!opts.concerns : false; };

const cap = (s) => String(s).charAt(0).toUpperCase() + String(s).slice(1);
const dot = (s) => { const t = String(s).trim(); return !t || /[.!?)"]$/.test(t) ? t : t + "."; };
/** What a line says, for telling two lines apart: case, spacing, where it came from and its last stop ignored. */
export function sayKey(s) {
  return String(s).replace(NOTES_PREFIX, "").replace(/\s+/g, " ").trim().replace(/[.;,:]+$/, "").toLowerCase();
}

/** The elements of the count in the headline: an engine that builds tets says which ("quadratic tets"); any other keeps
 *  the message's own word (elements, cells) - never a kind the engine line does not say. */
function countNoun(engine, noun) {
  const e = String(engine || "");
  if (noun === "elements") {
    if (/\b(10-node|quadratic|second[- ]order) tet/i.test(e)) return "quadratic tets";
    if (/\b(4-node|linear|first[- ]order) tet/i.test(e)) return "linear tets";
  }
  return noun;
}

/** One picked place, from the notes' own sentence (engines/mark_measure.change_words, engines/fea_part_sizes): its
 *  place, how it ended - made / unconfirmed / unchanged / already finer / other - and a short "where: what" line. */
export function markOf(line) {
  const m = String(line).replace(HINT, "").trim().match(MARK);
  if (!m) return null;
  const dir = m[1], where = m[2].replace(/^(at|on|over) /, ""), said = m[3];
  let k;
  if ((k = said.match(/^the last mesh had about ([\d.]+) mm there; this one has about ([\d.]+) mm(.*?)\.?$/)))
    return { dir, where, how: "made", short: `${where}: ${k[1]} → ${k[2]} mm${k[3]}` };
  if ((k = said.match(/^the mesh there is now about ([\d.]+) mm, (.+?); what was already finer there keeps its size\.?$/)))
    return { dir, where, how: "made", short: `${where}: about ${k[1]} mm now (${k[2]})` };
  if ((k = said.match(/^(?:elements there are about ([\d.]+) mm|it was not measured on the built mesh); the size the last mesh had there could not be measured, so the change is not confirmed\.?$/)))
    return { dir, where, how: "unconfirmed", short: `${where}: ${k[1] ? `about ${k[1]} mm now` : "not measured"}` };
  if ((k = said.match(/^the mesh there is already about ([\d.\-–]+) mm, finer than (.+?), so it keeps that size\.?$/)))
    return { dir, where, how: "already", short: `${where}: already about ${k[1]} mm (finer than ${k[2]})` };
  if ((k = said.match(/^(not changed|it moved the other way) - about ([\d.]+) mm now, about ([\d.]+) mm in the last mesh(.*?)\.?$/)))
    return { dir, where, how: "unchanged", short: `${where}: ${k[1] === "not changed" ? "not changed" : "moved the other way"}, ${k[3]} → ${k[2]} mm${k[4]}` };
  return { dir, where, how: "other", short: cap(String(line).replace(HINT, "").trim().replace(/\.$/, "")) };
}

/* how each ending of a picked place is said, in the summary and as the Details' heading over its places */
const MARK_WORDS = {
  made: ["made", "Made"],
  unconfirmed: ["not confirmed", "Not confirmed (the last mesh's size there could not be measured)"],
  unchanged: ["not changed", "Not changed"],
  already: ["already finer", "Already finer than asked, so kept"],
  other: ["see Details", "Other"],
};

/** The closing message of a delivered mesh as the lean summary's model:
 *  {head, model:[...], look:[...], asks:[...], details:[...], facts:[[k, v]]}. Pure; `o` is parseOutcome(text). */
export function leanOutcome(text, opts = {}, o = parseOutcome(text)) {
  // THE AI MESH ENGINEER'S REPORT (opts.engineer: the result says the lead is its own): said as it wrote it - its
  // paragraphs and its bullets - and never filed under "Needs a look" (live run 1, 15 Dec: every passed mesh read
  // "Needs a look" over a flattened report). What follows the outcome line is read as for any other run.
  const report = opts.engineer ? o.blocks.filter((b) => b.pre) : [];
  if (report.length) o = { ...o, blocks: o.blocks.filter((b) => !b.pre) };
  const seen = new Set();
  const once = (s) => { const k = sayKey(s); if (!k || seen.has(k)) return false; seen.add(k); return true; };
  const facts = new Map(o.facts.map(([k, v]) => [k, factValue(v)]));
  const model = [], look = [], asks = [], details = [], lookMore = [];
  const marks = [], places = new Map();
  let tally = "", hint = "", size = null;

  // THE COUNT, for the headline: "Size: 295,325 elements, built on the standard machine. <need>"
  const paras = o.blocks.filter((b) => b.type === "para");
  for (const b of paras) {
    const m = b.text.match(/^Size: ([\d,]+) ([a-z][a-z -]*?)(?:, built on ([^.]+))?\.\s*(.*)$/);
    if (m && !size) { size = { n: m[1], noun: m[2], machine: m[3] || "", rest: m[4] || "", text: b.text }; }
  }

  // NEEDS A LOOK: a row that fell short, said on one line, with the next step the message gave it
  const lookRow = (text, more) => {
    let line = lead(text), restOf = [rest(text, line), ...more].filter(Boolean);
    const step = !NEXT_STEP.test(line) && restOf.map((r) => r.match(NEXT_STEP)).find(Boolean);
    if (step) {
      line = `${dot(line.replace(/…$/, ""))} ${step[1]}`;
      restOf = restOf.map((r) => r.replace(step[1], "").trim()).filter(Boolean);
    }
    if (once(line)) look.push(line);
    restOf.forEach((r) => { if (once(r)) details.push(r); });
  };
  for (const b of o.blocks) {
    if (b.type !== "list" || REVIEWER_LIST.test(b.title)) continue;
    b.items.forEach((it) => lookRow(it.text, it.more));
  }
  for (const b of paras) {
    if (b.early || CHECKED.test(b.text)) lookRow(b.text, []);
  }

  // WHAT WAS ASKED: the user's notes, each said once - the tally, every picked place in one line, the other asks
  const askLines = [];
  for (const b of paras) {
    if (b.early || CHECKED.test(b.text)) continue;
    if (WHOLE_PARA.test(b.text)) { if (once(b.text)) model.push(b.text); continue; }
    if (!NOTES_PREFIX.test(b.text)) continue;
    let t = cap(b.text.replace(NOTES_PREFIX, "").trim());
    const h = t.match(HINT);
    if (h) { hint = hint || h[0].trim(); t = t.replace(HINT, "").trim(); }
    if (TALLY.test(t)) { if (!tally && once(t)) tally = t; continue; }
    const mk = markOf(t);
    if (mk) {
      // one line per place: the same place said again (word for word, or in other words) is the same place
      const key = mk.where.toLowerCase();
      if (!places.has(key)) { places.set(key, mk); marks.push(mk); }
      continue;
    }
    if (once(t)) askLines.push(t);
  }
  if (marks.length) {
    const n = marks.length, dirs = new Set(marks.map((m) => m.dir));
    const counts = Object.keys(MARK_WORDS).map((k) => [k, marks.filter((m) => m.how === k).length]).filter(([, c]) => c);
    const what = counts.map(([k, c]) => `${c} ${MARK_WORDS[k][0]}`).join(", ");
    const lead_ = opts.change ? `Your ${n} change${n === 1 ? "" : "s"}`
      : `${dirs.size === 1 ? cap([...dirs][0]) : "Size changes"} at ${n} place${n === 1 ? "" : "s"}`;
    asks.push(`${lead_}: ${what}${opts.change ? " - see Your change on the right" : ""}.`
      + (hint && marks.some((m) => m.how === "already") ? ` ${hint}` : ""));
    if (hint && !marks.some((m) => m.how === "already")) askLines.push(hint);
    // the places themselves, under Details: one line per ending, each place once
    for (const [k] of counts) {
      details.push(`${MARK_WORDS[k][1]}: ${marks.filter((m) => m.how === k).map((m) => m.short).join("; ")}.`);
    }
  } else if (hint) askLines.push(hint);
  if (tally) asks.push(tally);

  // THE HEADLINE: the verdict in the run box's words, with the count
  const noun = size ? countNoun(facts.get("Engine"), size.noun) : "";
  const count = size ? `${size.n} ${noun}` : "";
  const missed = asksWords(opts.asks);
  const word = opts.concerns ? ", with concerns" : opts.notes && !missed ? ", with notes" : "";
  const head = missed ? `Mesh ready${count ? `: ${count},` : ","} but ${missed}.`
    : `Mesh ready${word}${count ? `: ${count}` : ""}.`;

  // IN VIEW, AT MOST LEAN_LINES: the headline, the rows to look at, the asks - what does not fit leads the Details
  let room = LEAN_LINES - 1 - model.length;
  const lookShown = look.slice(0, Math.min(LOOK_SHOWN, Math.max(1, room)));
  lookMore.push(...look.slice(lookShown.length));
  room -= lookShown.length;
  const asksShown = [];
  for (const a of [...asks, ...askLines]) { if (room > 0) { asksShown.push(a); room--; } else lookMore.push(a); }

  // EVERYTHING ELSE, under Details, once: the standing words, the size and the machine, the part against the mesh
  const tail = [];
  for (const b of paras) {
    if (b.early || CHECKED.test(b.text) || WHOLE_PARA.test(b.text) || NOTES_PREFIX.test(b.text)) continue;
    let t = b.text;
    if (size && t === size.text) {
      t = [size.machine ? `Built on ${size.machine}.` : "", size.rest].filter(Boolean).join(" ");
      if (!t) continue;
    }
    const part = t.match(/^Your part: (.+?); the mesh: (.+?)\.?$/);
    if (part && part[1] === part[2]) t = `Part and mesh: ${part[1]}, the same.`;
    if (once(t)) tail.push(t);
  }
  // the reviewer's notes (in the panel beside the mesh too), each once
  for (const b of o.blocks) {
    if (b.type !== "list" || !REVIEWER_LIST.test(b.title)) continue;
    if (once(b.title)) tail.push(`${b.title}.`);
    b.items.forEach((it) => [it.text, ...it.more].forEach((t) => { if (once(t)) tail.push(t); }));
  }
  const factRows = [...facts.entries()].filter(([k, v]) => !(/^(Verdict|Review)$/.test(k) && saidByHead(v, opts)));
  return { head, report, model, look: lookShown, asks: asksShown,
           details: [...lookMore, ...details, ...tail], facts: factRows };
}

/** The engineer's report as it wrote it: each paragraph a paragraph, each list a real list (its heading over it). */
function reportHtml(blocks) {
  return (blocks || []).map((b) => b.type === "para" ? `<p class="oc-p oc-report">${fmtShort(b.text)}</p>`
    : (b.title ? `<p class="oc-p oc-report">${fmt(b.title)}:</p>` : "")
      + `<ul class="oc-list oc-report">${b.items.map((it) => `<li class="oc-row"><span class="oc-txt">${fmtShort(it.text)}`
        + `${it.more.length ? " " + it.more.map((x) => fmtShort(x)).join(" ") : ""}</span></li>`).join("")}</ul>`).join("");
}

function leanHtml(m) {
  let html = `<p class="oc-head">${esc(m.head)}</p>`;
  html += reportHtml(m.report);
  html += m.model.map((t) => `<p class="oc-p">${fmtShort(t)}</p>`).join("");
  if (m.look.length) {
    html += '<p class="oc-h">Needs a look</p>'
      + `<ul class="oc-list oc-look">${m.look.map((t) => `<li class="oc-row"><span class="oc-txt">${fmtShort(t)}</span></li>`).join("")}</ul>`;
  }
  html += m.asks.map((t) => `<p class="oc-p oc-ask">${fmtShort(t)}</p>`).join("");
  const body = m.details.map((p) => `<p>${fmt(p)}</p>`).join("")
    + (m.facts.length ? `<dl class="oc-facts">${m.facts.map(([k, v]) =>
      `<div class="oc-fact"><dt>${fmt(k)}</dt><dd>${fmt(v)}</dd></div>`).join("")}</dl>` : "");
  if (body) html += `<details class="oc-more"><summary>Details</summary>${body}</details>`;
  return `<div class="oc oc-done oc-lean">${html}</div>`;
}

/* every other ending - a failed run, a one-off closing - as it always read: a failure's reason and way forward whole */
function fullHtml(o, opts) {
  const later = [];          // what every paragraph the summary cut short says past its lead - said once
  let html = "";
  const missed = asksWords(opts.asks);
  const head = o.kind === "done" && missed ? `Your mesh is ready, but ${missed}.`
    : o.kind === "done" && opts.concerns ? "Your mesh is ready, with concerns."
    : o.kind === "done" && opts.notes ? "Your mesh is ready, with notes."
    : HEADLINE[o.kind] || "";
  if (head) html += `<p class="oc-head">${esc(head)}</p>`;
  // A FAILED RUN'S PARAGRAPHS ARE ITS POINT - what went wrong and the way forward - so they are
  // never cut short; a delivered mesh's are the standing wording around the facts, cut to a sentence
  const whole = o.kind === "failed";
  for (const b of o.blocks) {
    if (b.type === "para") {
      const short = whole || WHOLE_PARA.test(b.text) ? b.text : lead(b.text);
      html += `<p class="oc-p">${fmtShort(short)}</p>`;
      if (short !== b.text) later.push(rest(b.text, short));
      continue;
    }
    // "Reviewer notes (an AI reviewer looked at the mesh; ...):" - the aside goes under the heading
    const aside = b.title.match(/^(.*?\S)\s*\((.{20,})\)$/);
    if (aside) html += `<p class="oc-h">${fmt(aside[1])}</p>`
      + `<p class="oc-sub">${fmt(aside[2].charAt(0).toUpperCase() + aside[2].slice(1))}.</p>`;
    else if (b.title) html += `<p class="oc-h">${fmt(b.title)}</p>`;
    if (!b.items.length) continue;
    html += `<ul class="oc-list">${b.items.map((it) => {
      const short = lead(it.text);
      const more = [rest(it.text, short), ...it.more];
      return `<li class="oc-row${it.important ? " important" : ""}">`
        + (it.important ? '<span class="oc-tag">Important</span>' : "")
        + `<span class="oc-txt">${fmtShort(short)}</span>${detailsHtml(more)}</li>`;
    }).join("")}</ul>`;
  }
  if (o.facts.length) {
    html += `<dl class="oc-facts">${o.facts.map(([k, v]) =>
      `<div class="oc-fact"><dt>${fmt(k)}</dt><dd>${fmtShort(factValue(v))}</dd></div>`).join("")}</dl>`;
  }
  html += detailsHtml(later);
  return `<div class="oc${o.kind ? " oc-" + o.kind : ""}">${html}</div>`;
}
