# Responsibility: Hold that the two conjugate gates that used to pass on an unmeasured reading refuse instead, and that neither over-fires on a case that WAS measured.
# Boundaries: finalize._region_boundary / empty_patches / unreadable_boundaries / pieces_unjudged and gates._gate_named_patches / _gate_coolant_pieces, over boundary files written into tmp_path. Nothing here meshes anything or opens a real mesh.
"""AN UNREAD BOUNDARY FILE AND AN UNDECLARED PASSAGE COUNT ARE NOT PASSES.

Both defects have the same shape - a gate that proves something reported it proved when nothing
had been measured - and both reach the customer as a tick on the list of checks their mesh
survived (`pipeline/executor` publishes `GateSpec.proves` for every gate that returns True).

THE BOUNDARY ONE. `finalize._region_boundary` returned `[]` for a region whose
`constant/<region>/polyMesh/boundary` was missing, unparseable, or held no patches, which is the
same `[]` a clean region returns. `empty_patches` therefore came back `[]`, and `[]` is this
list's spelling of "every named boundary has a surface behind it" for BOTH of its readers: the
declared `empty_patches` criterion (op="empty", GATING) and `gates._gate_named_patches`. So a
region whose patch table had never been opened cleared the boundary gate, and
`quality.mesh_ok` - whose conjunction includes `not blank` - came out true on the same nothing.

THE PIECE-COUNT ONE. `coolant_pieces_expected <= 0` short-circuited in two places at once:
`gates._gate_coolant_pieces` returned True, and `finalize._pieces_short` returned `[]` into the
gating `coolant_pieces_short` criterion. The sibling gate on the same part's figures already drew
this line - `_gate_coolant_volume` refuses `coolant_expected_m3 <= 0` with "the case carries no
coolant volume from the CAD to compare the mesh against" - and the piece count is the second,
independent reading of that same question, the one that catches the right total volume found in
the wrong number of places.

WHAT NO PRODUCTION RUN CAN REACH, because the owner has a delivered customer mesh and needs the
blast radius: `plan.plan_for` takes the count from `cad.fluid_volume`, which returns no record at
all for a part with no passages (`if not x.passages: return None`), and `ConjugatePlan`
has no default for `expect_fluid_pieces`, so `read_plan` raises on a plan that omits it. The only
way to a zero is a hand-built plan or manifest. Job cba7ac69, the delivered 279,286,964-cell
plate, carries a declared count and both of its regions' boundary files, so neither change
touches its verdict.

The pre-fix modules were loaded out of git and both assertions below went the other way - the
boundary list came back `[]` and both gates returned True. That proof is in the stream's report,
not in this file: a test that shells out to git is a test about the checkout.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.engines.cfmesh_conjugate import finalize as F
from meshpipeline.engines.cfmesh_conjugate import gates as G
from meshpipeline.engines.cfmesh_conjugate.conjugate import FLUID_REGION, SOLID_REGION

#: The measured unit cell's two regions, as `splitMeshRegions` leaves their boundary files: the
#: coolant's two named ports, its wall and its side of the coupling, and the metal's wall and the
#: other side of the same 93,600 faces.
FLUID_PATCHES = {"coolant_in": ("patch", 128), "coolant_out": ("patch", 128),
                 "wall": ("wall", 20000), "fluid_to_solid": ("mappedWall", 93600)}
SOLID_PATCHES = {"wall": ("wall", 40000), "solid_to_fluid": ("mappedWall", 93600)}

#: The same run's report, trimmed to what `quality_of` reads. `expect_fluid_pieces` is 1 because
#: the unit cell has one passage - the DECLARED case, which must keep passing unchanged.
REPORT = {
    "ok": True,
    "regions": {
        FLUID_REGION: {"cells": 166400, "volume_m3": 2.44473e-9, "pieces": 1, "mesh_ok": True},
        SOLID_REGION: {"cells": 495376, "volume_m3": 6.00527e-9, "pieces": 1, "mesh_ok": True},
    },
    "interface_faces_fluid": 93600, "interface_faces_solid": 93600,
    "plan": {"background_cell_m": 2e-4, "levels": 3, "cells_across": 4, "volume_tol": 0.1989,
             "narrowest_m": 1e-4, "expect_fluid_volume_m3": 2.44e-9, "expect_fluid_pieces": 1},
}


def _write_boundary(polymesh: Path, patches: dict) -> None:
    """A polyMesh/boundary file in the shape `polymesh_surface.read_boundary_patches` reads."""
    polymesh.mkdir(parents=True, exist_ok=True)
    body = ["FoamFile\n{\n    version 2.0;\n}\n", f"{len(patches)}\n(\n"]
    start = 0
    for name, (of_type, n) in patches.items():
        body.append(f"    {name}\n    {{\n        type {of_type};\n"
                    f"        nFaces {n};\n        startFace {start};\n    }}\n")
        start += n
    body.append(")\n")
    (polymesh / "boundary").write_text("".join(body))


@pytest.fixture
def case(tmp_path: Path) -> Path:
    """A delivered two-region case with both regions' boundary files written."""
    _write_boundary(tmp_path / "constant" / FLUID_REGION / "polyMesh", FLUID_PATCHES)
    _write_boundary(tmp_path / "constant" / SOLID_REGION / "polyMesh", SOLID_PATCHES)
    return tmp_path


class _Ctx:
    """A gate context over a quality dict, which is all these two gates read."""

    def __init__(self, quality: dict):
        self._q = quality

    def manifest_or_load(self) -> dict:
        return {"quality": self._q}


# --------------------------------------------------------------- the boundary nobody could read

def test_the_premise_a_read_case_reports_no_empty_patch_and_the_gate_passes(case):
    """The control. Every patch in both regions has faces, so this list is EMPTY because it was
    measured - and the two meanings of empty are the whole defect, so the control has to be here
    for the three cases below to say anything."""
    assert F.empty_patches(case) == []
    assert F.unreadable_boundaries(F.empty_patches(case)) == []
    ok, said = G._gate_named_patches(_Ctx(F.quality_of(case, REPORT)))
    assert ok is True and said == ""


def test_a_region_whose_boundary_file_is_missing_is_named_rather_than_passed(case):
    """THE DEFECT. Before the fix this list came back `[]` - the clean answer - and both of its
    readers define `[]` as "every named boundary has a surface behind it"."""
    (case / "constant" / FLUID_REGION / "polyMesh" / "boundary").unlink()
    blank = F.empty_patches(case)
    assert len(blank) == 1, blank
    assert FLUID_REGION in blank[0], "the finding names WHICH region was not read"
    assert F.BOUNDARY_UNREADABLE in blank[0]
    assert f"constant/{FLUID_REGION}/polyMesh/boundary" in blank[0], (
        "and the problem, by the path that was not there")
    assert F.unreadable_boundaries(blank) == blank


def test_a_boundary_file_that_names_no_patches_is_the_same_absence(case):
    """A split region always carries at least its own side of the coupling - 93,600 faces on this
    unit cell - so an empty patch table is a file that was opened and said nothing."""
    _write_boundary(case / "constant" / SOLID_REGION / "polyMesh", {})
    blank = F.empty_patches(case)
    assert len(blank) == 1 and SOLID_REGION in blank[0], blank
    assert F.BOUNDARY_UNREADABLE in blank[0]
    assert "names no patches" in blank[0], blank


def test_a_boundary_file_that_raises_on_the_way_in_is_the_same_absence(case, monkeypatch):
    """The third branch: the file is there and reading it throws. It was swallowed to a warning
    and an empty list, which is the one outcome that reads as a clean mesh."""
    from meshpipeline.engines.cfmesh_conjugate import polymesh_surface as PS

    def _boom(_polymesh):
        raise ValueError("boundary: could not locate list start in header")

    monkeypatch.setattr(PS, "read_boundary_patches", _boom)
    blank = F.empty_patches(case)
    assert len(blank) == 2, "both regions are reported, not just the first one"
    assert all(F.BOUNDARY_UNREADABLE in b for b in blank)
    assert "could not locate list start" in blank[0], (
        "the parser's own words travel, so the reader is not sent to guess")


def test_the_boundary_gate_refuses_a_region_it_could_not_read(case):
    """The gate that said "Every boundary you named has a surface behind it in the region that
    owns it" to a customer whose region had never been opened."""
    (case / "constant" / FLUID_REGION / "polyMesh" / "boundary").unlink()
    ok, said = G._gate_named_patches(_Ctx(F.quality_of(case, REPORT)))
    assert ok is False
    assert FLUID_REGION in said and F.BOUNDARY_UNREADABLE in said
    assert "came out of the split with no faces" not in said, (
        "an unreadable file is not the same finding as a patch with no faces, and the reader's "
        "next move is different")
    from meshpipeline.engines.gates import cause_of
    assert cause_of(said) == "engine_crashed", (
        "the mesh's own record was never written, which is what that cause is for - and it is "
        "the cause _gate_coolant_volume already gives the same class of absence")


def test_the_unreadable_region_is_said_before_a_patch_that_was_measured(case):
    """With both findings present, the absence has to be the sentence: the other list is then a
    verdict on one region out of two."""
    (case / "constant" / SOLID_REGION / "polyMesh" / "boundary").unlink()
    _write_boundary(case / "constant" / FLUID_REGION / "polyMesh",
                    {"coolant_in": ("patch", 0), "wall": ("wall", 20000),
                     "fluid_to_solid": ("mappedWall", 93600)})
    blank = F.empty_patches(case)
    assert f"{FLUID_REGION}:coolant_in" in blank, "the real empty patch is still on the list"
    ok, said = G._gate_named_patches(_Ctx(F.quality_of(case, REPORT)))
    assert ok is False
    assert SOLID_REGION in said and F.BOUNDARY_UNREADABLE in said, said


def test_a_named_patch_with_no_faces_keeps_its_own_refusal(case):
    """The gate's original job, unchanged: this is the regression arm for the branch above it."""
    _write_boundary(case / "constant" / FLUID_REGION / "polyMesh",
                    {"coolant_in": ("patch", 0), "wall": ("wall", 20000),
                     "fluid_to_solid": ("mappedWall", 93600)})
    assert F.empty_patches(case) == [f"{FLUID_REGION}:coolant_in"]
    ok, said = G._gate_named_patches(_Ctx(F.quality_of(case, REPORT)))
    assert ok is False
    assert "came out of the split with no faces" in said
    from meshpipeline.engines.gates import cause_of
    assert cause_of(said) == "contract_mismatch"


def test_the_delivered_patch_types_do_not_acquire_a_role_for_a_region_nobody_read(case):
    """`patch_types` IS the delivered boundary contract (`gates._gate_patch_contract`), so the
    sentinel must not reach it: a finding there would be read as a patch the mesh carries."""
    (case / "constant" / SOLID_REGION / "polyMesh" / "boundary").unlink()
    delivered = F.delivered_boundary_types(case, [])
    assert set(delivered) == {"coolant_in", "coolant_out", "wall"}, delivered
    assert not any(F.BOUNDARY_UNREADABLE in n for n in delivered), delivered


def test_mesh_ok_cannot_be_true_on_a_region_nobody_read(case):
    """A free consequence worth pinning: `mesh_ok`'s conjunction already includes `not blank`, so
    the sentinel carries into the one boolean the viewer's quality panel reads."""
    assert F.quality_of(case, REPORT)["mesh_ok"] is True, "the premise"
    (case / "constant" / FLUID_REGION / "polyMesh" / "boundary").unlink()
    assert F.quality_of(case, REPORT)["mesh_ok"] is False


# ------------------------------------------------------- the passage count nobody ever declared

def _undeclared() -> dict:
    """The same report with the plan's piece count taken out, which is the only way to a zero."""
    import copy

    report = copy.deepcopy(REPORT)
    report["plan"].pop("expect_fluid_pieces")
    return report


def test_an_undeclared_passage_count_is_published_as_unjudged(case):
    """THE DEFECT, on the manifest side. `coolant_pieces_short` was `[]` here, and the declared
    criterion over it is op="empty" and GATING, so the report card read a pass."""
    q = F.quality_of(case, _undeclared())
    assert q["coolant_pieces"] == 1, "the premise: the mesh's own count WAS measured"
    assert q["coolant_pieces_expected"] == 0, "and nothing says what to compare it against"
    assert q["coolant_pieces_unjudged"] == [F.PIECES_UNJUDGED]
    assert "passages" in F.PIECES_UNJUDGED, (
        "the row names the reading in the user's words, not a key")


def test_the_shortfall_row_stays_a_verdict_on_what_was_measured(case):
    """One key, one meaning. `coolant_pieces_short` is the shortfall and
    `coolant_pieces_unjudged` is the absence - the same split `layer_short` and
    `layer_floors_unjudged` already carry, and following it is the point."""
    q = F.quality_of(case, _undeclared())
    assert q["coolant_pieces_short"] == [], (
        "nothing fell short, because nothing was compared - and saying otherwise would give one "
        "row two meanings")
    declared = F.quality_of(case, REPORT)
    assert declared["coolant_pieces_short"] == []
    assert declared["coolant_pieces_unjudged"] == [], "a declared count IS judged"


def test_the_piece_gate_refuses_a_count_it_had_nothing_to_compare_against():
    """THE DEFECT, on the gate side. This returned True, so the executor published "The coolant
    is in as many connected pieces as your part has passages" as a check the mesh had survived."""
    ok, said = G._gate_coolant_pieces(_Ctx({"coolant_pieces": 1, "coolant_pieces_expected": 0}))
    assert ok is False
    assert "how many passages the part has" in said
    assert F.PIECES_UNJUDGED in said, "the refusal names the reading that was not taken"
    from meshpipeline.engines.gates import cause_of
    assert cause_of(said) == "engine_crashed", (
        "the same cause _gate_coolant_volume gives the same absence of the same part's figures")


def test_the_gate_and_the_manifest_share_one_spelling_of_the_absence(case):
    """Stated twice is how it came to be wrong twice. `pieces_unjudged` is the only test, and the
    gate reads it off the same quality dict the manifest published it from."""
    q = F.quality_of(case, _undeclared())
    assert F.pieces_unjudged(q) == q["coolant_pieces_unjudged"]
    assert G._gate_coolant_pieces(_Ctx(q))[0] is False


def test_a_declared_count_that_agrees_still_passes():
    """The regression arm: the gate's original pass must survive, or this change costs a mesh."""
    ok, said = G._gate_coolant_pieces(_Ctx({"coolant_pieces": 2, "coolant_pieces_expected": 2}))
    assert ok is True and said == ""


def test_a_declared_count_that_disagrees_still_refuses_with_its_sizes():
    """And the original refusal, with the sizes it was taught to hand over."""
    ok, said = G._gate_coolant_pieces(_Ctx({"coolant_pieces": 6, "coolant_pieces_expected": 2,
                                            "coolant_piece_cells": [91226027, 6666, 1, 1, 1,
                                                                    97217]}))
    assert ok is False
    assert "6 separate piece(s)" in said and "has 2" in said
    assert "91,226,027" in said, said
    from meshpipeline.engines.gates import cause_of
    assert cause_of(said) == "region_split", "an unchanged refusal keeps its unchanged cause"


# ------------------------------------------------------------------ the whole declared gate row
#
# WHICH GATE ACTUALLY REACHES THE USER, which is not the one that holds the sentence:
# `run_gates` stops at the FIRST blocking failure and `quality_floor` is second in the chain, so
# the boundary finding is said by the declared `empty_patches` criterion and the piece-count one
# by its own gate. Both carry the region or the reading by name, which is the whole point, and
# the control has to clear the entire row or this stream has cost a sound mesh its delivery.

def _whole_row(ws: Path, *, declare_pieces: bool = True) -> tuple[bool, str, str]:
    import copy
    import json

    from meshpipeline.engines.cfmesh_conjugate.gates import CONJUGATE_GATES
    from meshpipeline.engines.gates import GateCtx, run_gates

    for region in (FLUID_REGION, SOLID_REGION):
        (ws / "constant" / region / "polyMesh").mkdir(parents=True, exist_ok=True)
        (ws / "constant" / region / "polyMesh" / "owner").write_text("0\n")
    (ws / "constant" / "regionProperties").write_text(
        f"regions\n(\n    fluid       ({FLUID_REGION})\n    solid       ({SOLID_REGION})\n);\n")
    report = copy.deepcopy(_ROW_REPORT)
    if not declare_pieces:
        report["plan"].pop("expect_fluid_pieces")
    q = F.quality_of(ws, report)
    (ws / "mesh_manifest.json").write_text(json.dumps({
        "schema_version": "2.1", "geometry": {}, "patches": {}, "validation": {},
        "patch_types": {}, "cell_count": q["cells"], "quality": q}))
    ok, key, feedback = run_gates(CONJUGATE_GATES,
                                  GateCtx(workspace=ws, engine="cfmesh_conjugate"))
    return ok, key, str(feedback)


#: REPORT plus the readings the gates further down the row need - the ports and their face counts
#: for `flowable`, the conditioning minima for the quality floor, and 13 cells across so the
#: resolution row has nothing to say. Everything else is the same measured unit cell.
_ROW_REPORT: dict = {
    **REPORT,
    "regions": {
        FLUID_REGION: {**REPORT["regions"][FLUID_REGION],
                       "max_non_ortho": 1.2128, "max_skewness": 0.0321727,
                       "min_face_weight": 0.3, "min_vol_ratio": 0.3,
                       "patches": {"coolant_in": 128, "coolant_out": 128, "wall": 20000,
                                   "fluid_to_solid": 93600}},
        SOLID_REGION: {**REPORT["regions"][SOLID_REGION],
                       "max_non_ortho": 27.9932, "max_skewness": 0.546826,
                       "min_face_weight": 0.3, "min_vol_ratio": 0.3},
    },
    "ports": {"inlet": "ymin", "outlet": "ymax"},
    "patch_names": {"ymin": "coolant_in", "ymax": "coolant_out"},
    "plan": {**REPORT["plan"], "cells_across": 13},
}


def test_a_sound_case_still_clears_the_whole_declared_gate_row(case):
    """The cost arm. Both changes refuse an absence, and an absence is not what a good mesh has."""
    ok, key, said = _whole_row(case)
    assert ok is True, f"{key}: {said}"


def test_the_row_stops_on_the_region_nobody_read_and_names_it(case):
    (case / "constant" / FLUID_REGION / "polyMesh" / "boundary").unlink()
    ok, key, said = _whole_row(case)
    assert ok is False
    assert key == "quality_floor", (
        "the declared empty_patches criterion is reached before the named_patches gate, and it "
        "carries the finding as its `measured` value")
    assert FLUID_REGION in said and F.BOUNDARY_UNREADABLE in said, said


def test_the_row_stops_on_the_passage_count_nobody_declared_and_names_it(case):
    ok, key, said = _whole_row(case, declare_pieces=False)
    assert ok is False
    assert key == "coolant_pieces", said
    assert F.PIECES_UNJUDGED in said, said
