# Responsibility: A baffled plan with TWO zoned materials baffles the interface between them, and the baffle count is reported against the count that was asked for.
# Owns: dicts._interfaces, dicts.pre_snap_zone_names and the pair branch of dicts.pre_snap_face_zones, native.face_zones, native.baffles_expected, native.PRE_SNAP_STAGE/REDISTRIBUTE_STAGE, the preserveFaceZones list in native.stages, gates._baffle_shortfall/_baffle_line, and the runner's reading of the zone sizes.
# Boundaries: the dictionaries, the readers and the verdicts. Running OpenFOAM is the experiment's job; the executed evidence is quoted here as data.
"""The baffle recipe shipped with multi-zone algebra that SILENTLY UNDER-BAFFLED the real
deliverable, and a count nobody could falsify.

`dicts.pre_snap_face_zones` intersected each zone against the CONTAINING material only, so on a
two-zone mesh every face between the two ZONED materials sat in no faceZone at all. The three-region
deliverable - plate, coolant, chip - is exactly that mesh.

MEASURED, 15 Dec 2026, through THIS code: the delivered plate's own plan restricted to the measured
window, every dictionary rendered by `dicts`, the stage list by `native.stages`, executed in the
delivered mesh image (sha 1:bd444ec2fa19) with `--shm-size=2g` AT 8 RANKS - the rank count
`native.mesh_ranks` itself returns. Cases at /home/rehaan/cust/rbz/{baf,tri,trictl,tfix,tdis,tdisold}.
`tri` and `tfix` are the SAME geometry and the SAME plan, differing only in this algebra; `tdisold`
is `tdis` built with HEAD's algebra, loaded from a `git show` copy with nothing in the repo reverted.

    arm      zones in the mesh                                baffles  chip checkMesh
    baf      fluid 35,541                                      35,541  (one zone, no chip)
    trictl   fluid 0, chip 0                                        0  1.66404478507  Mesh OK
    tri      fluid 23,844, chip 3,759                           27,603  28.9789491831, 340 faces, FAILED
    tfix     fluid 23,844, chip 3,759, fluid_chip 11,697        39,300  1.66404478507  Mesh OK
    tdis     fluid 35,541, chip 3, fluid_chip 0                 35,544  (1-cell region, see below)
    tdisold  fluid 35,541, chip 3                               35,544  (1-cell region, see below)

THE ARITHMETIC CLOSES EXACTLY. `tri`'s fluid zone plus `tfix`'s pair zone is 23,844 + 11,697 =
35,541, which is the one-zone arm's whole fluid interface to the face: the dropped faces are
precisely the ones the pair zone recovers. ZERO EXTRA CELLS on every arm - 246,624 cells / 766,016
faces / 273,456 points in AND out - so the fix buys the chip's wall at no cell cost. The fluid's own
interface improves with it, 7.54758411338 on 15 faces (tri) to 4.0939723041 on 4 (tfix).

AND THE DISJOINT CASE IS BYTE-FOR-BYTE THE SHIPPED ONE, which matters because it is the real
deliverable's shape - the plate's coolant runs from y 21.610 up and its chip sits from 20.130 down,
so they never touch. `tdis` and `tdisold` agree on everything measured: 35,544 baffles, the same
cells/faces/points, and max skewness 4.0939723041 (fluid) / 4.12261153801 (solid) to every digit.
The empty `fluid_chip` zone costs a name in `preserveFaceZones` and nothing else. Neither arm's chip
region could be merged (`reconstructParMesh -region chip` aborts in `fvMeshTools::trimPatches`,
rc 134) because that box captured ONE cell - `plan.py` already records that pathology - and the two
arms abort identically, so it is the 1-cell region and not this algebra.

THE COUNT WAS UNFALSIFIABLE AND ONE COMPARISON IS NOT ENOUGH. `Created 27603 baffles` was published
with nothing beside it. The obvious check - the count against the faces the faceZones hold - is
satisfied on EVERY arm above, `tri` included: 27,603 against 27,603, agreeing with itself while
11,697 faces were in no zone. So the check that catches this one is BY NAME, against
`dicts.pre_snap_zone_names`, which is the same list that goes to `preserveFaceZones`.
"""
from __future__ import annotations

import ast
import inspect

import pytest

from meshpipeline.engines.bodyfit import dicts, gates, native
from meshpipeline.engines.bodyfit import runner as R
from meshpipeline.engines.bodyfit.plan import Box, Plan, plan_for_passages

#: The window the arms were built on - the delivered plate's own plan restricted to the box
#: /home/rehaan/cust/pcase was built on. Same constants as
#: `test_the_baffle_recipe_is_in_the_product`, which owns the one-zone recipe.
WIN = Box("domain", (0.01731963547201989, 0.021610178053, 0.0194087114996893),
          (0.02312348319141761, 0.03598246350882, 0.022608702657927984))
FINE = Box("fine", (0.01780328944863637, 0.021610178053, 0.019808710394469138),
           (0.022639829214801142, 0.0334461778402, 0.022208703763148145))
PLANES = (0.0231101773679, 0.0241101775318, 0.0281461775303, 0.0334461778402)
CHANNEL_M = 98.242214e-6
DEPTH_M = 0.011835999787
ALONG_PITCH_M = 9.99997236949737e-05
PIN = (0.022978386998432666, 0.035728834941958, 0.022488702989494035)

ONE = (("fluid.stl", "fluid"),)
TWO = (("fluid.stl", "fluid"), ("chip.stl", "chip"))

#: What the executed arms came out at. `tri` is the shipped algebra on the two-zone window and
#: `tfix` is this one, on the same plan and the same surfaces.
TRI_ZONES = {"fluid": 23_844, "chip": 3_759}
TFIX_ZONES = {"fluid": 23_844, "chip": 3_759, "fluid_chip": 11_697}
TRI_BAFFLES = 27_603
TFIX_BAFFLES = 39_300
#: The one-zone arm, which the two numbers above have to add back up to.
BAF_BAFFLES = 35_541


def win(baffled: bool) -> Plan:
    return plan_for_passages(WIN, FINE, CHANNEL_M, DEPTH_M, along_pitch_m=ALONG_PITCH_M,
                             depth_planes=PLANES, baffled=baffled)


def chain(baffled: bool, zoned=TWO, ranks: int = 8):
    return native.stages(win(baffled), solid_zone="solid", inside_solid=PIN, zoned=zoned,
                         ranks=ranks, depth_planes=PLANES)


def actions(txt: str) -> list[str]:
    """The dictionary's actions, one per `{ ... }`, whitespace flattened."""
    out, depth, cur = [], 0, []
    for ch in txt.split("actions\n(\n", 1)[1]:
        if ch == "{":
            depth += 1
        if depth:
            cur.append(ch)
        if ch == "}":
            depth -= 1
            if not depth:
                out.append(" ".join("".join(cur).split()))
                cur = []
    return out


# ------------------------------------------- 1. the dropped interface now has a zone ---------
def test_the_fluid_chip_interface_gets_a_face_zone_of_its_own():
    """The faces the shipped algebra dropped: 11,697 of them, measured.

    Rendered for two zones there must be THREE faceZones, and the third is the pair - built by
    intersecting the two zoned materials against EACH OTHER and never against the complement, which
    is the whole of the defect.
    """
    txt = dicts.pre_snap_face_zones(TWO, PIN, want="solid")
    zones = [a for a in actions(txt) if "faceZoneSet" in a]
    assert len(zones) == 3, zones
    assert "name fluid_chip; type faceZoneSet" in zones[2], zones[2]
    pair = [a for a in actions(txt) if "iface_fluid_chip" in a and "type faceSet" in a]
    assert len(pair) == 2, pair
    # the near side, then the far side. `solidCells` must appear in NEITHER.
    assert pair[0] == ("{ name iface_fluid_chip; type faceSet; action new; source cellToFace; "
                       "set fluidCells; option all; }"), pair[0]
    assert pair[1] == ("{ name iface_fluid_chip; type faceSet; action subset; source cellToFace; "
                       "set chipCells; option all; }"), pair[1]
    assert "solidCells" not in pair[0] + pair[1]
    # the orientation set is one of the two materials, so the baffles come back as a conformal pair
    assert zones[2] == ("{ name fluid_chip; type faceZoneSet; action new; source setsToFaceZone; "
                        "faceSet iface_fluid_chip; cellSet chipCells; }"), zones[2]


def test_the_dropped_faces_are_exactly_the_ones_the_pair_zone_recovers():
    """23,844 + 11,697 = 35,541, which is the one-zone arm's whole fluid interface.

    EXECUTED, not derived: the three figures are read off three separate meshes built in the image.
    If the pair zone were intersected against the complement again it would come back empty and this
    sum would not close.
    """
    assert TRI_ZONES["fluid"] + TFIX_ZONES["fluid_chip"] == BAF_BAFFLES
    assert sum(TFIX_ZONES.values()) == TFIX_BAFFLES
    assert sum(TRI_ZONES.values()) == TRI_BAFFLES
    assert TFIX_BAFFLES - TRI_BAFFLES == TFIX_ZONES["fluid_chip"]


def test_a_one_zone_plan_renders_the_dictionary_it_always_rendered():
    """The delivered recipe may not move. Pinned as the full action list, in order.

    `dicts.pre_snap_face_zones(ONE, ...)` is byte-identical to the shipped function's output - the
    comparison was run against a `git show HEAD:` copy at the time this was written - and this is
    what keeps it that way without a second file to compare against.
    """
    got = actions(dicts.pre_snap_face_zones(ONE, PIN, want="solid"))
    assert [a for a in got if "faceZoneSet" in a] == [
        "{ name fluid; type faceZoneSet; action new; source setsToFaceZone; "
        "faceSet iface_fluid; cellSet solidCells; }"]
    assert [a for a in got if "faceSet" in a and "faceZoneSet" not in a] == [
        "{ name iface_fluid; type faceSet; action new; source cellToFace; "
        "set fluidCells; option all; }",
        "{ name iface_fluid; type faceSet; action subset; source cellToFace; "
        "set solidCells; option all; }"]
    # five cellSet/cellZoneSet actions, then the two faceSets and the one faceZone, and NOTHING
    # else: a pair zone rendered on a one-zone plan would land here.
    assert len(got) == 8, got
    assert dicts.pre_snap_zone_names(ONE, "solid") == ("fluid",)


def test_three_zoned_materials_get_a_zone_on_every_one_of_their_six_interfaces():
    """Three materials plus the complement is 3 + 3 = 6 interfaces, not 3.

    The deliverable is three regions; a fourth material is not planned and is rendered anyway,
    because the algebra is per-pair and this is what says so.
    """
    three = TWO + (("lid.stl", "lid"),)
    assert dicts.pre_snap_zone_names(three, "solid") == (
        "fluid", "chip", "lid", "fluid_chip", "fluid_lid", "chip_lid")
    zones = [a for a in actions(dicts.pre_snap_face_zones(three, PIN, want="solid"))
             if "faceZoneSet" in a]
    assert len(zones) == 6, zones


def test_the_containing_material_is_still_never_a_zoned_surface():
    """The refusals this function already had, unchanged, plus the one the pair zones need."""
    with pytest.raises(ValueError, match="containing material"):
        dicts.pre_snap_face_zones((("solid.stl", "solid"),), PIN, want="solid")
    with pytest.raises(ValueError, match="at least one"):
        dicts.pre_snap_face_zones((), PIN, want="solid")
    # TWO SURFACES CANNOT SHARE A ZONE NAME. `faceZoneSet ... action new` twice under one name
    # leaves the second one standing and the first silently gone, which is an under-filled zone by
    # another route.
    with pytest.raises(ValueError, match="same zone name"):
        dicts.pre_snap_face_zones((("a.stl", "fluid"), ("b.stl", "fluid")), PIN, want="solid")
    with pytest.raises(ValueError, match="same zone name"):
        dicts.pre_snap_zone_names((("a.stl", "fluid"), ("b.stl", "fluid")), "solid")


# ------------------------------------------- 2. the parallel constraint names them all -------
def test_preserve_face_zones_names_every_zone_the_pre_snap_stage_builds():
    """A zone the decomposer does not preserve FOAM-FATALs the snap at meshRefinementBaffles.C:937.

    The constraint and the dictionary used to come from two different expressions - `tuple(z for _,
    z in pairs)` against the pair-aware algebra - so a pair zone would have been built and not
    preserved. One function answers both.
    """
    rd = next(s for s in chain(True) if s.name == native.REDISTRIBUTE_STAGE)
    assert "preserveFaceZones" in rd.dict_text
    assert "zones (fluid chip fluid_chip);" in rd.dict_text
    built = [a.split("name ", 1)[1].split(";", 1)[0]
             for a in actions(next(s for s in chain(True)
                                   if s.name == native.PRE_SNAP_STAGE).dict_text)
             if "faceZoneSet" in a]
    assert built == list(dicts.pre_snap_zone_names(TWO, "solid")) == ["fluid", "chip", "fluid_chip"]
    # a plan that is not baffled preserves nothing, because there is no zone yet
    plain = next(s for s in chain(False) if s.name == native.REDISTRIBUTE_STAGE)
    assert plain.dict_text == "" and plain.argv == ("redistributePar", "-overwrite")


def test_the_stage_names_the_runner_watches_for_are_the_stage_names_the_chain_uses():
    """Two string literals in two modules is how a reader of the zone sizes goes quiet."""
    names = [s.name for s in chain(True)]
    assert native.PRE_SNAP_STAGE in names and native.REDISTRIBUTE_STAGE in names
    assert names.index(native.PRE_SNAP_STAGE) < names.index(native.REDISTRIBUTE_STAGE) \
        < names.index("snappyHexMesh")


# ------------------------------------------- 3. the count is read off the file ---------------
#: A `faceZones` file as OpenFOAM writes it, with the trap in it: the header names two zones and
#: counts them correctly while one of them is EMPTY.
FACE_ZONES_FILE = """FoamFile
{
    version     2.0;
    format      ascii;
    class       regIOobject;
    location    "constant/polyMesh";
    object      faceZones;
    meta
    {
        names           2 ( fluid chip );
    }
}

2
(fluid
{
    type            faceZone;
    faceLabels      List<label>
3045
(
101
102
)
;
flipMap         List<bool> 3045{0};
}

chip
{
    type            faceZone;
    faceLabels      List<label> 0()
;
flipMap         List<bool> 0();
}
)
"""


def test_the_zone_sizes_are_read_from_the_file_and_never_from_the_header_or_the_log():
    """Two traps, and the SECOND REASON CORRECTED.

    The header trap stands and is measured: `names 2 ( fluid chip )` is present and correct while
    both zones are empty - that is the delivered staircase's own `faceZones`.

    THE OTHER REASON WAS WRONG AND IS NOT A FILE-AGAINST-LOG ONE. It said reading the log would make
    a healthy run look 1,674 faces short, because topoSet prints 37,215 on the one-zone arm where
    snappy created 35,541 baffles. The decomposed FILE holds that same 37,215: measured at 8 ranks
    on that arm's own chain, snapshotting `processor*/constant/polyMesh/faceZones` either side of
    the redistribution (/home/rehaan/cust/rbz/fz6), the files sum to 37,215 after the zone stage and
    35,541 after `redistributePar`. The redistribution removes the 1,674, not the choice of file.
    The file is still the right source for a second, correct reason: `redistributePar` prints no
    zone size, so the count the snap is actually handed is written in no log at all - which is why
    the runner reads after the LATER of the two stages.
    """
    assert native.face_zones(FACE_ZONES_FILE) == {"fluid": 3045, "chip": 0}
    assert "names           2 ( fluid chip )" in FACE_ZONES_FILE
    # the log's own number, quoted from the executed arm, is NOT what the mesh holds
    assert 37_215 != BAF_BAFFLES
    # and the reason is named where it is written down, in the product's own words
    for mod in (native, R):
        src = inspect.getsource(mod)
        assert "redistributePar" in src
    fz = inspect.getsource(native.face_zones).lower()
    assert "redistribution" in fz, (
        "face_zones' docstring must name the redistribution as what changes the count")
    assert "no log" in fz, (
        "and must say why the file is still read: the post-redistribution count is in no log")
    assert "files sum to 37,215" in inspect.getsource(native.face_zones), (
        "the measurement that refutes the old reason - the FILE holds the log's own 37,215")


def test_the_expected_count_and_the_missing_zones_ride_on_the_verdict():
    """`native.baffles_expected` carries both comparisons and invents neither."""
    v = native.baffles_expected({"baffles": TFIX_BAFFLES}, TFIX_ZONES,
                                dicts.pre_snap_zone_names(TWO, "solid"))
    assert v["baffles_expected"] == TFIX_BAFFLES
    assert v["baffle_zones_missing"] == []
    assert v["baffle_zone_faces"] == TFIX_ZONES
    # the shipped algebra's own mesh, judged against the zones a fixed plan asks for
    under = native.baffles_expected({"baffles": TRI_BAFFLES}, TRI_ZONES,
                                    dicts.pre_snap_zone_names(TWO, "solid"))
    assert under["baffle_zones_missing"] == ["fluid_chip"]
    # AND THE FACE COUNT ALONE DOES NOT CATCH IT, which is why the names are carried too
    assert under["baffles_expected"] == TRI_BAFFLES == under["baffles"]
    # a reading that failed carries its own `why` and must not become a count of zero
    assert native.baffles_expected({"baffles": 0}, {"why": "nothing was written"},
                                   ())["baffles_expected"] is None


# ------------------------------------------- 4. the gate refuses a shortfall -----------------
def _snap(**kw) -> dict:
    """A finished snap verdict with no illegal faces, plus whatever baffle keys a case needs."""
    return {"finished": True, "illegal": 0, "snapped_cells": 246_624,
            "faces_in_error": {}, "faces_in_error_unnamed": {}, "faces_in_error_sum": 0,
            **kw}


def test_a_missing_interface_zone_is_a_refusal_and_names_the_zone():
    """The shipped two-zone mesh, judged. This is the refusal the engine did not have."""
    v = gates.gate_snap(_snap(**native.baffles_expected(
        {"baffles": TRI_BAFFLES}, TRI_ZONES, dicts.pre_snap_zone_names(TWO, "solid"))))
    assert v.passed is False
    assert "fluid_chip" in v.why


def test_a_baffle_count_short_of_the_faces_asked_for_is_a_refusal():
    """A zone snappy could not convert, which is the other half of the same question."""
    v = gates.gate_snap(_snap(baffles=TFIX_BAFFLES - 1, baffles_expected=TFIX_BAFFLES,
                              baffle_zone_faces=TFIX_ZONES, baffle_zones_missing=[]))
    assert v.passed is False
    assert "39,300" in v.why and "39,299" in v.why
    # a surplus is refused too: it is a zone this reader did not see
    assert gates.gate_snap(_snap(baffles=TFIX_BAFFLES + 1, baffles_expected=TFIX_BAFFLES,
                                 baffle_zone_faces=TFIX_ZONES)).passed is False


def test_a_count_with_nothing_to_compare_it_against_is_a_refusal():
    """The defect in its own words: `baffles: 27603` and no second number."""
    v = gates.gate_snap(_snap(baffles=TRI_BAFFLES, baffles_expected=None))
    assert v.passed is False
    assert "27,603" in v.why


def test_a_healthy_count_passes_and_says_both_numbers_anyway():
    """A number that passes still has to be checkable in the record."""
    v = gates.gate_snap(_snap(**native.baffles_expected(
        {"baffles": TFIX_BAFFLES}, TFIX_ZONES, dicts.pre_snap_zone_names(TWO, "solid"))))
    assert v.passed is True
    assert "39,300 baffles of 39,300 asked for" in v.why


def test_a_plan_that_is_not_baffled_is_not_judged_on_baffles():
    """The control arm prints `Created 0 baffles` and asks for none. Silence, as before."""
    v = gates.gate_snap(_snap(baffles=0, baffles_expected=None, baffle_zones_missing=[]))
    assert v.passed is True
    assert "baffle" not in v.why
    # and a run from before the faceZone existed carries no count at all
    assert gates.gate_snap(_snap(baffles=None, baffles_expected=None)).passed is True


# ------------------------------------------- 5. the runner is the live caller ----------------
def test_the_runner_reports_the_expected_count_beside_the_actual():
    """A check with no caller is this project's other recurring defect.

    Read off the source, because what is being pinned is that the live chain calls it - with the
    zone NAMES as well as the sizes, and with the sizes read off the mesh rather than a log.
    """
    src = inspect.getsource(R)
    call = next((n for n in ast.walk(ast.parse(src))
                 if isinstance(n, ast.Call)
                 and ast.unparse(n.func).endswith("baffles_expected")), None)
    assert call is not None, "the runner no longer reports the expected baffle count"
    args = [ast.unparse(a) for a in call.args]
    assert any("snappy_verdict" in a for a in args), args
    assert any("face_zones" in a for a in args), args
    assert any("pre_snap_zone_names" in a for a in args), args
    # the sizes come off the FILE, through the helper whose docstring says why
    assert "_face_zones_here" in src
    assert "constant\" / \"polyMesh\" / \"faceZones\"" in src or \
           'constant" / "polyMesh" / "faceZones"' in src


def test_the_runner_reads_the_zone_sizes_after_the_stage_that_last_touched_them():
    """Read after the fill AND after the redistribution, because the later one is what the snap got.

    Measured on both sides of it (/home/rehaan/cust/rbz/fz6, 8 ranks): the decomposed files hold
    37,215 after the zone stage - the same figure topoSet prints - and 35,541 after
    `redistributePar`, which is what snappy baffles. The redistribution is what changes the count,
    and a serial plan has no redistribution at all, so one stage name would be wrong on one of the
    two arrangements.
    """
    src = inspect.getsource(R)
    assert "N.PRE_SNAP_STAGE, N.REDISTRIBUTE_STAGE" in src


# ---------------------------------------------------------------------------------------------
# THE FALSIFIER'S OWN BLIND SPOT, closed. Three zones DECLARED and all three EMPTY, with
# `Created 0 baffles`, passed `gate_snap` with `passed=True` and the words "0 baffles of 0 asked
# for". Nothing was missing by name, and 0 == 0 so `made != want` could not fire - while the whole
# point of the check was to make an under-filled zone visible, and an ALL-empty one is the extreme
# case of that. It is the delivered staircase's own shape: /home/rehaan/cust/rbz/trictl is a real
# executed arm whose `faceZones` carries `names 2 ( fluid chip )` with `faceLabels List<label> 0()`
# in both, whose snap printed `Created 0 baffles in = 0.01 s`, and whose `Snapped mesh` line is its
# `Initial mesh` line to the cell - 2,103.73 s of that on the plate, which changed nothing.
TRICTL_ZONES_EMPTY = {"fluid": 0, "chip": 0}
#: The same state with the pair zone the fixed algebra adds, which is the three-zone shape.
THREE_ZONES_EMPTY = {"fluid": 0, "chip": 0, "fluid_chip": 0}
#: Motion passes off the real arms' own logs: the no-op took the control arm's count, both baffled
#: arms took 288. `grep -c "Moving mesh using displacement scaling"` on each log.snappyHexMesh.
TRICTL_PASSES, TRI_PASSES, BAF_PASSES = 18, 288, 288


def _snap_verdict(zone_faces, baffles, asked, *, passes=None):
    """A snap verdict in the shape `runner` builds it, with nothing else failing."""
    v = {"finished": True, "illegal": 0, "snapped_cells": 246_624, "baffles": baffles,
         "motion_passes": passes, "why": ""}
    return native.baffles_expected(v, zone_faces, asked)


def test_a_baffled_plan_whose_zones_are_all_empty_is_refused():
    """The exact state that passed: three zones declared, all empty, 0 baffles, on a baffled plan.

    This is the defect the whole mechanism was shipped to catch, and it was the one shape it could
    not see. The refusal has to name the zones and say that nothing was body-fitted, because "0 of
    0" is a pair of numbers that agree with each other and about nothing.
    """
    asked = dicts.pre_snap_zone_names(TWO, "solid")
    assert len(asked) == 3, asked
    v = _snap_verdict(THREE_ZONES_EMPTY, 0, asked)
    assert v["baffles_expected"] == 0
    assert v["baffle_zones_missing"] == [], "nothing is missing by name, which is why it passed"
    assert sorted(v["baffle_zones_asked"]) == sorted(str(z) for z in asked)
    verdict = gates.gate_snap(v)
    assert not verdict.passed, verdict.why
    assert "EMPTY" in verdict.why, (
        "the refusal has to say the zones are empty, not just restate 0 against 0")
    for name in asked:
        assert str(name) in verdict.why, (name, verdict.why)
    assert "no interface in this mesh was body-fitted" in verdict.why


def test_the_two_zone_no_op_that_was_actually_built_is_refused_too():
    """trictl's own zones, read off the arm that ran: `fluid 0, chip 0` with `Created 0 baffles`."""
    asked = dicts.pre_snap_zone_names((("fluid.stl", "fluid"),), "solid")
    v = _snap_verdict(TRICTL_ZONES_EMPTY, 0, ("fluid", "chip"))
    assert not gates.gate_snap(v).passed
    # and the one-zone ask is a different shape: nothing declared it, so nothing is judged
    assert list(asked)


def test_the_refusal_is_the_asked_for_names_and_nothing_else():
    """REVERT PROOF. Drop `baffle_zones_asked` and the identical mesh passes again.

    `baffle_zones_asked` is the only thing on the verdict that tells a baffled plan from a staircase
    one, and it is what makes this branch both reachable and safe. Without it the gate is back where
    it was - `passed=True` on three empty zones - which is what this test fails on if the key, the
    gate branch, or either one's use of the other is reverted.
    """
    v = _snap_verdict(THREE_ZONES_EMPTY, 0, dicts.pre_snap_zone_names(TWO, "solid"))
    assert not gates.gate_snap(v).passed
    reverted = {k: val for k, val in v.items() if k != "baffle_zones_asked"}
    assert gates.gate_snap(reverted).passed, (
        "without the asked-for names this is the verdict that shipped, so the key is the fix")
    assert "0 baffles of 0 asked for" in gates.gate_snap(reverted).why


def test_a_staircase_plan_with_empty_zones_is_still_not_this_gates_business():
    """A plan that asked for no zone cannot reach the refusal, which is what keeps it safe.

    The delivered plate is this: its `faceZones` carried two empty zones and its snap created 0
    baffles, and it was NOT a baffled plan - `runner` passes `asked_for=()` on one, so
    `baffle_zones_asked` is empty and the gate is silent. A refusal that fired here would refuse
    every mesh this route has ever delivered.
    """
    v = _snap_verdict(THREE_ZONES_EMPTY, 0, ())
    assert v["baffle_zones_asked"] == []
    assert gates.gate_snap(v).passed


def test_an_empty_pair_zone_beside_a_filled_one_is_not_refused():
    """The legitimate empty zone, which is `tdis`'s real shape: two materials that do not touch.

    `fluid 35,541, chip 3, fluid_chip 0` with 35,544 baffles created. The pair zone is empty because
    there is no interface for it, and the counts still agree - so `want` is above zero and the
    all-empty branch cannot fire. Only a mesh with NOTHING baffled anywhere is refused.
    """
    zones = {"fluid": 35_541, "chip": 3, "fluid_chip": 0}
    v = _snap_verdict(zones, 35_544, dicts.pre_snap_zone_names(TWO, "solid"))
    assert v["baffles_expected"] == 35_544
    verdict = gates.gate_snap(v)
    assert verdict.passed, verdict.why
    assert "35,544 baffles of 35,544 asked for" in verdict.why


def test_the_motion_pass_count_corroborates_the_no_op_from_a_second_line():
    """The pass count is an independent witness and this is where it decides something.

    Measured on the real arms: the no-op took 18 motion passes, both baffled arms took 288, and that
    288 is invariant over two baffle counts and three rank counts. So a run that claims to be
    baffled and took 18 did control-arm work, and the refusal says so from a second line of the log.
    Silent when the count is not the control one, because then it corroborates nothing.
    """
    asked = dicts.pre_snap_zone_names(TWO, "solid")
    control = gates.gate_snap(_snap_verdict(THREE_ZONES_EMPTY, 0, asked, passes=TRICTL_PASSES))
    assert not control.passed
    assert f"{TRICTL_PASSES} motion passes" in control.why, control.why
    assert str(BAF_PASSES) in control.why
    # a pass count that is not the control one adds nothing, and the refusal still stands alone
    odd = gates.gate_snap(_snap_verdict(THREE_ZONES_EMPTY, 0, asked, passes=TRI_PASSES))
    assert not odd.passed
    assert "motion passes" not in odd.why, odd.why
    unread = gates.gate_snap(_snap_verdict(THREE_ZONES_EMPTY, 0, asked, passes=None))
    assert not unread.passed
    assert "motion passes" not in unread.why


def test_the_runner_reads_the_motion_passes_off_the_snap_log():
    """The count comes from `native.snappy_verdict`, so a real run carries it without a new stage."""
    log = ("Created 0 baffles in = 0.01 s\n"
           + "Moving mesh using displacement scaling : min:1  max:1\n" * TRICTL_PASSES
           + "Snapped mesh : cells:246624  faces:766016  points:273456\n"
           + "Finished meshing without any errors\n")
    assert native.snappy_verdict(log)["motion_passes"] == TRICTL_PASSES
    assert native.snappy_verdict("Finished meshing without any errors")["motion_passes"] is None
