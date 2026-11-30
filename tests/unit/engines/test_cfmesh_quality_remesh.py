# Responsibility: Verify CFDREQ-42 - a valid external cfMesh mesh with layers past the edge is re-meshed once with the
# mesher's own quality target before the other levers, and the re-mesh is kept only when it is valid, better and keeps
# the planned first layer; otherwise the mesh as built stands. No cfMesh binary runs: the runner and checkMesh are
# stand-ins that write and read a marker in the polyMesh.
from __future__ import annotations

import time
from pathlib import Path

import meshpipeline.engines.cfmesh.rescue as RS

_DICT = ("surfaceFile \"geom.fms\";\nmaxCellSize 0.1;\n"
         "boundaryLayers\n{\n    patchBoundaryLayers\n    {\n        body\n"
         "        { nLayers 4; thicknessRatio 1.3; maxFirstLayerThickness 6e-05; allowedDiscontinuity 0; }\n"
         "    }\n    optimiseLayer 1;\n"
         "    optimisationParameters { nSmoothNormals 3; maxNumIterations 5; featureSizeFactor 0.4; }\n"
         "    untangleLayers 1;\n}\n"
         "renameBoundary\n{\n    defaultName fixedWalls;\n}\n")

_FIRST = {"cells": 3_224_557, "max_non_ortho": 77.2, "fatal": [], "skew_faces": 1478}


class _Proc:
    def __init__(self, rc):
        self.returncode = rc


def _ws(tmp_path: Path, *, flow: str = "external", meshdict: str = _DICT) -> Path:
    pm = tmp_path / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    (pm / "owner").write_text("as built")
    (tmp_path / "system").mkdir()
    (tmp_path / "system" / "meshDict").write_text(meshdict)
    (tmp_path / "flow_topology").write_text(flow)
    return tmp_path


def _run_rescue(ws: Path, q: dict, table: dict, layers: dict, calls: list):
    def runner(argv, *, cwd, env, stdout, stderr, timeout, stall_s=None, watch=None):
        cmd = argv[-1]
        pm = Path(cwd) / "constant" / "polyMesh"
        dic = (Path(cwd) / "system" / "meshDict").read_text()
        if "cartesianMesh" in cmd:
            name = "quality" if "meshQualitySettings" in dic else "remeshed"
            calls.append(name)
            pm.mkdir(parents=True, exist_ok=True)
            (pm / "owner").write_text(name)
            return _Proc(0)
        if "improveMeshQuality" in cmd:
            calls.append("optimised")
            prev = (pm / "owner").read_text()
            (pm / "owner").write_text(f"optimised({prev})")
            return _Proc(0)
        raise AssertionError(cmd)

    def measure(w, *, bashrc):
        return dict(table[(Path(w) / "constant" / "polyMesh" / "owner").read_text()])

    def count(w):
        return layers.get((Path(w) / "constant" / "polyMesh" / "owner").read_text())

    return RS.rescue(ws, q, bashrc="/dev/null", deadline=time.monotonic() + 3600.0, mesher_seconds=30.0,
                     measure=measure, runner=runner, env={}, layers=count)


def _kept(ws: Path) -> str:
    return (ws / "constant" / "polyMesh" / "owner").read_text()


def test_the_dict_gets_the_target_before_its_layers_and_nothing_else_changes():
    out = RS.quality_meshdict(_DICT)
    assert out is not None
    assert f"maxNonOrthogonality {RS.QUALITY_TARGET:g};" in out
    assert out.index("meshQualitySettings") < out.index("boundaryLayers")
    assert out.replace(f"meshQualitySettings\n{{\n    maxNonOrthogonality {RS.QUALITY_TARGET:g};\n}}\n", "") == _DICT
    # the target is the verdict's own limit less the margin
    assert RS.QUALITY_TARGET == RS.NEAR_EDGE_NON_ORTHO - RS.QUALITY_TARGET_MARGIN


def test_no_target_without_layers_or_when_one_is_set():
    assert RS.quality_meshdict("surfaceFile \"geom.fms\";\nmaxCellSize 0.1;\n") is None
    assert RS.quality_meshdict(_DICT.replace("nLayers 4;", "nLayers 0;")) is None
    assert RS.quality_meshdict(RS.quality_meshdict(_DICT) or "") is None


def test_kept_when_better(tmp_path):
    ws = _ws(tmp_path)
    calls: list = []
    out = _run_rescue(ws, dict(_FIRST), {"quality": {"cells": 3_224_557, "max_non_ortho": 64.3, "fatal": []}},
                      {"as built": 99.94, "quality": 99.5}, calls)
    assert calls == ["quality"], "inside the edge, no other lever runs"
    assert _kept(ws) == "quality"
    assert out["max_non_ortho"] == 64.3
    rec = out["rescue"]
    assert rec["kept"] == RS.QUALITY_REMESHED and rec["tried"][0]["rule"] == RS.QUALITY_RULE
    # the meshDict beside the mesh is the one that built it
    assert "meshQualitySettings" in (ws / "system" / "meshDict").read_text()
    assert not (ws / RS.SCRATCH).exists()


def test_dropped_when_invalid(tmp_path):
    ws = _ws(tmp_path)
    calls: list = []
    bad = {"cells": 6_077_910, "max_non_ortho": 66.0, "fatal": ["zero or negative cell volumes"]}
    out = _run_rescue(ws, dict(_FIRST), {"quality": bad, "remeshed": dict(_FIRST, max_non_ortho=77.4),
                                         "optimised(as built)": dict(_FIRST, max_non_ortho=79.5),
                                         "optimised(remeshed)": dict(_FIRST, max_non_ortho=79.4)},
                      {"as built": 99.94, "quality": 99.0}, calls)
    assert calls[0] == "quality" and len(calls) > 1, "today's levers follow"
    assert _kept(ws) == "as built"
    step = out["rescue"]["tried"][0]
    assert step["step"] == RS.QUALITY_REMESHED and "checkMesh found" in step["dropped"]
    assert (ws / "system" / "meshDict").read_text() == _DICT
    assert out["rescue"]["note"].endswith("so the mesh as built is kept.")


def test_dropped_when_the_layer_cover_falls(tmp_path):
    ws = _ws(tmp_path)
    calls: list = []
    out = _run_rescue(ws, dict(_FIRST), {"quality": {"cells": 3_224_557, "max_non_ortho": 60.0, "fatal": []},
                                         "remeshed": dict(_FIRST, max_non_ortho=77.4),
                                         "optimised(as built)": dict(_FIRST, max_non_ortho=79.5),
                                         "optimised(remeshed)": dict(_FIRST, max_non_ortho=79.4)},
                      {"as built": 99.94, "quality": 98.5}, calls)
    assert _kept(ws) == "as built"
    assert "planned first layer" in out["rescue"]["tried"][0]["dropped"]


def test_a_cover_within_one_point_is_kept():
    assert RS.quality_refused({"cells": 10, "max_non_ortho": 64.0, "fatal": [], "layer_area_at_plan_pct": 99.0},
                              {"cells": 10, "max_non_ortho": 77.0, "layer_area_at_plan_pct": 99.94}) == ""
    assert "no better" in RS.quality_refused({"cells": 10, "max_non_ortho": 76.8, "fatal": []},
                                             {"cells": 10, "max_non_ortho": 77.0})


def test_not_tried_at_or_under_the_limit(tmp_path):
    ws = _ws(tmp_path)
    at = dict(_FIRST, max_non_ortho=RS.NEAR_EDGE_NON_ORTHO)
    assert not RS.quality_case(ws, at)
    calls: list = []
    out = _run_rescue(ws, at, {}, {}, calls)
    assert calls == [] and "rescue" not in out


def test_not_tried_on_a_mesh_a_rescue_finds_broken(tmp_path):
    assert not RS.quality_case(_ws(tmp_path), dict(_FIRST, fatal=["incorrectly oriented faces"]))


def test_not_tried_over_the_cell_limit(tmp_path):
    ws = _ws(tmp_path)
    assert RS.quality_case(ws, dict(_FIRST))
    assert not RS.quality_case(ws, dict(_FIRST, cells=RS.REMESH_MAX_CELLS + 1))
    calls: list = []
    q = dict(_FIRST, cells=RS.REMESH_MAX_CELLS + 1)
    _run_rescue(ws, q, {"optimised(as built)": dict(q, max_non_ortho=79.5)}, {"as built": 99.94}, calls)
    assert "quality" not in calls


def test_internal_cases_are_not_touched(tmp_path):
    ws = _ws(tmp_path, flow="internal")
    assert not RS.quality_case(ws, dict(_FIRST))
    assert not RS.quality_case(_ws(tmp_path / "x", flow=""), dict(_FIRST))
    assert not RS.quality_case(_ws(tmp_path / "y"), dict(_FIRST), step_only=True)


def _rescue_off(ws: Path, q: dict, table: dict, layers: dict, offs: dict, calls: list):
    """_run_rescue with the wall's share off the CAD read from `offs` by mesh marker."""
    orig = RS.wall_off_cad
    try:
        RS.wall_off_cad = lambda w, polymesh=None: offs.get((Path(polymesh) / "owner").read_text())
        return _run_rescue(ws, q, table, layers, calls)
    finally:
        RS.wall_off_cad = orig


def test_dropped_when_the_wall_moves_off_the_cad(tmp_path):
    ws = _ws(tmp_path)
    calls: list = []
    out = _rescue_off(ws, dict(_FIRST), {"quality": {"cells": 3_224_557, "max_non_ortho": 64.5, "fatal": []},
                                         "remeshed": dict(_FIRST, max_non_ortho=77.4),
                                         "optimised(as built)": dict(_FIRST, max_non_ortho=79.5),
                                         "optimised(remeshed)": dict(_FIRST, max_non_ortho=79.4)},
                      {"as built": 99.94, "quality": 99.4},
                      {"as built": 0.000015, "quality": 0.000761}, calls)
    assert _kept(ws) == "as built"
    step = out["rescue"]["tried"][0]
    assert "off the CAD" in step["dropped"] and step["wall_off_cad"] == {"first": 0.000015, "re-mesh": 0.000761}


def test_kept_when_the_wall_stays_on_the_cad(tmp_path):
    ws = _ws(tmp_path)
    calls: list = []
    out = _rescue_off(ws, dict(_FIRST, max_non_ortho=73.3),
                      {"quality": {"cells": 3_224_557, "max_non_ortho": 65.0, "fatal": []}},
                      {"as built": 65.0, "quality": 65.1}, {"as built": 0.001561, "quality": 0.001578}, calls)
    assert _kept(ws) == "quality" and out["rescue"]["kept"] == RS.QUALITY_REMESHED


def test_a_wall_share_not_measured_is_not_judged():
    good = {"cells": 10, "max_non_ortho": 64.0, "fatal": []}
    first = {"cells": 10, "max_non_ortho": 77.0}
    assert RS.quality_refused(good, first, off=(None, 0.5)) == ""
    assert RS.quality_refused(good, first, off=(0.001, None)) == ""
    assert RS.quality_refused(good, first, off=(0.001, 0.001 + RS.QUALITY_DRIFT_SHARE)) == ""
    assert "off the CAD" in RS.quality_refused(good, first, off=(0.001, 0.001 + 2 * RS.QUALITY_DRIFT_SHARE))


def _cube_polymesh(pm: Path) -> None:
    pm.mkdir(parents=True)
    head = "FoamFile\n{{\n    version 2.0;\n    format ascii;\n    class {c};\n    object {o};\n}}\n\n"
    pts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (0, 4, 7, 3), (1, 2, 6, 5)]
    (pm / "points").write_text(head.format(c="vectorField", o="points") + "8\n(\n"
                               + "".join(f"({x} {y} {z})\n" for x, y, z in pts) + ")\n")
    (pm / "faces").write_text(head.format(c="faceList", o="faces") + "6\n(\n"
                              + "".join(f"4({' '.join(map(str, f))})\n" for f in faces) + ")\n")
    (pm / "owner").write_text(head.format(c="labelList", o="owner") + "6\n(\n" + "0\n" * 6 + ")\n")
    (pm / "boundary").write_text(head.format(c="polyBoundaryMesh", o="boundary")
                                 + "1\n(\n    body\n    {\n        type wall;\n        nFaces 6;\n"
                                   "        startFace 0;\n    }\n)\n")


def _cube_stl(path: Path, dx: float) -> None:
    v = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (0, 4, 7, 3), (1, 2, 6, 5)]
    out = ["solid body"]
    for a, b, c, d in quads:
        for t in ((a, b, c), (a, c, d)):
            out.append(" facet normal 0 0 0\n  outer loop")
            out += [f"   vertex {v[i][0] + dx} {v[i][1]} {v[i][2]}" for i in t]
            out.append("  endloop\n endfacet")
    out.append("endsolid body")
    path.write_text("\n".join(out) + "\n")


def test_the_wall_off_the_cad_is_measured_on_the_mesh_itself(tmp_path):
    _cube_polymesh(tmp_path / "constant" / "polyMesh")
    assert RS.wall_off_cad(tmp_path) is None, "no CAD on disk: not measured"
    _cube_stl(tmp_path / "input.stl", 0.0)
    assert RS.wall_off_cad(tmp_path) == 0.0
    # the CAD half a face along x: the two faces across x are half a face off it, the other four lie on its faces
    _cube_stl(tmp_path / "input.stl", 0.5)
    assert abs(RS.wall_off_cad(tmp_path) - 2.0 / 6.0) < 1e-6
