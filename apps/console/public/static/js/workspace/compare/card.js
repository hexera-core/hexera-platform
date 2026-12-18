// Responsibility: The comparison card in the chat (contract Card, kind "compare"): the title, two small pictures from
// the same camera, what changed (one row per setting or number: its label, then one value per build in ref order),
// and "Open comparison".
// Boundaries: draws the card from the card record only; never a number that is not in it. Buttons are elements with
// data-button: B1's registry sends "open_outputs" / "show_in_viewer" / "proceed" to B1 and the rest to onButton. A
// compare card's "show_in_viewer" is drawn as "open_comparison" here: its ref is a list of builds, which the viewer's
// own button would not open.

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const BUTTON_WORDS = { open_comparison: "Open comparison", show_in_viewer: "Show in Viewer", open_outputs: "Outputs" };

/** The build numbers a compare card is about. */
export function cardBuilds(card) {
  const raw = (card && (card.builds || card.ref)) || [];
  return (Array.isArray(raw) ? raw : [raw]).map(Number).filter((n) => Number.isInteger(n) && n > 0);
}

/** "Compared #2 and #4" / "Compared #2, #4 and #7" when the record has no title. */
export function titleFor(card) {
  if (card && card.title) return String(card.title);
  const b = cardBuilds(card).map((n) => `#${n}`);
  if (!b.length) return "Comparison";
  return `Compared ${b.length > 1 ? b.slice(0, -1).join(", ") + " and " + b[b.length - 1] : b[0]}`;
}

export function renderCompareCard(el, card) {
  const builds = cardBuilds(card);
  const pics = (Array.isArray(card.pictures) ? card.pictures : []).slice(0, 2)
    .map((p, i) => (p && p.url ? { ...p, n: Number(p.build) || builds[i] } : null)).filter(Boolean);
  const rows = (Array.isArray(card.rows) ? card.rows : []).filter((r) => Array.isArray(r) && r.length >= 2);
  const buttons = [];
  for (const b of (Array.isArray(card.buttons) ? card.buttons : [])) {
    const name = b === "show_in_viewer" && builds.length >= 2 ? "open_comparison" : b;
    if (BUTTON_WORDS[name] && !buttons.includes(name)) buttons.push(name);
  }
  if (builds.length >= 2 && !buttons.includes("open_comparison")) buttons.unshift("open_comparison");
  // one value per build: a table with the builds as columns; a value unlike the first build's reads brighter
  const cols = rows.length && rows.every((r) => r.length === builds.length + 1) && builds.length >= 2 ? builds.length : 0;
  el.classList.add("ws-ccard");
  el.innerHTML = `
    <div class="ws-ccard-t" title="${esc(titleFor(card))}">${esc(titleFor(card))}</div>
    ${pics.length ? `<div class="ws-ccard-pics">${pics.map((p) => {
      const n = p.n;
      const cap = p.caption || (n ? `#${n}` : "");
      return `<figure>${n ? `<button type="button" class="ws-ccard-pic" data-button="open_build" data-build="${n}" aria-label="Open #${n} in the Viewer">` : "<div class=\"ws-ccard-pic\">"}
          <img src="${esc(p.url)}" alt="${esc(cap)}" loading="lazy" decoding="async">${n ? "</button>" : "</div>"}
          <figcaption title="${esc(cap)}">${esc(cap)}</figcaption></figure>`;
    }).join("")}</div>` : ""}
    ${cols ? `<div class="ws-ccard-grid" role="table" style="--n:${cols}">
        <div class="ws-ccard-h" role="row"><span role="columnheader"></span>${builds.map((n) => `<span role="columnheader">#${n}</span>`).join("")}</div>
        ${rows.map(([k, ...v]) => `<div role="row"><span class="k" role="rowheader" title="${esc(k)}">${esc(k)}</span>${v.map((x, i) =>
          `<span role="cell" class="${i && String(x) !== String(v[0]) ? "chg" : ""}" title="${esc(x)}">${esc(x)}</span>`).join("")}</div>`).join("")}
      </div>`
    : rows.length ? `<dl class="ws-ccard-rows">${rows.map(([k, ...v]) =>
      `<div><dt title="${esc(k)}">${esc(k)}</dt><dd title="${esc(v.join(" → "))}">${arrows(v.join(" → "))}</dd></div>`).join("")}</dl>` : ""}
    ${card.more > 0 ? `<p class="ws-ccard-more">${esc(card.more)} more in the comparison</p>` : ""}
    ${buttons.length ? `<div class="ws-ccard-b">${buttons.map((b, i) =>
      `<button type="button" class="ws-ccard-btn${i ? "" : " primary"}" data-button="${esc(b)}">${esc(BUTTON_WORDS[b])}</button>`).join("")}</div>` : ""}`;
  el.querySelectorAll("img").forEach((img) => {
    img.addEventListener("error", () => { const f = img.closest("figure"); if (f) f.classList.add("ws-ccard-nopic"); }, { once: true });
  });
}

/** "5.0 → 4.0 mm": the arrow set apart so old and new read as two values. */
function arrows(v) {
  const s = esc(v);
  return s.replace(/\s*(→|-&gt;)\s*/g, ' <span class="ws-ccard-arrow" aria-label="to">→</span> ');
}

/** The measure the pictures were coloured by, when the record names it (card.measure, or the pictures' file name). */
export function cardMeasure(card) {
  if (card && typeof card.measure === "string" && card.measure) return card.measure;
  const url = card && Array.isArray(card.pictures) && card.pictures[0] && String(card.pictures[0].url || "");
  const m = url && /\/compare\/[^/]*?-([a-z][a-z0-9_]*)-[a-z]+\.png(?:\?|$)/.exec(url);
  return m ? m[1] : undefined;
}

/** What a button does: Open comparison opens the grid on the card's builds; a picture opens its build alone. */
export function compareButton(openWindow) {
  return (name, card, ctx) => {
    if (name === "open_comparison") openWindow("compare", { builds: cardBuilds(card), colour_by: cardMeasure(card) });
    if (name === "open_build") {
      const n = Number(ctx && ctx.button && ctx.button.dataset ? ctx.button.dataset.build : NaN);
      if (Number.isInteger(n) && n > 0) openWindow("viewer", { builds: [n] });
    }
  };
}
