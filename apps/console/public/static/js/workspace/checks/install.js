// Responsibility: Plug the Checks window into the workspace.
// Boundaries: through the registry and the workspace API it is handed; index.js hands it the real ones.

import { checksWindow } from "./window.js";

export function install(reg, api) {
  if (reg.css) reg.css("/static/css/ws_checks.css");
  const win = checksWindow({
    getBuild: api.getBuild, fields: api.fields,
    currentPart: reg.currentPart, openWindow: reg.openWindow,
  });
  reg.registerWindow(win);
  return win;
}
