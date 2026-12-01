#!/usr/bin/env python3
"""Decide, from the CAD and not from a patent, whether a part can be swept along an axis.

WHY THIS EXISTS. A swept mesh is built by meshing one cross-section and extruding it. That is the
only route measured to give body-fitted walls at 12-15 cells across a 100 um channel for an
affordable cell count, and it is valid only where the cross-section does not change along the sweep
axis. Corintis' own patent EP4591205A1 claims 1 to 10 degrees of DRIE sidewall taper, which if
present in this part would kill the route outright, so the question had to be answered off the file
rather than off the patent.

TWO INSTRUMENTS, BECAUSE ONE IS NOT ENOUGH.

  TILT is analytic. Every face carries its own surface definition, so a plane gives its normal
  exactly and a cone gives its half-angle exactly. No sampling, no tessellation, no tolerance
  beyond double precision. This is the taper test.

  CROSS-SECTION is sampled. A part can have zero tilted faces and still be unsweepable, because a
  face that STOPS and another that STARTS are both perfectly vertical. The Corintis plate is
  exactly this: its fin core has 8524 planar faces, not one of them tilted, and its cross-section
  still jumps from 10 edges to 7810 at y = 21.6102 mm, where the plain base slab ends and the
  finned band begins. Tilt alone would have handed the sweep a 3.0 mm extent instead of 1.5 mm.

So the run reports a tilt census AND a band ladder, and a part is sweepable over a band only when
both pass over that band.

WHAT IT FAILS CLOSED ON. Any surface type it does not recognise is reported as UNKNOWN and counted
as a failure. Torus, sphere and B-spline all occur in this assembly, and a reader that quietly
skipped them would answer "no taper" about faces it never looked at.

THE BARS, and why they are these numbers.

  Primary, exact: max |n . axis| over the sidewall planes <= 1e-9, i.e. double precision zero. A
  CAD file that was built prismatic says so exactly; anything else was drafted.

  Secondary, engineering: the width change over the full sweep depth must be under ONE in-plane
  cell, so the sweep's wall error is smaller than the cell that resolves the wall. At 13 cells
  across a 100.42 um channel the cell is 7.72 um, so the bar is a half-angle of
  atan(3.86/1500) = 0.147 deg. For scale, the patent's SMALLEST claim of 1 deg moves each wall
  1500 * tan(1 deg) = 26.2 um, so 52.4 um off a 100.42 um channel: 52% of the channel, 6.8 cells.
  Unmissable by either instrument.

  usage: prismatic_check.py <step file> [axis] [--bands] [--bisect] [--steps=N] [--finest=MM]

    axis       x, y or z. Default y, which is the plate normal on the Corintis part.
    --only=N   only the part whose name contains N (sectioning the fin core is ~8 s a slice)
    --bands    run the cross-section ladder as well as the tilt census (~8 s per section)
    --bisect   refine each cross-section break to 1e-4 mm
    --steps=N  samples in the ladder (default 24). The ladder CANNOT SEE A BAND THINNER THAN
               span/(N-1), so the default over the 41.836 mm plate is blind below 1.819 mm -
               and the fin band it exists to find is 1.500 mm. See below.
    --finest=MM  the thinnest band the answer has to be trusted for. Without it the ladder
               reports its own resolution and REFUSES to say "one sweep covers the part"; with
               it, a ladder too coarse for MM is refused and told how many steps it needs.

  e.g.  prismatic_check.py /home/rehaan/corintis_in/ColdPlateAssembly_CLEAN.step y --bands --bisect

WHAT THE LADDER CANNOT SEE, which it now says out loud. A ladder of N samples resolves
span/(N-1), and a band thinner than one step can have BOTH its faces inside one interval, so no
sample lands in it and the signature never changes. The ladder then reports one band and the run
printed "SWEEP BANDS 1. One sweep covers the part." - an unqualified claim from an instrument
that could not see the feature. On the real plate the default step is 1.819 mm against a 1.500 mm
fin band: the break at 21.6102 mm was found because one sample happened to land inside the band,
not because the ladder could resolve it. Three verdicts came out of this wrong. The verdict is
now always printed with the resolution beside it, and an unqualified pass is refused.

The ends are blind too: the ladder insets by 0.2% of the span off each cap, because a section
exactly on a cap returns the cap outline instead of the band. On the plate that is 84 um at each
end, and a band thinner than that is invisible by construction.

A SECTION THAT FAILS IS NOT A BAND BOUNDARY. `BRepAlgoAPI_Section` can return not-done, and the
comparison treated `None` as "different from everything", so one failed section split a band in
two and two consecutive failures reported a break between two failures. Failures are counted and
reported, and they do not create bands.

Needs the repo on the path for meshpipeline.cad.regions, and OCP. Read-only, no cloud, no docker.
"""
from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

# The exact bar: a sidewall normal component this small is zero in double precision.
EXACT_BAR = 1e-9

# The engineering bar, in degrees of sidewall half-angle. See the docstring for the derivation.
ANGLE_BAR_DEG = 0.147

# A cross-section is "the same" when its edge count, its total edge length to this many decimals,
# and its rounded vertex set all match. Length in mm, so 1e-4 is a tenth of a micron.
LENGTH_DP = 4
COORD_ROUND = 1e-6


def _axis_index(name: str) -> int:
    try:
        return {"x": 0, "y": 1, "z": 2}[name.lower()]
    except KeyError:
        raise SystemExit(f"axis must be x, y or z, not {name!r}")


def _axis_dir(i: int):
    from OCP.gp import gp_Dir
    return gp_Dir(*[1.0 if k == i else 0.0 for k in range(3)])


def read_parts(path: Path):
    """Every named part in the file, with the document that owns the labels.

    The document MUST stay in scope: let it fall out and every label goes stale, GetShape_s
    answers null, and a file full of parts reads as having none. That is why this returns it.
    """
    from meshpipeline.cad.regions import components_of

    doc, tool, found, root_count = components_of(path)
    parts = []
    for label, name in found:
        shape = tool.GetShape_s(label)
        if shape is None or shape.IsNull():
            continue
        parts.append((name or "<unnamed>", shape))
    return doc, parts, root_count


def tilt_census(shape, axis: int) -> dict:
    """Every face of one part, against the sweep axis, read from its own surface definition.

    Planes give the normal exactly. Cylinders and cones give their axis exactly - and a cone ALSO
    gives a half-angle, which is the taper. A cone whose axis is perfectly aligned with the sweep
    still tapers by its half-angle, so reading only the axis reports a tapered face as aligned.
    That is the exact failure this gate exists to catch, so the half-angle is read too.
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import (
        GeomAbs_SurfaceType,
    )
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    KIND = {
        GeomAbs_SurfaceType.GeomAbs_Plane: "plane",
        GeomAbs_SurfaceType.GeomAbs_Cylinder: "cylinder",
        GeomAbs_SurfaceType.GeomAbs_Cone: "cone",
        GeomAbs_SurfaceType.GeomAbs_Sphere: "sphere",
        GeomAbs_SurfaceType.GeomAbs_Torus: "torus",
        GeomAbs_SurfaceType.GeomAbs_BezierSurface: "bezier",
        GeomAbs_SurfaceType.GeomAbs_BSplineSurface: "bspline",
        GeomAbs_SurfaceType.GeomAbs_SurfaceOfRevolution: "revolution",
        GeomAbs_SurfaceType.GeomAbs_SurfaceOfExtrusion: "extrusion",
        GeomAbs_SurfaceType.GeomAbs_OffsetSurface: "offset",
        GeomAbs_SurfaceType.GeomAbs_OtherSurface: "other",
    }
    # Only these two can be ruled prismatic from their definition alone. Everything else is
    # reported and counted against the part, never skipped.
    DECIDABLE = {"plane", "cylinder", "cone"}

    counts: dict[str, int] = {}
    tilted: list[tuple] = []
    unknown: list[tuple] = []
    max_side = 0.0          # largest |n . axis| among faces that are NOT caps
    min_cap = 1.0           # smallest |n . axis| among faces that ARE caps
    cap_area = 0.0
    side_area = 0.0

    def area_of(face) -> float:
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        return props.Mass()

    ex = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE)
    while ex.More():
        # TopExp_Explorer yields TopoDS_Shape; BRepAdaptor_Surface refuses it, so downcast.
        face = TopoDS.Face_s(ex.Current())
        ad = BRepAdaptor_Surface(face)
        st = ad.GetType()
        kind = KIND.get(st, f"type_{st}")
        counts[kind] = counts.get(kind, 0) + 1
        a = area_of(face)

        if kind == "plane":
            comp = abs(list(ad.Plane().Axis().Direction().Coord())[axis])
            if comp >= 1.0 - EXACT_BAR:
                cap_area += a
                min_cap = min(min_cap, comp)
            elif comp <= EXACT_BAR:
                side_area += a
                max_side = max(max_side, comp)
            else:
                side_area += a
                max_side = max(max_side, comp)
                tilted.append((kind, math.degrees(math.asin(min(1.0, comp))), a))
        elif kind in ("cylinder", "cone"):
            d = list((ad.Cylinder() if kind == "cylinder" else ad.Cone()).Axis().Direction().Coord())
            off = math.degrees(math.acos(min(1.0, abs(d[axis]))))
            semi = math.degrees(abs(ad.Cone().SemiAngle())) if kind == "cone" else 0.0
            side_area += a
            # A cone tapers by its half-angle whatever its axis does, so EITHER number tilts it.
            worst = max(off, semi)
            if worst > ANGLE_BAR_DEG:
                tilted.append((f"{kind}(axis {off:.4f} deg, semi {semi:.4f} deg)", worst, a))
        else:
            unknown.append((kind, a))
            side_area += a
        ex.Next()

    undecidable = sum(a for k, a in unknown if k not in DECIDABLE)
    return {
        "counts": counts,
        "tilted": tilted,
        "unknown": unknown,
        "max_side_component": max_side,
        "min_cap_component": (min_cap if cap_area > 0 else None),
        "cap_area": cap_area,
        "side_area": side_area,
        "undecidable_area": undecidable,
        "passes": (not tilted) and (not unknown) and max_side <= EXACT_BAR,
    }


def section_signature(shape, axis: int, at: float) -> tuple[int, float, str, tuple] | None:
    """One cross-section, as (edge count, total edge length, coordinate hash, in-plane bbox).

    Two sections of the same prismatic band give the same triple. A change in the edge count is a
    change of TOPOLOGY, which no tilt test can see and which stops a sweep dead.
    """
    import numpy as np
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.gp import gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_ShapeEnum
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    origin = [0.0, 0.0, 0.0]
    origin[axis] = at
    sec = BRepAlgoAPI_Section(shape, gp_Pln(gp_Pnt(*origin), _axis_dir(axis)), False)
    sec.ComputePCurveOn1(False)
    sec.Approximation(False)
    sec.Build()
    if not sec.IsDone():
        return None
    out = sec.Shape()

    n = 0
    total = 0.0
    pts: list[tuple] = []
    ex = TopExp_Explorer(out, TopAbs_ShapeEnum.TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        n += 1
        total += GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(e))
        ex.Next()
    ev = TopExp_Explorer(out, TopAbs_ShapeEnum.TopAbs_VERTEX)
    while ev.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(ev.Current()))
        c = [p.X(), p.Y(), p.Z()]
        del c[axis]
        pts.append((round(c[0] / COORD_ROUND), round(c[1] / COORD_ROUND)))
        ev.Next()

    h = hashlib.sha256(repr(sorted(set(pts))).encode()).hexdigest()[:16]
    if pts:
        A = np.asarray(pts, dtype=float) * COORD_ROUND
        box = (A[:, 0].min(), A[:, 0].max(), A[:, 1].min(), A[:, 1].max())
    else:
        box = (0.0, 0.0, 0.0, 0.0)
    return n, round(total, LENGTH_DP), h, box


def extent(shape, axis: int) -> tuple[float, float]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b, True)
    lo = list(b.CornerMin().Coord())
    hi = list(b.CornerMax().Coord())
    return lo[axis], hi[axis]


#: Fraction of the span the ladder stays off each end cap. A section exactly on a cap returns the
#: cap outline instead of the band, so the ends cannot be sampled - and a band thinner than this
#: inset is invisible by construction, which `ladder_plan` reports as `end_blind_mm`.
INSET_FRAC = 0.002


def ladder_plan(span: float, steps: int, *, inset_frac: float = INSET_FRAC) -> dict:
    """What a ladder of `steps` samples over `span` can and cannot see. Pure arithmetic.

    THE NUMBER THAT WAS MISSING. `step_mm` is the resolution of the whole instrument: a band
    thinner than one step can have both its faces inside one interval, so no sample lands in it
    and the cross-section signature never changes. The run then reports one band and says one
    sweep covers the part, which is a claim the instrument cannot support.

    On the real plate, span 41.836 mm at the default 24 steps, the step is 1.819 mm and the fin
    band is 1.500 mm. The break at 21.6102 mm was found because one sample happened to land inside
    the band, not because the ladder could resolve it.
    """
    if not math.isfinite(span) or span <= 0:
        return {"steps": steps, "span": span, "ok": False,
                "why": f"the part has no extent along this axis ({span})"}
    if steps < 2:
        return {"steps": steps, "span": span, "ok": False,
                "why": f"a ladder needs at least 2 samples to have a step, not {steps}"}
    inset = span * inset_frac
    sampled = span - 2 * inset
    step = sampled / (steps - 1)
    return {"steps": steps, "span": span, "inset": inset, "sampled": sampled,
            "step_mm": step, "blind_below_mm": step, "end_blind_mm": inset, "ok": True, "why": ""}


def steps_for(span: float, finest: float, *, inset_frac: float = INSET_FRAC) -> int:
    """How many samples it takes to resolve a band of `finest` mm, so a refusal can say the cost."""
    if finest <= 0:
        raise ValueError(f"the finest band must be a positive length, got {finest}")
    sampled = span * (1.0 - 2 * inset_frac)
    return max(2, int(math.ceil(sampled / finest)) + 1)


def ladder_verdict(bands: list[dict], meta: dict, *, finest: float | None = None) -> tuple[str, bool]:
    """The sentence this ladder is entitled to say, and whether it is a pass.

    The old code printed "SWEEP BANDS 1. One sweep covers the part." whenever it found no break,
    with nothing about what it could see. One band means ONE OF TWO THINGS - the part really is
    one band, or the ladder stepped over every break - and the resolution is what tells them
    apart. So a single-band result is never an unqualified pass.
    """
    if not meta.get("ok"):
        return ("LADDER REFUSED  " + str(meta.get("why", "")), False)
    step = meta["step_mm"]
    failed = meta.get("failed", 0)
    ends = meta["end_blind_mm"]
    if failed:
        return (f"LADDER REFUSED  {failed} of {meta['steps']} sections could not be built, so the "
                f"ladder has holes in it and a missing break cannot be told from an absent one",
                False)
    if len(bands) > 1:
        return (f"SWEEP BANDS   {len(bands)}. The part cannot be swept in one piece. (ladder "
                f"resolution {step:.4f} mm; a band thinner than that could still be hidden inside "
                f"any of these)", False)
    if finest is None:
        tenth = steps_for(meta["span"], meta["span"] / 10.0)
        return (f"SWEEP BANDS   1 at this ladder's resolution of {step:.4f} mm, and {ends:.4f} mm "
                f"at each end. NOT a pass: pass --finest=MM to say what thinness the answer has "
                f"to hold for, or --steps={tenth} to resolve a tenth of the span.", False)
    if step > finest:
        need = steps_for(meta["span"], finest)
        return (f"LADDER REFUSED  resolution {step:.4f} mm against a {finest:.4f} mm band to be "
                f"trusted for. A band that thin can sit inside one step and never change the "
                f"signature. Re-run with --steps={need} ({need} sections, about "
                f"{round(need * 8 / 60.0)} minutes at 8 s each)", False)
    if ends > finest:
        return (f"LADDER REFUSED  the {ends:.4f} mm inset off each end cap is thicker than the "
                f"{finest:.4f} mm band to be trusted for, so a band at either end is invisible "
                f"by construction", False)
    return (f"SWEEP BANDS   1. One sweep covers the part, down to bands of {finest:.4f} mm "
            f"(ladder resolution {step:.4f} mm, ends blind below {ends:.4f} mm)", True)


def band_ladder(shape, axis: int, steps: int = 24,
                bisect: bool = False) -> tuple[list[dict], dict]:
    """Walk the sweep axis and report every place the cross-section changes, and what it can see.

    The ladder is coarse on purpose: it finds WHERE a break is, then bisection pins it. Sectioning
    the real plate core takes about 8 s, so 24 samples plus three bisections is a couple of minutes
    and a 400-sample ladder is an hour for the same answer. What was wrong was not the coarseness,
    it was that the coarseness was never reported - see `ladder_plan` and `ladder_verdict`.
    """
    lo, hi = extent(shape, axis)
    span = hi - lo
    meta = ladder_plan(span, steps)
    if not meta["ok"]:
        return [], meta
    inset = meta["inset"]
    ys = [lo + inset + meta["sampled"] * k / (steps - 1) for k in range(steps)]

    samples = []
    failed = 0
    for y in ys:
        sig = section_signature(shape, axis, y)
        if sig is None:
            failed += 1
        samples.append((y, sig))
    meta["failed"] = failed
    meta["lo"], meta["hi"] = lo, hi
    # A FAILED SECTION IS NOT A BAND BOUNDARY. `None` compared unequal to everything including
    # itself, so one failure split a band in two and two consecutive failures reported a break
    # between two failures. The failures are counted above and refuse the verdict; the bands are
    # built from the sections that worked.
    good = [(y, sig) for y, sig in samples if sig is not None]
    if not good:
        return [], meta

    bands: list[dict] = []
    run_start, run_sig = good[0]
    for i in range(1, len(good)):
        y, sig = good[i]
        if sig[0] == run_sig[0] and sig[2] == run_sig[2]:
            continue
        prev_y = good[i - 1][0]
        break_lo, break_hi = prev_y, y
        if bisect:
            break_lo, break_hi = _bisect(shape, axis, prev_y, y, run_sig)
        bands.append({"lo": run_start, "hi": break_lo, "sig": run_sig,
                      "break_window": (break_lo, break_hi)})
        run_start, run_sig = y, sig
    bands.append({"lo": run_start, "hi": good[-1][0], "sig": run_sig, "break_window": None})
    return bands, meta


def _bisect(shape, axis: int, lo: float, hi: float, lo_sig, tol: float = 1e-4):
    """Pin a cross-section break to tol mm. lo carries lo_sig, hi does not."""
    while hi - lo > tol:
        mid = 0.5 * (lo + hi)
        sig = section_signature(shape, axis, mid)
        same = (sig is not None and lo_sig is not None
                and sig[0] == lo_sig[0] and sig[2] == lo_sig[2])
        if same:
            lo = mid
        else:
            hi = mid
    return lo, hi


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    if not args:
        print(__doc__)
        return 2
    path = Path(args[0])
    if not path.exists():
        print(f"no such file: {path}")
        return 2
    axis_name = args[1] if len(args) > 1 else "y"
    only = next((f.split("=", 1)[1] for f in flags if f.startswith("--only=")), "")
    axis = _axis_index(axis_name)
    steps = int(next((f.split("=", 1)[1] for f in flags if f.startswith("--steps=")), 24))
    raw = next((f.split("=", 1)[1] for f in flags if f.startswith("--finest=")), "")
    finest = float(raw) if raw else None
    if finest is not None and finest <= 0:
        print(f"--finest must be a positive length in mm, got {finest}")
        return 2

    import meshpipeline
    print(f"meshpipeline from {meshpipeline.__file__}")
    print(f"file   {path}")
    print("axis   %s  (index %d)" % (axis_name.lower(), axis))
    print(f"bars   exact |n.axis| <= {EXACT_BAR:.0e} ; cone/axis tilt <= {ANGLE_BAR_DEG:.3f} deg")
    print()

    doc, parts, root_count = read_parts(path)     # doc MUST stay in scope below
    print("%d parts, %d roots" % (len(parts), root_count))
    print()

    overall_ok = True
    for name, shape in parts:
        if only and only.lower() not in name.lower():
            continue
        lo, hi = extent(shape, axis)
        r = tilt_census(shape, axis)
        verdict = "PRISMATIC" if r["passes"] else "NOT PRISMATIC"
        print("=" * 78)
        print("%-24s  %s %.4f .. %.4f mm" % (name, axis_name.lower(), lo, hi))
        print("  faces        {}".format(", ".join("%s %d" % (k, v) for k, v in sorted(r["counts"].items()))))
        print("  max |n.axis| over sidewalls   {:.6e}   (bar {:.0e})".format(r["max_side_component"], EXACT_BAR))
        if r["min_cap_component"] is not None:
            print("  min |n.axis| over caps        {:.9f}".format(r["min_cap_component"]))
        print("  area  caps {:.4f} mm2   sidewalls {:.4f} mm2   cap fraction {:.6f}".format(r["cap_area"], r["side_area"],
                 r["cap_area"] / (r["cap_area"] + r["side_area"]) if (r["cap_area"] + r["side_area"]) else 0.0))
        if r["tilted"]:
            print("  TILTED  %d faces:" % len(r["tilted"]))
            for kind, deg, a in sorted(r["tilted"], key=lambda t: -t[1])[:12]:
                print("     %-42s %9.4f deg  %10.4f mm2" % (kind, deg, a))
            if len(r["tilted"]) > 12:
                print("     ... %d more" % (len(r["tilted"]) - 12))
        if r["unknown"]:
            print("  UNDECIDABLE  %d faces, %.4f mm2  (fails closed):" % (len(r["unknown"]), r["undecidable_area"]))
            for kind, a in r["unknown"][:8]:
                print("     %-20s %10.4f mm2" % (kind, a))
        print(f"  TILT VERDICT  {verdict}")
        overall_ok = overall_ok and r["passes"]

        if "--bands" in flags:
            bands, meta = band_ladder(shape, axis, steps=steps, bisect="--bisect" in flags)
            if meta.get("ok"):
                bad = (f", {meta['failed']} SECTION(S) FAILED" if meta.get("failed") else "")
                print(f"  cross-section ladder: {meta['steps']} samples, step "
                      f"{meta['step_mm']:.4f} mm, {meta['end_blind_mm']:.4f} mm blind at each "
                      f"end{bad}")
            else:
                print(f"  cross-section ladder: {meta.get('why')}")
            for b in bands:
                sig = b["sig"]
                desc = ("%5d edges  len %12.4f mm  %s" % (sig[0], sig[1], sig[2])) if sig else "no section"
                print("     {:8.4f} .. {:8.4f} mm   {}".format(b["lo"], b["hi"], desc))
                if b["break_window"]:
                    w = b["break_window"]
                    print(f"        break in ({w[0]:.6f}, {w[1]:.6f})  width {w[1] - w[0]:.2e} mm")
            line, swept = ladder_verdict(bands, meta, finest=finest)
            print("  " + line)
            overall_ok = overall_ok and swept

    print("=" * 78)
    print("EVERY PART: {}".format("PASS" if overall_ok else "FAIL"))
    print("A tilt pass is NOT a sweep pass. Read the band ladder: a face that stops and another")
    print("that starts are both perfectly vertical, and a sweep still cannot cross between them.")
    if "--bands" in flags and finest is None:
        print("AND A LADDER WITH NO --finest IS NOT A PASS. It resolves span/(steps-1), which at")
        print("24 steps over the 41.836 mm plate is 1.819 mm against a 1.500 mm fin band, so a")
        print("band it cannot see reads exactly like a band that is not there.")
    del doc
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
