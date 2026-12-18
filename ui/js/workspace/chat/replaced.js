// Responsibility: ONE CARD WAITS (Areen, 18 Dec; application/card_rule): a card a newer one replaced shows "Replaced",
// greyed, with no button, where it stood in the chat. This works live, from the server's "replaced" push of the older
// card, and on a reload, from the history's cards. It covers every card kind: Single mesh (the plan), Mesh family,
// Study, Version, and any kind a package adds. The title is the card's own, as the server wrote it.
// Boundaries: it changes only how the card looks in the chat; it never decides what is replaced (the server's record
// does, and a replaced card can never start whatever the page shows). The card's own package still draws it.

/* the card a push or a history entry names: the same kind and ref (a study's round cards are other cards) */
function matches(el, card) {
  if (!el.classList.contains("im-card")) return false;
  if ((el.dataset.cardKind || "") !== String(card.kind || "")) return false;
  if ((el.dataset.cardRef || "") !== (card.ref == null ? "" : String(card.ref))) return false;
  return card.round == null ? el.dataset.cardRound == null : el.dataset.cardRound === String(card.round);
}

const TITLE = ".sv-card-t, .wsc-title, .wsx-title";

/** Grey `el` as replaced: its title the card's own, "Replaced" beside it, every button gone. */
export function greyCard(el, card) {
  if (!el) return;
  el.dataset.cardState = "replaced";
  el.classList.add("wsx-replaced");
  // its package may draw it again (a study's status, say): it is greyed again, never shown as waiting
  if (!el._wsxReplaced && typeof MutationObserver !== "undefined") {
    el._wsxReplaced = new MutationObserver(() => greyCard(el, card));
    el._wsxReplaced.observe(el, { childList: true, subtree: true });
  }
  const t = el.querySelector(TITLE);
  const title = String((card && card.title) || "").trim();
  // a title of the card's own words only (a build card's title is drawn in parts: it stays as drawn); the words
  // compared leave out the "Replaced" tag, which may sit inside the title
  const words = t ? [...t.childNodes].filter((n) => !(n.classList && n.classList.contains("wsx-replaced-tag")))
    .map((n) => n.textContent).join("").trim() : "";
  if (t && title && !t.classList.contains("wsx-title") && words !== title) {
    t.textContent = title;
    t.setAttribute("title", title);
  }
  for (const b of el.querySelectorAll("button, [data-button]")) {
    b.hidden = true;
    b.setAttribute("tabindex", "-1");
    const foot = b.parentElement;
    if (foot && foot !== el && [...foot.children].every((c) => c.hidden)) foot.hidden = true;
  }
  if (el.querySelector(".wsx-replaced-tag")) return;
  const tag = '<span class="wsx-replaced-tag">Replaced</span>';
  const slot = el.querySelector(".sv-card-state");
  if (slot) slot.innerHTML = tag;
  else if (t) t.insertAdjacentHTML("beforeend", tag);
  else el.insertAdjacentHTML("afterbegin", `<div class="wsx-replaced-line">${tag}</div>`);
}

/** A card of state "replaced" has been drawn as `drawn` (or not drawn: null). The card it names, where it first stood,
 *  is greyed; the copy drawn for the push is taken away. With no earlier card (the plan, whose card was its own
 *  message), the drawn one stays where it came, greyed. Returns the greyed element. */
export function settleReplaced(card, drawn) {
  const list = document.getElementById("cc");
  if (!list || !card || card.state !== "replaced") return null;
  const same = [...list.children].filter((el) => matches(el, card));
  const first = same.find((el) => el !== drawn && !(drawn && (drawn.compareDocumentPosition(el) & 4)));
  const keep = first || drawn || null;
  if (!keep) return null;
  greyCard(keep, card);
  if (drawn && drawn !== keep && drawn.isConnected) drawn.remove();
  return keep;
}

/** (the "card" push) the page has just drawn the pushed card at the foot of the chat */
export function onReplacedPush(card) {
  const list = document.getElementById("cc");
  if (!list || !card || card.state !== "replaced") return null;
  const drawn = [...list.children].reverse().find((el) => matches(el, card)) || null;
  return settleReplaced(card, drawn);
}

/** (an Opus message drawn, live or on a reload) its replaced cards, drawn just after it */
export function onReplacedInMessage(msg, el) {
  for (const card of Array.isArray(msg && msg.cards) ? msg.cards : []) {
    if (!card || card.state !== "replaced") continue;
    let drawn = null;
    for (let n = el && el.nextElementSibling; n; n = n.nextElementSibling) {
      if (matches(n, card)) { drawn = n; break; }
      if (!n.classList.contains("im-card") && !n.classList.contains("wsx-view-card")) break;
    }
    settleReplaced(card, drawn);
  }
}
