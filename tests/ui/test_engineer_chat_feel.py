# Responsibility: Verify the chat-feel request (Areen, 15 Dec) in the page: the engineer's reply reads as formatted
# text (paragraphs, real bullet and numbered lists, bold, a table; never raw HTML, never " - **X:**" run into one
# line); while it works, its status lines stand where the reply will be and the checked reply takes their place,
# typed out quickly; nothing of the reply shows before the server hands it over whole; with the chat push up, a
# reply shows the moment it is ready though the poll is slow; a reopened conversation shows a reply whole.
# Boundaries: the page's own wiring (ui/js/shell/composer.js engineerLater, render/stage.js, render/thinking.js,
# render/reveal.js, core/format.js mdChat); only the network and the socket are stood in for.
from __future__ import annotations

import json

import pytest
from tests.ui.test_run_in_chat import INTAKE, _history, _say, _stub, _talk

pytestmark = pytest.mark.ui

REPLY = ("The plate is meshed with 20,402 quadratic tetrahedra, which have 36,016 nodes. - **Plate:** median 1.67 mm."
         " - **Holes:** 0.60 mm.\n\n"
         "What changed:\n1. Holes finer\n2. Plate *coarser*\n\n"
         "| Where | Target | Measured |\n|---|---|---|\n| Holes | 0.6 mm | 0.60 mm |\n| Plate | 2 mm | 1.67 mm |\n\n"
         "<script>window.__RAN = 1</script><img src=x onerror=\"window.__RAN = 2\">")

# the engineer's reply route and its push, stood in for: `doing` lines while it works, then the reply
ENGINEER = r"""(() => {
  const c = window.__EN = __CFG__;
  c.polls = 0; c.seenEarly = false; c.sockets = [];
  const json = (x, s) => Promise.resolve(new Response(JSON.stringify(x),
    {status: s || 200, headers: {'Content-Type': 'application/json'}}));
  const real = window.fetch;
  window.fetch = (u, o) => {
    const s = String(u);
    if (s.includes('/api/v1/ws/chat-ticket')) return c.push ? json({ticket: 't1', expires_in_seconds: 30})
                                                            : json({detail: 'not here'}, 503);
    if (s.includes('/api/v1/chat/engineer/')) {
      c.polls += 1;
      // nothing of the reply may stand in the page while the server still says it is thinking
      if (document.getElementById('cc').innerText.includes('20,402')) c.seenEarly = true;
      if (!c.ready) return json({status: 'thinking', ...(c.doing ? {doing: c.doing} : {})});
      return json({status: 'done', reply: c.reply});
    }
    return real(u, o);
  };
  class FakeSocket {
    constructor(url) { this.url = url; c.sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
    close() { this.closed = true; this.onclose && this.onclose(); }
    push(d) { this.onmessage && this.onmessage({data: JSON.stringify(d)}); }
  }
  window.WebSocket = FakeSocket;
})();"""

BUBBLE = "(document.querySelector('#cc .im-pending .tk-w') || {}).textContent || ''"


def _engineer(live, cfg):
    live.evaluate(ENGINEER.replace("__CFG__", json.dumps(cfg)))


def _a_conversation(live, session, poll_ms):
    cfg = {"jobs": {}, "history": {session: _history(session, [{"role": "assistant", "content": INTAKE[0]}])},
           "replies": [{"session_id": session, "reply": "", "reply_later": True, "engineer_reply": "k1"}]}
    live.evaluate(_stub(cfg))
    live.evaluate("""(async () => { (await import('/static/js/shell/composer.js')).setEngineerPoll(__MS__); })()"""
                  .replace("__MS__", str(poll_ms)))
    _talk(live, session, INTAKE[:1])


def test_a_reply_reads_as_formatted_text_and_never_as_raw_html(live):
    got = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const g = Stage.chat('assistant', __R__);
      const t = g.querySelector('.txt');
      // (the page writes "1.67 mm" with a no-break space: read with plain spaces)
      const P = (el) => el.innerText.replace(/[\u00a0\u202f]/g, ' ');
      return {lead: P(t.querySelector('p')),
              bullets: [...t.querySelectorAll('ul li')].map(P),
              bold: [...t.querySelectorAll('ul li strong')].map(P),
              numbered: [...t.querySelectorAll('ol li')].map(P),
              em: P(t.querySelector('ol em') || t),
              head: [...t.querySelectorAll('table thead th')].map(P),
              rows: [...t.querySelectorAll('table tbody tr')].map((r) => [...r.cells].map(P)),
              scripts: t.querySelectorAll('script, img').length, ran: window.__RAN || 0,
              flat: P(t).includes('nodes. - Plate'), text: P(t)};
    })()""".replace("__R__", json.dumps(REPLY)))
    assert got["lead"].startswith("The plate is meshed with 20,402") and not got["flat"], got
    assert got["bullets"] == ["Plate: median 1.67 mm.", "Holes: 0.60 mm."] and got["bold"] == ["Plate:", "Holes:"], got
    assert got["numbered"] == ["Holes finer", "Plate coarser"] and got["em"] == "coarser", got
    assert got["head"] == ["Where", "Target", "Measured"], got
    assert got["rows"] == [["Holes", "0.6 mm", "0.60 mm"], ["Plate", "2 mm", "1.67 mm"]], got
    # the reply's own markup is shown as words, never run
    assert got["scripts"] == 0 and got["ran"] == 0 and "<script>" in got["text"], got


def test_status_lines_stand_until_the_checked_reply_takes_their_place_typed_out(live):
    session = "cf-poll"
    _a_conversation(live, session, 60)
    _engineer(live, {"reply": REPLY, "doing": "", "ready": False, "push": False})
    _say(live, "finer holes please")
    live.wait_for("document.querySelector('#cc .im-pending')", what="the working mark")
    live.evaluate("window.__EN.doing = 'Looking at the part…'")
    live.wait_for(BUBBLE + " === 'Looking at the part…'", what="the first status line")
    live.evaluate("window.__EN.doing = 'Building mesh 1…'")
    live.wait_for(BUBBLE + " === 'Building mesh 1…'", what="the next status line")
    # the mesher's words cycle every 2.6 s; a status line stays put while it is the latest
    held = live.evaluate("new Promise(r => setTimeout(() => r(" + BUBBLE + "), 3000))")
    assert held == "Building mesh 1…", held
    live.evaluate("window.__EN.ready = true")
    live.wait_for("document.querySelector('#cc .txt.typing')", what="the reply typing out")
    mid = live.evaluate("""(() => { const t = document.querySelector('#cc .txt.typing');
      return {hidden: t.querySelectorAll('.rw:not(.on)').length, all: t.querySelectorAll('.rw').length,
              pending: !!document.querySelector('#cc .im-pending')}; })()""")
    assert mid["all"] > 10 and mid["hidden"] > 0 and not mid["pending"], mid
    live.wait_for("!document.querySelector('#cc .txt.typing')", timeout=5, what="the reveal to finish")
    end = live.evaluate("""(() => { const t = [...document.querySelectorAll('#cc .im.assistant .txt')].pop();
      return {rw: t.querySelectorAll('.rw').length, li: t.querySelectorAll('ul li').length,
              th: t.querySelectorAll('th').length, early: window.__EN.seenEarly,
              statusLeft: document.getElementById('cc').innerText.includes('Building mesh 1…')}; })()""")
    assert end == {"rw": 0, "li": 2, "th": 3, "early": False, "statusLeft": False}, end


def test_the_reveal_is_quick(live):
    took = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const t0 = performance.now();
      const g = Stage.chat('assistant', __R__, undefined, {typed: true});
      await new Promise((r) => { const w = () => g.querySelector('.txt.typing') ? setTimeout(w, 20) : r(); w(); });
      return performance.now() - t0;
    })()""".replace("__R__", json.dumps(REPLY)))
    assert 400 < took < 2500, took


def test_with_the_push_up_a_reply_shows_the_moment_it_is_ready(live):
    session = "cf-push"
    _a_conversation(live, session, 60000)       # the poll alone would take a minute
    _engineer(live, {"reply": REPLY, "doing": "", "ready": False, "push": True})
    _say(live, "finer holes please")
    live.wait_for("window.__EN.sockets.length === 1", what="the chat socket")
    url = live.evaluate("window.__EN.sockets[0].url")
    assert "/api/v1/ws/chat/cf-push/stream?ticket=t1" in url, url
    live.evaluate("window.__EN.sockets[0].push({key: 'k1', status: 'thinking', doing: 'Measuring the holes…'})")
    live.wait_for(BUBBLE + " === 'Measuring the holes…'", timeout=3, what="the pushed status line")
    # another message's push says nothing here
    live.evaluate("window.__EN.sockets[0].push({key: 'k9', status: 'thinking', doing: 'Not this one…'})")
    assert live.evaluate(BUBBLE) == "Measuring the holes…"
    live.evaluate("window.__EN.ready = true; window.__EN.sockets[0].push({key: 'k1', status: 'done'})")
    live.wait_for("document.getElementById('cc').innerText.includes('20,402')", timeout=3,
                  what="the reply, fetched as soon as it was pushed ready")
    assert live.evaluate("window.__EN.sockets[0].closed") is True       # nothing more owed: the socket closes


def test_a_reopened_conversation_shows_a_reply_whole(live):
    got = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const g = Stage.chat('assistant', __R__);
      const t = g.querySelector('.txt');
      return {typing: t.classList.contains('typing'), rw: t.querySelectorAll('.rw').length,
              li: t.querySelectorAll('ul li').length};
    })()""".replace("__R__", json.dumps(REPLY)))
    assert got == {"typing": False, "rw": 0, "li": 2}, got
