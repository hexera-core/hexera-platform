// Responsibility: Plug the Compare window and the comparison card into the workspace.
// Boundaries: through the registry and the workspace API it is handed; index.js hands it the real ones.

import { compareWindow } from "./window.js";
import { renderCompareCard, compareButton } from "./card.js";

export function install(reg, api, { loadVtk } = {}) {
  if (reg.css) { reg.css("/static/css/ws_measures.css"); reg.css("/static/css/ws_compare.css"); }
  const win = compareWindow({
    gridSurface: api.gridSurface, listBuilds: api.listBuilds,
    currentPart: reg.currentPart, openWindow: reg.openWindow, loadVtk,
  });
  reg.registerWindow(win);
  reg.registerCard("compare", { render: renderCompareCard, onButton: compareButton(reg.openWindow) });
  return win;
}
