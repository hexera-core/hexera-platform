"""ONE MEASURE, ONE DEFINITION, ONE LIMIT (VER-new1, VER-new2): every quality figure the user sees is read the same
way, against the same limit, wherever it is shown - the verdict, the narrated line, the result panel, the heatmap,
the report and the user's own limits. These tests fail the day two places drift apart."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import shell_delivery as SD
from meshpipeline.engines import shell_quality as SQ
from meshpipeline.engines import shell_requirements as SR
from meshpipeline.engines.shell_mesh import ShellMesh

# #
# the shell Jacobian (VER-new1)
# #

_TRAP = np.array([[0, 0, 0], [2, 0, 0], [1.5, 1, 0], [0.5, 1, 0]], dtype=float)
_G = 1.0 / math.sqrt(3.0)
#: the 2 x 2 Gauss-point Jacobian of that trapezoid (det J linear across it: 0.5 * (1.5 -+ 0.5 / sqrt(3)))
_TRAP_GAUSS = (1.5 - 0.5 * _G) / (1.5 + 0.5 * _G)


def _plate(xyz: np.ndarray) -> ShellMesh:
    m = ShellMesh(xyz=xyz, quads=np.array([[0, 1, 2, 3]], dtype=np.int64), trias=np.zeros((0, 3), dtype=np.int64),
                  wall=np.full(1, 2.0), mid=["Mid_1"], part=["Part_1"], groups={"Part_1": np.arange(1)})
    m.face_of = np.zeros(1, dtype=np.int64)  # type: ignore[attr-defined]
    return m


def test_the_verdict_and_the_users_limit_read_one_jacobian():
    verdict = {k for k, *_ in SQ.LIMITS if "jacobian" in k}
    assert verdict == {SQ.JACOBIAN}
    assert SR.FIGURES[("jacobian", ">=")] == {"quad": SQ.JACOBIAN}
    from meshpipeline.engines.fea_view_quality import _SHELL
    row = next(r for r in _SHELL if r[0] == "jacobian")
    assert row[3] == SQ.JACOBIAN and row[5] == SQ.JACOBIAN          # (the map's figure and its verdict limit)
    assert SD.row_key(SQ.JACOBIAN) == SD.WORST_KEY                   # (the result header's worst quality)
    assert "2 x 2 points" in SD.LABELS[SQ.JACOBIAN]


def test_the_jacobian_is_the_gauss_point_ratio_everywhere_it_is_told():
    mesh = _plate(_TRAP)
    q = SQ.measure(mesh)
    assert q["figures"][SQ.JACOBIAN]["worst"] == pytest.approx(_TRAP_GAUSS, rel=1e-5)
    assert q["past_limits"][SQ.JACOBIAN] == 0
    assert "corner_sine_ratio" not in q["figures"] and "jacobian_ratio" not in q["figures"]
    # the result panel's map reads the same figure, against the same limit
    from meshpipeline.engines.fea_view_quality import shell_fields
    f = shell_fields(_TRAP, [("Face_1", [[0, 1, 2, 3]])], {"shell_quality": q})
    jm = f["metrics"]["jacobian"]
    assert jm["limit"] == next(lim for k, _o, lim, _s in SQ.LIMITS if k == SQ.JACOBIAN)
    # the verdict row: the same worst, the same limit
    row = next(r for r in SD.limits({"shell_quality": q}) if r["key"] == SD.WORST_KEY)
    assert row["measured"] == pytest.approx(_TRAP_GAUSS, rel=1e-5) and row["limit"] == jm["limit"]


def test_the_passes_guard_is_never_told():
    # the passes steer by the corner sine ratio (1 for this trapezoid); the record and the verdict never carry it
    mesh = _plate(_TRAP)
    assert SQ.guard_figures(mesh)[SQ.CORNER_GUARD[0]]["worst"] == pytest.approx(1.0)
    from meshpipeline.engines.gmsh import shell_quality_passes as QP
    lines = QP.lines_in_force({}, None)
    guard = [ln for ln in lines if ln.get("told")]
    assert [(ln["id"], ln["told"]) for ln in guard] == [(SQ.CORNER_GUARD[0], SQ.JACOBIAN)]


# #
# the flow mesh's non-orthogonality and skewness (VER-new2)
# #

def test_every_place_the_user_reads_non_orthogonality_holds_one_limit():
    from meshpipeline.contracts import narration
    from meshpipeline.contracts import quality_limits as QL
    from meshpipeline.engines import fitness, openfoam_criteria, verdict_limits
    from meshpipeline.render import volume_quality

    assert QL.NON_ORTHO_LIMIT == 70.0
    places = {"verdict": verdict_limits.NON_ORTHO_LIMIT, "narrated line": narration.NON_ORTHO_LIMIT,
              "engines' advisory row / heatmap bar": openfoam_criteria.MAX_NON_ORTHO.threshold,
              "volume heatmap": volume_quality.NON_ORTHO_LIMIT, "engine fitness": fitness.NON_ORTHO_LIMIT}
    assert set(places.values()) == {QL.NON_ORTHO_LIMIT}, places
    rows = [r for r in verdict_limits.PRODUCTION_LIMITS if r.key == "max_non_ortho"]
    assert rows and {r.limit for r in rows} == {QL.NON_ORTHO_LIMIT}
    # every OpenFOAM-family engine's advisory row is the shared one
    from meshpipeline.engines.quality_criteria import criteria_for
    for engine in ("snappy", "cfmesh", "snappy_multiregion", "netgen", "bodyfit", "snapgrid"):
        got = [c.threshold for c in criteria_for(engine) if c.key == "max_non_ortho"]
        assert got == [QL.NON_ORTHO_LIMIT], (engine, got)


def test_a_mesh_at_66_degrees_is_told_one_thing_everywhere():
    # the real run: "Quality looks good ... worst non-orthogonality 66" beside a panel saying "65.9, limit 65, past"
    from meshpipeline.contracts.narration import quality_line
    from meshpipeline.engines.openfoam_criteria import MAX_NON_ORTHO
    q = {"cells": 100_000, "max_non_ortho": 65.9, "max_skewness": 2.0}
    assert quality_line(q, past_limits=[]).startswith("Quality looks good")
    assert MAX_NON_ORTHO.evaluate({"max_non_ortho": 65.9}) is True        # (the report table, the ranking)


def test_the_skewness_bar_is_one_number():
    from meshpipeline.contracts import narration
    from meshpipeline.contracts import quality_limits as QL
    from meshpipeline.render import face_quality as FQ
    assert narration.SKEWNESS_LIMIT == FQ.INTERNAL_SKEW_LIMIT == QL.SKEWNESS_LIMIT == 4.0


def test_restated_bars_have_not_drifted():
    # (these run inside the mesh image, or are mesher controls: they restate the number; this holds them to it)
    from meshpipeline.contracts import quality_limits as QL
    from meshpipeline.engines.cfmesh import rescue
    from meshpipeline.engines.gmsh import driver as gmsh_driver
    from meshpipeline.engines.gmsh import face_quality as gmsh_fq
    from meshpipeline.engines.vmtk import criteria as vmtk_criteria
    from meshpipeline.pipeline import engine_fallback
    assert gmsh_fq.SEVERE_NON_ORTHO_DEG == QL.NON_ORTHO_LIMIT
    assert gmsh_fq.HIGH_SKEW == QL.SKEWNESS_LIMIT
    ceiling = {"gmsh driver": gmsh_driver.CFD_MAX_NON_ORTHO, "vmtk": vmtk_criteria.HARD_NON_ORTHO,
               "cfMesh rescue": rescue.HARD_NON_ORTHO, "engine fallback": engine_fallback.SOLVER_HARD_NON_ORTHO}
    assert set(ceiling.values()) == {QL.NON_ORTHO_SOLVER_CEILING}, ceiling
    from meshpipeline.engines.quality_criteria import criteria_for
    gating = [c.threshold for c in criteria_for("gmsh") if c.key == "max_non_ortho" and c.gating]
    assert gating == [QL.NON_ORTHO_SOLVER_CEILING], gating
