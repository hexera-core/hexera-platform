// Responsibility: The empty state's asks (F1, 4.2): a title and three examples of what to say, in the
//                 conversation of a new part, over the chat box.
// Boundaries: markup only. Before upload the examples are fixed text; Opus's part-aware set replaces them when the
//             server serves one (`asks`). Nothing here is a second place to type.
import { esc } from "../../core/format.js";

export const FIXED_ASKS = [
  "FEA mesh, 2 mm on the bolt holes, second-order tets.",
  "External CFD at 40 m/s, y+ about 1 on the wing, under 20 M cells.",
  "Try three base sizes and show me cells against worst shape.",
];

/** `part`: the part's display name once there is one; `asks`: Opus's three lines for it, if served. */
export function emptyAsksHtml({ part = "", asks = null } = {}) {
  const list = Array.isArray(asks) && asks.length ? asks.slice(0, 3) : FIXED_ASKS;
  return `<div class="ws-empty" id="ws-empty">`
    + `<h2 class="ws-empty-title">${esc(part ? `Mesh the ${part.charAt(0).toLowerCase()}${part.slice(1)}` : "Mesh your part")}</h2>`
    + `<p class="ws-empty-lead">Say what you need. For example:</p>`
    + `<ul class="ws-empty-asks">${list.map((a) => `<li>“${esc(a)}”</li>`).join("")}</ul></div>`;
}
