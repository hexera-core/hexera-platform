# Responsibility: A REAL hex-route FEA result for the result-screen tests, made by the worker's own code end to end: a
#                 made-up plate (120 x 80 x 12 mm, its top edges chamfered 3 mm, four countersunk holes) written as STEP,
#                 engines/model_route.run asked for a hex solid, engines/shell_delivery.deliver, then the viewer payload
#                 as the product builds it (engines/gmsh/spec's viewer hook). Nothing in the result is written by hand.
# Boundaries: test helper only. A made-up part, never a customer's. At 6 mm the hex route sweeps 1,153 hexahedra with
#             three solid rows past their limits (edge ratio, largest corner angle, warp); squeezed to 2% of its size
#             (mm_per_unit=0.02) it cannot sweep and comes back as a mixed model of hexahedra, wedges, pyramids and
#             tetrahedra.
from __future__ import annotations

import json
from pathlib import Path


def _edges(shape, pick):
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out, ex, seen = [], TopExp_Explorer(shape, TopAbs_EDGE), []
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        ex.Next()
        if any(e.IsSame(s) for s in seen):
            continue
        seen.append(e)
        c = BRepAdaptor_Curve(e)
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        if pick((a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z())):
            out.append(e)
    return out


def chamfered_plate_step(path: Path) -> Path:
    """The made-up plate as STEP in millimetres."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from tests.air_region_shapes import write_step
    from tests.fea_fixtures import _box, _cut, _cyl

    s = _box(0, 0, 0, 120, 80, 12)
    mk = BRepFilletAPI_MakeChamfer(s)
    for e in _edges(s, lambda a, b: abs(a[2] - 12) < 1e-6 and abs(b[2] - 12) < 1e-6):
        mk.Add(3.0, e)
    s = mk.Shape()
    for x, y in ((25, 20), (95, 20), (25, 60), (95, 60)):
        s = _cut(s, _cyl(x, y, 0, 4.0, 12.0))
        s = _cut(s, BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(x, y, 8.0), gp_Dir(0, 0, 1)), 4.0, 8.0, 4.0).Shape())
    write_step(s, str(path), "MM")
    return Path(path)


def hex_result(ws: Path, *, size_mm: float = 6.0, mm_per_unit: float = 1.0,
               limits: tuple = ()) -> tuple[dict, dict]:
    """(the model route's record, the viewer payload) of the plate asked as "hex mesh, <size> mm" in a fresh `ws`.
    `limits`: quality limits typed in the notes, [(the words, measure, op, value)] ("edge ratio under 4",
    "aspect_ratio", "<=", 4.0) - read as the notes' reader keeps them (engines/mesh_requirements) and judged after the
    run as engines/fea_driver judges them (engines/promises.settle_shell)."""
    from meshpipeline.engines import model_route as MRT
    from meshpipeline.engines import shell_delivery as SD
    from meshpipeline.engines.gmsh.spec import _viewer_surface

    ws = Path(ws)
    ws.mkdir(parents=True, exist_ok=True)
    step = chamfered_plate_step(ws / "geometry.step")
    spec = {"bodies": {"Part_1": {"treatment": "solid_hex", "size_mm": size_mm}},
            "said": [{"text": f"hex mesh, {size_mm:g} mm", "applied_as": "Part_1 as a hex solid", "status": "applied"}]}
    (ws / "model_spec.json").write_text(json.dumps(spec))
    if limits:
        from meshpipeline.engines import mesh_requirements as MR
        base = {"stated_unit": "none", "sizes": [], "element_kind": [], "other": [],
                "limits": [{"measure": m, "shape": "any", "direction": "max" if op == "<=" else "min", "target": v,
                            "allowed_percent": 0, "outer": 0, "has_outer": False, "quote": q}
                           for q, m, op, v in limits]}
        req, dropped, _na = MR.check(json.dumps(base), ", ".join(q for q, *_r in limits))
        assert not dropped, dropped
        MR.write(ws, {"status": "used", "requirements": req})
    rec = MRT.run(ws, step, mm_per_unit=mm_per_unit, source="ch_sunk.step", spec=spec, solve=False)
    assert rec.get("made"), rec.get("error")
    if limits:
        from meshpipeline.engines import promises as PK
        from meshpipeline.engines import shell_run as SR
        assert PK.settle_shell(ws, spec, rec)
        (ws / SR.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    assert SD.deliver(ws, rec)
    return rec, _viewer_surface()(ws, roles={}, units="mm")
