// Responsibility: The small `plot` card in the chat: "4 plots in the Plot window", one line per plot; a line opens the
//                 Plot window at that plot.
// Boundaries: draws the card the server sent (rows filled by code from the record) and nothing else; opening a window
//             goes through the injected openWindow.

function h(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c);
  return n;
}

/** What opening line i shows: its PlotSpec when the card's ref carries one, else just the window. */
function argsFor(card, i) {
  const ref = card && card.ref;
  const spec = Array.isArray(ref) ? ref[i] : ref && Array.isArray(ref.plots) ? ref.plots[i] : null;
  return spec && typeof spec === "object" && typeof spec.kind === "string" ? { plot: spec } : {};
}

export function renderPlotCard(el, card, { openWindow = () => {} } = {}) {
  const rows = Array.isArray(card && card.rows) ? card.rows : [];
  const n = rows.length + (Number(card && card.more) > 0 ? Number(card.more) : 0);
  const title = (card && card.title) || `${n} plot${n === 1 ? "" : "s"} in the Plot window`;
  const lines = rows.map((r, i) => {
    const [k, v] = Array.isArray(r) ? r : [String(r ?? ""), ""];
    return h("li", {}, h("button", { type: "button", class: "wsp-card-row", title: String(k ?? ""),
                                     onclick: () => openWindow("plot", argsFor(card, i)) },
      h("span", { class: "wsp-card-k" }, String(k ?? "")),
      v !== undefined && v !== null && v !== "" ? h("span", { class: "wsp-card-v" }, String(v)) : null));
  });
  const more = Number(card && card.more) > 0
    ? h("button", { type: "button", class: "wsp-card-more", onclick: () => openWindow("plot", {}) },
        `${card.more} more in the Plot window`)
    : null;
  el.classList.add("wsp-card");
  el.replaceChildren(h("div", { class: "wsp-card-t" }, title), lines.length ? h("ul", { class: "wsp-card-rows" }, lines) : null,
                     more);
  return el;
}
