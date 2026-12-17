#!/usr/bin/env python3
"""Rebuild the 12,240 cell conjugate control and ladder its INTERFACE skewness.

Two jobs, and the first one matters more than the second.

**Rebuild.** The control at `/home/rehaan/bodyfit_dx/arc/ev/wincht` was archived with `constant/`,
`system/` and thirty logs and WITHOUT a single field directory, so the case that the acceptance
test is written against could not be re-solved at all. The fields are not guessed here: the spec is
reconstructed from the mesh and from `docs/semiconductor/ACCEPTANCE.md`, `cht.write_case` writes the
case, and every file it writes that the archive also carries is DIFFED against the archive. Eleven
come back byte identical, which is what says the spec is right. The four `fvSolution` files are then
restored from the archive, because `cht.fv_solution` has gained GAMG tuning and swapped the solids'
PCG/DIC for GAMG since the control was run, and the recorded log shows `DICPCG: Solving for h`.

**Ladder.** checkMesh measures a BOUNDARY face's skewness from the owner cell centre alone, as
`|sv| / max(fd, 0.4*|d|)`, where `sv` is the lateral offset of the owner centroid from the face
centre and `d` its wall-normal offset. On a conjugate interface that is a one-sided reading of a
two-sided face, and the gate refuses a mesh on it. To price what it refuses, the owner cells behind
the interface are displaced while the interface itself is held still.

THE DISPLACED SET IS THE POINT. A point is moved only if it is (a) on no boundary face of the solid
and (b) surrounded entirely by coarse cells. (a) holds every boundary face of every patch exactly
where it was, so the interface is bit identical and stays conformal, and (b) keeps the displacement
out of the 9 um fine cells, which a 10 um offset inverts. What is left changes is the coarse cells
behind the wall and nothing else: min and total cell volume, aspect ratio and the face areas all
come back unchanged, and the internal skewness stays under its own bar of 4.

Two mechanisms, because the ratio has two terms and they are not the same experiment:

* `--mode lateral` grows `|sv|` with `|d|` pinned at 50.000 um. This is the delivered plate's own
  mechanism: its refused faces read 341.56 um of lateral offset against 208.8 um of normal distance,
  a ratio of 1.636, and the 4.1 rung here sits at 82.0/50.0 = 1.640. It reaches 6.27 before a cell
  inverts, which covers the 4-to-5 range the decision is about and not the untuned arm.
* `--mode normal` shrinks `|d|` with `|sv|` pinned at 62.894 um. It reaches 13.5, so it is the only
  way to put the untuned arm on the ladder, and it is NOT the delivered mechanism: a shorter normal
  distance raises the wall's own `deltaCoeffs`, so it changes the answer as well as the metric.

Report both or neither. Agreeing across two mechanisms is most of what makes the reading a reading.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cht

from meshpipeline.render import face_quality as fq

#: The archived control. `constant/` and `system/` only - there is no `0/` to copy.
ARCHIVE = Path("/home/rehaan/bodyfit_dx/arc/ev/wincht")
#: A cell this size or larger is COARSE. The control has exactly two volumes, 9.040308e-14 and
#: 1.350179e-12, so any cut between them picks the same 490 points; this one is not a tuning knob.
COARSE_VOL = 1.0e-12
#: `cht.fv_solution` has moved on since the control ran. These come from the archive instead.
FROM_ARCHIVE = ("system/fvSolution", "system/fluid/fvSolution",
                "system/solid/fvSolution", "system/chip/fvSolution")
MATERIALS = {"solid": cht.COPPER, "chip": cht.SILICON}
INTERFACE = "solid_to_fluid"
BASHRC = "/usr/lib/openfoam/openfoam2412/etc/bashrc"
_POINTS_HEAD = re.compile(rb"^(.*?object\s+points;\s*\}\s*)", re.S)


class LadderError(RuntimeError):
    """The rebuild or the perturbation cannot be trusted."""


# --------------------------------------------------------------------- rebuilding ----
def read_regions(case: Path) -> dict[str, list[str]]:
    """Region name to patch names, read off the meshes rather than off a list of what they
    were supposed to be."""
    found = {}
    for d in sorted((case / "constant").iterdir()):
        if d.is_dir() and (d / "polyMesh" / "boundary").is_file():
            found[d.name] = [p.name for p in fq.read_polymesh(d / "polyMesh").patches]
    return found


#: The control's heat, in watts, as ACCEPTANCE.md measured it going in through the die's face.
CONTROL_WATTS = 2.028


def spec_for(found: dict[str, list[str]], iterations: int, cores: int) -> cht.SolveSpec:
    """The control's own driving, from ACCEPTANCE.md: 1.0 m/s in at `inlet` on zmin, 2.028 W
    into `chip/domain_box`, coolant in at 300 K.

    THE WATTS ARE THE SAME RUN, stated the way `mode power` takes it. ACCEPTANCE.md records the
    control at 100 W/cm2 and the heat it measured going in through the die's face at **2.028 W**,
    so that is this number: 1e6 W/m2 over the 2.028e-6 m2 that mesh gave the face. Fixing it as
    watts is the point of the ladder - every rung now receives the same heat, where a flux gave
    each rung its own staircased area times q and so a different Q to be scored against.
    """
    solids = tuple(cht.Solid(r, MATERIALS[r])
                   for r in sorted(r for r in found if r != cht.FLUID))
    return cht.SolveSpec(
        inlet="inlet", outlet="outlet", inlet_axis="zmin",
        heated_face="domain_box", heated_region="chip",
        inlet_velocity=1.0, heat_power=CONTROL_WATTS, iterations=iterations, cores=cores,
        solids=solids, region_patches=tuple((r, tuple(found[r])) for r in sorted(found)))


def rebuild(workspace: Path, iterations: int, cores: int) -> dict:
    """Write the control's fields back, and diff everything else against the archive."""
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    shutil.copytree(ARCHIVE / "constant", workspace / "constant")
    # The root `constant/polyMesh` is the PRE-SPLIT mesh. chtMultiRegionSimpleFoam never reads it
    # and a later checkMesh or subset can, so it does not travel with the rebuild.
    shutil.rmtree(workspace / "constant" / "polyMesh", ignore_errors=True)
    found = read_regions(workspace)
    spec = spec_for(found, iterations, cores)
    written = cht.write_case(workspace, spec, found[cht.FLUID],
                             {r: found[r] for r in found if r != cht.FLUID})
    same, missing, differ = [], [], {}
    for rel in written:
        archived = ARCHIVE / rel
        if not archived.exists():
            missing.append(rel)
            continue
        a = archived.read_text(errors="replace").replace("\r", "")
        b = (workspace / rel).read_text()
        if a == b:
            same.append(rel)
        else:
            differ[rel] = list(difflib.unified_diff(
                a.splitlines(), b.splitlines(), "archive", "rebuilt", lineterm="", n=0))
    for rel in FROM_ARCHIVE:
        if (ARCHIVE / rel).exists():
            (workspace / rel).write_text(
                (ARCHIVE / rel).read_text(errors="replace").replace("\r", ""))
    # ASCII fields, so the balance can be read out of them without reconstructPar. Nothing in the
    # discretisation sees the write format, and with one chunk there is no restart to round trip.
    cd = workspace / "system" / "controlDict"
    cd.write_text(cd.read_text().replace("writeFormat     binary;", "writeFormat     ascii;"))
    if len(same) < 11:
        raise LadderError(
            f"only {len(same)} of the rebuilt files match the archive byte for byte, and the "
            f"recorded rebuild matches 11. The spec no longer describes this case: {sorted(differ)}")
    return {"identical": same, "fields_written": missing, "differs": differ}


# -------------------------------------------------------------------- perturbation ----
def geometry(mesh) -> tuple:
    fC, fA = fq._face_geometry(mesh.points, mesh.face_flat, mesh.face_off)
    cC, _, cV = fq._cell_geometry(fC, fA, mesh.owner, mesh.neighbour, mesh.n_cells)
    sk = fq._skewness(mesh.points, mesh.face_flat, mesh.face_off, fC, fA, cC,
                      mesh.owner, mesh.neighbour)
    return fC, fA, cC, cV, sk


def movable(mesh, cell_volumes: np.ndarray) -> np.ndarray:
    """Interior points every one of whose incident cells is coarse."""
    on_boundary = np.zeros(len(mesh.points), bool)
    for p in mesh.patches:
        if p.n:
            e0, e1 = mesh.face_off[p.start], mesh.face_off[p.start + p.n]
            on_boundary[mesh.face_flat[e0:e1]] = True
    smallest = np.full(len(mesh.points), np.inf)
    n_internal = len(mesh.neighbour)
    for f in range(mesh.n_faces):
        v = mesh.face_flat[mesh.face_off[f]:mesh.face_off[f + 1]]
        smallest[v] = np.minimum(smallest[v], cell_volumes[mesh.owner[f]])
        if f < n_internal:
            smallest[v] = np.minimum(smallest[v], cell_volumes[mesh.neighbour[f]])
    return (~on_boundary) & (smallest > COARSE_VOL)


class Ladder:
    """One solid mesh, one displacement direction, and the skewness it can be taken to."""

    #: lateral grows |sv| and holds |d|; normal shrinks |d| and holds |sv|.
    DIRECTION = {"lateral": np.array([-1.0, 0.0, 0.0]),
                 "normal": np.array([0.0, 1.0, 0.0])}

    def __init__(self, polymesh: Path, mode: str):
        self.mesh = fq.read_polymesh(polymesh)
        self.unit = self.DIRECTION[mode]
        fC, fA, _, cV, _ = geometry(self.mesh)
        self.fC0, self.fA0, self.min_vol0 = fC, fA, float(cV.min())
        self.free = movable(self.mesh, cV)
        patch = {p.name: p for p in self.mesh.patches}[INTERFACE]
        self.ids = np.arange(patch.start, patch.start + patch.n)
        self.area = np.linalg.norm(fA[self.ids], axis=1)

    def at(self, offset: float) -> tuple[np.ndarray, dict]:
        points = self.mesh.points.copy()
        points[self.free] += self.unit * offset
        m = self.mesh
        fC, fA = fq._face_geometry(points, m.face_flat, m.face_off)
        cC, _, cV = fq._cell_geometry(fC, fA, m.owner, m.neighbour, m.n_cells)
        sk = fq._skewness(points, m.face_flat, m.face_off, fC, fA, cC, m.owner, m.neighbour)
        s, ids = sk[self.ids], self.ids
        nhat = fA[ids] / np.linalg.norm(fA[ids], axis=1)[:, None]
        offset_vec = fC[ids] - cC[m.owner[ids]]
        normal = np.einsum("ij,ij->i", nhat, offset_vec)
        lateral = np.linalg.norm(offset_vec - nhat * normal[:, None], axis=1)
        worst = int(s.argmax())
        return points, {
            "offset_um": offset * 1e6, "max": float(s.max()), "mean": float(s.mean()),
            "n_over_4": int((s > 4).sum()), "n_over_2": int((s > 2).sum()),
            "area_over_2_pct": float(100 * self.area[s > 2].sum() / self.area.sum()),
            "area_over_4_pct": float(100 * self.area[s > 4].sum() / self.area.sum()),
            "internal_max": float(sk[:len(m.neighbour)].max()),
            "min_vol": float(cV.min()), "total_vol": float(cV.sum()),
            "lateral_um": float(lateral[worst] * 1e6),
            "normal_um": float(abs(normal[worst]) * 1e6),
            "interface_centre_shift": float(np.abs(fC[ids] - self.fC0[ids]).max()),
            "interface_area_shift": float(np.abs(fA[ids] - self.fA0[ids]).max())}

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

    def solve_for(self, target: float, ceiling: float) -> float | None:
        if self.at(ceiling)[1]["max"] < target:
            return None
        lo, hi = 0.0, ceiling
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if self.at(mid)[1]["max"] < target:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)


def write_points(source: Path, destination: Path, points: np.ndarray) -> None:
    """Full `repr` per ordinate, which round trips an IEEE double exactly, so a point this pass
    did not move keeps its VALUE even though the text is reformatted."""
    head = _POINTS_HEAD.match(source.read_bytes())
    if not head:
        raise LadderError(f"{source} has no FoamFile header")
    body = ["", str(len(points)), "("]
    body += [f"({p[0]!r} {p[1]!r} {p[2]!r})" for p in points]
    destination.write_text(head.group(1).decode() + "\n" + "\n".join(body + [")", ""]))
    back = fq._read_points(destination)
    if not np.array_equal(back, points):
        raise LadderError(f"{destination} did not round trip bit for bit")


def conformality(case: Path) -> dict:
    """Every interface, from both sides: face count, the bijection, and how far a face centre on
    one side is from its partner on the other."""
    read = {r: fq.read_polymesh(case / "constant" / r / "polyMesh")
            for r in ("fluid", "solid", "chip")}
    centres = {r: fq._face_geometry(m.points, m.face_flat, m.face_off) for r, m in read.items()}
    out = {}
    for here, there in (("fluid", "solid"), ("solid", "chip")):
        a, b = f"{here}_to_{there}", f"{there}_to_{here}"
        pa = {p.name: p for p in read[here].patches}[a]
        pb = {p.name: p for p in read[there].patches}[b]
        if pa.n != pb.n:
            raise LadderError(f"{a} has {pa.n} faces and {b} has {pb.n}")
        A = centres[here][0][pa.start:pa.start + pa.n]
        B = centres[there][0][pb.start:pb.start + pb.n]
        gap = np.linalg.norm(A[:, None, :] - B[None, :, :], axis=2)
        nearest = gap.argmin(axis=1)
        areas_a = np.linalg.norm(centres[here][1][pa.start:pa.start + pa.n], axis=1)
        areas_b = np.linalg.norm(centres[there][1][pb.start:pb.start + pb.n], axis=1)[nearest]
        out[f"{a}|{b}"] = {
            "faces": pa.n, "bijective": bool(len(set(nearest.tolist())) == pa.n),
            "max_centre_gap_m": float(gap.min(axis=1).max()),
            "max_area_gap_m2": float(np.abs(areas_a - areas_b).max())}
    return out


def build_arm(base: Path, arm: Path, points: np.ndarray) -> dict:
    if arm.exists():
        shutil.rmtree(arm)
    shutil.copytree(base, arm, ignore=shutil.ignore_patterns(
        "log.*", "postProcessing", "processor*", "[1-9]*"))
    write_points(base / "constant/solid/polyMesh/points",
                 arm / "constant/solid/polyMesh/points", points)
    return conformality(arm)


# ------------------------------------------------------------------------ the image ----
def foam(case: Path, command: str, image: str, log: Path) -> int:
    argv = ["docker", "run", "--rm", "--shm-size=2g",
            "-u", f"{Path.home().stat().st_uid}:{Path.home().stat().st_gid}",
            "-v", f"{case.resolve()}:/case", "-w", "/case", "--entrypoint", "bash",
            image, "-lc", f"source {BASHRC}; {command}"]
    with log.open("w") as fh:
        return subprocess.run(argv, stdout=fh, stderr=subprocess.STDOUT, check=False).returncode


def run_case(case: Path, image: str) -> dict:
    """checkMesh on every region, then the solve. `-allGeometry` is NOT passed: it FOAM-FATALs on
    a split mesh, which is every mesh this script makes."""
    out = {}
    for region in ("fluid", "solid", "chip"):
        log = case / f"log.checkMesh.{region}"
        rc = foam(case, f"checkMesh -region {region} -constant", image, log)
        text = log.read_text(errors="replace")
        skew = re.search(r"Max skewness = (\S+?)[, ]", text)
        out[region] = {"rc": rc, "max_skewness": skew.group(1) if skew else None,
                       "verdict": "Mesh OK." if "\nMesh OK." in text else "FAILED"}
    out["solve_rc"] = foam(case, "chtMultiRegionSimpleFoam", image, case / "log.solve")
    return out


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("workspace")
    p.add_argument("--mode", choices=sorted(Ladder.DIRECTION), default="lateral")
    p.add_argument("--targets", default="4.1,5.0",
                   help="interface max skewness per rung; a rung the mode cannot reach without "
                        "inverting a cell is reported as unreachable, never approximated")
    p.add_argument("--iterations", type=int, default=500)
    p.add_argument("--cores", type=int, default=1)
    p.add_argument("--image", default="", help="the mesh image to solve in; empty writes the "
                                               "cases, measures them and stops")
    a = p.parse_args(argv[1:])
    ws = Path(a.workspace)
    base = ws / "base"
    report = {"rebuild": rebuild(base, a.iterations, a.cores), "arms": {}}
    print(f"rebuilt {base}: {len(report['rebuild']['identical'])} files byte identical to the "
          f"archive, {len(report['rebuild']['fields_written'])} fields written")
    print(f"base conformality: {json.dumps(conformality(base))}")

    ladder = Ladder(base / "constant/solid/polyMesh", a.mode)
    ceiling = ladder.reach()
    _, zero = ladder.at(0.0)
    report["arms"]["base"] = zero
    print(f"\nmode {a.mode}: {int(ladder.free.sum())} of {len(ladder.mesh.points)} points move; "
          f"largest offset before a cell inverts {ceiling * 1e6:.3f} um, which reaches "
          f"{ladder.at(ceiling)[1]['max']:.4f}")
    head = ("arm", "offset um", "max skew", ">4", ">2", "area>2 %", "internal",
            "|sv| um", "|d| um", "min vol")
    print(" ".join(f"{h:>10}" for h in head))

    def show(name: str, r: dict) -> None:
        print(f"{name:>10} {r['offset_um']:10.3f} {r['max']:10.4f} {r['n_over_4']:>10} "
              f"{r['n_over_2']:>10} {r['area_over_2_pct']:10.4f} {r['internal_max']:10.4f} "
              f"{r['lateral_um']:10.3f} {r['normal_um']:10.3f} {r['min_vol']:10.4e}")

    show("base", zero)
    for target in [float(t) for t in a.targets.split(",")]:
        name = f"{a.mode[0]}{target:g}".replace(".", "")
        offset = ladder.solve_for(target, ceiling)
        if offset is None:
            print(f"{name:>10}   UNREACHABLE without inverting a cell "
                  f"(this mode stops at {ladder.at(ceiling)[1]['max']:.4f})")
            report["arms"][name] = {"unreachable": target}
            continue
        points, r = ladder.at(offset)
        if r["interface_centre_shift"] or r["interface_area_shift"]:
            raise LadderError(f"{name} moved the interface: centres by "
                              f"{r['interface_centre_shift']:.3e} m")
        if r["min_vol"] < ladder.min_vol0:
            raise LadderError(f"{name} shrank the smallest cell")
        r["conformality"] = build_arm(base, ws / name, points)
        if a.image:
            r["run"] = run_case(ws / name, a.image)
        report["arms"][name] = r
        show(name, r)
    if a.image:
        report["arms"]["base"]["run"] = run_case(base, a.image)
    (ws / f"ladder_{a.mode}.json").write_text(json.dumps(report, indent=1))
    print(f"\nwrote {ws / f'ladder_{a.mode}.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
