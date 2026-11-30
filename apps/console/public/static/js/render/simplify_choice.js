// Responsibility: The FEA stage's "Simplify for faster solves" box - drawn where the deployment offers CAD simplification,
//                 read on confirm.
// Owns: the box's markup and how a form's answer becomes the confirm body's `simplify`.
// Boundaries: the proposal says whether it is offered (`simplify_available`) and what was confirmed (`simplify`);
//             render/fea_form.js places it and adds what it reads to the body it already sends. It removes nothing:
//             the worker decides what is safe to remove, feature by feature, with a local simulation check.

import { esc } from "../core/format.js";

/** The words, kept in one place so the stage and its tests say the same thing. */
export const SIMPLIFY_WORDS = {
  label: "Simplify for faster solves",
  help: "Small holes and fillets that barely change the result may be removed before meshing. Each one is checked "
    + "with a local simulation under a standard test load and removed only if stiffness changes by under 0.1%. "
    + "Loads you apply on or right next to a removed feature can move your result more. You get the simplified STEP too.",
};

/** Whether the stage offers the box, and whether it starts ticked (what was confirmed before; unticked otherwise). */
export function simplifyOf(p) {
  const q = p || {};
  return { offered: q.simplify_available === true, on: q.simplify === true };
}

/** The box as HTML, or "" where the deployment does not offer simplification. */
export function simplifyChoiceHtml(p) {
  const c = simplifyOf(p);
  if (!c.offered) return "";
  return `<fieldset class="rc-choice sc-choice">
      <legend class="rc-k">Simplification</legend>
      <label class="rc-auto sc-opt">
        <input type="checkbox" class="sc-box" name="fea-simplify" aria-describedby="sc-help"${c.on ? " checked" : ""}>
        <span>${esc(SIMPLIFY_WORDS.label)}
          <span class="rc-opt-h" id="sc-help">${esc(SIMPLIFY_WORDS.help)}</span></span>
      </label>
    </fieldset>`;
}

/** What the form says: `{simplify: true|false}` where the box is shown, {} where it is not. */
export function readSimplifyChoice(root) {
  const box = root && root.querySelector ? root.querySelector('input[name="fea-simplify"]') : null;
  return box ? { simplify: !!box.checked } : {};
}
