# Responsibility: Read the conjugate case that is about to be launched into the boundary it will deliver, and hold it to the approved patch contract before the mesher starts.
# Owns: the prediction - the surface's own solid names, the plan's renameBoundary rows and the mouths it will cut, in the manifest's own vocabulary.
# Boundaries: it reads the staged workspace and nothing else; it meshes nothing, writes nothing and judges nothing itself - `gates.patch_contract_verdict` is the judge, and it is the same one the delivered mesh faces.
# Collaborates with: engines/case_contract.py (the pre-flight every native launch passes through), cfmesh_conjugate/gates.py and cfmesh_conjugate/finalize.py.
"""A patch-name problem this reads in milliseconds cost 2 h 2 m of meshing.

JOB 79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a, 2026-12-16: the real Corintis cold plate, meshed end to
end as a customer. 7,344.6 s of mesher, 8,070.9 s from upload to verdict, and the verdict was a
REFUSAL - `patch_contract`, for carrying `wall_outer`, the plate's own skin. The mesh was correct.

`case_contract.launch_check` exists for exactly that class of defect and runs before every native
mesher launch, and it never judged this engine: `case_contract._READERS` held snappy, cfmesh, gmsh
and vmtk, and the comment beside it said a multi-region case "splits regions after meshing, and its
user boundaries cannot be read from the dicts beforehand". That is false for this engine, and these
are the files that make it false - every one of them written by the host, before the run, and two
of them already named in the engine's own `RunPolicy.required_files`:

  * `constant/triSurface/block.stl` IS the surface cfMesh will fill, and cfMesh takes a patch's
    name from the STL solid it came in as. On the shell path it is a copy of `domain.stl`, which
    `cad/fluid_volume.write_domain` writes as ASCII with ONE named solid - the name
    `driver._outer_patch_name` chose. On the box path it is `conjugate.block_surface_stl`'s six
    named faces. ASCII with named solids either way, because a nameless surface cannot have an
    inlet (both writers say so in their own docstrings).
  * `conjugate_plan.json` carries `patch_names` - the renameBoundary rows `render_meshdict` will
    emit - `port_patches`, the mouths `render_port_patch_dicts` will cut, and `outer_patch`.

So the delivered patch set is READABLE BEFORE THE MESH, and this reads it.

WHAT IT DOES NOT PREDICT, AND WHY THAT IS SAFE. A planned mouth is DROPPED when its bore is blind:
createPatch selects zero faces under the box and removes the patch (job 79e1a3e4's own mouth_3, the
11.8 mm lid port). This reader predicts every mouth the plan cuts, so it can over-predict by a
dropped one - and an over-prediction can only ever name a patch that is already engine-owned
(`gates.engine_own_patches`), so it can neither lengthen `extra` nor shorten `missing`. A declared
port that is dropped is still caught, after the mesh, by the gate that can see it was dropped.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: THE OPENFOAM TYPE cfMESH GIVES A PATCH NOTHING RENAMED. Measured on job 79e1a3e4's own chain,
#: which emitted no `renameBoundary` block at all (its `patch_names` is empty): `createPatch.log`
#: line 80 reads "Removed zero-sized patch wall_outer type wall at position 0", on the fluid region,
#: after splitMeshRegions and before any layer pass - so the type is cartesianMesh's own and not
#: something a later stage put there. The delivered solid region carries `wall_outer { type wall; }`
#: and the manifest reports it as role `wall`.
#:
#: IT IS NOT GUESSWORK AND IT IS NOT DECORATION. A user who names the part's own outside has that
#: name compared on its TYPE as well (it is `declared`, so the engine-owned exemption deliberately
#: does not reach it): predicting `patch` here would make `finalize.role_of` read the role back as
#: "patch", every shell run whose outside the customer named would be refused at launch, and the
#: cure would be worse than the bug. `engines/case_contract._cfmesh_boundary` assumes `patch` for
#: the same situation on the plain cfMesh path; that assumption is untested here and this one is
#: measured, so this module does not borrow it.
CFMESH_DEFAULT_TYPE = "wall"


class StagedCaseUnreadable(Exception):
    """A staged conjugate case that cannot be read into the boundary it will deliver.

    Raised rather than returned, and never swallowed into an empty prediction: an empty prediction
    reads as "the case writes no patches at all", which would refuse every declared name as MISSING
    and turn a reading failure into a wrong accusation against the customer's own CAD.
    """


def staged_patch_types(workspace, intake_patches: list) -> tuple[dict[str, str], list[str], str]:
    """What the staged case will deliver: (patch_types, the mouths planned, the outer patch's name).

    `patch_types` is in the DELIVERED MANIFEST'S OWN VOCABULARY - roles, not OpenFOAM types -
    because that is what `gates.patch_contract_verdict` judges, and the mapping between the two is
    `finalize.role_of`, the same function `finalize.delivered_boundary_types` maps the finished
    mesh's boundary files with. Two mappings would be two opinions about what `type patch` means.

    The interface patches are left out, exactly as `delivered_boundary_types` leaves them out:
    splitMeshRegions writes them because a coupled case needs them and the user never approved them.
    """
    from meshpipeline.engines.case_contract import stl_solid_names
    from meshpipeline.engines.cfmesh_conjugate import plan as PL
    from meshpipeline.engines.cfmesh_conjugate.conjugate import OUTER_PATCH, ROLE_TO_OF_TYPE
    from meshpipeline.engines.cfmesh_conjugate.finalize import INTERFACE_MARK, role_of

    ws = Path(workspace)
    try:
        plan = PL.read_plan(ws)
    except (OSError, ValueError) as exc:
        raise StagedCaseUnreadable(str(exc)) from exc

    surface = ws / PL.BLOCK_STL
    if not surface.is_file():
        raise StagedCaseUnreadable(
            f"{PL.BLOCK_STL} is not staged, and it is the surface cfMesh fills - every patch the "
            "mesh carries on the outside takes its name from one of its solids")
    solids = stl_solid_names(surface)
    if not solids:
        raise StagedCaseUnreadable(
            f"{PL.BLOCK_STL} names no solids (empty, or not ASCII), so nothing can say what the "
            "part's outside will be called in the delivered mesh")

    # WHOSE ROLE A BARE `patch` IS REPORTED UNDER, AND WHY THE DECLARATION IS AN ARGUMENT.
    # `finalize.role_of` echoes the DECLARED role for the types the mesh does not witness - an
    # inlet and an outlet are both written `patch` and reporting either as "patch" would lose which
    # end the coolant goes in - so this prediction needs the declaration too. It is passed in
    # rather than read off `workspace_facts.contract_patches` here, because the judge below is
    # handed a declaration of its own: two readings of the declaration is how the prediction comes
    # to map `patch` to "patch" while the verdict compares it against "opening", and every run with
    # a named opening is then refused at launch for a TYPE MISMATCH that is not there. Measured
    # while building this, on job 79e1a3e4's own staged case.
    declared = {str(p.get("name") or "").strip(): str(p.get("type") or "").strip()
                for p in (intake_patches or []) if isinstance(p, dict) and p.get("name")}

    renames = {str(face): (str(pair[0]), str(pair[1]))
               for face, pair in (plan.patch_names or {}).items() if len(pair) >= 2}
    of_types: dict[str, str] = {}
    for solid in solids:
        name, role = renames.get(solid, (solid, ""))
        of_types[name] = (ROLE_TO_OF_TYPE.get(role.strip().lower(), "patch") if role
                          else CFMESH_DEFAULT_TYPE)
    # ...AND THE MOUTHS, LAST, because createPatch runs last: `topoSet -region fluid` then
    # `createPatch -overwrite -region fluid`, after the split, cutting each mouth out of the face
    # it sits on. A mouth's own patchInfo type is what `render_port_patch_dicts` writes.
    planned: list[str] = []
    for row in (plan.port_patches or ()):
        name = str((row or {}).get("name") or "").strip()
        if not name:
            continue
        planned.append(name)
        of_types[name] = ROLE_TO_OF_TYPE.get(str((row or {}).get("type") or "").strip().lower(),
                                             "patch")

    patch_types = {n: role_of(t, declared.get(n, "")) for n, t in of_types.items()
                   if INTERFACE_MARK not in n}
    # THE SAME READING OF A BLANK EVERY OTHER CONSUMER TAKES (`conjugate.is_domain_face`,
    # `render_port_patch_dicts`, `finalize.quality_of`, `gates.outer_patch_of`): `outer or
    # OUTER_PATCH`. The plan records a name only when the user gave one and it survived screening
    # (`driver._outer_patch_name`), so a blank is the engine's own name and not an absence.
    return patch_types, planned, (str(getattr(plan, "outer_patch", "") or "").strip()
                                  or OUTER_PATCH)


def verdict(*, patch_types: dict, planned, outer: str, intake_patches: list) -> list[str]:
    """Every way a predicted patch set departs from the approved patches, in the gate's own words.

    THE JUDGE IS THE GATE'S. `gates.patch_contract_verdict` is asked about the patch set this case
    WILL deliver, where `gates._gate_patch_contract` asks it about the set a finished mesh DID
    deliver - one comparator (`contract.check_contract`), one exemption
    (`gates.engine_own_patches`), two moments. Nothing about the rule is restated here, so there is
    no way for the launch check to refuse a mesh the gate would pass or pass one the gate refuses.
    """
    from meshpipeline.engines.cfmesh_conjugate.gates import patch_contract_verdict

    ok, diag = patch_contract_verdict(intake_patches=intake_patches, patch_types=patch_types,
                                      planned=planned, outer=outer)
    if ok:
        return []
    logger.error("conjugate: the staged case will not deliver the approved patches - refusing to "
                 "launch the mesher. The case writes %s; the outside is %r and the mouths planned "
                 "are %s", sorted(patch_types), outer, planned or "none")
    return [str(diag)]


def launch_problems(workspace, intake_patches: list) -> list[str]:
    """Read the staged case and judge it, in one call: [] lets the mesher start."""
    patch_types, planned, outer = staged_patch_types(workspace, intake_patches)
    return verdict(patch_types=patch_types, planned=planned, outer=outer,
                   intake_patches=intake_patches)


__all__ = ["CFMESH_DEFAULT_TYPE", "StagedCaseUnreadable", "launch_problems", "staged_patch_types",
           "verdict"]
