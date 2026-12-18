// Responsibility: Package 02's share of the chat (spec F2): the build and step cards, the step lines each Opus reply
// keeps, the answer under its question, the "About #N" line on the message a context went with, and Stop / Send now /
// Send while Opus works.
// Boundaries: it plugs in only through workspace/registry.js and api/workspace.js (no fetch of its own); markup comes
// from fact_card.js and step_lines.js, the buttons from controls.js. Loaded by workspace/plugins.js.

import {
  chat, css, currentPart, getContext, onChoice, onHistoryMessage, onPush, openWindow, registerCard,
} from "../registry.js";
import { stopStudy } from "../../api/workspace.js";
import { renderFactCard } from "./fact_card.js";
import { aboutHtml, answeredHtml, drawSteps } from "./step_lines.js";
import { mountControls } from "./controls.js";

css("ws_chat.css");

/* ------------------------------------------------------------------ cards */
const factCard = {
  render: (el, card) => renderFactCard(el, card),
  // "N more": the whole build, in the Builds window
  onButton: (name, card) => { if (name === "more" && card && card.ref != null) openWindow("builds", { builds: [card.ref] }); },
};
registerCard("build", factCard);
registerCard("step", factCard);

/* ------------------------------------------------------------------ the message's own extras */
/* the user's message right above an Opus message (cards and queued lines between are passed over) */
function userAbove(el) {
  let p = el && el.previousElementSibling;
  while (p && (p.classList.contains("im-card") || p.classList.contains("qc"))) p = p.previousElementSibling;
  return p && p.classList.contains("im") && p.classList.contains("user") && !p.classList.contains("wsx-queued") ? p : null;
}

function drawAbout(userEl, ctx) {
  if (!userEl || userEl.querySelector(".wsx-about")) return;
  const html = aboutHtml(ctx);
  if (!html) return;
  const who = userEl.querySelector(":scope > .who");
  if (who) who.insertAdjacentHTML("afterend", html);
  else userEl.insertAdjacentHTML("afterbegin", html);
}

onHistoryMessage((msg, el) => {
  if (!msg || !el) return;
  drawSteps(el, msg.steps);
  if (msg.about) drawAbout(userAbove(el), msg.about);
});

/* THE ANSWER UNDER ITS QUESTION: on a reload, under the Opus message that asked; live, in place of the buttons */
onChoice((info, el) => {
  if (!info || !el || info.answer == null || info.answer === "") return;
  const html = answeredHtml(info.answer);
  if (!html) return;
  if (el.classList.contains("qc")) {            // the buttons the user just pressed: the answer takes their place
    el.classList.add("wsx-picked");
    el.innerHTML = html;
    return;
  }
  if (el.querySelector(":scope > .wsx-answered")) return;
  const txt = el.querySelector(":scope > .txt");
  if (txt) txt.insertAdjacentHTML("afterend", html);
  else el.insertAdjacentHTML("beforeend", html);
});

/* ------------------------------------------------------------------ the live "About" line on a sent message */
/* a message goes with the chip's context: once its bubble is drawn, it carries the same line a reload shows */
function labelNext(ctx) {
  if (!ctx || !Object.keys(ctx).length) return;
  const before = document.querySelectorAll("#cc .im.user:not(.wsx-queued)").length;
  let tries = 0;
  const look = () => {
    const users = document.querySelectorAll("#cc .im.user:not(.wsx-queued)");
    if (users.length > before) { drawAbout(users[users.length - 1], ctx); return; }
    if (++tries < 20) requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
}

/* ------------------------------------------------------------------ Stop / Send now / Send */
function mount() {
  const ctl = mountControls({
    chat, getContext, currentPart, stopStudy, labelNext,
    input: () => document.getElementById("chat-input"),
    list: () => document.getElementById("cc"),
  });
  if (!ctl) return false;
  onPush("study", (msg) => { if (msg && msg.study) ctl.setStudy(msg.study); });
  return true;
}
if (!mount()) {
  // the composer binds the chat a moment after the page's modules load
  let tries = 0;
  const again = () => { if (!mount() && ++tries < 40) setTimeout(again, 250); };
  setTimeout(again, 0);
}
