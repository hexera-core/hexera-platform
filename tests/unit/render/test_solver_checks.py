# Responsibility: Pin RESULT-7 - ONE NASTRAN TABLE (the solids' row, the shell's row, the tetra mesh's solver line and the view read the same rows, and the rows say the same count); a delivered mesh's elements are counted against each solver's own default limits exactly (every count equals a count over the per-element figures), with the worst places of each; the table cites a source for every number; the sign-off report carries the line "Checked against" and each solver's table hidden until downloaded with that solver chosen.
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
               "non_ortho", "skewness", "aspect_ratio", "warp_coef"}
    for solver, element, figure, op, limit, words, source in SL.CHECKS:
        assert solver in SL.SOLVERS and element in SL.ELEMENT_WORDS and figure in figures, (solver, figure)
        assert op in ("<", "<=", ">", ">=") and isinstance(limit, float) and words and source, (solver, figure)
    assert "lsdyna" not in SL.SOLVERS and "fluent" not in SL.SOLVERS     # nothing published we could cite



def test_a_value_at_a_limit_is_judged_at_it_never_past_by_a_rounding_hair():
    """PLAN-hex18's tolerance (engines/solid_shape._eps): within one part in a hundred thousand of its limit a value is AT it -
    met at a strict limit, past at an inclusive one (Nastran's Jacobian at or under 0), in the count as in the test."""
    v = np.array([150.0000001, 150.0, 149.9999999, 150.002, 0.0, 1e-9, -1e-3])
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



def test_one_nastran_table_is_read_everywhere_with_the_guides_own_definition():
    """Every Nastran GEOMCHECK judgement reads contracts/solver_limits.nastran_geomcheck: the model's solid row
    (engines/solid_shape), the shell's row and the limits its steps hold (engines/shell_quality), a tetra mesh's
    solver line (engines/fea_solvers) and "Check against: Nastran". TET_AR is longest edge over shortest EDGE, the
    guide's own words (fea_solvers read it over the shortest height until 13 Dec)."""
    from meshpipeline.engines import fea_solvers as FS
    from meshpipeline.engines import shell_quality as SQ
    from meshpipeline.engines import solid_shape as SS
    table = {(el, fig): (op, lim, name) for el, fig, op, lim, name, _src in SL.nastran_geomcheck()}
    kind = {"CTETRA": "tet", "CHEXA": "hex", "CPENTA": "wedge", "CPYRAM": "pyr"}
    assert {(kind[k], f): (op, lim, n) for k, f, op, lim, n in SS.NASTRAN_LIMITS} == {
        k: v for k, v in table.items() if k[0] in ("tet", "hex", "wedge", "pyr")}
    # the shell's own tuple, as its steps have always held it (op: the side within)
    assert SQ.NASTRAN_LIMITS == (
        ("quad", "skew_deg", ">=", 30.0, "Q4_SKEW"), ("quad", "taper", "<=", 0.5, "Q4_TAPER"),
        ("quad", "warp_coef", "<=", 0.05, "Q4_WARP"), ("quad", "min_angle_quad", ">=", 30.0, "Q4_IAMIN"),
        ("quad", "max_angle_quad", "<=", 150.0, "Q4_IAMAX"), ("tria", "skew_deg", ">=", 10.0, "T3_SKEW"),
        ("tria", "max_angle_tria", "<=", 160.0, "T3_IAMAX"))
    rows = {r[0]: r for r in FS.CHECKS["nastran"]}
    assert "fea_max_aspect_raw" not in rows and rows["fea_max_edge_ratio"][3] == table[("tet", "aspect")][1]
    src = {n: s for _e, _f, _o, _l, n, s in SL.nastran_geomcheck()}["TET_AR"]
    assert "Longest edge to shortest edge aspect ratio" in src and "2013.1" in src
    # pyramids judged exactly as before 13 Dec (no current guide read confirms MSC's own pyramid tests), said as ours
    assert {r for r in SS.NASTRAN_LIMITS if r[0] == "CPYRAM"} == {
        ("CPYRAM", "aspect", ">", 100.0, "PYR_AR"), ("CPYRAM", "scaled_jacobian", "<=", 0.0, "PYR_DETJ"),
        ("CPYRAM", "warp_cos", "<", 0.707, "PYR_WARP")}
    pyr_src = [s for e, _f, _o, _l, _n, s in SL.nastran_geomcheck() if e == "pyr"]
    assert len(pyr_src) == 3 and all("our reading" in s and "lists no pyramid test" in s for s in pyr_src)


def _pyramid_block():
    """A unit cube cut into six pyramids round its centre, the centre pulled far out of one face: some pyramids
    folded, some long."""
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
                  [0.5, 0.5, 0.5]], float)
    faces = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    Y = np.asarray([f + [8] for f in faces])
    return P, Y


def test_pyramids_are_judged_as_before_and_the_view_counts_them_the_same():
    """No silent verdict change: a pyramid past a limit is still past Nastran's row (our reading of GEOMCHECK, as
    before 13 Dec), and "Check against: Nastran" counts the same pyramids, each once."""
    from meshpipeline.engines import solid_shape as SS
    P, Y = _pyramid_block()
    P[8] = [0.5, 0.5, 2.5]                                 # the apex far out through the top: folded and long ones
    sq = SS.measure(_model_of(P, [("pyr", Y)]))
    row = next(r for r in SS.rows(sq) if r["key"] == "solid_nastran_past")
    view = next(s for s in SC.fea(P, solids=[("pyr", Y)])["solvers"] if s["key"] == "nastran")
    assert row["measured"] == view["elements_past"] == sq["nastran_elements"] > 0
    assert set(sq["nastran_past"]) <= {"PYR_AR", "PYR_DETJ", "PYR_WARP"}
    assert all("our reading" in c["source"] for c in view["checks"])


def _model_of(P, groups):
    from types import SimpleNamespace
    kinds = {"hex": "CHEXA", "tet": "CTETRA", "wedge": "CPENTA", "pyr": "CPYRAM"}
    return SimpleNamespace(nodes=P, blocks=[SimpleNamespace(kind=kinds[e], body="1", conn=np.asarray(c) + 1)
                                            for e, c in groups])


def test_the_geomcheck_row_counts_the_elements_the_nastran_view_counts_each_once():
    """The result's "Solid elements past Nastran's own GEOMCHECK limits" row says the number of elements "Check
    against: Nastran" has past any of its checks - each element once, one warped AND stretched counted once."""
    from meshpipeline.engines import solid_shape as SS
    P, H = _block()
    P = P.copy()
    P[(4 * 5 + 4) * 5 + 4, 2] += 0.9                       # warps the hexahedra round a top corner
    far = np.array([[0, 0, 0], [500, 0, 0], [500, 1, 0], [0, 1, 0], [0, 0, 1], [500, 0, 1], [500, 1, 1], [0, 1, 1]], float)
    far[6, 2] += 3.0                                       # long past 100 and warped: past two checks, one element
    base = len(P)
    P = np.vstack([P, far + [0, 20, 0]])
    H = np.vstack([H, np.arange(base, base + 8)[None, :]])
    T = np.asarray([[0, 1, 5, 25]])
    W = np.asarray([[0, 1, 5, 25, 26, 30]])
    groups = [("hex", H), ("tet", T), ("wedge", W)]
    sq = SS.measure(_model_of(P, groups))
    row = next(r for r in SS.rows(sq) if r["key"] == "solid_nastran_past")
    view = next(s for s in SC.fea(P, solids=groups)["solvers"] if s["key"] == "nastran")
    by_check = sum(c["past"] for c in view["checks"])
    assert row["measured"] == view["elements_past"] == sq["nastran_elements"] > 0
    assert by_check == view["elements_past"] + 1                 # the long warped one is past two checks


def test_a_shells_geomcheck_row_counts_each_plate_once_as_the_view_does():
    from meshpipeline.engines import shell_quality as SQ
    from meshpipeline.engines.shell_mesh import ShellMesh
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [3, 0, 0], [4, 0, 0], [6, 1, 0], [3.2, 1, 0],
                  [0, 3, 0], [1, 3, 0], [0.5, 3.05, 0]], float)
    quads, trias = np.array([[0, 1, 2, 3], [4, 5, 6, 7]]), np.array([[8, 9, 10]])
    m = SQ.measure(ShellMesh(xyz=P, quads=quads, trias=trias, wall=np.ones(3), mid=["Mid_1"] * 3, part=["Part_1"] * 3))
    view = next(s for s in SC.fea(P, plates=[("quad", quads), ("tria", trias)])["solvers"] if s["key"] == "nastran")
    assert m["nastran_elements"] == view["elements_past"] == 2      # the sheared quad and the flat triangle
    assert sum(m["nastran_past"].values()) > m["nastran_elements"]  # the sheared quad is past more than one check


def test_a_solver_is_offered_only_for_the_element_kinds_its_table_reads_and_says_what_it_leaves_out():
    P, H = _block(2)
    T = np.asarray([[0, 1, 3, 9], [1, 4, 3, 10]])
    tets = SC.fea(P, solids=[("tet", T)])
    assert [s["key"] for s in tets["solvers"]] == ["nastran", "abaqus"]   # no Ansys: only its plate checks are in
    assert all(s["not_judged"] for s in tets["solvers"])
    page = SR.signoff_html(SR.facts_of({"verdict": "Result: passed"}, part="P", when="13 Dec 2026", purpose="",
                                       requirements=None, view={"solver_checks": tets["solvers"]}))
    assert "<p class=\"nj\">Not judged here: its edge-point checks on midside nodes" in page
