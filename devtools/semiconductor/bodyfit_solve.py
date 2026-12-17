#!/usr/bin/env python3
# Responsibility: run the conjugate acceptance solve on a body-fitted mesh and judge the mesh.
# Boundaries: reads a finished mesh off disk and drives cht.py. It meshes nothing, and it decides
# no physics of its own: every number it uses is either read from the mesh or named on the command
# line and printed back.
"""THE ACCEPTANCE TEST, ON A BODY-FITTED MESH.

WHY A SEPARATE DRIVER FROM `semi.py`. `semi solve` is the operator tool for the cfMesh conjugate
route and it reads its patch lists out of a `mesh-report.json` that route writes. The body-fitted
engine writes no such file, and inventing one would mean a second place that says what the mesh
contains. So this reads the regions and the patches STRAIGHT OFF THE MESH, out of each region's
`polyMesh/boundary`, which is the only thing that cannot be out of date.

WHAT THE TEST IS. Corintis judge a mesh by whether a conjugate case converges on it, not by
checkMesh. So: put a known number of watts in through the die, drive coolant through the channels,
run to steady state, and check that the same watts come out four ways over two interfaces. That
whole instrument is `cht.py` and none of it is here. This file's job is to hand it a correct
description of a three-region mesh and to print what came back.

WHAT IT IS NOT. It is not a performance prediction for the customer's part. The window is cut out
of the middle of the fin field, so both ends are OUR cut planes rather than their ports, the flow
is whatever I set it to, and the heat is spread over the die's whole footprint rather than the
power map their file does not carry. None of that affects what is being measured, which is whether
the mesh can be solved on and conserves energy while it is. It does affect every temperature that
comes out, and those are reported as what they are.

THE ORDER MATTERS AND IT IS NOT OBVIOUS. The ports have to be cut out of `domain_box` BEFORE the
case is written, because the field files name patches and a field naming a patch that is not there
is fatal before the first iteration. And the case has to be written before the decomposition,
because `decomposePar` copies the 0/ directory it finds.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: The two dictionaries any fvMesh reads. `createPatch` builds one; `topoSet` does not.
FV_SCHEMES = "fvSchemes"
FV_SOLUTION = "fvSolution"


def _load(name: str):
    """Load a sibling devtool by path. None of this is an importable package."""
    path = HERE / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_bodyfit_solve_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cht = _load("cht")
ports = _load("split_ports")

sys.path.insert(0, str(HERE.parents[1] / "src"))
from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

#: The three regions the body-fitted engine builds, and what each is made of.
#:
#: The plate is COPPER. Calling it silicon, which was the harness's only material, is 148 W/m/K
#: instead of 401 - most of the thermal resistance between the die and the coolant.
MATERIALS = {"solid": "copper", "chip": "silicon"}

#: OpenFOAM lives in the mesh image, not on the host. Running it as if it were on the host gets
#: exit 127 from every utility, which is the shell saying "command not found" and reads downstream
#: like a mesh that could not be processed.
IMAGE = ports.IMAGE


def write_region_fv_dicts(run: Path, region: str) -> list[Path]:
    """Put `system/<region>/fvSchemes` and `fvSolution` on disk, before anything builds an fvMesh.

    WHY THIS EXISTS, MEASURED. `createPatch -region fluid -overwrite` builds an fvMesh and so reads
    the region's `fvSchemes`. On the plate it died with `cannot find file
    "/case/system/fluid/fvSchemes"` and the ports were never cut. `topoSet` does not build an
    fvMesh, which is why the step before it had just succeeded.

    AND WHY IT HAD NEVER FAILED BEFORE. `cht.write_case` writes those two files, and it runs AFTER
    the ports are cut, on purpose: a field naming a patch that does not exist yet is fatal before
    the first iteration, so the patches must exist first. The reference window had the files left
    over from an earlier `write_case` on the same case, so the ports step was quietly relying on a
    previous run. A case restored from an archive carries `constant/` and nothing else, so there was
    no leftover state to rely on.

    THE TEXT COMES FROM `cht`, not from here. A second fvSchemes in this file would be a second
    source of truth for the discretisation, and `write_case` would later overwrite this copy with
    its own without saying so, so the two could drift apart unobserved.
    """
    out = []
    for name, text in ((FV_SCHEMES, cht.fv_schemes(region)),
                       (FV_SOLUTION, cht.fv_solution(region))):
        path = run / "system" / region / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        out.append(path)
    return out


def regions_on_disk(run: Path) -> dict[str, list[str]]:
    """Every region the mesh has, and its patches, read from `constant/<region>/polyMesh/boundary`.

    A region with no `boundary` file is not a region: `constant/` also holds `triSurface`, the
    thermo dictionaries and whatever else has been written beside the meshes, and a directory
    listing alone would hand back `triSurface` as a region to solve.
    """
    out = {}
    const = run / "constant"
    if not const.is_dir():
        raise ports.PortError(f"no {const}")
    for d in sorted(const.iterdir()):
        b = d / "polyMesh" / "boundary"
        if d.is_dir() and b.is_file():
            out[d.name] = list(ports.read_boundary(b.read_text(errors="replace")))
    if not out:
        raise ports.PortError(
            f"nothing under {const} has a polyMesh/boundary, so the mesh has not been split into "
            "regions yet. Run splitMeshRegions -cellZonesOnly first.")
    return out


#: `checkMesh` writes the cell count under "Checking topology" and the meshed volume on the cell
#: volumes line under "Checking geometry". Both are per region, because the engine runs it per
#: region after the split.
RE_CELLS = re.compile(r"^\s*cells:\s+(\d+)\s*$", re.M)
#: checkMesh writes `Total volume = 1.1e-08.  Cell volumes OK.`, so the number is followed by a
#: SENTENCE-ENDING FULL STOP. A character class that accepts a dot swallows it and float()
#: raises - at the end of the solve, after the answer exists and before the report is written.
RE_VOLUME = re.compile(r"Total volume\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")


def mesh_sizes(run: Path, regions: list[str]) -> dict:
    """Each region's own cell count, meshed volume and representative cell size.

    `h` is what `convergence.py` wants for a grid study: (volume / cells)^(1/3), the size the mesh
    ACTUALLY came out at rather than the size that was asked for. This session is the reason that
    distinction is written down twice: the plan priced a 7.7408 um cell and the mesh delivered
    8.3858 um, and the plan's number is not the mesh's number.

    Nothing here is guessed. A log that is missing, or that does not carry one of the two lines,
    leaves that region's entry null and says why.

    USE THE FLUID'S, NOT AN AVERAGE OVER THE BLOCK. `semi.py:_cell_size_m` settled this for the
    cfMesh route and the reason is route-independent: every quantity worth a convergence band here
    is a fluid quantity, and a size taken over the whole block averages in metal cells of a
    different size, so the refinement ratios come out as two interleaved sequences rather than one.
    That is why this is a dict per region and not a single number.

    AND h IS AN ISOTROPIC EQUIVALENT, which on this mesh is not the resolution of anything. The
    plate's fluid cells are about 8.4 um across the channel and about 100 um along the fin, because
    the refinement is in x alone; volume over cells gives 43.7 um, which is neither of those. It is
    the right quantity for a GCI study, where the method asks for a representative length, and the
    wrong one to quote as "the cell". See `MESH_REGISTER.md` Table D.
    """
    out: dict[str, dict] = {}
    for r in regions:
        log = run / f"log.checkMesh.{r}"
        entry: dict = {"cells": None, "volume_m3": None, "h_m": None, "source": f"log.checkMesh.{r}"}
        if not log.is_file():
            entry["note"] = "no checkMesh log for this region, so its size is unknown"
            out[r] = entry
            continue
        text = log.read_text(errors="replace")
        mc = RE_CELLS.search(text)
        mv = RE_VOLUME.search(text)
        if mc:
            entry["cells"] = int(mc.group(1))
        if mv:
            entry["volume_m3"] = float(mv.group(1))
        if entry["cells"] and entry["volume_m3"]:
            entry["h_m"] = (entry["volume_m3"] / entry["cells"]) ** (1.0 / 3.0)
        else:
            missing = []
            if not mc:
                missing.append("a cell count")
            if not mv:
                missing.append("a total volume")
            entry["note"] = f"{log.name} carries no {' and no '.join(missing)}"
        out[r] = entry

    # THE PRE-SPLIT LOG. Measured in the body-fitted audit: checkMesh had been run before
    # splitMeshRegions, so one log described the whole mesh and was read as if it described a
    # region. Identical numbers across regions is that, and it is not a thing three real meshes do.
    seen: dict[tuple, list[str]] = {}
    for r, e in out.items():
        if e["cells"] and e["volume_m3"]:
            seen.setdefault((e["cells"], e["volume_m3"]), []).append(r)
    for (cells, _vol), rs in seen.items():
        if len(rs) > 1:
            for r in rs:
                out[r]["note"] = (
                    f"{', '.join(rs)} all report {cells} cells and the same volume, which is one "
                    "checkMesh run on the mesh BEFORE splitMeshRegions, not three regions of that "
                    "size. Treat these sizes as unknown.")
                out[r]["h_m"] = None
    return out


def faces_on_disk(run: Path) -> dict[str, int]:
    """Patch name to face count, across every region.

    Flat, like `cht.write_case` wants, which means a patch name that appears on two regions keeps
    only one count. That is fine for what it is used for - refusing a NAMED patch with no faces
    behind it - and it is not fine for anything else, so nothing else uses it.
    """
    faces: dict[str, int] = {}
    for d in sorted((run / "constant").iterdir()):
        b = d / "polyMesh" / "boundary"
        if d.is_dir() and b.is_file():
            for name, n in ports.read_boundary(b.read_text(errors="replace")).items():
                faces[name] = max(faces.get(name, 0), n)
    return faces


def build_spec(found: dict[str, list[str]], a):
    """Describe the mesh to the harness, from what is actually on it."""
    if cht.FLUID not in found:
        raise ports.PortError(
            f"the mesh has no {cht.FLUID} region, so there is nothing to drive coolant through. "
            f"It has {sorted(found)}.")
    solid_names = [r for r in found if r != cht.FLUID]
    unknown = [r for r in solid_names if r not in MATERIALS]
    if unknown:
        raise ports.PortError(
            f"nothing here says what region(s) {unknown} are made of. MATERIALS covers "
            f"{sorted(MATERIALS)}. A material is not something to default: the conductivity is "
            "most of the resistance between the die and the coolant.")
    metals = {"copper": cht.COPPER, "silicon": cht.SILICON}
    solids = tuple(cht.Solid(r, metals[MATERIALS[r]]) for r in sorted(solid_names))
    if a.heated_region not in found:
        raise ports.PortError(
            f"the heat is meant to go into region {a.heated_region} and the mesh has "
            f"{sorted(found)}.")
    return cht.SolveSpec(
        inlet="inlet", outlet="outlet", inlet_axis=a.inlet_axis,
        heated_face=a.heated_face, heated_region=a.heated_region,
        inlet_velocity=a.velocity, heat_power=a.power, iterations=a.iterations,
        cores=a.cores, solids=solids,
        region_patches=tuple((r, tuple(found[r])) for r in sorted(found)))


def prune_stale_fields(run: Path, written: list[str]) -> list[str]:
    """Remove anything in 0/ that `write_case` did not write, and say what went.

    WHY, MEASURED. `decomposePar` died with "Cannot find patchField entry for inlet" on
    `0/fluid/cellToRegion`: `splitMeshRegions` writes that field as a diagnostic, before the ports
    exist, so its boundaryField names only `domain_box`. decomposePar decomposes everything it
    finds in 0/, so one unwanted diagnostic stopped the solve AFTER the decomposition had been
    built - four processors, cells distributed, then the throw.

    The rule is general. Cutting an inlet and an outlet out of `domain_box` changes the patch set,
    so every field written before that describes a boundary that is gone. `write_case` writes
    exactly what the solver needs; the rest is stale by construction.

    Nothing outside 0/ is touched, and in particular not constant/, which is the mesh.
    """
    keep = {w for w in written if w.startswith("0/")}
    gone = []
    zero = run / "0"
    if not zero.is_dir():
        return gone
    for p in sorted(zero.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(run).as_posix()
        if rel in keep:
            continue
        p.unlink()
        gone.append(rel)
    return gone


def foam(run: Path, command: str, log: Path, timeout: int) -> tuple[int, float]:
    """Run one FOAM command against `run`, in the image, and time it.

    The same runner `split_ports` uses, from the same place, so the two cannot drift into running
    OpenFOAM two different ways.
    """
    argv = ports.foam_command(run, command, image=IMAGE)
    t0 = time.monotonic()
    with log.open("w") as fh:
        try:
            rc = subprocess.run(argv, stdout=fh, stderr=subprocess.STDOUT,
                                timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            rc = 124
    took = time.monotonic() - t0
    if rc == 127:
        print(f"{command.split()[0]} was NOT FOUND in the image. That is not a mesh problem.",
              file=sys.stderr)
    return rc, took


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="the conjugate acceptance test on a body-fitted mesh")
    p.add_argument("run_dir")
    p.add_argument("--inlet-axis", default="",
                   help="the block face the inlet lies on. Left empty it is MEASURED off the mesh: "
                        "the flow axis is the one whose both opposite faces carry open coolant "
                        "area. Give it only to override that, and only with a reason.")
    p.add_argument("--heated-region", default="chip")
    p.add_argument("--heated-face", default="domain_box",
                   help="the patch of --heated-region the watts go in through")
    p.add_argument("--velocity", type=float, default=1.0, help="m/s at the inlet")
    p.add_argument("--power", type=float, required=True, metavar="WATTS",
                   help="heat into the heated face, in WATTS, imposed as mode power. Not W/m2: a "
                        "flux makes Q the mesh's own area times q, so two meshes of one part are "
                        "handed different heat")
    p.add_argument("--iterations", type=int, default=200)
    p.add_argument("--chunk", type=int, default=50)
    p.add_argument("--cores", type=int, default=0, help="0 means all but two")
    p.add_argument("--timeout", type=int, default=7200, help="seconds, per stage")
    p.add_argument("--write-every", type=int, default=0,
                   help="write the fields every N iterations instead of once per chunk, so a "
                        "long single-chunk run stays restartable. 0 keeps the chunk length")
    p.add_argument("--skip-ports", action="store_true",
                   help="the mesh already has inlet and outlet patches")
    p.add_argument("--dry", action="store_true",
                   help="write the case and stop: no previous run is cleared and nothing is "
                        "solved, so a finished run keeps its readings")
    a = p.parse_args(argv[1:])
    run = Path(a.run_dir)
    # PHYSICAL CORES, not os.cpu_count(). Open MPI maps a slot to a core, so on this box
    # os.cpu_count() is 32, the slots are 16, and the old default of "all but two" asked for 30 and
    # died after a 7.9 minute decomposePar. The margin that "all but two" was for now comes from
    # the hyperthread siblings, which Open MPI does not allocate and the OS still can.
    slots = cht.mpi_slots()
    if a.cores <= 0:
        a.cores = slots
    why = cht.refuse_for_mpi_slots(a.cores, slots)
    if why:
        print(f"REFUSED: {why}", file=sys.stderr)
        return 1
    print(f"ranks         {a.cores} of {slots} MPI slot(s) (physical cores)")

    found = regions_on_disk(run)
    shape = ", ".join(f"{r} ({len(ps)} patches)" for r, ps in found.items())
    print(f"regions on the mesh: {shape}")
    for r, ps in found.items():
        print(f"  {r}: {ps}")

    if not a.inlet_axis:
        # WHICH WAY DOES THE COOLANT GO. Measured, not defaulted. I defaulted it to xmin and got
        # 112 faces at xmin and nothing at xmax, because the fins run along z: a cut at one x
        # lands wholly inside a channel or wholly inside a fin, and only the z faces have the two
        # symmetric ends a channel has.
        #
        # AND IT IS MEASURED FROM WHICHEVER PATCH HOLDS THE ENDS RIGHT NOW. Cutting the ports moves
        # those faces OFF `domain_box`, so measuring `domain_box` a second time finds no axis with
        # both ends open and refuses the region as sealed. It is not sealed; it has an inlet and an
        # outlet, and they are the two ends.
        pm = run / "constant" / cht.FLUID / "polyMesh"
        try:
            if "inlet" in found.get(cht.FLUID, []):
                on = M.open_face_areas(pm, "inlet")
                if len(on) != 1:
                    print(f"\nflow axis   the inlet patch sits on {sorted(on)}, which is not one "
                          "face of the domain, so there is no single direction to drive it in.",
                          file=sys.stderr)
                    return 1
                face = next(iter(on))
                a.inlet_axis = face
                print(f"\nflow axis   from the inlet patch already on the mesh: {face}, "
                      f"{on[face] * 1e6:.4f} mm2")
            else:
                areas = M.open_face_areas(pm, ports.OUTER)
                axis, amin, amax = M.flow_axis(areas)
                print("\nopen faces  " + ", ".join(f"{k} {v * 1e6:.4f} mm2"
                                                    for k, v in sorted(areas.items())))
                a.inlet_axis = f"{axis}min"
                print(f"flow axis   {axis}, with {amin * 1e6:.4f} mm2 open at {axis}min and "
                      f"{amax * 1e6:.4f} at {axis}max; coolant enters at {a.inlet_axis}")
        except (OSError, ValueError) as exc:
            print(f"\nflow axis   could not be measured: {exc}", file=sys.stderr)
            return 1

    if not a.skip_ports and "inlet" not in found.get(cht.FLUID, []):
        print("\ncutting inlet and outlet out of the outer patch")
        # BEFORE createPatch, which builds an fvMesh and reads these. `write_case` writes them too
        # and runs later, so on a case that has been solved before they are already there and this
        # changes nothing. On a fresh one, or one restored from an archive of `constant/`, it is the
        # difference between cutting the ports and `cannot find file system/fluid/fvSchemes`.
        for p in write_region_fv_dicts(run, cht.FLUID):
            print(f"  ensured {p.relative_to(run)}")
        rc = ports.main(["split_ports", str(run), f"--inlet={'low' if a.inlet_axis.endswith('min') else 'high'}",
                         f"--axis={a.inlet_axis[0]}"])
        if rc != 0:
            print("the ports could not be made; stopping", file=sys.stderr)
            return 1
        found = regions_on_disk(run)

    spec = build_spec(found, a)
    print(f"\ncoolant       {spec.coolant.name}: rho {spec.coolant.rho}, Cp {spec.coolant.cp}, "
          f"mu {spec.coolant.mu}, k {spec.coolant.kappa} (Pr {spec.coolant.prandtl:.1f})")
    for s in spec.solid_regions:
        print(f"{s.name:<14}{s.metal.name}: k {s.metal.kappa} W/m/K, rho {s.metal.rho}")
    print(f"driving       {spec.inlet_velocity} m/s in at {spec.inlet} on {spec.inlet_axis}, "
          f"{spec.heat_power:.6g} W into {spec.heated_region}/{spec.heated_face}, "
          f"coolant in at {spec.inlet_temperature} K")
    print(f"solving       {cht.SOLVER} on {spec.cores} core(s), at most {spec.iterations} "
          f"iterations in chunks of {a.chunk}")

    fluid_patches = found[cht.FLUID]
    solid_patches = {r: ps for r, ps in found.items() if r != cht.FLUID}  # noqa: C416
    try:
        written = cht.write_case(run, spec, fluid_patches, solid_patches,
                                 faces=faces_on_disk(run))
    except cht.SolveError as exc:
        print(f"\nREFUSED: {exc}", file=sys.stderr)
        return 1
    print(f"\nwrote {len(written)} files")
    gone = prune_stale_fields(run, written)
    if gone:
        print(f"removed {len(gone)} field(s) in 0/ written before the ports were cut, whose "
              f"boundaryField does not name them: {', '.join(gone)}")
    if a.dry:
        # WRITE THE CASE AND STOP, AND THE GUARD GOES HERE: above every line that deletes
        # anything, not just above the solve. `cht.clear_previous_run` and `cht.clear_post` used
        # to run twenty lines ABOVE this return, so `--dry` deleted every time directory, every
        # `processor*/<time>` and the whole `postProcessing` tree - which is where a finished
        # solve's acceptance readings live and is the only record of what the mesh did. Measured
        # on a throwaway three-region run: `--dry` returned 0 having removed 13 files belonging
        # to the run before it, the whole postProcessing tree included. The sibling engine made
        # the identical mistake with `--measure-only`, twenty lines above a `shutil.rmtree`, and
        # it cost a 59,058,510 cell mesh (601d563aa). A mode that does not solve has to be
        # guarded against what DESTROYS, not against what is slow.
        return 0

    # CLEAR THE PREVIOUS RUN NOW: after the `--dry` return, before anything is decomposed or
    # solved. This is not housekeeping.
    #
    # `controlDict` uses `startFrom latestTime`, because the run is chunked, because none of this
    # solver's own stopping mechanisms work. So a workspace with time directories in it CONTINUES
    # them, and `decomposePar -force` decomposes that latest time rather than time 0. Measured: a
    # run that had its inlet corrected from (1 0 0) to (0 0 1) solved 1500 more iterations against
    # the old (1 0 0), drove the coolant into the fin sidewalls, reported sum(phi) as exactly zero
    # and heated the metal to 562 K. Everything about it looked like a mesh problem.
    #
    # AND IT IS STILL CORRECT HERE, which is what let it move below the case write rather than the
    # guard move above it: `cht._KEEP` holds "0", "constant", "system" and "triSurface", so the
    # case `write_case` just wrote is not among what gets cleared. Only the previous run's own
    # time directories and `processor*/<time>` go, and they still go before decomposePar.
    readings, times = cht.clear_previous_run(run)
    posts = cht.clear_post(run)
    if times or readings or posts:
        print(f"\ncleared an earlier run from this workspace: {times} time director(y/ies), "
              f"{readings} reading(s), {posts} postProcessing director(y/ies). Without this the "
              "solver would continue that run instead of reading what is about to be written.")

    stages: dict[str, float] = {}

    # BELOW the dry guard, because this one is only wrong if a decomposition follows it. A run root
    # that held 30 processor directories while 16 ranks ran is what bought this: decomposePar -force
    # rewrites 0 .. cores-1 and leaves the rest holding the previous decomposition, reconstructPar
    # counts what it finds, and every directory's mtime reads the earlier attempt's time so nothing
    # looks stale. See cht.clear_orphan_processors.
    orphans = cht.clear_orphan_processors(run, spec.cores)
    if orphans:
        print(f"removed {len(orphans)} processor director(y/ies) a {spec.cores}-way decomposition "
              f"would not have overwritten, left by a wider one: {orphans[0]} .. {orphans[-1]}. "
              "reconstructPar counts the directories it finds, so these would have been read back "
              "as part of this run.")

    # `-time 0` as well as the clearing above, because the two failures are different: clearing
    # removes a previous run, and this says which time to decompose even if something else has
    # left a directory behind. Belt and braces on the one thing that made a correct case solve the
    # wrong question.
    rc, took = foam(run, cht.decompose_command() + " -time 0",
                    run / "log.decomposePar", a.timeout)
    stages["decomposePar"] = round(took, 1)
    print(f"decomposePar  exited {rc} in {took / 60:.1f} min")
    if rc != 0:
        return 1

    # CHUNKED, because none of the solver's own stopping mechanisms work: residualControl is read
    # by nobody and runTimeControl ended a run at iteration 3 with every residual above 0.2.
    text = ""
    for start, end in cht.chunks(spec.iterations, a.chunk):
        (run / "system" / "controlDict").write_text(
            cht.control_dict(spec, start=start, end=end, write_every=a.write_every))
        log = run / f"log.solve-{end}"
        rc, took = foam(run, cht.solver_command(spec.cores), log, a.timeout)
        stages[f"solve:{end}"] = round(took, 1)
        text = log.read_text(errors="replace")
        done, converged = cht.progress(text)
        print(f"solve {start:>4}-{end:<4} exited {rc} in {took / 60:.1f} min, "
              f"{done} iterations, {'converged' if converged else 'not converged yet'}")
        if rc != 0 or converged:
            break

    # rc AND took FROM THE LAST CHUNK, which is the one that ended the run. `foam`
    # turns a stage timeout into 124; without it the verdict guesses at the cause.
    rep = cht.collect(run, spec, text, exit_code=rc, stage_seconds=took,
                      timeout_seconds=a.timeout)
    print(f"\niterations    {rep.iterations_run}")
    print(f"converged     {rep.converged}")
    for k, last, target in rep.unmet:
        print(f"  still above its target: {k} at {last:.3g}, wanted {target:.3g}")
    print(f"T             {rep.t_min} to {rep.t_max} K")
    print(f"mass          {rep.mass_in} in, {rep.mass_out} out -> "
          f"{'closes' if rep.mass_closes else 'DOES NOT CLOSE'}")
    print("heat, four readings over two interfaces")
    for label, v in (("in, through the die's face", rep.q_in),
                     ("die side of the die interface", rep.q_chip_side),
                     ("plate side of the die interface", rep.q_plate_side),
                     ("plate side of the coolant interface", rep.q_solid),
                     ("coolant side of the coolant interface", rep.q_fluid),
                     ("carried away by the coolant", rep.q_coolant)):
        print(f"  {label:<40}{'-' if v is None else format(v, '.4g')} W")
    if rep.notes:
        print("\nworth knowing")
        for n in rep.notes:
            print(f"  - {n}")
    if rep.problems:
        print("\nPROBLEMS")
        for x in rep.problems:
            print(f"  - {x}")
    else:
        print("\nthe mesh held up: it solves, it conserves mass, and the heat closes both ways")

    (run / "solve-report.json").write_text(json.dumps({
        "regions": dict(found),
        # Each region's OWN cell count and meshed volume, for a grid convergence study. Without
        # these the x axis of that study has to be reconstructed from meshes that no longer exist.
        "sizes": mesh_sizes(run, list(found)),
        "materials": {s.name: s.metal.name for s in spec.solid_regions},
        "inlet_axis": spec.inlet_axis, "velocity": spec.inlet_velocity,
        "power": spec.heat_power, "heated": f"{spec.heated_region}/{spec.heated_face}",
        "iterations_run": rep.iterations_run, "converged": rep.converged,
        "unmet": [[k, last, t] for k, last, t in rep.unmet],
        "t_min": rep.t_min, "t_max": rep.t_max,
        "mass_in": rep.mass_in, "mass_out": rep.mass_out, "mass_closes": rep.mass_closes,
        "q_in": rep.q_in, "q_chip_side": rep.q_chip_side, "q_plate_side": rep.q_plate_side,
        "q_solid": rep.q_solid, "q_fluid": rep.q_fluid, "q_coolant": rep.q_coolant,
        "inlet_area": rep.inlet_area, "outlet_area": rep.outlet_area,
        "interface_area": rep.interface_area,
        "stage_seconds": stages, "problems": rep.problems, "notes": rep.notes,
    }, indent=2, sort_keys=True))
    print(f"\nwrote {run / 'solve-report.json'}")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
