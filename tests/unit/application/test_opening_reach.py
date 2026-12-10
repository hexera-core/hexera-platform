# Responsibility: Verify INS-55 - the geometry check proposes an opening only where fluid can get in: behind it one of
# the part's passages that another proposed opening also reaches (or, for a part read as the fluid itself, its own
# body). A fin's flat top (solid metal behind it), two tubes ending blind in a solid block (each passage reaches no
# other opening) and a hole whose space is the open air are proposed as not openings, and with no pair left the flow
# is read as around the part; a pipe's two bore mouths stay its inlet and outlet.
# Boundaries: real OpenCASCADE solids written to STEP; the geometry check's CAD reading and its inside-space map; no
# mesher, no model.
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
except Exception:  # noqa: BLE001
    pytest.skip("OCP not available", allow_module_level=True)

from meshpipeline.application import geometry_check as gc
from meshpipeline.application.flow_kind import decide

_REF = SimpleNamespace(owner_id="o", source_id="s", suffix_hint=".step", original_filename="part.step")


def _cyl(r, h, p=(0.0, 0.0, 0.0), d=(0.0, 0.0, 1.0)):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r, h).Shape()


def _box(x0, y0, z0, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), dx, dy, dz).Shape()


def _write(shape, path: Path) -> Path:
    w = STEPControl_Writer()
    assert Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _opening(oid, role, c_mm, n, d_mm, kind="ring"):
    import math
    return {"id": oid, "name": role if oid < 3 else f"outlet_{oid}", "role": role, "kind": kind,
            "centroid_mm": list(c_mm), "centroid_m": [v / 1000.0 for v in c_mm], "normal": list(n),
            "diameter_mm": d_mm, "area_mm2": math.pi * d_mm * d_mm / 4.0, "area_m2": math.pi * d_mm * d_mm / 4e6}


def _read(shape, tmp: Path):
    facts, skin = gc._scout_exact(_write(shape, tmp / "part.step"), tmp, None, _REF)
    return facts, skin


def _ports(facts):
    return [o for o in facts["openings"] if o.get("role") in ("inlet", "outlet")]


def _heat_sink():
    """A 40 x 30 x 6 mm base with two 4 mm fins 20 mm tall on it: solid metal everywhere."""
    s = _box(0, 0, 0, 40, 30, 6)
    for x in (8.0, 28.0):
        s = BRepAlgoAPI_Fuse(s, _box(x, 0, 6, 4, 30, 20)).Shape()
    return s


def test_a_fins_flat_top_is_no_opening_and_the_part_is_a_body_in_a_flow(tmp_path):
    facts, skin = _read(_heat_sink(), tmp_path)
    # the faces read the fins' tops as a body's two flat ends, proposed as a pair (as the 8x6x5 heat sink was)
    facts["openings"] = [_opening(1, "inlet", (10.0, 15.0, 26.0), (0, 0, 1), 4.0, "disc"),
                         _opening(2, "outlet", (30.0, 15.0, 26.0), (0, 0, 1), 4.0, "disc")]
    facts["input_kind"], facts["flow"] = "body-surface", "internal"
    gc.reach_openings(facts, gc.skin_map(skin, facts))
    assert not _ports(facts), facts["openings"]
    assert all("solid material" in o["not_opening_reason"] for o in facts["openings"])
    assert facts["reach"]["pair"] is False
    assert decide(facts)["flow"] == "external"


def test_the_whole_check_of_a_heat_sink_proposes_no_opening(tmp_path):
    facts, _skin = _read(_heat_sink(), tmp_path)
    assert not _ports(facts), facts["openings"]
    assert facts["flow"] == "external"


def _pipe():
    """A pipe: 20 mm outside, 14 mm bore, 80 mm long along z."""
    return BRepAlgoAPI_Cut(_cyl(10.0, 80.0), _cyl(7.0, 80.0)).Shape()


def test_a_pipes_two_bore_mouths_stay_its_inlet_and_outlet(tmp_path):
    facts, _skin = _read(_pipe(), tmp_path)
    ports = _ports(facts)
    assert len(ports) == 2 and {o["role"] for o in ports} == {"inlet", "outlet"}, facts["openings"]
    assert sorted(round(o["centroid_mm"][2]) for o in ports) == [0, 80]
    assert facts["flow"] == "internal"
    assert (facts.get("reach") or {}).get("pair", True) is True


def _blind_tubes():
    """A 60 x 40 x 30 mm solid block with two 8 mm holes 15 mm deep in its top: each ends blind in the metal."""
    s = _box(0, 0, 0, 60, 40, 30)
    for x in (15.0, 45.0):
        s = BRepAlgoAPI_Cut(s, _cyl(4.0, 15.0, (x, 20.0, 15.0))).Shape()
    return s


def test_two_tubes_ending_blind_are_no_inlet_and_outlet(tmp_path):
    facts, skin = _read(_blind_tubes(), tmp_path)
    facts["openings"] = [_opening(1, "inlet", (15.0, 20.0, 30.0), (0, 0, 1), 8.0),
                         _opening(2, "outlet", (45.0, 20.0, 30.0), (0, 0, 1), 8.0)]
    imap = gc.skin_map(skin, facts)
    assert [gc.space_behind(imap, o)[0] for o in facts["openings"]] in (["passage"] * 2, ["blind"] * 2,
                                                                        ["passage", "blind"], ["blind", "passage"])
    gc.reach_openings(facts, imap)
    assert not _ports(facts), facts["openings"]
    assert decide(facts)["flow"] != "internal"


def test_a_mark_whose_space_behind_is_the_open_air_is_no_opening(tmp_path):
    facts, skin = _read(_pipe(), tmp_path)
    ports = _ports(facts)
    # a third opening proposed in the air beside the pipe (12 mm off its axis, its radius 10), its back to the
    # pipe's box corner: behind it is the open air round the pipe
    facts["openings"] = [*ports, _opening(3, "outlet", (8.5, 8.5, 40.0), (-0.7071, -0.7071, 0.0), 3.0)]
    gc.reach_openings(facts, gc.skin_map(skin, facts))
    third = next(o for o in facts["openings"] if o["id"] == 3)
    assert third["role"] == "not_an_opening" and "open air" in third["not_opening_reason"]
    assert len(_ports(facts)) == 2 and facts["reach"]["pair"] is True


def test_no_map_leaves_the_openings_as_read():
    facts = {"openings": [_opening(1, "inlet", (0, 0, 0), (0, 0, 1), 4.0),
                          _opening(2, "outlet", (0, 0, 9), (0, 0, -1), 4.0)]}
    gc.reach_openings(facts, None)
    assert len(_ports(facts)) == 2 and "reach" not in facts
