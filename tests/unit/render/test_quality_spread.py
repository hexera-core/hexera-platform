# Responsibility: Verify RESULT-4's spread of a quality measure - the bars, the limit on a bar edge, the true count past it, the worst places worst first and capped - on the producers that store it with the result (a flow mesh, a solid of tetrahedra, a shell, a model's solid elements), the rows linked to their measure (a limit the user typed: counted and placed at THEIR limit, the report's count), and the counts the chat is told.
# Boundaries: small meshes made here (numpy, the shared foam fixture); no engine runs.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from tests.foam_fixtures import ROW_SHEAR as SHEAR
from tests.foam_fixtures import write_row_of_hexes

from meshpipeline.render import quality_spread as QS


def test_the_bars_count_every_element_and_the_limit_sits_on_an_edge():
    v = np.concatenate([np.linspace(1.0, 4.0, 1940), [6.0, 7.0, 9.0, 12.0]])
    s = QS.spread(v, 5.0, centres=np.zeros((len(v), 3)))
    assert s["n"] == 1944 and s["past"] == 4
    assert sum(s["counts"]) == 1944 and sum(s["past_counts"]) == 4
    assert s["edges"][s["limit_at"]] == pytest.approx(5.0)
    # every bar left of the limit is within it, every bar right of it past it
    assert all(c == 0 for c in s["past_counts"][:s["limit_at"]])
    assert s["past_counts"][s["limit_at"]:] == s["counts"][s["limit_at"]:]
    assert 10 <= len(s["counts"]) <= 20


def test_a_low_measure_runs_best_to_worst_left_to_right():
    v = np.array([1.0, 0.9, 0.8, 0.5, 0.15, 0.1])
    s = QS.spread(v, 0.2, low=True, centres=np.arange(18.0).reshape(6, 3))
    assert s["edges"][0] == pytest.approx(1.0) and s["edges"][-1] == pytest.approx(0.1)
    assert s["past"] == 2
    assert s["edges"][s["limit_at"]] == pytest.approx(0.2)
    # worst first: 0.1 then 0.15, at their own centres
    assert [w[3] for w in s["worst"]] == [pytest.approx(0.1), pytest.approx(0.15)]
    assert s["worst"][0][:3] == [15.0, 16.0, 17.0]


def test_the_worst_are_capped_and_the_count_is_still_the_true_total():
    rng = np.random.default_rng(1)
    v = rng.uniform(0, 10, 20_000)
    s = QS.spread(v, 5.0, centres=lambda ix: np.zeros((len(ix), 3)), cap=500)
    assert s["past"] == int((v > 5.0).sum()) and s["past"] > 500
    assert len(s["worst"]) == 500
    vals = [w[3] for w in s["worst"]]
    assert vals == sorted(vals, reverse=True) and vals[0] == pytest.approx(v.max(), rel=1e-4)


def test_its_own_past_mask_is_the_count_and_a_far_tail_is_held_in_the_last_bar():
    v = np.array([1.0, 2.0, 3.0, 1e30])
    s = QS.spread(v, 4.0, past=np.array([False, False, True, True]))
    assert s["past"] == 2                      # a face held to its own bar (a boundary face) counts as past
    assert s["open_top"] is True and s["edges"][-1] < 1e6
    assert s["counts"][-1] >= 1


def test_nothing_measured_is_none_and_nan_is_left_out():
    assert QS.spread([], 1.0) is None
    assert QS.spread([np.nan, np.nan], 1.0) is None
    s = QS.spread([np.nan, 1.0, 2.0], 1.5)
    assert s["n"] == 2 and s["past"] == 1


def test_a_limit_outside_the_mesh_has_no_limit_line():
    s = QS.spread(np.linspace(1, 2, 50), 10.0)
    assert s["past"] == 0 and s["limit_at"] is None
    s = QS.spread(np.linspace(11, 12, 50), 10.0)
    assert s["past"] == 50 and s["limit_at"] == 0


# ------------------------------------------------------------------ the producers ----

def test_a_flow_mesh_stores_a_spread_per_measure(tmp_path):
    from meshpipeline.render import face_quality as FQ
    write_row_of_hexes(tmp_path / "polyMesh", shear_last_y=SHEAR)
    q = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0)
    for key in ("non_ortho", "skewness", "aspect_ratio"):
        assert q["metrics"][key]["spread"]["n"] > 0
    no = q["metrics"]["non_ortho"]
    assert no["spread"]["past"] == no["n_over"] == 1
    assert no["spread"]["noun"] == "face" and len(no["spread"]["worst"]) == 1
    assert q["metrics"]["aspect_ratio"]["spread"]["noun"] == "cell"
    assert q["metrics"]["skewness"]["spread"]["past"] == q["metrics"]["skewness"]["n_over"]


def _cube_tets(bad: bool = False):
    P = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 1]], float)
    T = np.array([[0, 1, 2, 3], [1, 2, 3, 4]])
    if bad:
        P[4] = [0.34, 0.34, 0.34 + 1e-3]       # a nearly flat second tetrahedron
    tris = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 4], [1, 4, 3], [2, 3, 4]]
    return P, T, [("Face_1", tris)]


def test_a_solid_stores_whole_mesh_spreads_with_the_bad_element_placed():
    from meshpipeline.engines.fea_view_quality import solid_fields
    P, T, patches = _cube_tets(bad=True)
    f = solid_fields(P, T, patches, {})
    sj = f["metrics"]["scaled_jacobian"]["spread"]
    assert sj["n"] == 2 and sj["past"] == 1 and sj.get("measured_on") is None
    assert sj["worst"][0][:3] == pytest.approx(list(P[T[1]].mean(axis=0)), abs=1e-4)


def test_a_shell_stores_spreads_over_its_elements_and_a_model_says_its_skin():
    from meshpipeline.engines.fea_view_quality import shell_fields
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [8, 0, 0], [8, 1, 0]], float)
    polys = [[0, 1, 2, 3], [1, 4, 5, 2]]
    f = shell_fields(P, [("Mid_1", polys)], {}, shell_quality={})
    ar = f["metrics"]["aspect_ratio"]["spread"]
    assert ar["n"] == 2 and ar["past"] == 1 and ar["noun"] == "element"
    assert ar["worst"][0][:3] == pytest.approx([4.5, 0.5, 0.0])
    g = shell_fields(P, [("Mid_1", polys)], {}, shell_quality={}, skin=True)
    assert g["metrics"]["aspect_ratio"]["spread"]["measured_on"] == "surface"


def test_a_models_solid_rows_carry_their_places_with_the_true_count():
    from meshpipeline.engines import solid_shape as SS
    x = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
                  [9, 0, 0], [9, 1, 0], [9, 0, 1], [9, 1, 1]], float)
    hexes = np.array([[1, 2, 3, 4, 5, 6, 7, 8], [2, 9, 10, 3, 6, 11, 12, 7]])
    model = SimpleNamespace(nodes=x, blocks=[SimpleNamespace(kind="CHEXA", body="b", conn=hexes)])
    got = SS.places(model)
    assert got["solid_aspect"]["past"] == 1
    assert got["solid_aspect"]["worst"][0][:3] == pytest.approx([5.0, 0.5, 0.5])
    assert got[SS.HEADER_KEY]["past"] == 0 and got[SS.HEADER_KEY]["worst"] == []
    rows = SS.rows(SS.measure(model))
    QS.link_rows(rows, {}, got)
    by = {r["key"]: r for r in rows}
    assert by["solid_aspect"]["past_count"] == by["solid_aspect"]["past"] == 1
    assert by["solid_aspect"]["places"]["worst"]


def test_a_row_is_linked_to_its_measure_only_at_the_same_limit():
    rows = [{"key": "fea_max_aspect_ratio", "limit": 10.0}, {"key": "fea_min_scaled_jacobian", "limit": 0.2},
            {"key": "elements_under_floor", "limit": 0}]
    metrics = {"aspect_ratio": {"limit": 8.0, "n_over": 3}, "scaled_jacobian": {"limit": 0.2, "n_over": 4}}
    assert QS.link_rows(rows, metrics) == 1
    assert "metric" not in rows[0]                       # the user's limit and the map's differ: not linked
    assert rows[1]["metric"] == "scaled_jacobian" and rows[1]["past_count"] == 4
    assert "metric" not in rows[2]


def test_a_linked_row_counts_what_the_measures_spread_counts_in_its_words():
    # ONE NUMBER: a model's skin map counts surface faces; the row linked to it says that count, in that word, never
    # the map's other count nor "elements"
    rows = [{"key": "shell_warp_deg", "limit": 10.0}]
    metrics = {"warp": {"limit": 10.0, "n_over": 9, "spread": {"past": 3, "noun": "surface face", "worst": []}}}
    assert QS.link_rows(rows, metrics) == 1
    assert (rows[0]["past_count"], rows[0]["past_noun"]) == (3, "surface face")


def test_the_chat_is_told_the_same_counts_the_screen_shows():
    v = np.concatenate([np.linspace(1.0, 4.0, 1940), [6.0, 7.0, 9.0, 12.0]])
    s = QS.spread(v, 5.0)
    fields = {"metrics": {"aspect_ratio": {"label": "aspect ratio", "limit": 5.0, "spread": s}}}
    told = QS.counts_for_chat(fields)["aspect ratio"]
    assert told["within_the_limit"] == 1940 and told["past_the_limit"] == 4 and told["of"] == 1944
    assert len(told["bars_best_to_worst"]) <= QS.CHAT_BARS
    assert sum(int(b.rsplit(": ", 1)[1]) for b in told["bars_best_to_worst"]) == 1944
    from meshpipeline.application.run_context import measured_of
    got = measured_of({"surface": {"quality_fields": fields}})
    assert got["spread_by_measure"]["aspect ratio"]["past_the_limit"] == 4



# ----------------------------------------------------------------- a limit the user typed (RESULT-4) ----

def _tet_block(n: int = 3, stretch: float = 1.0, corner: float = 0.0):
    """A block of n^3 cubes, each cut into six tetrahedra; the last layer in x stretched by `stretch`, the far corner
    pulled out by `corner` along the diagonal (a few bad elements in one place)."""
    g = np.stack(np.meshgrid(*(np.arange(n + 1.0),) * 3, indexing="ij"), -1).reshape(-1, 3)
    g[g[:, 0] == n, 0] = n - 1 + stretch
    g[-1] += corner
    at = lambda i, j, k: (i * (n + 1) + j) * (n + 1) + k  # noqa: E731
    T = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = [at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k),
                     at(i, j, k + 1), at(i + 1, j, k + 1), at(i + 1, j + 1, k + 1), at(i, j + 1, k + 1)]
                for a, b in ((1, 2), (2, 3), (3, 7), (7, 4), (4, 5), (5, 1)):
                    T.append([c[0], c[a], c[b], c[6]])
    T = np.asarray(T)
    faces = np.sort(np.concatenate([T[:, [0, 1, 2]], T[:, [0, 1, 3]], T[:, [0, 2, 3]], T[:, [1, 2, 3]]]), axis=1)
    u, cnt = np.unique(faces, axis=0, return_counts=True)
    return g, T, [("Face_1", u[cnt == 1].tolist())]


def _report_row(P, T, rid: str, measure: str, op: str, target: float) -> dict:
    """The requirement report's row for a typed limit, made the way engines/fea_requirements makes it."""
    from meshpipeline.engines import fea_requirements as FR
    mesh = SimpleNamespace(node_ids=np.arange(1, len(P) + 1), xyz=P, elements=T + 1)
    lim = {"id": rid, "measure": measure, "shape": "any", "op": op, "target": target, "share": 0.0, "outer": None}
    got = FR._limit_row(lim, FR._measures(mesh), len(T))
    from meshpipeline.engines.mesh_requirements import MEASURES, _g
    unit, name = MEASURES[measure][2], MEASURES[measure][3]
    asked = f"{name} {'under' if op == '<=' else 'over'} {_g(target)}{unit}"
    return {"id": rid, "field": f"limit:{measure}", "asked": asked, "op": op, **got}


def test_a_typed_limit_on_tetrahedra_is_counted_and_placed_at_that_limit_with_the_reports_count():
    from meshpipeline.engines.fea_view_quality import solid_fields
    P, T, patches = _tet_block(3, stretch=4.0)
    rows = [_report_row(P, T, "r1", "aspect_ratio", "<=", 2.7), _report_row(P, T, "r2", "min_angle", ">=", 30.0)]
    assert rows[0]["outside"] > 0 and rows[1]["outside"] > 0 and rows[0]["met"] is False
    f = solid_fields(P, T, patches, {"requirements": {"rows": rows}})
    ar, ang = f["asks"]["r1"], f["asks"]["r2"]
    # ONE NUMBER: the elements past the typed limit are the report's, each placed
    assert ar["spread"]["past"] == rows[0]["outside"] == len(ar["spread"]["worst"])
    assert ang["spread"]["past"] == rows[1]["outside"]
    # the map's aspect ratio reads the user's limit (fea_view_quality._solid_specs): it colours this row
    assert ar["metric"] == "aspect_ratio" and f["metrics"]["aspect_ratio"]["limit"] == 2.7 and ang["metric"] is None
    result = [{"key": "asked_r1", "op": "==", "limit": 0, "measured": rows[0]["outside"], "ok": False},
              {"key": "asked_r2", "op": "==", "limit": 0, "measured": rows[1]["outside"], "ok": False}]
    assert QS.link_rows(result, f["metrics"], None, f["asks"]) == 2
    a, b = result
    assert (a["past_count"], a["past_of"], a["metric"]) == (rows[0]["outside"], "yours", "aspect_ratio")
    assert "spread" not in a                                # the map's own line is the typed limit already
    assert b["past_count"] == rows[1]["outside"] and "metric" not in b and len(b["places"]["worst"]) == b["past_count"]
    assert b["ask"] == {"limit": 30.0, "op": ">="}
    # the chat is told the same count
    told = QS.counts_for_chat(f)
    assert told["your limit: aspect ratio under 2.7"]["past_your_limit"] == rows[0]["outside"]


def test_a_value_at_a_typed_limit_is_inside_it_in_the_report_and_on_the_screen():
    from meshpipeline.engines.mesh_requirements import limit_row, past_target
    v = np.array([1.0, 2.7, 2.7 * (1 + 1e-9), 2.7 * (1 + 1e-4), 3.0])
    assert past_target(v, "<=", 2.7).tolist() == [False, False, False, True, True]
    lim = {"measure": "aspect_ratio", "op": "<=", "target": 2.7, "share": 0.0, "outer": None}
    assert limit_row(lim, v, len(v))["outside"] == 2
    got = QS.ask_spread(v, {"id": "x", "measure": "aspect_ratio", "op": "<=", "limit": 2.7}, centres=np.zeros((5, 3)))
    assert got["spread"]["past"] == 2


def test_a_typed_limit_on_a_flow_mesh_counts_the_cells_the_report_counts(tmp_path):
    import json

    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.mesh_requirements import limit_row
    from meshpipeline.render import face_quality as FQ
    pm = tmp_path / "constant" / "polyMesh"
    write_row_of_hexes(pm, shear_last_y=SHEAR)
    figs = CM.measure(tmp_path)
    rows = []
    for rid, measure, target in (("n1", "non_orthogonality", 5.0), ("s1", "skewness", 0.05), ("a1", "aspect_ratio", 1.1)):
        lim = {"measure": measure, "op": "<=", "target": target, "share": 0.0, "outer": None}
        rows.append({"id": rid, "field": f"limit:{measure}", "asked": measure, "op": "<=",
                     **limit_row(lim, figs[measure], int(figs["n_cells"]))})
    (tmp_path / "mesh_manifest.json").write_text(json.dumps({"quality": {"requirements": {"rows": rows}}}))
    resp = {"patches": [{"name": "wall"}, {"name": "inlet"}, {"name": "outlet"}]}
    FQ.attach_quality_fields(resp, pm, non_ortho_limit=65.0)
    asks = resp["quality_fields"]["asks"]
    for r in rows:
        if not r["outside"]:
            assert r["id"] not in asks
            continue
        a = asks[r["id"]]
        assert a["spread"]["past"] == r["outside"] and a["spread"]["noun"] == "cell", (r, a["spread"])
        assert len(a["spread"]["worst"]) == r["outside"]
    no = asks["n1"]
    assert no["metric"] == "non_ortho" and no["limit"] == 5.0
    # the map's own line is 65: the row carries its own spread, drawn at 5 while it is chosen
    result = [{"key": "asked_n1", "ok": False}]
    QS.link_rows(result, resp["quality_fields"]["metrics"], None, asks)
    assert result[0]["metric"] == "non_ortho" and result[0]["spread"]["past"] == rows[0]["outside"]
