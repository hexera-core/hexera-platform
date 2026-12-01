"""The shared sliver ladder (CRS v5 sliver fix): ONE row for every sliver cause, sized the same way from the same
measurement whichever class found it. Pure: no OCCT, no gmsh."""

from __future__ import annotations

from meshpipeline.cad.repair_v4 import seq
from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v5 import facet_local as FL
from meshpipeline.cad.repair_v5 import loop
from meshpipeline.cad.repair_v5 import quality as QL

#: kernel index -> stable id, as `sites._reverse` gives it
REVERSE = {("F", 7): "F7", ("F", 8): "F8", ("F", 9): "F9", ("E", 21): "E21", ("E", 22): "E22", ("E", 23): "E23"}


def _sliver_row() -> dict:
    """A 4 mm x 120 mm planar strip (kernel face 7) between face 8 (continues it at 5 deg) and face 9 (90 deg),
    ends E21/E22 (4 mm), long side E23."""
    return {"face": 7, "type": "Plane", "width_mm": 4.0, "rs_width_mm": 4.2, "area_mm2": 480.0,
            "neighbours": [{"face": 8, "shared_mm": 120.0, "dihedral_deg": 5.0, "edges": [23]},
                           {"face": 9, "shared_mm": 120.0, "dihedral_deg": 90.0, "edges": [24]}],
            "short_edges": [[21, 4.0], [22, 4.0], [23, 120.0]]}


def test_every_sliver_cause_runs_the_same_ladder() -> None:
    table = loop.CLASS_REPAIRS
    assert table["low_quality:sliver"] is QL.SLIVER_LADDER
    assert table["low_quality:small_face"] is QL.SLIVER_LADDER
    assert table[f"{FL.CLASS}:sliver"] is QL.SLIVER_LADDER
    assert QL.SLIVER_LADDER[0] == ("merge_sliver",)
    # the rungs the owner asked for, each one op (no copies, no class-specific variants)
    assert {r[0] for r in QL.SLIVER_LADDER} >= {"merge_sliver", "collapse_edge", "remove_small", "defeature",
                                                "refit_cluster", "split_turn"}
    assert all(len(r) == 1 for r in QL.SLIVER_LADDER)
    # every rung can enter: the tournament admits at most MAX_ENTRANTS (Greptile: a 7th rung never ran)
    from meshpipeline.cad.repair_v5 import tournament as T

    assert len(QL.SLIVER_LADDER) <= T.MAX_ENTRANTS


def test_sliver_params_size_the_merge_the_ends_and_the_neighbour() -> None:
    got = QL.sliver_params(_sliver_row(), REVERSE, 10.0, protect=True)
    assert got["neighbour"] == "F8" and got["max_dev_mm"] == 10.0 * QL.MERGE_DEVIATION_OF_E
    assert got["feature_deg"] == QL.FEATURE_ANGLE_DEG
    assert got["ends"] == ["E21", "E22"]                      # the 120 mm side is no end
    assert got["max_length_mm"] == QL.SIZE_MARGIN * 4.0
    assert got["max_width_mm"] == QL.SIZE_MARGIN * 4.2
    # an end the reverse index cannot place is never guessed
    assert QL.sliver_params(_sliver_row(), {k: v for k, v in REVERSE.items() if k != ("E", 22)}, 10.0,
                            protect=True)["ends"] == ["E21"]


def _crossing_cause(h_mm: float = 40.0) -> dict:
    answer = {"faces": {"7": _sliver_row()},
              "pairs": [{"a": 7, "b": 8, "relation": "adjacent", "edge_angle_deg": 5.0,
                         "by_member": {"gmsh_prod": 12, "gmsh_default": 0}}]}
    rows, facts = FL.translate(answer, REVERSE, h_mm=h_mm)
    cause = FL.local_cause(rows, facts, h_mm=h_mm, member="gmsh_prod", diag_mm=500.0)
    assert cause is not None
    return cause


def test_a_crossing_at_a_sliver_carries_the_same_sizes_as_a_low_quality_sliver() -> None:
    cause = _crossing_cause()
    assert cause["kind"] == "sliver" and cause["aim"] == ["F7"]
    # the class's own sliver bound (SLIVER_OF_H x h) is the size under which the face is one
    same = QL.sliver_params(_sliver_row(), REVERSE, FL.SLIVER_OF_H * 40.0, protect=True)
    for key in ("max_dev_mm", "feature_deg", "max_width_mm", "refit_tol_mm", "neighbour", "ends", "max_length_mm"):
        assert cause[key] == same[key], key


def _defect(cause: dict, cls: str = FL.CLASS) -> Defect:
    return Defect("S@F7", "mesher", "overlapping_facets", ("F7",), member="gmsh_prod", cls=cls, cause=cause, rule="r")


def test_every_rung_is_aimed_from_the_crossing_cause() -> None:
    d = _defect(_crossing_cause())
    live = {"F7", "F8", "F9", "E21", "E22", "E23"}
    assert seq.params_for("merge_sliver", d, live=live)[0] == ["F7"]
    edges, params = seq.params_for("collapse_edge", d, live=live)
    assert edges == ["E21", "E22"] and params == {"max_length_mm": QL.SIZE_MARGIN * 4.0}
    assert seq.params_for("remove_small", d, live=live) == (["F7"], {"max_width_mm": QL.SIZE_MARGIN * 4.2})
    assert seq.params_for("refit_cluster", d, live=live)[0] == ["F7", "F8"]
    # a dead end is not aimed at
    assert seq.params_for("collapse_edge", d, live=live - {"E22"})[0] == ["E21"]


def _curved_strip_row() -> dict:
    """A 3.175 mm fillet strip (kernel face 7): a quarter cylinder 5 mm wide, 64 mm long - a sliver by width at h 40."""
    return {**_sliver_row(), "type": "Cylinder", "width_mm": 5.0, "rs_width_mm": 5.0, "aspect": 12.8,
            "min_radius_mm": 3.175, "span_deg": 90.0}


def test_split_turn_is_a_rung_aimed_only_at_a_crossing_cause_with_curved_faces() -> None:
    # a curved strip (a long fillet) the crossing class calls a sliver: split_turn is aimed at it, sized by its turn
    answer = {"faces": {"7": _curved_strip_row()},
              "pairs": [{"a": 7, "b": 8, "relation": "adjacent", "edge_angle_deg": 5.0, "by_member": {"gmsh_default": 3}}]}
    rows, facts = FL.translate(answer, REVERSE, h_mm=40.0)
    cause = FL.local_cause(rows, facts, h_mm=40.0, member="gmsh_default", diag_mm=500.0)
    assert cause is not None and cause["kind"] == "sliver" and cause["turn_faces"] == ["F7"]
    curved = _defect(cause)
    assert seq.aim_reason("split_turn", curved) is None
    faces, params = seq.params_for("split_turn", curved, live={"F7", "F8"})
    assert faces == ["F7"] and 2.0 <= params["max_deg"] <= 45.0
    # the planar strip has no turn: unaimable (no slot), not a NoParameters entrant
    assert seq.aim_reason("split_turn", _defect(_crossing_cause())) is not None
    # a low_quality sliver carries no split_turn parameters: unaimable on the shared ladder
    [fault] = QL.faults_of({"e_mm": 10.0, "narrow_faces": [_curved_strip_row()]}, REVERSE, h_mm=100.0)
    [lq] = QL.attach_quality([], [fault], {}, soft={"F7": "small_face"}, site_of=lambda d, s: None)
    assert seq.aim_reason("split_turn", lq) is not None


def test_the_cheap_local_check_runs_first_and_attach_local_reads_it_whatever_time_is_left() -> None:
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4.worker_pool import CallResult

    calls: list[str] = []
    answer = {"faces": {"7": _sliver_row()}, "members": ["gmsh_prod"],
              "pairs": [{"a": 7, "b": 8, "relation": "adjacent", "edge_angle_deg": 5.0, "by_member": {"gmsh_prod": 3}}]}

    class Pool:
        spent = False                     # after measure_first, the diagnosis share is spent: nothing else starts

        def call(self, fn: str, payload: dict, *, timeout_s: float) -> CallResult:
            calls.append(fn)
            if self.spent:
                return CallResult(ok=False, value=None, error="spent", status="timeout", seconds=0.0)
            return CallResult(ok=True, value=answer, error=None, status="ok", seconds=0.1)

    ids = {"F7": "fp", "F8": "fp", "E21": "fp", "E22": "fp"}
    ws = SimpleNamespace(brep_path=f"/tmp/cheap-first-{id(calls)}.brep", indices={"F7": 7, "F8": 8, "E21": 21,
                         "E22": 22}, ids=ids, part_diag_mm=500.0)
    mesher = Defect("S@F7", "mesher", "overlapping_facets", ("F7",), member="gmsh_prod", cls="close_faces",
                    cause={}, rule="r")
    validity = Defect("S@B1", "validity", "brep_invalid", ("B1",), cls="invalid_brep_tolerance", rule="r")
    pool = Pool()
    assert FL.measure_first(pool, ws, [mesher, validity], {"S@F7": ["F7", "F8"]}, h_mm=40.0) == 1
    pool.spent = True
    [got, _] = FL.attach_local(pool, ws, [mesher, validity], {"S@F7": ["F7", "F8"]}, h_mm=40.0)
    assert calls == ["v5_local_cross"]                  # attach_local read the cache: no second call
    assert got.cls == FL.CLASS and got.cause["kind"] == "sliver"


def test_only_faults_of_the_worst_ones_size_ride_along_on_a_low_quality_cause() -> None:
    # the shaft housing: 0.067 mm edges at the site, and a 1.13 mm one that sized the collapse to 1.19 mm
    reverse = {("E", 21): "E21", ("E", 22): "E22", ("E", 23): "E23", ("F", 7): "F7"}
    facts = {"e_mm": 4.371, "small_edges": [{"edge": 21, "length_mm": 0.0669, "faces": [7]},
                                            {"edge": 22, "length_mm": 0.0669, "faces": [7]},
                                            {"edge": 23, "length_mm": 1.1335, "faces": [7]}]}
    faults = QL.faults_of(facts, reverse, h_mm=43.71)
    d = Defect("S@F7", "mesher", "low_quality", ("F7",), member="gmsh_alt", cls=QL.LOW_QUALITY, rule="r")
    [got] = QL.attach_quality([d], faults, {}, soft={}, site_of=lambda d, s: None)
    assert got.cause["aim"] == ["E21", "E22"]
    assert got.cause["max_length_mm"] == QL.SIZE_MARGIN * 0.0669


def test_a_low_quality_sliver_fault_carries_its_ends_onto_the_defect() -> None:
    facts = {"e_mm": 10.0, "narrow_faces": [_sliver_row()]}
    [fault] = QL.faults_of(facts, REVERSE, h_mm=100.0)
    assert fault.kind == "sliver" and fault.params["ends"] == ["E21", "E22"]
    soft = QL.attach_quality([], [fault], {}, soft={"F7": "small_face"}, site_of=lambda d, s: None)
    [d] = soft
    assert d.cause["ends"] == ["E21", "E22"]
    assert seq.params_for("collapse_edge", d, live={"F7", "E21", "E22"})[0] == ["E21", "E22"]
