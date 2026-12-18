// Responsibility: The version card ("Save as version?", its rows, one Proceed, then "✓ Saved Wing v1.2 · Open in
//                 Versions") and the family card (the coarse / medium / fine table, with Proceed when it proposes a
//                 family, then "✓ Started").
// Boundaries: draws into the element it is given. Rows are the card's own, filled by code from the record; whether a
//             version was saved or a family started is read from the record, never assumed from a click.
import { cardFrame, rowsHtml } from "../studies/cards.js";
import { esc } from "../studies/words.js";
import { release, waitFor } from "../studies/waiting.js";

export const versionTitle = (v) => (v ? `${v.name || ""} v${v.number || ""}`.trim() : "");

/** "Save as version?" deps: { getVersion(id), openVersions(id), onIdle(fn) }. Returns { check() }. */
export function renderVersionCard(el, card, deps = {}) {
  const ref = card && card.ref;
  const f = cardFrame(el, "ws-version-card", (card && card.title) || "Save as version?");
  f.card.dataset.version = ref ?? "";
  // a card drawn as "replaced" (one card waits: a newer one took its place) no longer waits: its line under the chat box goes too
  if (card && card.state === "replaced") release(`version:${ref}`);
  const rows = card && Array.isArray(card.rows) ? card.rows : [];
  f.body.innerHTML = rows.length ? rowsHtml(rows)
    : card && card.state === "replaced" ? "" : `<div class="ws-quiet">Opus is writing the version.</div>`;
  let saved = false;
  let sent = false;

  function savedLine(v) {
    saved = true;
    release(`version:${ref}`);
    f.foot.innerHTML = "";
    f.card.classList.add("ws-folded");
    f.state.innerHTML = `<span class="ws-done">✓ Saved ${esc(versionTitle(v))}</span><span class="ws-sep">·</span>`
      + `<button type="button" class="ws-link ws-open-versions">Open in Versions</button>`;
    f.state.querySelector(".ws-open-versions").addEventListener("click", () => deps.openVersions && deps.openVersions(v.id));
  }
  f.card.querySelector(".sv-card-t").addEventListener("click", () => {
    if (saved) f.card.classList.toggle("ws-folded");
  });

  async function check() {
    if (saved || !ref || !deps.getVersion) return;
    let v = null;
    try { v = await deps.getVersion(ref); } catch { v = null; }
    if (v && v.id && !v.deleted_at) savedLine(v);
    else if (sent) f.state.innerHTML = `<span class="ws-quiet">Not saved yet</span>`;
  }

  const wantsProceed = !card || !Array.isArray(card.buttons) || card.buttons.includes("proceed");
  // the record first: a card of a version already saved (a reload) folds without flashing a stale Proceed
  check().then(() => { if (wantsProceed && !saved) offer(); });
  function offer() {
    const btn = waitFor(`version:${ref}`, f.card, { version: ref }, {
      onSent: () => {
        sent = true;
        f.state.innerHTML = `<span class="ws-quiet">Saving…</span>`;
        if (deps.onIdle) deps.onIdle(check);
      },
      onReplaced: () => { f.state.innerHTML = `<span class="ws-quiet">Replaced by your message</span>`; },
    });
    f.foot.appendChild(btn);
  }
  return { check, el: f.card };
}

/** The family card: its table (the rows as code filled them), and Proceed when it proposes the family's builds.
 *  deps: { getStudy(id), showStudy(id) }. Returns { update(study) }. */
export function renderFamilyCard(el, card, deps = {}) {
  const ref = card && card.ref;
  const f = cardFrame(el, "ws-family-card", (card && card.title) || "Mesh family");
  f.card.dataset.study = ref ?? "";
  // a card drawn as "replaced" (one card waits: a newer one took its place) no longer waits: its line under the chat box goes too
  if (card && card.state === "replaced") release(`study:${ref}`);
  const rows = card && Array.isArray(card.rows) ? card.rows : [];
  f.body.innerHTML = rows.length ? rowsHtml(rows, 12)
    : card && card.state === "replaced" ? "" : `<div class="ws-quiet">Opus is choosing the three meshes.</div>`;
  const wantsProceed = Array.isArray(card && card.buttons) && card.buttons.includes("proceed");
  let replaced = false;

  function update(study) {
    if (!wantsProceed) return;
    if (study && study.status && study.status !== "waiting_proceed") {
      release(`study:${ref}`);
      f.foot.innerHTML = "";
      f.state.innerHTML = `<span class="ws-done">✓ Started</span><span class="ws-sep">·</span>`
        + `<button type="button" class="ws-link ws-show-study">Show the study</button>`;
      f.state.querySelector(".ws-show-study").addEventListener("click", () => deps.showStudy && deps.showStudy(ref));
      return;
    }
    if (replaced || f.foot.querySelector(".ws-proceed")) return;
    f.foot.appendChild(waitFor(`study:${ref}`, f.card, { study: ref }, {
      onSent: () => { f.state.innerHTML = `<span class="ws-quiet">Starting…</span>`; },
      onReplaced: () => { replaced = true; f.state.innerHTML = `<span class="ws-quiet">Replaced by your message</span>`; },
    }));
  }
  // the record first, so a family card from the history never flashes a stale Proceed
  if (wantsProceed && ref && deps.getStudy) Promise.resolve(deps.getStudy(ref)).then((s) => update(s || null)).catch(() => update(null));
  else update(null);
  return { update, el: f.card };
}
