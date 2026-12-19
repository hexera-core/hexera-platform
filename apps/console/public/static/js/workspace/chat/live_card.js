// Responsibility: THE ONE SLOT right above the chat box (Areen, 18 Dec), one thing at a time: "Reading your part…" from the
// moment of upload; "✓ Part read · 43 s" for a few seconds once it is read; the one thing missing ("What unit is this
// file in?"); the part's one live card - closed to its title and one line, open on a click to its rows (the rows that
// changed since the last revision marked), Proceed and the repair choice beside it; and nothing at all after Proceed,
// until there is a new plan. Once approved, the same card is drawn in the conversation as the record of what was
// approved (drawRecord).
// Boundaries: it draws what the server sent (contracts/workspace.LiveCard and GET /chat/card's part_reading) and makes up
// no number of its own; the only fixed words are the slot's own states and the two repair options. Only its Proceed
// starts anything: the press goes with the card's id and revision (deps.press -> shell/composer.pressCard), and a repair
// pick is saved at once (deps.repair), the press waiting for that save. Wired by chat/index.js; it keeps nothing across a
// reload (the record does).

import { workingMark } from "../../render/thinking.js";

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
/** How long a changed row glows after a new revision comes (it stays marked, quietly, until the next one). */
export const MARK_MS = 4000;
/** How long "✓ Part read" stays before it fades. */
export const DONE_MS = 3500;
const FADE_MS = 400;
const CHEV = `<svg class="lc-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M3.5 7.5 6 5l2.5 2.5"/></svg>`;
const TICK = `<svg class="lc-tick" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 6.4 5 8.9l4.5-5.4"/></svg>`;

/** The two ways a part can go into the mesher, the first the default. */
export const REPAIR = {
  direct: { label: "Mesh directly", line: "Uses your file as it is." },
  repair: { label: "Repair CAD first", line: "Fixes gaps and open edges first. Can take a while, and may change your part." },
};

const rowsOf = (card) => ((card && card.rows) || []).filter((r) => Array.isArray(r) && r.length);
const isTable = (rows) => rows.some((r) => r.length > 2);

/** "43 s", "2 min 5 s" (a part's reading time, from the server's seconds). */
export function secondsWords(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  return r ? `${m} min ${r} s` : `${m} min`;
}

/** The rows of `next` that `prev` did not have as they are now: their places in `next.rows`. A row is the same row when
 *  its first cell is (the second of two with one label is compared with the second). Nothing is marked on a first card. */
export function changedRows(prev, next) {
  if (!prev) return [];
  const seen = new Map(), was = new Map();
  const key = (counts, r) => { const k = String(r[0]), n = counts.get(k) || 0; counts.set(k, n + 1); return `${k}#${n}`; };
  for (const r of rowsOf(prev)) was.set(key(seen, r), JSON.stringify(r));
  const now = new Map();
  return rowsOf(next).map((r, i) => (was.get(key(now, r)) === JSON.stringify(r) ? -1 : i)).filter((i) => i >= 0);
}

/** The card's plan: label and value rows, or a table (its first row the head) when a row has more than two cells. */
export function planHtml(card, marked = [], glow = false) {
  const rows = rowsOf(card), on = new Set(marked), cls = glow ? "lc-new lc-glow" : "lc-new";
  if (!rows.length) return "";
  if (isTable(rows)) {
    const cells = (r, tag) => r.map((c) => `<${tag}>${esc(c)}</${tag}>`).join("");
    return `<div class="lc-tablewrap"><table class="lc-table"><thead><tr>${cells(rows[0], "th")}</tr></thead><tbody>`
      + rows.slice(1).map((r, i) => `<tr${on.has(i + 1) ? ` class="${cls}"` : ""}>${cells(r, "td")}</tr>`).join("")
      + "</tbody></table></div>";
  }
  return `<dl class="lc-rows">` + rows.map(([k, v], i) => `<div class="lc-row${on.has(i) ? ` ${cls}` : ""}">`
    + `<dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("") + "</dl>";
}

/** The card's one line, closed: the server's own when it sends one, else what its rows say, in order (a table: its
 *  first column). */
export function shortLine(card) {
  if (card && typeof card.short === "string" && card.short.trim()) return card.short.trim();
  const rows = rowsOf(card);
  const said = isTable(rows) ? rows.slice(1).map((r) => r[0]) : rows.slice(0, 4).map((r) => r[1] ?? r[0]);
  return said.map((s) => String(s ?? "").trim()).filter(Boolean).join(" · ");
}

const headHtml = (card, open, mark = "") => {
  const short = shortLine(card);
  return `<button type="button" class="lc-head" aria-expanded="${open}">${mark || CHEV}`
    + `<span class="lc-title">${esc(card.title)}</span>`
    + (short ? `<span class="lc-short" title="${esc(short)}">${esc(short)}</span>` : "") + "</button>";
};

/* the repair choice, beside Proceed: two options, exactly one picked, "suggested" on the one the server suggests; a
   locked choice is its words alone. Returns the control and its one quiet line. */
export function repairParts(r, picked) {
  if (!r || !REPAIR[picked]) return null;
  // 05's CardRepair: `suggested` is true when the part check found open edges, gaps or overlapping bodies - the
  // repair is what is suggested then (an option's name is read too)
  const sug = r.suggested === true ? "repair" : REPAIR[r.suggested] ? r.suggested : "";
  const why = String(r.why || "").trim();
  if (r.locked) return { pick: `<span class="lc-fixed">${esc(REPAIR[picked].label)}</span>`, line: why || REPAIR[picked].line };
  let line = REPAIR[picked].line;
  if (why && sug) line += sug === picked ? ` ${why}` : ` Suggested: ${REPAIR[sug].label.toLowerCase()}. ${why}`;
  const opt = (k) => `<button type="button" class="lc-opt" role="radio" data-choice="${k}" aria-checked="${k === picked}"`
    + ` tabindex="${k === picked ? 0 : -1}">${esc(REPAIR[k].label)}`
    + (k === sug ? `<span class="lc-sug"${why ? ` title="${esc(why)}"` : ""}>suggested</span>` : "") + "</button>";
  return { pick: `<span class="lc-seg" role="radiogroup" aria-label="Before meshing">${opt("direct")}${opt("repair")}</span>`, line };
}

/** The slot in its place above the chat box. host() -> the chat box's bar. deps: { press(card) -> a promise of "" when
 *  it started, else of the one plain line that says why not; repair(card, choice) -> a promise of the same }.
 *  Returns { show({card, part_reading}), turn(state), clear(), el(), card(), mode() }. */
export function createLiveCard(host, deps) {
  let card = null, reading = null, open = false, marked = [], glow = false, line = "", sending = false, working = false;
  let choice = null, doneUntil = 0, fading = false, timer = null, doneTimer = null, fadeTimer = null, el = null;

  /* what the slot shows now: one thing at a time */
  function mode() {
    // (while the part is read, 05 sends the plan with can_approve false and a missing line about the reading: the
    // card shows then, "Still reading your part…" and its Proceed off, and the one missing thing comes after it)
    if (card && card.state === "waiting")
      return card.missing && !card.can_approve && !(reading && reading.state === "running") ? "missing" : "card";
    if (reading && reading.state === "running") return "reading";
    if (doneUntil && reading && reading.state === "done") return "done";
    if (reading && reading.state === "failed") return "failed";
    return "";
  }

  function stateWord() {
    if (sending) return "Starting…";
    if (reading && reading.state === "running") return "Still reading your part…";
    if (working) return "Updating…";
    return marked.length && glow ? "Updated" : "";
  }

  function cardHtml() {
    const word = stateWord(), go = card.can_approve && !sending && !working && !(reading && reading.state === "running");
    const picked = card.repair ? choice || card.repair.choice || "direct" : null;
    el.dataset.state = sending ? "starting" : working ? "updating" : go ? "ready" : "held";
    el.dataset.cardKind = card.kind || "";
    el.classList.toggle("lc-open", open);
    el.classList.toggle("lc-marked", marked.length > 0);
    const rp = repairParts(card.repair, picked);
    el.classList.toggle("lc-has-repair", !!rp);
    const act = `<span class="lc-state" aria-live="polite">${esc(word)}</span>`
      // starting: the shared working look (press.css), its spinner before the word
      + `<button type="button" class="lc-go"${go ? "" : " disabled"}${sending ? ` aria-busy="true"` : ""}>`
      + `${sending ? `<span class="press-spin" aria-hidden="true"></span>` : ""}${esc(card.button || "Proceed")}</button>`;
    const plan = open ? `<div class="lc-plan">${planHtml(card, marked, glow)}</div>` : "";
    // with a repair choice: the title line, then the choice beside Proceed and its quiet line; else one line
    return (rp ? `<div class="lc-bar">${headHtml(card, open)}</div>${plan}`
        + `<div class="lc-foot">${rp.pick}${act}</div><p class="lc-rq">${esc(rp.line)}</p>`
      : `<div class="lc-bar">${headHtml(card, open)}${act}</div>${plan}`)
      + (line ? `<p class="lc-line" role="status">${esc(line)}</p>` : "");
  }

  function draw() {
    const m = mode();
    if (!m) {
      if (el) { el.remove(); el = null; }
      return;
    }
    if (!el) {
      const h = host();
      if (!h) return;
      el = document.createElement("section");
      el.id = "live-card";
      el.className = "lc";
      el.setAttribute("aria-label", "What waits for you");
      h.prepend(el);
      el.addEventListener("click", onClick);
      el.addEventListener("keydown", onKey);
    }
    const held = el.contains(document.activeElement) ? document.activeElement : null;
    const heldKey = held ? (held.dataset.choice || held.className.split(" ")[0]) : "";
    el.dataset.mode = m;
    el.classList.toggle("lc-one", m !== "card");
    el.classList.toggle("lc-fading", m === "done" && fading);
    if (m !== "card") { el.classList.remove("lc-open", "lc-marked", "lc-has-repair"); delete el.dataset.state; delete el.dataset.cardKind; }
    if (m === "reading") el.innerHTML = `<p class="lc-say">${workingMark()}<span>Reading your part…</span></p>`;
    else if (m === "done") el.innerHTML = `<p class="lc-say">${TICK}<span>Part read · ${esc(secondsWords(reading.seconds))}</span></p>`;
    else if (m === "failed") el.innerHTML = `<p class="lc-say lc-ask">${esc(String(reading.why || "").trim() || "Your part could not be read.")}</p>`;
    else if (m === "missing") el.innerHTML = `<p class="lc-say lc-ask">${esc(card.missing)}</p>`
      + (line ? `<p class="lc-line" role="status">${esc(line)}</p>` : "");
    else el.innerHTML = cardHtml();
    if (heldKey) {
      const b = el.querySelector(heldKey.startsWith("lc-") ? `.${heldKey}` : `[data-choice="${heldKey}"]`);
      if (b) b.focus({ preventScroll: true });
    }
  }

  function onClick(ev) {
    const b = ev.target && ev.target.closest && ev.target.closest("button");
    if (!b || !card) return;
    if (b.classList.contains("lc-head")) { open = !open; draw(); return; }
    if (b.classList.contains("lc-opt")) { pick(b.dataset.choice); return; }
    if (!b.classList.contains("lc-go") || b.disabled || sending) return;
    sending = true; line = "";
    draw();
    const was = card;
    Promise.resolve(deps.press(was)).catch(() => "").then((why) => {
      sending = false;
      line = card && card.id === was.id ? String(why || "") : "";
      draw();
    });
  }

  /* arrows move the pick, as in any radio group */
  function onKey(ev) {
    const b = ev.target && ev.target.closest && ev.target.closest(".lc-opt");
    if (!b || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
    ev.preventDefault();
    pick(b.dataset.choice === "direct" ? "repair" : "direct");
  }

  /* a click changes the pick at once and saves it; the press waits for the save (composer) */
  function pick(next) {
    if (!card || !card.repair || card.repair.locked || !REPAIR[next]) return;
    const now = choice || card.repair.choice || "direct";
    if (next === now) return;
    choice = next; line = "";
    draw();
    const was = card;
    Promise.resolve(deps.repair(was, next)).catch(() => "That did not save. Pick again.").then((why) => {
      if (!why) return;
      // not saved: the card as the server has it now (it came with the refusal) says what is picked
      if (card && card.id === was.id) { choice = null; line = String(why); draw(); }
    });
  }

  function mark(rows) {
    clearTimeout(timer);
    marked = rows; glow = rows.length > 0;
    if (glow) timer = setTimeout(() => { glow = false; draw(); }, MARK_MS);
  }

  function readingNow(next) {
    const was = reading;
    reading = next || null;
    // read while this page watched: "✓ Part read" for a few seconds, then it fades (a reload that finds it read says nothing)
    if (was && was.state === "running" && reading && reading.state === "done") {
      clearTimeout(doneTimer); clearTimeout(fadeTimer);
      doneUntil = Date.now() + DONE_MS; fading = false;
      doneTimer = setTimeout(() => {
        fading = true; draw();
        fadeTimer = setTimeout(() => { doneUntil = 0; fading = false; draw(); }, FADE_MS);
      }, DONE_MS);
    } else if (!reading || reading.state !== "done") {
      clearTimeout(doneTimer); clearTimeout(fadeTimer); doneUntil = 0; fading = false;
    }
  }

  return {
    /** What the server has now: {card} (null: no card) and, when it came with it, {part_reading}. */
    show(msg) {
      const next = msg ? msg.card || null : null;
      if (msg && "part_reading" in msg) readingNow(msg.part_reading);
      // a push that comes late (an older revision of the same card) changes nothing
      if (next && card && next.id === card.id && Number(next.revision) < Number(card.revision)) { draw(); return; }
      const same = !!(next && card && next.id === card.id);
      const newer = same && Number(next.revision) !== Number(card.revision);
      if (!same) { open = false; mark([]); line = ""; }
      else if (newer) mark(changedRows(card, next));
      // the pick on screen is the server's once it has it
      if (!same || newer || (next.repair && choice && next.repair.choice === choice)) choice = null;
      card = next;
      draw();
    },
    /** Opus works on a message ("running"), or its turn is over ("idle"): the card comes back as it is then. */
    turn(state) {
      const on = state === "running";
      if (on === working) return;
      working = on;
      if (on) line = "";
      draw();
    },
    clear() {
      card = null; reading = null; line = ""; open = false; sending = false; choice = null; mark([]);
      clearTimeout(doneTimer); clearTimeout(fadeTimer); doneUntil = 0; fading = false;
      draw();
    },
    el: () => el,
    card: () => card,
    mode,
  };
}

const says = (card) => JSON.stringify([card.kind, card.ref == null ? null : String(card.ref), card.title, rowsOf(card)]);
/** The record of this approval already in the conversation, null when there is none: the press's answer and the server's
 *  push both bring it. (The same plan approved again after the user said something else is another approval.) */
export function recordOf(card, except = null) {
  const list = document.getElementById("cc"), key = says(card);
  for (let el = list && list.lastElementChild; el; el = el.previousElementSibling) {
    if (el === except) continue;
    if (el.classList.contains("user") && !el.classList.contains("lc-said")) return null;
    if (el.dataset.cardState === "approved" && el.dataset.cardSays === key) return el;
  }
  return null;
}

/** THE SAME CARD IN THE CONVERSATION: the record of what was approved, closed, "Approved" at its right; or a card Opus
 *  shows with nothing to approve (a finished family's table), open. Its only button is the link to what it names.
 *  A card that waited or was replaced in the chat (before there was one slot) says nothing any more.
 *  deps.link(card) -> {text, open()} or null. */
export function drawRecord(el, card, deps = {}) {
  const approved = card.state === "approved";
  if (card.state === "waiting" || card.state === "replaced" || (card.buttons || []).includes("proceed")) {
    el.classList.add("lc-gone");
    return;
  }
  if (approved && recordOf(card, el)) { el.classList.add("lc-gone"); return; }
  el.classList.remove("lc-gone");
  const link = deps.link ? deps.link(card) : null;
  el.classList.add("lc-record");
  if (approved) { el.dataset.cardState = "approved"; el.dataset.cardSays = says(card); }
  const choice = approved && card.repair && REPAIR[card.repair.choice] ? REPAIR[card.repair.choice].label : "";
  const paint = (open) => {
    el.classList.toggle("lc-open", open);
    el.innerHTML = `<div class="lc-bar">${headHtml(card, open, approved ? TICK : "")}`
      + (approved ? `<span class="lc-state">${choice ? `${esc(choice)} · ` : ""}Approved</span>` : "")
      + (link ? `<button type="button" class="lc-link">${esc(link.text)}</button>` : "") + "</div>"
      + (open ? `<div class="lc-plan">${planHtml(card)}</div>` : "");
  };
  paint(!approved);
  el.onclick = (ev) => {
    const b = ev.target && ev.target.closest && ev.target.closest("button");
    if (!b) return;
    ev.stopPropagation();
    if (b.classList.contains("lc-link")) link.open();
    else paint(!el.classList.contains("lc-open"));
  };
}
