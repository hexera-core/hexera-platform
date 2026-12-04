# Responsibility: Pin what a HOLE is on the part check (s05/s06, 3 Dec): any closed loop through a wall, whatever its
# shape - a slot is ONE hole (never two notches), and a flanged hole's collar is a hole (never a bore) - while a
# tube's or a ring's bore, two notches bitten into opposite edges and notches side by side stay what they were.
# Boundaries: parts built here with OpenCASCADE and measured in-process (cad/fea_measure); nothing is meshed.
from __future__ import annotations

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from meshpipeline.cad import fea_assembly as A  # noqa: E402
from meshpipeline.cad.fea_measure import measure_cad  # noqa: E402


def _cut(a, *tools):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    for b in tools:
        a = A.solids(BRepAlgoAPI_Cut(a, b).Shape())[0]
    return a


def _fuse(a, *others):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    for b in others:
        a = A.solids(BRepAlgoAPI_Fuse(a, b).Shape())[0]
    return a


def _cyl(r, h, at=(0.0, 0.0, 0.0), axis=(0.0, 0.0, 1.0)):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*at), gp_Dir(*axis)), r, h).Shape()


def _box(x, y, z, at=(0.0, 0.0, 0.0)):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(*at), x, y, z).Shape()


def _slot(cx, cy, length, r, z0=-1.0, h=7.0):
    """An obround prism along x: two round ends `length` apart (centre to centre) joined by flat sides."""
    return _fuse(_box(length, 2 * r, h, at=(cx - length / 2, cy - r, z0)),
                 _cyl(r, h, at=(cx - length / 2, cy, z0)), _cyl(r, h, at=(cx + length / 2, cy, z0)))


def _kinds(rec):
    return sorted((h["type"], h["shape"]) for h in rec["hot_spots"] if h["type"] != "sharp_corner")


def test_a_slot_is_one_hole_not_two_notches():
    """s06: an L bracket's 3 slots read as 6 notches and 'Holes 2'; a slot is one hole, its ends' radius."""
    plate = _cut(_box(120.0, 60.0, 3.0), _slot(40.0, 30.0, 15.0, 4.5), _cyl(4.5, 7.0, at=(90, 30, -1)))
    rec = measure_cad(plate, mm_per_unit=1.0)
    assert _kinds(rec) == [("hole", "hole"), ("hole", "slot")]
    assert rec["counts"].get("hole") == 2 and "notch" not in rec["counts"]
    slot = next(h for h in rec["hot_spots"] if h.get("shape") == "slot")
    assert slot["radius_mm"] == pytest.approx(4.5, rel=1e-3)
    assert slot["length_mm"] == pytest.approx(24.0, rel=1e-3)          # 15 between the ends + 2 x 4.5
    assert slot["at_mm"][:2] == pytest.approx([40.0, 30.0], abs=1e-3)
    assert len(slot["faces"]) >= 2                  # both round ends refined, as before (an end may be split in two)


def test_notches_bitten_into_opposite_edges_are_not_a_slot():
    """A dog-bone's two edge notches face each other with their arcs: two notches, no hole."""
    bar = _cut(_box(100.0, 40.0, 3.0), _cyl(6.0, 7.0, at=(50, 0, -1)), _cyl(6.0, 7.0, at=(50, 40, -1)))
    rec = measure_cad(bar, mm_per_unit=1.0)
    assert _kinds(rec) == [("notch", "notch"), ("notch", "notch")]


def test_notches_side_by_side_along_one_edge_are_not_slots():
    edge = _cut(_box(100.0, 40.0, 3.0), *[_cyl(5.0, 7.0, at=(x, 0, -1)) for x in (20.0, 40.0, 60.0)])
    rec = measure_cad(edge, mm_per_unit=1.0)
    assert _kinds(rec) == [("notch", "notch")] * 3


def test_a_flanged_holes_collar_is_a_hole_not_a_bore():
    """s05: a pressed pan's three 80 mm flanged holes (8.25 mm collars of a 1.5 mm sheet) read as bores and the card
    said 'Holes 4'. A collar shorter than its radius, on a wall far wider than it, is a hole."""
    sheet = _box(300.0, 200.0, 1.5)
    collar = _cut(_cyl(41.5, 8.0, at=(150, 100, -6.5)), _cyl(40.0, 10.0, at=(150, 100, -8)))
    pan = _cut(_fuse(sheet, collar), _cyl(40.0, 20.0, at=(150, 100, -10)), _cyl(4.0, 5.0, at=(20, 20, -1)))
    rec = measure_cad(pan, mm_per_unit=1.0)
    assert not rec.get("bores")
    holes = sorted((h["shape"], h["radius_mm"]) for h in rec["hot_spots"] if h["type"] == "hole")
    assert holes == [("flanged hole", pytest.approx(40.0, rel=1e-3)), ("hole", pytest.approx(4.0, rel=1e-3))]


def test_a_short_ring_alone_is_still_a_bore():
    """A ring as wide as its own outer cylinder is the part's wall: its bore stays a bore."""
    ring = _cut(_cyl(41.5, 8.0), _cyl(40.0, 10.0, at=(0, 0, -1)))
    rec = measure_cad(ring, mm_per_unit=1.0)
    assert [h for h in rec["hot_spots"] if h["type"] == "hole"] == []
    assert len(rec["bores"]) == 1


def test_a_long_pipe_through_a_plate_is_still_a_bore():
    """A pipe longer than its radius through a wide plate: the bore of a tube, not a collar."""
    plate = _box(300.0, 300.0, 2.0, at=(-150, -150, 30))
    pipe = _cut(_cyl(12.0, 60.0), _cyl(10.0, 64.0, at=(0, 0, -2)))
    part = _cut(_fuse(plate, pipe), _cyl(10.0, 64.0, at=(0, 0, -2)))
    rec = measure_cad(part, mm_per_unit=1.0)
    # (the plate splits the pipe's bore in two, each 30 mm long against its 10 mm radius: both bores)
    assert len(rec.get("bores") or []) == 2 and all(b["radius_mm"] == pytest.approx(10.0) for b in rec["bores"])
    assert not [h for h in rec["hot_spots"] if h["type"] == "hole" and h["radius_mm"] == pytest.approx(10.0)]
