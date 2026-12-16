# Responsibility: Carry every input the conjugate mesher needs from the host that chose them to the container that runs it.
# Owns: the plan file's name and shape, the host-side sizing, and rebuilding the port plan inside the container.
# Boundaries: it decides sizes and ports; it meshes nothing and judges nothing.
# Collaborates with: cfmesh_conjugate/conjugate.py (which it feeds) and engines/dispatch.py (which carries only a workspace).
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: THE SEAM. engines/dispatch.py calls a bundle's runner with (workspace, bashrc, timeout) and
#: nothing else, while conjugate.build needs a cell size, a refinement depth, the coolant's
#: expected volume and piece count, a tolerance, the narrowest passage and a port plan. None of
#: those can be recomputed in the container - the geometry they come from never goes there - so
#: they are chosen on the host, written here, and read back on the other side. Same split as
#: snapgrid's: the driver chooses, the runner reads.
PLAN_NAME = "conjugate_plan.json"
#: What the mesher reads. The block is written by the driver from the part's own bounds; the
#: coolant is the surface the extractor wrote (cad/fluid_volume.write_surface).
BLOCK_STL = "constant/triSurface/block.stl"
#: THE PART'S OWN SKIN, when it is worth building instead of the cuboid round it
#: (cad/fluid_volume.write_domain). Written beside the block and copied over it when it is used,
#: so everything downstream still reads one surface under one name.
DOMAIN_STL = "constant/triSurface/domain.stl"
FLUID_STL = "constant/triSurface/fluid.stl"
#: The thin side of a two-scale part's wall, written beside the coolant surface by
#: cad/fluid_volume.write_surface (FINE_SURFACE_NAME). Present only for a part that has two scales;
#: it has to travel in the native payload, because a surface the container cannot open is a
#: refinement that silently does not happen.
FLUID_FINE_STL = "constant/triSurface/fluid_fine.stl"
#: What the run leaves for finalize.
REPORT_NAME = "conjugate_report.json"

#: How much wider than the measured staircase error the volume check is allowed to be. The
#: staircase error IS the expected disagreement between a cut-cell mesh and the CAD it came from,
#: so the tolerance has to admit it and little else; 1.5x leaves room for the part's own shape
#: without admitting a mesh that tagged the wrong cells.
VOLUME_TOL_MARGIN = 1.5


@dataclass(frozen=True)
class ConjugatePlan:
    """Every number the container needs, in METRES, and the ports by block-face name.

    METRES END TO END, said here because the one slip this file could carry is a unit. The
    devtools command line takes millimetres and converts at its edge, and when it once passed a
    lid thickness straight through, `--lid 0.1` meant to add 100 um of metal and added 100 mm:
    "turning a 1.3 mm plate into a 101.3 mm one. Nothing failed. The mesh built, every check
    passed, and the block was eighty times the part." A factor of a thousand, silently.
    """

    background_cell_m: float
    levels: int
    expect_fluid_volume_m3: float
    expect_fluid_pieces: int
    volume_tol: float
    narrowest_m: float
    inlet: str = ""
    outlet: str = ""
    port_walls: tuple[str, ...] = ()
    port_reason: str = ""
    thickness_m: float | None = None
    #: What the user called each block face, as render_meshdict's patch_names wants it:
    #: {"ymin": ["coolant_in", "inlet"]}. Empty means the block keeps its own six face names.
    patch_names: dict[str, list[str]] | None = None
    #: Only to say what was asked for, in the report. The cell size above is what is obeyed.
    cells_across: int = 0
    #: THE WIDTH `cells_across` IS A COUNT ACROSS, which on a two-scale part is NOT `narrowest_m`.
    #:
    #: A part with two scales is sized at two cell sizes (budget.plan_two_scales): the thin
    #: passages get the fine surface's levels and the broad ones get `cells_across` of the
    #: background. So the plan holds two pairs - a width and a count - and for a long time it held
    #: only one, under the narrower name. `driver` overwrote `narrowest_m` with the BROAD width so
    #: that `background_for(narrowest_m, cells_across, levels)` would reproduce the planner's own
    #: background, and nothing renamed the field: job 79e1a3e4 (the real Corintis cold plate) then
    #: told the customer "the plan asked for 10 cells across the narrowest passage (2112 um wide)"
    #: in its verdict while its own `sizing_basis`, in the same plan file, said "3.91 across this
    #: part's 98.2422 um passages". 2112 um is the broad passage and 98.2422 um is the narrowest -
    #: the two differ by 21.5x, and `spec.py` had already noticed that "two numbers called 'cells
    #: across' were measured against two different passages in one run".
    #:
    #: `narrowest_m` is now the narrowest passage on every path and this is the width the count
    #: belongs to. Nothing is derived from this field - the background it used to stand in for is
    #: passed to `plan_for` explicitly (`background_m`) - so it is a label, which is exactly what
    #: it was being used as. 0.0 means "the same passage", which is every single-scale part.
    cells_across_passage_m: float = 0.0
    #: The block the mesh fills, in metres. CARRIED RATHER THAN RE-MEASURED: it is the mesh's own
    #: extent and finalize has to publish it, and the alternative - reading it back off the block
    #: STL or the delivered points - is a second answer to a question the host already settled.
    block_lo: tuple[float, float, float] | None = None
    block_hi: tuple[float, float, float] | None = None
    #: Boxes that get their own, finer cell size, as render_meshdict's objectRefinements wants
    #: them: [{"name", "lo", "hi", "cell_m"}] in METRES. Empty means one cell size everywhere.
    #:
    #: WHY A PART NEEDS TWO SIZES. A Corintis cold plate is a manifold of ~3.5 mm channels bonded
    #: to a layer of ~98 um slots. One size that suits the slots prices the manifold's whole
    #: wetted area at the slot's cell - 60,588 mm2 of it - and the estimate reaches three billion
    #: cells. One that suits the manifold cannot see the slots at all: at 0.0947 mm the manifold
    #: got 28 cells across and the slots got one, and the coolant came back in 367 disconnected
    #: pieces. The budget goes where the part is thin, which is what these boxes are for.
    fine_zones: tuple[dict, ...] = ()
    #: Extra surfaces, each a SUBSET of the coolant's triangles, that get more refinement levels
    #: than the coolant as a whole: [{"name", "file", "levels", "thickness_m"}]. This is the
    #: mechanism to reach for, not fine_zones - a band round the thin walls costs half what
    #: filling their bounding box costs, measured 224,431,537 cells against 456,206,329 on the
    #: first customer part. cad/scales.py decides where the thin walls are and writes the file.
    fine_surfaces: tuple[dict, ...] = ()
    #: Boxes where the cells are STRETCHED along an axis the geometry is prismatic along:
    #: [{"name", "lo", "hi", "scale": (sx, sy, sz)}]. Not a refinement - it changes the shape of
    #: the cells, not where the small ones go. A microchannel 0.098 mm wide and 1.9 mm tall with
    #: a constant cross-section through that height does not need its height resolved as finely
    #: as its width, and cubes give it no choice. Measured 2026-10-29: scale > 1 stretches along
    #: the axis and the cell saving follows the factor.
    stretch_zones: tuple[dict, ...] = ()
    #: Ports to CUT out of a block face rather than rename a whole face into:
    #: [{"name", "type", "face", "centre_m", "diameter_m"}]. This is what lets two ports share one
    #: face, which is the shape a cold plate fed and drained through its lid actually has - and
    #: the first customer's, whose fittings both point +x.
    port_patches: tuple[dict, ...] = ()
    #: What the part's own outside is called in the delivered mesh. "" means the engine's own
    #: `conjugate.OUTER_PATCH`; a name here is the user's word for it, carried from intake.
    #:
    #: RECORDED RATHER THAN RE-DERIVED, for the same reason block_lo/block_hi are: it is settled
    #: before the surface is written, and every later stage has to agree with cfMesh about it.
    #: `port_patches[].face` is cut out of THIS patch, so the two move together or createPatch
    #: selects zero faces and silently removes every mouth.
    outer_patch: str = ""
    #: How many processes mesh the block. 1 for every part that fits in one, which is every part
    #: in the corpus. Above `conjugate.OCTREE_BOXES_PER_PROCESS` cells one process runs out of
    #: 32-bit label space inside cfMesh's octree addressing and the build dies with "Negative size
    #: requested" - not out of memory, out of int - so the only way to the sizes a microchannel
    #: plate asks for is more of them. The sizing step works it out (budget.plan_two_scales) and
    #: this carries it, because the container is handed a workspace and nothing else.
    ranks: int = 1
    #: Whether the chain puts the regions back together before delivering them. Carried rather
    #: than re-read in the container for the same reason `ranks` is: it is the host's decision
    #: and the container is handed a workspace and nothing else. See
    #: `determinism.conjugate_merge_regions` for what turning it off buys and what it costs.
    merge_regions: bool = True
    #: WHY that many, in one phrase, so the reproducibility stamp can say it. Two different
    #: demands land on the same number and they are not interchangeable: the octree label ceiling
    #: above, and `conjugate.BACKSCALE_PROJECTION_RANKS` - the floor the back-scale projection has
    #: been shown to survive, which only applies to a plan carrying a stretch. Job b6762d5c was
    #: planned on 8 ranks by the floor and stamped "from the mesh size against the per-process
    #: octree ceiling", which two ranks would have satisfied: the stamp named the demand that was
    #: NOT binding. Empty means nobody said, and the stamp falls back to describing the count.
    ranks_basis: str = ""
    #: HOW THE CELL SIZE WAS ARRIVED AT, in one phrase, because "chosen by the planner" and
    #: "pinned by a setting" produce identical plans and are not the same claim. Quoted by the
    #: reproducibility stamp (native.note_plan_settings), which is the one reader it has - the
    #: delivered manifest publishes `background_cell_m` and says nothing about how it was chosen.
    sizing_basis: str = ""
    #: HOW MANY PRISM LAYERS to grow on the conjugate interface after the split, or 0 for none.
    #:
    #: 0 IS THE DEFAULT AND EVERY DELIVERED MESH USED IT. The engine grew no layers at all until
    #: 2026-11-14; the layered coolant that exists was built by hand outside the product
    #: (docs/semiconductor/MESH_PITCH8.md). The stack geometry is NOT carried beside this, because
    #: it is a function of the background cell and nothing else - see
    #: cfmesh_conjugate/layers.geometry_for, and the fit rule that makes a stack deeper than its
    #: own cell unbuildable.
    layers: int = 0
    #: THE THIN CELL AN OPERATOR PINNED, in metres, or 0.0 when the planner chose the resolution.
    #:
    #: IT TRAVELS IN THE PLAN BECAUSE THE DECISION IS THE HOST'S. The knob it comes from
    #: (engines.determinism.CONJUGATE_FINE_CELL_M) is read on the host, and the container's
    #: environment is assembled from declared pair lists rather than forwarded wholesale - so a
    #: container asking the environment the question gets "nothing pinned" on exactly the runs
    #: that were pinned. That is the inversion this field exists to prevent, and it is the same
    #: seam rule the header of this module states for every other decision here.
    fine_cell_pinned_m: float = 0.0
    #: Whether that pinned cell sits UNDER the resolution floor the planner holds
    #: (budget.FINE_ACROSS_FLOOR). Never true for a cell the planner chose, because the planner
    #: cannot go there. Carried so the stamp can say it in a value rather than only in prose.
    under_planner_floor: bool = False


def background_for(narrowest_m: float, cells_across: int, levels: int) -> float:
    """The BACKGROUND cell that puts `cells_across` cells across the narrowest passage.

    The octree halves the cell once per level, so the background has to start 2**levels coarser
    than the cell wanted at the coolant surface. Asking for the interface size and handing it over
    as the background is the mistake that produces a mesh 512 times too big.
    """
    if cells_across < 1:
        raise ValueError(f"cells across must be at least 1, got {cells_across}")
    if narrowest_m <= 0.0:
        raise ValueError(f"the narrowest passage must be positive, got {narrowest_m}")
    return (float(narrowest_m) / int(cells_across)) * (2 ** int(levels))


def write_plan(workspace, plan: ConjugatePlan) -> None:
    """The plan beside the case, NOT under constant/.

    foam_case_guard scans everything under constant/ as authored OpenFOAM dictionaries, and a JSON
    object there is neither a dictionary it can read nor something it should have to judge.
    """
    Path(workspace, PLAN_NAME).write_text(
        json.dumps(asdict(plan), sort_keys=True), encoding="utf-8")


def read_plan(workspace) -> ConjugatePlan:
    """The plan the host wrote. Raises ValueError rather than guessing at anything missing.

    NOTHING IS DEFAULTED HERE, and the cell size is why: it is keyword-only with no default on
    build() because there is no size that is right for an unknown part, and a plan that silently
    acquired one would mesh at a resolution nobody chose and report a cell count nobody can
    account for.
    """
    p = Path(workspace, PLAN_NAME)
    if not p.is_file():
        raise ValueError(f"no {PLAN_NAME} in the workspace: the conjugate mesher cannot choose a "
                         "cell size, a tolerance or a port plan for itself")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{PLAN_NAME} is not a JSON object")
    # `volume_tol` IS ON THIS LIST BECAUSE THE REVIEWER DIVIDES BY IT. `finalize.quality_of`
    # publishes `coolant_error_over_tol` as `coolant_error_pct / coolant_tol_pct`, and that key is
    # the one GATING metric in this engine's whole review plan. A ratio with no denominator has no
    # value, so `quality_of` correctly omits it - and an omitted gating key ends the review with
    # `reviewer_evidence_missing`, which is NOT rerunnable, on a mesh that passed every gate.
    # finalize.py says it one block below: "a gating key missing from the quality block fails
    # closed".
    #
    # SO THE DENOMINATOR IS REFUSED HERE RATHER THAN FAKED THERE. A planner-built plan cannot
    # reach this: `_tolerance` floors it at `DEFAULT_VOLUME_TOL`. A hand-written or legacy plan
    # can, and `volume_tol: 0` was accepted silently - it was not on this list - which costs a
    # finished mesh its verdict rather than failing in the second it takes to read the plan.
    #
    # AND A ZERO IS NOT A TOLERANCE ANYWAY. The bar exists because a staircased coolant volume
    # cannot match its CAD volume exactly: `_tolerance` is the measured staircase error for the
    # cells-across used, with a margin. "No error at all is acceptable" is not a statement any
    # mesh of a curved passage can satisfy, so a plan asking for it is a plan that was mis-built.
    # `volume_tol` IS NOT ON THIS LIST, AND A TEST TAUGHT ME WHY. I put it here first, and
    # `test_a_plan_with_no_process_at_all_is_refused` started reporting a missing tolerance
    # instead of the missing process it was written to catch: this check runs before every other
    # validation in the function, so requiring a field here changes the error message of every
    # plan that is invalid for any OTHER reason. An omitted `volume_tol` already fails on its own
    # - `ConjugatePlan.volume_tol` has no default, so the construction below raises - and that
    # failure arrives after the checks that have something more useful to say.
    missing = [k for k in ("background_cell_m", "expect_fluid_volume_m3", "narrowest_m")
               if data.get(k) is None]
    if missing:
        raise ValueError(f"{PLAN_NAME} is missing {missing}, which cannot be defaulted")
    if data.get("volume_tol") is not None and float(data["volume_tol"]) <= 0.0:
        raise ValueError(
            f"{PLAN_NAME}: volume_tol is {data['volume_tol']!r}, and the coolant tolerance is "
            "what the review divides the coolant error by - a zero or negative one leaves the "
            "one gating metric of this engine's review plan with no value, which ends the review "
            "as reviewer_evidence_missing on a mesh that passed every gate. Give the tolerance "
            "the planner's own figure (cfmesh_conjugate/plan._tolerance) or a positive fraction.")
    known = {f for f in ConjugatePlan.__dataclass_fields__}
    out = {k: v for k, v in data.items() if k in known}
    if out.get("port_walls") is not None:
        out["port_walls"] = tuple(out["port_walls"])
    for k in ("block_lo", "block_hi"):
        got = out.get(k)
        if got is not None:
            if len(got) != 3:
                raise ValueError(f"{PLAN_NAME}: {k} is not three numbers")
            out[k] = (float(got[0]), float(got[1]), float(got[2]))
    if out.get("ranks") is not None:
        n = int(out["ranks"])
        if n < 1:
            raise ValueError(f"{PLAN_NAME}: ranks is {n}, and a run needs at least one process")
        out["ranks"] = n
    if out.get("fine_zones") is not None:
        zones = []
        for n, z in enumerate(out["fine_zones"]):
            if not isinstance(z, dict):
                raise ValueError(f"{PLAN_NAME}: refinement zone {n} is not an object")
            lo, hi, cell = z.get("lo"), z.get("hi"), z.get("cell_m")
            if lo is None or hi is None or cell is None:
                raise ValueError(f"{PLAN_NAME}: refinement zone {n} needs lo, hi and cell_m")
            if len(lo) != 3 or len(hi) != 3:
                raise ValueError(f"{PLAN_NAME}: refinement zone {n} is not a box in three axes")
            if float(cell) <= 0.0:
                raise ValueError(f"{PLAN_NAME}: refinement zone {n} has cell_m {cell}, which is "
                                 "not a cell size")
            if any(float(hi[j]) <= float(lo[j]) for j in range(3)):
                raise ValueError(f"{PLAN_NAME}: refinement zone {n} has no extent: {lo} .. {hi}")
            zones.append({"name": str(z.get("name") or f"fine{n}"),
                          "lo": (float(lo[0]), float(lo[1]), float(lo[2])),
                          "hi": (float(hi[0]), float(hi[1]), float(hi[2])),
                          "cell_m": float(cell)})
        out["fine_zones"] = tuple(zones)
    if out.get("fine_surfaces") is not None:
        fines = []
        for n, s in enumerate(out["fine_surfaces"]):
            if not isinstance(s, dict):
                raise ValueError(f"{PLAN_NAME}: fine surface {n} is not an object")
            f_file, f_levels = s.get("file"), s.get("levels")
            if not f_file or f_levels is None:
                raise ValueError(f"{PLAN_NAME}: fine surface {n} needs file and levels")
            if int(f_levels) <= 0:
                raise ValueError(f"{PLAN_NAME}: fine surface {n} asks for {f_levels} levels")
            fines.append({"name": str(s.get("name") or f"fine{n}"), "file": str(f_file),
                          "levels": int(f_levels),
                          "thickness_m": (None if s.get("thickness_m") is None
                                          else float(s["thickness_m"]))})
        out["fine_surfaces"] = tuple(fines)
    if out.get("stretch_zones") is not None:
        stretches = []
        for n, s in enumerate(out["stretch_zones"]):
            if not isinstance(s, dict):
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} is not an object")
            lo, hi, scale = s.get("lo"), s.get("hi"), s.get("scale")
            if lo is None or hi is None or scale is None:
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} needs lo, hi and scale")
            if len(lo) != 3 or len(hi) != 3 or len(scale) != 3:
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} needs three axes in each of "
                                 "lo, hi and scale")
            if any(float(hi[j]) <= float(lo[j]) for j in range(3)):
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} has no extent: {lo} .. {hi}")
            if any(float(v) <= 0.0 for v in scale):
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} has a non-positive scale "
                                 f"{tuple(scale)}")
            if all(float(v) == 1.0 for v in scale):
                # refused rather than dropped: a zone that scales nothing reads to the next
                # person as a deliberate choice, and cfMesh would carry it into the dictionary
                raise ValueError(f"{PLAN_NAME}: stretch zone {n} scales every axis by 1, which "
                                 "is a zone that does nothing")
            stretches.append({"name": str(s.get("name") or f"stretch{n}"),
                              "lo": (float(lo[0]), float(lo[1]), float(lo[2])),
                              "hi": (float(hi[0]), float(hi[1]), float(hi[2])),
                              "scale": (float(scale[0]), float(scale[1]), float(scale[2]))})
        out["stretch_zones"] = tuple(stretches)
    if out.get("port_patches") is not None:
        cut = []
        for n, p in enumerate(out["port_patches"]):
            if not isinstance(p, dict):
                raise ValueError(f"{PLAN_NAME}: port patch {n} is not an object")
            name, face, centre = p.get("name"), p.get("face"), p.get("centre_m")
            diameter = p.get("diameter_m")
            if not name or not face or centre is None or diameter is None:
                raise ValueError(f"{PLAN_NAME}: port patch {n} needs name, face, centre_m "
                                 "and diameter_m")
            if len(centre) != 3:
                raise ValueError(f"{PLAN_NAME}: port patch {n} has no centre in three axes")
            if float(diameter) <= 0.0:
                raise ValueError(f"{PLAN_NAME}: port patch {n} has diameter {diameter}, which is "
                                 "not a mouth")
            cut.append({"name": str(name), "type": str(p.get("type") or "patch"),
                        "face": str(face),
                        "centre_m": (float(centre[0]), float(centre[1]), float(centre[2])),
                        "diameter_m": float(diameter)})
        out["port_patches"] = tuple(cut)
    return ConjugatePlan(**out)


def ports_from(plan: ConjugatePlan):
    """The port plan as the mesher's own frozen type, or None when the part is sealed.

    A sealed part is still worth meshing - the branching test part is the hardest topology in the
    set and has no ports at all - so no inlet is a legal plan and not an error.

    TWO ROADS REACH THE SAME TYPE, and for a while only one of them arrived. `plan.inlet` and
    `plan.outlet` are BLOCK FACES, chosen by `conjugate.plan_ports` from the six sides the coolant
    is flush with; `plan.port_patches` are MOUTHS, each carved into a face at a centre and a
    diameter the customer confirmed. The product only ever fills the second - a real part is not a
    block cut out of a channel array - so `plan.inlet` was empty on every customer run, this
    returned None, and `conjugate.verify`'s entire port section is behind `if plan is not None`.

    WHAT THAT COST, on job b6762d5c (2026-11-13, the first customer plate through the whole
    product). The run declared three mouths; `topoSet` found 1,714 faces under the inlet's box and
    1,743 under the third mouth's, and ZERO under the outlet's - that opening is sealed in the CAD,
    so the two the coolant actually has are the ones the customer had named inlet and not-an-
    opening. `createPatch` then did what it is told to do with an empty patch: "Removed zero-sized
    patch outlet". The mesh was delivered with an inlet, a sealed mouth and no outlet at all,
    nothing anywhere fixes its pressure, and the report said `"ports": null` and listed three
    problems, not one of which was this one. The check that catches it exactly - "the outlet patch
    exists on the fluid region with ZERO faces ... the solve dies in the preconditioner" - had been
    written months earlier and was never reached.

    A mouth typed `wall` is a declared opening somebody said was not a port. It goes in `walls`,
    where `verify` says how many faces it carries, because an unused opening the size of the inlet
    is what a mis-assigned port looks like from the mesh.
    """
    from meshpipeline.engines.cfmesh_conjugate.conjugate import PortPlan

    if plan.inlet or plan.outlet:
        return PortPlan(inlet=plan.inlet, outlet=plan.outlet, walls=tuple(plan.port_walls),
                        reason=plan.port_reason or "carried in the plan")
    by_role: dict[str, list[str]] = {}
    for cut in (plan.port_patches or ()):
        name = str(dict(cut).get("name") or "").strip()
        role = str(dict(cut).get("type") or "").strip().lower()
        if name:
            by_role.setdefault(role, []).append(name)
    inlet = (by_role.get("inlet") or [""])[0]
    outlet = (by_role.get("outlet") or [""])[0]
    if not inlet and not outlet:
        return None
    # EVERY OTHER MOUTH, including a second inlet or outlet if the part has one: they are all
    # openings the coolant reaches, and `verify` reports each one's face count.
    named = {inlet, outlet} - {""}
    walls = tuple(n for role in by_role for n in by_role[role] if n not in named)
    return PortPlan(inlet=inlet, outlet=outlet, walls=walls, cut=True,
                    reason=plan.port_reason or "cut into a face at a centre and a diameter")


def plan_for(*, narrowest_m: float, fluid_volume_m3: float, passages: int,
             solid_lo, solid_hi, fluid_lo, fluid_hi, cells_across: int, levels: int,
             cells_across_passage_m: float = 0.0,
             patch_names: dict | None = None, lid_m: float = 0.0,
             inlet: str | None = None, outlet: str | None = None,
             no_ports: bool = False,
             background_m: float | None = None,
             fine_cell_pinned_m: float = 0.0,
             under_planner_floor: bool = False) -> tuple[ConjugatePlan, tuple, tuple]:
    """Everything derived on the host, before anything runs: (plan, block lo, block hi).

    The same sequence devtools/semiconductor/semi.py has always used, lifted so the platform and
    the command line cannot drift apart: the block from the solid's own bounds, the cell size from
    the cells asked for across the narrowest passage, the open faces from where the coolant
    reaches the block, and the ports from the passage's own extent.

    THE TOLERANCE IS COMPUTED HERE AND STORED, never recomputed in the container. It comes from
    the staircase error measured for this resolution, and if the container worked it out again
    from its own idea of the resolution, the gate and the delivered evidence could disagree about
    whether the same mesh passed.
    """
    from meshpipeline.engines.cfmesh_conjugate import conjugate as C

    grow = {"zmax": float(lid_m)} if lid_m else None
    lo, hi = C.block_bounds(solid_lo, solid_hi, grow)
    # THE BACKGROUND IS CARRIED WHEN THE CALLER HAS ONE, AND RE-DERIVED ONLY WHEN IT DOES NOT.
    #
    # Re-deriving it here from `cells_across` was a defect waiting for a non-integer. The
    # two-scale planner already computes the background it priced the whole mesh against, and
    # `background_for` happens to reproduce that EXACTLY while cells_across is a whole number -
    # which it is on the ladder path, because the ladder iterates integers. A pinned thin cell
    # makes the broad resolution an OUTCOME rather than a request, so it arrives as a float, and
    # `int(cells_across)` then truncated it: measured 2026-11-14, a pin of 25.1598 um with 8.0000
    # cells on the channel pitch reached the container as 26.4047 um and 7.6228 - and the run was
    # still reported under the pinned cell's name.
    #
    # So the caller passes what it decided. Nothing is re-derived behind it.
    background = (float(background_m) if background_m is not None
                  else background_for(narrowest_m, cells_across, levels))
    if background <= 0.0:
        raise ValueError(f"the background cell must be positive, got {background}")
    open_ = C.open_faces(fluid_lo, fluid_hi, lo, hi)
    extent = tuple(fluid_hi[k] - fluid_lo[k] for k in range(3))
    ports = None if no_ports else C.plan_ports(open_, extent, inlet=inlet, outlet=outlet)
    plan = ConjugatePlan(
        background_cell_m=float(background), levels=int(levels),
        expect_fluid_volume_m3=float(fluid_volume_m3), expect_fluid_pieces=int(passages),
        volume_tol=_tolerance(cells_across), narrowest_m=float(narrowest_m),
        inlet=(ports.inlet if ports else ""), outlet=(ports.outlet if ports else ""),
        port_walls=(tuple(ports.walls) if ports else ()),
        port_reason=(ports.reason if ports else ""),
        thickness_m=None, patch_names=_as_lists(patch_names),
        # ROUNDED, not truncated. On the ladder path this is already a whole number and nothing
        # changes; on a pinned plan the broad resolution is a float and 20.99 cells across is
        # better reported as 21 than as 20.
        cells_across=round(cells_across),
        # THE PASSAGE THAT COUNT BELONGS TO. A single-scale part counts across its narrowest, so
        # the two are the same number and the caller says nothing; a two-scale part counts across
        # its BROAD passages and the caller passes that width.
        cells_across_passage_m=float(cells_across_passage_m or narrowest_m),
        fine_cell_pinned_m=float(fine_cell_pinned_m),
        under_planner_floor=bool(under_planner_floor),
        block_lo=(float(lo[0]), float(lo[1]), float(lo[2])),
        block_hi=(float(hi[0]), float(hi[1]), float(hi[2])))
    return plan, lo, hi


def _as_lists(patch_names: dict | None) -> dict[str, list[str]] | None:
    """{"ymin": ("coolant_in", "inlet")} as JSON can hold it."""
    if not patch_names:
        return None
    return {str(face): [str(name), str(role)] for face, (name, role) in patch_names.items()}


def as_patch_names(plan: ConjugatePlan) -> dict[str, tuple[str, str]] | None:
    """...and back, as render_meshdict's patch_names wants it."""
    if not plan.patch_names:
        return None
    return {face: (str(pair[0]), str(pair[1]))
            for face, pair in plan.patch_names.items() if len(pair) >= 2}


def _tolerance(cells_across: int) -> float:
    """How far the meshed coolant may be from the CAD, for this resolution.

    The staircase error is the expected disagreement, so the bar is that error with a margin,
    never tighter than the mesher's own default - a coarse run disagreeing by more than its own
    staircase error has tagged the wrong cells, which is what this is for.
    """
    from meshpipeline.engines.cfmesh_conjugate.conjugate import DEFAULT_VOLUME_TOL

    try:
        from meshpipeline.engines.staircase_error import single_passage_error_pct
        pct = float(single_passage_error_pct(int(cells_across)))
    except Exception:                      # noqa: BLE001 - the default is a safe floor
        logger.info("conjugate plan: no staircase measurement for %s cells across; "
                    "the default tolerance stands", cells_across)
        return DEFAULT_VOLUME_TOL
    return max(DEFAULT_VOLUME_TOL, VOLUME_TOL_MARGIN * pct / 100.0)
