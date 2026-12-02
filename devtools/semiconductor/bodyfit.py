#!/usr/bin/env python3
"""Judge a body-fitted mesh at the command line, using the ENGINE's own modules.

This is a printer. Every number it reports comes from `meshpipeline.engines.bodyfit.measure` and
every verdict from `meshpipeline.engines.bodyfit.gates`, so there is exactly one implementation of
each. A devtools copy of a measurement is a second source of truth, and a second source of truth
that disagrees with the engine is how a customer gets told a number the mesh does not have.

  usage: bodyfit.py <polyMesh dir> <wall patch> [--cad=file.stl] [--band=lo,hi]
                    [--across=UM] [--cell=UM] [--conformal=<case>,<a>,<b>]

  e.g.  bodyfit.py /home/rehaan/bf/eng2/constant/fluid/polyMesh fluid_to_solid
        bodyfit.py ... --conformal=/home/rehaan/bf/eng2,fluid,solid

Defaults are this part's measured values: the fin band from the STEP sections, the channel from the
chord scan, and the across-channel cell from 13 cells across it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import gates as G
from meshpipeline.engines.bodyfit import measure as M

CAD_DEFAULT = "/home/rehaan/corintis_fitted/fluid.stl"
#: Measured: prismatic_check.py --bands --bisect put the break at (21.610115, 21.610178) mm.
BAND_DEFAULT = (0.0216102, 0.0231100)
#: Measured: chan_quant.py on the delivered coolant.
CHANNEL_DEFAULT_M = 100.63e-6
#: THE CELL IS READ OFF THE MESH, and `--cell` only overrides it. This used to default to
#: `CHANNEL_DEFAULT_M / 13` - the cell the PLAN had asked for - which made the across arm a
#: channel-width check wearing a cell-count name: it printed "13.001 across" on a mesh whose own
#: point pitch is 8.3858 um, where the real figure is 12.00, and no arrangement of the mesh could
#: have made it print anything else. See `measure.cell_pitch`.
CELL_ASKED_FOR_M = CHANNEL_DEFAULT_M / 13

#: How far outside the patch to look for CAD, for the DISTANCE only. The tessellation is coarse, so
#: the triangle nearest a floor face can be millimetres away in the depth direction, and clipping
#: to the band makes a perfect face read tens of microns off.
NEIGHBOURHOOD_M = 3.0e-3
#: And a tight clip for the ANGLE share, where the band in this window is the comparable population.
WINDOW_PAD_M = 3.0e-4


def read_stl(path: str):
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


def offaxis_share(unit, area, *, depth_axis: int = 1) -> tuple[float, np.ndarray]:
    """Share of VERTICAL wall area that is off-axis, and the angles, folded into 0..45 degrees.

    IN-PLANE, which is why this is not a call to `measure.offaxis_share`: that one asks how far a
    normal is from ANY axis, and on a vertical wall the answer is dominated by the in-plane
    heading. The fold uses the lattice's four-fold symmetry, so 0 is axis-parallel and 45 is the
    worst case for an axis-locked background. The THRESHOLD is `measure.AXIS_TOL_DEG`, the same
    one the gate needs, because both sides of a ratio have to come off one instrument.

    It used to be half a degree, at which the snap's own tilt on a nominally axis-parallel wall
    counts as angled wall. Re-measured across 0.5 to 15 degrees the ratio the gate judges moves
    117% to 104%, so the tolerance is second order - but the WINDOW is not: the published proof
    (mesh 97.71% against a CAD 12.51%) compared a window measurement to a whole-band one and the
    gate read it as keeping 781% of the angled wall. The vertical filter here and the window clip
    below are what keep the two comparable.
    """
    vert = np.abs(unit[:, depth_axis]) < 0.02
    u, a = unit[vert], area[vert]
    if not a.sum():
        return 0.0, np.array([])
    others = [i for i in range(3) if i != depth_axis]
    head = np.degrees(np.arctan2(np.abs(u[:, others[1]]), np.abs(u[:, others[0]])))
    fold = np.minimum(head, 90.0 - head)
    m = fold >= M.AXIS_TOL_DEG
    return 100.0 * a[m].sum() / a.sum(), fold[m]


def main(argv) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "")
             for a in argv[1:] if a.startswith("--")}
    if len(args) < 2:
        print(__doc__)
        return 2
    pm, patch = Path(args[0]), args[1]
    cad = flags.get("--cad", CAD_DEFAULT)
    band = (tuple(float(v) for v in flags["--band"].split(","))
            if flags.get("--band") else BAND_DEFAULT)
    channel = float(flags["--across"]) * 1e-6 if flags.get("--across") else CHANNEL_DEFAULT_M

    import meshpipeline
    print(f"meshpipeline  {meshpipeline.__file__}")
    p = M.patch_geometry(pm, patch)
    print(f"mesh          {pm}")
    print(f"patch         {patch}: {len(p):,} faces, {p.area.sum():.6e} m2")

    # THE MESH'S OWN CELL, before anything is judged against it. Read off the ROOT mesh when
    # there is one: a region mesh's internal faces stop at every wall, so its plane count mixes
    # the channels with the fins.
    root = (pm.parent.parent / "polyMesh") if pm.parent.parent.name == "constant" else pm
    if flags.get("--cell"):
        cell = float(flags["--cell"]) * 1e-6
        print(f"cell          {cell * 1e6:.4f} um, from --cell (an OVERRIDE, not a measurement)")
    else:
        src = root if (root / "faces").exists() else pm
        pitch = M.cell_pitch(src, 0, passage_m=channel, band=band)
        if pitch["pitch_m"] is None:
            print(f"cell          could not be measured: {pitch['why']}")
            return 1
        cell = pitch["pitch_m"]
        print(f"cell          {cell * 1e6:.4f} um MEASURED: {pitch['planes']:,} internal face "
              f"planes over {pitch['span_m'] * 1e6:.4f} um is {pitch['cells']:,} cells, from "
              f"{pitch['faces']:,} faces in {src}")
        print(f"              asked for {CELL_ASKED_FOR_M * 1e6:.4f} um; the plane count is flat "
              f"over {pitch['plateau']} of {len(pitch['scan'])} tolerances {pitch['scan']}")

    inband = (p.centre[:, 1] >= band[0]) & (p.centre[:, 1] <= band[1])
    print(f"band          y {band[0]:.6f}..{band[1]:.6f}: {int(inband.sum()):,} faces, "
          f"{p.area[inband].sum():.6e} m2")
    if not inband.sum():
        print("nothing in the band; check --band")
        return 1

    tri = read_stl(cad)
    tlo, thi = tri.min(axis=1), tri.max(axis=1)
    c = p.centre[inband]
    nbr = np.ones(len(tri), dtype=bool)
    win = np.ones(len(tri), dtype=bool)
    for i in range(3):
        nbr &= (thi[:, i] >= c[:, i].min() - NEIGHBOURHOOD_M) & \
               (tlo[:, i] <= c[:, i].max() + NEIGHBOURHOOD_M)
    for i in (0, 2):
        win &= (thi[:, i] >= c[:, i].min() - WINDOW_PAD_M) & \
               (tlo[:, i] <= c[:, i].max() + WINDOW_PAD_M)
    win &= (thi[:, 1] >= band[0]) & (tlo[:, 1] <= band[1])
    print(f"cad           {int(win.sum()):,} triangles in band+window (angle), "
          f"{int(nbr.sum()):,} in the {NEIGHBOURHOOD_M * 1e3:.1f} mm neighbourhood (distance)")
    print()

    verdicts = []

    err = M.wall_position_error(p, tri[nbr], band=band)
    print("POSITION   faces %(faces)d  area-weighted %(awm).4f um  median %(med).4f  "
          "p95 %(p95).4f  p99 %(p99).4f  max %(max).4f"
          % {"faces": err["faces"], "awm": err["area_weighted_mean_m"] * 1e6,
             "med": err["median_m"] * 1e6, "p95": err["p95_m"] * 1e6,
             "p99": err["p99_m"] * 1e6, "max": err["max_m"] * 1e6})
    # The per-axis arm needs this axis's own cell; see `gates.gate_position`.
    verdicts.append(G.gate_position(err, M.cell_from_patch_areas(p).get("cell_m")))

    across = M.cells_across(p, 0, channel, band=band)
    if across["median_m"] is not None:
        print("ACROSS     %d walls  median %.4f um  CV %.4f%%  %d population(s)  -> %.3f across"
              % (across["walls"], across["median_m"] * 1e6, across["cv"] * 100,
                 len(across["modes"]), across["median_m"] / cell))
        for m, share in across["modes"]:
            print("             mode %.4f um, %.1f%% of the passages" % (m * 1e6, share * 100))
    else:
        print("ACROSS     " + across["why"])
    verdicts.append(G.gate_across(across, cell))

    mesh_pct, mesh_ang = offaxis_share(p.normal[inband], p.area[inband])
    # One instrument, one tolerance, and the verdict records it.
    wt = tri[win]
    if len(wt):
        cn = np.cross(wt[:, 1] - wt[:, 0], wt[:, 2] - wt[:, 0])
        ca = 0.5 * np.linalg.norm(cn, axis=1)
        keep = ca > 0
        cu = cn[keep] / np.linalg.norm(cn[keep], axis=1)[:, None]
        cad_pct, cad_ang = offaxis_share(cu, ca[keep])
    else:
        cad_pct, cad_ang = 0.0, np.array([])
    print("ANGLE      mesh %.4f%% off-axis, CAD here %.4f%%, both at %.1f deg"
          % (mesh_pct, cad_pct, M.AXIS_TOL_DEG))
    if len(cad_ang):
        print("             CAD angles  %.3f..%.3f deg, median %.3f"
              % (cad_ang.min(), cad_ang.max(), np.median(cad_ang)))
    if len(mesh_ang):
        print("             mesh angles %.3f..%.3f deg, median %.3f"
              % (mesh_ang.min(), mesh_ang.max(), np.median(mesh_ang)))
    verdicts.append(G.gate_angle(mesh_pct, cad_pct))

    if flags.get("--conformal"):
        case, ra, rb = flags["--conformal"].split(",")
        conf = M.conformality(Path(case), ra, rb)
        print("CONFORMAL  %s faces, areas %.3e relative, worst face-centre distance %.3e m "
              "against a %.3e m tolerance"
              % (conf["faces"], conf["area_rel_diff"], conf["worst_centre_distance_m"],
                 conf["tol_m"]))
        verdicts.append(G.gate_conformal(conf))

    ok, lines = G.judge(*verdicts)
    print()
    for line in lines:
        print(line)
    print()
    print("ROSTER  %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
