# Responsibility: price the ACCURACY cost of interface skewness on the conjugate control.
# Boundaries: builds meshes with OpenFOAM utilities, solves them, and does arithmetic over the
# results. It does not read or change any gate constant, and nothing here sets a bar.
"""INTERFACE SKEWNESS AGAINST A REFERENCE: what the number refuses, and what it costs.

`skew_ladder.py` priced the metric. This prices the ERROR, against an answer rather than against
the baseline, and it reaches a different conclusion about the metric itself.

WHAT THE METRIC IS. checkMesh's boundary kernel (`primitiveMeshTools::boundaryFaceSkewness`) is

    skew = |sv| / max( h(svHat), 0.4*|d_n| )

where `sv` is the lateral offset of the owner centroid from the face centre, `d_n` its wall-normal
offset, and `h(u) = max_p |u.(p - fC)|` the face's OWN half-extent along the skew direction. There
are two denominator branches and they are different measurements:

* the `h` branch asks how the offset compares with the FACE, and the face's shape is in the number;
* the `0.4*|d_n|` FLOOR branch asks how it compares with the owner cell's normal standoff, and the
  face's area, extent and shape are NOT in the number at all.

MEASURED: all four refused faces of each region of q10 are in the FLOOR branch, by a factor of 5.4
(`h` = 15.6 um against `0.4*|d_n|` = 83.8 um on the fluid side), and so is every over-bar face of
every arm below. In that branch the identity

    skew = 2.5 * L/d_n = 2.5 * |k|,  k = the patch nonOrthCorrectionVector

holds exactly - verified to 1e-8 per face - because OpenFOAM builds `k = n - delta/(n.delta)` from
the same two terms. So the refusal is 2.5x the magnitude of the solver's own non-orthogonal
correction, and it is a RATIO: two meshes with the same ratio can have very different `d_n`.

WHY THAT MATTERS, and it is the finding. The solve does not feel the ratio. It feels the terms:
`d_n` sets the patch deltaCoeffs and therefore the discrete wall conductance, `sum(A_f/d_n_f)`;
`L/d_n` sets the non-orthogonal correction. Driving the SAME skewness two different ways moves the
peak chip temperature by amounts that differ 19x to 21x. Interface skewness is therefore not a
function of the damage, and no single value of it bounds the error.

THE REFERENCE. Three grids, each built by splitting every cell of the one before in all three
directions, on the PRE-SPLIT mesh so the conjugate interface is internal while it is refined and
comes back conformal. Splitting faces does not move the boundary: the interface area comes out
identical across the sequence to the last bit (8.775939013374e-06 m2, 2.3e-16 relative spread from
summing 1,168 against 18,688 terms). All three grids and all the arms therefore discretise exactly
the same domain, and the extrapolation is the exact answer FOR THAT DOMAIN with no geometry-change
confound. Its own uncertainty is the GCI, which is reported beside every error.

STEADY STATE IS PROVED, NOT ASSUMED. Each run is checked for zero drift in the monitored peaks over
its last 100 steps and for final initial residuals under 1e-8. A run that reached endTime without
meeting that is reported as CAPPED and its numbers are not used.

WHAT THIS DOES NOT SHOW. It does not show the bar is un-conservative. A search over uniform
displacements in the x-y plane found no mesh that is badly damaged and still passes 4.0: `d_n` and
the ratio stay coupled, and the best passing arm (dy = 20 um, skew 3.931) carries only +0.0556%
conductance change against the 13.5 arm's +0.591%. That is a bounded negative over one family of
perturbations, not a proof that none exists.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import convergence as cv
import skew_ladder as sl

from meshpipeline.render import face_quality as fq

IMAGE = "ec1c6d7755ef"
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"
ITF = "solid_to_fluid"
#: Both mechanisms over the SAME rungs. Agreeing at a shared rung is the whole experiment: the
#: metric and |k| are identical there by construction, so anything left is not the metric.
DIRECTION = {"lateral": np.array([-1.0, 0.0, 0.0]), "normal": np.array([0.0, 1.0, 0.0])}
RUNGS = {"lateral": (4.1, 5.0, 6.2744143625), "normal": (4.1, 5.0, 6.2744143625, 8.0, 13.5)}
#: Every cell split in all three directions. Without an explicit dict `refineMesh -all` picks
#: directions per cell, and on a mesh with fine and coarse layers the two sides of the interface
#: then split differently (4672 faces against 3904) and the interface stops being conformal.
REFINE_DICT = """FoamFile { version 2.0; format ascii; class dictionary; object refineMeshDict; }
set             none;
coordinateSystem global;
globalCoeffs { tan1 (1 0 0); tan2 (0 1 0); }
directions      ( tan1 tan2 normal );
useHexTopology  true;
geometricCut    false;
writeMesh       false;
"""
TAIL = 100
STEADY_TOL = 1.0e-9
RESID_TOL = 1.0e-8
_TIME = re.compile(r"^Time = (\d+)$", re.M)
_MINMAX = re.compile(r"^Min/max T:(\S+?) (\S+)$", re.M)
_RESID = re.compile(r"Solving for (\w+), Initial residual = (\S+?),", re.M)


class AccuracyError(RuntimeError):
    """A measurement that cannot be trusted, rather than a number that can be reported."""


# ----------------------------------------------------------------------- the image ----
def foam(case: Path, command: str, log: Path) -> None:
    argv = ["docker", "run", "--rm", "--shm-size=2g",
            "-u", f"{Path.home().stat().st_uid}:{Path.home().stat().st_gid}",
            "-v", f"{case.resolve()}:/case", "-w", "/case", "--entrypoint", "bash",
            IMAGE, "-lc", f"source {BASHRC}; {command}"]
    with log.open("w") as fh:
        rc = subprocess.run(argv, stdout=fh, stderr=subprocess.STDOUT, check=False).returncode
    if rc != 0:
        raise AccuracyError(f"`{command}` exited {rc}; see {log}")


def solve(case: Path, iterations: int) -> None:
    cd = case / "system" / "controlDict"
    text = re.sub(r"^endTime         .*$", f"endTime         {iterations};", cd.read_text(), flags=re.M)
    cd.write_text(re.sub(r"^writeInterval   .*$", f"writeInterval   {iterations};", text, flags=re.M))
    foam(case, "chtMultiRegionSimpleFoam", case / "log.solve")


# ------------------------------------------------------------------- the reference ----
def build_grid(out: Path, levels: int, iterations: int) -> dict:
    """One grid of the sequence: the control's own mesh with every cell split `levels` times."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(sl.ARCHIVE / "constant", out / "constant")
    for region in ("fluid", "solid", "chip"):
        shutil.rmtree(out / "constant" / region, ignore_errors=True)   # the split rebuilds these
    shutil.copytree(sl.ARCHIVE / "system", out / "system")
    (out / "system" / "refineMeshDict").write_text(REFINE_DICT)
    # ASCII BEFORE any utility runs. The archive's controlDict says binary and a binary polyMesh
    # is unreadable to face_quality, so the split would hand back a mesh nothing here can measure.
    cd = out / "system" / "controlDict"
    cd.write_text(cd.read_text().replace("writeFormat     binary;", "writeFormat     ascii;")
                  .replace("writePrecision  8;", "writePrecision  17;"))
    for i in range(levels):
        foam(out, "refineMesh -overwrite -all -dict system/refineMeshDict",
             out / f"log.refineMesh.uniform.{i + 1}")
    foam(out, "splitMeshRegions -cellZonesOnly -overwrite", out / "log.splitMeshRegions")
    # The control makes its ports AFTER the split and both sources are geometric (patchToFace then
    # boxToFace), so the same dicts select the same faces on a refined mesh.
    foam(out, "topoSet -region fluid -constant", out / "log.topoSet.ports")
    foam(out, "createPatch -region fluid -overwrite", out / "log.createPatch.ports")
    found = sl.read_regions(out)
    spec = sl.spec_for(found, iterations, 1)
    import cht
    cht.write_case(out, spec, found[cht.FLUID], {r: found[r] for r in found if r != cht.FLUID})
    for rel in sl.FROM_ARCHIVE:
        (out / rel).write_text((sl.ARCHIVE / rel).read_text(errors="replace").replace("\r", ""))
    cd.write_text(cd.read_text().replace("writeFormat     binary;", "writeFormat     ascii;")
                  .replace("writePrecision  8;", "writePrecision  17;"))
    shutil.rmtree(out / "constant" / "polyMesh", ignore_errors=True)
    # splitMeshRegions leaves cellToRegion behind, written before the ports existed, so it has no
    # patchField for them and decomposePar FOAM-FATALs on it. The solver never reads it.
    for stale in list(out.glob("0/cellToRegion")) + list(out.glob("0/*/cellToRegion")):
        stale.unlink()
    return {"levels": levels, "conformality": sl.conformality(out)}


# ----------------------------------------------------------------------- the arms ----
class Arms:
    """One mechanism on one mesh, and what each rung of it really changes."""

    def __init__(self, base: Path, mode: str):
        self.base, self.mode = base, mode
        self.m = fq.read_polymesh(base / "constant/solid/polyMesh")
        self.u = DIRECTION[mode]
        fC, fA = fq._face_geometry(self.m.points, self.m.face_flat, self.m.face_off)
        _, _, cV = fq._cell_geometry(fC, fA, self.m.owner, self.m.neighbour, self.m.n_cells)
        self.fC0, self.fA0, self.min_vol0 = fC, fA, float(cV.min())
        self.free = sl.movable(self.m, cV)
        patch = {p.name: p for p in self.m.patches}[ITF]
        self.ids = np.arange(patch.start, patch.start + patch.n)
        self.area = np.linalg.norm(fA[self.ids], axis=1)
        self.med_area = float(np.median(self.area))
        self.dn0 = self.at(0.0)[1]["_dn"]

    def at(self, offset: float) -> tuple[np.ndarray, dict]:
        m, ids = self.m, self.ids
        pts = m.points.copy()
        pts[self.free] += self.u * offset
        fC, fA = fq._face_geometry(pts, m.face_flat, m.face_off)
        cC, _, cV = fq._cell_geometry(fC, fA, m.owner, m.neighbour, m.n_cells)
        sk = fq._skewness(pts, m.face_flat, m.face_off, fC, fA, cC, m.owner, m.neighbour)
        a = np.linalg.norm(fA[ids], axis=1)
        nhat = fA[ids] / a[:, None]
        Cpf = fC[ids] - cC[m.owner[ids]]
        dn = np.einsum("ij,ij->i", nhat, Cpf)
        sv = Cpf - nhat * dn[:, None]
        lateral = np.linalg.norm(sv, axis=1)
        svhat = sv / (lateral[:, None] + 1.0e-300)
        half = np.empty(len(ids))
        for k, f in enumerate(ids):
            pv = pts[m.face_flat[m.face_off[f]:m.face_off[f + 1]]]
            half[k] = np.abs((pv - fC[f]) @ svhat[k]).max()
        floor = 0.4 * np.abs(dn)
        kmag = np.linalg.norm(nhat - Cpf * (1.0 / np.maximum(
            dn, 0.05 * np.linalg.norm(Cpf, axis=1)))[:, None], axis=1)
        s, over = sk[ids], sk[ids] > 4.0
        rel = self.area[over] / self.med_area
        worst = int(s.argmax())
        info = {
            "offset_um": offset * 1.0e6, "skew_max": float(s.max()),
            "n_over_4": int(over.sum()), "n_over_2": int((s > 2).sum()),
            "itf_area_over_4_pct": float(100 * self.area[over].sum() / self.area.sum()),
            "over4_area_over_median": [float(rel.min()), float(np.median(rel)), float(rel.max())]
            if rel.size else None,
            "over4_all_in_floor_branch": bool(over.sum() and (floor[over] >= half[over]).all()),
            "worst_L_um": float(lateral[worst] * 1e6), "worst_dn_um": float(dn[worst] * 1e6),
            "worst_L_over_dn": float(lateral[worst] / dn[worst]),
            "worst_half_extent_um": float(half[worst] * 1e6),
            "skew_minus_2p5_kmag_worst": float(s[worst] - 2.5 * kmag[worst]),
            "conductance_sum_A_over_dn": float((a / dn).sum()),
            "kmag_area_mean": float((kmag * a).sum() / a.sum()),
            "internal_skew_max": float(sk[:len(m.neighbour)].max()),
            "min_vol": float(cV.min()), "total_vol": float(cV.sum()),
            "itf_centre_shift_m": float(np.abs(fC[ids] - self.fC0[ids]).max()),
            "itf_area_shift_m2": float(np.abs(fA[ids] - self.fA0[ids]).max()),
            "_dn": dn,
        }
        if getattr(self, "dn0", None) is not None:
            rc = np.abs(self.dn0 / dn - 1.0)
            info["deltaCoeffs_rel_change_max"] = float(rc.max())
        return pts, info

    def reach(self, hi: float = 4.0e-4) -> float:
        """The largest offset that leaves the smallest cell volume exactly where it was."""
        lo = 0.0
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if self.at(mid)[1]["min_vol"] >= self.min_vol0:
                lo = mid
            else:
                hi = mid
        return lo

    def offset_for(self, target: float, ceiling: float) -> float | None:
        if self.at(ceiling)[1]["skew_max"] < target:
            return None
        lo, hi = 0.0, ceiling
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if self.at(mid)[1]["skew_max"] < target:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)


# ------------------------------------------------------------------- reading a run ----
def _rows(path: Path) -> list[list[str]]:
    return [ln.split() for ln in path.read_text().splitlines()
            if ln.strip() and not ln.startswith("#")]


def _series(path: Path, col: int, end: int) -> np.ndarray:
    """The series for THIS run. A case solved twice leaves the earlier file in place and writes
    the new one as `<name>_0.dat`, so picking by name reads a stale artifact; the one that counts
    is the one whose last Time is the run's endTime, newest first if two qualify."""
    hits = []
    for c in sorted(path.parent.glob(f"{path.stem}*{path.suffix}")):
        r = _rows(c)
        if r and int(float(r[-1][0])) == end:
            hits.append((c, r))
    if not hits:
        raise AccuracyError(f"{path.parent}: no series ends at endTime={end}")
    hits.sort(key=lambda cr: cr[0].stat().st_mtime)
    return np.array([float(r[col]) for r in hits[-1][1]])


def read_case(case: Path) -> dict:
    """The customer quantities, and the evidence that the run reached a steady state."""
    log = (case / "log.solve").read_text(errors="replace")
    times = [int(m.group(1)) for m in _TIME.finditer(log)]
    end = int(re.search(r"^endTime\s+(\d+);", (case / "system/controlDict").read_text(), re.M).group(1))
    mm = [(float(a), float(b)) for a, b in _MINMAX.findall(log)]
    if len(times) == 0 or len(mm) // len(times) != 3:
        raise AccuracyError(f"{case}: cannot pair Min/max T with timesteps")
    fluid, chip, solid = np.array(mm[0::3]), np.array(mm[1::3]), np.array(mm[2::3])
    tail = min(TAIL, len(times) - 1)
    drift = {"chip": float(np.ptp(chip[-tail:, 1])), "solid": float(np.ptp(solid[-tail:, 1])),
             "fluid": float(np.ptp(fluid[-tail:, 1]))}
    # rsplit on "\nTime = ": "ExecutionTime = " also contains "Time = " and splitting on the bare
    # string lands past every residual in the step.
    resid = [float(v) for _, v in _RESID.findall(log.rsplit("\nTime = ", 1)[-1])]
    steady = bool(resid) and max(drift.values()) < STEADY_TOL and max(resid) < RESID_TOL
    pp = case / "postProcessing/fluid"
    # weightedSum(T) with weight phi, so the BULK temperature is that over sum(phi).
    t_in = _series(pp / "inletBulkT/0/surfaceFieldValue.dat", 2, end) / \
        _series(pp / "inletFlow/0/surfaceFieldValue.dat", 2, end)
    t_out = _series(pp / "outletBulkT/0/surfaceFieldValue.dat", 2, end) / \
        _series(pp / "outletFlow/0/surfaceFieldValue.dat", 2, end)
    m = fq.read_polymesh(case / "constant/solid/polyMesh")
    fC, fA = fq._face_geometry(m.points, m.face_flat, m.face_off)
    patch = {p.name: p for p in m.patches}[ITF]
    ids = np.arange(patch.start, patch.start + patch.n)
    area = np.linalg.norm(fA[ids], axis=1)
    cells, volume = 0, 0.0
    for d in sorted((case / "constant").iterdir()):
        if d.is_dir() and (d / "polyMesh" / "boundary").is_file():
            mm2 = fq.read_polymesh(d / "polyMesh")
            f2, a2 = fq._face_geometry(mm2.points, mm2.face_flat, mm2.face_off)
            _, _, v2 = fq._cell_geometry(f2, a2, mm2.owner, mm2.neighbour, mm2.n_cells)
            cells += mm2.n_cells
            volume += float(v2.sum())
    return {"case": case.name, "endTime": end, "timesteps": len(times), "cells": cells,
            "volume_m3": volume, "h_m": (volume / cells) ** (1.0 / 3.0),
            "steady": steady, "capped": not steady, "tail_drift_K": drift,
            "final_initial_residual_max": max(resid) if resid else None,
            "chip_peak_T": float(chip[-1, 1]), "solid_peak_T": float(solid[-1, 1]),
            "coolant_rise_K": float(t_out[-1] - t_in[-1]),
            "itf_faces": int(patch.n), "itf_area_m2": float(area.sum())}


# --------------------------------------------------------------------------- driving ----
def reference(cases: dict[str, dict], quantity: str) -> cv.Convergence:
    grids = [cv.Grid(label=k, cells=v["cells"], h=v["h_m"], value=v[quantity],
                     converged=v["steady"]) for k, v in cases.items()]
    return cv.analyse(quantity, grids)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("workspace")
    p.add_argument("--levels", type=int, default=2, help="refinements above the control")
    p.add_argument("--iterations", type=int, default=3000)
    p.add_argument("--fine-iterations", type=int, default=6000,
                   help="the finest grid needs about twice the steps per refinement")
    p.add_argument("--skip-grids", action="store_true", help="reuse grids already in the workspace")
    a = p.parse_args(argv[1:])
    ws = Path(a.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    report: dict = {"grids": {}, "arms": {}}

    for level in range(a.levels + 1):
        case = ws / f"g{level}"
        iters = a.fine_iterations if level == a.levels else a.iterations
        if not a.skip_grids or not case.exists():
            report["grids"][case.name] = build_grid(case, level, iters)
            solve(case, iters)
        got = read_case(case)
        report["grids"].setdefault(case.name, {}).update(got)
        print(f"{case.name}: {got['cells']:,} cells, h {got['h_m']:.6e} m, "
              f"steady {got['steady']}, interface {got['itf_faces']} faces "
              f"{got['itf_area_m2']:.15e} m2")
        if got["capped"]:
            raise AccuracyError(f"{case.name} reached endTime without a steady state - CAPPED, "
                                f"drift {got['tail_drift_K']}; a timeout is not a measurement")

    base = ws / "g0"
    for mode, targets in RUNGS.items():
        arms = Arms(base, mode)
        ceiling = arms.reach()
        print(f"\nmode {mode}: {int(arms.free.sum())} of {len(arms.m.points)} points move; "
              f"reach {ceiling * 1e6:.3f} um -> skew {arms.at(ceiling)[1]['skew_max']:.4f}")
        for target in targets:
            name = f"{mode}_{target:g}".replace(".", "p")
            offset = arms.offset_for(target, ceiling)
            if offset is None:
                report["arms"][name] = {"unreachable": True, "target": target}
                print(f"  {name}: UNREACHABLE without inverting a cell")
                continue
            pts, info = arms.at(offset)
            info.pop("_dn")
            info["target"] = target
            info["conformality"] = sl.build_arm(base, ws / name, pts)
            solve(ws / name, a.iterations)
            info.update(read_case(ws / name))
            report["arms"][name] = info
            print(f"  {name}: skew {info['skew_max']:7.4f}  n>4 {info['n_over_4']:4d}  "
                  f"floor-branch {info['over4_all_in_floor_branch']}  "
                  f"area>4 {info['itf_area_over_4_pct']:.5f}%  "
                  f"chip peak {info['chip_peak_T']:.9f} K  steady {info['steady']}")

    print("")
    for quantity in ("chip_peak_T", "coolant_rise_K"):
        c = reference(report["grids"], quantity)
        report[f"reference_{quantity}"] = {
            "order": c.order, "extrapolated": c.extrapolated, "gci": c.gci,
            "behaviour": c.behaviour, "problems": c.problems}
        print(c.summary())
        if c.extrapolated is not None:
            err = report["grids"]["g0"][quantity] - c.extrapolated
            print(f"   the baseline mesh is itself wrong by {err:+.6g}; "
                  f"reference uncertainty +-{abs(c.fine.value) * c.gci:.6g}")
            for name, info in report["arms"].items():
                if "unreachable" in info:
                    continue
                shift = info[quantity] - report["grids"]["g0"][quantity]
                print(f"   {name:>16}  skew {info['skew_max']:7.4f}  shift {shift:+.6g}  "
                      f"= {abs(shift / err):.3f} of the baseline's own error")
    (ws / "accuracy.json").write_text(json.dumps(report, indent=1, default=str))
    print(f"\nwrote {ws / 'accuracy.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
