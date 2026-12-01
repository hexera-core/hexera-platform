# Responsibility: WRAP-2 - the alpha wrap itself (CGAL, run as the separate program hexera-alphawrap), its hollow
# guard, and the escalation of the wrap size when the wrap fell inside.
# Owns: the wrap size from the part (alpha = diagonal / 1000, offset = alpha / 10), the guard's reading (share of the
# skin that is a thin double wall), the x2 steps and their limit, and the refusal "open surfaces, not a closed body".
# Boundaries: one subprocess per wrap (GPL program, never linked); triangles in millimetres; decides nothing past the
# skin (projection, remesh and gate are the next stages').
# Collaborates with: deploy/docker/alphawrap.cpp (the program), cad/alpha_wrap/stage.py (calls wrap_outside).
"""WRAP-2: THE ALPHA WRAP AND ITS HOLLOW GUARD.

CGAL's 3D alpha wrap (Portaneri et al. 2022) lays a closed, two-manifold, outward skin over any triangle soup: no ball
of radius alpha passes between the skin and the soup, and the skin lies `offset` outside the soup everywhere. An
opening wider than about 2 alpha lets the wrap in: then it wraps the file's shell from both sides and most of the skin
becomes a hollow double wall about 2 x offset thick. The guard reads that: rays shot inward from points on the skin; when
more than HOLLOW_SHARE of the skin is thinner than 4 x offset the wrap went inside. Then alpha doubles (the offset kept)
until the wrap stays outside, up to ALPHA_MAX_SHARE of the diagonal - openings up to about 2 alpha are sealed, and the
result says so. Past that the file is open surfaces, not a closed body: refused, it needs repair.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RULE = "WRAP-2"
#: the wrap size against the part's bounding-box diagonal, and the offset against the wrap size
ALPHA_SHARE = 1.0 / 1000.0
OFFSET_SHARE = 0.1
#: the hollow guard: a skin with more than this share of its area under HOLLOW_THICK x offset thick went inside
HOLLOW_SHARE = 0.2
HOLLOW_THICK = 4.0
HOLLOW_SAMPLES = 20_000
#: the largest wrap size the escalation may reach, against the diagonal; each step doubles alpha
ALPHA_MAX_SHARE = 0.025
ALPHA_STEP = 2.0
#: where the program lives in the mesh image (Dockerfile `alphawrap-build`)
BINARY = "hexera-alphawrap"
BIN_PATH = "/opt/alphawrap/bin/hexera-alphawrap"

OPEN_SURFACES = ("this file is open surfaces, not a closed body: the wrap fell inside it even at the largest wrap size "
                 "allowed ({alpha} mm, {share:.1f}% of the part's size), because openings wider than that let it in. "
                 "It needs a CAD repair that closes the body (or a file of the closed solid) before it can be meshed "
                 "as a body in the flow")


class WrapRefused(RuntimeError):
    """The wrap cannot make a wall of this file; `words` say why and what to do."""

    def __init__(self, words: str, record: dict | None = None) -> None:
        super().__init__(words)
        self.words = words
        self.record = record or {}


def binary() -> str:
    """The wrap program's path, or '' when it is not installed (outside the mesh image)."""
    found = shutil.which(BINARY)
    if found:
        return found
    return BIN_PATH if Path(BIN_PATH).is_file() else ""


def sizes(diag_mm: float) -> tuple[float, float]:
    """(alpha, offset) in mm for a part whose bounding-box diagonal is `diag_mm`."""
    alpha = float(diag_mm) * ALPHA_SHARE
    return alpha, alpha * OFFSET_SHARE


def run_alphawrap(soup_stl: Path, out_stl: Path, alpha: float, offset: float, *, timeout: float,
                  exe: str | None = None) -> dict:
    """One wrap by the program: {"ok", "seconds", "faces", "why"}. The skin is written to `out_stl`."""
    exe = exe or binary()
    if not exe:
        return {"ok": False, "why": "the wrap program (hexera-alphawrap) is not installed on this machine"}
    t0 = time.monotonic()
    try:
        r = subprocess.run([exe, str(soup_stl), str(out_stl), repr(float(alpha)), repr(float(offset))],
                           capture_output=True, text=True, timeout=max(30.0, float(timeout)), check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": f"the wrap did not finish within {timeout / 60:.0f} minutes", "by_clock": True,
                "seconds": round(time.monotonic() - t0, 1)}
    out: dict = {"ok": r.returncode == 0 and Path(out_stl).is_file(), "rc": r.returncode,
                 "seconds": round(time.monotonic() - t0, 1)}
    for line in reversed(r.stdout.strip().splitlines()):
        if line.startswith("{"):
            try:
                out.update({k: v for k, v in json.loads(line).items() if k != "seconds"})
            except ValueError:
                pass
            break
    if not out["ok"]:
        out["why"] = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1][:300]
    return out


def hollow_share(V: np.ndarray, F: np.ndarray, offset: float, *, samples: int = HOLLOW_SAMPLES,
                 seed: int = 3) -> dict:
    """THE HOLLOW GUARD's reading: from `samples` points on the skin (by area, seeded), a ray inward (against the
    outward normal) to the next skin wall; the share of them nearer than HOLLOW_THICK x offset."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray

    F = np.asarray(F, np.int64)
    T = V[F]
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    a2 = np.linalg.norm(n, axis=1)
    ok = a2 > 0
    if not ok.any():
        return {"share_under_limit": 0.0, "samples": 0, "hollow": False}
    pts = vtk.vtkPoints()
    pts.SetData(numpy_to_vtk(np.ascontiguousarray(V, np.float64), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(F), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(F), 1), 3), F]).ravel().astype(np.int64),
                                                 deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    rng = np.random.default_rng(seed)
    w = np.where(ok, a2, 0.0)
    k = int(samples)
    pick = rng.choice(len(F), size=k, replace=True, p=w / w.sum())
    r1, r2 = rng.random(k), rng.random(k)
    flip = r1 + r2 > 1.0
    r1[flip], r2[flip] = 1.0 - r1[flip], 1.0 - r2[flip]
    a, b, c = T[pick, 0], T[pick, 1], T[pick, 2]
    x = a + r1[:, None] * (b - a) + r2[:, None] * (c - a)
    d = -n[pick] / a2[pick][:, None]
    reach = float(np.linalg.norm(V.max(axis=0) - V.min(axis=0)))
    eps = 1e-3 * float(offset)
    tt = vtk.reference(0.0)
    hit = [0.0, 0.0, 0.0]
    pc = [0.0, 0.0, 0.0]
    sub = vtk.reference(0)
    cid = vtk.reference(0)
    t = np.full(k, np.inf)
    for i in range(k):
        o = x[i] + eps * d[i]
        if loc.IntersectWithLine(o, o + reach * d[i], 1e-12, tt, hit, pc, sub, cid):
            t[i] = float(np.linalg.norm(np.asarray(hit) - o))
    lim = HOLLOW_THICK * float(offset)
    share = float((t < lim).mean())
    fin = t[np.isfinite(t)]
    return {"rule": RULE, "samples": k, "limit_mm": lim, "share_under_limit": round(share, 4),
            "thickness_p5_p50_mm": ([round(float(np.percentile(fin, q)), 5) for q in (5, 50)] if len(fin) else None),
            "share_max": HOLLOW_SHARE, "hollow": bool(share > HOLLOW_SHARE)}


@dataclass
class Wrapped:
    """The skin that stayed outside, and how it was got."""
    V: np.ndarray
    F: np.ndarray
    alpha: float
    offset: float
    record: dict = field(default_factory=dict)


def wrap_outside(soup_stl: Path, workdir: Path, diag_mm: float, *, timeout: float, exe: str | None = None) -> Wrapped:
    """THE WRAP THAT STAYS OUTSIDE: alpha from the diagonal; when the hollow guard reads the skin as a double wall,
    alpha doubles (offset kept) up to ALPHA_MAX_SHARE of the diagonal. Raises WrapRefused (open surfaces, or the
    program failing) with plain words."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import keep_main_outward, read_wall
    workdir = Path(workdir)
    alpha, offset = sizes(diag_mm)
    amax = ALPHA_MAX_SHARE * float(diag_mm)
    steps: list[dict] = []
    deadline = time.monotonic() + float(timeout)
    while True:
        out_stl = workdir / "wrap_skin.stl"
        r = run_alphawrap(soup_stl, out_stl, alpha, offset, timeout=deadline - time.monotonic(), exe=exe)
        step = {"alpha_mm": alpha, "offset_mm": offset, "seconds": r.get("seconds"), "faces": r.get("faces")}
        steps.append(step)
        if not r["ok"]:
            raise WrapRefused(f"the wrap could not be made ({r.get('why')})",
                              {"rule": RULE, "steps": steps, "by_clock": bool(r.get("by_clock"))})
        V, F = read_wall(out_stl)
        V, F, kept = keep_main_outward(V, F)
        guard = hollow_share(V, F, offset)
        step.update(hollow_share=guard["share_under_limit"], pieces=kept.get("pieces"),
                    pieces_dropped=kept.get("pieces_dropped"))
        if not guard["hollow"]:
            rec = {"rule": RULE, "alpha_mm": alpha, "offset_mm": offset, "steps": steps, "guard": guard,
                   "skin_triangles": int(len(F))}
            if len(steps) > 1:
                rec["sealed_openings_up_to_mm"] = round(ALPHA_STEP * alpha, 4)
            return Wrapped(V, F, alpha, offset, rec)
        # REPEATABLE: the escalation is bounded by its sizes (alpha doubles up to ALPHA_MAX_SHARE: at most 5 wraps),
        # never by the clock - the program's own time limit is the backstop, and says so
        if alpha * ALPHA_STEP > amax * 1.0001:
            share = 100.0 * ALPHA_MAX_SHARE
            raise WrapRefused(OPEN_SURFACES.format(alpha=f"{alpha:.3g}", share=share),
                              {"rule": RULE, "steps": steps, "guard": guard, "open_surfaces": True})
        alpha *= ALPHA_STEP


__all__ = ["ALPHA_MAX_SHARE", "ALPHA_SHARE", "BINARY", "HOLLOW_SHARE", "HOLLOW_THICK", "OFFSET_SHARE", "RULE",
           "WrapRefused", "Wrapped", "binary", "hollow_share", "run_alphawrap", "sizes", "wrap_outside"]
