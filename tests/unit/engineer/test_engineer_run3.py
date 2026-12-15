# Responsibility: Verify the live run 3 fixes (15 Dec) that need no mesher: the approved plan is what gets delivered,
# a folding face group is refused before it can crash gmsh, the run box says lines and meshes as the user knows them,
# the engineer's figures for the largest element and the median shift are held to the record, the run box rounds as
# the panel does, a blade's thinnest wall reaches the parts table, "Colour by size" has each element's size, and the
# FEA check list carries no flow-only checks.
# Boundaries: engineer/session, engineer/acceptance, engines/size_claims, contracts/narration, cad/part_words,
# engines/fea_view_quality, engines/gmsh/gates, application/model_spec - hand-made records, no gmsh run.
from __future__ import annotations

import base64
from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import session as S
from meshpipeline.engines import size_claims as B

LINES = [{"id": "A1", "says": "Whole-part median about 3.13 mm (was 1.57 mm)", "kind": "asked", "target": 3.13},
         {"id": "A2", "says": "No more than 21,273 elements", "kind": "asked", "at_most": 21273},
         {"id": "N2", "says": "Smooth grading", "kind": "needed"}]


def _session(tmp_path):
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s.t = {"mode": "turn", "words": "", "phase": "working", "messages": [], "number_refusals": 0, "lines": LINES,
           "builds": [], "best": None, "best_scores": None}
    return s


# -------------------------------------------------------------------------------------- the approved plan wins
def test_between_two_passing_builds_the_one_nearer_the_ask_is_delivered():
    # live plate: the plan said 2x coarser (3.13 mm); b3 came out 2.352 (1.5x), the rebuild b4 2.474 - b3 stayed
    assert ACC.nearer_the_ask(LINES, {"A1": 3.05}, {"A1": 2.352})
    assert not ACC.nearer_the_ask(LINES, {"A1": 2.36}, {"A1": 2.352})       # within the margin: no churn
    assert not ACC.nearer_the_ask(LINES, {}, {"A1": 2.352})                 # nothing measured: never replaces


def test_a_rebuild_that_fails_a_line_never_replaces_a_passing_best(tmp_path):
    s = _session(tmp_path)
    s.s["builds"]["b3"] = {"measured": {"A1": 2.352}}
    s.t.update(best="b3", best_scores={"A1": 0.0})
    assert s._nearer_plan({"A1": 0.0}, {"A1": 3.0})
    assert not s._nearer_plan({"A1": 0.4}, {"A1": 3.0})


# ------------------------------------------------------------------------------------ a group that folds over
def test_a_face_group_whose_faces_face_opposite_ways_is_refused(tmp_path):
    s = _session(tmp_path)
    faces = [{"id": "F27", "outward_normal": [0.0, 0.0, 1.0]}, {"id": "F28", "outward_normal": [0.0, 0.33, -0.94]},
             {"id": "F31", "outward_normal": [1.0, 0.0, 0.0]}]
    s._ensure_scene = lambda: SimpleNamespace(facts={"faces": faces})
    got = s._t_set_mesh_faces_as_one({"faces": ["F27", "F28", "F31"]}, S.TurnOutcome())
    assert "face opposite ways" in got["refused"] and "F27 and F28" in got["refused"]
    assert s._folded(["F27", "F31"]) == ""                                  # a sliver with ONE neighbour is fine


# ---------------------------------------------------------------------------------------- the run box's words
def test_a_rebuild_reason_says_the_line_never_its_id_and_ends_where_a_clause_does():
    said = B.short_reason(B.ids_as_words("Every line passes, but A1 only just does: the median is 2.352 mm against "
                                         "a bar of 2.35-3.91 and a target of 3.13", LINES))
    assert said == "every line passes, but “whole-part median about 3.13 mm” only just does", said
    assert "A1" not in B.ids_as_words("A1: the body is 3.884 mm; N2 is fine", LINES)
    assert B.ids_as_words("A10 stays", LINES) == "A10 stays"                # only whole ids


def test_the_mesh_being_built_is_numbered_as_the_user_will_know_it(tmp_path):
    s = _session(tmp_path)
    s.s["turns"] = [{"delivered": "b2"}, {}, {"delivered": "b3"}, {"delivered": "b5"}]
    s.s["next_build"] = 8
    s.t.update(builds=[], rebuild_why="")
    assert s.doing_words("build") == "Building mesh 4…"                     # never "mesh 8"
    s.t.update(builds=["b8"], rebuild_why="the holes are too coarse")
    assert s.doing_words("build") == "Building mesh 4 again: the holes are too coarse"


# --------------------------------------------------------------------------------- figures held to the record
def test_the_largest_element_is_the_measured_max_never_the_p90():
    said = "The largest elements, in the thicker hub and blade middles, are about 0.919 mm."
    assert "measures 1.365 mm" in B.extreme_misses(said, size_min=0.039, size_max=1.365)[0]
    assert not B.extreme_misses("The largest element is 1.37 mm.", size_min=0.039, size_max=1.365)
    assert not B.extreme_misses("The largest elements on the holes are 0.6 mm.", size_min=0.039, size_max=1.365)


def test_a_mesh_number_past_what_the_user_was_given_is_sent_back(tmp_path):
    s = _session(tmp_path)
    s.t["mode"] = "talk"
    s.s["turns"] = [{"delivered": "b2"}, {"delivered": "b3"}, {"delivered": "b5"}, {"delivered": "b8"}]
    s.s["builds"]["b8"] = {"numbers": {"size_mm": {"min": 0.5, "max": 3.0}}}
    s.s["delivered"] = "b8"
    refused, _m = s._claims("It looks like mesh 8, the 39,843-element mesh.", "b8")
    assert "no mesh 8" in refused["refused"]
    assert s._claims("It looks like mesh 4.", "b8") == (None, "It looks like mesh 4.")
    s.t["number_refusals"] = S.NUMBER_REFUSALS
    assert s._claims("It looks like b8.", "b8")[1] == "It looks like mesh 4."   # a build id said as the user's


def test_a_big_median_move_is_handed_to_the_report(tmp_path):
    s = _session(tmp_path)
    s.s["builds"]["b2"] = {"numbers": {"size_mm": {"median": 2.35}}}
    s.s["builds"]["b3"] = {"numbers": {"size_mm": {"median": 1.433}}}
    s.s["delivered"] = "b2"
    assert "from 2.35 mm to 1.433 mm" in s._delivering("b3")["say_this_too"]
    s.s["builds"]["b3"]["numbers"]["size_mm"]["median"] = 2.2
    assert "say_this_too" not in s._delivering("b3")


def test_the_run_box_rounds_as_the_panel_does():
    from meshpipeline.contracts.narration import three_figures
    assert [three_figures(v) for v in (0.2452, 0.1181, 1.065, 0.1)] == ["0.245", "0.118", "1.07", "0.1"]


# --------------------------------------------------------------------------------------- the panel's readings
def test_a_blades_median_wall_is_the_parts_thinnest():
    from meshpipeline.cad.part_words import part_table
    record = {"part_bases": [{"id": "Part_1"}],
              "faces": {"Face_2": {"thickness_wall_mm": 3.171, "thickness_min_mm": 3.171}, "Face_28": {}},
              "thickness": {"min_mm": 3.171, "face": "Face_2", "tapered": {"min_mm": 0.307, "face": "Face_28"}}}
    surface = SimpleNamespace(names=[], label=[], tris=[], xyz=[])
    assert part_table(record, surface)[0]["thinnest_wall_mm"] == 0.307


def test_the_measurements_version_moved_with_the_blade_reading():
    # a measurement kept under 7 had no blade reading and was reused for the same file (live run 3)
    from meshpipeline.cad.fea_measure import VERSION
    assert VERSION >= 8


def test_colour_by_size_has_each_elements_size_on_the_faces_and_inside():
    from meshpipeline.engines.fea_view_quality import solid_fields
    P = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0], [0, 0, 2], [2, 2, 2]], dtype=float)
    T = np.array([[0, 1, 2, 3], [1, 2, 3, 4]])
    skin = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 4], [1, 4, 3], [2, 3, 4]]
    keep: dict = {}
    got = solid_fields(P, T, [("Face_1", skin)], {}, keep=keep)
    edges = [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]
    want = [np.mean([np.linalg.norm(P[t[a]] - P[t[b]]) for a, b in edges]) for t in T]
    assert np.allclose(keep["values"]["size"], want, rtol=1e-6)
    assert np.allclose([got["element_size"]["min"], got["element_size"]["max"]], [min(want), max(want)], rtol=1e-6)
    face = np.frombuffer(base64.b64decode(got["patches"]["Face_1"]["size_b64"]), dtype="<f4")
    assert len(face) == len(skin) and all(np.isclose(want, v, rtol=1e-6).any() for v in face)


# ------------------------------------------------------------------------------------- the FEA check list
def test_the_flow_only_checks_are_marked_so_a_structural_run_never_lists_them():
    from meshpipeline.engines.gmsh.gates import GMSH_GATES
    flow = {g.key for g in GMSH_GATES if g.flow_only}
    assert flow == {"resolution_floor", "port_areas"}
    assert not any(g.flow_only for g in GMSH_GATES if "flow" not in g.proves and "inlet" not in g.proves)


def test_the_engineers_panel_never_says_not_found_yet():
    from meshpipeline.application.model_spec import without_verdicts
    got = without_verdicts({"rows": [{"name": "Not found yet: blade edges and tips", "status": "next_best"}]})
    assert got["rows"][0]["name"] == "Blade edges and tips"
