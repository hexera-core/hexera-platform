# Responsibility: Verify PLAN-fea-6 measured (engines/fea_grading.py) and its fix at a part's edge: a mesh of one size reads smooth, a size step with no fade is noted with where it is, and an assembly part sized finer than its neighbour fades into it instead of stepping (engines/gmsh/fea_adapter.size_fields).
# Boundaries: gmsh meshes of boxes made here; no CAD file, no driver run.
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import fea_grading as FG  # noqa: E402
from meshpipeline.engines import fea_plan as P  # noqa: E402


def _tets():
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    xyz = np.asarray(xyz).reshape(-1, 3)
    idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
    idx[tags] = np.arange(len(tags))
    _e, n = gmsh.model.mesh.getElementsByType(4)
    return xyz, idx[np.asarray(n).reshape(-1, 4)]


@pytest.fixture()
def g():
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("grading")
    yield gmsh
    gmsh.finalize()


def test_the_limit_is_the_plans_own_growth():
    assert FG.GRADE_LIMIT == P.GROWTH and FG.NOTE_AT == pytest.approx(P.GROWTH * FG.NOISE, abs=1e-3)


def test_one_size_everywhere_reads_smooth(g):
    g.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.02)
    g.model.occ.synchronize()
    g.option.setNumber("Mesh.MeshSizeMax", 0.006)
    g.option.setNumber("Mesh.MeshSizeMin", 0.006)
    g.model.mesh.generate(3)
    fig = FG.size_jumps(*_tets())
    assert fig["smooth"] and fig["p999"] <= FG.NOTE_AT and "change smoothly" in FG.words(fig)


def test_a_step_in_size_with_no_fade_is_noted_with_where(g):
    g.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.02)
    g.model.occ.synchronize()
    g.option.setNumber("Mesh.MeshSizeMax", 0.008)
    g.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    box = g.model.mesh.field.add("Box")
    for k, v in (("VIn", 0.001), ("VOut", 0.008), ("XMin", -1), ("XMax", 0.025), ("YMin", -1), ("YMax", 1),
                 ("ZMin", -1), ("ZMax", 1)):
        g.model.mesh.field.setNumber(box, k, v)
    g.model.mesh.field.setAsBackgroundMesh(box)
    g.model.mesh.generate(3)
    fig = FG.size_jumps(*_tets())
    assert not fig["smooth"] and fig["p999"] > FG.NOTE_AT
    # the worst places lie on the step (x = 25 mm), in millimetres
    assert fig["places"] and abs(fig["places"][0]["at_mm"][0] - 25.0) < 8.0
    assert FG.words(fig).startswith("Note: the element size jumps")


def _two_parts(g, fade: bool):
    """A plate with a small block bonded on it (one conformal mesh), each sized as PLAN-fea-17 sizes them."""
    from meshpipeline.engines.gmsh import fea_adapter as FA

    occ = g.model.occ
    plate = occ.addBox(0, 0, 0, 0.12, 0.06, 0.01)
    block = occ.addBox(0.05, 0.02, 0.01, 0.01, 0.01, 0.01)
    occ.fragment([(3, plate)], [(3, block)])
    occ.synchronize()
    vols = sorted(t for _d, t in g.model.getEntities(3))
    big = max(vols, key=lambda v: g.model.occ.getMass(3, v))
    small = [v for v in vols if v != big]
    base = 0.008
    plan = {"base_size_m": base, "growth": P.GROWTH,
            "zones": [{"id": "P2", "kind": "part", "faces": ["Part_2_Face_1"], "size_m": 0.0012, "reach_m": 0.0,
                       "part": "Part_2", "rule": "PLAN-fea-17"}]}
    g.option.setNumber("Mesh.MeshSizeMax", base)
    FA.PART_FADE[0] = fade
    try:
        bg = FA.size_fields(g, plan, {t for _d, t in g.model.getEntities(2)}, face_tags={"Part_2_Face_1": []},
                            part_volumes={"Part_2": small})
    finally:
        FA.PART_FADE[0] = True
    g.model.mesh.field.setAsBackgroundMesh(bg)
    g.model.mesh.generate(3)
    return FG.size_jumps(*_tets())


def test_a_small_part_on_a_plate_fades_into_it_instead_of_stepping(g):
    step = _two_parts(g, fade=False)
    g.clear()
    g.model.add("again")
    faded = _two_parts(g, fade=True)
    assert faded["max"] < step["max"] and faded["p999"] < step["p999"]
    assert faded["over_share"] < step["over_share"]
