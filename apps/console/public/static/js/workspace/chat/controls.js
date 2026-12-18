// Responsibility: Stop, Send now and Send while Opus works (spec F2). While a turn runs the composer shows Stop; with
// words in the box it also shows Send now (stops the turn, then sends). The send hexagon stays Send: during a turn it
// queues the message, drawn greyed at the foot of the chat, and sends it when the turn ends - in the order typed.
// With no turn but a study running, Stop stops the study.
// Boundaries: it talks to the chat only through the registry's `chat` (send, turnRunning, onTurnState, stopTurn,
// interceptSend, controlsHost) and to a study through api/workspace.js; it draws only its buttons and the queued lines.

import { esc } from "../../core/format.js";

const STOP_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="4.5" y="4.5" width="7" height="7" rx="1"/></svg>';

/* deps: {chat, getContext, stopStudy(sid, id), currentPart(), input() -> the chat box, list() -> the chat column,
          labelNext(context) -> marks the next user bubble drawn with what it was about} */
export function mountControls(deps) {
  const { chat } = deps;
  const host = chat.controlsHost && chat.controlsHost();
  if (!host) return null;
  const box = document.createElement("div");
  box.className = "wsx-ctl";
  box.innerHTML = `<button type="button" class="wsx-ctl-btn wsx-stop" data-ctl="stop" hidden aria-label="Stop Opus">`
    + `${STOP_ICON}<span>Stop</span></button>`
    + `<button type="button" class="wsx-ctl-btn wsx-now" data-ctl="now" hidden>Send now</button>`;
  host.appendChild(box);
  const stopBtn = box.querySelector('[data-ctl="stop"]');
  const nowBtn = box.querySelector('[data-ctl="now"]');
  const queue = [];          // [{text, context, el}] in the order typed
  let study = null;          // the study running now ({id}) - Stop stops it when no turn runs
  let stopping = false;
  let sending = false;

  const words = () => { const i = deps.input && deps.input(); return i ? String(i.value || "").trim() : ""; };
  const running = () => Boolean(chat.turnRunning && chat.turnRunning());

  function sync() {
    const busy = running();
    stopBtn.hidden = !(busy || study);
    stopBtn.disabled = stopping;
    stopBtn.querySelector("span").textContent = stopping ? "Stopping…" : "Stop";
    stopBtn.setAttribute("aria-label", busy ? "Stop Opus" : "Stop the study");
    nowBtn.hidden = !(busy && words());
    box.classList.toggle("wsx-on", !stopBtn.hidden || !nowBtn.hidden);
  }

  /* a queued message, greyed at the foot of the chat until it goes */
  function drawQueued(item) {
    const col = deps.list && deps.list();
    if (!col) return;
    const el = document.createElement("div");
    el.className = "im user wsx-queued";
    el.innerHTML = `<div class="who">You <span class="wsx-wait">· sends when Opus finishes</span>`
      + `<button type="button" class="wsx-unqueue" aria-label="Don't send this" title="Don't send this">×</button></div>`
      + `<div class="bub">${esc(item.text)}</div>`;
    el.querySelector(".wsx-unqueue").addEventListener("click", () => {
      const i = queue.indexOf(item);
      if (i >= 0) queue.splice(i, 1);
      el.remove();
    });
    col.appendChild(el);
    el.scrollIntoView({ block: "end", behavior: "auto" });
    item.el = el;
  }

  function enqueue(text, front = false) {
    const item = { text, context: deps.getContext ? deps.getContext() : {} };
    if (front) queue.unshift(item); else queue.push(item);
    drawQueued(item);
    if (front && item.el && queue[1] && queue[1].el) queue[1].el.before(item.el);
    return item;
  }

  /* the turn ended: the first queued message goes (the next waits for its own turn to end) */
  async function flush() {
    if (sending || running() || !queue.length) return;
    sending = true;
    const item = queue.shift();
    if (item.el) item.el.remove();
    if (deps.labelNext) deps.labelNext(item.context);
    try { await chat.send(item.text, { context: item.context }); } catch { /* the chat says it */ }
    sending = false;
    if (!running()) flush();
  }

  // Send while a turn runs: kept and sent after it (the composer clears the box)
  chat.interceptSend((text) => {
    if (!running() && !queue.length) {
      if (deps.labelNext) deps.labelNext(deps.getContext ? deps.getContext() : {});
      return false;
    }
    enqueue(String(text || ""));
    sync();
    return true;
  });

  chat.onTurnState((state) => {
    if (state === "idle") { stopping = false; flush(); }
    sync();
  });

  stopBtn.addEventListener("click", async () => {
    if (stopping) return;
    if (running()) {
      stopping = true; sync();
      try { await chat.stopTurn(); } catch { stopping = false; }
    } else if (study && deps.stopStudy) {
      const part = deps.currentPart ? deps.currentPart() : {};
      stopping = true; sync();
      try { await deps.stopStudy(part.sid, study.id); } catch { /* the study push says how it stands */ }
      stopping = false;
    }
    sync();
  });

  nowBtn.addEventListener("click", async () => {
    const text = words();
    if (!text) return;
    const i = deps.input && deps.input();
    if (i) { i.value = ""; i.dispatchEvent(new Event("input", { bubbles: true })); }
    enqueue(text, true);
    if (running()) {
      stopping = true; sync();
      try { await chat.stopTurn(); } catch { stopping = false; }
    }
    sync();
    flush();
  });

  const inp = deps.input && deps.input();
  if (inp) inp.addEventListener("input", sync);
  sync();
  return {
    el: box,
    queue,
    sync,
    setStudy(s) { study = s && s.status === "running" ? { id: s.id } : (study && s && s.id !== study.id ? study : null); sync(); },
  };
}
