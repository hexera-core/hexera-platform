# Responsibility: Verify the Pipeline view inside the real workspace frame on ?mock=1: it opens on a build's boxes; a
#   click on a setting puts that build, box and setting in the real chip; "3 of 6 done" follows a push list played
#   through mock_push (the stream's own door).
# Boundaries: the shipped page with the shipped mock layer; the push list is the package's own (pipeline/mock_events.js).
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_ws_plot_frame import _ready

pytestmark = pytest.mark.ui

PANE = "document.querySelector('#workbench > .ws-pane[data-w=pipeline]')"


def test_pipeline_in_the_frame_sets_the_chip_and_follows_the_study(live, base_url):
    _ready(live, base_url)
    live.evaluate("window.__reg.openWindow('pipeline', {builds: [14]})")
    live.wait_for(f"{PANE} && !{PANE}.hidden && {PANE}.querySelectorAll('.wpl-box:not(.wpl-ghost)').length >= 4", timeout=20,
                  what="the boxes of build #14")
    names = live.evaluate(f"[...{PANE}.querySelectorAll('.wpl-name')].map(b => b.textContent)")
    assert names == ["CAD in", "Check & clean", "Surface mesh", "Volume & layers", "Quality", "Export"], names
    assert live.evaluate(f"{PANE}.querySelectorAll('input, select, textarea').length") == 0

    live.evaluate(f"""[...{PANE}.querySelectorAll('.wpl-set')].find(b => b.textContent === 'base size 4 mm').click()""")
    ctx = live.evaluate("window.__reg.getContext()")
    assert ctx == {"build": 14, "step": "Surface mesh", "input": "base_size_mm"}, ctx

    live.evaluate("""(async () => {
      const { play } = await import('/static/js/api/mock_push.js');
      const { STUDY_SIX } = await import('/static/js/workspace/pipeline/mock_events.js');
      await play(STUDY_SIX, {gapMs: 5});
    })()""")
    line = live.evaluate(f"{PANE}.querySelector('.wpl-study').textContent")
    assert line == "Study \u00b7 Best shape under 20 M \u00b7 3 of 6 done \u00b7 1 failed", line
    vol = live.evaluate(f"{PANE}.querySelector('.wpl-count[data-box=volume]').textContent")
    assert vol == "3 of 6 done", vol
    assert_clean(live, "the Pipeline view in the frame")
