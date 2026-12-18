// Responsibility: Draw the head of the shown build in the facts panel (F4): "Build #7 · Passed · hex core", its five
//                 steps with their times (or "Reused"), and Opus's tries folded under one line.
// Boundaries: DOM for the header only. "Tag as version" tags nothing: it hands its words to the chat (onAsk).
import { esc } from "../../core/format.js";
import { engineShort, ordinal, statusRole, stepTime } from "../frame/format.js";

/** "Opus tried 3, kept the 2nd" - only when Opus built more than one try inside this build. */
export function triesLine(tries) {
  const t = Array.isArray(tries) ? tries : [];
  if (t.length < 2) return "";
  const k = t.findIndex((x) => x.kept);
  return `Opus tried ${t.length}${k >= 0 ? `, kept the ${ordinal(k + 1)}` : ""}`;
}

export function buildHeaderHtml(b) {
  if (!b) return "";
  const role = statusRole(b.status);
  const eng = engineShort(b.engine);
  const steps = Array.isArray(b.steps) ? b.steps : [];
  const rows = steps.map((s) => {
    const t = s.reused ? "Reused" : (s.seconds == null ? (b.status === "building" ? "now" : "") : stepTime(s.seconds));
    return `<li><span>${esc(s.name)}</span><span class="bh-t${s.reused ? " bh-reused" : ""}">${esc(t)}</span></li>`;
  }).join("");
  const tl = triesLine(b.tries);
  const tries = tl ? `<details class="bh-tries"><summary>${esc(tl)}</summary><ol>${b.tries.map((x) =>
    `<li${x.kept ? ' class="bh-kept"' : ""}><span>${x.kept ? "Kept" : "Not kept"}</span> ${esc(x.why || "")}</li>`).join("")}</ol></details>` : "";
  return `<div class="bh" data-n="${b.number}">`
    + `<div class="bh-top"><h3 class="bh-title">Build #${b.number}`
    + ` · <span class="bh-word" data-role="${role}">${esc(b.status_words || b.status)}</span>`
    + `${eng ? ` · <span class="bh-eng">${esc(eng)}</span>` : ""}</h3>`
    + `${b.status === "building" ? "" : `<button type="button" class="bh-tag" data-n="${b.number}">Tag as version</button>`}</div>`
    + (rows ? `<div class="bh-h">Steps</div><ol class="bh-steps">${rows}</ol>` : "")
    + tries
    + `</div>`;
}

/** Draw the header into `host`; `onAsk(text)` takes "Tag #7 as a version" to the chat box. */
export function renderBuildHeader(host, b, { onAsk } = {}) {
  host.innerHTML = buildHeaderHtml(b);
  const tag = host.querySelector(".bh-tag");
  if (tag && onAsk) tag.addEventListener("click", () => onAsk(`Tag #${b.number} as a version`));
}
