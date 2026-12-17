# Responsibility: Verify what the user said in the chat (INFO-ONLY, 17 Dec: the panel itself holds no control) is
# kept through a re-draw when the model's labels land, on the stage's one panel.
# Boundaries: the skin payload is the one the worker stores; only the network is stood in for.
from __future__ import annotations

import json

import pytest
from test_geometry_stage_external import SESSION, _check, _open_stage, _skin

pytestmark = pytest.mark.ui


def test_the_stage_keeps_what_the_chat_said_when_the_models_labels_land(live):
    # the chat said "it's the fluid volume, flowing through it" before the model's labels landed with their own kind:
    # the panel is drawn again from the labels, and what the chat said stands - on the panel and in what is sent
    check = _check(); check["status"] = "scouted"; check["named"] = False
    _open_stage(live, check)
    named = _check(); named["proposal"]["input_kind"] = "solid-body"; named["proposal"]["flow"] = "external"
    kept = live.evaluate(f"""(() => {{
      window.__stage.preset({{input_kind: 'fluid-domain', flow: 'internal'}});
      window.__stage.update({json.dumps(named)});           // the model's labels land
      const root = document.getElementById('gstage-{SESSION}');
      return {{flow: root.querySelector('.gc-flow-v').dataset.flow, ext: root.querySelector('.gc-ext').hidden}};
    }})()""")
    assert kept == {"flow": "internal", "ext": True}, kept
    live.wait_for("window.__confirmed !== null", timeout=30, what="the facts to be sent on by themselves")
    body = live.evaluate("window.__confirmed")
    assert body["input_kind"] == "fluid-domain" and body["flow"] == "internal", body
