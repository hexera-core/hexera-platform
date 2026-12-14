# Responsibility: Verify a change on a delivered mesh in a real browser: pick a face or mark a spot, choose what to do there (one click) and/or say it in the one chat box, send with its one Send; their ask is in the chat as their message, Hexera's reply after it; while the change is applied the old mesh stays on screen, usable, held as "being changed", with the run's one progress box titled for their change; when it delivers, its mesh takes the old one's place on the same camera with each changed place ringed and said; a reply that starts no run leaves the marks and the words; a failed or cancelled change leaves the old mesh as it was.
# Boundaries: the page's own wiring (ui/js/main.js and the shipped viewer); only the network is stood in for, per the console contract (POST /simulation/{id}/dispute, mode rebuild, answers {kind, reply, job_id, session_id}; POST /simulation/{id}/faces/at, answers {id, label, sig, highlight} or {id: null}, 404 when the part has no face map; the run's mark_results).
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_worst_elements import _shot

pytestmark = pytest.mark.ui

OLD, NEW = "rc-old", "rc-new"
QUESTION = "Which side of the outlet do you mean?"
STARTED = "I will make the cells finer at your mark. A new run has started."

STUB = r"""(() => {
  window.__RC = __CFG__;
  window.__asks = []; window.__faceAsks = [];
  const json = (x, s) => Promise.resolve(new Response(JSON.stringify(x),
    {status: s || 200, headers: {'Content-Type': 'application/json'}}));
  const b64 = (arr) => { const u = new Uint8Array(arr.buffer); let s = ''; for (const c of u) s += String.fromCharCode(c); return btoa(s); };
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => {
    const s = String(u), c = window.__RC;
    if (s.includes('/api/v1/ws/ticket')) return json({detail: 'no stream here'}, 404);
    if (s.includes('/client-config')) return json({});
    if (s.includes('/simulation/__OLD__/surface')) return json(c.old);
    if (s.includes('/simulation/__NEW__/surface')) return json(c.neu);
    if (s.includes('/faces/at')) {
      const b = JSON.parse(o.body); window.__faceAsks.push(b);
      if (c.face === 'none') return json({detail: 'no face map'}, 404);
      const p = b.point_m, d = 0.001;   // a small lit patch around the click: the face, as the server would light it
      return json({id: c.face.id, label: c.face.label, sig: c.face.id, highlight: {
        points_b64: b64(new Float32Array([p[0] - d, p[1] - d, p[2], p[0] + d, p[1] - d, p[2], p[0], p[1] + d, p[2]])),
        tris_b64: b64(new Uint32Array([0, 1, 2]))}});
    }
    if (s.includes('/simulation/__NEW__/cancel')) {
      Object.assign(c.jobs['__NEW__'], {status: 'cancelled', ended_at: new Date().toISOString()});
      return json({status: 'cancelled'});
    }
    if (s.includes('/simulation/__OLD__/dispute')) { window.__asks.push(JSON.parse(o.body)); return json(c.answers.shift()); }
    const m = s.match(/\/api\/v1\/simulation\/([^/?]+)(\/[^?]*)?/);
    if (m && !m[2] && c.jobs[m[1]]) return json(c.jobs[m[1]]);
    if (m) return json({detail: 'not here'}, 404);
    return real(u, o);
  };
})();""".replace("__OLD__", OLD).replace("__NEW__", NEW)

PANEL = r"""((j) => {
  const v = document.getElementById('viewer-' + j);
  if (!v) return null;
  const c = window._vdbg[j + ':changes'], note = document.getElementById('v-cnote-' + j);
  const proc = [...document.querySelectorAll('#cc .proc .proc-title')].pop();
  return {shown: !v.hidden && v.getBoundingClientRect().width > 0,
          send: document.getElementById('send-btn').textContent,
          sendOff: document.getElementById('send-btn').disabled,
          ask: document.getElementById('chat-input').value,
          inputs: v.querySelectorAll('textarea, input[type=text]').length,
          chips: [...document.querySelectorAll('.box-chips[data-box=chat] .box-chip')].map((c) => c.innerText.replace(/\s*✕\s*$/, '')),
          draftLine: (() => { const d = document.getElementById('draft-line'); return d && !d.hidden ? d.textContent : ''; })(),
          note: note.hidden ? '' : note.textContent,
          changing: v.classList.contains('v-changing'),
          pill: (v.querySelector('.v-changing-pill') || {}).textContent || '',
          procTitle: proc ? proc.textContent : '',
          procCancel: (() => { const b = [...document.querySelectorAll('#cc .proc .proc-cancel')].pop();
                               return b && !b.hidden ? b.textContent : ''; })(),
          composer: document.getElementById('chat-input').placeholder,
          head: v.querySelector('.rp-head').innerText,
          keys: document.getElementById('v-keys-' + j).innerText,
          markers: window._vdbg[j] ? window._vdbg[j].markers() : null,
          items: c ? c.items() : null, mode: c ? c.mode() : null, faces: c ? c.faces() : null,
          faceBtn: !document.getElementById('v-facebtn-' + j).hidden,
          rows: [...document.querySelectorAll('#v-flags-' + j + ' .v-flag')].map((r) => r.innerText),
          done: window._vdbg[j + ':done'] ? window._vdbg[j + ':done'].rows() : null,
          doneText: (document.getElementById('v-done-' + j) || {}).innerText || '',
          text: v.querySelector('.v-review').innerText,
          modal: !!document.querySelector('.v-modal'),
          overlay: !!document.querySelector('#workbench .v-loading')};
})"""

JARGON = ("reviewer", "pipeline", "compute", "Request a change", "few minutes", "validity", "acceptance", "Infinity",
          "patch", "Face_", "Region_", "e-1", "undefined", "null")


def _ago(seconds: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _setup(live, tmp_path, answers: list[dict], face=None) -> None:
    old = _payload(tmp_path / "old")
    # the revised mesh: the same part, its numbers changed (same box, so the camera carries over whole)
    neu = json.loads(json.dumps(old))
    neu["quality"].update(cells=24, max_non_ortho=12.0)
    neu["cell_count"] = 24
    job = {"id": NEW, "status": "running", "current_attempt": 1, "created_at": _ago(30),
           "started_at": _ago(25), "artifacts": []}
    cfg = {"old": old, "neu": neu, "answers": answers, "jobs": {NEW: job},
           "face": face or {"id": "Face_3", "label": "Face 3 · round Ø15 mm"}}
    live.evaluate(STUB.replace("__CFG__", json.dumps(cfg)))
    live.evaluate("""(async () => {
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__J__', document.getElementById('stage'), {metrics: {pass: true}, files: []});
    })()""".replace("__J__", OLD), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['{OLD}:heat'] && window._vdbg['{OLD}:changes'] "
                  f"&& document.querySelector('#v-keys-{OLD} dl')",
                  timeout=90, what="the delivered mesh")


def _panel(live, job: str):
    return live.evaluate(f"{PANEL}({json.dumps(job)})")


def _mark_and_type(live, words: str) -> None:
    live.evaluate(f"""(() => {{
      window._vdbg['{OLD}:heat'].probe('outlet', 0);
      document.querySelector('#viewer-{OLD} .v-probe [data-a=mark]').click();
    }})()""")
    _type(live, words)


def _type(live, words: str) -> None:
    live.evaluate(f"""(() => {{ const ta = document.getElementById('chat-input');
      ta.value = {json.dumps(words)}; ta.dispatchEvent(new Event('input', {{bubbles: true}})); }})()""")


def _send(live) -> None:
    live.evaluate("document.getElementById('send-btn').click()")


def _chat(live) -> str:
    return live.evaluate("document.getElementById('cc').innerText")


def _ask(live, i: int, kind: str) -> None:
    live.evaluate(f"document.querySelector('#v-flags-{OLD} .v-flag[data-i=\\'{i}\\'] .f-ask[data-ask={kind}]').click()")


def _finish(live, status: str, closing: str, results=None) -> None:
    # the run's closing words, as its stream's closing event leaves them, then the job's end
    live.evaluate(f"""(async () => {{
      const st = await import('/static/js/core/state.js');
      st.set.outcomeMessage({json.dumps(closing)});
      Object.assign(window.__RC.jobs['{NEW}'], {{status: {json.dumps(status)}, ended_at: new Date().toISOString(),
        mark_results: {json.dumps(results)}}});
    }})()""")


def test_send_change_keeps_the_old_mesh_while_the_change_runs_and_shows_the_new_one_when_done(live, tmp_path):
    _setup(live, tmp_path, [{"kind": "ask", "reply": QUESTION, "job_id": None},
                            {"kind": "change", "reply": STARTED, "job_id": NEW, "session_id": None}])
    p = _panel(live, OLD)
    # ONE PLACE TO TYPE (14 Dec): the panel has no box and no send of its own; the chat box's Send is the only one,
    # off while nothing is marked and nothing typed. The empty selection says what to do in one line
    assert p["inputs"] == 0 and p["send"] == "Send" and p["sendOff"], p
    assert "Pick faces" in p["text"] and "Mark a spot" in p["text"], p
    assert "Click faces in the viewport to refine them." in p["text"], p
    for gone in JARGON:
        assert gone not in p["text"], (gone, p["text"])

    # A QUESTION BACK starts nothing: its words are in the chat, the marks and the words stay
    _mark_and_type(live, "finer cells here")
    p = _panel(live, OLD)
    # the mark is a row named in plain words with its three choices; the words in the chat box make Send live
    assert not p["sendOff"] and p["send"] == "Send", p
    assert p["rows"] and "Spot on the outlet" in p["rows"][0] and "Finer" in p["rows"][0] and "Fix quality" in p["rows"][0], p
    assert "Click faces" not in p["text"], p
    _send(live)
    live.wait_for(f"document.getElementById('cc').innerText.includes({json.dumps(QUESTION)})", what="the question back")
    p = _panel(live, OLD)
    # their words went as their message; the mark stays for the next try
    assert p["markers"] == 1 and p["ask"] == "" and not p["changing"], p
    assert not p["modal"], p
    ask = live.evaluate("window.__asks[0]")
    assert ask["comment"] == "finer cells here" and ask["mode"] == "rebuild" and len(ask["flags"]) == 1, ask
    assert {"x", "y", "z", "span", "patch"} <= set(ask["flags"][0]), ask
    # THEIR ASK IS THEIR MESSAGE in the chat, before Hexera's answer
    chat = _chat(live)
    assert "1. Spot on the outlet" in chat and chat.index("finer cells here") < chat.index(QUESTION), chat

    # ONE CLICK ON A CHOICE: Send reads "Apply 1 change" and the line above the box says what it adds up to
    _ask(live, 0, "finer")
    p = _panel(live, OLD)
    assert p["send"] == "Apply 1 change" and not p["sendOff"] and p["draftLine"] == "1 spot: finer", p
    # SEND AGAIN: a run starts. The old mesh stays, marks and all, held as "being changed"; the run's one
    # progress box says it is their change; the tools still work on the mesh
    _send(live)
    live.wait_for(f"document.getElementById('cc').innerText.includes({json.dumps(STARTED)})", what="the run's reply")
    live.wait_for("document.querySelector('#cc .proc')", what="the new run's box")
    p = _panel(live, OLD)
    assert p["shown"] and p["markers"] == 1 and p["sendOff"] and p["changing"] and p["mode"] is None, p
    # said twice only: the run's box (with the one Cancel) and the line on the mesh. Send just goes quiet, the
    # panel has no second cancel, the chat box keeps its own words, and the numbers read as the mesh on screen
    assert p["send"] == "Send" and p["procCancel"] == "Cancel change" and not p["draftLine"], p
    assert p["pill"].startswith("Applying your change") and p["procTitle"] == "Applying your change", p
    assert "Applying" not in p["composer"] and "Generating" not in p["composer"], p
    assert p["head"].startswith("Current mesh") and "Passed" not in p["head"], p
    assert not live.evaluate(f"!!document.getElementById('v-prog-{OLD}')"), "the old grey progress line is gone"
    assert not p["overlay"] and not p["modal"] and _panel(live, NEW) is None, p
    tools = live.evaluate(f"""(() => {{ const t = window._vdbg['{OLD}:tools'];
      t.open('measure'); const m = t.current(); t.close(); t.open('section'); const s = t.current(); t.close();
      return [m, s]; }})()""")
    assert tools == ["measure", "section"], tools
    # the user has looked around (a turn of the wheel takes the camera): an untouched view re-frames on any
    # change of the pane's size (the page's own "live steps" notice shrinks it here), and the run opens on that
    live.evaluate(f"""document.querySelector('#v-canvas-{OLD} canvas').dispatchEvent(
      new WheelEvent('wheel', {{deltaY: 120, bubbles: true, cancelable: true}}))""")
    cam = live.evaluate(f"window._vdbg['{OLD}:tools'].camera()")
    oldKeys = p["keys"]

    # THE RUN DELIVERS: its mesh takes the old one's place, on the same camera, with nothing left to send and
    # the changed place numbered (no ring), with the server's own sentence for it
    said = "The cells in this spot are now about 1.7 mm across, down from 3.3 mm."
    _finish(live, "succeeded", "Mesh ready. The cells at your mark are finer now.",
            [{"ordinal": 1, "status": "done", "said": said, "asked": {"kind": "finer"}}])
    live.wait_for(f"window._vdbg['{NEW}:tools'] && document.querySelector('#v-keys-{NEW} dl') "
                  f"&& !document.getElementById('viewer-{OLD}')", timeout=60, what="the revised mesh")
    n = _panel(live, NEW)
    assert n["shown"] and n["markers"] == 0 and not n["changing"] and n["ask"] == "" and n["sendOff"], n
    assert n["keys"] != oldKeys, (oldKeys, n["keys"])
    assert n["done"] and n["done"][0]["said"] == said and "your change" in n["doneText"].lower(), n
    assert "Before" in n["doneText"] and "Show" in n["doneText"], n
    assert live.evaluate(f"[window._vdbg['{NEW}:done'].rings(), window._vdbg['{NEW}:done'].pins()]") == [0, 1]
    now = live.evaluate(f"window._vdbg['{NEW}:tools'].camera()")
    # the same camera; the viewer's own camera envelope (the orbit target kept in the part's box) may
    # nudge it by a hair, as it would the old view on its next move
    for k in ("position", "focal", "up"):
        assert now[k] == pytest.approx(cam[k], abs=0.05), (k, cam, now)
    assert now["angle"] == cam["angle"] and now["parallel"] == cam["parallel"], (cam, now)
    assert "The cells at your mark are finer now." in _chat(live)
    # BEFORE | AFTER (RESULT-8): one control; the old mesh read back in on the same camera, left of a line across the
    # canvas, the new one right of it, the marked place still ringed; the line moves; Esc closes it
    assert live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').textContent") == "Before | After"
    assert live.evaluate(f"window._vdbg['{NEW}:done'].split()") is None          # off by default
    live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').click()")
    live.wait_for(f"document.getElementById('viewer-{NEW}').classList.contains('v-split-on')", timeout=30, what="split")
    sp = live.evaluate(f"""(() => {{ const s = window._vdbg['{NEW}:done'].split(), c = window._vdbg['{NEW}:tools'].camera();
      const d = [0, 1, 2].map(k => c.focal[k] - c.position[k]), u = c.up;
      const right = [d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0]];
      const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
      return {{...s, rightDot: dot(s.right, right), leftDot: dot(s.left, right),
               line: !!document.querySelector('#v-canvas-{NEW} .v-split .v-split-h'),
               pressed: document.querySelector('#v-done-{NEW} .d-ba').getAttribute('aria-pressed')}}; }})()""")
    assert sp["fx"] == 0.5 and sp["before"] > 0 and sp["after"] > 0 and sp["line"] and sp["pressed"] == "true", sp
    assert sp["rightDot"] > 0 > sp["leftDot"], sp                     # the new mesh kept right of the line, the old left
    assert live.evaluate(f"[window._vdbg['{NEW}:done'].rings(), window._vdbg['{NEW}:done'].pins()]") == [0, 1]
    live.evaluate(f"window._vdbg['{NEW}:done'].to(0.3)")
    assert live.evaluate(f"window._vdbg['{NEW}:done'].split().fx") == 0.3
    assert live.evaluate(f"document.querySelector('#v-canvas-{NEW} .v-split').style.left") == "30%"
    # DRAG THE LINE, NEVER THE PART (14 Dec: "it drags the whole thing"): a real press on the strip beside the line,
    # off its grip, moves the line with the pointer; the camera does not turn
    cam0 = live.evaluate(f"window._vdbg['{NEW}:tools'].camera()")
    at = live.evaluate(f"""(() => {{ const b = document.querySelector('#v-canvas-{NEW} .v-split').getBoundingClientRect();
      return [b.left + b.width / 2 + 6, b.top + b.height * 0.75]; }})()""")   # below the grip, clear of the toolbar strips
    for kind, x in (("mousePressed", at[0]), ("mouseMoved", at[0] + 60), ("mouseMoved", at[0] + 120), ("mouseReleased", at[0] + 120)):
        live._send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": at[1], "button": "left",
                                                 "buttons": 0 if kind == "mouseReleased" else 1, "clickCount": 1})
    fx = live.evaluate(f"window._vdbg['{NEW}:done'].split().fx")
    assert fx > 0.33, fx
    cam1 = live.evaluate(f"window._vdbg['{NEW}:tools'].camera()")
    for k in ("position", "focal", "up"):
        assert cam1[k] == pytest.approx(cam0[k], abs=1e-9), (k, cam0, cam1)
    assert not live.evaluate(f"document.getElementById('viewer-{NEW}').classList.contains('v-split-drag')")
    _shot(live, "featureB_before_after.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!document.getElementById('viewer-{NEW}').classList.contains('v-split-on')", what="closed")
    assert live.evaluate(f"window._vdbg['{NEW}:done'].split()") is None
    assert not live.evaluate(f"!!document.querySelector('#v-canvas-{NEW} .v-split')")
    assert_clean(live, "the change request")


def test_a_failed_change_leaves_the_old_mesh_and_says_so(live, tmp_path):
    _setup(live, tmp_path, [{"kind": "change", "reply": STARTED, "job_id": NEW}])
    _mark_and_type(live, "")
    _ask(live, 0, "finer")
    _send(live)
    live.wait_for(f"document.querySelector('#cc .proc') && window._vdbg['{OLD}:changes'].busy()", what="the run under way")
    _finish(live, "failed", "The new run could not build the mesh: the finer cells did not fit.")
    live.wait_for("document.getElementById('cc').innerText.includes('the finer cells did not fit')",
                  timeout=30, what="the failure in the chat")
    live.wait_for(f"!window._vdbg['{OLD}:changes'].busy()", what="the old mesh let go")
    p = _panel(live, OLD)
    assert p["shown"] and not p["changing"] and not p["pill"] and not p["sendOff"] and p["markers"] == 1, p
    assert p["procTitle"] == "Change not made" and "Current mesh" not in p["head"], p
    assert _panel(live, NEW) is None


def test_one_click_asks_need_no_typing_and_a_mark_with_no_ask_is_named(live, tmp_path):
    _setup(live, tmp_path, [{"kind": "ask", "reply": QUESTION, "job_id": None}])
    _mark_and_type(live, "")
    p = _panel(live, OLD)
    assert p["sendOff"], p                                   # a mark with nothing said for it
    _ask(live, 0, "coarser")
    assert not _panel(live, OLD)["sendOff"]
    live.evaluate(f"window._vdbg['{OLD}:changes'].spotAt(0, 1)")
    p = _panel(live, OLD)
    assert not p["sendOff"] and p["send"] == "Apply 1 change" and p["draftLine"] == "1 spot: coarser", p
    # clicking the chosen one again clears it
    _ask(live, 0, "coarser")
    assert _panel(live, OLD)["sendOff"]
    _ask(live, 0, "coarser")
    _type(live, "keep the layers here")
    p = _panel(live, OLD)
    assert not p["sendOff"] and not p["note"], p
    _send(live)
    live.wait_for("window.__asks.length === 1", what="the ask sent")
    ask = live.evaluate("window.__asks[0]")
    # ONE REQUEST: the choice and the typed words together
    assert ask["comment"] == "keep the layers here" and [f.get("ask") for f in ask["flags"]] == ["coarser", None], ask
    chat = _chat(live)
    assert "1. Spot on the outlet: coarser here" in chat and "2. Spot on the inlet" in chat, chat
    assert "keep the layers here" in chat, chat
    # ESCAPE from inside the selection drops it
    live.evaluate(f"""(() => {{ const b = document.querySelector('#v-flags-{OLD} .f-ask'); b.focus();
      b.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape', bubbles: true}})); }})()""")
    p = _panel(live, OLD)
    assert p["markers"] == 0 and not p["rows"], p


def test_picking_a_face_names_it_in_plain_words_and_a_second_click_drops_it(live, tmp_path):
    _setup(live, tmp_path, [{"kind": "ask", "reply": QUESTION, "job_id": None}])
    r = live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)")
    assert r == {"picked": "Face_3"}, r
    p = _panel(live, OLD)
    assert p["items"] == [{"kind": "face", "label": "Round Ø15 mm face", "ask": "", "note": ""}], p
    # ONE SELECTION, ONE NUMBER: the row and the chip under the chat box are the same face, numbered 1
    assert "Face 3" in p["rows"][0] and "round Ø15 mm" in p["rows"][0] and "Face_3" not in "".join(p["rows"]), p
    assert p["chips"] == ["1 Face 3"], p
    q = live.evaluate("window.__faceAsks[0]")
    assert len(q["point_m"]) == 3 and len(q["normal"]) == 3, q
    # the same face again: dropped, one click
    assert live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)") == {"dropped": "Face_3"}
    p = _panel(live, OLD)
    assert p["items"] == [] and p["chips"] == [], p
    # REMOVED ANYWHERE, REMOVED EVERYWHERE: the chip's x drops the row, the row's x drops the chip
    live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)")
    live.evaluate("document.querySelector('.box-chips[data-box=chat] .box-chip .box-chip-x').click()")
    p = _panel(live, OLD)
    assert p["items"] == [] and not p["rows"] and p["chips"] == [], p
    live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)")
    live.evaluate(f"document.querySelector('#v-flags-{OLD} .fx-del').click()")
    p = _panel(live, OLD)
    assert p["items"] == [] and p["chips"] == [], p
    # picked, asked for, sent: the face goes with its id and the server's own label
    live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)")
    _ask(live, 0, "finer")
    _send(live)
    live.wait_for("window.__asks.length === 1", what="the ask sent")
    flag = live.evaluate("window.__asks[0]")["flags"][0]
    assert flag["faces"] == [{"id": "Face_3", "label": "Face 3 · round Ø15 mm"}] and flag["ask"] == "finer", flag
    assert "1. Round Ø15 mm face: finer here" in _chat(live)
    assert_clean(live, "picking a face")


def test_a_part_with_no_face_map_offers_the_spot_only(live, tmp_path):
    _setup(live, tmp_path, [], face="none")
    live.evaluate(f"document.getElementById('v-facebtn-{OLD}').click()")
    live.evaluate(f"window._vdbg['{OLD}:changes'].faceAt(0, 0)")
    live.wait_for(f"!window._vdbg['{OLD}:changes'].faces()", what="faces off")
    p = _panel(live, OLD)
    assert not p["faceBtn"] and p["mode"] == "spot" and p["note"].startswith("Faces can't be picked"), p
    assert p["items"] == [], p


def test_cancel_change_stops_the_run_and_leaves_the_old_mesh(live, tmp_path):
    _setup(live, tmp_path, [{"kind": "change", "reply": STARTED, "job_id": NEW, "session_id": None}])
    _mark_and_type(live, "")
    _ask(live, 0, "finer")
    _send(live)
    live.wait_for(f"document.querySelector('#cc .proc') && window._vdbg['{OLD}:changes'].busy()", what="the run under way")
    # the one cancel is the run box's, and it stops the change at once (no second question)
    live.evaluate("[...document.querySelectorAll('#cc .proc .proc-cancel')].pop().click()")
    assert not live.evaluate("!!document.querySelector('.v-modal')")
    live.wait_for(f"!window._vdbg['{OLD}:changes'].busy()", timeout=30, what="the change stopped")
    live.wait_for("[...document.querySelectorAll('#cc .proc .proc-title')].pop().textContent === 'Change cancelled'",
                  timeout=30, what="the run's box ended as a cancelled change")
    p = _panel(live, OLD)
    assert p["shown"] and not p["changing"] and p["markers"] == 1 and not p["sendOff"], p
    assert "reason:" not in _chat(live) and "Not reached" not in _chat(live)
    assert _panel(live, NEW) is None
