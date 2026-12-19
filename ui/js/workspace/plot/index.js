// Responsibility: Plug the Plot window and the `plot` chat card into the workspace: register them, load their
//                 stylesheet, and read the plots again when a build finishes.
// Boundaries: wiring only, through the workspace registry and the workspace api module; the window and the card are
//             in their own modules.
import { css, currentPart, onPush, onViewer, openViewers, openWindow, registerCard, registerWindow, setContext }
  from "../registry.js";
import * as api from "../../api/workspace.js";
import { createLighter } from "./light.js";
import { renderPlotCard } from "./plot_card.js";
import { createPlotWindow } from "./plot_window.js";

const ICON = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" '
  + 'stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 2.5v11h11"/>'
  + '<circle cx="6" cy="9.5" r="1"/><circle cx="9" cy="6.5" r="1"/><circle cx="12" cy="4.5" r="1"/></svg>';

css("/static/css/ws_plot.css");

const win = createPlotWindow({ api, openWindow, setContext, currentPart,
                                light: createLighter({ openViewers, onViewer }) });

registerWindow({
  id: "plot", label: "Plot", icon: ICON, order: 40,
  mount: (el, ctx) => win.mount(el, ctx),
  show: (args, ctx) => win.show(args, ctx),
  unmount: () => win.unmount(),
});

registerCard("plot", { render: (el, card) => renderPlotCard(el, card, { openWindow }) });

// a build that finishes is a new point: read the plots again (once, after a burst of pushes)
onPush("worker", (m) => {
  const st = m && m.worker && m.worker.state;
  if (st === "done" || st === "failed") win.refreshSoon();
});
onPush("card", (m) => {
  if (m && m.card && m.card.kind === "build") win.refreshSoon();
});

export { win as plotWindow };
