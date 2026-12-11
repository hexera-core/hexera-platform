# Responsibility: NOTE-39 / NOTE-40 - a body the user set solid beside the shells is joined where it sits on a
# shell's face, and each body's treatment is a promise judged on the delivered mesh (H02, 11 Dec).
# Boundaries: synthetic meshes and records only (no CAD file, no mesher, no customer file).
# Collaborates with: engines/mixed_mesh.face_join, engines/promises (treatment_rows, check_shell, settle_shell),
# application/model_spec.for_shell_run.
"""A BLOCK SET SOLID ON A SHELLED BASE PLATE: TIED THERE, AND EACH PART'S TREATMENT SAID."""
from __future__ import annotations

import json

import numpy as np

from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts.user_notes import read_remarks
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import mixed_mesh as mm
from meshpipeline.engines import promises as PK
from meshpipeline.engines.shell_mesh import ShellMesh

_EDGES = ((0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3))     # solver order of the midpoints 4..9


def _plate(n: int = 4, size: float = 20.0, wall: float = 2.0) -> ShellMesh:
    """A flat shell, n x n quads over [0, size]^2 at z = 0 (the plate's mid-surface), one body Part_1."""
    xs = np.linspace(0.0, size, n + 1)
    xyz = np.array([[x, y, 0.0] for y in xs for x in xs])
    quads = np.array([[j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i]
                      for j in range(n) for i in range(n)], dtype=np.int64)
    k = len(quads)
    return ShellMesh(xyz=xyz, quads=quads, trias=np.zeros((0, 3), dtype=np.int64), wall=np.full(k, wall),
                     mid=["Mid_1"] * k, part=["Part_1"] * k)


def _cube(lo, side: float) -> mm.SolidPart:
    """A cube of 6 ten-node tetrahedra (Kuhn's split), 1-based ids."""
    lo = np.asarray(lo, dtype=float)
    corners = [lo + side * np.array([(c >> 0) & 1, (c >> 1) & 1, (c >> 2) & 1], dtype=float) for c in range(8)]
    tets4 = [(0, 1, 3, 7), (0, 1, 5, 7), (0, 2, 3, 7), (0, 2, 6, 7), (0, 4, 5, 7), (0, 4, 6, 7)]
    xyz = list(corners)
    mid: dict[tuple[int, int], int] = {}
    tets = []
    for t in tets4:
        row = [v + 1 for v in t]
        for a, b in _EDGES:
            key = (min(t[a], t[b]), max(t[a], t[b]))
            if key not in mid:
                xyz.append(0.5 * (corners[key[0]] + corners[key[1]]))
                mid[key] = len(xyz)
            row.append(mid[key])
        tets.append(row)
    return mm.SolidPart(xyz=np.array(xyz), tets=np.array(tets, dtype=np.int64))


def _mixed(solid: mm.SolidPart) -> mm.MixedMesh:
    return mm.MixedMesh(shell=_plate(), solid=solid, part="Part_2", ties=[], links=[], n_overlap=0)


# ------------------------------------------------------------------ NOTE-39: the face join ------------------------
def test_a_block_on_a_shelled_plate_is_tied_where_it_sits():
    joined = _mixed(_cube([5.0, 5.0, 1.0], 10.0))         # its bottom on the plate's top face (half the 2 mm wall up)
    tied = mm.face_join(joined)
    # the bottom face's 4 corners and the midpoints of its 4 sides and its diagonal: each rides on the plate
    assert tied == {"Part_2": 9}
    assert len(joined.ties) == 27 and mm.ties_by_body(joined) == {"Part_2": 27}
    base = len(joined.shell.xyz)
    for t in joined.ties:
        assert t.node > base                                # the solid's node is the dependent side
        moved = sum(c for n, d, c in t.terms if d == t.dof)
        assert abs(moved - 1.0) < 1e-9                      # a rigid move of the plate moves it the same
    # the 1 mm lever from the mid-surface: u_x picks up theta_y x 1 mm
    tx = next(t for t in joined.ties if t.dof == 1)
    lever = sum(c for n, d, c in tx.terms if d == 5)
    assert abs(lever - 1.0) < 1e-9


def test_a_block_clear_of_the_plate_is_not_tied():
    joined = _mixed(_cube([5.0, 5.0, 4.0], 10.0))          # 3 mm above the plate's top face
    assert mm.face_join(joined) == {} and joined.ties == []


def test_a_body_not_allowed_and_a_node_already_tied_are_left_alone():
    joined = _mixed(_cube([5.0, 5.0, 1.0], 10.0))
    assert mm.face_join(joined, allowed=["Part_9"]) == {}
    first = mm.face_join(joined)
    again = mm.face_join(joined)                            # every node on the face is in a tie now
    assert first == {"Part_2": 9} and again == {}


# ------------------------------------------------------------------ NOTE-40: the per-part rows --------------------
_NAMES = ["Bottom_Plate", "Y_Panel", "mY_Panel", "Z_Panel", "mZ_Panel", "Block"]


def _spec(solid=("Part_6",), shell=None) -> dict:
    ids = [f"Part_{k}" for k in range(1, 7)]
    shell = [i for i in ids if i not in solid] if shell is None else shell
    return {"bodies": {i: {"name": n, **({"treatment": "solid"} if i in solid else
                                        {"treatment": "shell"} if i in shell else {})}
                       for i, n in zip(ids, _NAMES, strict=True)}}


def _rec(**over) -> dict:
    faces = [{"name": f"Mid_{k}", "part": f"Part_{k}", "elements": 100 * k} for k in range(1, 6)]
    faces.append({"name": "Solid", "part": "Part_6", "elements": 100, "solid": True})
    rec = {"made": True, "faces": faces, "treatments": {"shell": [f"Part_{k}" for k in range(1, 6)],
                                                        "solid": ["Part_6"], "out": []},
           "kept_solid": {"bodies": ["Part_6"], "counts": {"solid_elements": 100}},
           "ties_by_body": {"Part_6": 111}, "spec_told": []}
    rec.update(over)
    return rec


def test_each_part_set_by_the_user_has_its_row_judged_on_the_delivered_mesh():
    rows = PK.treatment_rows(_spec(), _rec())
    by = {r["body"]: r for r in rows}
    assert len(rows) == 6 and all(MR.bucket(r) == MR.MET for r in rows)
    assert MR.line(by["Part_6"]) == ("Mesh Block as a solid: met - a solid, 100 10-node tetrahedra, tied to the "
                                     "shells (111 ties).")
    assert MR.line(by["Part_1"]) == "Mesh Bottom_Plate as a shell: met - a shell, 100 plate elements."
    assert MR.asks_tally({"rows": rows}) == {"total": 6, "missed": 0}


def test_a_solid_not_tied_a_shell_kept_solid_and_a_missing_part_are_each_said():
    rows = PK.treatment_rows(_spec(), _rec(not_joined=["Part_6"], ties_by_body={"Part_6": 0}))
    block = next(r for r in rows if r["body"] == "Part_6")
    assert MR.bucket(block) == MR.DIFFERENTLY and "not tied to the shells" in MR.line(block)
    assert MR.told_status(block)[1] == "Met differently"           # the result's table, never "Applied (a setting)"
    # a part asked as a shell with no plate in it: kept solid, the next best, said why
    rec = _rec(kept_solid={"bodies": ["Part_5", "Part_6"], "counts": {"solid_elements": 300}},
               faces=[f for f in _rec()["faces"] if f["part"] != "Part_5"])
    p5 = next(r for r in PK.treatment_rows(_spec(), rec) if r["body"] == "Part_5")
    assert MR.bucket(p5) == MR.DIFFERENTLY and "no plate in it" in MR.line(p5)
    # the block that could not be meshed as a solid: a shell with the rest, said
    rec = _rec(kept_solid={}, spec_told=["Block could not be meshed as a solid (x); it is meshed as a shell."],
               faces=[*_rec()["faces"][:5], {"name": "Mid_20", "part": "Part_6", "elements": 40}])
    b = next(r for r in PK.treatment_rows(_spec(), rec) if r["body"] == "Part_6")
    assert MR.bucket(b) == MR.DIFFERENTLY and "could not be meshed as a solid" in MR.line(b)
    # a part in no element at all: not met
    rec = _rec(faces=[f for f in _rec()["faces"] if f["part"] != "Part_2"])
    p2 = next(r for r in PK.treatment_rows(_spec(), rec) if r["body"] == "Part_2")
    assert MR.bucket(p2) == MR.NOT_MET


def test_the_reverse_ask_one_shell_the_rest_solid_is_judged_the_same_way():
    spec = _spec(solid=("Part_1", "Part_2", "Part_3", "Part_4", "Part_5"), shell=["Part_6"])
    faces = [{"name": "Mid_1", "part": "Part_6", "elements": 50},
             {"name": "Solid", "part": "Part_1", "elements": 900, "solid": True}]
    rec = {"made": True, "faces": faces, "kept_solid": {"bodies": [f"Part_{k}" for k in range(1, 6)],
                                                        "counts": {"solid_elements": 900}},
           "ties_by_body": {f"Part_{k}": 9 for k in range(1, 6)}}
    rows = PK.treatment_rows(spec, rec)
    assert all(MR.bucket(r) == MR.MET for r in rows) and len(rows) == 6
    assert "across the solid parts" in MR.line(rows[0])


def test_the_check_before_meshing_and_the_verdict_after(tmp_path):
    state = {"model_spec": _spec(), "user_notes": []}
    checked = PK.check_shell(tmp_path, state, route="shell")
    assert {r["outcome"] for r in checked if r["kind"] == "treatment"} == {PK.AFTER}
    rec = _rec()
    rows = PK.settle_shell(tmp_path, state["model_spec"], rec)
    assert len(rows) == 6 and len(rec["requirements"]["rows"]) == 6
    kept = PK.read(tmp_path)
    assert {r["outcome"] for r in kept["results"] if r["kind"] == "treatment"} == {PK.MET}
    said = json.dumps(read_remarks(tmp_path))
    assert "Mesh Block as a solid: met" in said and "Mesh mY_Panel as a shell: met" in said


def test_a_part_that_is_not_in_the_mesh_is_settled_not_met(tmp_path):
    state = {"model_spec": _spec(), "user_notes": []}
    PK.check_shell(tmp_path, state, route="shell")
    rec = _rec(faces=[f for f in _rec()["faces"] if f["part"] != "Part_6"], kept_solid={})
    PK.settle_shell(tmp_path, state["model_spec"], rec)
    outcomes = {r["told_as"]: r["outcome"] for r in PK.read(tmp_path)["results"] if r["kind"] == "treatment"}
    assert outcomes["solid on Block"] == PK.NOT_MET
    assert MR.asks_tally(rec["requirements"]) == {"total": 6, "missed": 1}


# ------------------------------------------------------------------ the shell run keeps a "solid" the user said ---
def test_a_shell_run_keeps_the_one_body_said_solid_when_the_rest_are_said_nothing_of():
    spec = {"bodies": {"Part_6": {"name": "Block", "treatment": "solid"}}}
    ids = [f"Part_{k}" for k in range(1, 7)]
    assert SPEC.for_shell_run(spec, ids)["bodies"]["Part_6"]["treatment"] == "solid"
    # every body read solid while the words asked a shell: the old rule (the shell of every body that can be one)
    every = {"bodies": {i: {"treatment": "solid"} for i in ids}}
    assert SPEC.for_shell_run(every, ids)["bodies"]["Part_6"].get("treatment") is None
