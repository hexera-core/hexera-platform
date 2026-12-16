"""checkMesh's ONE skewness number, split into the two measurements it is actually made of.

WHY THIS FILE EXISTS. All 24 arms of the body-fitted frontier fail on `Max skewness` and on nothing
else, 100% of it on the interface patch and 0% internal, and the two regions disagree about the
SAME geometric face. Measured on arm q10 (/home/rehaan/cust/q10, 246,624 cells), the four faces the
gate refuses, matched across the three meshes by face centre to 1.04e-17 m:

    base face   fluid side   solid side   INTERNAL, before splitMeshRegions
      383730     4.088853     4.117409          0.055829
      650198     4.093968     4.122608          0.055877
      176860     4.072575     4.100940          0.055729
      683103     4.093972     4.122611          0.055877

checkMesh on the unsplit post-snap mesh: `Max skewness = 2.77743719868 OK.` and `Mesh OK.`
checkMesh on the two regions of that identical mesh: `Failed 1 mesh checks.` twice.
Over the 730,475 faces NOT on the interface, region and unsplit agree to 4.0e-12.

THESE TESTS DO NOT RELAX A BAR. `INTERFACE_SKEW_BAR == CHECKMESH_SKEW_BAR` is asserted below for
exactly that reason, and an INTERNAL skew face still refuses.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from meshpipeline.engines.bodyfit import finalize, gate_chain, gates, runner
from meshpipeline.engines.gates import GateCtx

#: The real log of arm q10's fluid region, cut to the lines the split is read from. Every number
#: here is q10's own: 419,955 internal faces, the patch table in `boundary`-file order (including
#: the `".*"` group row, which is NOT a patch and must not be counted as one), and the refusal.
Q10_FLUID = """Mesh stats fluid
    points:           169399
    faces:            457941
    internal faces:   419955
    cells:            144938
    boundary patches: 2

Checking patch topology for multiply connected surfaces...
                   Patch    Faces   Points  Surface topology
              domain_box     2445     3139  ok (non-closed singly connected)
          fluid_to_solid    35541    36892  ok (non-closed singly connected)
                    ".*"    37986    38845      ok (closed singly connected)

    Mesh non-orthogonality Max: 80.2895297988 average: 14.9557403483
 ***Max skewness = 4.09397225225, 4 highly skew faces detected which may impair the quality of the results
  <<Writing 4 skew faces to set skewFaces

Failed 1 mesh checks.
"""

#: The same, solid side. Same four geometric faces, a different number for them.
Q10_SOLID = """Mesh stats solid
    internal faces:   294268
    cells:            101686

Checking patch topology for multiply connected surfaces...
                   Patch    Faces   Points  Surface topology
              domain_box    13807    15193  ok (non-closed singly connected)
          solid_to_fluid    35541    36892  ok (non-closed singly connected)

 ***Max skewness = 4.12261148536, 4 highly skew faces detected which may impair the quality of the results

Failed 1 mesh checks.
"""

#: `constant/fluid/polyMesh/sets/skewFaces`, byte for byte off arm q10.
Q10_SET = """FoamFile
{
    version     2.0;
    format      ascii;
    class       faceSet;
    object      skewFaces;
}
// * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * //

4(445924 454719 439035 455743)

// ************************************************************************* //
"""

#: q10's own indices, which are all >= 419,955 and so all boundary.
Q10_FLUID_SKEW = [445924, 454719, 439035, 455743]
Q10_SOLID_SKEW = [340394, 324710, 341418, 331599]


def _log_counting(n: int) -> str:
    """q10's fluid log with checkMesh's own skew-face count set to `n`.

    The count and the set have to agree or `gate_interface_skew` refuses on the cross-check, so a
    fixture that hands over a different number of indices has to say so in the log too - otherwise
    the test is exercising the missing-set guard and not the arm it was written for.
    """
    return Q10_FLUID.replace(", 4 highly skew faces detected", f", {n} highly skew faces detected")


# --------------------------------------------------------------- reading what the number is ----
def test_the_interface_skewness_of_arm_q10_is_located_on_the_interface_and_not_the_interior():
    """0 internal, 4 boundary, all four on `fluid_to_solid` - and the `".*"` row is not a patch."""
    s = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    assert s["max_skew"] == pytest.approx(4.09397225225, abs=1e-11)
    assert s["n_internal_faces"] == 419955
    assert (s["internal"], s["boundary"], s["interface"]) == (0, 4, 4)
    assert s["by_patch"] == {"fluid_to_solid": 4}, s["by_patch"]
    assert s["unplaced"] == 0
    # 2,445 + 35,541 and NOT 37,986 more: the group row would double the interface if counted
    assert s["interface_faces"] == 35541, s["interface_faces"]


def test_a_region_with_no_skew_faces_at_all_reads_as_a_clean_interface():
    """checkMesh writes no `skewFaces` set when nothing crossed the threshold, and an absent set
    is not the same silence as an absent log."""
    clean = Q10_FLUID.replace(
        " ***Max skewness = 4.09397225225, 4 highly skew faces detected which may impair the "
        "quality of the results", "    Max skewness = 2.77743719868 OK.")
    v = gates.gate_interface_skew("fluid", gates.skew_face_split(clean, []))
    assert v.passed is True, v.why
    assert "2.777437" in v.why


def test_a_log_that_never_said_how_many_internal_faces_it_had_is_not_a_pass():
    """Every bar here is a comparison against an index, so a split with no `internal faces:` line
    places nothing - and placing nothing must not read as placing it all on the interface."""
    s = gates.skew_face_split("Max skewness = 9.9 OK.", [1, 2, 3])
    assert s["n_internal_faces"] is None
    v = gates.gate_interface_skew("fluid", s)
    assert v.passed is False
    assert "not established" in v.why or "was not located" in v.why, v.why


def test_a_skew_index_that_falls_in_no_patch_this_log_names_is_refused_and_not_attributed():
    """An index past the last patch cannot be called an interface artifact."""
    s = gates.skew_face_split(_log_counting(1), [999999])
    assert s["unplaced"] == 1 and s["interface"] == 0
    v = gates.gate_interface_skew("fluid", s)
    assert v.passed is False and "not located" in v.why, v.why


# ------------------------------------------- the thing this change must never let through ------
def test_an_internal_skew_face_is_still_refused_as_interior_skewness():
    """The one way this change could let a genuinely bad mesh through. An index BELOW
    `internal faces:` is judged by the same two-centre kernel that set the threshold, so it is not
    a split artifact and the verdict says so in those words."""
    s = gates.skew_face_split(_log_counting(2), [12345, 445924])
    assert (s["internal"], s["boundary"]) == (1, 1)
    v = gates.gate_interface_skew("fluid", s)
    assert v.passed is False
    assert "INTERNAL" in v.why and "not a split artifact" in v.why, v.why


def test_the_interface_bar_is_not_one_notch_looser_than_the_bar_checkmesh_applied():
    """OpenFOAM ships `maxBoundarySkewness 20` beside `maxInternalSkewness 4` and this repo's own
    `render/face_quality.py` already declares both, so there is a standing invitation to set this
    to 20.

    THE SOLVE THAT WOULD HAVE JUSTIFIED RAISING IT HAS NOW BEEN RUN, AND IT DID NOT. This docstring
    used to end "which has NOT been run". It was run (`devtools/semiconductor/skew_accuracy.py`) and
    it found the metric does not rank the damage at all - 9.786 mK or 205.849 mK at the SAME
    skewness - and that the bar is not conservative either, because the best arm it PASSES costs
    160.082 mK. Neither finding raises this number: the one quantity that does track the damage
    inverts the very pair a gate has to get right, which
    `test_a_conductance_gate_would_invert_the_known_pair.py` holds. So the bar stays equal to
    checkMesh's own threshold as a CONFORMANCE check - this route never ships a mesh the tool the
    customer runs calls bad - and not as a bound on the error. It is NOT kept there to keep the
    160.082 mK mesh out: that mesh reads 3.930852 and is admitted at 4.0 and at 20 alike."""
    assert gates.CHECKMESH_SKEW_BAR == 4.0
    assert gates.INTERFACE_SKEW_BAR == gates.CHECKMESH_SKEW_BAR, (
        "raising the interface bar above checkMesh's own threshold accepts meshes that were "
        "refused before this constant existed, and the measurement that was taken refutes the "
        "metric rather than licensing a looser bar - see gates.INTERFACE_SKEW_BAR")


# ------------------------------------------------------- both sides, not whichever is worse ----
def test_both_regions_readings_of_one_surface_are_reported_side_by_side():
    """q10's two regions refuse the same four faces with 4.09397225225 and 4.12261148536. Taking
    the worse of those reports which side `splitMeshRegions` made the owner, not the mesh."""
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    v = gates.gate_interface_skew("fluid", fl, others=[("solid", so)])
    assert v.passed is False
    assert "4.093972" in v.why and "4.122611" in v.why, v.why
    assert "0.028639" in v.why, f"the disagreement itself is the point:\n{v.why}"
    assert "0.0113%" in v.why, f"and how little of the interface it is:\n{v.why}"


def test_the_split_is_read_off_the_set_checkmesh_wrote_itself(tmp_path):
    """The indices are not re-derived: checkMesh writes them, the runner reads them where the mesh
    is, and a region with no set reads as an empty list rather than as an error."""
    d = tmp_path / "constant" / "fluid" / "polyMesh" / "sets"
    d.mkdir(parents=True)
    (d / "skewFaces").write_text(Q10_SET, encoding="utf-8")
    assert runner._skew_face_set(tmp_path, "fluid") == Q10_FLUID_SKEW
    assert runner._skew_face_set(tmp_path, "solid") == []


def test_a_refusal_says_which_skewness_it_refused_on(tmp_path):
    """`checkmesh_why` quotes one `***Max skewness` line and reads as a property of the region. The
    refusal now carries the split beside it."""
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    rows = [{"name": "fluid", "type": "fluid", "checkmesh_verdict": "failed",
             "checkmesh_why": "Failed 1 mesh checks. ***Max skewness = 4.09397225225",
             "interface_skew_why": gates.gate_interface_skew("fluid", fl, others=[("solid", so)]).why},
            {"name": "solid", "type": "solid", "checkmesh_verdict": "failed",
             "checkmesh_why": "Failed 1 mesh checks. ***Max skewness = 4.12261148536",
             "interface_skew_why": gates.gate_interface_skew("solid", so, others=[("fluid", fl)]).why}]
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": {"regions": rows}}), encoding="utf-8")
    ok, feedback = gate_chain._gate_checkmesh(GateCtx(workspace=tmp_path, engine="bodyfit"))
    assert ok is False
    assert "0 INTERNAL" in feedback, feedback
    assert "0.0113% of the 35,541 interface faces" in feedback, feedback
    assert "the far side of fluid_to_solid" in feedback, feedback

def test_the_split_reaches_the_rows_the_gate_chain_actually_reads(tmp_path):
    """The one link that nothing else covers. `_gate_checkmesh` reads the MANIFEST rows, never the
    mesher's report, so a split measured on the mesher and not carried into `quality_of`'s row is a
    split the chain cannot say - the refusal would fall back to the one `***Max skewness` line and
    the whole correction would be invisible in a real run."""
    report = {"regions": {"fluid": {"type": "fluid", "checkmesh_ok": False,
                                    "checkmesh_why": "Failed 1 mesh checks.",
                                    "interface_skew_ok": False,
                                    "interface_skew_why": "0 INTERNAL, 4 boundary",
                                    "skew_split": gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)}},
              "zones": {"fluid": 144938}}
    q = finalize.quality_of(tmp_path, report)
    row = next(r for r in q["regions"] if r["name"] == "fluid")
    assert row["interface_skew_why"] == "0 INTERNAL, 4 boundary", row
    assert row["interface_skew_ok"] is False
    assert row["skew_split"]["interface"] == 4 and row["skew_split"]["internal"] == 0, row

def test_a_skewfaces_set_that_did_not_come_home_is_not_an_empty_one():
    """The only input not read from the log, so the only one that can vanish without the log
    saying so - and vanishing reads as `no skew faces`, which would pass a region checkMesh
    refused. checkMesh prints its own count beside the maximum, so the two are cross-checked: a
    binary set, a truncated read and a set left on the mesher all land on a refusal."""
    s = gates.skew_face_split(Q10_FLUID, [])          # the log says 4, the set gave none
    assert s["n_reported"] == 4 and s["n_skew"] == 0
    v = gates.gate_interface_skew("fluid", s)
    assert v.passed is False, "a located-none must not read as a clean interface"
    assert "located 0 of them" in v.why and "4.093972" in v.why, v.why


def test_the_located_count_has_to_match_what_checkmesh_counted():
    """Half a set is as unlocated as none of it."""
    v = gates.gate_interface_skew("fluid", gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW[:2]))
    assert v.passed is False and "located 2 of them" in v.why, v.why

def test_the_named_interface_bar_actually_decides_the_answer(monkeypatch):
    """Naming a tolerance that nothing compares against is theatre: the real bar would still be
    checkMesh's 4 deciding which faces land in the set. Raising it has to change this verdict, and
    on q10's own split it does - which is also exactly what an operator moving it would be doing,
    stated once here so it cannot be done quietly."""
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    assert gates.gate_interface_skew("fluid", fl, others=[("solid", so)]).passed is False
    monkeypatch.setattr(gates, "INTERFACE_SKEW_BAR", 20.0)
    v = gates.gate_interface_skew("fluid", fl, others=[("solid", so)])
    assert v.passed is True, v.why
    # and it is the WORSE of the two sides that is compared, never this region's own number alone
    assert "4.122611 against the 20 interface bar" in v.why, v.why


def test_the_worse_side_is_what_the_bar_is_applied_to_not_this_regions_own_number(monkeypatch):
    """The fluid side reads 4.093972 and the solid 4.122611 for the same faces. A bar set between
    them must refuse from BOTH regions, or the deliverable passes or fails depending on which
    region's row the chain happened to read first."""
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    monkeypatch.setattr(gates, "INTERFACE_SKEW_BAR", 4.1)
    assert gates.gate_interface_skew("fluid", fl, others=[("solid", so)]).passed is False
    assert gates.gate_interface_skew("solid", so, others=[("fluid", fl)]).passed is False


# ------------------------------------------------- THREE regions, where the first version lied --
#: The real wincht run's three checkMesh logs, cut to the lines the split is read from. Every
#: number is that run's own (/home/rehaan/bodyfit_dx/arc/ev/wincht, a 12,240-cell conjugate control
#: that converged in 500 iterations and closes interface heat to 0.00%). THE FACEZONE AND CELLZONE
#: TABLES ARE KEPT ON PURPOSE: they are rows of name-then-two-numbers exactly like a patch row, and
#: reading them as patches is what the first version of this parse did.
WIN_SOLID = """Mesh stats solid
    points:           8370
    faces:            20386
    internal faces:   16910
    cells:            6096

Checking patch topology for multiply connected surfaces...
                   Patch    Faces   Points  Surface topology
              domain_box     2260     2539  ok (non-closed singly connected)
           solid_to_chip       48       63  ok (non-closed singly connected)
          solid_to_fluid     1168     1350  ok (non-closed singly connected)
                    ".*"     3476     3568      ok (closed singly connected)


Checking faceZone topology for multiply connected surfaces...
                FaceZone    Faces   Points                  Surface topology
                   fluid        0        0                        ok (empty)
                    chip        0        0                        ok (empty)

Checking basic cellZone addressing...
                CellZone        Cells       Points       VolumeBoundingBox
                  fluid            0            0            0 (1e+150 1e+150 1e+150)
                   chip            0            0            0 (1e+150 1e+150 1e+150)
                  solid         6096         8370 1.45813574964e-09 (0.01995333 0.0201101787)

Checking geometry...
    Mesh non-orthogonality Max: 31.2697200792 average: 2.96986148835
    Max skewness = 3.14468123783 OK.

Mesh OK.
"""

WIN_FLUID = """Mesh stats fluid
    internal faces:   14624

Checking patch topology for multiply connected surfaces...
    Patch               Faces    Points     Surface topology
    domain_box          1840     2022     ok (non-closed singly connected)
    fluid_to_solid      1168     1350     ok (non-closed singly connected)
    ".*"                3008     3016     ok (closed singly connected)

Checking faceZone topology for multiply connected surfaces...
    FaceZone            Faces    Points   Surface topology
    fluid               0        0        ok (empty)
    chip                0        0        ok (empty)

Checking basic cellZone addressing...
    CellZone            Cells        Points       Volume       BoundingBox
    fluid               5376         7020         4.86006956413e-10 (0.01995333 0.021610178)
    chip                0            0            0            (1e+150 1e+150 1e+150)
    solid               0            0            0            (1e+150 1e+150 1e+150)

    Max skewness = 5.24531016663e-13 OK.

Mesh OK.
"""

WIN_CHIP = """Mesh stats chip
    internal faces:   2032

Checking patch topology for multiply connected surfaces...
    Patch               Faces    Points     Surface topology
    domain_box          496      511      ok (non-closed singly connected)
    chip_to_solid       48       63       ok (non-closed singly connected)
    ".*"                544      546      ok (closed singly connected)

Checking basic cellZone addressing...
    CellZone            Cells        Points       Volume       BoundingBox
    fluid               0            0            0            (1e+150 1e+150 1e+150)
    chip                768          1023         1.7e-11      (0.0199 0.0216 0.0404)
    solid               0            0            0            (1e+150 1e+150 1e+150)

    Max skewness = 1.86345760324e-09 OK.

Mesh OK.
"""


def test_only_the_patch_table_is_read_as_patches_and_not_the_zone_tables():
    """MEASURED on wincht: scanning the whole log built SEVEN patches for a fluid region whose
    patch table has two - `fluid 0` and `chip 0` off the faceZone table, `fluid 5376`, `chip 0`
    and `solid 0` off the cellZone table - and a phantom `chip 768` patch on the chip log, 768
    faces on a mesh with 2,576. Nothing was misattributed, because every phantom lands past
    `nFaces`; the docstring that said this read the patch table was what was wrong."""
    for text, want in ((WIN_FLUID, {"fluid_to_solid": 1168}),
                       (WIN_SOLID, {"solid_to_chip": 48, "solid_to_fluid": 1168}),
                       (WIN_CHIP, {"chip_to_solid": 48})):
        s = gates.skew_face_split(text, [])
        assert s["interface_patch_faces"] == want, s["interface_patch_faces"]
    # the chip's cellZone row is 768 cells and must not become a 768-face patch
    chip = gates.skew_face_split(WIN_CHIP, [])
    assert chip["interface_faces"] == 48, chip
    # an index one past the last REAL patch is unplaced, which is what the bound buys
    s = gates.skew_face_split(WIN_CHIP, [2576])
    assert s["unplaced"] == 1, s


def test_the_far_side_of_a_three_region_mesh_is_the_region_that_shares_the_patch():
    """THE SENTENCE THIS FIXES. wincht's solid reads 3.14468123783 on its 1,168-face interface with
    the FLUID. Picking the other region by whose maximum is higher picks the CHIP - 1.86e-09 beats
    the fluid's 5.25e-13 - and the refusal then read `the other side of the same surface, chip`
    about a 48-face surface, and subtracted the two numbers as `a disagreement ... on one
    surface`."""
    sp = {r: gates.skew_face_split(t, []) for r, t in
          (("fluid", WIN_FLUID), ("solid", WIN_SOLID), ("chip", WIN_CHIP))}
    assert gates.interface_partners("solid", sp["solid"]) == {"chip": 48, "fluid": 1168}
    assert gates.interface_partners("fluid", sp["fluid"]) == {"solid": 1168}
    v = gates.gate_interface_skew(
        "solid", sp["solid"], others=[("fluid", sp["fluid"]), ("chip", sp["chip"])])
    # BOTH far sides, each against its own matching patch, and neither called "the same surface"
    assert "the far side of solid_to_chip (48 faces) is chip's chip_to_solid" in v.why, v.why
    assert "the far side of solid_to_fluid (1,168 faces) is fluid's fluid_to_solid" in v.why, v.why
    assert "the other side of the same surface" not in v.why, v.why
    # and the share says which interfaces its denominator is the sum of
    assert "1,216 interface faces across 2 interfaces" in v.why, v.why


def test_no_disagreement_is_subtracted_between_two_different_surfaces():
    """`a disagreement of X on one surface` is arithmetic between two maxima, so it is only said
    when there IS one surface. With two partners the two numbers can be off two different ones -
    which is the subtraction that reached the customer on the three-region path."""
    sp = {r: gates.skew_face_split(t, []) for r, t in
          (("fluid", WIN_FLUID), ("solid", WIN_SOLID), ("chip", WIN_CHIP))}
    v = gates.gate_interface_skew(
        "solid", sp["solid"], others=[("fluid", sp["fluid"]), ("chip", sp["chip"])])
    assert "disagreement" not in v.why, v.why


def test_a_region_that_shares_no_patch_with_this_one_is_not_quoted_as_its_far_side():
    """The chip and the fluid are both regions of wincht and share no interface. Neither may be
    named as the other's far side, and neither's maximum may be compared against this one's bar."""
    sp = {r: gates.skew_face_split(t, []) for r, t in
          (("fluid", WIN_FLUID), ("solid", WIN_SOLID), ("chip", WIN_CHIP))}
    v = gates.gate_interface_skew("fluid", sp["fluid"], others=[("chip", sp["chip"])])
    assert "chip" not in v.why, v.why


def test_a_skewness_of_5e13_is_not_printed_as_zero():
    """wincht's fluid log says `Max skewness = 5.24531016663e-13 OK.` and `{:.6f}` of that is
    `0.000000`, which is a number the log does not carry."""
    v = gates.gate_interface_skew("fluid", gates.skew_face_split(WIN_FLUID, []))
    assert "5.245e-13" in v.why, v.why


# ----------------------------------- a verdict key that could absolve a refusal it never judged --
#: A REAL two-region mesh that fails checkMesh on a NON-SKEWNESS check with zero skew faces, built
#: for this (/home/rehaan/cust/aspect, an orthogonal lattice of 8 mm x 8 mm x 2 um cells).
#: `checkClosedCells` fails a mesh whose aspect ratio passes `aspectThreshold_` of 1000
#: (primitiveMeshCheck.C:173, 207; counted at :1797) while skewness stays at 1e-15.
ASPECT_FLUID = """Mesh stats fluid
    points:           8004
    faces:            10001
    internal faces:   1999
    cells:            2000

Checking patch topology for multiply connected surfaces...
    Patch               Faces    Points     Surface topology
    domain_box          8001     8004     ok (non-closed singly connected)
    fluid_to_solid      1        4        ok (non-closed singly connected)
    ".*"                8002     8004     ok (closed singly connected)

Checking geometry...
 ***High aspect ratio cells found, Max aspect ratio: 4000, number of cells 2000
  <<Writing 2000 cells with high aspect ratio to set highAspectRatioCells
    Mesh non-orthogonality Max: 0 average: 0
    Non-orthogonality check OK.
    Face pyramids OK.
    Max skewness = 1.08420217249e-15 OK.

Failed 1 mesh checks.
"""


def test_the_skew_key_is_unset_on_a_mesh_refused_for_something_that_is_not_skewness():
    """`interface_skew_ok: true` beside `checkmesh_verdict: failed` reads as absolution for a
    refusal this gate formed no verdict on, which is misleading in exactly the direction that
    matters. On the real high-aspect-ratio mesh checkMesh says `Failed 1 mesh checks.` and
    `Max skewness = 1.08420217249e-15 OK.`, writes no `skewFaces`, and this key is now None."""
    report = {"regions": {"fluid": {"skew_split": gates.skew_face_split(ASPECT_FLUID, [])}}}
    runner._write_interface_skew(report, ["fluid"])
    row = report["regions"]["fluid"]
    assert row["interface_skew_ok"] is None, row["interface_skew_ok"]
    assert row["interface_skew_why"], "the measurement is still written"
    assert "1.084e-15" in row["interface_skew_why"], row["interface_skew_why"]


def test_the_skew_key_is_still_set_when_the_skewness_check_is_the_one_that_fired():
    """The unset must not swallow the case the key exists for: q10 reports four highly skew faces,
    so the skewness check IS what checkMesh decided on and the verdict is published."""
    report = {"regions": {
        "fluid": {"skew_split": gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)},
        "solid": {"skew_split": gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)}}}
    runner._write_interface_skew(report, ["fluid", "solid"])
    assert report["regions"]["fluid"]["interface_skew_ok"] is False
    assert "4.122611" in report["regions"]["fluid"]["interface_skew_why"]


def test_the_runner_hands_the_gate_every_other_region_and_picks_no_far_side_itself():
    """The by-maximum pick lived in the runner, so a test on the gate alone cannot catch it coming
    back. Three regions of wincht through the runner's own writer: the solid names both of its far
    sides and the fluid names only the solid."""
    report = {"regions": {r: {"skew_split": gates.skew_face_split(t, [])} for r, t in
                          (("fluid", WIN_FLUID), ("solid", WIN_SOLID), ("chip", WIN_CHIP))}}
    runner._write_interface_skew(report, ["fluid", "solid", "chip"])
    solid = report["regions"]["solid"]["interface_skew_why"]
    assert "chip's chip_to_solid" in solid and "fluid's fluid_to_solid" in solid, solid
    fluid = report["regions"]["fluid"]["interface_skew_why"]
    assert "solid's solid_to_fluid" in fluid and "chip" not in fluid, fluid


def test_at_its_shipped_value_the_interface_bar_cannot_pass_anything():
    """checkMesh lists a face in `skewFaces` only for EXCEEDING `skewThreshold_`
    (`skewness[facei] > skewThreshold_`, primitiveMeshCheck.C:597), so at 4.0 every located face
    is already over the bar and the PASS arm is unreachable. Said here because the constant is
    easy to read as a live gate; it shapes the message and decides nothing until it is raised."""
    assert gates.INTERFACE_SKEW_BAR == gates.CHECKMESH_SKEW_BAR
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    for mx in (4.0 + 1e-9, 4.09397225225, 20.0):
        fl2 = dict(fl, max_skew=mx)
        assert gates.gate_interface_skew("fluid", fl2, others=[("solid", so)]).passed is False
    # AND THE CONSTANT ITSELF HAS TO SAY SO, which is the part a reader meets first. The `#:`
    # block above `INTERFACE_SKEW_BAR` is a comment and not reachable at runtime, so this reads the
    # source: everything between `CHECKMESH_SKEW_BAR = 4.0` and `INTERFACE_SKEW_BAR = 4.0`.
    src = Path(gates.__file__).read_text()
    doc = src[src.index("CHECKMESH_SKEW_BAR = 4.0"):src.index("INTERFACE_SKEW_BAR = 4.0")]
    assert "UNREACHABLE" in doc
    assert "primitiveMeshCheck.C:597" in doc


# ------------------------------- the same key, on the mesh that was actually delivered ------------
# THE DELIVERED COLD PLATE'S OWN checkMesh LOGS, cut to the lines `skew_face_split` reads
# (/home/rehaan/harvest/logs/log.checkMesh.fluid and .solid, out of the delivered
# output.tar.gz). Both regions PASS: `Max skewness = 3 OK.` and `Mesh OK.`, no
# `***Max skewness` line, no `skewFaces` set written. This is the arm the first version of the
# unset got wrong.
DELIVERED_FLUID = """Mesh stats fluid
    points:           39825848
    faces:            110204682
    internal faces:   101321315
    cells:            35253389
    boundary patches: 2

Checking patch topology for multiply connected surfaces...
                   Patch    Faces   Points  Surface topology
              domain_box   954508  1082901  ok (non-closed singly connected)
          fluid_to_solid  7928859  8057556  multiply connected (shared edge)
                    ".*"  8883367  8882259  multiply connected (shared edge)

Checking geometry...
    Max aspect ratio = 106.813554849 OK.
    Mesh non-orthogonality Max: 50.2638432344 average: 0.228312454213
    Non-orthogonality check OK.
    Face pyramids OK.
    Max skewness = 3 OK.
    Coupled point location match (average 0) OK.

Mesh OK.
"""

DELIVERED_SOLID = """Mesh stats solid
    points:           41883964
    faces:            109994885
    internal faces:   98708536
    cells:            34060243
    boundary patches: 2

Checking patch topology for multiply connected surfaces...
                   Patch    Faces   Points  Surface topology
              domain_box  3357490  3495467  ok (non-closed singly connected)
          solid_to_fluid  7928859  8057556  multiply connected (shared edge)
                    ".*" 11286349 11294825  multiply connected (shared edge)

Checking geometry...
    Max aspect ratio = 106.813554849 OK.
    Mesh non-orthogonality Max: 50.2638432355 average: 1.79414689924
    Non-orthogonality check OK.
    Face pyramids OK.
    Max skewness = 3 OK.
    Coupled point location match (average 0) OK.

Mesh OK.
"""

#: The two region rows as the delivered run's own `bodyfit_report.json` recorded them
#: (/home/rehaan/harvest/ex/bodyfit_report.json), `checkmesh_why` quoted verbatim. That report
#: predates `skew_split`, so the split below is parsed from that same run's checkMesh logs - the
#: logs and the rows are one run.
DELIVERED_ROWS = {
    "fluid": {
        "type": "fluid", "checkmesh_ok": True, "checkmesh_rc": 0,
        "checkmesh_why": "Mesh OK: cells:            35253389 | *Number of regions: 3 | "
                         "Max aspect ratio = 106.813554849 OK. | Mesh non-orthogonality Max: "
                         "50.2638432344 average: 0.228312454213 | Max skewness = 3 OK.",
    },
    "solid": {
        "type": "solid", "checkmesh_ok": True, "checkmesh_rc": 0,
        "checkmesh_why": "Mesh OK: cells:            34060243 | *Number of regions: 2 | "
                         "Max aspect ratio = 106.813554849 OK. | Mesh non-orthogonality Max: "
                         "50.2638432355 average: 1.79414689924 | Max skewness = 3 OK.",
    },
}


def _delivered_report() -> dict:
    """The delivered run's report, with its own logs parsed onto its own rows."""
    text = {"fluid": DELIVERED_FLUID, "solid": DELIVERED_SOLID}
    regions = {n: dict(r, skew_split=gates.skew_face_split(text[n], []))
               for n, r in DELIVERED_ROWS.items()}
    return {"regions": regions, "mesh_ok": True,
            "zones": {"fluid": 35253389, "solid": 34060243}}


def test_a_mesh_that_passed_checkmesh_publishes_true_and_not_a_null():
    """THE UNDISCLOSED SIDE EFFECT, as a guard. The unset shipped keyed on `n_reported` ALONE, and
    checkMesh prints `***Max skewness = ..., N highly skew faces detected` only when the skewness
    check FIRED - which it does not on a mesh it is about to call `Mesh OK`. So the key went null
    on every clean region, the delivered plate's two among them, about a surface this gate had in
    fact judged and PASSED. Null is for one case only: checkMesh refused, and not for skewness."""
    report = _delivered_report()
    runner._write_interface_skew(report, ["fluid", "solid"])
    for name in ("fluid", "solid"):
        row = report["regions"][name]
        assert row["interface_skew_ok"] is True, (name, row["interface_skew_ok"])
        assert "nothing over the threshold" in row["interface_skew_why"], row["interface_skew_why"]
        # AND THE VERDICT IS THE GATE'S OWN, not a shortcut around it: re-run with the same far
        # side the runner hands it and the answer is the same object, string for string.
        other = "solid" if name == "fluid" else "fluid"
        sv = gates.gate_interface_skew(
            name, row["skew_split"],
            others=[(other, report["regions"][other]["skew_split"])])
        assert sv.passed is True and sv.why == row["interface_skew_why"]


def test_the_delivered_runs_manifest_carries_that_verdict_on_both_regions():
    """The key the reviewer and the customer read is the MANIFEST's, not the report's.
    `finalize.quality_of` over the delivered run's own rows has to publish the verdict on both
    regions beside `checkmesh_verdict: passed`, because a `null` there reads as "no verdict was
    formed" about a mesh that passed every check including this one."""
    report = _delivered_report()
    runner._write_interface_skew(report, ["fluid", "solid"])
    q = finalize.quality_of(Path("/nonexistent"), report)
    rows = {r["name"]: r for r in q["regions"]}
    assert set(rows) == {"fluid", "solid"}
    for name, row in rows.items():
        assert row["checkmesh_verdict"] == "passed", (name, row)
        assert row["interface_skew_ok"] is True, (name, row["interface_skew_ok"])
    assert q["checkmesh_regions_judged"] == 2 and q["checkmesh_regions_failed"] == 0
    assert q["fatal"] == []


def test_the_null_is_still_there_for_the_refusal_it_was_built_for():
    """The correction must not take the key back to `true` on a refused mesh, which is the defect
    the unset exists for. The high-aspect-ratio mesh refuses with `Failed 1 mesh checks.` and
    `Max skewness = 1.08420217249e-15 OK.`, so it is decided by neither route and stays None."""
    report = {"regions": {"fluid": {"checkmesh_ok": False,
                                    "skew_split": gates.skew_face_split(ASPECT_FLUID, [])}}}
    runner._write_interface_skew(report, ["fluid"])
    assert report["regions"]["fluid"]["interface_skew_ok"] is None


def test_the_comment_in_finalize_does_not_name_a_refusal_checkmesh_cannot_produce():
    """`finalize` named NON-ORTHOGONALITY ALONE as the case the null covers, and that case cannot
    arise: checkMesh's `>70 degrees` branch prints a one-star warning and still says `Mesh OK.`
    (/home/rehaan/cust/nonortho, sheared to 80 degrees, `Mesh OK.` on both regions), so only the
    `>90` branch fails and a mesh in that state is geometrically invalid anyway. The measured
    one-check refusal with skewness at 1e-15 is the high-aspect-ratio substitute above."""
    src = Path(finalize.__file__).read_text()
    i = src.index("`interface_skew_ok` IS None")
    block = src[i:src.index('"interface_skew_ok": r.get("interface_skew_ok")')]
    # PER SENTENCE, and not as a bare substring: a retired claim quoted in order to retire it has
    # to keep passing, or the only way to pass is to delete the correction. Every sentence that
    # mentions non-orthogonality at all must also say it does not refuse a mesh.
    assert "aspect ratio" in block.lower(), block
    assert "`true`" in block, "the passing case has to be written down where the key is published"
    for sentence in re.split(r"(?<=[.:])\s", block.replace("#", " ")):
        if "non-orthogonality" not in sentence.lower():
            continue
        assert any(w in sentence.lower() for w in
                   ("warning", "mesh ok", "used to", "cannot", "not non-orthogonality")), (
            "this sentence names non-orthogonality as the case the null covers without either "
            "denying it or saying checkMesh's >70 branch is a warning: " + sentence)
