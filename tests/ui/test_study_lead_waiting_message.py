# Responsibility: Verify the page shows both answers when a message was sent while Opus was still on the one before it
#   (dev, 18 Dec, session 518ad6c4: "Proceed" typed during "Looking at the part..."): the answer names the message that
#   waited, the page waits for that one too, and each reply is drawn once - whether the page itself sent both messages
#   or was opened again in between.
# Boundaries: the page's own wiring (ui/js/shell/composer.js engineerLater); only the network is stood in for. What the
#   server answers is tests/unit/workspace/test_study_lead_before_build.
from __future__ import annotations

import pytest
from tests.ui.test_run_in_chat import INTAKE, READ, _say, _stub, _talk

pytestmark = pytest.mark.ui

ASK, GO = "coarse, medium and fine", "Proceed"
CARD, READY = "Here is the family card.", "The card is ready. Press Proceed on it to build the three."

# each reply by its key, as it stands now (`c.by`), and how often each was asked for
NET = r"""(() => {
  const c = window.__RB; c.asked = {};
  const real = window.fetch;
  window.fetch = (u, o) => {
    const m = /\/chat\/engineer\/[^/]+\/([^/?]+)/.exec(String(u));
    if (!m) return real(u, o);
    c.asked[m[1]] = (c.asked[m[1]] || 0) + 1;
    return Promise.resolve(new Response(JSON.stringify(c.by[m[1]]), {status: 200,
      headers: {'Content-Type': 'application/json'}}));
  };
})();"""
DONE = {"status": "done", "brief": None, "awaiting_confirmation": False, "followup": None}
THINKING = {"status": "thinking", "doing": "Finishing my first answer, then I'll read this\u2026"}


def _open(live, session: str, replies: list, by: dict) -> None:
    live.evaluate(_stub({"jobs": {}, "history": {}, "by": by, "replies": [
        {"session_id": session, "reply": "", "reply_later": True, "engineer_reply": k, "done": False} for k in replies]}))
    live.evaluate(NET)
    live.evaluate("""(async () => { (await import('/static/js/shell/composer.js')).setEngineerPoll(40); })()""")
    _talk(live, session, INTAKE[:1])


def test_the_message_that_waited_is_answered_after_the_answer_it_waited_for(live):
    _open(live, "wm-both", ["k1", "k2"], {"k1": THINKING, "k2": THINKING})
    _say(live, ASK)
    _say(live, GO)
    live.wait_for("window.__RB.asked.k1 > 1 && window.__RB.asked.k2 > 1", what="both asked for")
    live.evaluate(f"window.__RB.by.k1 = {_js({**DONE, 'reply': CARD, 'next_reply': 'k2'})}")
    live.wait_for(f"document.getElementById('cc').innerText.includes({_js(CARD)})", what="the first answer")
    live.evaluate(f"window.__RB.by.k2 = {_js({**DONE, 'reply': READY})}")
    live.wait_for(f"document.getElementById('cc').innerText.includes({_js(READY)})", what="the second answer")
    live.evaluate("new Promise((r) => setTimeout(r, 400))")
    said = [x for x in live.evaluate(READ)["order"] if x.startswith("A:")]
    assert said[-2:] == ["A:" + CARD, "A:" + READY] and said.count("A:" + READY) == 1, said


def test_a_page_that_knew_only_the_first_message_waits_for_the_second_too(live):
    _open(live, "wm-one", ["j1"], {"j1": {**DONE, "reply": CARD, "next_reply": "j2"}, "j2": {**DONE, "reply": READY}})
    _say(live, ASK)
    live.wait_for(f"document.getElementById('cc').innerText.includes({_js(READY)})", what="the second answer")
    live.evaluate("new Promise((r) => setTimeout(r, 400))")
    said = [x for x in live.evaluate(READ)["order"] if x.startswith("A:")]
    assert said[-2:] == ["A:" + CARD, "A:" + READY] and said.count("A:" + READY) == 1, said
    assert live.evaluate("window.__RB.asked.j2") == 1


def _js(x) -> str:
    import json
    return json.dumps(x)
