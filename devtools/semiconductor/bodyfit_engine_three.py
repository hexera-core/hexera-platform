#!/usr/bin/env python3
"""Build the THREE-REGION deliverable shape entirely from the engine's own modules.

Nothing in this file writes a dictionary. `plan.plan_for_passages` sizes it,
`plan.zones_are_separable` checks the zone rule, `native.stages` orders every stage and renders
every dict through `dicts`, and `measure`/`gates` judge the result. If any of that has drifted from
what was measured, the mesh either does not come out or does not pass.

Run: .venv/bin/python3 -I /home/rehaan/af/engine_three.py [case dir]
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")

from meshpipeline.engines.bodyfit import gates as G  # noqa: E402
from meshpipeline.engines.bodyfit import measure as M
from meshpipeline.engines.bodyfit import native as N
from meshpipeline.engines.bodyfit import plan as P

IMAGE = "us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
# REGISTERED, not the raw fit. `chip_fit.stl` is a correct model of the ECXML's SOLID stack -
# `chip_solder.3.1`'s bottom to `TIM_ASIC.1`'s top, 3.549000 mm, agreeing with the file to 0.25 nm
# at both ends - but OUR placement of it put the TIM top 19.999221 um INSIDE the plate. The
# customer's ECXML says nothing about where the chip sits relative to the plate, so that
# registration was ours and so was the overlap. `devtools/semiconductor/register_chip.py` puts the
# TIM top exactly on the plate's bottom face: one plane, which is what a conformal interface
# needs, and no 19.978 um band forcing a blockMesh row at aspect ratio 25.
CHIP = "/home/rehaan/clean_stl/chip_registered.stl"

#: Measured planes - see docs/semiconductor/CHIP_INTERFACE.md.
#: The chip's mating face AND the plate's bottom face, which are now the same plane. Measured off
#: `clean_block.stl`: 20.110178739 mm. It used to be 20.130178, the chip's top before registration.
CHIP_TOP = 0.020110178739
BAND_LO = 0.021610178
BAND_HI = 0.023110000
WIN_X = (0.01995333, 0.020758368)
WIN_Z = (0.040400, 0.041205038)
#: --wide multiplies the window in x and z, to test whether the 4-pitch result extrapolates.
def _wide(win, k):
    lo, hi = win
    return (lo, lo + (hi - lo) * k)
CHANNEL = 100.63e-6

#: The regions the deliverable is made of. A case that arrives with fewer has not had its
#: missing gates fail - it has had them silently not run, which scored ROSTER PASS.
EXPECTED_REGIONS = ("chip", "fluid", "solid")


def main(argv) -> int:
    case = Path(argv[1] if len(argv) > 1 else "/home/rehaan/af/eng3")
    k = next((float(a.split("=")[1]) for a in argv if a.startswith("--wide=")), 1.0)
    x0, x1 = _wide(WIN_X, k)
    z0, z1 = _wide(WIN_Z, k)
    # --window=x0,x1,z0,z1 IN MILLIMETRES, for an extent `--wide` cannot reach. `--wide` scales
    # the reference window from ITS OWN origin at x 19.95 mm, so no multiplier expresses the plate.
    raw = next((a.split("=")[1] for a in argv if a.startswith("--window=")), "")
    if "--plate" in argv:
        # MEASURED, NOT TYPED, and that is the whole point of this branch.
        #
        # This used to be the literal string "36.1,93.8,28.6,78.6". The fin field is 57.7019 x
        # 50.0000 mm and that window is 57.700 x 50.000, so the SIZE was measured and agrees to two
        # microns. The ORIGIN was typed, and it is 42.03 mm out along x and 11.69 mm out along z.
        # The result is 19.81% wetted, and it meshed for five hours and fifty minutes on
        # 2026-12-01 and produced a correct three-region 59,058,510 cell mesh of a fifth of the
        # part.
        #
        # The fin band matters as much as the measurement. The coolant is a manifold running y
        # 21.61 to 58.68 mm whose whole bounding box spans x -59.58 to 110.63; the fin field is the
        # bottom 1.5 mm of it and spans -5.93 to 51.77. Measured against the whole surface, this
        # would be wrong in the other direction.
        lo, hi = M.surface_bounds(FLUID, band=(BAND_LO, BAND_HI), axis=1)
        raw = "%.6f,%.6f,%.6f,%.6f" % (lo[0] * 1e3, hi[0] * 1e3, lo[2] * 1e3, hi[2] * 1e3)
        print(f"--plate    the fin field, measured off {FLUID} in the band "
              f"{BAND_LO * 1e3:.4f} to {BAND_HI * 1e3:.4f} mm: {raw} mm")
    if raw:
        v = [float(t) * 1e-3 for t in raw.split(",")]
        if len(v) != 4 or v[1] <= v[0] or v[3] <= v[2]:
            print("--window takes x0,x1,z0,z1 in mm, with x1 > x0 and z1 > z0")
            return 2
        (x0, x1), (z0, z1) = (v[0], v[1]), (v[2], v[3])
    band_cell = (BAND_HI - BAND_LO) / P.DEPTH_CELLS
    y0 = CHIP_TOP - 4 * band_cell

    domain = P.Box("window", (x0, y0, z0), (x1, BAND_HI, z1))
    fine = (domain if "--nofine" in sys.argv
            else P.Box("band", (x0, BAND_LO, z0), (x1, BAND_HI, z1)))
    # THE CHIP NEEDS ITS OWN LADDER. Its slab here is 4 depth cells thick, which is ONE cell of
    # the 428.53 um background - and that is exactly how the three-region case came out with a
    # one-cell chip region: six faces, no internal faces, every stage exit 0. Two y halvings give
    # it four cells through its thickness, which is what a conduction problem through a die needs.
    chip_box = P.Box("chip", (x0, y0, z0), (x1, CHIP_TOP, z1))
    chip_halvings = (0, int(next((a.split("=")[1] for a in argv if a.startswith("--chipy=")), 2)), 0)
    # THE PLANES GO ON THE PLAN, not on the stages call. A block stack is a different mesh from
    # a uniform background - 28.1% more cells on the real plate, 109.2 GB against 85.3 - so a plan
    # that does not carry its planes prices a mesh nobody builds, and `refuse_for_memory` below
    # reads that price. `dicts.block_mesh` now refuses the disagreement outright.
    planes = () if "--oneblock" in sys.argv else (CHIP_TOP, BAND_LO)
    plan = P.plan_for_passages(domain, fine, CHANNEL, BAND_HI - BAND_LO,
                               across_axis=0, depth_axis=1, metal_cell_m=CHANNEL,
                               depth_planes=planes,
                               extra=() if "--nochipfine" in sys.argv
                               else (P.Refined(chip_box, chip_halvings),))
    print("\n".join(plan.describe()))
    print("grid fit   " + ", ".join("%s asked %.4f um gets %.4f um (%+.2f%%)"
                                    % (n, t * 1e6, g * 1e6, e * 100)
                                    for n, t, g, e in plan.grid_fit()))
    print("quantised  " + ", ".join("%d cells = %.4f um (%+.3f%%)" % (k, w * 1e6, b * 100)
                                    for k, w, b in plan.width_quantisation(CHANNEL)))
    why = P.refuse_for_grid_fit(plan)
    print("grid       " + (why[:140] if why else "the domain divides onto this background"))

    # THE ZONE RULE, checked before anything runs.
    boxes = {
        "coolant": P.Box("coolant", (x0, BAND_LO, z0), (x1, BAND_HI, z1)),
        "chip": chip_box,
    }
    why = P.zones_are_separable(boxes)
    print(f"zone rule  {why or 'the two zoned surfaces are separable'}")
    if why:
        return 1

    # DOES THE WINDOW CONTAIN THE PART? Nothing above asks. The resolution, grid, zone, depth and
    # memory checks are all about the mesh, and all five passed on a window with the fin field's
    # exact SIZE at an origin 42.03 mm along x and 11.69 mm along z from where the fin field
    # starts. That window was 19.81% wetted, it meshed for five hours and fifty minutes, and it
    # produced a correct three-region 59,058,510 cell mesh of 20.81% of the part.
    #
    # The coolant is measured IN THE FIN BAND, not whole: it is a manifold running y 21.61 to
    # 58.68 mm and the fin field is the bottom 1.5 mm, so its whole bounding box spans x -59.58 to
    # 110.63 mm where the fin field spans -5.93 to 51.77.
    held = {}
    try:
        held["coolant"] = M.surface_bounds(FLUID, band=(BAND_LO, BAND_HI), axis=1)
        held["chip"] = M.surface_bounds(CHIP)
    except (OSError, ValueError) as exc:
        print(f"coverage   could not read a surface: {exc}")
        return 1
    cov = P.window_inside(domain, held)
    print("coverage   " + ", ".join(f"{k}: {v * 100:.2f}% of the window inside it" for k, v in sorted(cov.items())))
    for k, (lo, hi) in sorted(held.items()):
        print(f"           {k:<8} x {lo[0] * 1e3:9.4f} to {hi[0] * 1e3:9.4f}, "
              f"z {lo[2] * 1e3:9.4f} to {hi[2] * 1e3:9.4f} mm")
    why = P.refuse_for_surface_coverage(domain, held)
    if why:
        print(f"REFUSED    {why}")
        return 1
    # MemAvailable, NOT `SC_AVPHYS_PAGES`. AVPHYS is the kernel's `free` column, which excludes
    # reclaimable page cache: on this box it read 0.5 GB while `free` reported 11 GB available,
    # and the memory refusal then killed a 317,000-cell probe that fits twenty times over. The
    # number a plan has to fit in is what the kernel will HAND BACK, which is MemAvailable.
    def _available() -> float:
        try:
            for line in open("/proc/meminfo"):
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) * 1024.0
        except OSError:
            pass
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")

    for name, fn in (("resolution", lambda: P.refuse_for_resolution(plan, CHANNEL)),
                     ("depth planes", lambda: P.refuse_for_depth_planes(plan)),
                     ("memory", lambda: P.refuse_for_memory(plan, _available()))):
        w = fn()
        print(f"{name:<10} {w or 'fits'}"[:150])
        if w:
            return 1

    inside = ((x0 + x1) / 2, 0.5 * (CHIP_TOP + BAND_LO), (z0 + z1) / 2)
    # --layers=N reaches the layer pass, which until now nothing in this devtool could do: the
    # six mandatory addLayersControls keys went in without the path ever being run end to end.
    # `native.layers_were_added` is the only honest verdict here, because a pass that adds ZERO
    # layers on this geometry prints `Finished meshing without any errors` and exits 0.
    layers = int(next((a.split("=")[1] for a in argv if a.startswith("--layers=")), 0))
    # --layerfinal=F sets finalLayerThickness, the outermost layer as a fraction of the local
    # cell. 0.5 delivered 0.139 layers of 4; a thinner stack is the one lever untried.
    lf = float(next((a.split("=")[1] for a in argv if a.startswith("--layerfinal=")), 0.5))
    # --layermin=F sets minThickness, the minimum OVERALL stack thickness. Not the constraint
    # that binds here: at 0.1 of a cell the floor is 774 nm and even a 0.25 stack is 4.66 um.
    # The gate is maxNonOrtho, and a THINNER layer is more non-orthogonal, not less.
    lm = float(next((a.split("=")[1] for a in argv if a.startswith("--layermin=")), 0.1))
    st = N.stages(plan, zoned=(("coolant.stl", "fluid"), ("chip.stl", "chip")),
                  solid_zone="solid", inside_solid=inside, layers=layers,
                  layer_final_fraction=lf, layer_min_fraction=lm,
                  castellate="--castellate" in sys.argv)
    print(f"stages     {len(st)}: " + " -> ".join(s.name for s in st))

    # --measure-only WRITES NOTHING AND RUNS NOTHING. Everything below this branch reads the case
    # off disk - the checkMesh logs, the boundary files, the polyMesh - so the gates and the
    # measurement work unchanged over a mesh that already exists. It exists because the plate mesh
    # was finished and good and the measurement after it had to be killed for taking longer than
    # the mesh did; the alternatives were a 7 h re-mesh, or a second copy of the call sequence that
    # decides which band, which patch, which axis and which cell, and a second copy of THAT is a
    # second source of truth for what the delivered resolution IS.
    #
    # THE GUARD STARTS HERE AND NOT TWENTY LINES LOWER, which is the whole lesson. The first
    # version of it wrapped only the docker stage run, because that is the part that MESHES. The
    # `shutil.rmtree(case)` below rebuilds the case from scratch on every run, so --measure-only
    # deleted the 59,058,510 cell mesh it had been asked to measure, and every log.* beside it. A
    # guard on a read-only mode has to cover everything that WRITES, not everything that is slow.
    if "--measure-only" in argv:
        print("--measure-only  nothing is written and nothing is run; "
              "the case on disk is measured as it stands")
    else:
        if case.exists():
            shutil.rmtree(case)
        (case / "constant" / "triSurface").mkdir(parents=True)
        (case / "system").mkdir(exist_ok=True)
        shutil.copy(FLUID, case / "constant" / "triSurface" / "coolant.stl")
        shutil.copy(CHIP, case / "constant" / "triSurface" / "chip.stl")
        from meshpipeline.engines.bodyfit import dicts
        for name, text in dicts.case_skeleton().items():
            (case / "system" / name).write_text(text)
        for s in st:
            if s.dict_name:
                # a region's dicts live in `system/<region>/`, so a name may carry a directory
                out_path = case / "system" / s.dict_name
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(s.dict_text)
        print("case written from the engine's own modules, no hand-written dicts")

        uid = os.getuid()
        script = "; ".join(f"{' '.join(s.argv)} > {s.log_name()} 2>&1" for s in st) + "; true"
        subprocess.run(f"docker run --rm -u {uid}:{uid} -v {case.resolve()}:/case -w /case "
                       f"--entrypoint bash {IMAGE} -lc \"source {N.BASHRC}; {script}\"",
                       shell=True, check=False)

    # EVERY FINDING BELOW IS JUDGED, which it was not. These were printed in full and then
    # scored ROSTER PASS with exit 0, because only the three measurement arms reached the roster:
    # `Failed 5 mesh checks.` on two regions, a snap with 7,431 illegal faces, a blockMesh FATAL, a
    # layers pass that added nothing, a split with no region count, and one region instead of three.
    stage_vs: list = []

    bm = (case / "log.blockMesh")
    if bm.exists():
        t = bm.read_text(errors="replace")
        print("blockMesh  " + ("FATAL: " + t.split("FATAL")[1].splitlines()[1].strip()
                               if "FATAL" in t else "ok"))
        stage_vs.append(G.gate_block_mesh(t))
    log = case / "log.snappyHexMesh"
    if log.exists():
        t = log.read_text(errors="replace")
        v = N.snappy_verdict(t)
        print(f"snap       finished={v['finished']} illegal={v['illegal']} "
              f"cells={v['snapped_cells']} {v['why']}"[:160])
        stage_vs.append(G.gate_snap(v))
        print(f"           nested-surface flood line x{t.count('already marked as being in zone')}")
        if layers:
            assert not N.layers_were_added(t)[0], (
                "the snap pass must not add layers; they go in a post-split pass of their own")
    zf = case / "constant" / "polyMesh" / "cellZones"
    if zf.exists():
        z = N.cell_zones(zf.read_text(errors="replace"))
        print("zones      " + ", ".join(f"{k} {n:,}" for k, n in z.items())
              + f"   (sum {sum(z.values()):,})")
    # THE LAYERS ARE READ FROM THEIR OWN LOG, which is the whole point of them being their own
    # stage. Reading the snap log for them said "no layer pass ran" about a stage that had run
    # and died.
    if layers:
        inner = lf / 1.5 ** (layers - 1)
        print(f"layer dict {layers} layers, finalLayerThickness {lf:g}, minThickness {lm:g}, "
              f"expansion 1.5: stack about "
              f"{lf * (1 - 1.5 ** -layers) / (1 - 1.5 ** -1):.3f} cells per side, innermost "
              f"{inner:.4f} cells = {inner / lm:.2f}x the minimum"
              + ("" if inner > lm else "  <-- BELOW the minimum, every face will be rejected"))
    for lg in sorted(case.glob("log.addLayers.*")):
        zone = lg.name.rsplit(".", 1)[1]
        ok, why = N.layers_only_verdict(lg.read_text(errors="replace"))
        print(f"layers     {zone}: " + ("ADDED, " + why if ok else "NONE. " + why))
        stage_vs.append(G.gate_layers(zone, ok, why, requested=bool(layers)))
    sl = case / "log.split"
    if sl.exists():
        sv = N.split_verdict(sl.read_text(errors="replace"))
        print(f"split      {sv}")
        stage_vs.append(G.gate_split(sv, len(EXPECTED_REGIONS)))
    regions = sorted(p.name for p in (case / "constant").iterdir()
                     if p.is_dir() and p.name not in ("triSurface", "polyMesh",
                                                      "extendedFeatureEdgeMesh"))
    print(f"regions    {len(regions)}: " + ", ".join(regions))
    stage_vs.append(G.gate_regions(regions, EXPECTED_REGIONS))
    # ONE checkMesh PER DELIVERED REGION. `-allRegions` reads constant/regionProperties, which
    # this chain never wrote, so it warned once and checked the PRE-SPLIT root mesh - every
    # `Mesh OK` the chain ever reported was the wrong mesh.
    for region in regions:
        cm = case / f"log.checkMesh.{region}"
        if not cm.exists():
            print(f"check      {region}: no log")
            stage_vs.append(G.gate_check_mesh(region, None))
            continue
        t = cm.read_text(errors="replace")
        stage_vs.append(G.gate_check_mesh(region, t))
        if "No regionProperties" in t:
            print(f"check      {region}: WRONG MESH - fell back to the default region")
        keep = [ln.strip() for ln in t.splitlines()
                if any(w in ln for w in ("cells:", "Number of regions", "Max aspect",
                                         "non-orthogonality", "Max skewness", "Mesh OK",
                                         "Failed", "severely non-orthogonal"))]
        print(f"check      {region}: " + " | ".join(keep[:7]))
        for ln in keep[7:]:
            print(f"             {ln}")

    print()
    if (case / "constant" / "fluid" / "polyMesh").exists():
        import numpy as np
        p = M.patch_geometry(case / "constant" / "fluid" / "polyMesh", "fluid_to_solid")
        tri = M._read_stl(FLUID) if hasattr(M, "_read_stl") else None
        if tri is None:
            with open(FLUID, "rb") as f:
                f.read(80)
                n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
                raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
            tri = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
        tlo, thi = tri.min(axis=1), tri.max(axis=1)
        keep = np.ones(len(tri), dtype=bool)
        c = p.centre
        for i in range(3):
            keep &= (thi[:, i] >= c[:, i].min() - 3e-3) & (tlo[:, i] <= c[:, i].max() + 3e-3)
        # ONE CORE WAS 4.5 HOURS ON THIS PATCH, which is why this measurement had never
        # been run at plate scale: 5,387,302 faces at the measured 333 points/s, each
        # needing the exact distance to the nearest of about 1,748 candidate triangles.
        # Every point is independent of every other, so the box's cores answer the same
        # question in about a sixteenth of the time, and the answer is bit-identical
        # because the chunks and their order are unchanged.
        nw = M.default_workers()
        print(f"wall       measuring {len(p.centre):,} faces against the CAD on {nw} "
              f"physical core(s)")
        err = M.wall_position_error(p, tri[keep], band=(BAND_LO, BAND_HI), workers=nw)
        across = M.cells_across(p, 0, CHANNEL, band=(BAND_LO, BAND_HI))
        # THE CELL COMES OFF THE MESH, not off the plan. `min(plan.target_m)` is the cell that was
        # ASKED for, and feeding it here made the across arm a channel-width check wearing a
        # cell-count name: it printed 13.0000 on this very case, whose own internal face planes
        # say 8.3858 um and therefore 12. The root mesh, because a region mesh's internal faces
        # stop at every wall and its plane count mixes the channels with the fins.
        pitch = M.cell_pitch(case / "constant" / "polyMesh", 0, passage_m=CHANNEL,
                             band=(BAND_LO, BAND_HI))
        # TWO INSTRUMENTS FOR ONE NUMBER, because at plate scale the first one has no answer
        # available: the root mesh costs about 99 GB to read and a region mesh's planes stop at
        # every wall, where span/(planes+1) answered 14.843635 um against a truth of 7.738989 -
        # 6.78 cells across a channel whose true count is 13. The second reads the patch `p` that
        # is already loaded above for the wall position, and for an axis-aligned cell the three
        # face areas give the three edges exactly.
        areas = M.cell_from_patch_areas(p)
        if pitch["pitch_m"] is not None:
            cell = pitch["pitch_m"]
            print("cell       %.4f um MEASURED: %d internal face planes over %.4f um is %d cells "
                  "(asked for %.4f um, flat over %d of %d tolerances)"
                  % (cell * 1e6, pitch["planes"], pitch["span_m"] * 1e6, pitch["cells"],
                     min(plan.target_m) * 1e6, pitch["plateau"], len(pitch["scan"])))
            if areas["cell_m"] is not None:
                # TWO INDEPENDENT READINGS AGREEING is the strongest thing we can say about this
                # number, and a disagreement is something to know before quoting either of them.
                ax = areas["cell_m"][0]
                off = (ax - cell) / cell * 100.0 if cell else float("inf")
                print(f"           cross-check: the interface patch's own face areas give "
                      f"{ax * 1e6:.4f} um, {off:+.3f}% from the plane count")
            else:
                print(f"           cross-check unavailable: {areas['why'][:150]}")
        elif areas["cell_m"] is not None:
            cell = areas["cell_m"][0]
            shares = ", ".join(f"axis {a['axis']} {a['faces']:,} faces at {a['share'] * 100:.2f}%"
                               for a in areas["axes"])
            print(f"cell       {cell * 1e6:.4f} um MEASURED from the interface patch's own face "
                  f"areas: dx = sqrt(A_y*A_z/A_x) over {areas['faces']:,} faces ({shares}), "
                  f"{areas['axis_aligned_share'] * 100:.2f}% of them axis-aligned")
            print(f"           the plane count could not answer: {pitch['why'][:140]}")
        else:
            # AND THE PLAN'S NUMBER IS NOT A FALLBACK, which is what this branch used to do. It
            # assigned the plan's own smallest target - 7.7408 um, the cell that was ASKED for -
            # and handed it to `gate_across`, which printed `PASS  cells across: 13.0000 cells
            # across a median 100.6300 um passage at a measured 7.7408 um cell` and exited 0.
            # "12 to 15 cells across the channel" is the customer's hard acceptance requirement,
            # so that line reported our own request back to us as the evidence that we had met it.
            # `gates.gate_across` says in words that the cell MUST be the pitch measured off the
            # mesh's own points, and `gates._unreadable` exists to refuse exactly this input, so
            # the None goes through and the gate refuses itself rather than being skipped.
            cell = None
            print("cell       could not be measured by either instrument")
            print(f"           planes: {pitch['why'][:130]}")
            print(f"           areas:  {areas['why'][:130]}")
            print("           the across gate is REFUSED and not judged: the only other cell to "
                  "divide a measured width by is the one the plan asked for, and that is a "
                  "request and not a measurement")
        vs = [G.gate_position(err), G.gate_across(across, cell)]
        for a, b in (("fluid", "solid"), ("chip", "solid")):
            if (case / "constant" / a).exists() and (case / "constant" / b).exists():
                vs.append(G.gate_conformal(M.conformality(case, a, b)))
            else:
                # A MISSING REGION USED TO REMOVE ITS OWN GATE. Measured: a case with
                # `regions 1: fluid` ran ZERO conformal gates and the two arms that did run
                # carried it to ROSTER PASS and exit 0, with the chip never mentioned again. A
                # roster that is SHORTER because a region is missing reads exactly like a roster
                # that is clean.
                absent = [r for r in (a, b) if not (case / "constant" / r).exists()]
                vs.append(G.Verdict(
                    f"conformal {a}/{b}", False,
                    f"region(s) {absent} are not on this mesh, so this interface cannot be "
                    f"measured and was not judged. An unjudged interface is not a conformal one"))
        vs += stage_vs
        ok, lines = G.judge(*vs)
        for line in lines:
            print(line[:200])
        print()
        print(f"ROSTER     {'PASS' if ok else 'FAIL'}")
        # THE EXIT CODE IS THE VERDICT. `return 0` used to sit at the function's own indent,
        # outside this block and not conditioned on `ok`, so a ROSTER FAIL exited 0 - and a case
        # with no fluid region at all exited 0 having printed no ROSTER line whatsoever.
        # Nothing in this repo drives this devtool by its status today, which is exactly why a
        # silent 0 had not bitten yet: grep finds six documentation lines and two test files and
        # no shell script, no Makefile target and no `&&` chain. A verdict that lives only in
        # stdout is one nothing can be driven by, which is the thing being fixed.
        return 0 if ok else 1
    print("ROSTER     FAIL: there is no fluid region at "
          f"{case / 'constant' / 'fluid' / 'polyMesh'}, so not one gate was run and nothing about "
          f"this mesh has been judged. An unjudged mesh is not a cleared one")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
