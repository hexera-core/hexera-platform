# Responsibility: Hiding the chat changes nothing else (Areen, 15 Dec, build f54b07f7a): on a wide window the top row
# stays one row with everything where it was - the Mesh / Repair tab bar and the Settings gear keep their place and
# height, Upload geometry never runs into the gear - and only the conversation goes, the viewer growing left into its
# room. Showing the chat again puts every piece back exactly.
# Boundaries: the shipped viewer, repair and settings modules in a real browser at 1440 and 1920 wide; only the
# network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_changed_mesh_screen import STUB
from test_heatmap import _payload
from test_repair_v5 import _repair

pytestmark = pytest.mark.ui

JOB = "cm-old"

BOXES = r"""(() => {
  const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
    return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
            right: Math.round(r.right), bottom: Math.round(r.bottom), shown: r.width > 0 && r.height > 0}; };
  const gear = document.querySelector('#app>header .h-settings') || document.getElementById('settings-btn');
  return {tabs: box(document.querySelector('#workbench>.rr-tabs')), gear: box(gear),
          upload: box(document.getElementById('upload-btn')), toggle: box(document.getElementById('wb-toggle')),
          bar: box(document.getElementById('upload-bar')), stage: box(document.getElementById('stage')),
          viewer: box(document.querySelector('#workbench>.viewer:not([hidden])')),
          tabNames: [...document.querySelectorAll('#workbench>.rr-tabs [role=tab]')].map((t) => {
            const r = t.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y)}; }),
          toggleText: (document.getElementById('wb-toggle') || {}).textContent || ''};
})()"""


def _size(page, width, height):
    page._send("Emulation.setDeviceMetricsOverride",
               {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})


def _open(live, tmp_path):
    live.evaluate(STUB.replace("__CFG__", json.dumps({"old": _payload(tmp_path / "m"), "neu": {}})))
    live.evaluate("""(async () => {
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      const { openRepairResult } = await import('/static/js/render/repair.js');
      const { returnUploadButton } = await import('/static/js/render/dropzone.js');
      returnUploadButton();          // a file is in: Upload geometry is in the file bar, as on dev
      const stage = document.getElementById('stage');
      await openViewer('__JOB__', stage, {metrics: {pass: true}, files: []});
      openRepairResult('__JOB__', null, {pass: true, repair: __REPAIR__, files: []},
                       {tabWith: document.getElementById('viewer-__JOB__')});
      document.getElementById('file-label').textContent = 'a_part_with_a_rather_long_file_name.step';
      document.getElementById('file-label').classList.add('ready');
      // the server is up, as on dev (a down connection gives its chip a row of its own: not this screen)
      const chip = document.querySelector('#app>header .chip-status');
      if (chip) { chip.dataset.state = 'ok'; new MutationObserver(() => { if (chip.dataset.state !== 'ok')
        chip.dataset.state = 'ok'; }).observe(chip, {attributes: true}); }
      return true;
    })()""".replace("__JOB__", JOB).replace("__REPAIR__", json.dumps(_repair())), timeout=90)
    live.wait_for("!!document.querySelector('#workbench>.rr-tabs') && !!document.getElementById('wb-toggle')",
                  what="the result with its Mesh / Repair tabs")


def _overlap(a, b):
    return not (a["right"] <= b["x"] or b["right"] <= a["x"] or a["bottom"] <= b["y"] or b["bottom"] <= a["y"])


@pytest.mark.parametrize("width", [1440, 1920])
def test_hiding_the_chat_keeps_the_top_row_where_it_was(live, tmp_path, width):
    _size(live, width, 900)
    try:
        _open(live, tmp_path)
        live.settle()
        shown = live.evaluate(BOXES)
        live.evaluate("document.getElementById('wb-toggle').click()")
        live.wait_for("document.getElementById('app').classList.contains('wb-collapsed')", what="the chat hidden")
        live.settle()
        hidden = live.evaluate(BOXES)
        live.evaluate("document.getElementById('wb-toggle').click()")
        live.wait_for("!document.getElementById('app').classList.contains('wb-collapsed')", what="the chat shown")
        live.settle()
        again = live.evaluate(BOXES)
    finally:
        live._send("Emulation.clearDeviceMetricsOverride", {})
    # (the Appearance gear left the workspace, Areen 18 Dec - test_ws_frame; where a page still has it, it holds still)
    gear = shown["gear"]["shown"]
    assert shown["tabs"]["shown"] and shown["stage"]["shown"], shown
    # the tab bar (and the gear): same place, same height, chat shown or hidden
    for part in ("tabs", "gear") if gear else ("tabs",):
        assert (hidden[part]["y"], hidden[part]["h"]) == (shown[part]["y"], shown[part]["h"]), (part, shown, hidden)
    if gear:
        assert hidden["gear"]["x"] == shown["gear"]["x"], (shown, hidden)
    assert hidden["tabNames"] == shown["tabNames"], (shown, hidden)          # the Mesh / Repair tabs did not move
    # the file bar stays one row in the chat's column: Show chat and Upload geometry where they were
    for part in ("bar", "upload"):
        assert hidden[part] == shown[part], (part, shown, hidden)
    # (the fold's own button reads Show chat now - its width follows its word - but it stays put)
    assert [hidden["toggle"][k] for k in ("x", "y", "h")] == [shown["toggle"][k] for k in ("x", "y", "h")], (shown, hidden)
    assert hidden["bar"]["y"] == hidden["tabs"]["y"] and hidden["bar"]["h"] == hidden["tabs"]["h"], hidden
    # Upload geometry never runs into the gear
    for s in (shown, hidden) if gear else ():
        assert not _overlap(s["upload"], s["gear"]), s
    # only the conversation went: the viewer grew left into its room, its top where it was
    assert not hidden["stage"]["shown"], hidden
    assert hidden["viewer"]["x"] == 0 and hidden["viewer"]["right"] == shown["viewer"]["right"], (shown, hidden)
    assert hidden["viewer"]["y"] == shown["viewer"]["y"], (shown, hidden)
    assert hidden["toggleText"] != shown["toggleText"], (shown, hidden)
    # showing it again puts every piece back exactly
    assert {k: v for k, v in again.items() if k != "toggleText"} == \
        {k: v for k, v in shown.items() if k != "toggleText"}, (shown, again)
    assert_clean(live, "hiding and showing the chat")
