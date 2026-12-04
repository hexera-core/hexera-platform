# Responsibility: Verify a run page holds ONE live socket for its run: attaching twice, switching
# runs, a dropped socket and an ended run never leave a second one open, a reconnect resumes from
# the last event drawn, and no event is drawn twice.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

JOB_A = "0f760f95-1111-4222-8333-444455556666"
JOB_B = "0f760f95-7777-4222-8333-444455556666"

# A fake server: a ticket that takes a moment, a status read, and sockets that are counted. Each
# socket replays the log after its `since`, then stays open until the test drops it.
HARNESS = """
  const S = await import('/static/js/core/state.js');
  const R = await import('/static/js/realtime/stream.js');
  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  const T = {status: {}, log: {}, sockets: [], events: [], ends: 0};
  const realFetch = window.fetch;
  window.fetch = async (url, opts) => {
    const u = String(url);
    const json = (b) => new Response(JSON.stringify(b), {status: 200, headers: {'content-type': 'application/json'}});
    if (u.includes('/api/v1/ws/ticket')) { await wait(150); return json({ticket: 't'}); }
    const m = u.match(/simulation\\/([0-9a-f-]{36})/);
    if (m) return json({id: m[1], status: T.status[m[1]] || 'running', created_at: new Date().toISOString(),
                        started_at: 'x', ended_at: null, artifacts: []});
    return realFetch(url, opts);
  };
  window.WebSocket = class {
    constructor(u) {
      this.url = u; this.readyState = 0;
      this.job = (u.match(/ws\\/([0-9a-f-]{36})\\//) || [])[1];
      this.since = Number(new URL(u, location.href).searchParams.get('since') || 0);
      T.sockets.push(this);
      setTimeout(() => {
        if (this.readyState !== 0) return;
        this.readyState = 1; this.onopen && this.onopen();
        for (const ev of (T.log[this.job] || [])) if (!ev.seq || ev.seq > this.since) this.send(ev);
      }, 20);
    }
    send(ev) { if (this.readyState === 1) this.onmessage && this.onmessage({data: JSON.stringify(ev)}); }
    drop() { this.readyState = 3; setTimeout(() => this.onclose && this.onclose({}), 0); }
    close() { if (this.readyState === 3) return; this.drop(); }
  };
  const open = () => T.sockets.filter(s => s.readyState <= 1).length;
  R.configure({onEvent: (ev) => T.events.push(ev.seq || ev.type), onTerminal: () => { T.ends++; },
               onStatus() {}, onPollTrouble() {}, onPollRecovered() {}, onStreamTrouble() {},
               onStreamRecovered() {}});
"""


def _run(live, body: str):
    return live.evaluate("(async () => {" + HARNESS + body + "})()")


def test_attaching_twice_while_the_ticket_is_asked_for_opens_one_socket(live):
    out = _run(live, f"""
      T.log['{JOB_A}'] = [{{type: 'stage', seq: 1}}, {{type: 'stage', seq: 2}}];
      S.beginRun('{JOB_A}');
      R.start(0); R.start(0); R.start(0);
      await wait(800);
      return {{made: T.sockets.length, open: open(), live: R.liveSockets(), events: T.events}};
    """)
    assert out["made"] == 1, out
    assert out["open"] == 1 and out["live"] == 1, out
    assert out["events"] == [1, 2], out


def test_moving_to_another_run_leaves_no_socket_of_the_old_one(live):
    out = _run(live, f"""
      S.beginRun('{JOB_A}'); R.start(0);
      await wait(400);
      S.beginRun('{JOB_B}'); R.start(0);
      await wait(3500);                                  // longer than the first reconnect wait
      const of = (j) => T.sockets.filter(s => s.job === j);
      return {{a: of('{JOB_A}').length, aOpen: of('{JOB_A}').filter(s => s.readyState <= 1).length,
               b: of('{JOB_B}').length, open: open()}};
    """)
    assert out["a"] == 1 and out["aOpen"] == 0, out
    assert out["b"] == 1, out
    assert out["open"] == 1, out


def test_a_dropped_socket_comes_back_once_from_the_last_event_drawn(live):
    out = _run(live, f"""
      T.log['{JOB_A}'] = [{{type: 'stage', seq: 1}}, {{type: 'stage', seq: 2}}, {{type: 'stage', seq: 3}}];
      S.beginRun('{JOB_A}'); R.start(0);
      await wait(400);
      T.sockets[0].send({{type: 'stage', seq: 3}});      // the same event twice is drawn once
      T.sockets[0].drop();
      await wait(2500);
      return {{made: T.sockets.length, since: T.sockets.map(s => s.since), open: open(), events: T.events}};
    """)
    assert out["made"] == 2, out
    assert out["since"] == [0, 3], out
    assert out["open"] == 1, out
    assert out["events"] == [1, 2, 3], out


def test_an_ended_run_opens_no_further_socket_and_ends_once(live):
    out = _run(live, f"""
      T.log['{JOB_A}'] = [{{type: 'stage', seq: 1}}, {{type: 'closing', seq: 2, text: 'Your mesh is ready.'}}];
      S.beginRun('{JOB_A}'); R.start(0);
      await wait(400);
      T.status['{JOB_A}'] = 'succeeded';
      T.sockets[0].drop();                               // the server ends the stream after its closing
      await wait(4000);
      return {{made: T.sockets.length, open: open(), ends: T.ends, events: T.events,
               outcome: S.get.outcomeMessage()}};
    """)
    assert out["made"] == 1, out
    assert out["open"] == 0, out
    assert out["ends"] == 1, out
    assert out["events"] == [1, 2], out
    assert out["outcome"] == "Your mesh is ready.", out


def test_a_closing_repeated_to_a_returning_socket_is_drawn_once(live):
    # a run parked for review is not ended: its stream comes back, and the server's repeat of the
    # closing (it carries no seq) must not be drawn a second time
    out = _run(live, f"""
      T.log['{JOB_A}'] = [{{type: 'stage', seq: 1}}, {{type: 'closing', seq: 2, text: 'Waiting.'}},
                          {{type: 'closing', text: 'Waiting.'}}];
      S.beginRun('{JOB_A}'); R.start(0);
      await wait(400);
      T.sockets[0].drop();
      await wait(2500);
      return {{made: T.sockets.length, open: open(), events: T.events}};
    """)
    assert out["made"] == 2, out
    assert out["open"] == 1, out
    assert out["events"] == [1, 2], out
