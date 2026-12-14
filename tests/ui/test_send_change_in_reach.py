# Responsibility: Verify in a real browser that the Selection's "Pick faces" stays in sight on a short window (768 px tall) with
# the result panel's Notes and Hot spots both open, and that the panel scrolls to show everything else.
# Boundaries: the shipped viewer opened as the workbench, fed the backend's own surface; only the network is stood in for.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_result_panel import LONG_FILES, NOTES, _fea_payload, _open

pytestmark = pytest.mark.ui

PROBE = """((j) => {
  const v = document.getElementById('viewer-' + j), bar = v.querySelector('.v-bar');
  const btn = document.getElementById('v-facebtn-' + j), r = btn.getBoundingClientRect(), b = bar.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return {vh: innerHeight, btn: [r.top, r.bottom], bar: [b.top, b.bottom], scroll: [bar.scrollHeight, bar.clientHeight],
          changes: v.querySelector('.v-review').getBoundingClientRect().bottom, overflow: getComputedStyle(bar).overflowY,
          page: [document.scrollingElement.scrollHeight, document.scrollingElement.clientHeight],
          hit: !!top && (top === btn || btn.contains(top)),
          open: [...v.querySelectorAll('details.rp-drop')].map(d => d.open)};
})"""


def _fea_surface(tmp_path) -> dict:
    surf = _payload(tmp_path, shear=0.0)
    fea = _fea_payload()["surface"]["fea"]
    for h in fea["hot_spots"]:
        h["faces"], h["at_m"] = ["wall"], [0.5, 0.5, 1.0]
    fea["check"] = {"rows": [{"ok": False, "words": n} for n in NOTES * 6]}
    surf["fea"] = fea
    return surf


@pytest.mark.parametrize("width", [1366, 1024])
def test_send_change_stays_in_sight_with_notes_and_hot_spots_open(live, tmp_path, width):
    live._send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 768, "deviceScaleFactor": 1,
                                                       "mobile": False})
    try:
        job = f"sc-{width}"
        _open(live, job, _fea_surface(tmp_path), {"metrics": {"pass": True}, "files": LONG_FILES, "notes": [],
                                                  "createdAt": "2026-10-29T10:00:00Z",
                                                  "endedAt": "2026-10-29T10:03:20Z"})
        live.wait_for(f"document.querySelector('#viewer-{job} .rp-notes') && "
                      f"document.querySelector('#viewer-{job} .rp-spots')", timeout=30, what="both lists")
        live.evaluate(f"document.querySelectorAll('#viewer-{job} details.rp-drop').forEach(d => {{ d.open = true; }})")
        out = live.evaluate(f"{PROBE}({job!r})")
        # scrolled to its end, the last list row sits above the Changes box, never under it
        end = live.evaluate(f"""(() => {{
          const v = document.getElementById('viewer-{job}'), bar = v.querySelector('.v-bar');
          bar.scrollTop = bar.scrollHeight;
          const rows = [...v.querySelectorAll('.rp-spots .rp-spotkind')], last = rows[rows.length - 1];
          return {{last: last.getBoundingClientRect().bottom, changes: v.querySelector('.v-review').getBoundingClientRect().top,
                   btn: document.getElementById('v-facebtn-{job}').getBoundingClientRect().bottom, vh: innerHeight}};
        }})()""")
    finally:
        live._send("Emulation.clearDeviceMetricsOverride", {})
    assert out["open"] == [True, True], out
    # the lists are longer than the panel: the panel scrolls, the page does not
    assert out["scroll"][0] > out["scroll"][1] and out["overflow"] in ("auto", "scroll"), out
    assert out["page"][0] <= out["page"][1], out
    # the button is on screen, inside the panel, and nothing covers it
    assert 0 <= out["btn"][0] and out["btn"][1] <= out["vh"], out
    assert out["bar"][0] <= out["btn"][0] and out["btn"][1] <= out["bar"][1] + 0.5, out
    assert out["hit"], out
    # the Changes box sits on the panel's foot: no list line shows through below it
    assert abs(out["changes"] - out["bar"][1]) <= 1, out
    assert end["last"] <= end["changes"] + 0.5 and end["btn"] <= end["vh"], end
    assert_clean(live, "the result panel on a short window")
