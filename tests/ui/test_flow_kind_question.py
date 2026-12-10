# Responsibility: Verify the flow-kind question asked beside the open stage (the part still undecided once named) is one plain sentence in an open chat (render first, 10 Dec), that the screen waits for the answer, and that a typed answer sets the stage's "The fluid flows" and "The file is" - and the screen then goes on with what was answered.
# Boundaries: the page the user is served, with its own composer and stage; only the network is stood in for (the check, the skin, the chat reply as the server gives it).
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "flow-kind-ask"
QUESTION = "Is the flow through it or around it?"


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (0.04, 0.04, 0.2))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _check() -> dict:
    from meshpipeline.agents.intake import flow
    from meshpipeline.application.purpose_map import choices_for
    record = {"kind": "undecided", "flow": "external", "best_guess": "external", "confidence": 0.5, "by": "guess",
              "rule": "FLOW-4", "reasons": ["the shape alone cannot tell"], "question": flow.FLOW_KIND_QUESTION,
              "input_kind": "solid-body"}
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "route": "flow",
            "ask": {"reply": flow.FLOW_KIND_QUESTION, "choices": choices_for(flow.FLOW_KIND_QUESTION)},
            "proposal": {"part": "a bar", "input_kind": "solid-body", "flow": "external", "flow_kind": record,
                         "openings": [{"id": 1, "name": "end_1", "role": "inlet", "shape": "circle", "diameter_mm": 40.0,
                                       "centroid_mm": [20.0, 20.0, 0.0], "normal": [0, 0, -1], "confidence": 0.5},
                                      {"id": 2, "name": "end_2", "role": "outlet", "shape": "circle", "diameter_mm": 40.0,
                                       "centroid_mm": [20.0, 20.0, 200.0], "normal": [0, 0, 1], "confidence": 0.5}],
                         "size_mm": [40.0, 40.0, 200.0], "seed_point_mm": None, "notes": [], "flow_axis": "+z",
                         "reference_length_mm": 200.0, "extents": {"upstream": 5, "downstream": 10, "lateral": 5,
                                                                   "vertical": 5}, "grounded": False,
                         "unit": "mm", "unit_basis": "file_declared", "scale_to_m": 0.001}}


def test_the_flow_kind_question_is_a_sentence_and_a_typed_answer_sets_the_screen(live):
    from meshpipeline.application.geometry_hold import HOLD_REPLY
    chat_reply = {"session_id": SESSION, "reply": HOLD_REPLY, "choices": [], "done": False,
                  "stage_flow": {"flow": "internal", "input_kind": "fluid-domain"}}
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__, REPLY = __REPLY__;
      window.__sent = []; window.__confirmed = null;
      const json = (v) => Promise.resolve(new Response(JSON.stringify(v), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const real = window.fetch.bind(window);
      let polls = 0;
      window.fetch = (u, o) => {
        const url = String(u);
        if (url.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (url.includes('/geometry/__S__/check/confirm')) { window.__confirmed = JSON.parse(o.body); return json({message: 'ok', next: null}); }
        if (url.includes('/geometry/__S__/check')) { polls += 1; const c = {...CHECK}; if (polls > 1) delete c.ask; return json(c); }
        if (url.includes('/chat/message')) { window.__sent.push(JSON.parse(o.body).content); return json(REPLY); }
        return real(u, o);
      };
      const { set } = await import('/static/js/core/state.js');
      set.sessionId('__S__');
      const C = await import('/static/js/shell/composer.js');
      C.enableInput();                   // as after an upload
      C.watchGeometryCheck('__S__');
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(_check()))
       .replace("__REPLY__", json.dumps(chat_reply)).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90, what="the geometry stage to open")
    # RENDER FIRST (Areen, 10 Dec): "CFD" alone - the question is one plain sentence in the chat, no buttons, the chat
    # open; the screen waits for the answer and does not go on with a guess
    live.wait_for(f"document.getElementById('cc').innerText.includes({json.dumps(QUESTION)})", timeout=30,
                  what="the flow-kind question in the chat")
    live.settle(3)
    before = live.evaluate("""(() => ({buttons: document.querySelectorAll('.qc-btn').length,
      input: document.getElementById('chat-input').disabled, confirmed: window.__confirmed}))()""")
    assert before == {"buttons": 0, "input": False, "confirmed": None}, before

    # the user types the answer in their own words; the reply picks the screen, which then goes on by itself
    live.evaluate("(async () => { const c = await import('/static/js/shell/composer.js'); await c.say('through it'); })()")
    live.wait_for("window.__confirmed !== null", timeout=30, what="the screen to go on once answered")
    assert live.evaluate("window.__sent") == ["through it"]
    body = live.evaluate("window.__confirmed")
    assert body["flow"] == "internal" and body["input_kind"] == "fluid-domain", body
    assert_clean(live, "the flow-kind question beside the stage")
