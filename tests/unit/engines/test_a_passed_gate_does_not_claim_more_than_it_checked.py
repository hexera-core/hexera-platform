"""A gate that PASSED is published saying what it checked, and not more than that.

WHY THIS EXISTS. Job 79e1a3e4 (2026-12-16) delivered the real Corintis cold plate at 279,286,964
cells. Its own mesh_manifest.json carries `checkmesh_verdict: "failed"`, `mesh_ok: false` and ten
named failed checks - both checkMesh logs end "Failed 5 mesh checks." - and all nine of this
engine's declared gates PASS on that workspace. So the executor published every one of their
`proves` sentences as an affirmative tick, among them:

    "Both the coolant and the metal clear the quality bars this engine requires"
    "The coolant has a way in and a way out, with faces behind both"

The first is false about a mesh that failed five checks per region: this gate only ever checked
the engine's own declared GATING criteria, and over mesh quality that is FATAL_TOPOLOGY alone -
non-orthogonality, skewness, interpolation weight and volume ratio are all declared advisory, and
checkMesh's own verdict is not a criterion at all. The second went on the page over a manifest
recording `coolant_flowable: false` - which does not mean sealed: that flag counts the faces
behind the inlet and outlet the PORT PLAN named, the plan named neither (the customer declared
both openings as `opening`), and the coolant is in fact open with 1,365 and 1,394 faces on its two
mouths.

NO BAR IS ADDED HERE AND NONE IS MOVED. Both gates still pass exactly the meshes they passed
before; what changes is what the tick says.
"""
from __future__ import annotations

import json

import pytest

from meshpipeline.engines.cfmesh_conjugate import finalize as F
from meshpipeline.engines.cfmesh_conjugate import gates as G
from meshpipeline.engines.cfmesh_conjugate.conjugate import FLUID_REGION
from meshpipeline.engines.gates import UNSTATED, GateCtx, GateSpec, passed_statement

from test_conjugate_row import REPORT, _Ctx, _manifest, case  # noqa: F401

#: Job 79e1a3e4's own quality block, the keys this file reads, verbatim from
#: /srv/workspaces/79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a/generation_1/attempt_1/mesh_manifest.json
PLATE_QUALITY: dict = {
    "cells": 279286964,
    "fatal": [],
    "mesh_ok": False,
    "checkmesh_verdict": "failed",
    "checkmesh_failed_names": [
        "fluid:***Error in face tets: 2 faces with low quality or negative volume "
        "decomposition tets.",
        "fluid:***Cells with small determinant (< 0.001) found, number of cells: 71529",
        "fluid:***Concave cells (using face planes) found, number of cells: 1339131",
        "fluid:***Faces with small interpolation weight (< 0.05) found, number of faces: 82041",
        "fluid:***Faces with small volume ratio (< 0.01) found, number of faces: 3",
        "solid:***Error in face tets: 8 faces with low quality or negative volume "
        "decomposition tets.",
        "solid:***Cells with small determinant (< 0.001) found, number of cells: 16464",
        "solid:***Concave cells (using face planes) found, number of cells: 401",
        "solid:***Faces with small interpolation weight (< 0.05) found, number of faces: 6",
        "solid:***Faces with small volume ratio (< 0.01) found, number of faces: 11",
    ],
    "concave_cells": 1339532,
    "small_determinant_cells": 87993,
    "coolant_ports_declared": False,
    "coolant_inlet_faces": 0,
    "coolant_outlet_faces": 0,
}


def _gate(key: str) -> GateSpec:
    return next(g for g in G.CONJUGATE_GATES if g.key == key)


def _said(key: str, quality: dict) -> str:
    """What the executor publishes for this gate when it PASSES (pipeline/executor.run_gates)."""
    return passed_statement(_gate(key), GateCtx(workspace=".", engine="cfmesh_conjugate",
                                                manifest={"quality": dict(quality)}))


# #
# (1) the quality floor
# #
def test_the_quality_floor_does_not_claim_the_mesh_clears_quality_bars_it_never_checked():
    """THE DECLARED SENTENCE ITSELF. It is what is published when the gate FAILS and what every
    other reader of the row quotes, so the over-claim has to come out of it and not only out of
    the per-run statement below."""
    proves = _gate("quality_floor").proves
    assert "clear the quality bars this engine requires" not in proves, proves
    assert "fatal topology" in proves, proves


def test_the_quality_floor_tick_says_checkmesh_failed_when_it_did():
    said = _said("quality_floor", PLATE_QUALITY)
    assert said.lower().startswith("checkmesh failed"), said
    assert "5 of its own checks on the coolant and 5 on the metal" in said, said
    # ...and it still says what DID pass, because that is real and the gate did pass
    assert "fatal topology defect" in said, said


def test_the_quality_floor_tick_is_affirmative_when_checkmesh_passed():
    said = _said("quality_floor", {**PLATE_QUALITY, "checkmesh_verdict": "ok",
                                   "checkmesh_failed_names": []})
    assert "Mesh OK on both regions" in said, said
    assert "failed" not in said.lower(), said


def test_a_mesh_no_checkmesh_judged_is_not_published_as_one_that_passed():
    """The third state. `finalize.quality_of` publishes the verdict only when EVERY region reached
    one, so an absent key means a region nobody judged - which must not read as a pass."""
    bare = {k: v for k, v in PLATE_QUALITY.items()
            if k not in ("checkmesh_verdict", "checkmesh_failed_names")}
    said = _said("quality_floor", bare)
    assert "no verdict" in said, said
    assert "nothing here says it passed its own checks" in said, said


def test_the_tick_is_a_sentence_when_a_failed_verdict_named_no_check():
    """A FAILED VERDICT WITH NO *** LINES IS REACHABLE, not malformed input.
    `conjugate.checkmesh_verdict` reaches CHECKMESH_FAILED from the failed-check COUNT alone - the
    count and the *** lines are two independent readings of one log, which is why that file keeps
    them apart - so `checkmesh_failed_names` can be empty under `checkmesh_verdict: failed`. The
    tick read "checkMesh failed , and no bar this engine gates on refuses that"."""
    said = _said("quality_floor", {**PLATE_QUALITY, "checkmesh_failed_names": []})
    assert said.lower().startswith("checkmesh failed"), said
    assert " ," not in said and "  " not in said, said
    assert "checks of its own on this mesh" in said, said
    # and the sentence still says what DID pass
    assert "fatal topology defect" in said, said


# #
# (2) the flowable gate, and the flag under it
# #
def test_a_part_that_declared_no_port_is_not_told_its_coolant_has_a_way_in():
    said = _said("flowable", PLATE_QUALITY)
    assert "has a way in and a way out" not in said, said
    assert "Nothing declared an inlet or an outlet" in said, said
    assert "unassigned patches" in said, said


def test_a_plumbed_coolant_is_still_told_it_is_plumbed():
    said = _said("flowable", {"coolant_ports_declared": True, "coolant_flowable": True,
                              "coolant_inlet_faces": 128, "coolant_outlet_faces": 128})
    assert "has a way in and a way out, with faces behind both" in said, said
    assert "128 on the inlet" in said, said


def test_the_flowable_flag_is_absent_when_nothing_declared_a_port(case):  # noqa: F811
    """A CONJUNCTION OVER AN ABSENT INPUT IS NOT A MEASUREMENT. `coolant_flowable: false` on job
    79e1a3e4 was read by everyone as "this coolant is sealed"; the coolant is open."""
    report = json.loads(json.dumps(REPORT))
    report["ports"] = None
    q = F.quality_of(case, report)
    assert q["coolant_ports_declared"] is False
    assert "coolant_flowable" not in q, q.get("coolant_flowable")
    # the counts stay, because 0 of 0 declared ports is a true count and a reader wants it
    assert q["coolant_inlet_faces"] == 0 and q["coolant_outlet_faces"] == 0


def test_the_flowable_flag_is_still_published_when_a_port_was_declared(case):  # noqa: F811
    q = F.quality_of(case, REPORT)
    assert q["coolant_ports_declared"] is True
    assert q["coolant_flowable"] is True


def test_neither_gate_changed_what_it_decides(case):  # noqa: F811
    """THE WHOLE POINT OF THE CHANGE IS THAT NOTHING IS REFUSED THAT WAS NOT REFUSED BEFORE."""
    man = {**_manifest(case), "quality": F.quality_of(case, REPORT)}
    for key in ("quality_floor", "flowable"):
        ok, why = _gate(key).check(_Ctx(case, man))
        assert ok, f"{key}: {why}"
    sealed = json.loads(json.dumps(REPORT))
    sealed["regions"][FLUID_REGION]["patches"] = {"fluid_to_solid": 93600}
    man = {**_manifest(case), "quality": F.quality_of(case, sealed)}
    ok, why = _gate("flowable").check(_Ctx(case, man))
    assert not ok and "no inlet and no outlet" in why, why


# #
# (3) the mechanism, which must never be able to fail a sound mesh
# #
def test_a_gate_with_no_statement_of_its_own_is_published_as_it_always_was():
    g = GateSpec(key="k", check=lambda c: (True, ""), proves="P")
    assert passed_statement(g, GateCtx(workspace=".")) == "P"


def test_a_statement_that_crashes_never_falls_back_to_the_affirmative_sentence():
    """Falling back to `proves` is exactly the over-claim this exists to stop."""
    def boom(_ctx):
        raise RuntimeError("no")

    g = GateSpec(key="k", check=lambda c: (True, ""), proves="everything is fine", says=boom)
    said = passed_statement(g, GateCtx(workspace="."))
    assert said == UNSTATED.format(key="k")
    assert "everything is fine" not in said


@pytest.mark.parametrize("key", [g.key for g in G.CONJUGATE_GATES])
def test_every_gate_in_the_row_states_something_on_the_real_plate(key):
    """A statement is a TRUST surface: an empty one, or the internal key, is not evidence."""
    said = _said(key, PLATE_QUALITY)
    assert said and said != key, said
    assert "could not be stated" not in said, said
