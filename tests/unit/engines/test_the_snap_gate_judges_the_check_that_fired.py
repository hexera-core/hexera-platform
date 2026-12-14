# Responsibility: The snap gate judges the check snappyHexMesh actually reported, and refuses a count it cannot attribute.
# Owns: native.faces_in_error, the breakdown keys on native.snappy_verdict, and gates.gate_snap's rule and its sentence.
# Boundaries: text and dicts in, verdicts out. No OpenFOAM runs here and no customer log is committed - only the blocks quoted below.
"""A caption is not a diagnosis, and this gate was reading the caption.

MEASURED, job 743e489f-fd5e-494f-91d7-6e78ec0a1ecb, 2026-12-14, the real Corintis cold plate. The
body-fitted chain ran 8,311.8 s, delivered 69,313,632 cells in two regions, `rc 0`,
`mesh_ok True`, `Mesh OK.` from checkMesh on BOTH regions - and the roster said

    [MESH] FAIL  snap: the snap finished with 4,381,369 illegal face(s), which it reports itself
    and which no later stage removes

and the pipeline went to attempt 2 of 5, which is another 2.4 h of VM time on an identical mesh.
snappy's own breakdown, printed immediately above the caption it was judged on, says what those
4,381,369 are: 4,373,065 faces whose neighbour cells differ in volume by more than 100x, 8,304
faces whose interpolation weight is under 0.02, and ZERO in each of the other seven checks -
including `face pyramid volume`, which is the inverted-cell test and the only class in the
caption's own words that a solver cannot integrate over. The same block, every sub-count
identical, is printed at line 148 for the mesh handed TO snappy, so the snap neither created nor
removed one of them.

THE SENTENCE WAS WRONG IN TWO WAYS AT ONCE: it credited the snap with a count that predates it,
and the three conditions its words name accounted for none of it.

WHAT THESE TESTS HOLD. That the breakdown is read off the LAST block and not the first; that it
SUMS to the caption and that a sum which does not match is refused unattributed rather than
judged; that an inverted cell is refused whatever else is zero and cannot be deferred by editing a
list; that a count with no breakdown at all - the `illegal=7431` the gate's docstring was built on
- is still refused; and that a stage which DIED is still not a clean verdict.

THE REAL LOG IS QUOTED, NOT COMMITTED. `REAL_743E489F` below is the two `Checking faces in error`
blocks and the three lines that carry the totals, copied byte for byte out of
`log.snappyHexMesh` in that job's workspace. The rest of its 1,310 lines is a customer's geometry.

THE bf2 FIGURES ARE QUOTED FROM THE RECORD, not re-read: that run is from 2026-12-06 and its log is
not on this box, so `BF2_VERDICT` is the breakdown as recorded (N = 47,341; non-orthogonality
47,192; tet quality 113; concavity 28; determinant 6; face twist 2; pyramid volume 0) in the shape
the reader produces, and nothing here claims to have parsed it.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.bodyfit import gates, native
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages

MM = 1e-3
UM = 1e-6
#: The real plate's boxes, as the sibling verdict suite carries them: only `native.stages`
#: needs them here, to read this route's checkMesh argv off the chain itself.
_PLATE = Box("plate", (0.0, 20.1102 * MM, 0.0), (177.5 * MM, 61.9462 * MM, 101.0 * MM))
_FIN = Box("fin_field", (0.0, 21.610162 * MM, 0.0), (57.71 * MM, 23.11 * MM, 50.01 * MM))


def _PLAN():
    return plan_for_passages(_PLATE, _FIN, 100.63 * UM, 1.4998 * MM)

# --------------------------------------------------------------- the real customer's blocks ----
#: Job 743e489f, line 137 onwards: the mesh snappy was HANDED, with its own total.
_INITIAL_BLOCK = """Checking initial mesh ...
Checking faces in error :
    non-orthogonality > 75  degrees                        : 0
    faces with face pyramid volume < 1.06e-17                 : 0
    faces with face-decomposition tet quality < 1e-15      : 0
    faces with concavity > 80  degrees                     : 0
    faces with skewness > 4   (internal) or 20  (boundary) : 0
    faces with interpolation weights (0..1)  < 0.02        : 8304
    faces with volume ratio of neighbour cells < 0.01      : 4373065
    faces with face twist < 0.02                           : 0
    faces on cells with determinant < 0.001                : 0
Detected 4381369 illegal faces (concave, zero area or negative cell pyramid volume)
Checked initial mesh in = 22.48 s
"""

#: The same job, line 1295 onwards: the mesh it WROTE, and the caption the gate used to judge.
_FINAL_BLOCK = """Snapped mesh : cells:69313632  faces:212270708  points:73652256  unbalance:0.00998903072919
Writing mesh to time constant
Mesh snapped in = 1089.99 s.
Checking final mesh ...
Checking faces in error :
    non-orthogonality > 75  degrees                        : 0
    faces with face pyramid volume < 1.06e-17                 : 0
    faces with face-decomposition tet quality < 1e-15      : 0
    faces with concavity > 80  degrees                     : 0
    faces with skewness > 4   (internal) or 20  (boundary) : 0
    faces with interpolation weights (0..1)  < 0.02        : 8304
    faces with volume ratio of neighbour cells < 0.01      : 4373065
    faces with face twist < 0.02                           : 0
    faces on cells with determinant < 0.001                : 0
Finished meshing with 4381369 illegal faces (concave, zero area or negative cell pyramid volume)
Finished meshing in = 1185.12 s.
End
"""

REAL_743E489F = _INITIAL_BLOCK + "\n" + _FINAL_BLOCK

#: 7,431 illegal faces and no breakdown anywhere - the shape `gate_snap`'s docstring was tightened
#: on, carried here in the same wording as the sibling suite's `SNAP_ILLEGAL`.
SNAP_7431 = """Initial mesh : cells:59058510
Snapped mesh : cells:59058510
Finished meshing with 7431 illegal faces
End
"""

#: bf2, 2026-12-06, quoted from the record rather than parsed. See this module's docstring.
BF2_VERDICT = {
    "finished": True, "illegal": 47_341, "snapped_cells": 59_058_510,
    "faces_in_error": {"non_orthogonality": 47_192, "tet_quality": 113, "concavity": 28,
                       "determinant": 6, "face_twist": 2, "face_pyramid_volume": 0,
                       "skewness": 0, "interpolation_weights": 0, "volume_ratio": 0},
    "faces_in_error_unnamed": {}, "faces_in_error_sum": 47_341, "faces_in_error_why": "",
    "illegal_before_snap": None, "why": "",
}


def _block(rows: str, *, head: str = "Checking final mesh ...", total: str) -> str:
    """A snappy tail: the block's rows as given, then the caption that totals them."""
    return f"Snapped mesh : cells:1000\n{head}\nChecking faces in error :\n{rows}{total}\nEnd\n"


_ALL_ZERO_ROWS = """    non-orthogonality > 75  degrees                        : 0
    faces with face pyramid volume < 1.06e-17                 : 0
    faces with face-decomposition tet quality < 1e-15      : 0
    faces with concavity > 80  degrees                     : 0
    faces with skewness > 4   (internal) or 20  (boundary) : 0
    faces with interpolation weights (0..1)  < 0.02        : 0
    faces with volume ratio of neighbour cells < 0.01      : 0
    faces with face twist < 0.02                           : 0
    faces on cells with determinant < 0.001                : 0
"""


def _rows_with(**counts: int) -> str:
    """The nine rows with the named checks set, in snappy's own wording, everything else zero."""
    spell = {
        "non_orthogonality": "non-orthogonality > 75  degrees                       ",
        "face_pyramid_volume": "faces with face pyramid volume < 1.06e-17                ",
        "tet_quality": "faces with face-decomposition tet quality < 1e-15     ",
        "concavity": "faces with concavity > 80  degrees                    ",
        "skewness": "faces with skewness > 4   (internal) or 20  (boundary)",
        "interpolation_weights": "faces with interpolation weights (0..1)  < 0.02       ",
        "volume_ratio": "faces with volume ratio of neighbour cells < 0.01     ",
        "face_twist": "faces with face twist < 0.02                          ",
        "determinant": "faces on cells with determinant < 0.001               ",
    }
    return "".join(f"    {label} : {counts.get(key, 0)}\n" for key, label in spell.items())


# ------------------------------------------------------------------------ reading the block ----
def test_the_real_customer_log_reads_as_nine_checks_that_sum_to_its_caption():
    """The breakdown is the diagnosis and the caption is a lossy summary of it.

    Every figure here is job 743e489f's own. The sum is the evidence that this reader saw what
    snappy printed rather than a subset of it: 8,304 + 4,373,065 = 4,381,369 exactly.
    """
    v = native.snappy_verdict(REAL_743E489F)
    assert v["illegal"] == 4_381_369, "the caption's own total, read exactly as it always was"
    assert v["snapped_cells"] == 69_313_632
    assert v["faces_in_error"] == {
        "non_orthogonality": 0, "face_pyramid_volume": 0, "tet_quality": 0, "concavity": 0,
        "skewness": 0, "interpolation_weights": 8_304, "volume_ratio": 4_373_065,
        "face_twist": 0, "determinant": 0}
    assert v["faces_in_error_unnamed"] == {}, "every row of this block has a name in the table"
    assert v["faces_in_error_sum"] == v["illegal"], "a block that does not sum was parsed wrong"
    assert v["illegal_before_snap"] == 4_381_369, (
        "the same count was reported for the mesh handed TO the snap, which is why 'the snap "
        "finished with N' credited the wrong stage")


def test_the_final_block_is_what_is_read_and_not_the_initial_one():
    """snappy prints the block 20 times on this part. Only the last describes the written mesh.

    Built so the two differ: the initial mesh carries three faces in the INVERTED-CELL test and
    the final one carries none. A reader that took the first block would refuse this mesh on
    faces that no longer exist, and its sum would not match the caption either.
    """
    log = (_block(_rows_with(face_pyramid_volume=3, volume_ratio=9),
                  head="Checking initial mesh ...",
                  total="Detected 12 illegal faces (concave, zero area or negative cell pyramid "
                        "volume)")
           + _block(_rows_with(volume_ratio=9),
                    total="Finished meshing with 9 illegal faces (concave, zero area or negative "
                          "cell pyramid volume)"))
    v = native.snappy_verdict(log)
    assert v["illegal"] == 9 and v["faces_in_error_sum"] == 9
    assert v["faces_in_error"]["face_pyramid_volume"] == 0, (
        "the initial mesh's three inverted faces are not the written mesh's")
    assert v["illegal_before_snap"] == 12, "the handover count is the initial mesh's own total"
    assert gates.gate_snap(v).passed is True


def test_an_unnamed_check_is_counted_in_the_sum_and_never_deferred():
    """A row this table cannot name is a check nobody has decided about.

    Dropping it would make the sum disagree with the caption, which is the one signal that says
    this reader did not see everything snappy printed; keeping it and deferring it would wave
    through a check that has never been judged at all.
    """
    log = _block(_rows_with(interpolation_weights=8304)
                 + "    faces with hypothetical new check < 0.5                : 3\n",
                 total="Finished meshing with 8307 illegal faces")
    v = native.snappy_verdict(log)
    assert v["faces_in_error_unnamed"] == {"faces with hypothetical new check < 0.5": 3}
    assert v["faces_in_error_sum"] == 8_307 == v["illegal"]
    out = gates.gate_snap(v)
    assert out.passed is False
    assert "hypothetical new check" in out.why, (
        f"an unnamed check must be named in the refusal, not folded into a total:\n{out.why}")


def test_a_caption_with_no_breakdown_at_all_reads_as_no_breakdown():
    """`illegal=7431` has a caption and nothing else. The reader says so instead of guessing."""
    v = native.snappy_verdict(SNAP_7431)
    assert v["illegal"] == 7_431
    assert v["faces_in_error"] is None and v["faces_in_error_sum"] is None
    assert "no per-check breakdown" in v["faces_in_error_why"]


# ------------------------------------------------------------------------------- the rule ------
def test_the_mesh_the_customer_waited_8311_seconds_for_is_not_refused_on_a_bar_checkmesh_passes():
    """Job 743e489f, through the reader and the gate, as the chain runs them.

    Both flagged checks are `meshQualityControls` conditioning bars that
    `engines/openfoam_criteria` declares `gating=False`, and the same mesh's checkMesh says
    `Mesh OK.` in both regions. The old verdict cost 2.4 h of VM time on an identical rebuild.
    """
    out = gates.gate_snap(native.snappy_verdict(REAL_743E489F))
    assert out.passed is True, f"the delivered plate is refused again:\n{out.why}"
    assert "4,373,065" in out.why and "volume ratio" in out.why, (
        f"a verdict on this mesh has to name the check that fired:\n{out.why}")
    assert "8,304" in out.why and "interpolation weights" in out.why
    assert "face pyramid volume" in out.why, (
        "the inverted-cell test being zero is the reason this is a pass, so it is said")
    assert "the snap finished with" not in out.why, (
        f"the count predates the snap, so the sentence may not credit it:\n{out.why}")
    assert "neither created nor removed" in out.why


def test_an_inverted_cell_is_refused_however_clean_the_rest_of_the_block_is():
    """One face in the pyramid-volume test refuses the mesh. This is the floor of the rule.

    `face pyramid volume` is the negative/zero cell pyramid test - `openfoam_criteria`'s
    FATAL_TOPOLOGY, gating=True, "No solver or scheme can integrate over them".
    """
    v = native.snappy_verdict(_block(_rows_with(face_pyramid_volume=1),
                                     total="Finished meshing with 1 illegal faces"))
    out = gates.gate_snap(v)
    assert out.passed is False
    assert "inverted-cell test" in out.why and "face pyramid volume" in out.why, (
        f"the refusal must name the check that fired:\n{out.why}")


def test_the_inverted_cell_class_cannot_be_deferred_by_editing_the_deferred_list(monkeypatch):
    """The one thing this change must never become is "ignore illegal faces".

    `_snap_blockers` SUBTRACTS `SNAP_FATAL_CHECKS` from the deferred set rather than consulting
    the lists in order, so the edit that would otherwise wave an inverted cell through - adding
    its key to the deferred tuple - does not.
    """
    monkeypatch.setattr(gates, "SNAP_DEFERRED_CHECKS",
                        (*gates.SNAP_DEFERRED_CHECKS, "face_pyramid_volume", "tet_quality"))
    v = native.snappy_verdict(_block(_rows_with(face_pyramid_volume=2, tet_quality=5),
                                     total="Finished meshing with 7 illegal faces"))
    out = gates.gate_snap(v)
    assert out.passed is False, (
        "an inverted cell was deferred because a list said so; the fatal classes are subtracted "
        "from that list for exactly this reason")
    assert "face pyramid volume" in out.why and "tet quality" in out.why


def test_a_breakdown_that_does_not_sum_to_the_caption_is_refused_unattributed():
    """A block parsed wrong is worse than a block not parsed, so the strict answer stands.

    Fed a verdict whose rows total 9 beside a caption of 4,381,369 - the shape a future snappy
    that renames a row would produce - the gate refuses and says which two numbers disagree
    instead of judging the nine it thinks it has.
    """
    v = dict(BF2_VERDICT, illegal=4_381_369,
             faces_in_error={"volume_ratio": 9}, faces_in_error_sum=9)
    out = gates.gate_snap(v)
    assert out.passed is False
    assert "sums to 9" in out.why and "4,381,369" in out.why, (
        f"the refusal has to say what did not add up:\n{out.why}")
    assert "did not read what snappy printed" in out.why


def test_a_breakdown_whose_sum_is_missing_is_refused_and_does_not_crash_the_gate():
    """The sum is the reader's, so a verdict that carries rows without one is not judged on them.

    `finalize` copies this dict into the quality manifest and the gate chain reads it back, so a
    hand-built or older dict can arrive with the rows and no total. Recomputing the sum here would
    agree with itself whatever the reader missed, and formatting a missing one as a figure would
    raise inside the gate - so the mismatch branch owns it and says there is no readable figure.
    """
    v = {"finished": True, "illegal": 4_381_369, "snapped_cells": 69_313_632,
         "faces_in_error": {"volume_ratio": 4_373_065, "interpolation_weights": 8_304},
         "faces_in_error_unnamed": {}}
    out = gates.gate_snap(v)
    assert out.passed is False
    assert "no readable figure" in out.why, (
        f"a verdict with no sum is refused for that, not judged per check:\n{out.why}")


def test_a_count_with_no_breakdown_is_refused_for_want_of_attribution():
    """The docstring's own `illegal=7431`: still a FAIL, now for a stated reason.

    No breakdown was ever recorded for that run, so nothing here knows which of the nine checks
    fired - and the caption cannot stand in for one, because it names three of them whatever did.
    """
    out = gates.gate_snap(native.snappy_verdict(SNAP_7431))
    assert out.passed is False, "a count nobody can attribute is not a pass"
    assert "7,431" in out.why and "want of attribution" in out.why
    assert "names three checks whatever fired" in out.why, (
        f"the caption has to be described as a caption:\n{out.why}")


def test_the_bf2_run_is_refused_on_its_tet_quality_faces_and_not_on_its_non_orthogonality():
    """The other measured run, and the one place this rule's answer is worth stating out loud.

    bf2's 47,341 still FAILS, so no delivered-mesh verdict moves. What moves is WHICH faces the
    refusal is about: 113 tet-quality faces (checkMesh's own only `Error` class on this part), 28
    concave, 6 under the determinant floor and 2 twisted - not the 47,192 non-orthogonal ones
    that are 99.69% of its caption and that `openfoam_criteria.MAX_NON_ORTHO` declares advisory.
    """
    out = gates.gate_snap(dict(BF2_VERDICT))
    assert out.passed is False, "a run with 113 tet-quality faces is not cleared"
    blocked = out.why.split(", and the ")[0]
    assert "face-decomposition tet quality 113" in blocked
    assert "non-orthogonality" not in blocked, (
        f"99.69% of the caption is a bar this gate defers, so it is not the refusal:\n{out.why}")
    assert "47,192" in out.why and "not what this refuses" in out.why, (
        f"the deferred majority is still reported, just not as the finding:\n{out.why}")


@pytest.mark.parametrize("v, part", [
    ({"finished": False, "illegal": None,
      "why": "the log carries no final 'Finished meshing ...' line, so this stage did not reach a "
             "verdict. A missing verdict is not a clean one."}, "not a clean one"),
    ({"finished": True, "illegal": None}, "did not reach a verdict"),
])
def test_a_stage_that_died_is_still_not_a_clean_verdict(v, part):
    """The two cases this gate was built for. Neither is weakened and neither reads a breakdown.

    A dead stage is refused before any block is consulted, which is the order that matters: a log
    that stopped mid-run can still carry a `Checking faces in error` block full of zeroes from an
    earlier iteration.
    """
    out = gates.gate_snap(v)
    assert out.passed is False and part in out.why


def test_a_dead_snap_still_carries_the_breakdown_keys_so_no_consumer_breaks():
    """The dict grew keys; it did not grow two shapes.

    `finalize` copies this dict into the quality manifest wholesale and `sandbox/result_limits`
    reads `snapped_cells` off it. Both branches of `snappy_verdict` carry every key, so a reader
    of the dead-stage branch finds the same names as a reader of the live one.
    """
    v = native.snappy_verdict("Create mesh for time = 0\n--> FOAM FATAL ERROR\n")
    assert v["finished"] is False and v["illegal"] is None
    for key in ("faces_in_error", "faces_in_error_unnamed", "faces_in_error_sum",
                "faces_in_error_why", "illegal_before_snap", "snapped_cells", "layer_cells"):
        assert key in v, f"{key} is missing from the verdict of a stage that died"
    assert gates.gate_snap(v).passed is False


def test_a_clean_snap_reads_a_block_of_zeroes_and_still_passes():
    """Zero is judged like any other count, and a clean snap needs no breakdown at all.

    Two shapes: a log whose final block is nine zeroes beside `without any errors`, and the bare
    dict `test_a_flawless_bodyfit_delivery_passes_its_own_gates` carries, which has no breakdown
    keys whatever. Both pass - a breakdown is only required of a NON-ZERO count.
    """
    v = native.snappy_verdict(_block(_ALL_ZERO_ROWS, total="Finished meshing without any errors"))
    assert v["illegal"] == 0 and v["faces_in_error_sum"] == 0
    assert gates.gate_snap(v).passed is True
    bare = gates.gate_snap({"finished": True, "illegal": 0, "snapped_cells": 61_512_000})
    assert bare.passed is True and "61,512,000 cells" in bare.why


# ------------------------------------------- the floor, and the list that cannot lower it ------
@pytest.mark.parametrize("deferred", ["named", "every check there is"])
@pytest.mark.parametrize("key, said", [("face_pyramid_volume", "face pyramid volume"),
                                       ("tet_quality", "tet quality")])
def test_a_fatal_class_is_refused_even_when_it_is_the_only_check_that_fired(monkeypatch,
                                                                           deferred, key, said):
    """THE FLOOR OF THIS RULE, pinned by behaviour instead of by the prose that argued it.

    `SNAP_FATAL_CHECKS` was argued in a comment and asserted nowhere a mutation could reach:
    rewriting it to `("tet_quality",)` left all 15 tests in this file GREEN, and the gate then
    printed "the inverted-cell test (face pyramid volume) is 4" INSIDE A PASS. The existing
    deferred-list test could not see it - it fires both classes at once, so the one that is still
    fatal blocks the mesh and the other is merely quoted in the aside.

    So each class is fired ALONE here, with the deferred list written the two ways an edit could
    write it: naming that class, and naming every check snappy prints. Against the gate as it
    stands both are refused, because `_snap_blockers` subtracts the fatal set from the deferred one
    - and either class dropped from that set turns its own case into a PASS.
    """
    extra = ((key,) if deferred == "named" else tuple(k for _n, k in native.FACES_IN_ERROR_CHECKS))
    monkeypatch.setattr(gates, "SNAP_DEFERRED_CHECKS", (*gates.SNAP_DEFERRED_CHECKS, *extra))
    out = gates.gate_snap(native.snappy_verdict(
        _block(_rows_with(**{key: 4}), total="Finished meshing with 4 illegal faces")))
    assert out.passed is False, (
        f"4 face(s) in {key} passed because a list deferred them. A solver cannot integrate over "
        f"an inverted cell and checkMesh calls a bad tet decomposition an Error, so neither is a "
        f"list's to wave through:\n{out.why}")
    assert said in out.why and "does not defer" in out.why, (
        f"the refusal has to name the class that fired:\n{out.why}")


# ------------------------------------------------ who judges what, and where nobody does -------
def test_the_pass_sentence_does_not_name_a_judge_for_the_checks_nothing_judges():
    """THE SENTENCE NAMED A JUDGE THAT DOES NOT EXIST ON THIS ROUTE.

    Job 743e489f passes, correctly - but it read "every one of them is in a check this gate defers
    to another judge", and both checks that fired are judged by NOTHING here. The same file's own
    UNMEASURED note said so four paragraphs higher. A customer reading the roster was told a
    measurement had been handed to somebody.
    """
    out = gates.gate_snap(native.snappy_verdict(REAL_743E489F))
    assert out.passed is True
    assert "defers to another judge" not in out.why, (
        f"this route judges neither of these two, so no judge may be named:\n{out.why}")
    assert "NO gate on this route judges these" in out.why
    assert "4,373,065" in out.why and "8,304" in out.why, "the counts are still the evidence"
    for clause in ("gating=False", "bodyfit/criteria.py publishes neither row", "-allGeometry"):
        assert clause in out.why, f"the reason it is unjudged has to be stated: {clause!r}"


def test_a_deferred_check_this_route_really_does_judge_names_that_judge():
    """And the other half: non-orthogonality and skewness ARE judged here, by this mesh's own
    checkMesh, which `gate_check_mesh` reads and fails on. bf2's 47,192 non-orthogonal faces are
    the measured instance. A sentence that said "nobody judges any of this" would be as wrong as
    the one it replaced."""
    out = gates.gate_snap(native.snappy_verdict(
        _block(_rows_with(non_orthogonality=47_192, skewness=3),
               total="Finished meshing with 47195 illegal faces")))
    assert out.passed is True
    assert "judged by this mesh's own checkMesh" in out.why, out.why
    assert "NO gate on this route judges" not in out.why, (
        f"both of these are judged here, so nothing is unjudged on this verdict:\n{out.why}")


def test_a_run_whose_faces_split_between_a_judged_and_an_unjudged_check_says_both():
    """One averaged claim over two different answers is how the old sentence went wrong."""
    out = gates.gate_snap(native.snappy_verdict(
        _block(_rows_with(non_orthogonality=10, volume_ratio=4_373_065),
               total="Finished meshing with 4373075 illegal faces")))
    assert out.passed is True
    assert "judged by this mesh's own checkMesh" in out.why
    assert "NO gate on this route judges these" in out.why
    assert "volume ratio of neighbour cells under the bar 4,373,065 - NO gate" in out.why, (
        f"the unjudged count has to be the one the gap is stated about:\n{out.why}")


def test_the_two_unjudged_checks_are_unjudged_in_THIS_TREE_and_not_just_in_the_sentence():
    """EVERY CLAUSE OF THAT SENTENCE, CHECKED AGAINST THE CODE IT NAMES.

    The sentence is only honest while all three remain true, and each is something a later change
    could flip: publish either row in this engine's criteria, or add `-allGeometry` to this route's
    checkMesh, and `interpolation_weights` / `volume_ratio` acquire a judge - at which point
    `SNAP_DEFERRED_JUDGES` must name it instead of saying there is none.
    """
    from meshpipeline.engines import openfoam_criteria as OC
    from meshpipeline.engines.bodyfit import criteria as BC

    assert OC.MIN_FACE_WEIGHT.gating is False and OC.MIN_VOL_RATIO.gating is False
    published = {c.key for c in BC.CRITERIA_ROWS}
    assert OC.MIN_FACE_WEIGHT.key not in published and OC.MIN_VOL_RATIO.key not in published, (
        "this engine now publishes a bar for one of these, so the gate's sentence must name it "
        f"as the judge: {sorted(published)}")
    checks = [s for s in native.stages(_PLAN(), surface="coolant.stl", fluid_zone="fluid",
                                       solid_zone="solid", inside_solid=(0, 0, 0))
              if s.argv and s.argv[0] == "checkMesh"]
    assert checks, "this route runs no checkMesh at all, which this gate's sentence relies on"
    for s in checks:
        assert "-allGeometry" not in s.argv, (
            f"{s.name} now asks the extended geometry checks, which print the interpolation "
            f"weight and volume ratio classes: {s.argv}")
    assert gates.SNAP_DEFERRED_JUDGES["interpolation_weights"] is None
    assert gates.SNAP_DEFERRED_JUDGES["volume_ratio"] is None
    assert set(gates.SNAP_DEFERRED_JUDGES) == set(gates.SNAP_DEFERRED_CHECKS), (
        "a deferred check with no entry here would be deferred to nobody silently")


# ----------------------------------------------- what the customer is actually shown ------------
def test_the_published_snap_check_does_not_tell_the_customer_there_were_no_illegal_faces():
    """THE ONE STRING A PASSING GATE PUBLISHES, and it was false on the delivered mesh.

    `pipeline/executor.py` reports a gate that passed by publishing `GateSpec.proves` with a tick
    and throwing the gate's own feedback away, so this sentence is the WHOLE of what the customer
    is told about the snap on a sound mesh. It read "The snap finished and left no illegal faces
    behind it" and was ticked on job 743e489f, whose final block says 4,381,369.
    """
    from meshpipeline.engines.bodyfit.gate_chain import BODYFIT_GATES

    spec = next(g for g in BODYFIT_GATES if g.key == "snapped")
    assert "no illegal faces" not in spec.proves, (
        f"this is published as a PASSED check on a mesh with 4,381,369 of them: {spec.proves!r}")
    assert "not a claim that it flagged none" in spec.proves, (
        f"the claim has to say what it is not: {spec.proves!r}")


def test_the_published_snap_check_does_not_call_the_remainder_advisory_either():
    """THE SECOND WRONG VERSION OF THE SAME STRING, and it was wrong twice over.

    The first correction of `proves` read "...and any that remain only in a conditioning bar
    OpenFOAM itself declares advisory". `gate_snap` also PASSES on `skewness` and
    `non_orthogonality`, and nothing on this route declares either advisory - `openfoam_criteria`
    carries no skewness criterion at all - while the gate's own verdict line says of both that
    they are "judged by this mesh's own checkMesh", which is the opposite of advisory. And
    "OpenFOAM itself declares" credited the solver with a call this repo makes: `MIN_FACE_WEIGHT`'s
    own rationale ends "Advisory - the FV solvability gate is the hard check".

    So the published string may not say WHO judges the remainder, because that differs per check
    and this string is fixed. It points at the verdict line, which computes it.
    """
    from meshpipeline.engines.bodyfit.gate_chain import BODYFIT_GATES

    spec = next(g for g in BODYFIT_GATES if g.key == "snapped")
    assert "advisory" not in spec.proves, (
        "the gate passes on skewness and non-orthogonality, which this route judges by checkMesh "
        f"and declares advisory nowhere: {spec.proves!r}")
    assert "OpenFOAM itself" not in spec.proves, (
        f"gating=False is this repo's call, not the solver's: {spec.proves!r}")
    assert "verdict line" in spec.proves, (
        f"it has to point at the line that does name the judge per check: {spec.proves!r}")

    # ...and the branch that makes the old wording false really is a PASS.
    v = native.snappy_verdict(_block(
        _rows_with(skewness=900_000),
        total="Finished meshing with 900000 illegal faces (concave, zero area or negative "
              "cell pyramid volume)"))
    out = gates.gate_snap(v)
    assert out.passed is True, out.why
    assert "checkMesh" in out.why, (
        f"this is the branch the struck wording called advisory: {out.why!r}")
