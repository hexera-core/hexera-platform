# Responsibility: Verify VIEW-2 in a real browser - on the FEA stage, once the plan is ready, a "Sizes" switch on
# the view bar paints each face by its planned size (the part's own skin hidden while it shows), the legend gives the
# range in mm, and the pointer over a face shows one line: the size and why. Off, the part is as before; Health and
# Sizes are never on together; a part with no plan face by face has no switch.
# Boundaries: the payload is the server's own (application/plan_sizes on a made-up plan and face map); only the network
# is stood in for.
from __future__ import annotations

import json

import numpy as np
import pytest
from conftest import assert_clean
from test_geometry_stage_health import _clean, _shot, _skin

pytestmark = pytest.mark.ui

SESSION = "stage-sizes"
TOP = "Face_1"


def _face_map():
    """The skin's 0.2 x 0.1 x 0.1 m box as six faces, two triangles each; the top (z = 0.1) is Face_1."""
    from meshpipeline.cad.face_map import FaceMap
    x, y, z = 0.2, 0.1, 0.1
    quads = [[(0, 0, z), (x, 0, z), (x, y, z), (0, y, z)], [(0, 0, 0), (0, y, 0), (x, y, 0), (x, 0, 0)],
             [(0, 0, 0), (x, 0, 0), (x, 0, z), (0, 0, z)], [(0, y, 0), (0, y, z), (x, y, z), (x, y, 0)],
             [(0, 0, 0), (0, 0, z), (0, y, z), (0, y, 0)], [(x, 0, 0), (x, y, 0), (x, y, z), (x, 0, z)]]
    xyz, tris, label = [], [], []
    for k, q in enumerate(quads):
        o = len(xyz)
        xyz += q
        tris += [(o, o + 1, o + 2), (o, o + 2, o + 3)]
        label += [k, k]
    names = [f"Face_{k + 1}" for k in range(6)]
    cen = np.asarray([np.mean(q, axis=0) for q in quads])
    return FaceMap(xyz=np.asarray(xyz, np.float32), tris=np.asarray(tris, np.int32), label=np.asarray(label, np.int32),
                   names=names, kind=["plane"] * 6, radius_mm=np.full(6, np.nan), area_m2=np.ones(6), centroid_m=cen,
                   normal=np.zeros((6, 3)), extent_mm=np.ones((6, 2)), flat=np.ones(6, bool), scale_to_m=1.0, basis="cad")


def _plan() -> dict:
    return {"base_size_m": 0.004, "zones": [
        {"id": "Z1", "kind": "hole", "faces": [TOP], "size_m": 0.00118, "radius_m": 0.00225},
        {"id": "Z2", "kind": "wall", "faces": ["Face_3"], "size_m": 0.0015, "thickness_m": 0.003}]}


def _sizes() -> dict:
    from meshpipeline.application import plan_sizes as PS
    return PS.build(_plan(), _face_map())


def _check(plan_state: str = "sized") -> dict:
    return {"status": "ready", "named": True, "skin": True, "route": "fea", "pictures": [], "proposal": {
        "part": "block", "input_kind": "solid-body", "size_mm": [200.0, 100.0, 100.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 1, "clean": True,
                "clean_summary": "watertight", "single_part_only": "", "can_proceed": True,
                "measure": {"measured": True, "basis": "cad", "thickness_min_mm": 100.0, "thickness_face": "Face_1",
                            "hot_spots": [], "counts": {}, "more": 0, "summary": "no hot spots", "notes": []},
                "plan": ({"state": "sizing", "words": "Sizing the mesh..."} if plan_state == "sizing" else
                         {"state": "sized", "choice": False, "recommended": "full", "why": "", "question": "Which mesh?",
                          "options": [{"value": "full", "elements": 41000, "recommended": True}],
                          "words": "About 41,000 elements, about 2 minutes."})}}


def _open(live, sizes: dict | None, check: dict, pending: tuple = ()) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, SIZES = __SIZES__, HEALTH = __HEALTH__, CHECK = __CHECK__, PENDING = __PENDING__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const none = () => Promise.resolve(new Response(JSON.stringify({detail: 'none'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
      window.__sizeAsks = 0;
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) return json(HEALTH);
        if (s.includes('/geometry/__S__/check/plan-sizes')) {
          window.__sizeAsks++;
          if (PENDING.includes(window.__sizeAsks)) return json({pending: true});
          return SIZES ? json(SIZES) : none();
        }
        return real(u, o);
      };
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__SIZES__", json.dumps(sizes))
       .replace("__HEALTH__", json.dumps(_clean())).replace("__CHECK__", json.dumps(check))
       .replace("__PENDING__", json.dumps(list(pending)))
       .replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window._vdbg['gstage:{SESSION}'].health()",
                  timeout=90, what="the FEA stage")


def _h(live, call: str):
    return live.evaluate(f"window._vdbg['gstage:{SESSION}'].{call}")


def test_sizes_paints_the_plan_and_says_each_faces_size_and_why(live):
    _open(live, _sizes(), _check())
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes()", timeout=20, what="the Sizes view")
    s = _h(live, "sizes()")
    assert s["button"] is True and s["on"] is False and s["pressed"] is False and s["skinShown"] is True, s
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"sizes\"]').click()")
    live.wait_for(f"window.__sizeAsks >= 2 && window._vdbg['gstage:{SESSION}'].sizes().on", timeout=20,
                  what="the Sizes view to be asked again and shown")
    on = _h(live, "sizes()")
    assert on["on"] is True and on["pressed"] is True and on["skinShown"] is False, on
    assert "Planned size" in on["legend"] and "1.18 mm – 4 mm" in on["legend"], on
    # no marks: at the faces' middles they read as specks (dev 14 Dec) - the colours and the hover line say it
    assert "Thinnest walls and smallest holes" not in on["legend"] and on["marks"] == 0, on
    # the finest face is the ramp's dark end, the base size its light end
    fine, base = _h(live, f"sizesColour('{TOP}')"), _h(live, "sizesColour('Face_6')")
    assert sum(fine) < sum(base), (fine, base)

    # the pointer over the top face: one line, the size and why
    x, y = _h(live, "screenOf([0.06, 0.03, 0.1])")
    assert _h(live, f"sizesLineAt({x}, {y})") == "1.18 mm - set by the 4.5 mm hole"
    live.evaluate(f"""(() => {{ const host = document.querySelector('#gstage-{SESSION} .gs-sizes').parentElement;
      host.dispatchEvent(new PointerEvent('pointermove', {{clientX: {x}, clientY: {y}, bubbles: true}})); }})()""")
    live.wait_for(f"!document.querySelector('#gstage-{SESSION} .gs-tip').hidden", timeout=5, what="the hover line")
    tip = live.evaluate(f"document.querySelector('#gstage-{SESSION} .gs-tip').textContent")
    assert tip == "1.18 mm - set by the 4.5 mm hole", tip
    _shot(live, "feature2_sizes_on.png")

    # Health on turns Sizes off: never both
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"health\"]').click()")
    both = {"sizes": _h(live, "sizes()"), "health": _h(live, "health()")}
    assert both["health"]["on"] is True and both["sizes"]["on"] is False and both["sizes"]["skinShown"] is True, both
    assert both["sizes"]["legend"] == "" and live.evaluate(
        f"document.querySelector('#gstage-{SESSION} .gs-tip').hidden") is True
    assert_clean(live, "the Sizes view")


def test_no_switch_while_sizing_or_with_no_plan_face_by_face(live):
    _open(live, None, _check())
    live.wait_for("window.__sizeAsks >= 1", timeout=20, what="the sizes to be asked for")
    assert _h(live, "sizes()") is None
    assert live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"sizes\"]')") is None
    assert_clean(live, "a stage with no planned sizes")


def test_a_plan_still_sizing_is_not_asked_for(live):
    _open(live, _sizes(), _check("sizing"))
    assert live.evaluate("window.__sizeAsks") == 0
    assert _h(live, "sizes()") is None


def test_sizes_wait_for_the_plan_with_the_notes_and_never_paint_the_earlier_one(live):
    # the plan was shown once; then the user typed a size: the second and third asks find it still being worked out
    _open(live, _sizes(), _check(), pending=(2, 3))
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes()", timeout=20, what="the Sizes view")
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"sizes\"]').click()")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().waiting", timeout=10, what="the waiting line")
    waiting = _h(live, "sizes()")
    assert waiting["waiting"] == "Working out the sizes with your notes…", waiting
    # nothing from before the notes is painted while it waits: the part as it was, the switch still pressed
    assert waiting["on"] is False and waiting["skinShown"] is True and waiting["pressed"] is True, waiting
    assert waiting["legend"] == "", waiting
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().on", timeout=20, what="the plan with the notes, painted")
    shown = _h(live, "sizes()")
    assert shown["waiting"] == "" and shown["pressed"] is True and "Planned size" in shown["legend"], shown
    assert live.evaluate("window.__sizeAsks") >= 4
    assert_clean(live, "the Sizes view waiting for the notes")


def test_the_switch_lets_go_when_turned_off_while_waiting(live):
    _open(live, _sizes(), _check(), pending=tuple(range(2, 60)))
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes()", timeout=20, what="the Sizes view")
    sw = f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"sizes\"]')"
    live.evaluate(f"{sw}.click()")
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes().waiting", timeout=10, what="the waiting line")
    live.evaluate(f"{sw}.click()")
    off = _h(live, "sizes()")
    assert off["waiting"] == "" and off["on"] is False and off["pressed"] is False and off["skinShown"] is True, off


def test_a_stage_opened_while_the_notes_are_costed_gets_its_switch_when_the_plan_lands(live):
    # notes typed with the upload: the first asks find the plan with them still being worked out
    _open(live, _sizes(), _check(), pending=(1, 2))
    assert _h(live, "sizes()") is None                      # no switch yet, and nothing painted
    live.wait_for(f"window._vdbg['gstage:{SESSION}'].sizes()", timeout=20, what="the Sizes switch, by itself")
    s = _h(live, "sizes()")
    assert s["button"] is True and s["on"] is False and s["pressed"] is False and s["waiting"] == "", s
    assert live.evaluate("window.__sizeAsks") >= 3
    assert_clean(live, "a stage opened while the notes were costed")
