# Responsibility: Pin RESULT-7 - a delivered mesh's elements are counted against each solver's own default limits exactly (every count equals a count over the per-element figures), with the worst places of each; the table cites a source for every number; the sign-off report carries the line "Checked against" and each solver's table hidden until downloaded with that solver chosen.
# Boundaries: small hand-made meshes and the backend's own flow fixture; no mesher runs.
from __future__ import annotations

import numpy as np
import pytest
from tests.foam_fixtures import write_row_of_hexes

from meshpipeline.contracts import solver_limits as SL
from meshpipeline.render import signoff_report as SR
from meshpipeline.render import solver_checks as SC


def test_every_limit_names_its_source_and_a_known_figure():
    figures = {"aspect", "scaled_jacobian", "warp_cos", "min_angle", "max_angle", "skew_deg", "taper", "shape_factor",
               "non_ortho", "skewness", "aspect_ratio"}
    for solver, element, figure, op, limit, words, source in SL.CHECKS:
        assert solver in SL.SOLVERS and element in SL.ELEMENT_WORDS and figure in figures, (solver, figure)
        assert op in ("<", "<=", ">", ">=") and isinstance(limit, float) and words and source, (solver, figure)
    assert "lsdyna" not in SL.SOLVERS and "fluent" not in SL.SOLVERS     # nothing published we could cite



def test_a_value_at_a_limit_is_judged_at_it_never_past_by_a_rounding_hair():
    """PLAN-hex18's tolerance (engines/solid_shape._eps): within one part in a million of its limit a value is AT it -
    met at a strict limit, past at an inclusive one (Nastran's Jacobian at or under 0), in the count as in the test."""
    v = np.array([150.0000001, 150.0, 149.9999999, 150.001, 0.0, 1e-9, -1e-3])
    assert SC._past(v[:4], ">", 150.0).tolist() == [False, False, False, True]
    assert SC._past(v[:4], "<", 150.0).tolist() == [False, False, False, False]
    assert SC._past(v[4:], "<=", 0.0).tolist() == [True, True, True]
    assert not SL.is_past(">", 135.0000001, 135.0) and SL.is_past("<=", 0.0, 0.0) and SL.is_past(">", 135.01, 135.0)

def _block(n: int = 4) -> tuple[np.ndarray, np.ndarray]:
    g = np.stack(np.meshgrid(*(np.arange(n + 1.0),) * 3, indexing="ij"), -1).reshape(-1, 3)
    at = lambda i, j, k: (i * (n + 1) + j) * (n + 1) + k  # noqa: E731
    hexes = [[at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k),
              at(i, j, k + 1), at(i + 1, j, k + 1), at(i + 1, j + 1, k + 1), at(i, j + 1, k + 1)]
             for i in range(n) for j in range(n) for k in range(n)]
    return g, np.asarray(hexes)


def test_a_solid_is_counted_exactly_against_each_solver():
    P, H = _block()
    P = P.copy()
    P[(4 * 5 + 4) * 5 + 4, 2] += 0.9                   # a lifted top corner: its hexahedron's faces warp
    T = np.asarray([[0, 1, 5, 25], [1, 2, 6, 26]])     # two tetrahedra, one of them sliver-flat below
    P2 = np.vstack([P, [[10, 10, 10], [11, 10, 10], [10.5, 10.0001, 10], [10.5, 10, 10.001]]])
    T = np.vstack([T, [[125, 126, 127, 128]]])
    got = SC.fea(P2, solids=[("hex", H), ("tet", T)])
    by = {s["key"]: {c["key"]: c for c in s["checks"]} for s in got["solvers"]}
    assert set(by) == {"nastran", "abaqus"}           # Ansys's table holds only plate checks
    from meshpipeline.engines.solid_shape import element_measures
    hm, tm = element_measures(P2, H, "CHEXA"), element_measures(P2, T, "CTETRA")
    warp = by["nastran"]["hex:warp_cos:<0.707"]
    assert warp["past"] == int((hm["warp_cos"] < 0.707).sum()) > 0 and warp["of"] == len(H)
    assert len(warp["places"]["worst"]) == warp["past"] and warp["worst"] == pytest.approx(hm["warp_cos"].min(), abs=1e-6)
    ab = by["abaqus"]
    assert ab["tet:aspect:>10"]["past"] == int((tm["aspect"] > 10).sum()) == 1
    assert ab["tet:shape_factor:<0.0001"]["past"] == 1     # the flat one
    assert ab["tet:max_angle:>170"]["past"] == int((tm["max_angle_tria"] > 170).sum())
    # worst first
    vals = [p[3] for p in warp["places"]["worst"]]
    assert vals == sorted(vals)


def test_shape_factor_is_one_for_equilateral_elements():
    h = np.sqrt(3) / 2
    tri = np.array([[[0, 0, 0], [1, 0, 0], [0.5, h, 0]]], float)
    assert SC._tria_shape_factor(tri)[0] == pytest.approx(1.0)
    tet = np.array([[[0, 0, 0], [1, 0, 0], [0.5, h, 0], [0.5, h / 3, np.sqrt(2 / 3)]]], float)
    assert SC._tet_shape_factor(tet)[0] == pytest.approx(1.0)


def test_a_shell_is_counted_against_nastran_abaqus_and_ansys():
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [3, 0, 0], [4, 0, 0], [6, 1, 0], [3.2, 1, 0],
                  [0, 3, 0], [1, 3, 0], [0.5, 3.05, 0]], float)
    quads = np.array([[0, 1, 2, 3], [4, 5, 6, 7]])     # a square and a sheared one
    trias = np.array([[8, 9, 10]])                     # a flat-ish triangle
    got = SC.fea(P, plates=[("quad", quads), ("tria", trias)])
    by = {s["key"]: {c["key"]: c for c in s["checks"]} for s in got["solvers"]}
    assert set(by) == {"nastran", "abaqus", "ansys"}
    from meshpipeline.engines.shell_quality import quad_measures, tria_measures
    qm, tm = quad_measures(P, quads), tria_measures(P, trias)
    assert by["nastran"]["quad:min_angle:<30"]["past"] == int((qm["min_angle_quad"] < 30).sum())
    assert by["nastran"]["quad:taper:>0.5"]["past"] == int((qm["taper"] > 0.5).sum())
    assert by["ansys"]["tria:max_angle:>165"]["past"] == int((tm["max_angle_tria"] > 165).sum()) == 1
    assert by["abaqus"]["tria:shape_factor:<0.01"]["of"] == 1


def test_a_flow_mesh_is_counted_against_checkmesh_on_the_same_arrays(tmp_path):
    from meshpipeline.render.face_quality import quality_fields
    write_row_of_hexes(tmp_path / "constant" / "polyMesh", shear_last_y=2.5)
    f = quality_fields(tmp_path / "constant" / "polyMesh", non_ortho_limit=65.0)
    sc = f["solver_checks"]["solvers"]
    assert [s["key"] for s in sc] == ["openfoam"]
    by = {c["figure"]: c for c in sc[0]["checks"]}
    no = f["metrics"]["non_ortho"]
    assert by["non_ortho"]["limit"] == 70.0 and by["non_ortho"]["metric"] == "non_ortho"
    # the run's 65 and checkMesh's 70 count the same faces against different bars
    assert by["non_ortho"]["past"] <= no["spread"]["past"]
    assert by["non_ortho"]["past"] == len(by["non_ortho"]["places"]["worst"])
    assert by["skewness"]["of"] == f["metrics"]["skewness"]["n_faces"]          # every face, boundary too


def test_the_report_says_what_it_was_checked_against_and_shows_a_solvers_table_only_when_chosen():
    view = SR.view_facts({"engine": "gmsh", "surface": {"quality_fields": {"metrics": {}, "solver_checks": {"solvers": [
        {"key": "nastran", "name": "Nastran", "checks": [
            {"words": "Face warp (cosine between corner normals)", "elements": "hexahedra", "op": "<", "limit": 0.707,
             "unit": "", "past": 8, "of": 1944, "worst": 0.41, "places": {"worst": [[0, 0, 0, 0.41]]}}]}]}}}})
    assert "places" not in view["solver_checks"][0]["checks"][0]
    facts = SR.facts_of({"verdict": "Result: passed"}, part="Bracket", when="12 Dec 2026", purpose="", requirements=None,
                        view=view)
    page = SR.signoff_html(facts)
    assert "<dt>Checked against</dt><dd>The limits the run was judged with</dd>" in page
    assert '<section class="pre" id="check-nastran">' in page and ".pre{display:none}" in page
    assert "8 of 1,944 hexahedra" in page
    shown = SR.with_check(page, "nastran", "Nastran")
    assert '<section class="pre on" id="check-nastran">' in shown
    assert "The limits the run was judged with, and Nastran's own limits (below)" in shown
    assert SR.with_check(page, "abaqus", "Abaqus") == page          # no table for it: the page as stored
