# Responsibility: Verify the intake's split in a real browser: the conversation on the left (a third by default)
# and the one viewer on the right from the moment it opens, a divider the user drags that moves both and is
# remembered, the conversation's minimum width, and the split gone with the viewer when the run starts. Also the
# run box's time limit in plain words.
# Boundaries: the viewer box is a bare stand-in (no scene): only the layout is under test here.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

OPEN = """(async () => {
  const { holdIntake, takeOver } = await import('/static/js/viewer/intake_view.js');
  const box = document.createElement('div');
  box.className = 'viewer iv-plain'; box.id = 'split-box';
  box.innerHTML = '<div class="v-canvas"></div>';
  holdIntake(box, takeOver(box, null));
})()"""

WIDTHS = """(() => {
  const app = document.getElementById('app').getBoundingClientRect();
  const chat = document.getElementById('stage').getBoundingClientRect();
  const view = document.getElementById('workbench').getBoundingClientRect();
  return {app: app.width, chat: chat.width, view: view.width, left: view.left};
})()"""


def _desktop(live):
    live._send("Emulation.setDeviceMetricsOverride",
               {"width": 1500, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    live.evaluate("localStorage.removeItem('hexera.intake.chat-share')")


def test_the_conversation_takes_a_third_and_the_viewer_the_rest(live):
    _desktop(live)
    live.evaluate(OPEN)
    w = live.evaluate(WIDTHS)
    assert abs(w["chat"] - w["app"] / 3) <= 2, w
    assert abs(w["chat"] + w["view"] - w["app"]) <= 2, w
    assert live.evaluate("!!document.querySelector('#workbench .iv-split[role=separator]')")
    assert live.evaluate("getComputedStyle(document.querySelector('.iv-split')).cursor") == "col-resize"


def test_the_split_goes_with_the_viewer(live):
    _desktop(live)
    live.evaluate(OPEN)
    out = live.evaluate("""(async () => {
      const { endIntake } = await import('/static/js/viewer/intake_view.js');
      endIntake();
      const app = document.getElementById('app');
      return {box: !!document.getElementById('split-box'), wb: app.classList.contains('wb'),
              intake: app.classList.contains('intake'), divider: !!document.querySelector('.iv-split')};
    })()""")
    assert out == {"box": False, "wb": False, "intake": False, "divider": False}, out


def test_the_run_box_says_nothing_of_a_time_limit_far_from_it(live):
    # A17 (live walk 3 Dec): "No similar runs yet · Time limit 69 min" meant nothing to a user; the limit is said
    # only when the run nears it ("If it's still going at ..., it stops by itself")
    sub = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount(); Stage.ensureProc();
      Stage.startMesh('gmsh', 3600, null);
      const n = document.querySelector('.rr-live:not([hidden]) .rr-note');
      return n ? n.textContent : null;
    })()""")
    assert not sub, sub
