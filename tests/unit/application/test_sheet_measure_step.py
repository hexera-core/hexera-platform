# Responsibility: Verify the measuring step for a file with no closed solid on the FEA path (SURF-19; dev 11 Dec,
# sample_hard_top.3dm, "FEA on this", 6 min on "Measuring the walls and hot spots"): a sheet casts no wall rays and
# says so, its hot spots are the same, a skin with a gap, faces that close and a solid are measured as before, and the
# step's line says it reads the surface for a shell mesh.
# Boundaries: small OpenCASCADE shapes (tests/surface_fixtures); the progress view is pure.
from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.application import geometry_progress as gp

#: the real scout's shape for the hard top (a Rhino surface model, 8 m): no solid, 8 open surfaces
HARD_TOP = {"source_format": "3dm", "solids": 0, "scale_to_m": 0.001,
            "validity": {"clean": False, "kind": "brep", "reasons": [{"code": "open_shell", "severity": "error"}] * 8}}


# ------------------------------------------------------------------------------- the measuring step (SURF-19) ----
def test_a_sheet_casts_no_wall_rays_and_says_so():
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    from meshpipeline.cad import fea_measure as FM

    rec, surf = FM.measure_cad_surface(sx.bracket(), mm_per_unit=1.0, walls=False)
    assert FM.SHEET_NO_WALLS in rec["notes"] and len(surf.tris) > 0
    assert not any("thickness_min_mm" in f for f in rec["faces"].values())
    # the same sheet measured with walls is unchanged in everything but its walls
    full, _ = FM.measure_cad_surface(sx.bracket(), mm_per_unit=1.0)
    assert [h["id"] for h in full["hot_spots"]] == [h["id"] for h in rec["hot_spots"]]
    # a solid is measured as before, walls and all
    box, _ = FM.measure_cad_surface(sx.box_solid(), mm_per_unit=1.0)
    assert FM.SHEET_NO_WALLS not in box["notes"] and any("thickness_min_mm" in f for f in box["faces"].values())


@pytest.mark.parametrize("name,flat", [("bracket", True), ("skin_with_pinhole", False), ("closed_skin", False),
                                       ("box_solid", False)])
def test_the_check_skips_walls_only_for_a_sheet(monkeypatch, name, flat):
    pytest.importorskip("OCP.BRepPrimAPI")
    from tests import surface_fixtures as sx

    from meshpipeline.application import geometry_check as GC
    from meshpipeline.cad import fea_measure as FM
    from meshpipeline.cad import normalise, scout

    shape = getattr(sx, name)()
    asked: list[bool] = []
    real = FM.measure_cad_surface

    def spy(s, **kw):
        asked.append(kw.get("walls", True))
        return real(s, **kw)

    monkeypatch.setattr(GC, "_prepared_coordinates", lambda *a: (SimpleNamespace(), ""))
    monkeypatch.setattr(normalise, "occ_scale_transform", lambda p: SimpleNamespace(ScaleFactor=lambda: 0.001))
    monkeypatch.setattr(scout, "read_cad", lambda path: shape)
    monkeypatch.setattr(FM, "measure_cad_surface", spy)
    _shape, record, _surface = GC._fea_measure_cad("x.step", None, None)
    assert asked == [not flat]
    assert (record.get("walls_measured") is False) is flat


def test_the_step_line_says_it_reads_the_surface():
    stored = {"status": "scouted", "written_at": 1.0, "facts": HARD_TOP}
    requested = {"requested_at": 2.0, "purpose": "FEA on this"}
    rec = {"scout": {"picked_at": 1.0, "marker": 1.0, "steps": {}},
           "naming": {"picked_at": 3.0, "steps": {gp.NAMING: {"at": 3.0}}, "work": {"no_solid": True}}}
    view = gp.progress_view(stored, requested, rec, now=50.0, scout_limit_s=600, naming_limit_s=600, fea=True)
    assert view["current"] == gp.SHEET_WORDS[0]
    rec["naming"]["work"]["sheet"] = True
    stored["status"] = "ready"
    done = gp.progress_view(stored, requested, rec, now=60.0, scout_limit_s=600, naming_limit_s=600, fea=True)
    assert next(s for s in done["steps"] if s["key"] == gp.NAMING)["label"] == gp.SHEET_WORDS[1]
    # faces that close: measured as a solid's are, under the solid's words when done
    rec["naming"]["work"]["sheet"] = False
    done = gp.progress_view(stored, requested, rec, now=60.0, scout_limit_s=600, naming_limit_s=600, fea=True)
    assert next(s for s in done["steps"] if s["key"] == gp.NAMING)["label"] != gp.SHEET_WORDS[1]
    # a solid part's line is as before
    rec["naming"]["work"] = {}
    stored["status"] = "scouted"
    solid = gp.progress_view(stored, requested, rec, now=50.0, scout_limit_s=600, naming_limit_s=600, fea=True)
    assert solid["current"] != gp.SHEET_WORDS[0]
