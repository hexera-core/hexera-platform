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

THE BAR IS NOT CONSERVATIVE, AND THAT IS NOW MEASURED RATHER THAN HEDGED. This paragraph used to
say "It does not show the bar is un-conservative ... a bounded negative over one family of
perturbations, not a proof that none exists". That sentence is REFUTED and was false when it was
written: the arm it cites was then SOLVED. `pass_dy20` (uniform +y 20 um, interface max skewness
3.930852, /home/rehaan/cust/acc/pass_dy20) is `Mesh OK` on all three regions with ZERO failing
checks, and it moves peak chip temperature -160.082 mK - 16.4x the 9.786 mK of the arm the bar
REFUSES, 110.7% of the mesh's own 144.609 mK error and 3.5x the reference band. A bar that refuses
9.8 mK and passes 160.1 mK is not conservative in either direction; it is uncorrelated.

AND THE REPLACEMENT DOES NOT SURVIVE THE ONE PAIR EITHER - see `conductance_forms`. The interface's
discrete wall conductance `sum(A_f/d_n_f)` tracks the damage on these arms far better than skewness
does, but four of the five forms it can be put in put q10 79.32x to 983.19x FURTHER from its
reference than pass_dy20, because the body-fitted wall is in a different PLACE from the lattice's
wall and the lattice is therefore not a valid reference for it. The fifth ranks the pair right by
1.54x and misorders q10 against three arms. The numbers are in `conductance_forms`' own docstring;
nothing here should be wired into a gate on the strength of them.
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


# ------------------------------------------------------------- the conductance forms ----
def area_populations(areas, *, gap: float = 1.0e-6) -> list[float]:
    """The distinct face-area POPULATIONS of one patch, each over the median, smallest first.

    A patch's area spread is a property of the patch, so it is reported as one list and never as a
    per-arm statistic. See `Arms.area_over_median` for the field this replaces and why that field
    could not vary.

    CLUSTERED AND NOT ROUNDED. Rounding the normalised areas to nine decimals splits this control's
    median population in two - 1.000000000 and 1.000000001 - and reports THREE populations where
    there are two. Nominally equal faces are summed from the same vertices in opposite winding, so
    they differ in the last bits; a gap test groups them and a rounding boundary does not.
    """
    med = float(np.median(areas))
    if not np.isfinite(med) or med <= 0.0:
        raise AccuracyError("a patch whose median face area is not a positive number")
    rel = np.sort(np.asarray(areas, dtype=float) / med)
    groups: list[list[float]] = [[float(rel[0])]]
    for v in rel[1:]:
        if float(v) - groups[-1][-1] > gap:
            groups.append([])
        groups[-1].append(float(v))
    return [float(np.median(g)) for g in groups]


def interface_standoffs(polymesh: Path, patch: str) -> dict:
    """Per-face area, wall-normal standoff and owner-cell normal extent on one coupled patch.

    `d_n` is the quantity OpenFOAM's coupled wall boundary turns into `deltaCoeffs`: the normal
    projection of (face centre - owner cell centre). `h` is the owner cell's OWN extent along the
    same normal, read off that cell's own vertices rather than by walking to the opposite face. That
    walk is why: 384 of this control's 1,168 interface owner cells (32.8767%) carry 21 faces and not
    6, because graded refinement splits one side of each of their faces, and "the face sharing no
    vertex with this one" then lands on a sliver and reports `h` near zero. The vertex extent is
    exact for a box, exact for a box whose faces have been split, and finite for everything else.
    For any lattice cell `d_n == h/2` exactly, which is what makes `midcell` below read 0.
    """
    m = fq.read_polymesh(Path(polymesh))
    fC, fA = fq._face_geometry(m.points, m.face_flat, m.face_off)
    cC, _, _ = fq._cell_geometry(fC, fA, m.owner, m.neighbour, m.n_cells)
    p = {q.name: q for q in m.patches}.get(patch)
    if p is None:
        raise AccuracyError(f"no patch {patch!r} in {polymesh}")
    ids = np.arange(p.start, p.start + p.n)
    own = m.owner[ids]
    a = np.linalg.norm(fA[ids], axis=1)
    nhat = fA[ids] / a[:, None]
    dn = np.einsum("ij,ij->i", nhat, fC[ids] - cC[own])
    cnt = np.bincount(m.owner, minlength=m.n_cells) + np.bincount(m.neighbour, minlength=m.n_cells)
    off = np.zeros(m.n_cells + 1, dtype=np.int64)
    np.cumsum(cnt, out=off[1:])
    cur = off[:-1].copy()
    flat = np.empty(int(off[-1]), dtype=np.int64)
    for arr in (m.owner, m.neighbour):
        for c, f in zip(arr, np.arange(len(arr))):
            flat[cur[c]] = f
            cur[c] += 1
    h = np.empty(len(ids))
    for k, c in enumerate(own):
        pts = np.unique(np.concatenate([m.face_flat[m.face_off[g]:m.face_off[g + 1]]
                                        for g in flat[off[c]:off[c + 1]]]))
        proj = m.points[pts] @ nhat[k]
        h[k] = proj.max() - proj.min()
    if not (np.isfinite(dn).all() and (dn > 0).all() and (h > 0).all()):
        raise AccuracyError(f"{polymesh}:{patch} has a non-finite or non-positive standoff")
    return {"area": a, "dn": dn, "h": h, "centre": fC[ids], "faces": int(p.n)}


def conductance_forms(lattice: dict | None, built: dict) -> dict:
    """Every form of "the interface conductance, relative to the lattice", as percentages.

    WHY FIVE FORMS AND NOT ONE. `sum(A_f/d_n_f)` is the discrete wall conductance the coupled BC
    actually assembles, and on the 12,240-cell control's arms its relative change against the
    baseline is the best predictor of the damage there is: R2 0.9537 against interface skewness's
    0.6111 through the origin and 0.9607 against 0.7841 with an intercept, damage per unit spanning
    2.20x against skewness's 54.59x. Its through-origin fit on the eight arms predicts the
    out-of-sample `pass_dy20` at 160.197 mK against a measured 160.082 mK, 0.07% out. So the
    QUANTITY is right. What is wrong is the REFERENCE, and these five forms are the five ways to
    try to fix that, all measured:

                                              q10 solid  q10 fluid  pass_dy20  worst arm
      sum(A/dn) vs lattice                     -3.52385   -8.61254   +0.05563   +0.59101
      per unit area vs lattice                 -0.70565   -5.94299   +0.05563   +0.59101
      standoff at the built areas vs lattice   +1.42091   -4.41302   +0.05563   +0.59101
      area-weighted mean dn vs lattice         +0.06328   -2.94350   -4.52166  -16.42150
      mid-cell self-reference (no lattice)    +12.45866  +15.30495   +0.01557   +0.06302

    (q10 against pA, /home/rehaan/cust; pass_dy20 and the arms against g0, /home/rehaan/cust/acc.
    Both lattices, pA and g0, read exactly 0 in the self-referenced form, to 4.2e-14.)

    FOUR OF THE FIVE INVERT THE ONE PAIR A GATE HAS TO GET RIGHT, by 79.32x, 106.83x, 154.81x and
    983.19x on the worse of q10's two sides. The reason is not noise: the delivered body-fitted wall
    is 2.83822% SMALLER in area than the lattice staircase it replaced and its median wetted face
    sits 0.068 um from the CAD against the staircase's 3.057 um, so the lattice and the deliverable
    DISCRETISE DIFFERENT DOMAINS. That is the one confound the reference experiment was built to
    exclude - "all three grids and all the arms therefore discretise exactly the same domain" - and
    the q10/pA pair violates it by construction, because moving the wall onto the CAD is the whole
    product. The self-referenced form needs no lattice and still fails, worse than any: snapping
    legitimately pushes the owner centroid off mid-cell (area-weighted r = d_n/(h/2) 0.945757 on
    q10's solid side, down to 0.495160 on one face), which is what a body-fitted cell IS.

    THE FIFTH PASSES THE ACCEPTANCE TEST AND IS STILL NOT SHIPPED, and that is a judgement, written
    here as one rather than hidden in a number. A bar on the area-weighted mean standoff placed
    anywhere between q10's 2.94350% and pass_dy20's 4.52166% ADMITS q10 AND REFUSES pass_dy20, and
    it also sorts the other eight arms by cost. Four reasons it is not shipped anyway:

      1. IT IS NOT MONOTONE IN THE DAMAGE. q10's 2.94350% reads WORSE than lateral_4p1 (0.26196%,
         9.786 mK), lateral_5 (0.63288%, 22.817 mK) and lateral_6p27441 (1.56196%, 39.892 mK), while
         q10's own cost at its governing ratio is 9.786 mK - equal to the smallest of them. The bar
         lands in the gap for the same reason a stopped clock is right twice.
      2. 1.54x OF SEPARATION AGAINST 3.65x OF SCATTER. Damage per unit of this form spans 25.54 to
         93.26 mK per percent over the eight arms, so a mesh at the bar costs somewhere between
         75 and 274 mK and the pair sits inside that band. A bar inside the scatter is not a bound.
      3. ONE MEASUREMENT AND ONE INFERENCE. pass_dy20's 160.082 mK is a solve. q10's 9.786 mK is
         NOT: q10 has no inlet or outlet and has never been solved, so it is lateral_4p1's measured
         cost carried across by a matching `L/d_n`. A bar tuned on that pair is tuned on one number
         and one surrogate.
      4. IT IS NOT THE CONDUCTANCE, and the conductance is what the evidence is about. This form is
         the area-weighted ARITHMETIC mean of `d_n`; `sum(A_f/d_n_f)` is the reciprocal-weighted
         one the coupled BC assembles. On the arms it is slightly the worse predictor of the two -
         R2 0.9618 / 0.9259 / 0.9472 against the conductance's 0.9761 / 0.9537 / 0.9607, by
         through-origin uncentred, through-origin centred and with-intercept conventions - which is
         not disqualifying on its own and is said here so the gap is on the record either way.

    AND THE SIXTH WAY ROUND IT, THE ONE THAT PASSES THE ACCEPTANCE TEST CLEANLY, IS THE WORST OF
    ALL. Every form above is a MAGNITUDE. Take the conductance change WITH ITS SIGN instead - refuse
    an INCREASE above a bar, admit any decrease - and it separates every point there is: a bar at
    +0.05% admits lateral_4p1, lateral_5, lateral_6p27441 and BOTH of q10's sides, worst admitted
    cost 39.892 mK, and refuses all five normal arms and pass_dy20, cheapest refused 160.082 mK. A
    4.01x gap with the known pair the right way round, which is better than anything above. It is
    still not shippable, and the three reasons are measurements and not taste:

      1. THE ADMIT SIDE IS UNMEASURED BY CONSTRUCTION. All eight arms AND pass_dy20 - 9 of 9 solved
         points - moved the conductance UP, +0.002920% to +0.591012%. Not one conductance DECREASE
         was ever solved, so a bar that admits every decrease admits a half-line the experiment
         never visited, q10's -3.52385% and -8.61254% included.
      2. IT ADMITS q10 FOR A REASON ITS OWN FIT REFUTES. The through-origin fit predicts the
         out-of-sample pass_dy20 at -160.188 mK against a measured -160.082, 0.07% out, and the same
         fit prices q10's own conductance change at +10,147 mK on the solid side and +24,800 mK on
         the fluid - 1,037x and 2,534x its 9.786 mK, with the sign reversed, i.e. the chip 10 to 25
         K HOTTER. A gate cannot cite this fit to rank the arms and then ignore it on the one mesh
         it is built to admit.
      3. THE SIGN IS A PROPERTY OF STAIRCASES. 80.3% of q10's solid-side conductance change IS the
         area change (-2.83822% of -3.52385%): body-fitting removes the excess wetted area a
         staircase invents. So a one-sided bar admits q10 because the wall it replaced was a
         staircase, not because q10 is accurate, and it would admit a mesh whose wall conductance
         had collapsed by half on exactly the same reasoning.

    AND THE WIRING IT WOULD NEED HAS NOT BEEN EXERCISED. Every lattice-relative form needs the
    pre-snap mesh, which `snappyHexMesh -overwrite` destroys, so the chain would have to record the
    faceZone's standoffs before the snap. That change cannot be proved on a workstation: the route
    always dispatches its mesh to Cloud Run, so nothing local runs the stage that would write it.

    SO NOTHING HERE IS WIRED TO A GATE. `gates.INTERFACE_SKEW_BAR` says the same thing from the
    other side.

    `lattice` is None for the self-referenced form alone; every other form needs it.
    """
    out: dict = {"faces": built["faces"]}
    a, dn, h = built["area"], built["dn"], built["h"]
    cond = float((a / dn).sum())
    out["conductance"] = cond
    out["area_m2"] = float(a.sum())
    # THE ONE FORM THAT NEEDS NO SECOND MESH: what this mesh's own near-wall cells would present if
    # every owner centroid sat at mid-cell, which is the lattice's defining property at the wall.
    out["midcell_pct"] = 100.0 * (cond / float((a / (0.5 * h)).sum()) - 1.0)
    out["r_area_mean"] = float((dn / (0.5 * h) * a).sum() / a.sum())
    if lattice is None:
        return out
    if lattice["faces"] != built["faces"]:
        raise AccuracyError(f"the lattice has {lattice['faces']:,} interface faces and the built "
                            f"mesh {built['faces']:,}; these are not two tilings of one patch")
    from scipy.spatial import cKDTree
    # PAIRED BY FACE CENTRE AND NOT BY INDEX. The baffle recipe is topology-preserving, so index
    # order does happen to pair, but a claim that rests on index order is a claim about how
    # splitMeshRegions wrote its boundary file and not about the two meshes.
    _, j = cKDTree(lattice["centre"]).query(built["centre"], k=1)
    la, ldn = lattice["area"], lattice["dn"]
    cond_lat = float((la / ldn).sum())
    out["lattice_conductance"] = cond_lat
    out["conductance_pct"] = 100.0 * (cond / cond_lat - 1.0)
    out["per_area_pct"] = 100.0 * ((cond / a.sum()) / (cond_lat / la.sum()) - 1.0)
    out["standoff_at_built_areas_pct"] = 100.0 * (cond / float((a / ldn[j]).sum()) - 1.0)
    out["mean_standoff_pct"] = 100.0 * (((dn * a).sum() / a.sum())
                                        / ((ldn * la).sum() / la.sum()) - 1.0)
    out["area_pct"] = 100.0 * (a.sum() / la.sum() - 1.0)
    return out


#: Every form in `conductance_forms` that is a relative change against a lattice reference. Named
#: so a test can walk them without re-listing the keys a reader has to keep in step by hand.
LATTICE_RELATIVE_FORMS = ("conductance_pct", "per_area_pct", "standoff_at_built_areas_pct",
                          "mean_standoff_pct")

#: Above this many area populations the list is summarised instead of printed. A LATTICE interface
#: has a handful (this control 2, the delivered staircase 12); a SNAPPED one has as many as it has
#: faces (q10's 35,541 faces carry 22,667), and a per-arm field holding 22,667 numbers is not a
#: measurement anybody reads. The summary is keyed by a DIFFERENT NAME so the two shapes cannot be
#: mistaken for one another - which is the mistake the field this replaces was built on.
AREA_POPULATION_LIST_MAX = 16


def area_population_report(areas) -> dict:
    """`area_populations`, in a shape that stays readable on a snapped interface."""
    pops = area_populations(areas)
    if len(pops) <= AREA_POPULATION_LIST_MAX:
        return {"populations": len(pops), "over_median": pops}
    return {"populations": len(pops),
            "over_median_min_median_max": [pops[0], pops[len(pops) // 2], pops[-1]]}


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
        #: THE BASE INTERFACE'S OWN AREA POPULATIONS, reported ONCE because that is what they are.
        #: This replaces a per-arm `over4_area_over_median` triple that read 0.07827687 in all NINE
        #: arms, bit for bit, min == median == max. Two things made it unable to vary and neither
        #: was the arm: `self.area` is frozen at offset 0 here in `__init__` (the arms move only
        #: INTERIOR points, so the interface areas never change anyway, and `at()` recomputes `a`
        #: but that triple was built from `self.area`), and the over-4 set on this control is always
        #: the same single smallest-area population. The control's interface has exactly TWO
        #: distinct face-area populations - 784 of its 1,168 owner cells are hexahedra and 384 carry
        #: 21 faces - and the smaller population is 0.078276872 of the median, so the triple was
        #: printing that one structural ratio under a name that claims to describe the arm. What
        #: varies per arm is `itf_area_over_4_pct`, which is kept.
        self.area_over_median = area_population_report(self.area)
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
        worst = int(s.argmax())
        info = {
            "offset_um": offset * 1.0e6, "skew_max": float(s.max()),
            "n_over_4": int(over.sum()), "n_over_2": int((s > 2).sum()),
            "itf_area_over_4_pct": float(100 * self.area[over].sum() / self.area.sum()),
            "base_interface_area_over_median": self.area_over_median,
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


def forms_table(lattice_case: Path, built_case: Path, regions=(("solid", "solid_to_fluid"),
                                                               ("fluid", "fluid_to_solid"))) -> dict:
    """`conductance_forms` for one built mesh against its lattice, both sides, printed and returned.

    Pass the same path twice for a mesh with no lattice to compare against: only the self-referenced
    `midcell_pct` is then reported, because every other form needs a reference.
    """
    out: dict = {}
    same = Path(lattice_case).resolve() == Path(built_case).resolve()
    for region, patch in regions:
        built = interface_standoffs(Path(built_case) / "constant" / region / "polyMesh", patch)
        lat = None if same else interface_standoffs(
            Path(lattice_case) / "constant" / region / "polyMesh", patch)
        f = conductance_forms(lat, built)
        out[region] = f
        print(f"  {region:<6} {f['faces']:>9,} faces  midcell {f['midcell_pct']:+10.5f}%"
              + ("" if same else
                 f"  cond {f['conductance_pct']:+10.5f}%  per-area {f['per_area_pct']:+10.5f}%"
                 f"  standoff {f['standoff_at_built_areas_pct']:+10.5f}%"
                 f"  mean-dn {f['mean_standoff_pct']:+10.5f}%  area {f['area_pct']:+10.5f}%"))
    return out


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("workspace", nargs="?")
    p.add_argument("--levels", type=int, default=2, help="refinements above the control")
    p.add_argument("--iterations", type=int, default=3000)
    p.add_argument("--fine-iterations", type=int, default=6000,
                   help="the finest grid needs about twice the steps per refinement")
    p.add_argument("--skip-grids", action="store_true", help="reuse grids already in the workspace")
    p.add_argument("--forms", nargs=2, metavar=("LATTICE", "BUILT"),
                   help="print conductance_forms for BUILT against LATTICE and exit, building and "
                        "solving nothing; the same path twice reports the self-referenced form only")
    a = p.parse_args(argv[1:])
    if a.forms:
        print(f"{a.forms[1]} against {a.forms[0]}")
        forms_table(Path(a.forms[0]), Path(a.forms[1]))
        return 0
    if not a.workspace:
        p.error("a workspace is required unless --forms is given")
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
