# Responsibility: Verify review 4's console item: a message sent while a run goes keeps its reply's poll going until
# the server says what became of it at the run's end - well past the old 60 seconds - and then says that line and
# draws the change run's box after it, as for a change typed on the result. No separate timer: the reply's own poll.
# Boundaries: the page's own wiring (ui/js/shell/composer.js engineerLater, ui/js/main.js adoptChange); only the
# network is stood in for, and the poll's pace is quickened through the composer's support hook.
from __future__ import annotations

import json

import pytest
from tests.ui.test_run_in_chat import INTAKE, READ, _history, _job, _say, _stub, _talk

pytestmark = pytest.mark.ui

# the engineer's reply poll, stood in for: `waiting` answers of "waiting", then the run's follow-up line
ENGINEER = r"""(() => {
  const c = window.__RB;
  c.polls = 0;
  const real = window.fetch;
  window.fetch = (u, o) => {
    if (String(u).includes('/api/v1/chat/engineer/')) {
      c.polls += 1;
      const done = {status: 'done', reply: c.reply};
      const body = c.polls > c.waiting ? {...done, followup: c.followup} : {...done, followup: 'waiting'};
      return Promise.resolve(new Response(JSON.stringify(body), {status: 200,
        headers: {'Content-Type': 'application/json'}}));
    }
    return real(u, o);
  };
})();"""

LINE = ("This run did not deliver a mesh. Now trying again with the change you sent while it was building: "
        "“make it 2 mm instead”.")


def test_a_message_sent_during_a_run_gets_its_follow_up_however_long_the_run_takes(live):
    first, second, session = "fu-first", "fu-second", "fu-sess"
    said = [{"role": "assistant", "content": INTAKE[0]}, {"role": "user", "content": "yes, proceed", "job_id": first}]
    cfg = {"jobs": {first: _job(first, session), second: _job(second, session)},
           "history": {session: _history(session, said)},
           "replies": [{"session_id": session, "done": True, "job_id": first, "reply": "queued"},
                       {"session_id": session, "reply": "", "reply_later": True, "engineer_reply": "k1",
                        "done": True, "job_id": first}],
           # more "waiting" answers than the old wait's 30 tries
           "waiting": 40, "reply": "Noted: that goes into the next version.",
           "followup": {"line": LINE, "job_id": second, "change_of": first}}
    live.evaluate(_stub(cfg))
    live.evaluate(ENGINEER)
    live.evaluate("""(async () => { (await import('/static/js/shell/composer.js')).setEngineerPoll(40); })()""")
    _talk(live, session, INTAKE[:1])
    _say(live, "yes, proceed")
    live.wait_for("document.querySelector('#cc .proc')", what="the run's box")
    _say(live, "make it 2 mm instead")
    live.wait_for("document.getElementById('cc').innerText.includes('Noted: that goes into the next version.')",
                  what="the engineer's reply")
    # the run ends without a mesh; its end's line comes later still
    live.evaluate("""(() => { Object.assign(window.__RB.jobs['__J__'],
      {status: 'failed', ended_at: new Date().toISOString()}); })()""".replace("__J__", first))
    # (the page writes "2 mm" with a non-breaking space: compared with plain spaces)
    live.wait_for("document.getElementById('cc').innerText.replace(/\\u00a0/g, ' ').includes(__L__)"
                  .replace("__L__", json.dumps(LINE)), timeout=60, what="the follow-up line")
    live.wait_for("document.querySelectorAll('#cc .proc').length === 2", timeout=30, what="the change run's box")
    seen = live.evaluate(READ)
    seen["order"] = [o.replace("\u00a0", " ") for o in seen["order"]]
    polls = live.evaluate("window.__RB.polls")
    assert polls > 40, polls
    order = seen["order"]
    # said once each, in order: the reply, then the line, then the change run's box
    assert order.count("A:" + LINE) == 1 and order.count("A:Noted: that goes into the next version.") == 1, order
    assert order.index("A:Noted: that goes into the next version.") < order.index("A:" + LINE), order
    assert order[-1].startswith("BOX:") and order.index("A:" + LINE) < len(order) - 1, order
    # the message sent during the run drew no second box for the run already going: two boxes, that run and the change
    assert len([o for o in order if o.startswith("BOX:")]) == 2, order
    # and the poll stops once settled
    after = live.evaluate("new Promise(r => setTimeout(() => r(window.__RB.polls), 400))")
    assert after == polls, (polls, after)
