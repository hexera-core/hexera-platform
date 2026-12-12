# Responsibility: Verify the stage opens the moment the part is measured - the measuring step's
# labels editable under a banner that says what is happening, so the user can proceed without
# the naming - fills in the model's labels when they arrive, waits on the chat for the file's
# unit alone, offers to run a naming that gave up again, lets the user add a sticker (snapped to
# a measured face, or free with a size to type) and remove one, and sends exactly those openings
# when proceeding. Also that the prepared skin draws - smooth normals, sharp edges - with none of
# the view cube, snap buttons or hint bar that were removed.
# Boundaries: the skin is the one the worker stores, built through the same code; only the
# network is stood in for. Pixel picking is not driven here (the hook adds at a point instead).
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
    return {"status": status, "named": named, "skin": True, "pictures": [], "naming_requested": naming_requested, "proposal": {
        "part": "test duct" if named else "", "input_kind": "body-surface", "flow": "internal",
        "size_mm": [1000.0, 500.0, 500.0], "seed_point_mm": [500.0, 250.0, 250.0], "notes": [],
        "openings": _openings(named), "faces": _faces()}}


def test_the_stage_opens_greyed_out_while_naming_then_takes_the_models_labels_and_the_users_stickers(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SCOUTED = __SCOUTED__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed = null; window.__fellBack = false;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', SCOUTED,
        async (body) => { window.__confirmed = body; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SCOUTED__", json.dumps(_check("scouted")))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}']", timeout=90,
                  what="the geometry stage to initialise")

    # SCOUTED: the part is there to turn, the code's labels are shown and editable - the user can
    # fix them and proceed without waiting for the model - and the banner says the stage is
    # waiting on the chat, not on the model
    naming = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      return {{fellBack: window.__fellBack, naming: window.__stage.isNaming(), pins: h.pins(),
               edges: h.edges(), smooth: h.smooth(),
               bare: !root.querySelector('.v-hint') && !root.querySelector('.gc-views'),
               banner: root.querySelector('.gc-banner').textContent.trim(), bannerHidden: root.querySelector('.gc-banner').hidden,
               greyed: root.querySelector('.gc-form').classList.contains('gc-naming'),
               allOn: [...root.querySelectorAll('.gc-form input, .gc-form select, .gc-form button')].every(e => !e.disabled),
               names: [...root.querySelectorAll('.gc-name')].map(i => i.value),
               axes: {{el: !!root.querySelector('.gc-axes'), lines: root.querySelectorAll('.gc-axes line').length,
                      labels: [...root.querySelectorAll('.gc-axes text')].map(t => t.textContent), now: h.axes()}}}};
    }})()""")
    assert naming["fellBack"] is False and naming["naming"] is False and naming["pins"] == 2, naming
    assert naming["edges"] == 12 and naming["smooth"] is True and naming["bare"] is True, naming
    # before the naming is asked, the banner says the names are the measuring step's (the chat is closed
    # while the stage is up, so it never sends the user there)
    assert naming["bannerHidden"] is False and "fix them here and proceed" in naming["banner"], naming
    assert naming["greyed"] is False and naming["allOn"] is True and naming["names"] == ["inlet", "outlet"], naming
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
    # selector, the choice is remembered for this check, and +Z puts it back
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

    # the user answered: the check says the naming was asked for, and the banner says so; the
    # form stays open, so the user can still fix the names and proceed without waiting
    asked = live.evaluate(f"""(() => {{
      window.__stage.update(__ASKED__);
      const root = document.getElementById('gstage-{SESSION}');
      return {{naming: window.__stage.isNaming(), banner: root.querySelector('.gc-banner').textContent.trim(),
               greyed: root.querySelector('.gc-form').classList.contains('gc-naming'),
               allOn: [...root.querySelectorAll('.gc-form input, .gc-form select, .gc-form button')].every(e => !e.disabled)}};
    }})()""".replace("__ASKED__", json.dumps(_check("scouted", naming_requested=True))))
    assert asked["naming"] is True and "Naming the openings" in asked["banner"] and asked["greyed"] is True, asked
    assert asked["allOn"] is True, asked

    # READY: the model's labels replace the code's, the form opens, the banner goes; the stickers
    # keep the code's positions
    ready = live.evaluate(f"""(() => {{
      window.__stage.update(__READY__);
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      return {{naming: window.__stage.isNaming(), pins: h.pins(), bannerHidden: root.querySelector('.gc-banner').hidden,
               greyed: root.querySelector('.gc-form').classList.contains('gc-naming'),
               allOn: [...root.querySelectorAll('.gc-form input, .gc-form select, .gc-form button')].every(e => !e.disabled),
               names: [...root.querySelectorAll('.gc-name')].map(i => i.value),
               lead: root.querySelector('.gc-lead b').textContent}};
    }})()""".replace("__READY__", json.dumps(_check("ready"))))
    assert ready["naming"] is False and ready["pins"] == 2 and ready["bannerHidden"] is True, ready
    assert ready["greyed"] is False and ready["allOn"] is True, ready
    assert ready["names"] == ["water_in", "air_out"] and ready["lead"] == "test duct", ready

    # ADD: a click near the centre of the two concentric top faces snaps to the inner one; a
    # click 100 mm out, past the inner face, snaps to the outer one; a point off any measured
    # face lands where it is, with a box for the size. REMOVE on an opening the check found: it
    # becomes "not an opening" - its line and its sticker go out of sight at once (Areen, 11 Dec:
    # a hole that is not an opening is not marked), its row stays for the confirmation.
    edited = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'], root = document.getElementById('gstage-{SESSION}');
      const snapped = h.add([0.51, 0.26, 0.5], [0, 0, 1]);
      const outer = h.add([0.6, 0.25, 0.5], [0, 0, 1]);
      const free = h.add([0.2, 0.0, 0.1], [0, -1, 0]);
      const freeRow = root.querySelector('tr[data-id="' + free.id + '"]');
      freeRow.querySelector('.gc-name').value = 'drain';
      root.querySelector('tr[data-id="2"] .gc-x').click();
      return {{snapped: {{id: snapped.id, on: !!snapped.snapped, d: snapped.diameter_mm, at: snapped.centroid_mm}},
               outer: {{id: outer.id, on: !!outer.snapped, d: outer.diameter_mm}},
               free: {{id: free.id, on: !!free.snapped, shape: free.shape, box: !!freeRow.querySelector('.gc-dia')}},
               ids: h.openings(), selected: h.selected(),
               rows: [...root.querySelectorAll('.gc-table tbody tr:not([hidden])')].map(tr => tr.dataset.id),
               role2: root.querySelector('tr[data-id="2"] .gc-role').value,
               count: root.querySelector('.gc-open-n').textContent,
               note: root.querySelector('.gc-closed-note').textContent}};
    }})()""")
    pin_els = live.evaluate(f"""[...document.querySelectorAll('#gstage-{SESSION} .gc-pin')]
      .map(p => p.textContent).filter(t => !t.startsWith('2 '))""")
    # sticker 2 is out of sight even when chosen (a chosen mark is never merged into a cluster, so only the rule
    # hides it); then the choice goes back to opening 5
    gone = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}'];
      h.select(2); h.marks();
      const pin = [...document.querySelectorAll('#gstage-{SESSION} .gc-pin')].find(p => p.textContent.startsWith('2 '));
      const out = pin.style.display; h.select(5); return out;
    }})()""")
    assert gone == "none", gone
    assert edited["snapped"] == {"id": 3, "on": True, "d": 100.0, "at": [500.0, 250.0, 500.0]}, edited
    assert edited["outer"] == {"id": 4, "on": True, "d": 300.0}, edited
    assert edited["free"] == {"id": 5, "on": False, "shape": "unknown", "box": True}, edited
    assert edited["ids"] == [1, 2, 3, 4, 5] and edited["rows"] == ["1", "3", "4", "5"], edited
    assert edited["role2"] == "not_an_opening" and edited["count"] == "4", edited
    assert edited["note"] == "1 other hole is treated as closed. Add an opening to change one.", edited
    assert edited["selected"] == 5, edited
    # the stickers say each opening's number and the name the row holds now (the model's, once it landed - the
    # old expectation of bare numbers predates CHECK-2's named stickers), and none for the removed one
    assert sorted(pin_els) == ["1 water_in (inlet)", "3 opening_3 (outlet)", "4 opening_4 (outlet)",
                               "5 drain (outlet)"], pin_els

    # PROCEED refuses while the free opening has no size, and says which one
    refused = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      root.querySelector('.gc-proceed').click();
      return {{confirmed: window.__confirmed, hint: root.querySelector('.gc-hint').textContent,
               focused: document.activeElement && document.activeElement.classList.contains('gc-dia'),
               enabled: !root.querySelector('.gc-proceed').disabled}};
    }})()""")
    assert refused["confirmed"] is None and "Opening 5" in refused["hint"] and "size" in refused["hint"], refused
    assert refused["focused"] is True and refused["enabled"] is True, refused

    # with the size typed, PROCEED sends what is on the table: the model's name for 1, the
    # snapped faces' sizes for 3 and 4, the typed size for 5, and 2 as not an opening (no patch, the server's rule)
    live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}');
      root.querySelector('tr[data-id="5"] .gc-dia').value = '55';
      root.querySelector('.gc-proceed').click();
    }})()""")
    live.wait_for("window.__confirmed !== null", timeout=30, what="the confirmation to be sent")
    body = live.evaluate("window.__confirmed")
    assert [o["id"] for o in body["openings"]] == [1, 2, 3, 4, 5]
    assert [o["role"] for o in body["openings"]] == ["inlet", "not_an_opening", "outlet", "outlet", "outlet"]
    assert [o["name"] for o in body["openings"]] == ["water_in", "air_out", "opening_3", "opening_4", "drain"]
    assert body["openings"][2]["diameter_mm"] == 100.0 and body["openings"][2]["centroid_mm"] == [500.0, 250.0, 500.0]
    assert body["openings"][3]["diameter_mm"] == 300.0
    assert body["openings"][4]["diameter_mm"] == 55 and body["openings"][4]["centroid_mm"] == [200.0, 0.0, 100.0]
    assert body["part"] == "test duct" and body["flow"] == "internal"
    assert body["unit"] == "mm" and body["scale_to_m"] is None      # the unit box, untouched, says what was assumed
    # answered, the stage settles: the form goes, the part stays beside the conversation until the run starts
    live.wait_for(f"document.getElementById('gstage-{SESSION}').classList.contains('iv-plain')", timeout=10,
                  what="the stage to settle")
    assert_clean(live, "the naming-mode geometry stage")


def test_when_the_naming_gives_up_the_codes_labels_open_for_editing(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SCOUTED = __SCOUTED__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-gaveup/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage2 = await openGeometryStage('__S__-gaveup', SCOUTED, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => {}});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SCOUTED__", json.dumps(_check("scouted")))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}-gaveup']", timeout=90,
                  what="the geometry stage to initialise")
    state = live.evaluate(f"""(() => {{
      window.__stage2.update({{status: 'failed', named: false, reason: 'the model timed out'}});
      const root = document.getElementById('gstage-{SESSION}-gaveup');
      return {{naming: window.__stage2.isNaming(), banner: root.querySelector('.gc-banner').textContent.trim(),
               warn: root.querySelector('.gc-banner').classList.contains('warn'),
               allOn: [...root.querySelectorAll('.gc-form input, .gc-form select, .gc-form button')].every(e => !e.disabled),
               names: [...root.querySelectorAll('.gc-name')].map(i => i.value)}};
    }})()""")
    assert state["naming"] is False and state["allOn"] is True and state["names"] == ["inlet", "outlet"], state
    assert state["warn"] is True and "gave up" in state["banner"], state
    live.evaluate("window.__stage2.release()")
    assert_clean(live, "the geometry stage after the naming gave up")


def test_the_first_opening_added_to_a_part_that_had_none_keeps_the_add_button(live):
    check = _check("ready"); check["proposal"]["openings"] = []; check["proposal"]["faces"] = []
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-empty/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__confirmed3 = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage3 = await openGeometryStage('__S__-empty', CHECK, async (b) => { window.__confirmed3 = b; return {message: 'ok'}; },
        {anchorEl: document.getElementById('stage'), fallback: () => {}});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(check)).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}-empty']", timeout=90,
                  what="the geometry stage to initialise")
    state = live.evaluate(f"""(() => {{
      const h = window._vdbg['gstage:{SESSION}-empty'], root = document.getElementById('gstage-{SESSION}-empty');
      const before = {{note: !!root.querySelector('.gc-int .gc-note'), add: !!root.querySelector('.gc-add'), rows: root.querySelectorAll('.gc-table tbody tr').length}};
      h.add([0.0, 0.25, 0.25], [-1, 0, 0]);
      const mid = {{note: !!root.querySelector('.gc-int .gc-note'), add: !!root.querySelector('.gc-add'), rows: root.querySelectorAll('.gc-table tbody tr').length}};
      root.querySelector('.gc-add').click();                                  // the button still arms
      const armed = root.querySelector('.gc-add').classList.contains('armed');
      h.add([1.0, 0.25, 0.25], [1, 0, 0]);
      return {{before, mid, armed, after: {{add: !!root.querySelector('.gc-add'), rows: root.querySelectorAll('.gc-table tbody tr').length, pins: h.pins()}}}};
    }})()""")
    assert state["before"] == {"note": True, "add": True, "rows": 0}, state
    assert state["mid"] == {"note": False, "add": True, "rows": 1}, state
    assert state["armed"] is True and state["after"] == {"add": True, "rows": 2, "pins": 2}, state
    live.evaluate("window.__stage3.release()")
    assert_clean(live, "the geometry stage after adding to an empty table")


def test_a_file_with_no_unit_waits_on_the_chat_for_that_alone_and_a_failed_naming_offers_a_retry(live):
    check = _check("scouted"); check["unit_needed"] = True
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, CHECK = __CHECK__, ASKED = __ASKED__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-unit/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      window.__retried = null;
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage5 = await openGeometryStage('__S__-unit', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => {},
         retry: async (step) => { window.__retried = step; return ASKED; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__CHECK__", json.dumps(check))
       .replace("__ASKED__", json.dumps(_check("scouted", naming_requested=True))).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}-unit']", timeout=90,
                  what="the geometry stage to initialise")
    # THE UNIT: the file does not say it, so the banner asks for it beside the sizes and the unit
    # box (millimetres until then) says how long the part then is; every size wears that unit;
    # Proceed is live, the names can be fixed meanwhile
    waiting = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}-unit');
      return {{proceedOn: !root.querySelector('.gc-proceed').disabled, banner: root.querySelector('.gc-banner').textContent.trim(),
               nameOn: !root.querySelector('.gc-name').disabled, unit: root.querySelector('.gc-unit').value,
               hint: root.querySelector('.gc-unit-hint').textContent, symbols: [...new Set([...root.querySelectorAll('.gc-u')].map(e => e.textContent))],
               lead: root.querySelector('.gc-lead').textContent}};
    }})()""")
    assert waiting["proceedOn"] is True and "unit" in waiting["banner"] and waiting["nameOn"] is True, waiting
    # the unit box carries one short tag; the header says the size in one sensible unit (1000 mm = 1 m)
    assert waiting["unit"] == "mm" and waiting["hint"] == "check" and waiting["symbols"] == ["mm"], waiting
    assert "1 × 0.5 × 0.5 m" in waiting["lead"], waiting
    # the user says the file is in metres: every size follows, and so does the length in words
    chosen = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}-unit'), sel = root.querySelector('.gc-unit');
      sel.value = 'm'; sel.dispatchEvent(new Event('change'));
      return {{hint: root.querySelector('.gc-unit-hint').textContent, symbols: [...new Set([...root.querySelectorAll('.gc-u')].map(e => e.textContent))],
               size: root.querySelector('.gc-table tbody tr .gc-dim').textContent, lead: root.querySelector('.gc-lead').textContent}};
    }})()""")
    assert chosen["hint"] == "" and chosen["symbols"] == ["m"], chosen          # the user's own pick needs no tag
    assert chosen["size"] == "400 m across" and "1 × 0.5 × 0.5 km" in chosen["lead"], chosen
    # the chat settled it meanwhile (centimetres): a box the user has set keeps the user's word
    opened = live.evaluate(f"""(() => {{
      window.__stage5.update(__SCOUTED__);
      const root = document.getElementById('gstage-{SESSION}-unit');
      return {{proceedOn: !root.querySelector('.gc-proceed').disabled, banner: root.querySelector('.gc-banner').textContent.trim(),
               unit: root.querySelector('.gc-unit').value}};
    }})()""".replace("__SCOUTED__", json.dumps(dict(_check("scouted"), proposal=dict(_check("scouted")["proposal"], unit="cm", unit_basis="user_confirmed")))))
    assert opened["proceedOn"] is True and "unit" not in opened["banner"] and opened["unit"] == "m", opened
    # THE NAMING NEVER ANSWERED: the banner says so and offers to run it again; the retry brings
    # the naming banner back, with the form still open
    failed = dict(_check("scouted"), status="failed", reason="the naming step did not answer", retry="naming")
    gave_up = live.evaluate(f"""(() => {{
      window.__stage5.update(__FAILED__);
      const root = document.getElementById('gstage-{SESSION}-unit');
      const btn = root.querySelector('.gc-banner .gc-retry');
      const seen = {{warn: root.querySelector('.gc-banner').classList.contains('warn'), banner: root.querySelector('.gc-banner').textContent.trim(),
                    retry: !!btn, proceedOn: !root.querySelector('.gc-proceed').disabled}};
      if (btn) btn.click();
      return seen;
    }})()""".replace("__FAILED__", json.dumps(failed)))
    assert gave_up["warn"] is True and "did not answer" in gave_up["banner"] and gave_up["retry"] is True, gave_up
    assert gave_up["proceedOn"] is True, gave_up
    live.wait_for("window.__retried === 'naming' && window.__stage5.isNaming() === true", timeout=30,
                  what="the retry to bring the naming back")
    live.evaluate("window.__stage5.release()")
    assert_clean(live, "the geometry stage waiting on the unit and retrying the naming")


def test_a_unit_settled_in_the_chat_reaches_an_untouched_unit_box(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SCOUTED = __SCOUTED__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-follow/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage6 = await openGeometryStage('__S__-follow', SCOUTED, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => {}});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SCOUTED__", json.dumps(_check("scouted")))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}-follow']", timeout=90,
                  what="the geometry stage to initialise")
    settled = dict(_check("scouted"), proposal=dict(_check("scouted")["proposal"], unit="in", unit_basis="user_confirmed"))
    followed = live.evaluate(f"""(() => {{
      window.__stage6.update(__SETTLED__);
      const root = document.getElementById('gstage-{SESSION}-follow');
      return {{unit: root.querySelector('.gc-unit').value, hint: root.querySelector('.gc-unit-hint').textContent,
               symbols: [...new Set([...root.querySelectorAll('.gc-u')].map(e => e.textContent))]}};
    }})()""".replace("__SETTLED__", json.dumps(settled)))
    assert followed["unit"] == "in" and followed["symbols"] == ["in"] and followed["hint"] == "", followed
    # THE NAMING RE-READ THE FACTS in metres and served them a thousand times larger: the stage
    # keeps the scout's own numbers (its scene was drawn from them), the unit box says metres,
    # and every size reads right - "400 m across", not 0.4 - with the model's names taken
    ready = _check("ready")
    ready["proposal"].update(unit="m", unit_basis="user_confirmed", scale_to_m=1.0, size_mm=[1000000.0, 500000.0, 500000.0],
                             openings=[dict(o, diameter_mm=400000.0, centroid_mm=[c * 1000 for c in o["centroid_mm"]]) for o in ready["proposal"]["openings"]])
    reread = live.evaluate(f"""(() => {{
      window.__stage6.update(__READY__);
      const root = document.getElementById('gstage-{SESSION}-follow');
      return {{unit: root.querySelector('.gc-unit').value, hint: root.querySelector('.gc-unit-hint').textContent,
               sizes: [...root.querySelectorAll('.gc-table tbody tr .gc-dim:not(.gc-pos)')].map(e => e.textContent.trim()),
               names: [...root.querySelectorAll('.gc-name')].map(i => i.value), lead: root.querySelector('.gc-lead').textContent}};
    }})()""".replace("__READY__", json.dumps(ready)))
    assert reread["unit"] == "m", reread
    assert reread["sizes"] == ["400 m across", "400 m across"] and "1 × 0.5 × 0.5 km" in reread["lead"], reread
    assert reread["names"] == ["water_in", "air_out"], reread
    live.evaluate("window.__stage6.release()")
    assert_clean(live, "the geometry stage following the chat's unit")


def test_a_naming_that_never_comes_opens_the_form_and_a_late_answer_keeps_the_users_edits(live):
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, ASKED = __ASKED__;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => String(u).includes('/geometry/__S__-stall/check/skin')
        ? Promise.resolve(new Response(JSON.stringify(SKIN), {status: 200, headers: {'Content-Type': 'application/json'}}))
        : real(u, o);
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage4 = await openGeometryStage('__S__-stall', ASKED, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => {}, stallMs: 400});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__ASKED__", json.dumps(_check("scouted", naming_requested=True)))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}-stall']", timeout=90,
                  what="the geometry stage to initialise")
    live.wait_for("window.__stage4.isNaming() === false", timeout=30, what="the stall to open the form")
    opened = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{SESSION}-stall');
      root.querySelector('tr[data-id="1"] .gc-name').value = 'my_inlet';          // the user fixes one name
      return {{banner: root.querySelector('.gc-banner').textContent.trim(), warn: root.querySelector('.gc-banner').classList.contains('warn'),
               allOn: [...root.querySelectorAll('.gc-form input, .gc-form select, .gc-form button')].every(e => !e.disabled)}};
    }})()""")
    assert opened["warn"] is True and "longer than usual" in opened["banner"] and opened["allOn"] is True, opened
    late = live.evaluate(f"""(() => {{
      window.__stage4.update(__READY__);
      const root = document.getElementById('gstage-{SESSION}-stall');
      return {{names: [...root.querySelectorAll('.gc-name')].map(i => i.value), bannerHidden: root.querySelector('.gc-banner').hidden}};
    }})()""".replace("__READY__", json.dumps(_check("ready"))))
    assert late["names"] == ["my_inlet", "air_out"] and late["bannerHidden"] is True, late
    live.evaluate("window.__stage4.release()")
    assert_clean(live, "the geometry stage after a stalled naming")
