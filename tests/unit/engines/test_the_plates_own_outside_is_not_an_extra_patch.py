# Responsibility: Verify the patch_contract gate exempts the part's own outside by the name the
# engine RECORDED for it, and still refuses a declared port that was lost or renamed onto it.
# Boundaries: the record (finalize publishes, the gate reads) and the gate's verdict. What the
# outside is CALLED belongs to test_the_parts_outside_wears_the_name_the_user_gave_it.py.
#
# THE RUN THIS FILE EXISTS FOR. Job 79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a, session 77172cfa,
# engine cfmesh_conjugate, driven end to end as a customer on the real Corintis CAD
# (ColdPlateAssembly_CLEAN.step, 15,883,539 bytes) on 2026-12-16. The Celery task succeeded in
# 7,593.912345110999 s on an n2-highmem-64. Intake approved EXACTLY two boundaries - mouth_1 and
# mouth_2, both type opening - and the mesh delivered BOTH, under exactly those names and exactly
# those types, plus the plate's own skin as `wall_outer -> wall`. The gate called `wall_outer` an
# EXTRA patch the user did not ask for and the mesh was thrown away.
#
# WHY NOTHING CAUGHT IT. `_gate_patch_contract` exempts the engine's own boundaries with
# `set(BLOCK_FACES) | planned`: the six faces of the cuboid, and the mouths the plan cut. On the
# SHELL path (conjugate.use_shell_domain - taken for this plate, 5.37e-05 m3 of coolant inside a
# part worth less than BOX_WORTH_KEEPING of its own box) the engine fills the part itself and its
# exterior arrives as ONE patch under driver._outer_patch_name's answer, which for a job declaring
# no wall is conjugate.OUTER_PATCH. That name is in neither set. The gate's docstring asserted the
# subtractive filter already covered it; it did not, and this file is the guard it never had.
from __future__ import annotations

import pytest

from meshpipeline.engines.cfmesh_conjugate import finalize as F
from meshpipeline.engines.cfmesh_conjugate import gates as G
from meshpipeline.engines.cfmesh_conjugate.conjugate import BLOCK_FACES, OUTER_PATCH
from meshpipeline.engines.gates import GateCtx

#: chat_sessions.intake_patches for session 77172cfa, and port_declaration.json byte for byte.
JOB_INTAKE = [
    {"name": "mouth_1", "type": "opening", "near_mm": [99.9, 54.7, 43.3],
     "captured": True, "diameter_mm": 8},
    {"name": "mouth_2", "type": "opening", "near_mm": [89.3, 54.7, 77.4],
     "captured": True, "diameter_mm": 8},
]

#: mesh_manifest.patch_types as the delivered mesh carried it. The polyMesh behind it is
#: fluid = fluid_to_solid(mappedWall) + mouth_1(patch) + mouth_2(patch),
#: solid = wall_outer(wall) + solid_to_fluid(mappedWall).
JOB_DELIVERED = {"mouth_1": "opening", "mouth_2": "opening", "wall_outer": "wall"}

#: mesh_manifest.quality.port_patches_planned, in the plan's own order. mouth_3 is the 11.8 mm lid
#: port, which is blind: the plan cut it and createPatch dropped it.
JOB_PLANNED = ["mouth_3", "mouth_1", "mouth_2"]


def _ctx(tmp_path, delivered, *, outer, planned=JOB_PLANNED, intake=None):
    """A GateCtx holding the job's manifest shape, with `outer` as the engine's own record."""
    quality: dict = {"port_patches_planned": list(planned)}
    if outer is not None:
        quality["outer_patch"] = outer
    return GateCtx(workspace=tmp_path, engine="cfmesh_conjugate",
                   intake_patches=list(JOB_INTAKE if intake is None else intake),
                   manifest={"schema_version": "2.1", "patch_types": dict(delivered),
                             "quality": quality})


def _gate(tmp_path, delivered, **kw) -> tuple[bool, str]:
    spec = next(g for g in G.CONJUGATE_GATES if g.key == "patch_contract")
    ok, said = spec.check(_ctx(tmp_path, delivered, **kw))
    return ok, str(said)


# ---- the record exists, and finalize is what writes it ---------------------------------------

def test_the_manifest_records_what_the_engine_named_the_outside(tmp_path):
    """A gate cannot read a name nobody wrote down. finalize publishes it from the plan the mesher
    was handed, which is where driver._outer_patch_name put it."""
    report = {"plan": {"outer_patch": "plate_outside"}, "regions": {}}
    assert F.quality_of(tmp_path, report)["outer_patch"] == "plate_outside"


def test_a_blank_record_is_the_engines_own_name_and_not_an_empty_string(tmp_path):
    """`plan.outer_patch` is blank whenever nobody declared a wall - job 79e1a3e4's is - and every
    other consumer of that blank reads it as OUTER_PATCH (conjugate.is_domain_face,
    render_port_patch_dicts: `outer or OUTER_PATCH`). Resolving it anywhere else would make the
    gate a second reader with a second opinion."""
    assert F.quality_of(tmp_path, {"plan": {"outer_patch": ""}, "regions": {}})["outer_patch"] \
        == OUTER_PATCH
    assert F.quality_of(tmp_path, {"plan": {}, "regions": {}})["outer_patch"] == OUTER_PATCH


def test_the_gate_reads_that_record_and_falls_back_to_the_engines_own_name(tmp_path):
    assert G.outer_patch_of(_ctx(tmp_path, JOB_DELIVERED, outer="plate_outside")) \
        == "plate_outside"
    # a manifest written before the key existed - job 79e1a3e4's own
    assert G.outer_patch_of(_ctx(tmp_path, JOB_DELIVERED, outer=None)) == OUTER_PATCH
    assert G.outer_patch_of(_ctx(tmp_path, JOB_DELIVERED, outer="  ")) == OUTER_PATCH


# ---- the mesh job 79e1a3e4 delivered ----------------------------------------------------------

def test_the_gate_passes_the_mesh_job_79e1a3e4_actually_delivered(tmp_path):
    """THE WHOLE POINT. Both contracted patches, under the right names AND the right types, plus
    the plate's own outside. Nothing is missing, nothing is mistyped, and the only name the user
    did not ask for is the one the engine always delivers."""
    ok, said = _gate(tmp_path, JOB_DELIVERED, outer=OUTER_PATCH)
    assert ok, said


def test_the_same_mesh_passes_on_a_manifest_written_before_the_record_existed(tmp_path):
    """Job 79e1a3e4's manifest has no `outer_patch` key at all, and its mesh is still on disk. The
    fallback is what lets that mesh be re-judged without re-meshing it."""
    ok, said = _gate(tmp_path, JOB_DELIVERED, outer=None)
    assert ok, said


# ---- and the losses it must still refuse ------------------------------------------------------

def test_a_declared_port_the_mesh_LOST_is_still_refused(tmp_path):
    """COUNTEREXAMPLE 1, built from the delivered manifest by dropping mouth_2. This is the failure
    the gate exists to catch and the exemption must not reach it: `wall_outer` goes, mouth_2 is
    reported MISSING, and the mesh is refused."""
    lost = {k: v for k, v in JOB_DELIVERED.items() if k != "mouth_2"}
    ok, said = _gate(tmp_path, lost, outer=OUTER_PATCH)
    assert not ok
    assert "MISSING" in said and "mouth_2" in said, said


def test_a_declared_port_RENAMED_onto_the_outer_name_is_still_refused(tmp_path):
    """COUNTEREXAMPLE 2. The mesh wrote mouth_2's faces out as the outer patch, so the delivered
    set looks complete to anything counting patches. The exemption is keyed on the NAME the engine
    recorded, never on the type, so `wall_outer -> opening` is exempted as the outside and mouth_2
    is still MISSING. Keying on `type wall` would have passed this; keying on `wall_*` too."""
    ok, said = _gate(tmp_path, {"mouth_1": "opening", "wall_outer": "opening"}, outer=OUTER_PATCH)
    assert not ok
    assert "MISSING" in said and "mouth_2" in said, said


def test_the_exemption_follows_the_record_and_not_the_constant(tmp_path):
    """THE RECORD IS LOAD-BEARING, and this is what proves it is not a constant with a ceremony
    round it. The identical delivered mesh, judged against a run whose engine recorded a DIFFERENT
    name for the outside: `wall_outer` is then no boundary of this run at all, and it is an extra
    again."""
    ok, said = _gate(tmp_path, JOB_DELIVERED, outer="plate_outside")
    assert not ok
    assert "EXTRA" in said and "wall_outer" in said, said
    # ...and the mesh that run WOULD deliver passes
    ok, said = _gate(tmp_path, {"mouth_1": "opening", "mouth_2": "opening",
                                "plate_outside": "wall"}, outer="plate_outside")
    assert ok, said


@pytest.mark.parametrize("extra", ["wall_inner", "wall_outer_2", "outer_wall", "lid"])
def test_a_wall_shaped_name_the_engine_did_not_record_is_still_an_extra(tmp_path, extra):
    """No pattern-matching. Only the one recorded name is the outside; anything else wearing a
    wall-shaped name and type `wall` is a patch nobody asked for."""
    ok, said = _gate(tmp_path, {**JOB_DELIVERED, extra: "wall"}, outer=OUTER_PATCH)
    assert not ok
    assert extra in said, said


def test_a_declared_port_delivered_as_a_wall_is_still_refused(tmp_path):
    """The type comparison survives: mouth_2 came back as `wall` under its own name, which is not
    the opening the user approved."""
    ok, said = _gate(tmp_path, {"mouth_1": "opening", "mouth_2": "wall",
                                "wall_outer": "wall"}, outer=OUTER_PATCH)
    assert not ok, said


def test_a_user_who_named_the_outside_is_matched_rather_than_exempted(tmp_path):
    """The exemption is subtractive and `declared` is kept FIRST, so a user's own word for the
    outside is compared against the mesh instead of being waved through: a mesh that lost it is
    refused even though the record names it."""
    intake = [*JOB_INTAKE, {"name": "plate_outside", "type": "wall"}]
    ok, said = _gate(tmp_path, {"mouth_1": "opening", "mouth_2": "opening"},
                     outer="plate_outside", intake=intake)
    assert not ok
    assert "plate_outside" in said, said


def test_the_box_paths_six_faces_are_still_exempt(tmp_path):
    """The control. A box-path delivery records a blank outside and comes back wearing the six
    named solids of conjugate.block_surface_stl; none of them is a patch the user asked for."""
    delivered = {"mouth_1": "opening", "mouth_2": "opening"}
    delivered.update(dict.fromkeys(BLOCK_FACES, "wall"))
    ok, said = _gate(tmp_path, delivered, outer=None)
    assert ok, said
