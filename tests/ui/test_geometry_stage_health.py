# Responsibility: Verify VIEW-health1 in a real browser - a part whose check found open edges, edges where more than two
# faces meet, loose faces and another flagged place opens with "Health" pressed: each class drawn as its own actor, a
# legend in plain words with the counts, a row that frames its items; off, every Health actor and the legend go. A
# clean part's legend is one line and its switch starts off.
# Boundaries: the payload is the worker's own (cad/edge_health on shapes made here); only the network is stood in for.
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

SESSION = "stage-health"


def _payload() -> dict:
    """Two 0.1 m boxes joined on one face (4 branching edges) and a loose sheet above them (4 open edges, 1 loose face),
    as the worker reads them, with one place the clean check flagged."""
    pytest.importorskip("OCP")
    from OCP.BOPAlgo import BOPAlgo_Builder
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopoDS import TopoDS_Compound

    from meshpipeline.cad import edge_health as EH

    gf = BOPAlgo_Builder()
    gf.AddArgument(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 0.1, 0.1, 0.1).Shape())
    gf.AddArgument(BRepPrimAPI_MakeBox(gp_Pnt(0.1, 0, 0), 0.1, 0.1, 0.1).Shape())
    gf.Perform()
    c, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(c)
    b.Add(c, gf.Shape())
    b.Add(c, BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0, 0, 0.16), gp_Dir(0, 0, 1)), 0.02, 0.18, 0.01, 0.09).Face())
    BRepMesh_IncrementalMesh(c, 0.005, False, 0.5, True)
    payload = EH.read_cad_health(c, place_scale=0.001)
    return EH.with_check_places(payload, {"reasons": [
        {"code": "self_intersection", "places": [{"at": [50.0, 50.0, 100.0]}]}]})


def _clean() -> dict:
    return {"version": 1, "units": "m", "basis": "cad", "spots": [],
            "counts": {"open": 0, "shared": 12, "branching": 0, "loose_faces": 0, "faces": 6, "solids": 1}}


def _skin() -> dict:
    from meshpipeline.cad.stl_io import _box_triangles
    from meshpipeline.render.viewer_pack import stl_response
    resp = stl_response({"skin": _box_triangles((0.0, 0.0, 0.0), (0.2, 0.1, 0.1))}, {}, "m")
    resp.update(is_mesh=False, cell_count=0)
    return resp


def _check() -> dict:
    return {"status": "ready", "named": True, "skin": True, "route": "fea", "pictures": [], "proposal": {
        "part": "block", "input_kind": "solid-body", "size_mm": [200.0, 100.0, 160.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 2, "clean": False,
                "clean_summary": "not watertight", "single_part_only": "", "can_proceed": True,
                "measure": {"measured": True, "basis": "cad", "thickness_min_mm": 100.0, "thickness_face": "Face_1",
                            "hot_spots": [], "counts": {}, "more": 0, "summary": "no hot spots", "notes": []}}}


def _open(live, health: dict) -> None:
    live.evaluate("""(async () => {
      const SKIN = __SKIN__, HEALTH = __HEALTH__, CHECK = __CHECK__;
      const json = (b) => Promise.resolve(new Response(JSON.stringify(b), {status: 200, headers: {'Content-Type': 'application/json'}}));
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => {
        const s = String(u);
        if (s.includes('/geometry/__S__/check/skin')) return json(SKIN);
        if (s.includes('/geometry/__S__/check/edge-health')) return json(HEALTH);
        return real(u, o);
      };
      const { openGeometryStage } = await import('/static/js/viewer/geometry_stage.js');
      window.__stage = await openGeometryStage('__S__', CHECK, async () => ({message: 'ok'}),
        {anchorEl: document.getElementById('stage'), fallback: () => { window.__fellBack = true; }});
    })()""".replace("__SKIN__", json.dumps(_skin())).replace("__HEALTH__", json.dumps(health))
       .replace("__CHECK__", json.dumps(_check())).replace("__S__", SESSION), timeout=60)
    live.wait_for(f"window._vdbg && window._vdbg['gstage:{SESSION}'] && window._vdbg['gstage:{SESSION}'].health()",
                  timeout=90, what="the stage and its Health view")


def _health(live) -> dict:
    return live.evaluate(f"window._vdbg['gstage:{SESSION}'].health()")


def _shot(live, name: str) -> None:
    """A picture of the stage for a person to look at, only when HEXERA_FEATURE_SHOTS names a folder."""
    folder = os.environ.get("HEXERA_FEATURE_SHOTS")
    if not folder:
        return
    live.evaluate("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")
    got = live._send("Page.captureScreenshot", {"format": "png"})
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / name).write_bytes(base64.b64decode(got["data"]))


def test_a_part_with_problems_opens_with_health_on_and_says_what_each_colour_means(live):
    _open(live, _payload())
    h = _health(live)
    assert h["button"] is True and h["pressed"] is True and h["on"] is True, h
    assert h["actors"] == {"open": True, "branching": True, "loose": True, "spots": True}, h
    assert [r["words"] for r in h["rows"]] == ["4 open edges", "4 edges where more than two faces meet",
                                               "1 loose face", "1 other problem the check found"], h
    for words in ("4 open edges", "4 edges where more than two faces meet", "1 loose face"):
        assert words in h["legend"], h
    # the switch sits on the view bar, named in a plain word
    bar = live.evaluate(f"""(() => {{
      const b = document.querySelector('#gstage-{SESSION} .vt-switch[data-switch="health"]');
      return b ? {{text: b.textContent.trim(), inBar: !!b.closest('.vt')}} : null; }})()""")
    assert bar == {"text": "Health", "inBar": True}, bar
    # open is the theme's red, branching its amber: the red is the redder of the two
    colours = live.evaluate(f"""(() => {{ const h = window._vdbg['gstage:{SESSION}'];
      return {{open: h.healthColour('open'), branching: h.healthColour('branching')}}; }})()""")
    assert colours["open"][0] > colours["open"][1] and colours["branching"][1] > colours["open"][1], colours
    _shot(live, "feature1_health_on.png")

    # a legend row frames its items: the loose sheet lies above the part, at z 0.16 m
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .gs-legend .gs-lg-row[data-k=\"loose\"]').click()")
    focal = _health(live)["focal"]
    assert abs(focal[2] - 0.16) < 1e-3 and abs(focal[0] - 0.1) < 1e-3, focal

    # off: every Health actor and the legend go; the bar keeps its switch
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"health\"]').click()")
    off = _health(live)
    assert off["on"] is False and off["pressed"] is False and off["legend"] == "", off
    assert set(off["actors"].values()) == {False}, off
    assert live.evaluate(f"document.querySelector('#gstage-{SESSION} .gs-legend').hidden") is True
    assert_clean(live, "the Health view")


def test_a_clean_part_starts_off_and_says_one_line(live):
    _open(live, _clean())
    h = _health(live)
    assert h["button"] is True and h["pressed"] is False and h["on"] is False and h["actors"] == {}, h
    live.evaluate(f"document.querySelector('#gstage-{SESSION} .vt-switch[data-switch=\"health\"]').click()")
    on = _health(live)
    assert on["on"] is True and on["legend"] == "All edges closed. Nothing loose.", on
    assert_clean(live, "the Health view of a clean part")
