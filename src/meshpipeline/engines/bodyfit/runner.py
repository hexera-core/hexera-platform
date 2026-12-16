# Responsibility: Run the body-fitted chain on a staged workspace and write down what it delivered.
# Owns: the workspace layout (bodyfit_plan.json, log.<stage>, bodyfit_report.json), the stage loop, and the measurement of the DELIVERED mesh.
# Boundaries: it decides no gate (engines/bodyfit/gates.py), sizes no plan (geometry.py/plan.py) and renders no dict (dicts.py).
"""The chain, run where OpenFOAM is, and the measurements that are only possible afterwards.

WHAT THIS DOES NOT DO, said first because it is the whole reason the module is thin. Every number
it reports is produced by `engines/bodyfit/measure.py` and judged by `engines/bodyfit/gates.py`,
both of which were written and measured before any of this existed. This runs the stages in order,
stops at the first one that fails, and then measures the mesh that came out.

THE TWO THINGS IT HAS TO GET RIGHT ABOUT COST.

  MEASURE THE REGION, NEVER THE ROOT. `measure.cell_pitch` counts internal face planes over the
  whole mesh and needs about 99 GB of parse peak on the delivered plate; `cell_from_patch_areas`
  reads one patch and answers exactly, which is why the measurement below reads patches.

  BAND THE WALL MEASUREMENT. `wall_position_error` is an exact point-to-triangle distance for every
  face centre, and on the plate's full coolant wall the dense prefilter did not finish in 2 h 26 m.
  It is called on the fin band with the tree path and a worker pool, and whether the pool was
  actually got is recorded (`measure.last_parallel_fallback`) because one core is a 4.5 hour answer
  against a 17 minute one.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: The plan the driver chose, as this module writes and reads it back.
PLAN_NAME = "bodyfit_plan.json"
#: What the run wrote: every stage's exit, every verdict, and the delivered measurements.
REPORT_NAME = "bodyfit_report.json"
#: Where the surfaces live, which is where `dicts` expects to find them.
SURFACE_DIR = "constant/triSurface"
#: The regions this route delivers, and which OpenFOAM type each is.
FLUID_REGION = "fluid"
SOLID_REGION = "solid"
CHIP_REGION = "chip"
REGION_TYPE = {FLUID_REGION: "fluid", SOLID_REGION: "solid", CHIP_REGION: "solid"}

#: How many cores the wall measurement asks for. Bounded rather than "all of them": the pool
#: forks the triangle array per worker, and the plate's coolant surface is 52,334 triangles.
WALL_WORKERS = 8


def plan_to_dict(composed) -> dict:
    """A composed plan as JSON, with every field the chain is rebuilt from.

    THE PLAN AND NOT THE MEASUREMENTS THAT MADE IT. `geometry.compose` reads the CAD, which is a
    minutes-long OpenCASCADE pass that cannot run on the mesher's image; the mesher gets the
    ANSWER. The measurements ride along under `facts` so the report can say where each number came
    from without re-deriving it.
    """
    p = composed.plan
    return {
        "domain": {"name": p.domain.name, "lo": list(p.domain.lo), "hi": list(p.domain.hi)},
        "fine": {"name": p.fine.name, "lo": list(p.fine.lo), "hi": list(p.fine.hi)},
        "axes": [{"name": a.name, "target_m": a.target_m, "halvings": a.halvings} for a in p.axes],
        "extra": [{"box": {"name": r.box.name, "lo": list(r.box.lo), "hi": list(r.box.hi)},
                   "halvings": list(r.halvings)} for r in p.extra],
        "surface_levels": int(p.surface_levels),
        # THE RECIPE TRAVELS WITH THE PLAN AND NOT BESIDE IT. A plan that crossed without this
        # would reach the mesher with its interface faceZone declared and empty, which is the
        # delivered staircase: snappy exits 0, reports the same cells in and out, and nothing says
        # the wall never moved. There is deliberately no second payload key for it - see the
        # `castellate` note below, which is what one costs.
        #
        # AND IT IS OMITTED WHEN IT IS FALSE, because this file is part of the case's IDENTITY and
        # not only its instructions. `bodyfit_plan.json` is a required file (`spec.py`'s
        # `RunPolicy.required_files`), so its bytes feed `rerun_guard.case_digest` and
        # `native_submission.workspace_digest`. MEASURED on the delivered 10 Dec plate's own
        # `bodyfit_plan.json` (3,535 B, which this writer reproduces byte for byte): adding
        # `"baffled": false` moves it from sha256 ccc328c0babb2513... to 3cf594517acd62a7..., and
        # the payload digest with it - for a value `plan_from_dict` below already defaults to when
        # the key is absent, so the far side rebuilds the identical Plan either way.
        #
        # WHAT THAT COSTS IS A FINISHED MESH. `native_submission` asks
        # `prior_identical_operations` whether an EARLIER GENERATION already meshed this
        # payload_digest and left the result in the exchange; that row is in the database, so it
        # outlives the worker, the restart and the deploy that the in-process ledgers do not. Job
        # 93e92d71 meshed the same cold plate twice for 2 h 32 min each because that match failed
        # once already. A digest that moves on a deploy is the same failure with a different cause.
        #
        # So a plan that is NOT baffled renders the bytes it rendered before this recipe existed,
        # and a baffled plan - which no earlier tree could have produced, so nothing earlier can be
        # matched against it - carries the key. The alternative was considered and refused: keeping
        # the key and accepting the shift buys an explicit `false` that no reader distinguishes
        # from absence, at the price of unmatchable digests on every job in flight across a deploy.
        **({"baffled": True} if p.baffled else {}),
        # THE WETTED AREA TRAVELS WITH THE PLAN. A castellated plan is priced off an area and not
        # off a box (`plan.castellated_cells`), the area comes from a CAD pass that cannot run on
        # the mesher's image, and `plan_from_dict` rebuilds the Plan on the far side - so a plan
        # that crossed without it would arrive priced at its background alone.
        "wetted_area_by_band_m2": [[float(v) for v in row] for row in p.wetted_area_by_band_m2],
        "across_axis": int(p.across_axis), "depth_axis": int(p.depth_axis),
        "depth_planes": [float(x) for x in p.depth_planes],
        "notes": list(p.notes),
        "across_passage_m": float(composed.across_passage_m),
        "depth_m": float(composed.depth_m),
        "along_pitch_m": composed.along_pitch_m,
        "along_axis": int(composed.along_axis),
        "facts": dict(composed.facts),
    }


def plan_from_dict(d: dict):
    from meshpipeline.engines.bodyfit.plan import Axis, Box, Plan, Refined

    dom, fine = d["domain"], d["fine"]
    return Plan(
        domain=Box(dom.get("name") or "domain", tuple(dom["lo"]), tuple(dom["hi"])),
        axes=tuple(Axis(a["name"], float(a["target_m"]), int(a["halvings"]))
                   for a in d["axes"]),
        fine=Box(fine.get("name") or "fine", tuple(fine["lo"]), tuple(fine["hi"])),
        surface_levels=int(d.get("surface_levels") or 0),
        baffled=bool(d.get("baffled") or False),
        wetted_area_by_band_m2=tuple(
            tuple(float(v) for v in row) for row in (d.get("wetted_area_by_band_m2") or ())),
        across_axis=int(d.get("across_axis") or 0),
        depth_axis=int(d.get("depth_axis") or 1),
        extra=tuple(Refined(Box(r["box"].get("name") or "extra", tuple(r["box"]["lo"]),
                                tuple(r["box"]["hi"])), tuple(int(h) for h in r["halvings"]))
                    for r in (d.get("extra") or ())),
        depth_planes=tuple(float(x) for x in (d.get("depth_planes") or ())),
        notes=tuple(str(x) for x in (d.get("notes") or ())),
    )


def write_plan(workspace, payload: dict) -> Path:
    p = Path(workspace) / PLAN_NAME
    p.write_text(json.dumps(payload, indent=2, sort_keys=True))
    return p


def read_plan(workspace) -> dict | None:
    p = Path(workspace) / PLAN_NAME
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()) or None
    except (OSError, ValueError):
        logger.warning("bodyfit: %s is not readable JSON", p)
        return None


def read_report(workspace) -> dict:
    p = Path(workspace) / REPORT_NAME
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text()) or {}
    except (OSError, ValueError):
        return {}



def _lift_region_dicts(ws: Path) -> dict:
    """Copy the region dictionaries the DECOMPOSED split left in `processor0/system/` up to the
    case root, where every later `-region` command looks for them. See `native.SPLIT_STAGE` for
    the measurement: without this the review's own interior export exits 1 on a mesh that passed
    every gate.

    NEVER CLOBBERS. A file already at the root was put there by the build - the port cut writes its
    own topoSetDict to the same directory - and it wins, which is what the sibling route's `cp -rn`
    buys. Returns what it did, because a stage that reports nothing cannot be checked later.
    """
    src = ws / "processor0" / "system"
    if not src.is_dir():
        return {"why": "the split ran on one core, so it wrote the region dictionaries at the root"}
    lifted: list[str] = []
    kept: list[str] = []
    # Everything under it, not only the region directories. MEASURED: a decomposed split of this
    # chain leaves exactly `fluid/` and `solid/`, each holding fvSchemes and fvSolution and nothing
    # deeper. The walk is general anyway, because the sibling route's `cp -rn processor0/system/.`
    # is, and a dictionary this skipped would fail the same way the missing ones did.
    for f in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = f.relative_to(src)
        target = ws / "system" / rel
        if target.exists():
            kept.append(str(rel).replace(chr(92), "/"))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, target)
        lifted.append(str(rel).replace(chr(92), "/"))
    return {"lifted": lifted, "kept": kept}


def _zones_here(ws: Path) -> dict:
    """Per-zone cell counts for the mesh in `ws`, decomposed or not.

    `cell_zones` parses ONE `cellZones` file. Under mpirun there is one per rank holding that
    rank's partition, so the total is their sum; the single-file path is what a serial chain
    leaves. Both are read from the FILE and never from a log - the log read is what once made
    `report["zones"]` empty on every run, so every delivery published a cell count of None and
    the review's export guard priced the mesh at 0 cells.
    """
    from meshpipeline.engines.bodyfit import native as N  # local, as every peer here is

    pzs = [p / "constant" / "polyMesh" / "cellZones" for p in sorted(ws.glob("processor*"))]
    found = [z for z in pzs if z.exists()]
    if found:
        total: dict[str, int] = {}
        for z in found:
            for name, n in N.cell_zones(z.read_text(errors="replace")).items():
                total[name] = total.get(name, 0) + int(n)
        if total:
            return total
        return {"why": f"the zones stage wrote cellZones on {len(found)} rank(s) with no zones in "
                       "any of them"}
    zf = ws / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        return N.cell_zones(zf.read_text(errors="replace"))
    return {"why": "the zones stage wrote no constant/polyMesh/cellZones, on one core or any rank"}


def _face_zones_here(ws: Path) -> dict:
    """Per-zone FACE counts for the mesh in `ws`, decomposed or not - what the snap was ASKED to
    baffle.

    Same two shapes and the same file-not-log rule as `_zones_here`, for the same reasons and one
    more that is specific to this file: the count the snap is handed exists in NO log. topoSet
    prints 37,215 on the measured one-zone arm and the decomposed files hold that same 37,215 - both
    count a zone face on a processor boundary once per side - and it is `redistributePar`, with
    `preserveFaceZones`, that re-decomposes to 35,541, which is what snappy baffles. That stage
    prints no zone size, so only the file carries the number. Measured on both sides of the
    redistribution at /home/rehaan/cust/rbz/fz6; see `native.face_zones`.
    """
    from meshpipeline.engines.bodyfit import native as N  # local, as every peer here is

    pzs = [p / "constant" / "polyMesh" / "faceZones" for p in sorted(ws.glob("processor*"))]
    found = [z for z in pzs if z.exists()]
    if found:
        total: dict[str, int] = {}
        for z in found:
            for name, n in N.face_zones(z.read_text(errors="replace")).items():
                total[name] = total.get(name, 0) + int(n)
        if total:
            return total
        return {"why": f"the pre-snap stage wrote faceZones on {len(found)} rank(s) with no zone "
                       "named in any of them"}
    zf = ws / "constant" / "polyMesh" / "faceZones"
    if zf.exists():
        return N.face_zones(zf.read_text(errors="replace"))
    return {"why": "no constant/polyMesh/faceZones was written, on one core or any rank, so how "
                   "many baffles the snap was asked for was not read here"}


def _write_interface_skew(report: dict, found) -> None:
    """Put each region's skewness split, and every far side's reading of it, on its report row.

    On a two-region mesh the number `gate_check_mesh` refuses on is usually the INTERFACE, and then
    both regions refuse the same surface with two different numbers - 4.09397225225 and
    4.12261148536 on the same four faces of arm q10, which read 0.0559 as internal faces of the
    identical unsplit mesh. Each row keeps its own split and EVERY other region's beside it, so the
    refusal can say that instead of reporting whichever side came out worse as if it were the mesh.
    `gates.INTERFACE_SKEW_BAR` carries the kernel-level reason and the bar it is still waiting on a
    solve to move.

    EVERY OTHER REGION IS HANDED OVER AND THE GATE PICKS THE FAR SIDE BY PATCH NAME. This used to
    hand the gate ONE other region, chosen HERE by whose maximum was higher, which the gate then
    called "the other side of the same surface". That is true of two regions and false of three: on
    the real three-region wincht run the solid's 3.144681238 is on its interface with the FLUID and
    this chose the CHIP, whose 1.86e-09 beat the fluid's 5.25e-13, so a refusal would have named a
    48-face surface for a number off a 1,168-face one and subtracted the two.
    `gates.interface_partners` reads the far side off the `<mine>_to_<theirs>` patch names instead.

    AND `interface_skew_ok` IS NULL FOR EXACTLY ONE CASE: checkMesh REFUSED this region and the
    skewness check is not what it refused on. `true` beside a `checkmesh_verdict: failed` reads as
    absolution for a refusal this gate formed no verdict on - misleading in exactly the direction
    that matters. MEASURED on a real two-region mesh built for it (/home/rehaan/cust/aspect: an
    orthogonal lattice of 8 mm x 8 mm x 2 um cells, `***High aspect ratio cells found, Max aspect
    ratio: 4000` and `Failed 1 mesh checks.` on BOTH regions, with no `***Max skewness` line at
    all - the fluid reads `Max skewness = 1.08420217249e-15 OK.` and the solid 2.23514003834e-15 -
    and no `sets/skewFaces` written anywhere) this key read `true` on a refused mesh.
    `interface_skew_why` is written either way - it is the measurement, and a measurement with no
    verdict is worth reading.

    A MESH THAT PASSED READS `true`, AND THE FIRST VERSION OF THIS NULLED IT. The condition shipped
    as `n_reported > 0` alone, and checkMesh prints `***Max skewness = ..., N highly skew faces
    detected` ONLY when the skewness check FIRED - which it does not on a mesh it is about to call
    `Mesh OK`. So every clean region lost the key too, the DELIVERED plate among them: both its
    regions read `Max skewness = 3 OK.` and `Mesh OK.` (harvest/logs/log.checkMesh.fluid:102,105
    and .solid:107,110), wrote no `skewFaces` set, and would have published `null` for a surface
    this gate had in fact judged and passed. That is an undisclosed side effect on passing meshes
    and it is corrected here: `checkmesh_ok` is the second way to be decided, so the null is
    confined to the refusal it was built for. `gate_interface_skew` DOES form a verdict with no
    skew faces - its `not n_bnd` arm returns `True, "...; nothing over the threshold"` - so this is
    publishing a verdict that already exists rather than inventing one.

    THE REFUSAL THAT NULLS IT IS ASPECT RATIO AND NOT NON-ORTHOGONALITY, because a mesh that fails
    checkMesh on non-orthogonality ALONE does not exist below a 90-degree error. A two-region block
    sheared to 80 degrees (/home/rehaan/cust/nonortho) prints
    `Mesh non-orthogonality Max: 80.0000000003 average: 63.3141223714` and
    `*Number of severely non-orthogonal (> 70 degrees) faces: 896.` - a warning with a single star -
    and then `Mesh OK.` on both regions. checkMesh's `>70` branch does not count as a failed check;
    only the `>90` branch does. Any mesh of this family that fails is also geometrically invalid,
    so the high-aspect-ratio case is the clean one-check failure, and the property under test is
    the same: checkMesh refused, and not for skewness.
    """
    from meshpipeline.engines.bodyfit import gates as G

    for region in found:
        row = report.setdefault("regions", {}).setdefault(region, {})
        mine = row.get("skew_split") or {}
        sv = G.gate_interface_skew(
            region, mine,
            others=[(r, (report["regions"].get(r) or {}).get("skew_split") or {})
                    for r in found if r != region])
        # DECIDED EITHER WAY ROUND: the skewness check fired and has a verdict of its own, or
        # checkMesh passed the region and there is no other refusal for a `true` to absolve. Only
        # "refused, and not for skewness" is left unpublished. `checkmesh_ok` is written on this
        # same row by the checkMesh loop above, before this runs.
        decided = bool(mine.get("n_reported") or 0) or bool(row.get("checkmesh_ok"))
        row["interface_skew_ok"] = bool(sv.passed) if decided else None
        row["interface_skew_why"] = sv.why


def _skew_face_set(ws: Path, region: str) -> list[int]:
    """The face indices checkMesh itself wrote for this region, or an empty list.

    AN ABSENT SET IS NOT AN ERROR HERE: checkMesh writes `sets/skewFaces` only when it found faces
    over the threshold, so on a clean region there is nothing to read and the empty list is the
    honest answer. `gates.skew_face_split` is what turns "no indices" into a measurement and
    `gate_interface_skew` is what refuses a log it could not locate at all - a missing SET and a
    missing LOG are different, and only the second is a silence.
    """
    p = ws / "constant" / region / "polyMesh" / "sets" / "skewFaces"
    try:
        text = p.read_text(errors="replace")
    except OSError:
        return []
    body = text[text.index("}", text.index("FoamFile")):] if "FoamFile" in text else text
    m = re.search(r"(\d+)\s*\(([^)]*)\)", body)
    if not m:
        return []
    try:
        return [int(x) for x in m.group(2).split()]
    except ValueError:
        return []


def _fluid_cells_for_review(report: dict, logs: dict) -> int:
    """How many cells the COOLANT was DELIVERED with, for the review's slab. 0 when unknown.

    A SECOND NUMBER AND NOT THE SAME ONE as the chain's `cells`. The review's slab is sized from
    how many cells the FLUID has, and on a cold plate the metal is 49-51% of the mesh by four
    independent bases from the delivered run's own logs - so handing the sum over would size the
    slab for twice the cells it is cut from and halve its thickness for nothing.

    AND `report["zones"]` ALONE IS A FLOOR ON ANY PLAN WITH LAYERS, which is the half this exists
    for. That key is read at runner.py:542, in the stage loop at `st.name == ZONES_STAGE`
    (runner.py:522), and it HAS to be read there - `splitMeshRegions -overwrite` takes `constant/polyMesh/cellZones` with
    it. But `native.stages` emits `Stage("zones")` (native.py:225) BEFORE
    `Stage("splitMeshRegions")` (native.py:233) and every `addLayers.<zone>` stage AFTER the split
    (native.py:251), and a layer pass EXTRUDES INTO THE FLUID: measured on this chain's own
    geometry, 211,328 -> 255,104 cells. So on a plan that asks for layers that reading is the
    coolant's count before the cells the customer asked for were added.

    THE LAYER PASS STATES THE DELIVERED ONE, in a log this run is already holding.
    `Layer mesh : cells:<n>` is that region's mesh after the extrusion, which is the mesh the
    review exports. `native.snappy_verdict` already reads the line (`layer_cells`) and the layers
    gate already reads this same log, so this is a second reader of a parsed line and not a second
    parser. A pass that never reached its `Finished meshing` line has no verdict and no count, and
    then the zones floor is what there is.

    A FLOOR IS SURVIVABLE AND IS NOT PRETENDED AWAY. For what this does not cover - a layer pass
    on a differently-named zone, a lost log - `review_aids._slab_direct` says which of its branches
    an under-count can reach and what it costs there: the box it sizes is a probe that `topoSet`
    then measures, and an under-count low enough to read as "the whole interior fits" exports the
    whole interior, which `_slab` then sizes off the disk and clips. That is the old route's cost,
    never a wrong publication. 0 - a zones read that failed leaves `{"why": ...}` - stands the
    slab route down altogether.
    """
    from meshpipeline.engines.bodyfit import native as N

    layered = N.snappy_verdict(logs.get(f"addLayers.{FLUID_REGION}", "")).get("layer_cells")
    if isinstance(layered, int) and layered > 0:
        return int(layered)
    zoned = (report.get("zones") or {}).get(FLUID_REGION)
    return int(zoned) if isinstance(zoned, int) else 0


def _argv_for(st) -> tuple[str, ...]:
    """The command a stage actually runs: itself, or itself under mpirun.

    `--oversubscribe` so a machine with fewer cores than `native.MESH_RANKS` runs the stage slowly
    instead of refusing to start for want of slots, which keeps the rank count a property of the
    plan and not of the VM - the same reason `OMP_NUM_THREADS` is pinned rather than read from the
    host. `--allow-run-as-root` because the mesh image runs as root and OpenMPI otherwise aborts
    before the tool is reached; it is a no-op for any other user.

    `-parallel` goes LAST, after the tool's own flags, because OpenFOAM parses its arguments in
    order and a flag after `-parallel` is still the tool's to read - but putting `-parallel` first
    would have it read as the value of whatever preceded it.
    """
    ranks = int(getattr(st, "ranks", 0) or 0)
    if ranks < 2:
        return st.argv
    return (("mpirun", "-np", str(ranks), "--oversubscribe", "--allow-run-as-root")
            + tuple(st.argv) + ("-parallel",))

#: The pre-split block `splitMeshRegions -overwrite` leaves at `constant/polyMesh`.
ROOT_BLOCK = "constant/polyMesh"


def drop_root_block(ws, report: dict) -> int:
    """Take the pre-split root block off the disk once every region is merged. Returns the bytes
    freed, 0 when it was kept.

    IT IS THE SAME OBJECT `_parallelise` REFUSES ON THE RANKS, and it was never taken off the disk.
    `splitMeshRegions -overwrite` leaves blockMesh's unsnapped background box standing at
    `constant/polyMesh`, carrying every patch with the regions' face counts ADDED TOGETHER. The
    deliverable's two-star `must_contain` refuses to be SATISFIED by it (spec.py says why at
    length), and that is all it does: every byte was still archived on the mesher, uploaded,
    downloaded, inflated at home and compressed again into the customer's bundle.

    MEASURED on the delivered 69,313,632-cell run (the bundle under /home/rehaan/harvest):
    17,405,232,956 B of a 43,718,737,739 B return, 39.81% of it, and its `faces` file alone -
    8,162,107,471 B - IS `returned_bytes.largest` and the measured FLOOR of the 86.2 s return scope
    (`return_scope.estimate_archive_bytes`: "The floor is one file"). Within the bundle's own
    members it is 44.0%.

    NOTHING READS IT, checked and not assumed. `RegionAddressing` does not occur anywhere in src/
    or tests/, so nothing maps region entities back through face/cellRegionAddressing.
    `render/detail_window.delivered_regions` skips it by name and reaches the root ONLY when no
    named region exists. `engines/bodyfit/viewer.py` refuses it outright - "draws a mesh that was
    never delivered". `boundary_index` and `boundary_quality` take the root path only when called
    with no region. The sibling snapgrid route already deletes this same block by default once its
    check has run (`snapgrid/cli.py`; `--keep-merged` is the opt-in), so the precedent is in-tree.

    THE GUARD ASKS THE ROSTER THE DELIVERY WILL ASK, not the stage name. Two named regions must be
    readable through `delivered_regions` before the root goes; if they are not, the root is the
    only mesh on the disk and it stays, whatever it costs to send. A delivery is never traded for
    a saving - which is also why this returns rather than raises, and why the caller does not
    check it.
    """
    from meshpipeline.render.detail_window import delivered_regions

    root = Path(ws) / "constant" / "polyMesh"
    if not root.is_dir():
        return 0
    named = [n for n, _p in delivered_regions(ws) if n]
    if len(named) < 2:
        logger.info("bodyfit: KEPT %s - delivered_regions found %d named region(s), not the two a "
                    "split owes, so the root is still the only mesh on the disk",
                    ROOT_BLOCK, len(named))
        return 0
    freed = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
    shutil.rmtree(root, ignore_errors=True)
    report.setdefault("dropped", {})[ROOT_BLOCK] = freed
    logger.info("bodyfit: dropped the pre-split root block %s (%d B) - regions %s are merged and "
                "are what ships", ROOT_BLOCK, freed, "+".join(named))
    return freed


def _run(case: Path, argv: tuple[str, ...], log: str, *, bashrc: str,
         timeout: int | None) -> tuple[int, str]:
    """One stage, in a guarded child process, with its output on disk under its own log name.

    THE LOG IS A FILE AND NOT A PIPE, and the handle is what `run_guarded` is given - which is how
    the stall watch resolves the file it reads (`safe_exec._log_of` takes the path off the handle).
    Two things follow, and both are measured elsewhere in this repository: a stage that HANGS is
    stopped after STALL_WINDOW_S of no sign of life instead of sitting on the rest of the run's
    budget, and `runtime/mesh_runner._output_mark` reads `*.log` growth under the workspace as the
    run's only sign of progress, so a stage whose output is held in a pipe looks silent for its
    whole duration.
    """
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    from meshpipeline.sandbox.safe_exec import run_guarded, scrubbed_subprocess_env

    out = case / log
    cmd = f". {bashrc} >/dev/null 2>&1; " + " ".join(argv)
    try:
        with out.open("w", encoding="utf-8") as fh:
            p = run_guarded(["bash", "-lc", cmd], cwd=str(case), env=scrubbed_subprocess_env(),
                            stdout=fh, stderr=subprocess.STDOUT,
                            timeout=None if timeout is None else float(timeout),
                            stall_s=STALL_WINDOW_S)
        rc = int(p.returncode)
    except Exception as exc:                 # noqa: BLE001 - the stop types vary by caller
        stalled = bool(getattr(exc, "stalled", False))
        logger.warning("bodyfit: %s was stopped - %s", argv[0],
                       f"no sign of life for {STALL_WINDOW_S:.0f} s" if stalled
                       else f"it did not finish within {timeout} s")
        return (-8 if stalled else -9), out.read_text(errors="replace") if out.exists() else ""
    return rc, out.read_text(errors="replace") if out.exists() else ""


def outside_point(plan, fluid_tri) -> tuple[tuple[float, float, float], dict]:
    """A point in the metal, measured rather than assumed: the domain corner furthest from the
    coolant.

    `dicts.snappy` needs `locationInMesh` in the material that is NOT a named zone, and
    `dicts.surface_to_cell_zones` needs an `outsidePoints` that is outside the coolant surface -
    the same requirement twice. Put it in the fluid and the solid is deleted: measured 11,648 cells
    kept against 1,352.

    A CORNER IS NOT ENOUGH ON ITS OWN. The coolant can reach a face of the box (the plate's ports
    are capped flush with the lid), so the eight candidates are ranked by their exact distance to
    the coolant surface and the furthest wins. One distance query of eight points.
    """
    from meshpipeline.engines.bodyfit.measure import distance_to_surface

    bg = plan.background_m
    cands = []
    for cx in (0, 1):
        for cy in (0, 1):
            for cz in (0, 1):
                c = []
                for i, s in enumerate((cx, cy, cz)):
                    lo, hi = plan.domain.lo[i], plan.domain.hi[i]
                    c.append(lo + 0.5 * bg[i] if s == 0 else hi - 0.5 * bg[i])
                cands.append(tuple(c))
    d = distance_to_surface(cands, fluid_tri)
    best = max(range(len(cands)), key=lambda i: float(d[i]))
    return cands[best], {"outside_point_m": [round(v, 12) for v in cands[best]],
                         "outside_clearance_m": round(float(d[best]), 12),
                         "outside_candidates": len(cands)}


def _measure_region(case: Path, region: str, *, plan, fluid_tri, across_passage_m: float,
                    band, depth_axis: int, across_axis: int, other: str,
                    patch_out: dict | None = None) -> dict:
    """Everything this route is judged on, read off ONE delivered region.

    Which patch is the wetted wall is not guessed: the interface patch `splitMeshRegions` writes is
    `<region>_to_<other>`, and that IS the wall between the coolant and the metal. The other
    patches of the fluid region are its openings and whatever face of the box it reaches.

    `patch_out` IS HOW THE WALL PATCH LEAVES THIS FUNCTION, and it exists because the next
    measurement in the caller needs the same patch of the same region. `measure.conformality` read
    `<region>_to_<other>` a second time, and a patch read is a parse of the WHOLE `faces` file:
    4,174,871,929 B of it on the delivered plate, priced at about 180 s there and measured at
    10.403 s on the 249 MB two-region case (`conformality`'s own docstring carries the breakdown).
    The geometry is not published in the report - it is three float arrays over millions of faces -
    so it goes out through a dict the caller owns rather than through the return value, which IS
    the report row.
    """
    from meshpipeline.engines.bodyfit import measure as MS

    pm = case / "constant" / region / "polyMesh"
    out: dict = {"region": region, "polymesh": str(pm)}
    if not (pm / "owner").exists():
        out["why"] = f"{region} has no polyMesh/owner, so it was never written"
        return out
    bounds = MS.read_boundary(pm)
    # read_boundary answers (nFaces, startFace), so the FACE COUNT is v[0]. v[1] is where
    # the patch starts in the face list, which as a face count is nonsense that grows with
    # the patch order.
    out["patches"] = {k: int(v[0]) for k, v in bounds.items()}
    wall = f"{region}_to_{other}"
    if wall not in bounds:
        out["why"] = (f"{region} has no {wall} patch, so the interface this route is judged on was "
                      f"not written. Its patches are {sorted(bounds)}")
        return out
    p = MS.patch_geometry(pm, wall)
    if patch_out is not None:
        patch_out["patch"] = p
    out["wall_patch"] = wall
    out["wall_faces"] = len(p)
    # BOTH RULERS, because one of them cannot read a body-fitted wall. `delivered_cell` runs
    # the lattice ruler first and the octree-ladder ruler when that refuses, and publishes
    # which one answered. The lattice ruler ALONE returned None on every castellated arm and
    # on the 10 Dec delivered plate, and a null cell here is what made `gate_position` refuse
    # a wall 0.0027 um from the CAD for want of a bar and `gate_chain._gate_across` refuse
    # with UNDER_RESOLVED before `gates.gate_across` ever ran.
    cell = MS.delivered_cell(p)
    out["cell"] = cell
    out["cell_instrument"] = cell.get("instrument") or ""
    out["across"] = MS.cells_across(p, across_axis, across_passage_m, band=band,
                                    depth_axis=depth_axis)
    # FILL THE COUNT, which `measure.cells_across` leaves as None with the comment "filled by the
    # caller, which measures the mesh's own cell pitch". This was the only caller and it never
    # did, so `quality["cells_across"]` and the reviewer's `cells_across` metric were None on
    # every delivery. Divided by the pitch measured off the MESH, never one the plan chose: the
    # same division against an asked-for cell answered 13.00 on a mesh that delivers 12.00.
    # `gates.gate_across` recomputes this from the same two numbers and remains the authority;
    # this is the figure a manifest and a reviewer read.
    _pitch = (cell or {}).get("cell_m")
    if (isinstance(_pitch, (list, tuple)) and 0 <= across_axis < len(_pitch)
            and _pitch[across_axis] and out["across"].get("median_m") is not None):
        out["across"]["across"] = float(out["across"]["median_m"]) / float(_pitch[across_axis])
    out["position"] = MS.wall_position_error(p, fluid_tri, band=band, depth_axis=depth_axis,
                                             workers=WALL_WORKERS)
    # THE ANGLE, HERE, because this is the only place `p` and the CAD are both in hand and the
    # patch is already read. `measure.offaxis_share` and `gates.gate_angle` were both written and
    # both tested and NEITHER was ever called by the product, so the one failure an area-weighted
    # distance cannot see went unjudged: a snap that followed the axis-parallel walls and
    # flattened the 22 to 26 degree segments. It costs one pass over faces already in memory.
    out["offaxis"] = MS.offaxis_pair(p, fluid_tri, band=band, depth_axis=depth_axis)
    out["parallel_fallback"] = MS.last_parallel_fallback()
    return out


#: The stage that writes `constant/polyMesh/cellZones`, named once because the cell count is read
#: off that file during the loop and nothing later can re-read it.
ZONES_STAGE = "zones"


#: The two phases after the last checkMesh that write no stage log of their own. A phase that
#: writes nothing under the workspace for longer than `pipeline_budget.PROGRESS_GRACE_S`
#: (900 + 120 s) is a SILENT WINDOW: the job stops counting it as progress and the lease is lost
#: under a run that is working perfectly. Both of these are provably multiples of that grace on a
#: plate - the wall measurement alone is priced at about 17 minutes in `_measure_region`'s own
#: docstring, and the index pass runs over the delivered plate's 186,654,298 faces, 2.5x the face
#: count the peer engine measured at 999 s. Declared here rather than imported from
#: cfmesh_conjugate because the engine contract forbids that reach; the strings match its log
#: names on purpose, so an operator reads the same two files on either route.
MEASURE_PHASE = "bodyfit_measure"
INDEX_PHASE = "boundary_index"


def _run_bodyfit_local(workspace, *, bashrc: str, timeout: int) -> dict:
    """Build the body-fitted case the staged plan asks for, measure it, and report.

    Returns the dispatch contract's dict: `rc`, `timed_out`, `log_tail`, plus `report`.
    """
    from meshpipeline.engines.bodyfit import dicts as D
    from meshpipeline.engines.bodyfit import gates as G
    from meshpipeline.engines.bodyfit import native as N
    from meshpipeline.engines.bodyfit.measure import _stl_triangles, conformality

    ws = Path(workspace)
    # WHEN THIS RUN STARTED, because two passes after the mesh have to be able to decline. The
    # review surface is priced off the delivered boundary table and is not STARTED if it cannot
    # finish inside what is left of the run's budget - a pass killed with the machine leaves a
    # part-written artifact and nothing to say why. The budget itself is the engine's own
    # (spec.run_policy.run_timeout), never this function's per-stage `timeout`.
    t0 = time.monotonic()
    staged = read_plan(ws)
    if not staged:
        return {"rc": -3, "timed_out": False,
                "log_tail": f"[BODYFIT] no {PLAN_NAME} in the workspace - the driver writes it "
                            "before the mesher runs, so there is nothing here to build"}
    plan = plan_from_dict(staged)
    zoned = tuple((str(s), str(z)) for s, z in (staged.get("zoned") or ()))
    if not zoned:
        return {"rc": -3, "timed_out": False,
                "log_tail": "[BODYFIT] the plan names no (surface, zone) pair, so nothing would "
                            "be tagged and the split would produce one region"}
    solid_zone = str(staged.get("solid_zone") or SOLID_REGION)
    layers = int(staged.get("layers") or 0)
    layer_zones = tuple(str(z) for z in (staged.get("layer_zones") or ()))
    #: `seconds` TIMES THE WORK AFTER THE CHAIN TOO, which it did not and which hid 45% of the
    #: wall clock. MEASURED, job 64c5ef27 on 2026-12-10, the 69,313,632-cell plate: the chain's own
    #: stages summed to 7,626 s and the engine took 13,946.9 s, so 6,321 s - 1.76 h, more than the
    #: snap and the merge together - was spent in `write_coupled_case`, two `write_index` passes
    #: over 20.2M boundary faces and `review_aids`, with no number against any of them. Nothing can
    #: be shortened that cannot be seen, and this is also the stretch whose silence made the worker
    #: give the whole mesh up (see cloud_run_client's wait-out branch).
    report: dict = {"plan": staged, "stages": [], "exits": {}, "seconds": {}, "regions": {}}

    # the case's own dictionaries, then the surfaces the plan names must actually be there
    from meshpipeline.engines.bodyfit.case_scaffold import write_case_skeleton
    write_case_skeleton(ws)
    sdir = ws / SURFACE_DIR
    missing = [s for s, _z in zoned if not (sdir / s).exists()]
    if missing:
        return {"rc": -3, "timed_out": False,
                "log_tail": f"[BODYFIT] the plan names {missing} under {SURFACE_DIR}/ and they "
                            "are not staged, so there is no surface to snap to"}
    fluid_tri = _stl_triangles(sdir / zoned[0][0])
    point, point_facts = outside_point(plan, fluid_tri)
    report["geometry"] = point_facts

    _ranks, _ranks_why = N.mesh_ranks()
    report["ranks"] = {"ranks": _ranks, "why": _ranks_why}
    logger.info("bodyfit: the refinement and the snap run on %d rank(s) - %s",
                _ranks, _ranks_why)
    # WHETHER CASTELLATION RUNS IS THE PLAN'S OWN ANSWER AND NOT A SECOND KEY BESIDE IT.
    # `castellate` used to be read straight off the payload while `surface_levels` sat in the same
    # payload saying the opposite, and the two could not be made to agree by anything: a plan with
    # levels on its surfaces and `castellate` false emits `refinementSurfaces fluid { level (n n); }`
    # into a dict whose `castellatedMesh` is false, which is the shape that delivered a staircase
    # and called it body-fitted. `Plan.castellated` is the one answer - levels on, ladder empty -
    # and a payload that disagrees is a refusal rather than a silent winner.
    want = bool(staged.get("castellate")) if "castellate" in staged else plan.castellated
    if want != plan.castellated:
        return {"rc": -3, "timed_out": False,
                "log_tail": f"[BODYFIT] the plan says castellate={plan.castellated} "
                            f"(surface_levels {plan.surface_levels}, halvings "
                            f"{tuple(a.halvings for a in plan.axes)}) and the payload says "
                            f"castellate={want}. snappy cannot castellate a mesh refineMesh has "
                            f"left transition cells in, and it cannot tag a cellZone without "
                            f"castellating, so these two have to agree"}
    chain = N.stages(plan, solid_zone=solid_zone, inside_solid=point, zoned=zoned,
                     ranks=_ranks,
                     depth_planes=plan.depth_planes or None,
                     castellate=plan.castellated,
                     layers=layers, layer_zones=layer_zones)
    # THE ZONE DICT THE CHAIN NEEDS WHEN CASTELLATION IS OFF, written with the measured point.
    # `native.stages` renders it from `dicts.surface_to_cell_zones`, so nothing is authored here.
    logs: dict[str, str] = {}
    # THE MERGES STILL OWED, BY NAME. The decomposed copy is the only way back from a
    # partial merge, so it may not go until EVERY region has been put together. Tracked by
    # name rather than by position because the loop below walks the chain without an index
    # and a test pins that shape.
    _merges_owed = {s.name for s in chain if s.name.startswith(N.RECONSTRUCT_STAGE)}
    for st in chain:
        if st.dict_name:
            # A LAYER PASS'S DICT LIVES UNDER system/<region>/ (native.stages names it
            # "<zone>/snappyHexMeshDict", with no -dict flag, because OpenFOAM resolves a region's
            # dicts there). So the parent has to exist, and it does not after write_case_skeleton.
            target = ws / "system" / st.dict_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(st.dict_text)
        _t0 = time.monotonic()
        rc, text = _run(ws, _argv_for(st), st.log_name(), bashrc=bashrc,
                        timeout=timeout)
        _secs = round(time.monotonic() - _t0, 1)
        logs[st.name] = text
        if st.name == N.SPLIT_STAGE and rc == 0:
            report["region_dicts"] = _lift_region_dicts(ws)
        if st.name in (N.PRE_SNAP_STAGE, N.REDISTRIBUTE_STAGE) and rc == 0:
            # HOW MANY BAFFLES THE SNAP IS ABOUT TO BE ASKED FOR, read off the mesh it is handed.
            # `Created N baffles` was recorded with nothing to compare it against, so a faceZone
            # that came out under-filled - which is what the multi-zone algebra did - read exactly
            # like a healthy run. Both stage names are read and the LATER one wins, because the
            # redistribution moves zone faces between ranks after the stage that filled the zone
            # and a serial plan has no redistribution at all.
            report["face_zones"] = _face_zones_here(ws)
        if st.name == ZONES_STAGE:
            # READ THE FILE, NOT THE LOG, AND READ IT HERE.
            #
            # `native.cell_zones` parses a `cellZones` FILE - its own docstring says so, and warns
            # that the `names 2 ( a b )` header is present and correct while both zones are empty,
            # which cost one wrong read already. It was being handed this stage's LOG, so
            # `report["zones"]` was {} on every single run. Two things read it and both went
            # quiet: `finalize` publishes the delivered cell count out of it, so every delivery
            # said None, and the review's interior-export guard prices the mesh with it, so
            # `cells` was 0 and a refused mesh of ANY size still exported a second copy of every
            # cell.
            #
            # It has to be read at this point in the chain rather than with the other verdicts:
            # `splitMeshRegions -overwrite` runs later and takes the root polyMesh with it, so by
            # then there is no file to read.
            # AND SUM THE RANKS WHEN IT RAN DECOMPOSED. The zones stage runs under mpirun now,
            # and then each rank writes only ITS OWN partition's zones, so the single-file read
            # finds nothing at all - which is exactly the empty `report["zones"]` described above.
            # Verified on the real decomposed state: eight ranks summed give 1,095,701 fluid and
            # 1,032,003 solid, the same numbers to the cell as the serial arm.
            report["zones"] = _zones_here(ws)
        # SECONDS ARE PART OF THE RECORD. Corintis require the mesh in under an hour
        # (2 h absolute), and the body-fitted plate took 17,998 s of VM time across
        # these 23 stages with no clock on any of them - so the only way to learn
        # where the five hours went was to watch a second run from the outside and
        # guess from RSS. One float a stage removes that.
        if st.name.startswith(N.RECONSTRUCT_STAGE) and rc == 0:
            # PROVE IT IS WHOLE BEFORE DROPPING THE ONLY OTHER COPY. reconstructParMesh that was
            # interrupted exits 0 with some of the polyMesh missing, and what reads it next builds
            # the delivered regions out of whatever it finds. The decomposed copy is the only way
            # back, so it is checked first and KEPT on failure.
            #
            # The chain merges ONE REGION PER STAGE now (`reconstructParMesh.<region>`), so the
            # file to check is that region's, and the decomposed copy may only go once every one
            # of them is whole - hence `_merges_left`, not "this stage is the reconstruct".
            _region = N._region_of(st)
            _pm = (ws / "constant" / _region / "polyMesh") if _region else (ws / "constant" / "polyMesh")
            _missing = [f for f in N.REQUIRED_POLYMESH if not (_pm / f).exists()]
            if _missing:
                _where = f"constant/{_region}/polyMesh" if _region else "constant/polyMesh"
                return {"rc": -3, "timed_out": False,
                        "log_tail": f"[BODYFIT] {st.name} exited 0 but {_where} is missing "
                                    f"{_missing}, so the mesh is not whole. The decomposed copy "
                                    f"has been kept."}
            _merges_owed.discard(st.name)
            if not _merges_owed:
                # THE DELIVERABLE, NOT THE DISK RUNNING OUT. The disk this run gets is DERIVED
                # and nothing fixes it: the plan prices the workspace off
                # `plan.WRITTEN_BYTES_PER_CELL` (1818 B/cell, which is 909 DOUBLED precisely
                # because this chain holds the decomposed block AND the merged regions), `driver`
                # hands that figure to `mesh_machine.choose`, and `gce_vm.disk_gb_for` then buys
                # 4x it plus 50 GB on a 200 GB floor - 522 GB at the 118 GiB this used to quote,
                # not the 257 GB it quoted beside it. The nearest thing to 257 anywhere in this
                # path is the MEMORY of the n2-highmem-32 that run landed on (256 GiB), which is
                # not a disk; and gce_vm's own finding about the 4x is that it "was never the
                # thing that ran out". Both copies at once are what that priced disk already
                # paid for.
                #
                # WHAT DOES DEPEND ON THE COPY GOING is the deliverable's own proof, and it is
                # not the return either (`gce_vm.RETURNED_SHARE_OF_WORKSPACE` is 1.05 of the SAME
                # doubled figure, so it has room for both copies). It is `spec.py`: `must_contain`
                # is a TWO-STAR pattern, and two stars only guarantee `constant/<region>/polyMesh`
                # while this bundle declares no `processor*` member - with one present,
                # `processor0/constant/polyMesh/points` satisfies that same pattern, and that is
                # blockMesh's unsnapped background box, which is the very thing the second star
                # exists to refuse. Done in Python rather than as an `rm -rf processor*` stage so
                # the path cannot be anything but this workspace, whatever the shell would have
                # made of the glob.
                for pdir in sorted(ws.glob("processor*")):
                    if pdir.is_dir():
                        shutil.rmtree(pdir, ignore_errors=True)

                drop_root_block(ws, report)
        report["stages"].append({"name": st.name, "argv": list(st.argv), "rc": rc,
                                 "log": st.log_name(), "seconds": _secs})
        report["seconds"][st.name] = _secs
        report["exits"][st.name] = rc
        # checkMesh IS REPORTED AND NOT GATED HERE (gates.EXIT_REPORTED_NOT_GATED). It exits
        # non-zero on a mesh with a failed check, and that mesh still exists and is still worth
        # judging - `gate_check_mesh` reads its log and decides, and `gate_stage_exits` reports the
        # exit without blocking on it. Aborting the chain here would throw away a built mesh over a
        # verdict the gates are the ones to reach.
        if rc != 0 and not st.name.startswith("checkMesh"):
            tail = "\n".join(text.splitlines()[-40:])
            report["failed_stage"] = st.name
            write_report(ws, report)
            # THE SHARED SEAM, so a stopped stage is classified the way every other engine's is.
            # Hand-building this dict left out `outcome`, `signal`, `command` and `stage`, which
            # are what the pipeline reads to tell a kill from a timeout from an ordinary failure.
            # `_run` returns -8 for a stall and -9 for the wall and BOTH are a timeout here: left
            # to the default, a negative rc is classified `signalled`, and a stall would have read
            # as an ordinary exit and been retried into hanging again.
            from meshpipeline.sandbox.safe_exec import NativeOutcome, describe_native_result
            res = describe_native_result(
                returncode=rc, args=list(st.argv), stage=st.name,
                output=f"[BODYFIT] {st.name} exited {rc}\n{tail}",
                outcome=NativeOutcome.timed_out if rc in (-8, -9) else None)
            # A STALL AND THE WALL ARE NOT THE SAME STOP. `describe_native_result` sets no
            # `stalled` key, and `native_time.stopped_at_the_wall` is
            # `timed_out and not result.get("stalled")` - so without this a HANG read as "still
            # working at the Cloud Run wall", RUN-5 cited itself, and the byte-identical stuck
            # case ran again on a VM whose wall is 20 h instead of 3.83 h. The builder was then
            # coached about mesh size on a run that was never slow. `_run` returns -8 for a
            # stall and -9 for the wall; every peer sets this flag (cfmesh_conjugate/native.py,
            # snappy/native.py, snappy_multiregion/native.py, gmsh/gmsh_runner.py).
            if rc == -8:
                res["stalled"] = True
            res["report"] = report
            return res

    # the verdicts the chain's own logs carry
    # THE COUNT IS REPORTED AGAINST THE COUNT THAT WAS ASKED FOR. `gate_snap` reads this dict and
    # refuses a shortfall; `report["face_zones"]` is {} on a plan that is not baffled, which leaves
    # `baffles_expected` None and the gate silent, exactly as it was.
    report["snap"] = N.baffles_expected(
        N.snappy_verdict(logs.get("snappyHexMesh", "")),
        report.get("face_zones") or {},
        # THE NAMES THE PLAN ASKED FOR, from the one function that enumerates them - the same list
        # `native.stages` hands `preserveFaceZones`, so the decomposer cannot be told to preserve a
        # zone this check has never heard of. Empty on a plan that is not baffled, which leaves
        # `baffle_zones_missing` empty and the gate silent.
        D.pre_snap_zone_names(zoned, solid_zone) if plan.baffled else ())
    report["split"] = N.split_verdict(logs.get("splitMeshRegions", ""))
    # `report["zones"]` is NOT set here: it is read off `constant/polyMesh/cellZones` in the stage
    # loop above, while that file still exists. This line used to parse the topoSet LOG with the
    # file reader and produced {} forever.
    report.setdefault("zones", {})
    if layers:
        # EACH LAYER PASS'S OWN LOG, READ WITH THE READER WRITTEN FOR IT.
        #
        # This read the SNAP stage's log with `layers_were_added`, and neither half of that could
        # ever be right. `native.stages` says in its own comment that layers cannot be added in
        # the snap pass - "NO LAYERS IN THIS PASS, AND THAT IS NOT A CHOICE ... exited 0 with
        # 211,328 cells in and 211,328 out" - so the snap log never carries a
        # `Layer mesh : cells:` line; and the `addLayers.<zone>` log that does carry one has no
        # `Snapped mesh : cells:` line to compare it against, because the pass runs with
        # `snap false`.
        #
        # So a post-split pass that extruded 211,328 -> 255,104 cells came back added=False with
        # "the log has no 'Layer mesh : cells:' line, so no layer pass ran", and the BLOCKING
        # layers gate refused the delivery for MESH_QUALITY. `native.layers_only_verdict` exists
        # for exactly this - its docstring names the two lines and why - and had no caller
        # anywhere in src/ or tests/.
        zones = list(layer_zones) or [FLUID_REGION]
        seen = {z: N.layers_only_verdict(logs.get(f"addLayers.{z}", "")) for z in zones}
        bad = [(z, w) for z, (ok, w) in seen.items() if not ok]
        report["layers"] = {
            "requested": layers,
            "added": not bad,
            # THE FAILING ZONE'S REASON, because that is the one a reader has to act on.
            # `_gate_layers` takes one `added`/`why` for the whole run and uses `zones` only to
            # name them, so folding here is what that gate reads; the per-zone rows are published
            # beside it so a multi-zone run does not lose the detail.
            "why": bad[0][1] if bad else seen[zones[0]][1],
            "zones": zones,
            "by_zone": {z: {"added": ok, "why": w} for z, (ok, w) in seen.items()},
        }

    # WHICH REGIONS EXIST IS READ OFF THE DISK, never off the split's count. `split_verdict`
    # answers "how many regions came out", which is the number the split gate compares against what
    # was asked for; it does not name them, and a case with the right COUNT and the wrong names is
    # exactly the failure the region gate exists for.
    found = sorted(d.name for d in (ws / "constant").iterdir()
                   if d.is_dir() and (d / "polyMesh" / "owner").exists())
    report["regions_found"] = found
    expected = sorted({z for _s, z in zoned} | {solid_zone})
    report["regions_expected"] = expected

    # checkMesh per region, which needs no regionProperties and cannot fall back to the root mesh
    for region in found:
        name = f"checkMesh.{region}"
        text = logs.get(name)
        if text is None:
            # the chain renders one checkMesh stage per region it was told to expect; a region on
            # disk that was not in that list is still checked, because an unchecked region is not
            # a clean one (gates.gate_check_mesh says so in those words)
            rc, text = _run(ws, ("checkMesh", "-region", region, "-constant"),
                            f"log.{name}", bashrc=bashrc, timeout=timeout)
            report["exits"][name] = rc
        v = G.gate_check_mesh(region, text)
        report["regions"].setdefault(region, {})
        report["regions"][region].update({
            "type": REGION_TYPE.get(region, "solid"),
            "checkmesh_rc": report["exits"].get(name),
            "checkmesh_ok": bool(v.passed), "checkmesh_why": v.why,
            "skew_split": G.skew_face_split(text, _skew_face_set(ws, region)),
            "log": f"log.{name}"})

    # WHICH SKEWNESS THIS IS, read while the mesh is still here.
    _write_interface_skew(report, found)

    # WATCHED, BECAUSE NOTHING IN HERE PRINTS. Everything from here to the end of the index
    # loop below runs in this process and writes no stage log: the interface measurement over
    # 2,749,185 faces, the wall position against the CAD, the conformality check and the coupled
    # case. The watch relays this process's own CPU and memory into a workspace log so the job
    # keeps counting a working run as working, and reports nothing at all for a pass that has
    # hung (engines/dispatch.watching_progress).
    from meshpipeline.engines.dispatch import watching_progress

    # AND TIMED AS ONE BLOCK, because being watched is not the same as being measured. The 26
    # OpenFOAM stages each land in `report["seconds"]` from `_run_stage`, and for a long time
    # NOTHING ELSE DID: on the 69,313,632-cell delivery (job's own result.json) the stages summed
    # to 7,625.5 s, and the unnamed remainder is **45.0% of the engine's wall clock** - 6,234.9 s
    # of `reproducibility.seconds` 13,860.4.
    #
    # THE DENOMINATOR IS NAMED BECAUSE THIS LINE USED TO MIX TWO. It said 44.7%, which is that same
    # 6,234.9 over `vm_seconds.engine_and_scope` 13,946.9 - a numerator with `return_seconds.scope`
    # (86.2 s) TAKEN OUT over a denominator with it left IN. Like for like it is either 6,234.9 /
    # 13,860.4 = 45.0% (both scope-net, the figure above and what the engine itself recorded) or
    # 6,321.1 / 13,946.9 = 45.3% (both scope-inclusive, which is the 6,321 s the note at the top of
    # this function quotes). Every second reproduces; only the ratio was wrong. And it was compared
    # against "the snap, which is 30.5%" - 2,328.5 s over the 7,625.5 s STAGE SUM, a third
    # denominator. Against the engine the snap is 16.8%, so the unnamed block is 2.7x the snap and
    # not 1.5x it, and it was invisible while mesh time was the customer's binding requirement.
    #
    # It is not dispatch's return path, which is already timed and is genuinely cheap - that run
    # recorded `bundle` 0.0 (bodyfit is not `packed_only`, so `worth_building` skips it), `measure`
    # 0.0 (a stat walk) and `scope` 86.2 s, 0.6% between them. The missing time is THIS block and
    # the index loop under it: the interface measurement, the wall position against the CAD, the
    # conformality check and the coupled case, none of which writes a stage log.
    _t_measure = time.monotonic()
    with watching_progress(ws, phase=MEASURE_PHASE):
        # the delivered measurements, on the fluid region only: it is the one with a wetted wall
        #
        # THESE BOUNDS ARE ROUNDED AND THE MESH IS NOT. `plan.fine` came through
        # `cad.scales.scales_of_field`, which writes every bound as `round(float(v), 12)`, while
        # `dicts.block_mesh` builds the stack from `plan.depth_planes` at full double precision. So
        # the channel ceiling is a cell face a hair ABOVE `band[1]`, and every consumer of this band
        # has to compare through `measure.in_band` - a bare `<=` dropped 2,762,009 of the delivered
        # plate's 7,928,859 wall faces. See `measure.BAND_TOL_M`.
        band = None
        if plan.fine is not None:
            band = (plan.fine.lo[plan.depth_axis], plan.fine.hi[plan.depth_axis])
        other = solid_zone
        if FLUID_REGION in found:
            report["regions"].setdefault(FLUID_REGION, {})
            # THE WALL PATCH IS READ ONCE AND MEASURED TWICE. `conformality` read
            # `fluid_to_solid` again out of the same polyMesh - a second parse of a 4,174,871,929 B
            # `faces` file on the delivered plate, about 180 s of the measurement phase at this
            # box's measured 29.95 MB/s - and the two readings were bit-identical by
            # construction, because it is the same file and the same arithmetic.
            _wall: dict = {}
            report["regions"][FLUID_REGION].update(_measure_region(
                ws, FLUID_REGION, plan=plan, fluid_tri=fluid_tri,
                across_passage_m=float(staged.get("across_passage_m") or 0.0),
                band=band, depth_axis=plan.depth_axis, across_axis=plan.across_axis, other=other,
                patch_out=_wall))
            try:
                report["conformal"] = conformality(ws, FLUID_REGION, other,
                                                   a_patch=_wall.get("patch"))
            except Exception as exc:                 # noqa: BLE001 - a measurement, reported as absent
                logger.warning("bodyfit: the interface could not be measured", exc_info=True)
                report["conformal"] = {"why": f"{type(exc).__name__}: {str(exc)[:200]}"}
            finally:
                # AND THE PATCH IS RELEASED THE MOMENT ITS SECOND READER IS DONE WITH IT.
                # `_wall` is a local of THIS function and `review_aids` is called from it 120
                # lines below, so without this the handed-over patch stays referenced through the
                # boundary index, the coupled case, the review surface, the interior export and
                # the pyvista clip - at least the 4,447 s between the end of the measurement
                # phase and the report write on the delivered plate (job 64c5ef27, 08:10:23 to
                # 09:24:30).
                #
                # WHAT IT WEIGHS, measured and not guessed: a `Patch` is 56.000 B a face
                # (`centre` and `normal` are (n, 3) float64 and `area` is (n,), read off
                # `runs/unit_cell_100um-8across`'s 374,400-face interface), so over that
                # delivery's 7,928,859 wall faces it is 444,016,104 B - 423.4 MiB - and the
                # largest allocation in the pass it would have been held through is the clip's
                # own `pv.read` of a 2,564,845,486 B interior. Before `patch_out` existed the
                # second reader's copy was a local of `conformality` and went away when it
                # returned; keeping the parse has to keep that, or the saving is paid for in
                # resident bytes on the one route whose peak is already 51,334,800 kB
                # (`log.foamToVTK`).
                _wall.clear()

        # THE CASE A SOLVER CAN OPEN, written AFTER checkMesh and not before.
        #
        # Both halves of this are load-bearing and the ORDER is the measured part. `regionProperties`
        # is what makes the delivered directory a multi-region OpenFOAM case at all - it is this
        # engine's deliverable marker, and without it `chtMultiRegionSimpleFoam` has nothing to read.
        # The interface patches have to be `mappedWall` for the solver to couple across them, and
        # `checkMesh` FAILS on a mappedWall patch whose sample region it cannot resolve the way the
        # solver does - so retyping before the check would fail a correct mesh, and retyping after it
        # delivers a case that is both checked and runnable.
        try:
            _t = time.monotonic()
            report["coupled"] = write_coupled_case(ws, found, solid_zone=solid_zone)
            report["seconds"]["coupled_case"] = round(time.monotonic() - _t, 1)
        except Exception as exc:                 # noqa: BLE001 - a built mesh is never lost to this
            logger.warning("bodyfit: the coupled-case files could not be written", exc_info=True)
            report["coupled"] = {"why": f"{type(exc).__name__}: {str(exc)[:200]}"}

    # The whole watched block, under the phase's own name so an operator reads one word in the
    # report and the job clock's phase log and gets the same number. `coupled_case` above is a
    # NESTED entry and not a sibling: it is part of this total, which is why the keys are not
    # summed anywhere.
    report["seconds"][MEASURE_PHASE] = round(time.monotonic() - _t_measure, 1)

    # THE BOUNDARY INDEX, AFTER THE RETYPE AND NEVER BEFORE. `write_coupled_case` above rewrites
    # each region's `boundary` file, and `boundary_index._source_stamp` carries that file's own
    # sha256 - so an index written earlier is refused by `open_index` on every read ("the mesh's
    # boundary changed since this index was written") and `viewer._region_surface` falls back to
    # the full polyMesh parse, which does not survive the delivered plate's 63,638,038 points and
    # 186,654,298 faces. NON-FATAL: a built mesh is never lost to a sidecar.
    from meshpipeline.render.boundary_index import write_index
    from meshpipeline.render.detail_window import delivered_regions

    # WATCHED TOO, AND WITH ITS OWN OUTPUT SIGN. `write_index` is one numpy pass that prints
    # nothing and writes its sidecar only at the end, so the files appearing are the only sign
    # this pass gives. Handing them to the watch as `watch_paths` is what makes a region
    # finishing count as progress rather than just this process using CPU.
    from meshpipeline.render.boundary_index import INDEX_DIRNAME

    with watching_progress(ws, phase=INDEX_PHASE,
                           watch_paths=(str(ws / "constant" / "*" / "polyMesh"
                                            / INDEX_DIRNAME / "*"),)):
        report["boundary_index"] = {}
        for name, polymesh in delivered_regions(ws):
            try:
                _t = time.monotonic()
                meta = write_index(polymesh, region=name)
                report["seconds"][f"boundary_index.{name}"] = round(time.monotonic() - _t, 1)
                report["boundary_index"][name] = {"ok": True, "faces": int(meta["n_faces"]),
                                                  "points": int(meta["n_points"]),
                                                  "buckets": int(meta["grid"]["n_buckets"])}
            except Exception as exc:             # noqa: BLE001 - a region with no index is named
                logger.warning("bodyfit: the boundary index failed for %s (non-fatal)", name,
                               exc_info=True)
                report["boundary_index"][name] = {"ok": False, "why": str(exc)}

    # WHAT THE REVIEW OPENS, built here and nowhere else - this is the side with the mesh.
    #
    # `mesh_paths.surface` is `required=True` in this engine's own render bundle
    # (`_shared._RENDER_ARTIFACTS`) and `manifest._published_surface` publishes `mesh.msh` or
    # states its absence, so until this ran a body-fitted run meshed for hours and was then
    # refused EVIDENCE_MISSING before any renderer started. It reads the boundary index written
    # just above, which is why it comes AFTER that block and not before: on a first run the
    # index is the only source the SURFACE has, and `build_region_msh` prefers a .vtp tree over
    # the index when both are on disk - so the surface is built before the interior export
    # below writes one.
    #
    # NON-FATAL, and `review_aids` is non-fatal in every branch for the same reason the index is:
    # a mesh that cost hours is not lost over a picture of it.
    from meshpipeline.engines.bodyfit.review_aids import review_aids
    from meshpipeline.contracts import native_time as NT
    from meshpipeline.engines.registry import get_spec

    try:
        # A spec may declare no run policy at all (RunPolicy | None), and reading through it was
        # only ever survivable because the except below catches the AttributeError. Say it in the
        # branch instead, down the SAME stated path, so the warning still names what was missing.
        policy = get_spec("bodyfit").run_policy
        if policy is None:
            raise ValueError("the engine declares no run policy")
        # THE WALL THIS RUN ACTUALLY RAN UNDER, not the engine's own estimate of how long it
        # might take. `run_policy.run_timeout` is declared in the spec as "AN ESTIMATE, NOT A
        # CAP" and sets the VM's lifetime; what stops the run is
        # `native_time.wall_for(workspace)`, read off the machine decision in the workspace.
        # Priced against the estimate, a build that ran longer than it arrived here with `left`
        # at 0.0, and BOTH review passes were skipped on a mesh already on disk - including
        # `mesh_paths.surface`, which `_shared._RENDER_ARTIFACTS` declares required=True, so the
        # reviewer refused EVIDENCE_MISSING after the hours the mesh cost. That is the cut-cell
        # route's job 57b613d7 (283,410,955 cells, every gate passed, refused for a missing
        # surface) reached by a different road. The wall is the honest number: a pass that cannot
        # finish before the machine goes away genuinely cannot finish.
        budget = float(NT.wall_for(ws))
    except Exception:                        # noqa: BLE001 - an unreadable policy is "unbounded"
        logger.warning("bodyfit: the run policy's budget could not be read, so the review "
                       "surface is not bounded by it", exc_info=True)
        budget = 0.0
    left = max(0.0, budget - (time.monotonic() - t0)) if budget else None
    # THE MESH'S OWN VERDICT AND SIZE, worked out BEFORE this pass rather than read back from
    # the `mesh_ok` key below - which is set after it on purpose, because the report is written
    # straight afterwards. They decide one thing only: a refused mesh over
    # `foam_export_times.VOLUME_SKIP_ABOVE_CELLS` gets no interior export, because a refused mesh
    # gets no review and the interior is a second copy of every cell. The cell count is the one
    # `finalize` publishes, out of the zone counts the split's own log carries.
    delivered_ok = all(r.get("checkmesh_ok") for r in report["regions"].values()) and \
        sorted(found) == expected
    cells = sum(v for v in (report.get("zones") or {}).values() if isinstance(v, int))
    # ...AND THE COOLANT'S OWN COUNT BESIDE IT, which is a second number and not the same one.
    _fluid_cells = _fluid_cells_for_review(report, logs)

    # THE STREAMWISE AXIS IS WHICHEVER ONE across_axis AND depth_axis LEAVE, and the review slab
    # has to be thin along it: thin across the flow, the cut shows the channel array in
    # cross-section - every channel's width and the fin between them, which is what `cells_across`
    # is gated on. Thin the other way it shows one channel's length and answers nothing. The plan
    # is the only thing that knows, so it is passed rather than inferred there.
    _left_over = {0, 1, 2} - {int(plan.across_axis), int(plan.depth_axis)}
    _t = time.monotonic()
    report["review"] = review_aids(ws, found, bashrc=bashrc, refused=not delivered_ok,
                                   cells=cells, budget_left_s=left,
                                   fluid_cells=_fluid_cells,
                                   thin_axis=(_left_over.pop() if len(_left_over) == 1 else None))
    report["seconds"]["review_aids"] = round(time.monotonic() - _t, 1)

    report["mesh_ok"] = delivered_ok
    write_report(ws, report)
    tail = "\n".join((logs.get("splitMeshRegions") or "").splitlines()[-20:])
    # THE SHARED SEAM on the way out too, for the same reason: every consumer of a mesher result
    # reads the same keys whichever engine produced it. `rc` 0 here means A MESH CAME OUT, never
    # that the mesh is good - `report["mesh_ok"]` and the gates are what judge it.
    from meshpipeline.sandbox.safe_exec import describe_native_result
    res = describe_native_result(
        returncode=0, args=list(chain[-1].argv) if chain else ["bodyfit"], stage="bodyfit",
        output=f"[BODYFIT] {len(chain)} stages, regions {found}\n{tail}")
    res["report"] = report
    return res


_REGION_PROPERTIES = """FoamFile
{{
    version 2.0; format ascii; class dictionary;
    location "constant"; object regionProperties;
}}

regions
(
{rows});
"""


def write_coupled_case(workspace, regions, *, solid_zone: str = SOLID_REGION) -> dict:
    """`constant/regionProperties` and the mapped interface, so the delivered case couples.

    THE GROUPING IS BY TYPE AND NOT ONE ENTRY PER REGION. OpenFOAM reads
    `regions ( fluid ( fluid ) solid ( chip solid ) );` - one parenthesised list per region TYPE -
    and a file with one group per region name is read as types nothing solves.

    THE INTERFACE TYPE IS `mappedWall`, and each side names the other side's patch. The pair
    `splitMeshRegions` writes is `<a>_to_<b>` and `<b>_to_<a>`, which is what makes `samplePatch`
    derivable rather than declared.
    """
    ws = Path(workspace)
    names = [str(r) for r in regions]
    groups: dict[str, list[str]] = {}
    for n in names:
        groups.setdefault(REGION_TYPE.get(n, "solid"), []).append(n)
    rows = "".join(f"    {t} ( {' '.join(sorted(v))} )\n"
                   for t, v in sorted(groups.items()))
    (ws / "constant").mkdir(parents=True, exist_ok=True)
    (ws / "constant" / "regionProperties").write_text(_REGION_PROPERTIES.format(rows=rows))
    mapped: list[str] = []
    for a in names:
        b_list = [b for b in names if b != a]
        path = ws / "constant" / a / "polyMesh" / "boundary"
        if not path.exists():
            continue
        text = path.read_text(errors="replace")
        before = text
        for b in b_list:
            patch = f"{a}_to_{b}"
            if patch not in text:
                continue
            text = _retype_patch(text, patch, b, f"{b}_to_{a}")
            mapped.append(f"{a}:{patch}")
        if text != before:
            path.write_text(text)
    return {"regions": sorted(names), "groups": {k: sorted(v) for k, v in groups.items()},
            "mapped_patches": sorted(mapped)}


def _retype_patch(text: str, patch: str, sample_region: str, sample_patch: str) -> str:
    """Retype one named patch block to mappedWall, keeping every other key it carries.

    TEXT AND NOT A PARSE, deliberately: the boundary file this chain delivers is ASCII written by
    OpenFOAM itself, the block is `<name>\n{ ... }`, and a reader that rewrote the whole file would
    have to reproduce every key `splitMeshRegions` put there. This replaces the `type` line inside
    the one named block and appends the three keys a mapped patch needs, so an nFaces or startFace
    this code has never heard of survives untouched.
    """
    i = text.find(f"\n    {patch}\n")
    if i < 0:
        return text
    j = text.find("{", i)
    k = text.find("}", j)
    if j < 0 or k < 0:
        return text
    block = text[j:k]
    import re as _re
    block = _re.sub(r"type\s+\w+;",
                    "type            mappedWall;", block, count=1)
    if "sampleMode" not in block:
        block = block.rstrip() + (
            f"\n        sampleMode      nearestPatchFace;"
            f"\n        sampleRegion    {sample_region};"
            f"\n        samplePatch     {sample_patch};\n    ")
    return text[:j] + block + text[k:]


def write_report(workspace, report: dict) -> Path:
    p = Path(workspace) / REPORT_NAME
    p.write_text(json.dumps(report, indent=2, sort_keys=True, default=str))
    return p


__all__ = ["CHIP_REGION", "FLUID_REGION", "PLAN_NAME", "REGION_TYPE", "REPORT_NAME",
           "SOLID_REGION", "_run_bodyfit_local", "outside_point", "plan_from_dict",
           "plan_to_dict", "read_plan", "read_report", "write_coupled_case", "write_plan",
           "write_report"]
