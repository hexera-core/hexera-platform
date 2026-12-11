"""SHMESH-193: a record that says keep_faces keeps every face of the surface its own face in the mesh."""
from __future__ import annotations

import collections
import json
import math

import pytest


def _plate_with_a_disc(path, w=60.0, h=30.0, r=6.0):
    """A flat plate face with a round opening, and a disc face filling the opening (they share the circle)."""
    from OCP.BRepBuilderAPI import (
        BRepBuilderAPI_MakeEdge,
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakePolygon,
        BRepBuilderAPI_MakeWire,
        BRepBuilderAPI_Sewing,
    )
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopoDS import TopoDS

    poly = BRepBuilderAPI_MakePolygon()
    for x, y in ((0, 0), (w, 0), (w, h), (0, h)):
        poly.Add(gp_Pnt(x, y, 0))
    poly.Close()
    circ = gp_Circ(gp_Ax2(gp_Pnt(w / 2, h / 2, 0), gp_Dir(0, 0, 1)), r)
    ring = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(circ).Edge()).Wire()
    pln = gp_Pln(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    plate = BRepBuilderAPI_MakeFace(pln, poly.Wire())
    plate.Add(TopoDS.Wire_s(ring.Reversed()))
    disc = BRepBuilderAPI_MakeFace(pln, ring).Face()
    sew = BRepBuilderAPI_Sewing(1e-6)
    sew.Add(plate.Face())
    sew.Add(disc)
    sew.Perform()
    BRepTools.Write_s(sew.SewedShape(), str(path))
    return [w * h - math.pi * r * r, math.pi * r * r]


def _record(areas, size, keep):
    mids = [{"id": f"Mid_{k + 1}", "pair": f"P{k + 1}", "body": "p", "faces": [], "thickness_mm": size, "shell": True,
             "area_mm2": a, "kind": "plane", "extended": []} for k, a in enumerate(areas)]
    pairs = [{"id": f"P{k + 1}", "faces": [], "thickness_mm": size, "spread": 0.0, "rays": 0, "even": True, "why": "",
              "sheet": "S1", "size_mm": 60.0, "width_mm": 30.0, "ratio": 2.0, "shell": True, "mids": [f"Mid_{k + 1}"]}
             for k in range(len(areas))]
    return {"mids": mids, "pairs": pairs, "surface_faces": [m["id"] for m in mids], "source": "p", "keep_faces": keep,
            "bodies": [{"body": "p", "verdict": "shell", "why": "a test plate"}]}


@pytest.mark.parametrize("keep", [True, False])
def test_a_disc_inside_a_plate_keeps_its_own_elements_only_when_the_record_says_so(tmp_path, keep):
    from meshpipeline.engines.gmsh import shell_adapter as sa

    areas = _plate_with_a_disc(tmp_path / "cells.brep")
    rec = _record(areas, 2.0, keep)
    (tmp_path / "cells.json").write_text(json.dumps(rec))
    mesh, applied = sa.mesh_run(tmp_path, mm_per_unit=1.0, requirements={"sizes": {"global_mm": 2.0}},
                                surface=tmp_path / "cells.brep", record=rec)
    per = collections.Counter(mesh.mid)
    merged = ((applied.get("quality") or {}).get("structure") or {}).get("faces_merged") or {}
    if keep:
        assert per["Mid_1"] > 0 and per["Mid_2"] > 0
        assert merged.get("merged") == 0 and "keep_faces" in merged.get("why", "")
    else:
        # (as before: the faces on one surface are made one face, the disc's line is not a mesh line)
        assert set(per) == {"Mid_1"}
