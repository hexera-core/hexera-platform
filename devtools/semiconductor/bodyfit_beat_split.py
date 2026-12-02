#!/usr/bin/env python3
"""Split the z-normal wall error into the beat and the diagonal staircase, and predict both.

WHY THIS EXISTS. `measure.wall_position_error` buckets wall faces by the MESH face's own normal,
so its z bucket holds two populations that respond to completely different levers: faces whose
nearest CAD wall is genuinely z-normal and sits on the wrong lattice plane (the beat, which a
division count fixes), and faces on walls running 22.5 to 25.0 degrees off z because the channels
are diagonal in the x-z plane (the staircase, which only a finer z cell touches). On the delivered
plate those are 46.348% and 51.430% of the z faces. A single z worst-face number therefore cannot
see a beat fix at all: the staircase holds nearly half a cell whatever the beat does. Nothing in
`src/` separates them, so this does.

TWO MODES, and the point is that they print the same quantity.

  --predict   CAD and dictionary only, seconds. Reads the z span and division count out of the
              case's own `system/blockMeshDict`, runs `measure.surface_lattice` on the STL for the
              part's own plane set, and prints every in-domain CAD plane with the distance from it
              to the nearest mesh plane. That distance is the beat error a perfectly snapped face
              on that plane would carry, so the table is a prediction with no mesh needed.

  --measure   The mesh, expensive. Classifies every band wall face by which triangle population
              realises its minimum distance, and reports each population's distribution plus the
              beat's offsets histogrammed at 1 nm. Run it after the mesh is built and compare it
              line by line with --predict on the same case.

HOW THE CLASSIFICATION WORKS, and why it is not an argmin over all triangles.
`measure.distance_to_surface` returns distances and not indices, so there is no nearest-triangle
id to read a normal off. Instead the culled triangles are PARTITIONED by their own normal's angle
to the axis - beat, staircase, other - and the distance is taken against each part separately.
The three parts are disjoint and exhaust the set, so `min` over the three answers is exactly the
distance against the whole set, and `argmin` is the class. No tolerance, no tie-breaking rule, and
the per-point cost is the same order as one pass over the union because each query sees fewer
candidate triangles. It also cannot disagree with the engine's own distance, because it IS the
engine's own distance.

TWO TRAPS, both of which produced confident wrong tables before they were found.

  `surface_lattice`'s "planes" is a list of (position, area) TUPLES and not floats. Iterating it
  into a float array raises, and unpacking it the wrong way round silently sorts by area.

  A blockMeshDict parser that matches every parenthesised triple also matches the division count:
  `hex (0 1 3 2 8 9 11 10) (466 4 500)` offers `(466 4 500)` as a vertex, and a first version read
  500 as a z coordinate and printed a whole table that looked right. The vertices are taken from
  the `vertices ( ... );` block alone, by paren depth, and the divisions from the `blocks` block.

MEASURED with --predict on the delivered plate's own numbers, 2026-12-02: the 497 column predicts
a worst in-domain plane offset of 49.698343 um against the 49.698342 um the mesh measured, which
is one picometre, and reproduces all eight of the discrete offsets the control's roster carried.
That agreement is what makes the 500 column worth reading. The 500 column says the fix is PARTIAL:
the 12 planes on the part's 100.000 um grid fall to 0.004377 um worst, and 3 of the 25 in-domain
planes stay over 20 um with 1 over 40 um, worst 42.012707 um at z 37.9676 mm, because those planes
are not on the part's lattice and no division count puts them there.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np

# THE SOURCE TREE, and this is deliberately NOT the hardcoded insert the other devtools in this
# directory use. `sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")` sits at index 0,
# ahead of PYTHONPATH and ahead of the editable install, so a copy of this devtool in a worktree
# imports the LIVE tree's `measure.py` and reports numbers from code nobody is looking at. Proved
# on the first run of this file: it printed the live path with PYTHONPATH set to the worktree.
# The script's own location wins, with the shared checkout as the fallback, and `M.__file__` is
# printed on every run so the tree is in the output next to the numbers.
_HERE = Path(__file__).resolve()
for _cand in (_HERE.parents[2] / "src", Path("/home/rehaan/hexera-platform-semi/src")):
    if (_cand / "meshpipeline").is_dir():
        sys.path.insert(0, str(_cand))
        break

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

# The engine's own fin band on the depth axis, and the plate's coolant STL.
BAND = (0.021610178, 0.023110000)
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
CULL_PAD_M = 3.0e-3          # the driver's own cull, the patch box grown 3 mm
BEAT_DEG = 5.0               # a CAD triangle this close to the axis is a z-normal wall
STAIR_LO_DEG, STAIR_HI_DEG = 15.0, 35.0   # the diagonal channel walls, measured at 22.5 to 25.0
MESH_NORMAL_DEG = 1.0        # which mesh faces count as z-normal, as `wall_position_error` does
SPAN_SLACK_M = 1.0e-8        # a CAD plane this close to a span end is IN the domain


# ----------------------------------------------------------------- the dictionary

def read_block_z(dict_path: Path) -> dict:
    """The z span and division count out of a blockMeshDict, vertices block only.

    Returns {"z_lo", "z_hi", "divisions", "blocks", "vertices", "why"}. `why` is non-empty when
    nothing could be read, and then the numbers are None rather than a guess.
    """
    out: dict = {"z_lo": None, "z_hi": None, "divisions": None, "blocks": 0,
                 "vertices": 0, "source": str(dict_path), "why": ""}
    if not dict_path.exists():
        out["why"] = f"{dict_path} does not exist, so there is no lattice to read"
        return out
    text = dict_path.read_text()

    body = _named_block(text, "vertices")
    if body is None:
        out["why"] = f"{dict_path} has no `vertices ( ... );` block"
        return out
    # Floats only. A vertex triple is three floats; an integer triple inside `blocks` is not in
    # this slice at all, which is the whole reason the slice is taken.
    verts = [tuple(float(x) for x in m)
             for m in re.findall(r"\(\s*(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)\s+(-?[\d.eE+-]+)\s*\)", body)]
    if not verts:
        out["why"] = f"the `vertices` block of {dict_path} parsed to no triple"
        return out
    v = np.array(verts, dtype=float)
    out["vertices"] = int(len(v))
    out["z_lo"], out["z_hi"] = float(v[:, 2].min()), float(v[:, 2].max())

    blocks = _named_block(text, "blocks")
    if blocks is not None:
        # `hex (<8 ids>) (nx ny nz)`: the SECOND triple is the division count. Matching any
        # parenthesised triple here would return the vertex ids of the hex.
        div = re.findall(r"hex\s*\((?:\s*\d+){8}\s*\)\s*\(\s*(\d+)\s+(\d+)\s+(\d+)\s*\)", blocks)
        out["blocks"] = len(div)
        zs = {int(d[2]) for d in div}
        if len(zs) == 1:
            out["divisions"] = zs.pop()
        elif zs:
            out["why"] = (f"the {len(div)} blocks of {dict_path} do not agree on the z division "
                          f"count: {sorted(zs)}. A single z pitch is not defined over them")
    return out


def _named_block(text: str, name: str) -> str | None:
    """The contents of `name ( ... )`, matched by paren depth and not by a regex over the body."""
    m = re.search(rf"(?<![A-Za-z_]){re.escape(name)}\s*\(", text)
    if m is None:
        return None
    i, depth = m.end(), 1
    while i < len(text) and depth:
        depth += (text[i] == "(") - (text[i] == ")")
        i += 1
    return text[m.end():i - 1] if not depth else None


# ----------------------------------------------------------------- the prediction

def predict(stl: str, axis: int, band, depth_axis: int, z_lo: float, z_hi: float,
            divisions: int) -> dict:
    """Every in-domain CAD plane on `axis`, and how far it is from the nearest mesh plane."""
    lat = M.surface_lattice(stl, axis, band=band, depth_axis=depth_axis, scan=False)
    whole = M.surface_lattice(stl, axis, scan=False)
    # TUPLES, not floats. `planes` is [(position_m, area_m2), ...], so every read of it unpacks.
    fin = np.array(sorted(p for p, _ in lat["planes"]))
    allp = sorted(whole["planes"])
    pos = np.array([p for p, _ in allp])
    area = np.array([a for _, a in allp])

    pitch = (z_hi - z_lo) / divisions
    keep = (pos >= z_lo - SPAN_SLACK_M) & (pos <= z_hi + SPAN_SLACK_M)
    pos, area = pos[keep], area[keep]
    lines = z_lo + np.round((pos - z_lo) / pitch) * pitch
    off = np.abs(pos - lines)
    on_grid = np.array([bool(np.any(np.abs(fin - p) < 1e-9)) for p in pos])

    rows = [{"z_m": float(p), "offset_m": float(o), "cad_area_m2": float(a),
             "in_fin_band": bool(g)} for p, o, a, g in zip(pos, off, area, on_grid)]
    worst = int(np.argmax(off)) if len(off) else -1
    # A SPAN WITH NO CAD PLANE IN IT IS A REFUSAL AND NOT A CRASH. A narrow window - the aspect
    # and layer sweeps all mesh one, 0.805 mm of z in `bf/eng2` - can contain no z-normal CAD
    # plane at all, and then every worst/mean below is None. The first version indexed straight
    # into the empty array and died inside the printer with a TypeError on None, which reads as a
    # broken script rather than as the right answer about a window nobody should predict on.
    why = ("" if len(off) else
           f"no CAD plane normal to axis {axis} of {stl} lies inside z "
           f"{z_lo * 1e3:.6f} to {z_hi * 1e3:.6f} mm, out of {whole['n_planes']} on that axis, "
           f"so this span carries no beat to predict")
    return {
        "why": why,
        "mesh_pitch_m": float(pitch), "z_lo_m": float(z_lo), "z_hi_m": float(z_hi),
        "divisions": int(divisions),
        "part_pitch_m": lat["pitch_m"], "part_phase_m": lat["phase_m"],
        "part_residual_m": lat["residual_m"], "part_planes": lat["n_planes"],
        "part_why": lat["why"],
        # Sign convention: the MESH's pitch minus the PART's. Positive means the mesh steps long.
        "beat_per_step_m": (None if lat["pitch_m"] is None else float(pitch - lat["pitch_m"])),
        "planes_whole_part": whole["n_planes"],
        "planes_in_domain": int(len(off)),
        "planes_in_fin_band": int(on_grid.sum()),
        "worst_m": float(off.max()) if len(off) else None,
        "worst_z_m": float(pos[worst]) if worst >= 0 else None,
        "worst_in_fin_band": bool(on_grid[worst]) if worst >= 0 else None,
        "worst_cell_frac": float(off.max() / pitch) if len(off) else None,
        "fin_band_worst_m": float(off[on_grid].max()) if on_grid.any() else None,
        "fin_band_mean_m": float(off[on_grid].mean()) if on_grid.any() else None,
        "over_20um": int((off > 20e-6).sum()), "over_40um": int((off > 40e-6).sum()),
        "cad_area_share_over_1um": (float(area[off > 1e-6].sum() / area.sum())
                                    if len(off) and area.sum() > 0 else None),
        "planes": rows,
    }


def print_prediction(p: dict) -> None:
    print(f"  z {p['z_lo_m'] * 1e3:.6f} to {p['z_hi_m'] * 1e3:.6f} mm over {p['divisions']} "
          f"divisions, mesh pitch {p['mesh_pitch_m'] * 1e6:.6f} um")
    if p["part_pitch_m"] is None:
        print(f"  the part has no lattice on this axis: {p['part_why'][:150]}")
    else:
        print(f"  the part's own pitch {p['part_pitch_m'] * 1e6:.6f} um, phase "
              f"{p['part_phase_m'] * 1e6:.6f} um, residual {p['part_residual_m'] * 1e9:.4f} nm, "
              f"over {p['part_planes']} band planes")
        print(f"  beat, mesh pitch minus the part's: {p['beat_per_step_m'] * 1e6:+.6f} um per step")
    print(f"  {p['planes_whole_part']} CAD planes on this axis, {p['planes_in_domain']} inside the "
          f"span, {p['planes_in_fin_band']} of those on the part's band lattice")
    if p["why"]:
        print(f"  REFUSED: {p['why']}")
        return
    print(f"  worst in-domain plane {p['worst_m'] * 1e6:.6f} um at z "
          f"{p['worst_z_m'] * 1e3:.4f} mm (on the band lattice: {p['worst_in_fin_band']}), "
          f"{p['worst_cell_frac']:.4f} of a cell")
    if p["fin_band_worst_m"] is not None:
        print(f"  over the band-lattice planes only: worst {p['fin_band_worst_m'] * 1e6:.6f} um, "
              f"mean {p['fin_band_mean_m'] * 1e6:.6f} um")
    print(f"  planes over 20 um: {p['over_20um']} of {p['planes_in_domain']}   over 40 um: "
          f"{p['over_40um']} of {p['planes_in_domain']}")
    print(f"  CAD area on the planes still over 1 um: {p['cad_area_share_over_1um']:.3%} of the "
          f"in-domain axis-normal area")
    print(f"  {'z (mm)':>12} {'offset (um)':>13} {'CAD area (mm2)':>15} {'band lattice':>13}")
    for r in p["planes"]:
        print(f"  {r['z_m'] * 1e3:12.6f} {r['offset_m'] * 1e6:13.6f} "
              f"{r['cad_area_m2'] * 1e6:15.6f} {str(r['in_fin_band']):>13}")


# ----------------------------------------------------------------- the measurement

def measure_case(case: Path, region: str, patch: str, stl: str, axis: int, band,
                 depth_axis: int, workers: int, chunk: int) -> dict:
    tri = M._stl_triangles(stl)
    p = M.patch_geometry(case / "constant" / region / "polyMesh", patch)
    c, u, a = p.centre, p.normal, p.area
    inband = (c[:, depth_axis] >= band[0]) & (c[:, depth_axis] <= band[1])
    axial = np.abs(u[:, axis]) > np.cos(np.radians(MESH_NORMAL_DEG))
    sel = inband & axial
    out: dict = {"patch_faces": int(len(c)), "band_faces": int(inband.sum()),
                 "axis_normal_faces": int(sel.sum()), "axis": axis,
                 "band_m": list(band), "region": region, "patch": patch,
                 "case": str(case), "why": ""}
    if not sel.any():
        out["why"] = (f"no face of {patch} is both inside the band and within "
                      f"{MESH_NORMAL_DEG:g} degrees of axis {axis}, so there is no population "
                      f"to split")
        return out
    c, a = c[sel], a[sel]

    # The driver's own cull: the patch box grown 3 mm.
    lo, hi = tri.min(axis=1), tri.max(axis=1)
    keep = np.ones(len(tri), dtype=bool)
    for i in range(3):
        keep &= (hi[:, i] >= c[:, i].min() - CULL_PAD_M) & (lo[:, i] <= c[:, i].max() + CULL_PAD_M)
    tri = tri[keep]
    out["culled_triangles"] = int(len(tri))

    nvec = 0.5 * np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    tu, ta = M._unit_and_area(nvec)
    ang = np.degrees(np.arccos(np.clip(np.abs(tu[:, axis]), 0.0, 1.0)))
    parts = {
        "beat": (ta > 0) & (ang <= BEAT_DEG),
        "staircase": (ta > 0) & (ang >= STAIR_LO_DEG) & (ang <= STAIR_HI_DEG),
    }
    parts["other"] = (ta > 0) & ~(parts["beat"] | parts["staircase"])
    out["triangles_per_part"] = {k: int(v.sum()) for k, v in parts.items()}
    if (parts["beat"] | parts["staircase"] | parts["other"]).sum() != int((ta > 0).sum()):
        out["why"] = "the three triangle parts do not partition the culled set"
        return out

    # One distance pass per part. The parts are disjoint and exhaust the set, so the minimum over
    # them IS the distance against the whole set and the argmin IS the class.
    names, cols = [], []
    for name, m in parts.items():
        if not m.any():
            continue
        names.append(name)
        cols.append(M.distance_to_surface(c, tri[m], chunk=chunk, workers=workers))
    D = np.vstack(cols)
    d = D.min(axis=0)
    cls = np.array(names)[D.argmin(axis=0)]
    out["parallel_fallback"] = M.last_parallel_fallback()
    out["faces"] = int(len(d))
    out["area_weighted_mean_m"] = float((d * (a / a.sum())).sum())
    out["max_m"] = float(d.max())
    out["p99_m"] = float(np.percentile(d, 99))
    pops: dict = {}
    for name in ("beat", "staircase", "other"):
        m = cls == name
        if not m.sum():
            pops[name] = {"faces": 0}
            continue
        pops[name] = {
            "faces": int(m.sum()),
            "face_share": float(m.sum() / len(d)),
            "area_share": float(a[m].sum() / a.sum()),
            "mean_m": float(d[m].mean()),
            "mean_area_weighted_m": float((d[m] * a[m]).sum() / a[m].sum()),
            "p99_m": float(np.percentile(d[m], 99)),
            "max_m": float(d[m].max()),
        }
    out["populations"] = pops
    # The beat's offsets at 1 nm, WITH the face and area share on each, which is what the
    # control's roster could not report.
    beat = cls == "beat"
    if beat.sum():
        key = np.round(d[beat] * 1e9).astype(np.int64)
        ab, tot = a[beat], a[beat].sum()
        vals, idx = np.unique(key, return_inverse=True)
        out["beat_offsets_nm"] = [
            {"offset_um": float(v) / 1000.0, "faces": int((idx == i).sum()),
             "face_share": float((idx == i).sum() / beat.sum()),
             "area_share": float(ab[idx == i].sum() / tot)}
            for i, v in enumerate(vals)]
        out["beat_distinct_values"] = int(len(vals))
    # 2 um bins over everything, so an empty bin is a statement and not a gap in a list.
    edges = np.arange(0.0, max(52e-6, d.max() + 2e-6), 2e-6)
    cnt, _ = np.histogram(d, bins=edges)
    aw, _ = np.histogram(d, bins=edges, weights=a)
    out["bins_2um"] = [{"lo_um": float(edges[i] * 1e6), "faces": int(cnt[i]),
                        "area_share": float(aw[i] / a.sum())} for i in range(len(cnt))]
    # Area beyond each bar, by face COUNT as well as area share. `wall_position_error` reports
    # area shares at 1, 2, 5, 10 and 50 um only, so no 40 um face count is readable from it.
    out["over_bars"] = {f"{b * 1e6:g}um": {"faces": int((d > b).sum()),
                                           "area_share": float(a[d > b].sum() / a.sum())}
                        for b in (1e-6, 2e-6, 5e-6, 1e-5, 2e-5, 4e-5, 5e-5)}
    return out


def print_measurement(r: dict) -> None:
    if r["why"]:
        print(f"  REFUSED: {r['why']}")
        return
    print(f"  {r['patch_faces']:,} faces on {r['patch']}, {r['band_faces']:,} in the band, "
          f"{r['axis_normal_faces']:,} within {MESH_NORMAL_DEG:g} degrees of axis {r['axis']}")
    print(f"  {r['culled_triangles']:,} CAD triangles after the cull, split "
          f"{r['triangles_per_part']}")
    if r.get("parallel_fallback"):
        print(f"  PARALLEL FALLBACK: {r['parallel_fallback']}")
    print(f"  all axis-normal faces: area-weighted {r['area_weighted_mean_m'] * 1e6:.4f} um, "
          f"p99 {r['p99_m'] * 1e6:.4f} um, max {r['max_m'] * 1e6:.6f} um")
    print(f"  {'population':<11} {'faces':>9} {'face%':>8} {'area%':>8} {'mean':>10} "
          f"{'area-wtd':>10} {'p99':>10} {'max':>12}")
    for name, s in r["populations"].items():
        if not s["faces"]:
            print(f"  {name:<11} {'none':>9}")
            continue
        print(f"  {name:<11} {s['faces']:9,} {s['face_share']:7.3%} {s['area_share']:7.3%} "
              f"{s['mean_m'] * 1e6:10.4f} {s['mean_area_weighted_m'] * 1e6:10.4f} "
              f"{s['p99_m'] * 1e6:10.4f} {s['max_m'] * 1e6:12.6f}")
    if r.get("beat_offsets_nm"):
        print(f"  the beat's {r['beat_distinct_values']} distinct offsets at 1 nm:")
        for o in sorted(r["beat_offsets_nm"], key=lambda x: -x["area_share"])[:24]:
            print(f"     {o['offset_um']:12.6f} um  {o['faces']:9,} faces  "
                  f"{o['face_share']:7.3%} of the beat  {o['area_share']:7.3%} of its area")
    print("  beyond each bar, as a FACE COUNT and an area share:")
    for bar, s in r["over_bars"].items():
        print(f"     {bar:>6} {s['faces']:9,} faces {s['area_share']:8.4%}")
    empty = [b["lo_um"] for b in r["bins_2um"] if not b["faces"]]
    print(f"  2 um bins with no face: {len(empty)} of {len(r['bins_2um'])}"
          + (f", from {empty[0]:.0f} to {empty[-1]:.0f} um" if empty else ""))


# ----------------------------------------------------------------- driver

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("case", help="the case directory, the one holding system/ and constant/")
    ap.add_argument("--predict", action="store_true", help="CAD and dictionary only, seconds")
    ap.add_argument("--measure", action="store_true", help="classify the mesh's own faces")
    ap.add_argument("--stl", default=FLUID)
    ap.add_argument("--region", default="fluid")
    ap.add_argument("--patch", default="fluid_to_solid")
    ap.add_argument("--axis", type=int, default=2)
    ap.add_argument("--depth-axis", type=int, default=1)
    ap.add_argument("--band", default=None, help="LO,HI in metres on the depth axis")
    ap.add_argument("--divisions", type=int, default=None,
                    help="override the division count read from the dictionary")
    ap.add_argument("--span", default=None,
                    help="LO,HI in metres on the measured axis, in place of the "
                         "dictionary. For predicting on a case this box cannot read, "
                         "with the span taken from THAT case's own blockMeshDict")
    ap.add_argument("--workers", type=int, default=0, help="0 means measure.default_workers()")
    ap.add_argument("--chunk", type=int, default=200)
    ap.add_argument("--json", default=None, help="write the whole result here as well")
    args = ap.parse_args(argv[1:])

    case = Path(args.case)
    band = tuple(float(x) for x in args.band.split(",")) if args.band else BAND
    workers = args.workers or M.default_workers()
    if not (args.predict or args.measure):
        args.predict = True

    print(f"measure from {M.__file__}")
    print(f"case {case}   stl {args.stl}   band {band[0] * 1e3:.6f} to {band[1] * 1e3:.6f} mm "
          f"on axis {args.depth_axis}")
    result: dict = {"case": str(case), "stl": args.stl, "band_m": list(band),
                    "measure_file": M.__file__}

    if args.predict:
        dct = read_block_z(case / "system" / "blockMeshDict")
        result["dict"] = dct
        lo = "none" if dct["z_lo"] is None else f"{dct['z_lo'] * 1e3:.6f}"
        hi = "none" if dct["z_hi"] is None else f"{dct['z_hi'] * 1e3:.6f}"
        print(f"\n== the dictionary ==\n  {dct['vertices']} vertices in {dct['blocks']} block(s), "
              f"z {lo} to {hi} mm, {dct['divisions']} z divisions"
              + (f"\n  WHY: {dct['why']}" if dct["why"] else ""))
        div = args.divisions or dct["divisions"]
        lo_m, hi_m = dct["z_lo"], dct["z_hi"]
        if args.span:
            lo_m, hi_m = (float(x) for x in args.span.split(","))
            print(f"  --span overrides the dictionary: {lo_m * 1e3:.6f} to "
                  f"{hi_m * 1e3:.6f} mm")
        if lo_m is None or div is None:
            print("  no prediction: the span or the division count could not be read")
        else:
            result["prediction"] = predict(args.stl, args.axis, band, args.depth_axis,
                                           lo_m, hi_m, div)
            print("\n== the prediction, from the CAD and the dictionary alone ==")
            print_prediction(result["prediction"])

    if args.measure:
        print(f"\n== the measurement, {workers} workers ==")
        result["measurement"] = measure_case(case, args.region, args.patch, args.stl, args.axis,
                                             band, args.depth_axis, workers, args.chunk)
        print_measurement(result["measurement"])

    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1, sort_keys=True))
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
