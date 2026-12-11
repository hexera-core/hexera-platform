# Responsibility: Verify AIVOL-8 - better_quality_here on a CFD mesh moves only the free interior points of the flagged
# cells and their ring (walls and wall layers held, nothing added or removed), betters the worst cell there, changes no
# cell beyond the ring, is kept only under the keep rule, and never raises.
# Collaborates with: engines/cfd_local_quality.py, engines/cfd_local_refine.py (keep_verdict), tests/unit/engines/
# test_cfd_local_refine.py (hex_grid).
from __future__ import annotations

import json

import numpy as np
import pytest
from tests.unit.engines.test_cfd_local_refine import hex_grid

from meshpipeline.engines import cfd_cell_measures as CM
from meshpipeline.engines import cfd_local_quality as LQ
from meshpipeline.engines.volume_ai_mesh import from_polymesh

_HEAD = "FoamFile\n{{\n    version 2.0;\n    format ascii;\n    class {c};\n    object {o};\n}}\n\n"


def write_case(case, v, *, unit_mm=1000.0):
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    m = v.m
    pts = np.asarray(m["points"], float) / unit_mm
    (pm / "points").write_text(_HEAD.format(c="vectorField", o="points") + f"{len(pts)}\n(\n"
                               + "\n".join(f"({x:.17g} {y:.17g} {z:.17g})" for x, y, z in pts) + "\n)\n")
    faces = [m["verts"][s: s + n] for s, n in zip(m["start"], m["size"], strict=True)]
    (pm / "faces").write_text(_HEAD.format(c="faceList", o="faces") + f"{len(faces)}\n(\n"
                              + "\n".join(f"{len(f)}({' '.join(map(str, f))})" for f in faces) + "\n)\n")
    for name, arr in (("owner", m["owner"]), ("neighbour", m["neighbour"])):
        (pm / name).write_text(_HEAD.format(c="labelList", o=name) + f"{len(arr)}\n(\n"
                               + "\n".join(map(str, arr)) + "\n)\n")
    blocks = "".join(f"    {p['name']}\n    {{\n        type wall;\n        nFaces {p['n']};\n        startFace "
                     f"{p['start']};\n    }}\n" for p in v.patches)
    (pm / "boundary").write_text(_HEAD.format(c="polyBoundaryMesh", o="boundary") + f"{len(v.patches)}\n(\n{blocks})\n")
    return case


def _bent_grid(shift=(0.45, 0.4, 0.35)):
    v = hex_grid(np.arange(7.0), np.arange(7.0), np.arange(7.0))
    p = (3 * 7 + 3) * 7 + 3                               # the point at (3, 3, 3) mm, inside
    v.m["points"] = np.array(v.m["points"], float)
    v.m["points"][p] += np.asarray(shift)
    return v, p


BOX = {"box": [[1.5, 1.5, 1.5], [4.5, 4.5, 4.5]]}


def test_the_worst_cell_there_gets_better_and_nothing_beyond_the_ring_moves(tmp_path):
    v, p = _bent_grid()
    case = write_case(tmp_path / "case", v)
    before = CM._measure(v.m)
    res = LQ.better_quality_here(case, BOX, tmp_path / "out", metric="non_orthogonality")
    assert res.ok, res.note
    assert res.figures["worst_after"] < res.figures["worst_before"]
    assert res.outside_changed == 0 and res.frozen_ok and res.cells_after == res.cells_before
    w = from_polymesh(res.mesh)
    moved = np.flatnonzero(np.linalg.norm(w.points - v.m["points"], axis=1) > 1e-12)
    assert p in moved
    # no wall point moved
    wall = np.unique(np.concatenate([v.m["verts"][s: s + 4] for s in v.m["start"][len(v.m["neighbour"]):]]))
    assert not np.isin(moved, wall).any()
    after = CM._measure(w.m)
    assert float(np.max(after["non_orthogonality"])) < float(np.max(before["non_orthogonality"]))
    assert res.checks_before["by"] == "our own measure" and res.checks_after["failed"] <= res.checks_before["failed"]


def test_a_mesh_already_at_its_best_is_left_as_it_is(tmp_path):
    v = hex_grid(np.arange(5.0), np.arange(5.0), np.arange(5.0))
    case = write_case(tmp_path / "case", v)
    res = LQ.better_quality_here(case, BOX, tmp_path / "out")
    assert not res.ok and res.mesh == "" and res.note
    assert not (tmp_path / "out").exists()


def test_wall_layer_points_are_held(tmp_path):
    v, _p = _bent_grid()
    case = write_case(tmp_path / "case", v)
    (case / "constant" / "polyMesh" / "layerCells.json").write_text(json.dumps({"first": 0, "count": v.n_cells}))
    res = LQ.better_quality_here(case, BOX, tmp_path / "out")
    assert not res.ok and "wall layer" in res.note


def test_the_work_mesh_measures_as_the_whole_mesh_inside_it():
    v, _p = _bent_grid()
    keep = np.zeros(v.n_cells, bool)
    keep[LQ.point_ring(v.m, np.isin(np.arange(v.n_cells), [100, 101]))] = True
    sm, pmap = LQ.submesh(v.m, keep)
    assert np.allclose(sm["points"], v.m["points"][pmap])
    vol_s, _c = CM.volumes_and_centres(sm)
    vol_w, _c = CM.volumes_and_centres(v.m)
    assert np.allclose(vol_s, vol_w[keep]) and (vol_s > 0).all()


def test_the_own_check_reads_like_checkmesh():
    v, _p = _bent_grid(shift=(0.9, 0.9, 0.9))
    c = LQ.own_check(v.m)
    assert set(c) >= {"failed", "severe_non_ortho_faces", "non_ortho_max", "skewness_max"}
    assert c["non_ortho_max"] > 40


@pytest.mark.parametrize("bad", ["missing", "empty_box"])
def test_it_never_raises(tmp_path, bad):
    if bad == "missing":
        res = LQ.better_quality_here(tmp_path / "nope", BOX, tmp_path / "out")
    else:
        v, _p = _bent_grid()
        case = write_case(tmp_path / "case", v)
        res = LQ.better_quality_here(case, {"box": [[100, 100, 100], [101, 101, 101]]}, tmp_path / "out")
    assert res.ok is False and res.note and res.mesh == ""


def test_the_cfd_menu_names_the_real_tool():
    from meshpipeline.engines import volume_ai_decide as D
    spec = D.menu_for("cfd")["better_quality_here"]
    assert "cfd_local_quality" in spec["description"] and D.status_of(D.menu_for("cfd"), "better_quality_here") == \
        "truly local today"
