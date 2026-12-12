# Responsibility: Verify RESULT-8 in a real browser - after a change run (and after a reload of its page), "Before | After" splits the canvas with a draggable line: the earlier mesh left of it, the new one right, on one camera, the marked place still drawn; off by default, Esc closes it; for an FEA model and a flow mesh alike; when the earlier mesh cannot be read the control goes and the section says so.
# Boundaries: the shipped viewer in a real browser; the surfaces are the worker's own (an FEA model through render/viewer_pack, the three-hex flow row through the polyMesh viewer); only the network is stood in for. Screenshots when FEATURE_SHOTS names a folder.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_heatmap import _payload
from test_worst_elements import _model, _shot

pytestmark = pytest.mark.ui

OLD, NEW = "ba-old", "ba-new"

STUB = r"""(() => {
  window.__BA = __CFG__;
  const json = (x, s) => Promise.resolve(new Response(JSON.stringify(x),
    {status: s || 200, headers: {'Content-Type': 'application/json'}}));
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => {
    const s = String(u), c = window.__BA;
    if (s.includes('/api/v1/ws/ticket')) return json({detail: 'no stream here'}, 404);
    if (s.includes('/client-config')) return json({});
    if (s.includes('/simulation/__OLD__/surface')) return c.old ? json(c.old) : json({detail: 'gone'}, 404);
    if (s.includes('/simulation/__NEW__/surface')) return json(c.neu);
    if (s.includes('/api/v1/')) return json({detail: 'not here'}, 404);
    return real(u, o);
  };
})();""".replace("__OLD__", OLD).replace("__NEW__", NEW)


def _open_new(live, old, neu, mark, parent: str = "replaces") -> None:
    live.evaluate(STUB.replace("__CFG__", json.dumps({"old": old, "neu": neu})))
    live.evaluate("""(async () => {
      const { openViewer } = await import('/static/js/viewer/viewer.js');
      await openViewer('__NEW__', document.getElementById('stage'), {metrics: {pass: true}, files: [],
        __PARENT__: '__OLD__', markResults: [__MARK__]});
    })()""".replace("__PARENT__", parent).replace("__OLD__", OLD).replace("__NEW__", NEW).replace("__MARK__", json.dumps(mark)), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['{NEW}:done'] && document.querySelector('#v-done-{NEW} .d-ba')",
                  timeout=60, what="the changed mesh and its Before | After")


def _split(live) -> dict:
    return live.evaluate(f"""(() => {{ const s = window._vdbg['{NEW}:done'].split(), c = window._vdbg['{NEW}:tools'].camera();
      if (!s) return null;
      const d = [0, 1, 2].map(k => c.focal[k] - c.position[k]), u = c.up;
      const right = [d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0]];
      const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
      return {{...s, rightDot: dot(s.right, right), leftDot: dot(s.left, right), cam: c}}; }})()""")


@pytest.mark.parametrize("route", ["fea", "cfd"])
def test_before_after_splits_the_canvas_on_one_camera(live, tmp_path, route):
    if route == "fea":
        old, _ = _model(False)                       # 1,944 hexahedra
        neu, _ = _model(True)                        # the same block, half of it tetrahedra now
        mark = {"ordinal": 1, "status": "done", "said": "The right half is tetrahedra now.",
                "where": {"center_m": [0.0135, 0.006, 0.009], "radius_m": 0.004}}
    else:
        old = _payload(tmp_path / "old")
        neu = _payload(tmp_path / "new", shear=0.0)
        mark = {"ordinal": 1, "status": "done", "said": "The last cell is square now.",
                "where": {"center_m": [2.5, 0.5, 0.5], "radius_m": 0.4}}
    _open_new(live, old, neu, mark)
    assert _split(live) is None                                     # off by default
    cam0 = live.evaluate(f"window._vdbg['{NEW}:tools'].camera()")
    live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').click()")
    live.wait_for(f"document.getElementById('viewer-{NEW}').classList.contains('v-split-on')", timeout=30, what="split")
    s = _split(live)
    assert s["before"] > 0 and s["after"] > 0 and s["rightDot"] > 0 > s["leftDot"], s
    for k in ("position", "focal", "up"):                         # one camera: opening it moves nothing
        assert s["cam"][k] == pytest.approx(cam0[k], abs=1e-9), (k, cam0, s["cam"])
    assert live.evaluate(f"window._vdbg['{NEW}:done'].rings()") == 1          # the marked place, over both
    # the line drags: a pointer on the handle moves it to where the pointer is
    moved = live.evaluate(f"""(() => {{ const h = document.querySelector('#v-canvas-{NEW} .v-split-h');
      const r = document.getElementById('v-canvas-{NEW}').getBoundingClientRect(), y = r.top + r.height / 2;
      const ev = (t, x) => h.dispatchEvent(new PointerEvent(t, {{bubbles: true, pointerId: 1, clientX: x, clientY: y}}));
      h.setPointerCapture = () => {{}};
      ev('pointerdown', r.left + r.width * 0.5); ev('pointermove', r.left + r.width * 0.35); ev('pointerup', r.left + r.width * 0.35);
      return window._vdbg['{NEW}:done'].split().fx; }})()""")
    assert moved == pytest.approx(0.35, abs=0.01), moved
    before = _split(live)
    _shot(live, f"featureB_before_after_{route}.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!document.getElementById('viewer-{NEW}').classList.contains('v-split-on')", what="closed")
    assert _split(live) is None and before["fx"] == pytest.approx(0.35, abs=0.01)
    assert live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').getAttribute('aria-pressed')") == "false"
    assert_clean(live, f"before | after on a {route} mesh")


def test_without_the_earlier_mesh_the_control_goes_and_says_so(live, tmp_path):
    neu = _payload(tmp_path / "new")
    _open_new(live, None, neu, {"ordinal": 1, "status": "done", "said": "Finer here.",
                                "where": {"center_m": [2.5, 0.5, 0.5], "radius_m": 0.4}})
    live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').click()")
    live.wait_for(f"!document.querySelector('#v-done-{NEW} .d-ba')", timeout=30, what="the control to go")
    said = live.evaluate(f"document.querySelector('#v-done-{NEW} .d-nobefore').textContent")
    assert said == "The earlier mesh can't be shown next to this one."
    assert _split(live) is None


def test_after_a_reload_the_control_reads_the_run_the_change_was_made_from(live, tmp_path):
    """A reloaded page has no page memory of the change: the job itself names the run it was made from
    (changed_from -> stream.terminalResult's changedFrom -> openViewer's earlier), and the control reads that run."""
    data = live.evaluate(f"""(async () => {{ const {{ terminalResult }} = await import('/static/js/realtime/stream.js');
      return terminalResult({{id: '{NEW}', status: 'succeeded', changed_from: '{OLD}'}}, '').changedFrom; }})()""")
    assert data == OLD
    _open_new(live, _payload(tmp_path / "old"), _payload(tmp_path / "new", shear=0.0),
              {"ordinal": 1, "status": "done", "said": "The last cell is square now.",
               "where": {"center_m": [2.5, 0.5, 0.5], "radius_m": 0.4}}, parent="earlier")
    live.evaluate(f"document.querySelector('#v-done-{NEW} .d-ba').click()")
    live.wait_for(f"document.getElementById('viewer-{NEW}').classList.contains('v-split-on')", timeout=30, what="split")
    s = _split(live)
    assert s["before"] > 0 and s["after"] > 0, s
    live.press("Escape", vk=27)
    assert_clean(live, "before | after after a reload")
