"""facet_crossing_local (CRS v5 round 2): the triangle sweep, the relation, the cause kind -> rule seed, the class
rule and the loop's row. Pure: no OCCT, no gmsh."""

from __future__ import annotations

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v5 import facet_local as FL
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5.diagnose import PRIORITY, order

T1 = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))


def test_the_sweep_counts_a_fold_a_duplicate_and_a_true_crossing_but_not_neighbours() -> None:
    flat = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.5, -1.0, 0.0))        # across the shared edge: a neighbour
    fold = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.3, 0.5, 0.0))         # same side of the shared edge: folded
    square = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0))       # a right-angle edge
    pierce = ((0.2, 0.2, -1.0), (0.2, 0.2, 1.0), (0.3, 0.25, 0.0))     # through T1, no shared node
    assert FL.self_crossings([T1, flat], [(1, 2, 3), (1, 2, 4)], [0, 0])[0] == {}
    assert FL.self_crossings([T1, square], [(1, 2, 3), (1, 2, 4)], [0, 1])[0] == {}
    assert FL.self_crossings([T1, fold], [(1, 2, 3), (1, 2, 4)], [0, 1])[0] == {(0, 1): 1}
    assert FL.self_crossings([T1, T1], [(1, 2, 3), (1, 2, 3)], [2, 1])[0] == {(1, 2): 1}
    assert FL.self_crossings([T1, pierce], [(1, 2, 3), (4, 5, 6)], [3, 3])[0] == {(3, 3): 1}
    # neither triangle on a focus owner: not counted
    assert FL.self_crossings([T1, pierce], [(1, 2, 3), (4, 5, 6)], [3, 3], focus={7})[0] == {}


def test_relation() -> None:
    kw = {"shared_edge": False, "shared_vertex": False, "gap_mm": 1.0, "tol_mm": 1e-3}
    assert FL.relation_of(4, 4, **kw) == "same_face"
    assert FL.relation_of(4, 5, **{**kw, "shared_edge": True}) == "adjacent"
    assert FL.relation_of(4, 5, **{**kw, "shared_vertex": True}) == "touching"
    assert FL.relation_of(4, 5, **{**kw, "gap_mm": 1e-4}) == "touching"
    assert FL.relation_of(4, 5, **kw) == "apart"


def test_the_cause_picks_the_rule_seed() -> None:
    h = 10.0
    cyl = {"type": "Cylinder", "closed": False, "deg_per_h": 120.0, "span_deg": 180.0, "width_mm": 8.0}
    assert FL.cause_kind({"a": "F1", "b": "F1", "relation": "same_face"}, {"F1": cyl}, h) == ("curved_face", ["F1"])
    closed = {**cyl, "closed": True}
    assert FL.cause_kind({"a": "F1", "b": "F1", "relation": "same_face"}, {"F1": closed}, h)[0] == "closed_face"
    spline = {"type": "BSplineSurface", "canonical_gap_mm": 1e-4, "width_mm": 8.0}
    assert FL.cause_kind({"a": "F1", "b": "F2", "relation": "adjacent", "edge_angle_deg": 90.0},
                         {"F1": cyl, "F2": spline}, h) == ("spline_analytic", ["F2"])
    assert FL.cause_kind({"a": "F1", "b": "F2", "relation": "adjacent", "edge_angle_deg": 2.0},
                         {"F1": cyl, "F2": cyl}, h)[0] == "near_tangent_edge"
    assert FL.cause_kind({"a": "F1", "b": "F2", "relation": "adjacent", "edge_angle_deg": 178.0}, {}, h)[0] == "knife_edge"
    strip = {"type": "Plane", "width_mm": 0.5}
    assert FL.cause_kind({"a": "F3", "b": "F3", "relation": "same_face"}, {"F3": strip}, h) == ("sliver", ["F3"])
    # a narrow CURVED face that is not long (a small hole) is curved, not a sliver
    hole = {"type": "Cylinder", "closed": True, "width_mm": 0.7, "aspect": 3.0, "deg_per_h": 900.0}
    assert FL.face_kind(hole, h) == "closed_face"
    assert FL.cause_kind({"a": "F1", "b": "F2", "relation": "touching"}, {}, h) == ("touching", ["F1", "F2"])
    assert FL.cause_kind({"a": "F4", "b": "F4", "relation": "same_face"}, {"F4": {"type": "Plane"}}, h)[0] is None
    # every kind has its row, and the row's seed is the cause's repair
    assert set(FL.KIND_REPAIRS) >= {"curved_face", "closed_face", "c1_break", "bad_param", "spline_analytic",
                                    "near_tangent_edge", "knife_edge", "sliver", "touching"}
    assert FL.KIND_REPAIRS["spline_analytic"][0] == ("to_canonical",)
    assert FL.KIND_REPAIRS["bad_param"][0] == ("reapproximate",)
    assert FL.KIND_REPAIRS["c1_break"][0] == ("split_continuity",)
    # fix G: the fine angular split leads the curvature rows, the knife cut the knife row
    assert FL.KIND_REPAIRS["near_tangent_edge"][0] == ("split_turn",)
    assert FL.KIND_REPAIRS["closed_face"][0] == FL.KIND_REPAIRS["curved_face"][0] == ("split_turn",)
    assert FL.KIND_REPAIRS["knife_edge"][:2] == (("cut_knife",), ("split_turn",))
    assert all(("defeature",) in row for row in FL.KIND_REPAIRS.values())


def _rows() -> list[dict]:
    return [{"a": "F1", "b": "F1", "relation": "same_face", "by_member": {"gmsh_prod": 9, "gmsh_default": 0}},
            {"a": "F2", "b": "F3", "relation": "adjacent", "edge_angle_deg": 90.0,
             "by_member": {"gmsh_prod": 0, "gmsh_default": 4}},
            {"a": "F5", "b": "F6", "relation": "apart", "by_member": {"gmsh_prod": 50, "gmsh_default": 50}}]


def test_the_cause_is_the_failing_members_worst_local_pair_with_measured_parameters() -> None:
    faces = {"F1": {"type": "Cylinder", "closed": False, "deg_per_h": 200.0, "span_deg": 120.0, "width_mm": 9.0},
             "F2": {"type": "BSplineSurface", "c1_breaks": 2, "c0_breaks": 0, "degree": 3, "width_mm": 9.0}}
    cause = FL.local_cause(_rows(), faces, h_mm=10.0, member="gmsh_default", diag_mm=100.0)
    assert cause is not None and cause["pair"] == ["F2", "F3"] and cause["kind"] == "c1_break"
    assert cause["aim"] == ["F2"] and cause["op_params"]["split_continuity"] == {"order": 2}
    assert cause["predicted_before"] == {"gmsh_default": 4, "gmsh_prod": 9}      # the apart pair is close_faces'
    prod = FL.local_cause(_rows(), faces, h_mm=10.0, member="gmsh_prod", diag_mm=100.0)
    assert prod is not None and prod["kind"] == "curved_face" and prod["op_params"]["split_angle"] == {"max_deg": 60.0}
    only_apart = [r for r in _rows() if r["relation"] == "apart"]
    assert FL.local_cause(only_apart, faces, h_mm=10.0, member=None, diag_mm=100.0) is None


def _mesher(cls: str | None, code: str = "overlapping_facets", **cause: object) -> Defect:
    return Defect("S@F1", "mesher", code, ("F1",), member="gmsh_default", cls=cls, cause=dict(cause), rule="r")


def test_the_class_takes_unconfirmed_crossings_only_and_keys_the_row_by_cause() -> None:
    cause = FL.local_cause(_rows(), {}, h_mm=10.0, member="gmsh_default", diag_mm=100.0)
    for taken in (_mesher("unknown", "other"), _mesher("surface_crossing", "edge_through_face"),
                  _mesher("close_faces", crossing_pairs=0), _mesher("checker_failed", "gmsh_crash")):
        got = FL.classify_local(taken, cause)
        assert got.cls == FL.CLASS and got.cause["was"] == taken.cls, taken
    for kept in (_mesher("close_faces", crossing_pairs=2), _mesher("low_quality", "low_quality"),
                 _mesher("close_faces", crossing_pairs=2, gap_mm=0.006),
                 Defect("V", "validity", "self_intersection", ("B1",), cls="overlap_self_intersection")):
        assert FL.classify_local(kept, cause) is kept
    assert FL.classify_local(_mesher("unknown", "other"), None).cls == "unknown"
    local = FL.classify_local(_mesher("unknown", "other"), cause)
    assert loop.table_key(local) == "facet_crossing_local" and local.cause["kind"] == "unexplained"
    knife = FL.classify_local(_mesher("unknown", "other"), {**cause, "kind": "knife_edge"})
    assert loop.table_key(knife) == "facet_crossing_local:knife_edge"
    assert loop.CLASS_REPAIRS[loop.table_key(knife)][0] == ("cut_knife",)
    # the class is on the list, after close_faces and before surface_crossing
    assert PRIORITY.index("close_faces") < PRIORITY.index(FL.CLASS) < PRIORITY.index("surface_crossing")
    assert [d.cls for d in order([_mesher("surface_crossing"), local])] == [FL.CLASS, "surface_crossing"]


def test_the_cause_parameters_reach_the_op() -> None:
    d = _mesher(FL.CLASS, kind="curved_face", aim=["F1"], op_params={"split_angle": {"max_deg": 45.0}})
    assert seq.params_for("split_angle", d) == (["F1"], {"max_deg": 45.0})
    assert seq.params_for("reapproximate", d)[1] == seq.DEFAULT_PARAMS["reapproximate"]


def test_split_turn_angle_is_the_sag_of_the_local_feature_and_aims_every_curved_face() -> None:
    # a tube (f = R): 28.7 deg, snapped down to 90/4; a 20 deg lens arc: half its span (two pieces at least)
    assert FL.turn_deg({"min_radius_mm": 2.83, "width_mm": 16.7}) == 22.5
    assert FL.turn_deg({"min_radius_mm": 5.61, "width_mm": 1.9, "span_deg": 20.0}) == 10.0
    assert FL.turn_deg({"type": "Plane"}) is None
    assert FL.turn_deg({"min_radius_mm": 1.0, "width_mm": 1e-6}) == FL.TURN_DEG_MIN
    rows = [{"a": "F1", "b": "F2", "relation": "adjacent", "edge_angle_deg": 1.0, "by_member": {"gmsh_default": 3}},
            {"a": "F2", "b": "F7", "relation": "adjacent", "edge_angle_deg": 60.0, "by_member": {"gmsh_default": 1}}]
    pipe = {"type": "Cylinder", "closed": False, "min_radius_mm": 2.54, "deg_per_h": 900.0, "span_deg": 180.0,
            "width_mm": 5.4}
    faces = {"F1": pipe, "F2": pipe, "F7": {**pipe, "span_deg": 90.0}}
    cause = FL.local_cause(rows, faces, h_mm=40.9, member="gmsh_default", diag_mm=400.0)
    assert cause is not None and cause["kind"] == "near_tangent_edge"
    assert cause["turn_faces"] == ["F2", "F1", "F7"] and cause["op_params"]["split_turn"] == {"max_deg": 22.5}
    assert "cut_knife" not in cause["op_params"]
    d = _mesher(FL.CLASS, **cause)
    assert seq.params_for("split_turn", d) == (["F2", "F1", "F7"], {"max_deg": 22.5})
    assert seq.params_for("split_turn", d, live={"F7"})[0] == ["F7"]      # a gone face is not aimed


def test_cut_knife_is_sized_by_the_fidelity_bound_and_half_an_element() -> None:
    rows = [{"a": "F13", "b": "F14", "relation": "adjacent", "edge_angle_deg": 179.9,
             "by_member": {"gmsh_default": 2}}]
    flat = {"type": "Plane", "width_mm": 3.0, "aspect": 5.0}
    cause = FL.local_cause(rows, {"F13": flat, "F14": flat}, h_mm=14.5, member="gmsh_default", diag_mm=145.0)
    assert cause is not None and cause["kind"] == "knife_edge" and cause["turn_faces"] == []
    assert cause["op_params"]["cut_knife"] == {"width_mm": 0.1, "max_reach_mm": 7.25}
    d = _mesher(FL.CLASS, **cause)
    assert seq.params_for("cut_knife", d) == (["F13", "F14"], {"width_mm": 0.1, "max_reach_mm": 7.25})
    assert seq.aim_reason("cut_knife", d) is None
    try:
        seq.params_for("split_turn", d)
    except seq.NoParameters:
        pass
    else:
        raise AssertionError("split_turn has no measured angle on two planes")


def test_the_new_ops_are_v5_class_only_and_bounded() -> None:
    from meshpipeline.cad.repair_v4.ops import REGISTRY
    from meshpipeline.cad.repair_v4.proposer import offered_ops

    for name in ("split_turn", "cut_knife"):
        assert getattr(REGISTRY[name], "v5_class_only", False) and name not in offered_ops()
    # below split_angle's 30 deg floor, never unbounded
    assert REGISTRY["split_turn"].params_schema["properties"]["max_deg"]["minimum"] < 30
    assert REGISTRY["cut_knife"].params_schema["properties"]["width_mm"]["maximum"] == 0.1


def test_reapproximate_is_aimed_at_the_measured_spline_faces_only() -> None:
    """Fast loop: on the wave it declined "no_valid_face" 27 of 27 times, every one reproduced on a plane or cylinder;
    the cause names the spline faces per op (`op_targets`, data), and none makes the op unaimable (no slot spent)."""
    rows = [{"a": "F1", "b": "F4", "relation": "adjacent", "edge_angle_deg": 20.0, "by_member": {"gmsh_prod": 2}}]
    faces = {"F1": {"type": "Cylinder", "width_mm": 9.0},
             "F4": {"type": "BSplineSurface", "c1_breaks": 2, "c0_breaks": 0, "degree": 2, "width_mm": 9.0}}
    cause = FL.local_cause(rows, faces, h_mm=10.0, member="gmsh_prod", diag_mm=100.0)
    assert cause is not None and cause["op_targets"]["reapproximate"] == [f for f in cause["aim"] if f == "F4"]
    d = _mesher(FL.CLASS, aim=["F1", "F4"], op_targets={"reapproximate": ["F4"]})
    assert seq.params_for("reapproximate", d)[0] == ["F4"]
    assert seq.params_for("defeature", d)[0] == ["F1", "F4"]          # every other op keeps the whole aim
    analytic = _mesher(FL.CLASS, aim=["F1"], op_targets={"reapproximate": []})
    assert seq.aim_reason("reapproximate", analytic) is not None
    assert seq.aim_reason("split_angle", analytic) is None


def test_a_touching_pair_of_curved_faces_gets_split_turn_and_a_planar_one_does_not_spend_a_slot_on_it() -> None:
    """Fast loop: most "touching" pairs on the wave were a sub-slip GAP between curved faces whose facets sag across
    it (6d1c4eab6f18: r 4.0 / 4.1 mm cylinders, 0.1 mm apart, h 21 mm), where imprint has no section to cut; the row
    offers split_turn second. A pair with no curved face names no split_turn target, so it is unaimable."""
    assert FL.KIND_REPAIRS["touching"][:2] == (("imprint_crossing",), ("split_turn",))
    rows = [{"a": "F169", "b": "F178", "relation": "touching", "gap_mm": 0.1, "by_member": {"gmsh_prod": 44}}]
    curved = {"F169": {"type": "Cylinder", "min_radius_mm": 4.0, "deg_per_h": 303.0, "span_deg": 360.0,
                       "width_mm": 1.94},
              "F178": {"type": "Cylinder", "min_radius_mm": 4.1, "deg_per_h": 296.0, "span_deg": 360.0,
                       "width_mm": 8.86}}
    cause = FL.local_cause(rows, curved, h_mm=21.0, member="gmsh_prod", diag_mm=211.0)
    assert cause is not None and cause["kind"] == "touching"
    assert sorted(cause["op_targets"]["split_turn"]) == ["F169", "F178"] == sorted(cause["turn_faces"])
    faces, params = seq.params_for("split_turn", _mesher(FL.CLASS, **cause))
    assert sorted(faces) == ["F169", "F178"] and params["max_deg"] < 30
    flat = FL.local_cause([{**rows[0], "relation": "adjacent", "edge_angle_deg": 170.0}],
                          {"F169": {"type": "Plane", "width_mm": 9.0}, "F178": {"type": "Plane", "width_mm": 9.0}},
                          h_mm=21.0, member="gmsh_prod", diag_mm=211.0)
    assert flat is not None and flat["kind"] == "knife_edge" and flat["op_targets"]["split_turn"] == []
    assert seq.aim_reason("split_turn", _mesher(FL.CLASS, **flat)) is not None
    assert seq.aim_reason("cut_knife", _mesher(FL.CLASS, **flat)) is None


def test_a_closed_face_is_split_around_at_a_quarter_and_its_whole_closed_chain_with_it() -> None:
    """f62ed385ec02 (a 6.35 mm rod bent into a loop, 4 closed B-spline faces, h 31 mm): only F1/F2/F4 crossed, so the
    straight tube F3 was left whole and gmsh_default overlapped on it; split around at 90 deg and along at the sag
    angle, all four faces, the part passed all four members (around at 22.5-45 deg gmsh_alt failed on the strips)."""
    tube = {"type": "BSplineSurface", "closed": True, "min_radius_mm": 3.175, "deg_per_h": 560.0, "width_mm": 6.0}
    rows = [{"a": "F1", "b": "F1", "relation": "same_face", "by_member": {"gmsh_default": 20}},
            {"a": "F2", "b": "F4", "relation": "apart", "by_member": {"gmsh_default": 3}},
            {"a": "F4", "b": "F4", "relation": "same_face", "by_member": {"gmsh_default": 5}}]
    faces = {"F1": tube, "F4": tube, "F3": {**tube, "chained": True}, "F9": {"type": "Plane", "chained": True}}
    cause = FL.local_cause(rows, faces, h_mm=31.0, member="gmsh_default", diag_mm=210.0)
    assert cause is not None and cause["kind"] == "closed_face"
    assert cause["turn_faces"] == ["F1", "F4", "F3"]                    # the chained tube, never the plane
    assert cause["op_params"]["split_turn"] == {"max_deg": 22.5, "closed_deg": FL.CLOSED_TURN_DEG}
    assert seq.params_for("split_turn", _mesher(FL.CLASS, **cause)) == (
        ["F1", "F4", "F3"], {"max_deg": 22.5, "closed_deg": 90.0})
    # a sliver cause on a closed micro fillet ring takes no chain (e357818b22f8: every bead of the part)
    ring = {"type": "Torus", "closed": True, "min_radius_mm": 0.01, "width_mm": 0.06, "aspect": 150.0}
    sliver = FL.local_cause([{"a": "F9", "b": "F9", "relation": "same_face", "by_member": {"gmsh_prod": 4}}],
                            {"F9": ring, "F10": {**tube, "chained": True}}, h_mm=3.4, member="gmsh_prod",
                            diag_mm=34.0)
    assert sliver is not None and sliver["kind"] == "sliver" and sliver["turn_faces"] == ["F9"]
    # a cause on open faces keeps the one angle (no chained faces ride without a closed crossed face)
    pipe = {**tube, "closed": False, "span_deg": 180.0}
    open_cause = FL.local_cause([{"a": "F1", "b": "F1", "relation": "same_face", "by_member": {"gmsh_default": 2}}],
                                {"F1": pipe, "F3": {**tube, "chained": True}}, h_mm=31.0, member="gmsh_default",
                                diag_mm=210.0)
    assert open_cause is not None and open_cause["turn_faces"] == ["F1"]
    assert "closed_deg" not in open_cause["op_params"]["split_turn"]


def test_the_closed_chain_walks_shared_edges_through_closed_faces_only() -> None:
    adj = {1: [2, 5], 2: [1, 3], 3: [2, 4], 4: [3], 5: [1, 6], 6: [5]}
    closed = {1, 2, 3, 4, 6}
    assert FL.closed_chain([1], adj.__getitem__, closed.__contains__) == [1, 2, 3, 4]   # 5 is open: 6 not reached
    assert FL.closed_chain([1], adj.__getitem__, closed.__contains__, limit=2) == [1, 2]


def test_split_turn_takes_a_closed_turn_angle() -> None:
    from meshpipeline.cad.repair_v4.ops import REGISTRY

    props = REGISTRY["split_turn"].params_schema["properties"]
    assert props["closed_deg"]["minimum"] >= 2 and props["closed_deg"]["maximum"] >= FL.CLOSED_TURN_DEG
    assert "closed_deg" not in REGISTRY["split_turn"].params_schema["required"]


_PIPE = {"type": "Cylinder", "closed": False, "min_radius_mm": 2.54, "deg_per_h": 900.0, "span_deg": 180.0,
         "width_mm": 5.4}


def _joint(a: str, b: str, member: str = "gmsh_default", n: int = 1) -> dict:
    return {"a": a, "b": b, "relation": "adjacent", "edge_angle_deg": 1.0, "by_member": {member: n}}


def test_split_turn_is_widened_to_every_crossed_curved_face_of_the_body() -> None:
    """f3819472cf82 B1: gmsh_default stops at its FIRST crossing, so 7 identical pipe joints report one site; split at
    that joint alone, the next joint failed every time (13 still_there). The body-scope measurement adds the other
    joints' curved faces (the failing member's only), the site's first, at the finest angle any needs."""
    site = FL.local_cause([_joint("F50", "F51")], {"F50": _PIPE, "F51": _PIPE}, h_mm=18.6, member="gmsh_default",
                          diag_mm=400.0)
    assert site is not None and site["turn_faces"] == ["F50", "F51"]
    body_rows = [_joint("F50", "F51"), _joint("F40", "F41"), _joint("F62", "F63"),
                 _joint("F70", "F71", member="gmsh_alt", n=5),                    # another member's: not widened to
                 {**_joint("F80", "F81"), "relation": "apart"}]                    # close_faces', not this class's
    fine = {**_PIPE, "min_radius_mm": 1.0, "width_mm": 0.2}                       # a narrow strip: a finer angle
    faces = dict.fromkeys(("F40", "F41", "F62", "F70", "F71", "F80", "F81"), _PIPE) | {"F63": fine}
    got = FL.widen_to_body(site, body_rows, faces, member="gmsh_default")
    assert got["turn_faces"][:2] == ["F50", "F51"]
    assert sorted(got["turn_faces"][2:]) == ["F40", "F41", "F62", "F63"]
    assert got["op_targets"]["split_turn"] == got["turn_faces"] and got["body_turn_faces"] == 4
    assert got["op_params"]["split_turn"]["max_deg"] == FL.turn_deg(fine) < site["op_params"]["split_turn"]["max_deg"]
    assert set(got["turn_faces"]) <= set(got["watch"])
    d = _mesher(FL.CLASS, **got)
    assert seq.params_for("split_turn", d)[0] == got["turn_faces"]
    # nothing more in the body: the cause is returned as it was
    assert FL.widen_to_body(site, [_joint("F50", "F51")], faces, member="gmsh_default") is site
    # capped at MAX_TURN_FACES (the op's schema takes at most 32)
    many = [_joint(f"F{100 + 2 * k}", f"F{101 + 2 * k}") for k in range(30)]
    wide = FL.widen_to_body(site, many, {f"F{k}": _PIPE for k in range(100, 160)}, member="gmsh_default")
    assert len(wide["turn_faces"]) == FL.MAX_TURN_FACES


def test_attach_local_measures_the_body_scope_once_the_site_names_a_turn() -> None:
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4.worker_pool import CallResult

    FL._CACHE.clear()
    payloads: list[dict] = []
    site = {"faces": {"50": _PIPE, "51": _PIPE}, "members": ["gmsh_default"], "scope": "faces",
            "pairs": [{**_joint(50, 51), "a": 50, "b": 51}]}
    body = {"faces": {"50": _PIPE, "51": _PIPE, "40": _PIPE, "41": _PIPE}, "members": ["gmsh_default"],
            "scope": "solids", "pairs": [{**_joint(50, 51), "a": 50, "b": 51}, {**_joint(40, 41), "a": 40, "b": 41}]}

    class Pool:
        def call(self, fn: str, payload: dict, *, timeout_s: float) -> CallResult:
            payloads.append(payload)
            return CallResult(ok=True, value=body if payload.get("whole_solids") else site, error=None, status="ok",
                              seconds=0.1)

    ids = {f"F{k}": "fp" for k in (40, 41, 50, 51)}
    ws = SimpleNamespace(brep_path=f"/tmp/widen-{id(payloads)}.brep", indices={f"F{k}": k for k in (40, 41, 50, 51)},
                         ids=ids, part_diag_mm=400.0)
    d = Defect("S@F50", "mesher", "overlapping_facets", ("F50",), member="gmsh_default", cls="surface_crossing",
               cause={}, rule="r")
    [got] = FL.attach_local(Pool(), ws, [d], {"S@F50": ["F50", "F51"]}, h_mm=18.6)
    assert [bool(p.get("whole_solids")) for p in payloads] == [False, True]
    assert payloads[1]["faces"] == [50, 51] and payloads[1]["max_fact_faces"] == FL.BODY_FACT_FACES
    assert got.cls == FL.CLASS and got.cause["turn_faces"] == ["F50", "F51", "F40", "F41"]
    # a body answer the kernel could not widen (the body over max_faces: scope "faces") changes nothing
    FL._CACHE.clear()
    body["scope"] = "faces"
    [same] = FL.attach_local(Pool(), ws, [d], {"S@F50": ["F50", "F51"]}, h_mm=18.6)
    assert same.cause["turn_faces"] == ["F50", "F51"]
