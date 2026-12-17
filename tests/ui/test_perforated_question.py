# Responsibility: Verify INS-23's reading on the stage: a part read as a perforated plate shows what it was read as -
# the plate's two sides as the openings, the check's question beside it with "Say otherwise in the chat" - read-only
# (INFO-ONLY, 17 Dec: no answer to pick on the panel), and it goes on by itself with what was read.
# Boundaries: the page the user is served, with its own composer and stage; only the network is stood in for (the
# check, the skin).
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "perforated-ask"
QUESTION = "This looks like a perforated plate: 4 holes of 4 mm through a 5 mm plate. Flow goes through the holes?"
ANSWERS = ["Yes", "No, each hole is its own passage", "No, the flow goes around it"]


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((-0.03, -0.03, 0.0), (0.03, 0.03, 0.005))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _opening(i: int, name: str, role: str, d: float, z: float, x: float = 0.0) -> dict:
    return {"id": i, "name": name, "role": role, "shape": "circle", "kind": "ring", "diameter_mm": d,
            "centroid_mm": [x, 0.0, z], "normal": [0, 0, 1 if z >= 0 else -1], "confidence": 0.7}


def _check() -> dict:
    sides = [_opening(1, "inlet", "inlet", 67.7, 29.0), _opening(2, "outlet", "outlet", 67.7, -24.0)]
    holes = [_opening(k + 1, "inlet" if k == 0 else f"outlet_{k}", "inlet" if k == 0 else "outlet", 4.0, 5.0,
                      -12.0 + 8.0 * k) for k in range(4)]
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "route": "flow",
            "proposal": {"part": "a sieve", "input_kind": "body-surface", "flow": "internal",
                         "openings": sides, "size_mm": [60.0, 60.0, 5.0], "seed_point_mm": None, "notes": [],
                         "perforated": {"rule": "INS-23", "kind": "plate", "question": QUESTION, "answers": ANSWERS,
                                        "holes_openings": holes},
                         "unit": "mm", "unit_basis": "file_declared", "scale_to_m": 0.001}}


def test_the_perforated_reading_is_shown_and_goes_on_by_itself(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      window.__confirmed = null;
      const json = (v) => Promise.resolve(new Response(JSON.stringify(v), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const url = String(u);
        if (url.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (url.includes('/geometry/__S__/check/confirm')) { window.__confirmed = JSON.parse(o.body); return json({message: 'ok', next: null}); }
        if (url.includes('/geometry/__S__/check')) return json(CHECK);
        return real(u, o);
      };
      const { set } = await import('/static/js/core/state.js');
      set.sessionId('__S__');
      const C = await import('/static/js/shell/composer.js');
      C.watchGeometryCheck('__S__');
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(_check()))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90, what="the geometry stage to open")
    read = f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      return {{text: (root.querySelector('.gc-perf') || {{}}).textContent || '',
               answers: root.querySelectorAll('.gc-perf input, .gc-perf label, .gc-perf button').length,
               rows: root.querySelectorAll('.gc-table tbody tr').length,
               pins: window._vdbg['gstage:{SESSION}'].pins(), flow: root.querySelector('.gc-flow').value}};
    }})()"""
    live.wait_for(f"document.querySelector('#gstage-{SESSION} .gc-perf')", timeout=30, what="the perforated reading")
    got = live.evaluate(read)
    # the question with its three answers, as before (the information tab keeps it out of sight; the chat asks it)
    assert QUESTION in got["text"] and all(a in got["text"] for a in ANSWERS), got
    assert {k: got[k] for k in ("answers", "rows", "pins", "flow")} == {"answers": 6, "rows": 2, "pins": 2,
                                                                        "flow": "internal"}, got

    # nothing to press: it goes on by itself with the plate's two sides
    live.wait_for("window.__confirmed !== null", timeout=30, what="the facts to go on by themselves")
    body = live.evaluate("window.__confirmed")
    assert body["flow"] == "internal"
    assert sorted(o["name"] for o in body["openings"]) == ["inlet", "outlet"], body["openings"]
    assert_clean(live, "the perforated reading on the stage")
