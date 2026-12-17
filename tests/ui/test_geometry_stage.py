# Responsibility: Verify the geometry check opens as a 3D stage in a real browser - the part with a
# pin on every opening, a pin click selecting its row, a name the chat changed following on the
# sticker, the facts going on by themselves (INFO-ONLY, 17 Dec: nothing to press), and the part
# staying beside the conversation (the intake's one viewer), its facts beside it, until the run starts.
# Boundaries: the skin payload is the one the worker stores; only the network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "stage-session"


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (1.0, 0.5, 0.5))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _check() -> dict:
    # two openings on the box's short ends, as the scout would report them: metres for the
    # scene, millimetres for the person
    return {"status": "ready", "skin": True, "pictures": [], "proposal": {
        "part": "test duct", "input_kind": "body-surface", "flow": "internal",
        "size_mm": [1000.0, 500.0, 500.0], "seed_point_mm": [500.0, 250.0, 250.0], "notes": [],
        "openings": [
            {"id": 1, "name": "inlet", "role": "inlet", "shape": "circle", "diameter_mm": 400.0,
             "centroid_m": [0.0, 0.25, 0.25], "centroid_mm": [0.0, 250.0, 250.0], "normal": [-1, 0, 0], "confidence": 0.9},
            # a name with a quote in it: it must survive the form's attribute, not end it early
            {"id": 2, "name": '2" outlet', "role": "outlet", "shape": "circle", "diameter_mm": 400.0,
             "centroid_m": [1.0, 0.25, 0.25], "centroid_mm": [1000.0, 250.0, 250.0], "normal": [1, 0, 0], "confidence": 0.8},
        ]}}


def test_the_check_opens_as_a_stage_and_goes_on_by_itself(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin'))
          return Promise.resolve(new Response(JSON.stringify(SKIN),
            {status: 200, headers: {'Content-Type': 'application/json'}}));
        return real(u, o);
      };
      window.__confirmed = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; },
         amend: async () => ({ok: true})});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps({**_check(), "go": True}))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90,
                  what="the geometry stage to initialise")

    # the stage took the workbench, with one pin per opening on the canvas
    opened = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      return {{pins: h.pins(), selected: h.selected(), fellBack: !!window.__fellBack,
               wb: document.getElementById('app').classList.contains('wb'),
               inWorkbench: !!document.querySelector('#workbench #gstage-{SESSION}'),
               rows: document.querySelectorAll('#gstage-{SESSION} .gc-table tbody tr').length,
               pinEls: document.querySelectorAll('#gstage-{SESSION} .gc-pin').length}};
    }})()""")
    assert opened["fellBack"] is False, opened
    assert opened["pins"] == 2 and opened["pinEls"] == 2 and opened["rows"] == 2, opened
    assert opened["wb"] is True and opened["inWorkbench"] is True, opened
    assert opened["selected"] is None
    # CHECK-2: which is which on the picture - each sticker says its name, and its role when the name does not;
    # a name the chat changed (the served proposal moving) follows on the sticker
    fed = _check(); fed["proposal"]["openings"][0]["name"] = "feed"
    labels = live.evaluate(f"""(() => {{
      const pins = () => [...document.querySelectorAll('#gstage-{SESSION} .gc-pin')].map(p => p.textContent).sort();
      const before = pins();
      window.__stage.update({json.dumps(fed)});
      const after = pins();
      window.__stage.update({json.dumps(_check())});
      return {{before, after}};
    }})()""")
    assert labels == {"before": ["1 inlet", '2 2" outlet'], "after": ["1 feed (inlet)", '2 2" outlet']}, labels

    # clicking pin 2 selects its row; looking into opening 1 selects that one instead
    picked = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      [...document.querySelectorAll('#gstage-{SESSION} .gc-pin')].find(p => p.textContent.startsWith('2 ')).click();
      const afterPin = {{sel: h.selected(),
        row: document.querySelector('#gstage-{SESSION} .gc-table tr.sel')?.dataset.id || null}};
      h.look(1);
      return {{afterPin, afterLook: h.selected(), visible: h.visible()}};
    }})()""")
    assert picked["afterPin"] == {"sel": 2, "row": "2"}, picked
    assert picked["afterLook"] == 1, picked
    assert picked["visible"] >= 1

    # nothing to press: the facts went on by themselves, and the page is handed back
    live.wait_for("window.__confirmed !== null", timeout=30, what="the confirmation to be sent")
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")
    kept = live.evaluate(f"""(() => ({{
      kept: !!document.getElementById('gstage-{SESSION}'),
      panel: !document.querySelector('#gstage-{SESSION} .gc-panel').hidden,
      split: document.getElementById('app').classList.contains('intake'),
      wb: document.getElementById('app').classList.contains('wb')}}))()""")
    # THE INTAKE'S ONE VIEWER: the part stays beside the conversation until the run starts, its facts beside it
    assert kept == {"kept": True, "panel": True, "split": True, "wb": True}, kept
    done = live.evaluate(f"""(async () => {{
      const {{ endIntake }} = await import('/static/js/viewer/intake_view.js');
      endIntake();
      return {{body: window.__confirmed,
        gone: !document.getElementById('gstage-{SESSION}'),
        wb: document.getElementById('app').classList.contains('wb'),
        hook: !!(window._vdbg && window._vdbg['gstage:{SESSION}'])}};
    }})()""")
    body = done["body"]
    assert body["input_kind"] == "body-surface" and body["flow"] == "internal"
    assert [o["name"] for o in body["openings"]] == ["inlet", '2" outlet']
    assert body["openings"][0]["diameter_mm"] == 400.0 and body["openings"][0]["centroid_mm"] == [0.0, 250.0, 250.0]
    assert body["seed_point_mm"] == [500.0, 250.0, 250.0]
    assert done["gone"] is True and done["wb"] is False and done["hook"] is False, done
    assert_clean(live, "the geometry stage")


def test_a_check_without_a_skin_keeps_the_same_screen_and_says_the_part_is_not_drawn(live):
    """17 Dec (one panel, the same screen every time): a part whose drawing cannot be had is never swapped for another
    screen - no card in the chat stands in. The stage stays, its one panel beside the canvas, and the canvas says the
    part could not be drawn; the facts still go on by themselves."""
    live.evaluate("""(async () => {
      const CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-bare/check/skin')
        ? Promise.resolve(new Response(JSON.stringify({detail: 'No skin'}),
            {status: 404, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__bareSent = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stageResult = await openGeometryStage('__S__-bare', CHECK,
        async (body) => { window.__bareSent = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), drawAgainMs: [50, 50]});
    })()""".replace("__CHECK__", json.dumps(_check())).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"/could not be drawn/.test((document.getElementById('gs-load-{SESSION}-bare') || {{}}).textContent || '')",
                  timeout=30, what="the canvas to say the part is not drawn")
    state = live.evaluate(f"""(() => ({{
      result: !!window.__stageResult,
      stage: !!document.getElementById('gstage-{SESSION}-bare'),
      panel: !!document.querySelector('#gstage-{SESSION}-bare .gc-panel'),
      cards: document.querySelectorAll('.gc-card, .fea-card, .tm-card, .req-card').length}}))()""")
    assert state == {"result": True, "stage": True, "panel": True, "cards": 0}, state
    live.wait_for("window.__bareSent !== null", timeout=30, what="the facts to go on without the picture")
