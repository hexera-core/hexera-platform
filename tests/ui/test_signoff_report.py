# Responsibility: Verify RESULT-tmp5 in a real browser - a delivered result that holds its sign-off report has one
#                 "Report" button beside Download (a fresh-link download of that file) and the report in the Download
#                 menu; no button while a run is going, none while a change runs on the view, and none on a result
#                 without the report (never an empty control).
# Boundaries: the surface is the backend's own (test_heatmap's three hexes); only the network is stood in for. One
#             screenshot is saved when FEATURE_SHOTS names a folder.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_result_panel import _open
from test_worst_elements import _shot

pytestmark = pytest.mark.ui

FILES = [
    {"id": "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa", "type": "mesh_bundle", "label": "OpenFOAM case", "size": 2_400_000,
     "url": "https://store/bundle"},
    {"id": "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb", "type": "signoff_report", "label": "Sign-off report (.html)",
     "size": 210_000, "url": "https://store/signoff"},
]


def _buttons(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}');
      const b = v.querySelector('.rp-signoff');
      return {{n: v.querySelectorAll('.rp-signoff').length, row: v.querySelectorAll('.rp-dlrow').length,
               text: b ? b.textContent.trim() : null, id: b ? b.dataset.artifactId : null,
               job: b ? b.dataset.job : null, shown: b ? getComputedStyle(b).display !== 'none' : false,
               menu: [...v.querySelectorAll('.rp-dlmenu .v-dlbtn b')].map(x => x.textContent)}}; }})()""")


def test_a_delivered_result_has_one_report_button_beside_download(live, tmp_path):
    _open(live, "so-done", _payload(tmp_path), {"metrics": {"pass": True}, "files": FILES, "notes": []})
    got = _buttons(live, "so-done")
    assert got["n"] == 1 and got["row"] == 1 and got["text"] == "Report" and got["shown"], got
    # a click asks for a fresh link to that very file, like every download
    assert got["id"] == FILES[1]["id"] and got["job"] == "so-done", got
    # and the Download menu lists it too, by its name
    assert "Sign-off report (.html)" in got["menu"], got
    # a change run on this view: the button is gone while it runs, back after
    live.evaluate("document.getElementById('viewer-so-done').classList.add('v-changing')")
    assert _buttons(live, "so-done")["shown"] is False
    live.evaluate("document.getElementById('viewer-so-done').classList.remove('v-changing')")
    assert _buttons(live, "so-done")["shown"] is True
    _shot(live, "feature2_report_button.png")
    assert_clean(live, "the Report button")


def test_no_report_button_while_a_run_is_going(live, tmp_path):
    live.evaluate("""(async () => { const s = await import('/static/js/core/state.js');
      s.set.jobId('so-live'); s.set.jobStatus('running'); })()""")
    _open(live, "so-live", _payload(tmp_path), {"metrics": {"pass": True}, "files": FILES, "notes": []})
    got = _buttons(live, "so-live")
    assert got["n"] == 0 and got["row"] == 0, got
    live.evaluate("""(async () => { const s = await import('/static/js/core/state.js'); s.set.jobStatus(''); })()""")
    assert_clean(live, "a run going")


def test_a_result_without_the_report_has_no_button_and_no_empty_row(live, tmp_path):
    _open(live, "so-old", _payload(tmp_path), {"metrics": {"pass": True}, "files": FILES[:1], "notes": []})
    got = _buttons(live, "so-old")
    assert got["n"] == 0 and got["row"] == 0, got
    assert live.evaluate("!!document.querySelector('#viewer-so-old .v-dl > .rp-dltrig')")
    assert_clean(live, "an older result")
