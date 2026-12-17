# Responsibility: Verify the stage opens the moment the part is measured - the measuring step's
# labels shown read-only (INFO-ONLY, 17 Dec: the panel holds no control) with one info line that
# says what is happening - fills in the model's labels when they arrive, follows a unit settled in
# the chat, uses the measured names when the naming gives up or stalls, and then sends the facts on
# by itself (no Proceed on the panel). Also that the prepared skin draws - smooth normals, sharp
# edges - with none of the view cube, snap buttons or hint bar that were removed.
# Boundaries: the skin is the one the worker stores, built through the same code; only the
# network is stood in for. The composer's pace (the naming grace) is stood in for by goOn().
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "stage-naming"


def _skin() -> dict:
    import numpy as np

    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.skin_mesh import edges_block, prepare_skin, skin_patch
    prep = prepare_skin(np.asarray(_box_triangles((0.0, 0.0, 0.0), (1.0, 0.5, 0.5)), dtype=float))
    return {"kind": "skin", "mesh_units": "m", "is_mesh": False, "cell_count": 0,
            "patches": [skin_patch(prep)], "edges": edges_block(prep)}


def _openings(named: bool) -> list:
    return [
        {"id": 1, "name": "water_in" if named else "inlet", "role": "inlet", "shape": "circle", "diameter_mm": 400.0,
         "centroid_m": [0.0, 0.25, 0.25], "centroid_mm": [0.0, 250.0, 250.0], "normal": [-1, 0, 0], "confidence": 0.9 if named else 0.6},
        {"id": 2, "name": "air_out" if named else "outlet", "role": "outlet", "shape": "circle", "diameter_mm": 400.0,
         "centroid_m": [1.0, 0.25, 0.25], "centroid_mm": [1000.0, 250.0, 250.0], "normal": [1, 0, 0], "confidence": 0.8 if named else 0.6},
    ]


def _faces() -> list:
    # the two mouths, and two concentric flat faces on the top the scout measured but did not
    # propose - a coaxial fitting's outer (300 mm) and inner (100 mm) port, largest first as the
    # scout lists them
    return [{"face": 1, "kind": "ring", "shape": "circle", "centroid_m": [0.0, 0.25, 0.25], "centroid_mm": [0.0, 250.0, 250.0],
             "normal": [-1, 0, 0], "area_mm2": 125664.0, "diameter_mm": 400.0},
            {"face": 2, "kind": "ring", "shape": "circle", "centroid_m": [1.0, 0.25, 0.25], "centroid_mm": [1000.0, 250.0, 250.0],
             "normal": [1, 0, 0], "area_mm2": 125664.0, "diameter_mm": 400.0},
            {"face": 8, "kind": "ring", "shape": "circle", "centroid_m": [0.5, 0.25, 0.5], "centroid_mm": [500.0, 250.0, 500.0],
             "normal": [0, 0, 1], "area_mm2": 70686.0, "diameter_mm": 300.0},
            {"face": 7, "kind": "disc", "shape": "circle", "centroid_m": [0.5, 0.25, 0.5], "centroid_mm": [500.0, 250.0, 500.0],
             "normal": [0, 0, 1], "area_mm2": 7854.0, "diameter_mm": 100.0}]


def _check(status: str, naming_requested: bool = False) -> dict:
    named = status == "ready"
    return {"status": status, "named": named, "skin": True, "pictures": [], "naming_requested": naming_requested, "go": True, "proposal": {
        "part": "test duct" if named else "", "input_kind": "body-surface", "flow": "internal",
        "size_mm": [1000.0, 500.0, 500.0], "seed_point_mm": [500.0, 250.0, 250.0], "notes": [],
        "openings": _openings(named), "faces": _faces()}}


CONTROLS = ("input,select,textarea,button:not([aria-expanded]),[contenteditable=true],"
            "[role=radio],[role=switch],[role=checkbox]")


def _open(live, sid: str, check: dict, extra: str = "") -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed = window.__confirmed || {}; window.__fellBack = false;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stages = window.__stages || {};
      window.__stages['__S__'] = await openGeometryStage('__S__', CHECK,
        async (body) => { window.__confirmed['__S__'] = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; },
         amend: async (_s, body) => { (window.__amended = window.__amended || []).push(body); return {ok: true}; }__EXTRA__});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(check))
       .replace("__S__", sid).replace("__EXTRA__", extra), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{sid}']", timeout=90, what="the geometry stage to initialise")


def _look(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const panel = root.querySelector('.gc-panel');
      return {{naming: window.__stages['{sid}'].isNaming(), info: root.querySelector('.gc-info').textContent.trim(),
               controls: [...panel.querySelectorAll('{CONTROLS}')].map(e => e.className || e.tagName),
               names: [...root.querySelectorAll('.gc-table tbody tr:not([hidden]) .gc-name')].map(e => e.value),
               unit: (root.querySelector('.gc-unit-v') || {{}}).textContent,
               hint: (root.querySelector('.gc-unit-hint') || {{textContent: ''}}).textContent,
               symbols: [...new Set([...root.querySelectorAll('.gc-u')].map(e => e.textContent))],
               lead: root.querySelector('.gc-lead').textContent, confirmed: window.__confirmed['{sid}'] || null}};
    }})()""")


def test_the_stage_opens_while_naming_then_takes_the_models_labels_and_goes_on_by_itself(live):
    _open(live, SESSION, _check("scouted"))
    # SCOUTED: the part is there to turn, the code's labels are shown as text - nothing to fill in - and nothing is
    # sent while the part is still to be named
    naming = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      return {{fellBack: window.__fellBack, pins: h.pins(), edges: h.edges(), smooth: h.smooth(),
               bare: !root.querySelector('.v-hint') && !root.querySelector('.gc-views'),
               axes: {{el: !!root.querySelector('.gc-axes'), lines: root.querySelectorAll('.gc-axes line').length,
                      labels: [...root.querySelectorAll('.gc-axes text')].map(t => t.textContent), now: h.axes()}}}};
    }})()""")
    assert naming["fellBack"] is False and naming["pins"] == 2, naming
    assert naming["edges"] == 12 and naming["smooth"] is True and naming["bare"] is True, naming
    seen = _look(live, SESSION)
    assert seen["naming"] is False and not [c for c in seen["controls"] if "proceed" in c or "rc-go" in c] and seen["names"] == ["inlet", "outlet"], seen
    assert seen["confirmed"] is None, seen
    # the axes overlay: three lines with their letters, and from the opening view Z runs up the screen
    ax = naming["axes"]
    assert ax["el"] is True and ax["lines"] == 3 and ax["labels"] == ["X", "Y", "Z"], ax
    assert ax["now"]["z"][1] > 0.7, ax
    # turn the camera to look at the front (from -Y, Z up): X runs right, Z up, Y straight away
    # from the viewer and dimmed; then to look from above: Y runs up the screen, Z at the viewer
    turned = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      const cam = h.cam(), fp = cam.getFocalPoint();
      const dimmed = () => ['x', 'y', 'z'].map(k => root.querySelector('.gc-axes line.ax-' + k).classList.contains('back'));
      cam.setPosition(fp[0], fp[1] - 3, fp[2]); cam.setViewUp(0, 0, 1);
      const front = {{axes: h.axes(), dimmed: dimmed()}};
      cam.setPosition(fp[0], fp[1], fp[2] + 3); cam.setViewUp(0, 1, 0);
      const top = {{axes: h.axes(), dimmed: dimmed()}};
      return {{front, top}};
    }})()""")
    fr = turned["front"]["axes"]
    assert abs(fr["x"][0] - 1) < 0.01 and abs(fr["z"][1] - 1) < 0.01 and fr["y"][2] < -0.99, turned
    assert turned["front"]["dimmed"] == [False, True, False], turned
    tp = turned["top"]["axes"]
    assert abs(tp["y"][1] - 1) < 0.01 and tp["z"][2] > 0.99 and turned["top"]["dimmed"] == [False, False, False], turned

    # WHICH WAY IS UP: a part drawn upside down is turned the right way from the canvas's "Up"
    # selector (a view setting on the canvas, not the panel), remembered for this check, and +Z puts it back
    flipped = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      const sel = document.getElementById('gs-up-{SESSION}');
      sel.value = '-z'; sel.dispatchEvent(new Event('change'));
      const r = {{axis: h.upAxis(), z: h.axes().z, kept: localStorage.getItem('hexera.view-up.session.{SESSION}')}};
      h.setUp('+z'); r.back = h.axes().z;
      return r;
    }})()""")
    assert flipped["axis"] == "-z" and flipped["kept"] == "-z", flipped
    assert flipped["z"][1] < -0.7 and flipped["back"][1] > 0.7, flipped

    # the naming was asked for: the info line says so, and still nothing is sent
    live.evaluate(f"window.__stages['{SESSION}'].update({json.dumps(_check('scouted', naming_requested=True))})")
    asked = _look(live, SESSION)
    assert asked["naming"] is True and "Naming the openings" in asked["info"] and asked["confirmed"] is None, asked

    # READY: the model's labels replace the code's, the stickers keep the code's positions and say the new names
    live.evaluate(f"window.__stages['{SESSION}'].update({json.dumps(_check('ready'))})")
    ready = _look(live, SESSION)
    assert ready["naming"] is False and ready["names"] == ["water_in", "air_out"], ready
    assert ready["lead"].startswith("test duct") and not [c for c in ready["controls"] if "proceed" in c or "rc-go" in c] and ready["info"] == "", ready
    pins = live.evaluate(f"""[...document.querySelectorAll('#gstage-{SESSION} .gc-pin')].map(p => p.textContent).sort()""")
    assert pins == ["1 water_in (inlet)", "2 air_out (outlet)"], pins
    # a line pointed at in the table lights its sticker - pointing is all the panel does
    lit = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      root.querySelector('.gc-table tr[data-id="2"]').click();
      return {{selected: window._vdbg['gstage:{SESSION}'].selected(), row: root.querySelector('.gc-table tr[data-id="2"]').classList.contains('sel')}};
    }})()""")
    assert lit == {"selected": 2, "row": True}, lit

    # the chat's grace (or the naming landing) lets it go: it sends what the check found, by itself
    live.evaluate(f"window.__stages['{SESSION}'].goOn()")
    live.wait_for(f"window.__confirmed['{SESSION}']", timeout=30, what="the facts to be sent on by themselves")
    body = live.evaluate(f"window.__confirmed['{SESSION}']")
    assert [o["id"] for o in body["openings"]] == [1, 2]
    assert [o["role"] for o in body["openings"]] == ["inlet", "outlet"]
    assert [o["name"] for o in body["openings"]] == ["water_in", "air_out"]
    assert body["openings"][0]["diameter_mm"] == 400.0 and body["openings"][0]["centroid_mm"] == [0.0, 250.0, 250.0]
    assert body["part"] == "test duct" and body["flow"] == "internal" and body["input_kind"] == "body-surface"
    assert body["unit"] == "mm" and body["scale_to_m"] is None      # the unit in effect, as the check assumed it
    assert "repair_goal" not in body and "close_leaks_mm" not in body, body   # the server takes its own defaults
    # sent, the stage settles: the part stays beside the conversation until the run starts
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")
    assert_clean(live, "the naming-mode geometry stage")


def test_when_the_naming_gives_up_the_measured_labels_go_on_by_themselves(live):
    sid = SESSION + "-gaveup"
    _open(live, sid, _check("scouted", naming_requested=True))
    live.evaluate(f"window.__stages['{sid}'].update({{status: 'failed', named: false, reason: 'the model timed out'}})")
    state = _look(live, sid)
    assert state["naming"] is False and not [c for c in state["controls"] if "proceed" in c or "rc-go" in c] and state["names"] == ["inlet", "outlet"], state
    assert "gave up" in state["info"] and "the model timed out" in state["info"], state
    # nothing waits on the user: the measured names are sent
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the measured names to be sent on")
    body = live.evaluate(f"window.__confirmed['{sid}']")
    assert [o["name"] for o in body["openings"]] == ["inlet", "outlet"], body
    live.evaluate(f"window.__stages['{sid}'].release()")
    assert_clean(live, "the geometry stage after the naming gave up")


def test_a_part_with_no_openings_says_so_and_points_at_the_chat(live):
    sid = SESSION + "-empty"
    check = _check("ready"); check["proposal"]["openings"] = []; check["proposal"]["faces"] = []
    _open(live, sid, check)
    state = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      return {{note: (root.querySelector('.gc-int .gc-note') || {{}}).textContent, add: !!root.querySelector('.gc-add'),
               rows: root.querySelectorAll('.gc-table tbody tr').length}};
    }})()""")
    # the way to add one stays on the panel (Areen, 17 Dec: the CFD set-up stays)
    assert state["add"] is True and state["rows"] == 0 and "Add one below" in state["note"], state
    live.evaluate(f"window.__stages['{sid}'].release()")
    assert_clean(live, "the geometry stage with no openings")


def test_a_file_with_no_unit_says_what_was_assumed_and_the_chat_settles_it(live):
    sid = SESSION + "-unit"
    check = _check("scouted"); check["unit_needed"] = True
    _open(live, sid, check)
    # THE UNIT: the file does not say it - the info line says millimetres are assumed and that the chat is where to
    # say another; the unit row carries one short tag; every size wears that unit
    waiting = _look(live, sid)
    assert "unit" in waiting["info"] and "chat" in waiting["info"] and not [c for c in waiting["controls"] if "proceed" in c or "rc-go" in c], waiting
    assert waiting["unit"] == "millimetres" and waiting["hint"] == "guessed: the file has no units" and waiting["symbols"] == ["mm"], waiting
    assert "1 × 0.5 × 0.5 m" in waiting["lead"], waiting
    # the chat settles it (centimetres): every size follows, and so does the length in words
    settled = dict(_check("scouted"), proposal=dict(_check("scouted")["proposal"], unit="cm", unit_basis="user_confirmed"))
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(settled)})")
    chosen = _look(live, sid)
    assert chosen["unit"] == "centimetres" and chosen["hint"] == "as you said" and chosen["symbols"] == ["cm"], chosen
    assert "unit" not in chosen["info"] and "1 × 0.5 × 0.5 m" not in chosen["lead"], chosen
    # THE NAMING NEVER ANSWERED: the line says so (the chat's live line offers it again), the measured names stand
    failed = dict(_check("scouted"), status="failed", reason="the naming step did not answer", retry="naming")
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(failed)})")
    gave_up = _look(live, sid)
    assert "did not answer" in gave_up["info"] and not [c for c in gave_up["controls"] if "proceed" in c or "rc-go" in c], gave_up
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the facts to be sent on")
    assert live.evaluate(f"window.__confirmed['{sid}'].unit") == "cm"
    live.evaluate(f"window.__stages['{sid}'].release()")
    assert_clean(live, "the geometry stage saying the unit and following the chat")


def test_a_unit_settled_in_the_chat_reaches_the_panel(live):
    sid = SESSION + "-follow"
    _open(live, sid, _check("scouted"))
    settled = dict(_check("scouted"), proposal=dict(_check("scouted")["proposal"], unit="in", unit_basis="user_confirmed"))
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(settled)})")
    followed = _look(live, sid)
    assert followed["unit"] == "inches" and followed["symbols"] == ["in"] and followed["hint"] == "as you said", followed
    # THE NAMING RE-READ THE FACTS in metres and served them a thousand times larger: the stage
    # keeps the scout's own numbers (its scene was drawn from them), the unit row says metres,
    # and every size reads right - "400 m across", not 0.4 - with the model's names taken
    ready = _check("ready")
    ready["proposal"].update(unit="m", unit_basis="user_confirmed", scale_to_m=1.0, size_mm=[1000000.0, 500000.0, 500000.0],
                             openings=[dict(o, diameter_mm=400000.0, centroid_mm=[c * 1000 for c in o["centroid_mm"]]) for o in ready["proposal"]["openings"]])
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(ready)})")
    reread = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      return {{unit: root.querySelector('.gc-unit-v').textContent,
               sizes: [...root.querySelectorAll('.gc-table tbody tr .gc-dim:not(.gc-pos)')].map(e => e.textContent.trim()),
               names: [...root.querySelectorAll('.gc-name')].map(e => e.value), lead: root.querySelector('.gc-lead').textContent}};
    }})()""")
    assert reread["unit"] == "metres", reread
    assert reread["sizes"] == ["400 m across", "400 m across"] and "1 × 0.5 × 0.5 km" in reread["lead"], reread
    assert reread["names"] == ["water_in", "air_out"], reread
    live.evaluate(f"window.__stages['{sid}'].release()")
    assert_clean(live, "the geometry stage following the chat's unit")


def test_a_naming_that_never_comes_goes_on_with_the_measured_names(live):
    sid = SESSION + "-stall"
    _open(live, sid, _check("scouted", naming_requested=True), extra=", stallMs: 400")
    live.wait_for(f"window.__stages['{sid}'].isNaming() === false", timeout=30, what="the stall to be said")
    opened = _look(live, sid)
    assert "longer than usual" in opened["info"] and not [c for c in opened["controls"] if "proceed" in c or "rc-go" in c], opened
    # past the stall nothing waits: the measured names are sent
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the measured names to be sent on")
    assert [o["name"] for o in live.evaluate(f"window.__confirmed['{sid}'].openings")] == ["inlet", "outlet"]
    # the model's names, landing late, still reach the panel
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(_check('ready'))})")
    late = _look(live, sid)
    assert late["names"] == ["water_in", "air_out"], late
    live.evaluate(f"window.__stages['{sid}'].release()")
    assert_clean(live, "the geometry stage after a stalled naming")
