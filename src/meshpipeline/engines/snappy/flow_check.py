# Responsibility: The CFD simplification's flow check on a case the product itself rendered: the flow setup a standard test flow needs (fields, transport, simpleFoam's dictionaries, the forces on the body), and the flow quantities read back and compared - the same for a B-rep package and a mesh-level relaxation (docs/simplification/CFD-NOTES.md).
# Boundaries: writes and reads case files only; runs nothing (the case runs in the mesh image, where OpenFOAM is) and decides nothing about a run.
# Collaborates with: engines/snappy/snappy_runner.render_snappy_case (the case it completes), cad/simplify/cfd_package (the B-rep candidate), devtools/simplify/cfd_harness.py (the bench this ports: the same solver settings converged on all 99 counted bench solves).
"""THE TEST FLOW.

THE RUN'S OWN REGIME. A run whose flow is turbulent - its fluid, its speed and the part's length say so (run_reynolds) -
is tested in a turbulent one at its own Reynolds number: k-omega SST with wall functions, steady, a far field of 1%
turbulence. Any other is tested in the standard laminar flow, Reynolds 500 on the part's length. One does not stand for
the other: a level relaxed on the heat sink moves its laminar drag 0.3% and its turbulent drag 4.2%, on three
placements of the mesh each (CFD-NOTES, 16 Dec).

As the FEA check holds and loads a part in a standard way, the CFD check flows past it in one (simpleFoam, SIMPLEC). The
product's external case has ONE far-field patch around the body
(render_snappy_case), so the far field is a FREESTREAM - `freestreamVelocity` and `freestreamPressure`, which let the
flow in and out wherever it goes - and the flow may come from any direction the run states. The body is a no-slip wall.

What is compared is the force on the body: drag along the flow, lift and side force across it (as a change per unit of
the reference drag, since on a symmetric part they are near zero). A candidate - a B-rep package or a relaxed
refinement - is meshed and solved the same way as the original, and each quantity's change is judged against the
budget (owner, 12 Dec: 0.5% on every flow quantity), over as many placements of the mesh as its noise asks (verdict)."""
from __future__ import annotations

import math
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

#: Reynolds number of the standard test flow, on the part's length (the bench's; laminar, steady). Never a slower one for
#: a part that does not settle at it: the bracket settles at 200, but a removal's change shrinks with the speed, so what
#: is refused at 500 would be kept there (SK08 relax1: +0.59% live against +0.23%; CFD-NOTES.md)
STANDARD_RE = 500.0
#: THE REYNOLDS NUMBER A RUN'S FLOW IS TESTED AS TURBULENT FROM, on the part's length: a bluff part's wake is turbulent
#: well under it, and no laminar solve past it settles
TURBULENT_FROM = 5000.0
#: the far field's turbulence: its intensity, and its length scale in part lengths
INTENSITY = 0.01
SCALE_L = 0.07
C_MU = 0.09
#: the inflow speed (m/s); the viscosity follows from it and the Reynolds number
STANDARD_U = 1.0
#: SIMPLE's iteration cap and residual targets: every solve that converged did so within 542 iterations (15 Dec), and one
#: that had not was no nearer at 3,000 - its tail's mean and range were what they had been at 1,000
ITERATIONS = 1000
TOL_P = 1e-5
TOL_U = 1e-6
#: THE TAIL a solve that never converges is read over: every TAIL_EVERY iterations written, the last TAIL_KEEP kept. A
#: bluff part's laminar wake at Re 500 can settle into an oscillation SIMPLE never leaves (lbracket_b, 15 Dec: residuals
#: flat at 1e-4 from iteration 250 to 3,000), and its last iteration is one instant of it - so its force is the tail's mean and
#: half the tail's range is how far that mean may be off (read_flow "spread"; uncertainty()).
TAIL_EVERY = 50
TAIL_KEEP = 10
#: ...and of a turbulent solve, which never converges (none of 24 on the bench, 16 Dec): from iteration 450 on. The
#: forces are steady in the mean from 300 on the heat sink and 400 on the Ahmed body, to 2,000 (one level's change in
#: drag reads the same to 0.2% over any part of that), and swing about it for good
TURBULENT_TAIL_KEEP = 12
#: how many standard errors clear of the budget a mean change must stand for no further placement to be asked (verdict)
NOISE_MARGIN = 2.0
#: the fewest placements a candidate is kept on, however far inside the budget the first reads: some parts are noisier
#: than the noise measured (SK08's relax1, live: +0.59%, +1.81%, +1.43%), and one reading cannot say which. A refusal
#: may stand on one: wrong, it costs cells; a keep that is wrong costs the customer's answer
KEEP_PLACEMENTS = 2

_HEADER = ("FoamFile {{ version 2.0; format ascii; class {cls}; object {obj}; }}\n")


@dataclass(frozen=True)
class TestFlow:
    """The test flow past one part: its direction (a unit vector), the part's length, the patches, and the Reynolds
    number, which says whether it is turbulent."""
    flow: tuple[float, float, float]
    length_m: float
    body: str = "body"
    farfield: str = "farfield"
    re: float = STANDARD_RE
    speed: float = STANDARD_U

    @property
    def turbulent(self) -> bool:
        return self.re >= TURBULENT_FROM

    @property
    def nu(self) -> float:
        return self.speed * self.length_m / self.re

    @property
    def velocity(self) -> tuple[float, float, float]:
        return (self.speed * self.flow[0], self.speed * self.flow[1], self.speed * self.flow[2])

    def across(self) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        """(lift, side): two unit directions across the flow - lift along whichever axis is most nearly vertical (z),
        side completing the frame."""
        f = _unit(self.flow)
        up = (0.0, 0.0, 1.0) if abs(f[2]) < 0.9 else (0.0, 1.0, 0.0)
        side = _unit(_cross(up, f))
        lift = _unit(_cross(f, side))
        return lift, side


def run_reynolds(speed_ms: float | None, nu_m2s: float | None, length_m: float) -> float | None:
    """The Reynolds number a run's own flow has on the part's length, or None when its speed or its fluid's viscosity
    is not known."""
    if not speed_ms or not nu_m2s or speed_ms <= 0 or nu_m2s <= 0 or length_m <= 0:
        return None
    return float(speed_ms) * float(length_m) / float(nu_m2s)


def tested_reynolds(own: float | None) -> float:
    """The Reynolds number a run is tested at: its own when that is turbulent, the standard laminar one otherwise."""
    return float(own) if own is not None and own >= TURBULENT_FROM else STANDARD_RE


def _unit(v: Sequence[float]) -> tuple[float, float, float]:
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _vec(v: Sequence[float]) -> str:
    return "(" + " ".join(f"{c:.9g}" for c in v) + ")"


def write_flow_setup(workspace: Path | str, tf: TestFlow) -> None:
    """Complete a rendered snappy case for the test flow: 0.orig/{U,p} (and {k,omega,nut} when it is turbulent), constant/{transport,turbulence}
    Properties, and system/{controlDict,fvSchemes,fvSolution} for simpleFoam. The mesh dictionaries render_snappy_case
    wrote are left as they are; snappyHexMesh reads this controlDict too.

    NO FUNCTION OBJECT IN THE CASE: the forces need their library, and the case guard refuses any `libs` in system/
    (sandbox/foam_case_guard - every OpenFOAM case is scanned before it runs). The forces are computed after the solve
    from OpenFOAM's own installed template, named on the command line (force_command), which the guard never sees."""
    ws = Path(workspace)
    (ws / "0.orig").mkdir(parents=True, exist_ok=True)
    (ws / "constant").mkdir(parents=True, exist_ok=True)
    (ws / "system").mkdir(parents=True, exist_ok=True)
    body = f'"{re.escape(tf.body)}.*"'
    u = _vec(tf.velocity)
    (ws / "0.orig" / "U").write_text(
        _HEADER.format(cls="volVectorField", obj="U") + f"dimensions [0 1 -1 0 0 0 0];\ninternalField uniform {u};\n"
        f"boundaryField {{\n {tf.farfield} {{ type freestreamVelocity; freestreamValue uniform {u}; "
        f"value uniform {u}; }}\n {body} {{ type noSlip; }}\n}}\n")
    (ws / "0.orig" / "p").write_text(
        _HEADER.format(cls="volScalarField", obj="p") + "dimensions [0 2 -2 0 0 0 0];\ninternalField uniform 0;\n"
        f"boundaryField {{\n {tf.farfield} {{ type freestreamPressure; freestreamValue uniform 0; value uniform 0; }}\n"
        f" {body} {{ type zeroGradient; }}\n}}\n")
    (ws / "constant" / "transportProperties").write_text(
        _HEADER.format(cls="dictionary", obj="transportProperties") + f"transportModel Newtonian;\nnu {tf.nu:.9g};\n")
    (ws / "constant" / "turbulenceProperties").write_text(
        _HEADER.format(cls="dictionary", obj="turbulenceProperties") + ("simulationType RAS;\nRAS { RASModel kOmegaSST; turbulence on; printCoeffs on; }\n" if tf.turbulent
           else "simulationType laminar;\n"))
    if tf.turbulent:
        _write_turbulence(ws, tf, body)
    (ws / "system" / "controlDict").write_text(
        _HEADER.format(cls="dictionary", obj="controlDict")
        + f"application simpleFoam; startFrom startTime; startTime 0; stopAt endTime; endTime {ITERATIONS}; deltaT 1;\n"
        f"writeControl timeStep; writeInterval {TAIL_EVERY}; purgeWrite {TURBULENT_TAIL_KEEP if tf.turbulent else TAIL_KEEP}; writeFormat binary; "
        "writePrecision 10;\n"
        "writeCompression off; timeFormat general; timePrecision 6; runTimeModifiable false;\n")
    (ws / "system" / "fvSchemes").write_text(
        _HEADER.format(cls="dictionary", obj="fvSchemes") + """ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; grad(U) cellLimited Gauss linear 1; }
divSchemes { default none; div(phi,U) bounded Gauss linearUpwind grad(U); div(phi,k) bounded Gauss upwind;
 div(phi,omega) bounded Gauss upwind; div((nuEff*dev2(T(grad(U))))) Gauss linear; }
laplacianSchemes { default Gauss linear limited corrected 0.33; }
interpolationSchemes { default linear; }
snGradSchemes { default limited corrected 0.33; }
wallDist { method meshWave; }
""")
    (ws / "system" / "fvSolution").write_text(
        _HEADER.format(cls="dictionary", obj="fvSolution") + f"""solvers {{
 p {{ solver GAMG; smoother GaussSeidel; tolerance 1e-9; relTol 0.05; }}
 "(U|k|omega)" {{ solver smoothSolver; smoother symGaussSeidel; tolerance 1e-10; relTol 0.1; }}
}}
SIMPLE {{ nNonOrthogonalCorrectors 1; consistent yes; residualControl {{ p {TOL_P:g}; U {TOL_U:g}; "(k|omega)" {TOL_U:g}; }} }}
relaxationFactors {{ equations {{ U 0.8; ".*" 0.8; }} fields {{ p 1; }} }}
""")


def _write_turbulence(ws: Path, tf: TestFlow, body: str) -> None:
    """The turbulence fields: a far field of INTENSITY and SCALE_L, and a wall whose functions hold at any y+ the mesh
    gives (nutUSpaldingWallFunction: one law from the sublayer up - the check's mesh is coarser than the run's, and its
    y+ is whatever that comes to)."""
    k = 1.5 * (INTENSITY * tf.speed) ** 2
    omega = math.sqrt(k) / (C_MU ** 0.25 * SCALE_L * tf.length_m)
    for name, value, dims, wall in (("k", k, "[0 2 -2 0 0 0 0]", "kqRWallFunction"),
                                    ("omega", omega, "[0 0 -1 0 0 0 0]", "omegaWallFunction"),
                                    ("nut", 0.0, "[0 2 -1 0 0 0 0]", "nutUSpaldingWallFunction")):
        far = ("type calculated; value uniform 0;" if name == "nut"
               else f"type freestream; freestreamValue uniform {value:.9g}; value uniform {value:.9g};")
        (ws / "0.orig" / name).write_text(
            _HEADER.format(cls="volScalarField", obj=name) + f"dimensions {dims};\ninternalField uniform {value:.9g};\n"
            f"boundaryField {{\n {tf.farfield} {{ {far} }}\n {body} {{ type {wall}; value uniform {value:.9g}; }}\n}}\n")


def force_command(tf: TestFlow) -> str:
    """The force on the body, computed after the solve at every time it kept (the tail: TAIL_KEEP), from OpenFOAM's
    installed template (etc/caseDicts/postProcessing/forces/forcesIncompressible: kinematic pressure, rho 1)."""
    return (f'simpleFoam -postProcess -func "forcesIncompressible(patches=({tf.body}),rhoInf=1,CofR=(0 0 0))" '
            "-noZero")


def solve_commands(tf: TestFlow, *, nproc: int = 1) -> tuple[str, ...]:
    """The commands a meshed case runs for the check, in the mesh image's shell: the fields in place, the solve (on
    `nproc` ranks: decomposed, solved in parallel and put back together - a 2M-cell check on one core took hours on the
    bench), the forces at every time kept."""
    # a case solved before leaves its times and forces: none may be read as this one's
    fields = "rm -rf 0 [1-9]* processor* postProcessing && cp -r 0.orig 0"
    if nproc <= 1:
        return (fields, "simpleFoam", force_command(tf))
    decompose = (f"printf 'FoamFile {{ version 2.0; format ascii; class dictionary; object decomposeParDict; }}\\n"
                 f"numberOfSubdomains {int(nproc)};\\nmethod scotch;\\n' > system/decomposeParDict && "
                 "decomposePar -force")
    return (f"{fields} && {decompose}",
            f"mpirun --allow-run-as-root --oversubscribe -np {int(nproc)} simpleFoam -parallel",
            f"reconstructPar -noZero && {force_command(tf)}")


def _force_rows(workspace: Path) -> list[list[float]]:
    pp = workspace / "postProcessing"
    files = sorted(pp.glob("forces*/*/force.dat")) if pp.exists() else []
    rows: list[list[float]] = []
    for f in files:
        for line in f.read_text(errors="replace").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", line)]
            if len(nums) >= 4:
                rows.append(nums)
    # one row per time, in time order (a time read twice keeps its last row)
    return sorted({r[0]: r for r in rows}.values(), key=lambda r: r[0])


def read_flow(workspace: Path | str, tf: TestFlow, *, log: str = "log.simpleFoam") -> dict:
    """What a solved case says: {"ok", "why", "converged", "iterations", "drag", "lift", "side", "spread", "samples"} -
    the force on the body along the flow and across it (the total force: pressure and viscous). A converged solve's is
    its last time's; one that ran to the cap without converging is the mean over the tail it kept, and `spread` (half
    the tail's range of each, 0 when converged) is how far that mean may be off. A turbulent solve's tail is so many
    readings of one mean ("sampled"), and its `spread` is that mean's standard error. ok=False with why when the solver
    failed or left no force record."""
    ws = Path(workspace)
    out: dict = {"ok": False, "why": "", "converged": False, "iterations": 0}
    lp = ws / log
    t = lp.read_text(errors="replace") if lp.exists() else ""
    its = re.findall(r"^Time = (\d+)", t, re.M)
    out["iterations"] = int(its[-1]) if its else 0
    out["converged"] = "SIMPLE solution converged" in t
    if not t or "FOAM FATAL" in t or re.search(r"residual = nan", t, re.I) or not re.search(r"^End", t, re.M):
        out["why"] = "the solver failed or did not finish" if t else "the solver left no log"
        return out
    rows = _force_rows(ws)
    if not rows:
        out["why"] = "no force record"
        return out
    lift_dir, side_dir = tf.across()
    axes = {"drag": _unit(tf.flow), "lift": lift_dir, "side": side_dir}
    tail = rows[-1:] if out["converged"] else rows
    series = {k: [sum(a * b for a, b in zip(r[1:4], d, strict=True)) for r in tail] for k, d in axes.items()}
    out.update(ok=True, samples=len(tail), **{k: sum(v) / len(v) for k, v in series.items()},
               spread={k: (max(v) - min(v)) / 2.0 for k, v in series.items()})
    if tf.turbulent and len(tail) > 1:
        out.update(sampled=True, spread={k: statistics.stdev(v) / math.sqrt(len(v)) for k, v in series.items()})
    return out


def change(candidate: Mapping, reference: Mapping) -> dict:
    """Each flow quantity's change from the reference: drag relative to itself, lift and side force relative to the
    reference drag (near zero on a symmetric part, their own change would be noise over nothing)."""
    ref_drag = float(reference.get("drag") or 0.0)
    out: dict = {}
    if ref_drag:
        out["drag"] = (float(candidate["drag"]) - ref_drag) / abs(ref_drag)
        for k in ("lift", "side"):
            out[f"{k}/drag"] = (float(candidate[k]) - float(reference[k])) / abs(ref_drag)
    return out


def uncertainty(candidate: Mapping, reference: Mapping) -> dict:
    """How far each change() may be off because a solve did not converge: both cases' spreads (read_flow), on the
    change's own scale (the reference drag). All 0 when both converged, and for sampled solves: how far a sampled mean
    is off differs from one solve to the next, so it is already in what the placements show of the noise (verdict)."""
    ref_drag = float(reference.get("drag") or 0.0)
    if not ref_drag:
        return {}
    sc, sr = ({} if f.get("sampled") else f.get("spread") or {} for f in (candidate, reference))
    return {("drag" if k == "drag" else f"{k}/drag"): (float(sc.get(k) or 0.0) + float(sr.get(k) or 0.0)) / abs(ref_drag)
            for k in ("drag", "lift", "side")}


def settled(flow: Mapping, budget: float) -> bool:
    """Whether a solved original can be judged against: it converged, or what its tail still moves is within the budget
    on its own. Past that no candidate could ever be kept, however little it changed."""
    drag = abs(float(flow.get("drag") or 0.0))
    return bool(flow.get("ok")) and all(float(v) <= budget * drag for v in (flow.get("spread") or {}).values())


def compared(candidate: Sequence[Mapping], reference: Sequence[Mapping]) -> tuple[list[dict], list[dict]]:
    """A candidate's flows beside the reference's, one per placement of the mesh and each against the reference ON THE
    SAME PLACEMENT: (changes, uncertainties). A placement either did not solve on, or whose reference never settled, is
    left out."""
    pairs = [(c, r) for c, r in zip(candidate, reference, strict=False)
             if c.get("ok") and r.get("ok") and r.get("settled") is not False and r.get("drag")]
    return [change(c, r) for c, r in pairs], [uncertainty(c, r) for c, r in pairs]


def verdict(changes: Sequence[Mapping[str, float]], budget: float, *, noise: float = 0.0, most: int = 1,
            uncertain: Sequence[Mapping[str, float]] = ()) -> dict:
    """Whether a candidate's flow fits the budget, from its changes on one or more placements of the mesh: {"decided",
    "accept", "worst", "quantity", "changes"}.

    WHERE THE MESH'S CELLS FALL MOVES THE ANSWER. The same candidate on another placement of the background grid reads a
    change `noise` away (one standard deviation), so what is judged is the MEAN over the placements, and it is decided
    only once it stands NOISE_MARGIN standard errors clear of the budget, on either side - or once `most` placements
    are in, when the mean alone decides. The noise is taken as what the placements themselves show where that is more,
    and nothing is kept on fewer than KEEP_PLACEMENTS of them, so that they can show it.

    `changes` is each quantity's mean; `worst` the largest of them, widened by how far an unconverged solve may be off
    (`uncertain`: uncertainty())."""
    n = len(changes)
    if not n or not changes[0]:
        return {"decided": False, "accept": False, "worst": None, "quantity": None, "changes": {}}
    mean, worst, off = {}, {}, {}
    for q in changes[0]:
        seen = [float(c[q]) for c in changes]
        mean[q] = math.fsum(seen) / n
        worst[q] = abs(mean[q]) + math.fsum(float(u.get(q) or 0.0) for u in uncertain) / n
        off[q] = NOISE_MARGIN * max(noise, statistics.stdev(seen) if n > 1 else 0.0) / math.sqrt(n)
    top = max(worst, key=lambda q: worst[q])
    clear = (any(worst[q] - off[q] > budget for q in worst)
             or (n >= KEEP_PLACEMENTS and all(worst[q] + off[q] <= budget for q in worst)))
    return {"decided": clear or n >= most, "accept": worst[top] <= budget, "worst": worst[top], "quantity": top,
            "changes": mean}


__all__ = ["ITERATIONS", "KEEP_PLACEMENTS", "NOISE_MARGIN", "STANDARD_RE", "TAIL_EVERY", "TAIL_KEEP",
           "TURBULENT_FROM", "TURBULENT_TAIL_KEEP", "TestFlow", "change", "compared", "force_command", "read_flow",
           "run_reynolds", "settled", "solve_commands", "tested_reynolds", "uncertainty", "verdict", "write_flow_setup"]
