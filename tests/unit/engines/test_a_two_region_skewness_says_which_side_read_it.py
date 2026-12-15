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
    to 20. It stays equal to checkMesh's own threshold until a conjugate solve measures what an
    interface face at 4.09 on a mappedWall costs - which has NOT been run."""
    assert gates.CHECKMESH_SKEW_BAR == 4.0
    assert gates.INTERFACE_SKEW_BAR == gates.CHECKMESH_SKEW_BAR, (
        "raising the interface bar above checkMesh's own threshold accepts meshes that were "
        "refused before this constant existed; the measurement that would justify it is named in "
        "gates.INTERFACE_SKEW_BAR and was not taken")


# ------------------------------------------------------- both sides, not whichever is worse ----
def test_both_regions_readings_of_one_surface_are_reported_side_by_side():
    """q10's two regions refuse the same four faces with 4.09397225225 and 4.12261148536. Taking
    the worse of those reports which side `splitMeshRegions` made the owner, not the mesh."""
    fl = gates.skew_face_split(Q10_FLUID, Q10_FLUID_SKEW)
    so = gates.skew_face_split(Q10_SOLID, Q10_SOLID_SKEW)
    v = gates.gate_interface_skew("fluid", fl, other=("solid", so))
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
             "interface_skew_why": gates.gate_interface_skew("fluid", fl, other=("solid", so)).why},
            {"name": "solid", "type": "solid", "checkmesh_verdict": "failed",
             "checkmesh_why": "Failed 1 mesh checks. ***Max skewness = 4.12261148536",
             "interface_skew_why": gates.gate_interface_skew("solid", so, other=("fluid", fl)).why}]
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": {"regions": rows}}), encoding="utf-8")
    ok, feedback = gate_chain._gate_checkmesh(GateCtx(workspace=tmp_path, engine="bodyfit"))
    assert ok is False
    assert "0 INTERNAL" in feedback, feedback
    assert "0.0113% of the 35,541 interface faces" in feedback, feedback
    assert "the other side of the same surface" in feedback, feedback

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
    assert gates.gate_interface_skew("fluid", fl, other=("solid", so)).passed is False
    monkeypatch.setattr(gates, "INTERFACE_SKEW_BAR", 20.0)
    v = gates.gate_interface_skew("fluid", fl, other=("solid", so))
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
    assert gates.gate_interface_skew("fluid", fl, other=("solid", so)).passed is False
    assert gates.gate_interface_skew("solid", so, other=("fluid", fl)).passed is False
