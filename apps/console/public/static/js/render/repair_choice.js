// Responsibility: The geometry check's "what should we do with your CAD?" choice - Repair + mesh, Repair CAD only,
//                 Mesh only - and the run's "accept repairs without asking" box: drawn in every CAD form, read on confirm.
// Owns: the choice's markup and how a form's answer becomes the confirm body's `repair_goal` / `repair_auto_accept`.
// Boundaries: words come from core/repair_words.js; the forms (render/geometry_form.js, render/fea_form.js) place it
//             and their readers add what it reads to the body they already send. It decides no repair.

import { esc } from "../core/format.js";
import { CHOICES, choiceKey } from "../core/repair_words.js";

let _n = 0;

/** What the check proposal says about the choice: the goal it carries (the intake may have set it from the chat -
 *  "just fix my STEP"), whether the chat set it, and the run's auto-accept default (the organisation's setting). */
export function choiceOf(p) {
  const q = p || {};
  return {
    goal: choiceKey(q.repair_goal),
    fromChat: !!q.repair_goal && (q.repair_goal_source === "chat" || q.repair_goal_source === "intake"),
    autoAccept: !!q.repair_auto_accept,
    // the organisation's permission (Settings, Meshing): without it the box stays unavailable, and says why
    autoAcceptAllowed: q.repair_auto_accept_allowed !== false,
  };
}

/** The choice as HTML: ONE COMPACT ROW of three options (titles only) with one short line under the one picked,
 *  and the auto-accept box - only where the user may change it: an organisation that keeps larger repairs for
 *  review shows no box at all (a box nobody can tick is clutter), and the run then never skips the review. */
export function repairChoiceHtml(p) {
  const c = choiceOf(p), id = `rc-choice-${++_n}`;
  const opts = CHOICES.map((o) => {
    const oid = `${id}-${o.key}`;
    return `<label class="rc-opt" for="${oid}" title="${esc(o.help)}"><input type="radio" id="${oid}" name="${id}"`
      + ` value="${esc(o.key)}"${o.key === c.goal ? " checked" : ""} aria-describedby="${id}-help">`
      + `<b>${esc(o.label)}</b></label>`;
  }).join("");
  const said = c.fromChat ? `<span class="rc-said">from your message</span>` : "";
  const off = c.goal === "off";
  const auto = c.autoAcceptAllowed ? `<label class="rc-auto">
        <input type="checkbox" class="rc-auto-box"${c.autoAccept ? " checked" : ""}${off ? " disabled" : ""}>
        <span>Skip review of larger repairs</span></label>` : "";
  return `<fieldset class="rc-choice" data-start="${esc(c.goal)}">
      <legend class="rc-k">CAD repair ${said}</legend>
      <div class="rc-opts" role="radiogroup">${opts}</div>
      <div class="rc-opt-h" id="${id}-help">${esc(shortOf(c.goal))}</div>
      ${auto}
    </fieldset>`;
}

/** The one line under the option picked. */
function shortOf(goal) {
  const o = CHOICES.find((x) => x.key === choiceKey(goal));
  return o ? o.short || o.help : "";
}

/** What the form says: `{repair_goal, repair_auto_accept}`, or {} when the form has no choice on it. */
export function readRepairChoice(root) {
  const box = root && root.querySelector ? root.querySelector(".rc-choice") : null;
  if (!box) return {};
  const on = box.querySelector('input[type="radio"]:checked');
  const goal = choiceKey(on ? on.value : box.dataset.start);
  const auto = box.querySelector(".rc-auto-box");
  return { repair_goal: goal, repair_auto_accept: goal !== "off" && !!(auto && auto.checked && !auto.disabled) };
}

/* "Mesh only" repairs nothing, so there is nothing to accept: the box and the one line follow the choice, in
 * every form at once. */
if (typeof document !== "undefined") {
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (!t || !t.matches || !t.matches('.rc-choice input[type="radio"]')) return;
    const fs = t.closest(".rc-choice"), box = fs.querySelector(".rc-auto-box"), help = fs.querySelector(".rc-opt-h");
    if (box) box.disabled = t.value === "off";
    if (help) help.textContent = shortOf(t.value);
  });
}
