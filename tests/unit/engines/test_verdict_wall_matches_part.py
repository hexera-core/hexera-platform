# Responsibility: Verify a mesh built on a staged wall that is not the part's own faces is never a pass (VER-25).
from __future__ import annotations

import json
import math

import pytest

from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import verdict_limits as vl
from meshpipeline.engines import workspace_facts as wf

R, T, H = 0.004, 0.0005, 0.012


def _thin_tube_record(tmp_path):
    # 139975 on the CFD board: a tube 8 mm bore, 0.5 mm wall; the staged wall took the metal's outer skin
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines.bodyfit import fluid_solid as FS
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    part = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(ax, R + T, H).Shape(), BRepPrimAPI_MakeCylinder(ax, R, H).Shape())
    BRepTools.Write_s(part.Shape(), str(tmp_path / "part.brep"))

    def port(name, role, z, nz):
        t = [2 * math.pi * k / 48 for k in range(48)]
        return {"name": name, "role": role, "centroid": [0, 0, z], "normal": [0, 0, nz], "area": math.pi * R * R,
                "rim": [[R * math.cos(a), R * math.sin(a), z] for a in t]}
    rec = FS.build({"cad": str(tmp_path / "part.brep"), "scale": 1.0, "parallel": False,
                    "ports": [port("inlet", "inlet", 0.0, -1), port("outlet", "outlet", H, 1)],
                    "interior_point": [0, 0, H / 2], "staged_volume_m3": math.pi * (R + T) ** 2 * H}, tmp_path)
    (tmp_path / wf.CAD_FLUID_RECORD).write_text(json.dumps(rec))
    return rec


def _inputs(engine, quality):
    return vl.inputs_for(engine=engine, topology="internal", manifest={"quality": quality, "patch_face_counts": {}},
                         valid=True)


def test_a_mesh_on_a_staged_wall_holding_the_tubes_metal_is_no_pass(tmp_path):
    rec = _thin_tube_record(tmp_path)
    assert rec["ok"] and rec["volume_m3"] == pytest.approx(math.pi * R * R * H, rel=1e-3)
    q = wf.fluid_volumes(tmp_path)
    assert vl.staged_fluid_off(q) == pytest.approx(((R + T) / R) ** 2 - 1.0, rel=1e-3)
    for engine in ("snappy", "cfmesh", "gmsh"):
        row = next(r for r in _inputs(engine, q)["limits"] if r["key"] == "wall_matches_part")
        assert row["rule"] == "VER-25" and dr.limit_met(row["measured"], row["op"], row["limit"]) is False
        assert row["said"] == ("The wall this mesh was built on does not match the part's own faces: about 21% of its "
                               "volume is the part's material")
        assert dr.verdict(_inputs(engine, q))[0] != "pass", engine
    row = next(r for r in _inputs("bodyfit", q)["limits"] if r["key"] == "wall_matches_part")
    assert dr.limit_met(row["measured"], row["op"], row["limit"]) is True
    assert row["said"].startswith("The staged inside differs from the fluid built from your part's own faces by about 27%")


def test_volumes_that_agree_meet_the_row_and_no_record_gives_no_row(tmp_path):
    q = {"cad_fluid_volume_m3": 1.0e-6, "staged_fluid_volume_m3": 1.03e-6}
    row = next(r for r in _inputs("snappy", q)["limits"] if r["key"] == "wall_matches_part")
    assert dr.limit_met(row["measured"], row["op"], row["limit"]) is True and "said" not in row
    assert wf.fluid_volumes(tmp_path) == {}
    assert not [r for r in _inputs("snappy", {})["limits"] if r["key"] == "wall_matches_part"]
