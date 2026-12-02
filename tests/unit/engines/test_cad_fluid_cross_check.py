# Responsibility: Verify the CAD fluid is built beside any engine's internal run under its time cap and feeds VER-25.
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import cad_fluid_check as CK
from meshpipeline.engines import verdict_limits as vl
from meshpipeline.engines import workspace_facts as wf

pytest.importorskip("OCP")

R, T, H = 0.004, 0.0005, 0.012
K = 64


def _ring(r, z):
    a = np.linspace(0, 2 * math.pi, K, endpoint=False)
    return np.c_[r * np.cos(a), r * np.sin(a), np.full(K, z)]


def _write(path, tris):
    from meshpipeline.cad.stl_io import _write_solid
    with open(path, "w", encoding="utf-8") as fh:
        _write_solid(fh, path.stem, [tuple(map(tuple, t)) for t in tris])


def _staged_outer_skin(tmp_path) -> dict:
    """139975's staging, on a plain thin-walled tube: the metal's OUTER skin staged as the fluid's wall."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    tube = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, (R + T) * 1e3, H * 1e3).Shape(),
                           BRepPrimAPI_MakeCylinder(ax, R * 1e3, H * 1e3).Shape()).Shape()
    w = STEPControl_Writer()
    w.Transfer(tube, STEPControl_AsIs)
    w.Write(str(tmp_path / "part.step"))
    lo, hi = _ring(R + T, 0.0), _ring(R + T, H)
    wall = [t for k in range(K) for t in ((lo[k], lo[(k + 1) % K], hi[k]), (lo[(k + 1) % K], hi[(k + 1) % K], hi[k]))]
    inlet = [((0, 0, 0), lo[(k + 1) % K], lo[k]) for k in range(K)]
    outlet = [((0, 0, H), hi[k], hi[(k + 1) % K]) for k in range(K)]
    for name, tris in (("wall", wall), ("inlet", inlet), ("outlet", outlet)):
        _write(tmp_path / f"{name}.stl", np.asarray(tris, float))
    area = math.pi * (R + T) ** 2
    return {"stls": {n: str(tmp_path / f"{n}.stl") for n in ("wall", "inlet", "outlet")},
            "openings": {"inlet": {"centroid": [0, 0, 0], "normal": [0, 0, -1], "area": area},
                         "outlet": {"centroid": [0, 0, H], "normal": [0, 0, 1], "area": area}},
            "interior_point": [0, 0, H / 2], "wall_bounds_fluid": True}


def test_the_cross_check_holds_a_staged_outer_skin_to_the_bore(tmp_path):
    t = _staged_outer_skin(tmp_path)
    proc = CK.start(tmp_path, t, cad_path=tmp_path / "part.step", to_metres=1e-3)
    assert proc is not None
    proc.wait(timeout=120)
    q = wf.fluid_volumes(tmp_path)
    assert q["cad_fluid_volume_m3"] == pytest.approx(math.pi * R * R * H, rel=5e-3)
    assert q["staged_fluid_volume_m3"] == pytest.approx(math.pi * (R + T) ** 2 * H, rel=5e-3)
    inputs = vl.inputs_for(engine="snappy", topology="internal", manifest={"quality": q, "patch_face_counts": {}},
                           valid=True)
    row = next(r for r in inputs["limits"] if r["key"] == "wall_matches_part")
    assert dr.limit_met(row["measured"], row["op"], row["limit"]) is False
    assert dr.verdict(inputs)[0] != "pass"


def test_a_cross_check_not_built_in_its_cap_gives_no_row(tmp_path):
    t = _staged_outer_skin(tmp_path)
    proc = CK.start(tmp_path, t, cad_path=tmp_path / "part.step", to_metres=1e-3, cap_s=0.0)
    assert proc is not None
    proc.wait(timeout=60)
    assert wf.fluid_volumes(tmp_path) == {}
    inputs = vl.inputs_for(engine="snappy", topology="internal",
                           manifest={"quality": wf.fluid_volumes(tmp_path), "patch_face_counts": {}}, valid=True)
    assert not [r for r in inputs["limits"] if r["key"] == "wall_matches_part"]


def test_no_cross_check_without_a_cad_file_or_a_staged_inside(tmp_path):
    t = _staged_outer_skin(tmp_path)
    assert CK.start(tmp_path, t, cad_path=tmp_path / "wall.stl", to_metres=1.0) is None
    assert CK.start(tmp_path, {**t, "wall_bounds_fluid": False}, cad_path=tmp_path / "part.step", to_metres=1e-3) is None
    assert CK.start(tmp_path, t, cad_path=tmp_path / "part.step", to_metres=None) is None
