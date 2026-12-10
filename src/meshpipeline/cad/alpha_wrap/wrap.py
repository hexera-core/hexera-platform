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
#: WALL-tmp17: a wrap too slow for its time goes this much coarser (its faces halve, its time about 0.45 x), not a
#: doubling - owner shape B (lab, 4 Dec): 0.96 mm stopped at 268 s, then 1.93 mm (84 s) left the strake root and the
#: blades ragged by about a millimetre; 1.36 mm is the size between
TIME_STEP = 2.0 ** 0.5
#: WALL-tmp21: ...but a size stopped by the clock goes to the PLANNED next size, five quarter-octave rungs coarser
#: (about 1/7 of its time), given all the wrap's time that is left - one told step, never sizes cut to what the clock
#: left (owner shape B, lab 5 Dec, loaded: 1.04 mm stopped at 304 s, then sqrt 2 steps given 61 s and 30 s each
#: stopped, the wall made at 2.94 mm; another run would stop elsewhere on that ladder)
TRIP_STEP = 2.0 ** 1.25
#: WALL-tmp21: NEVER A REFUSAL FOR TIME. The coarsest wrap the plan allows (ALPHA_MAX_SHARE of the diagonal: a few
#: seconds on any part measured) is always given this long, whatever the clock says; only a wrap program that makes no
#: closed surface even then leaves the part without a wall - said as that, not as time
LAST_WRAP_S = 300.0
#: WALL-tmp21: the first size is taken on a ladder of LADDER_STEP steps up from the diagonal's; a priced size within
#: LADDER_TOL of a step past a rung is taken at that rung
LADDER_TOL = 0.05
LADDER_STEP = 2.0 ** 0.25
#: ...a wrap's time against its size: faces ~ alpha^-2, time ~ faces^PRICE_FACE_EXP (WALL-tmp14's fit)
TIME_EXP = 2.3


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


#: the shortest time a wrap is given; no wrap is started with less than this left
WRAP_MIN_SECONDS = 30.0
#: WALL-tmp3: the share of the time left a wrap gets while a coarser size is still allowed
SLOW_TRY_SHARE = 0.6
#: WALL-tmp17: ...but the first wrap, priced to SLOW_TRY_SHARE (cad/alpha_wrap/stage: the plan), is stopped only at this
#: share - 1.25 x its plan. With the stop ON the plan, every part slower than its price was stopped: owner shape B
#: (lab, 4 Dec) at 0.96 mm makes 895,734 faces in 293 s against 732,800 predicted and a 268 s stop
FIRST_STOP_SHARE = 0.75


def time_words(seconds: float) -> str:
    """A time limit in plain words, never negative: '45 seconds', '1 minute', '12 minutes'."""
    s = max(0.0, float(seconds))
    if s < 90.0:
        return f"{s:.0f} seconds"
    m = round(s / 60.0)
    return f"{m:.0f} minute{'s' if m != 1 else ''}"


#: WALL-tmp29, A WRAP HEADING FAR PAST ITS PLAN TAKES THE NEXT PLANNED SIZE: a wrap whose Steiner points (about half its
#: skin's faces) pass BEYOND_SHARE x the faces its plan counted is stopped - a count, never a clock - and the next planned
#: coarser size runs (said). The plan's faces are the priced first size's (first_size "faces_allowed") or the finer gap
#: wrap's prediction. Why: with the clocks gone an aircraft of open surfaces (b001_002) wrapped at its planned size on
#: one core for hours, silent; at the sizes its probes read its faces grow 4.9 x per halving
BEYOND_SHARE = 4.0


def beyond_words(alpha: float, faces_plan: float, then: str = "so the next coarser wrap size was used") -> str:
    """WALL-tmp29's sentence."""
    return (f"The wrap at {float(alpha):.3g} mm was heading for more than {2.0 * BEYOND_SHARE:.0f} times the "
            f"{int(faces_plan):,} wall triangles its plan counted, {then}.")


def run_alphawrap(soup_stl: Path, out_stl: Path, alpha: float, offset: float, *, timeout: float,
                  exe: str | None = None, faces_plan: float | None = None,
                  beyond_then: str = "so the next coarser wrap size was used") -> dict:
    """One wrap by the program: {"ok", "seconds", "faces", "why"}. The skin is written to `out_stl`. `faces_plan`
    (WALL-tmp29, under the watch): the wrap is stopped once heading far past that many faces ("beyond": True)."""
    exe = exe or binary()
    if not exe:
        return {"ok": False, "why": "the wrap program (hexera-alphawrap) is not installed on this machine"}
    t0 = time.monotonic()
    if not WATCHED[0]:
        return _run_alphawrap_clocked(exe, soup_stl, out_stl, alpha, offset, timeout=timeout, t0=t0)
    # WATCH-1 (the owner, 5 Dec): no clock stops a wrap that is still working - only the progress watch, when the
    # program is stalled (no output, no new line, for the wrap's window; or no CPU at all) or crawling; then this size
    # alone fails and the caller takes its next planned coarser size. `timeout` is no longer a stop.
    from meshpipeline.cad.alpha_wrap import watched as WA
    log = Path(out_stl).with_suffix(".log")
    log.unlink(missing_ok=True)
    Path(out_stl).unlink(missing_ok=True)
    # a program that prints its progress (version 3+) is watched with the short window; an older one with the long
    kind, counters, total_counter = WA.wrap_kind(exe)
    cap = None
    if faces_plan and kind == "wrap_fine":
        cap = (WA.WRAP_STEINER, BEYOND_SHARE * float(faces_plan), beyond_words(alpha, float(faces_plan), beyond_then))
    got = WA.run_child([exe, str(soup_stl), str(out_stl), repr(float(alpha)), repr(float(offset))], kind,
                       log_path=log, outputs=[out_stl], counters=counters, total_counter=total_counter,
                       plain=f"wrap at {float(alpha):.3g} mm", cap=cap)
    seconds = round(time.monotonic() - t0, 1)
    if isinstance(got, WA.Beyond):
        return {"ok": False, "stuck": True, "beyond": True, "by_clock": False, "why": got.facts["words"],
                "watch": got.facts, "seconds": seconds}
    if got.stopped:
        facts = got.record.facts(then="so the next coarser wrap size was used") or {}
        return {"ok": False, "stuck": True, "by_clock": False, "why": str(facts.get("words") or ""),
                "watch": facts, "seconds": seconds}
    text = log.read_text(errors="replace") if log.is_file() else ""
    out: dict = {"ok": got.returncode == 0 and Path(out_stl).is_file(), "rc": got.returncode, "seconds": seconds}
    for line in reversed(text.strip().splitlines()):
        if line.startswith("{"):
            try:
                out.update({k: v for k, v in json.loads(line).items() if k != "seconds"})
            except ValueError:
                pass
            break
    if not out["ok"]:
        out["why"] = ([ln for ln in text.strip().splitlines() if not ln.startswith(("{", "[aw]"))] or
                      [f"exit {got.returncode}"])[-1][:300]
    return out


#: WATCH-1: the wrap program runs under the progress watch (False only for the tests of the old clocked run)
WATCHED = [True]


def _run_alphawrap_clocked(exe: str, soup_stl: Path, out_stl: Path, alpha: float, offset: float, *, timeout: float,
                           t0: float) -> dict:
    given = max(WRAP_MIN_SECONDS, float(timeout))
    try:
        r = subprocess.run([exe, str(soup_stl), str(out_stl), repr(float(alpha)), repr(float(offset))],
                           capture_output=True, text=True, timeout=given, check=False)
    except subprocess.TimeoutExpired:
        # WALL-tmp3: the time it was given, never a negative figure (lab sweep: "within -1 minutes")
        return {"ok": False, "why": f"the wrap did not finish within {time_words(given)}", "by_clock": True,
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


#: WALL-tmp3, THE WRAP'S FIRST SIZE FITS ITS TIME: the wrap's time grows with the faces of its skin, and the skin's faces
#: with the soup's area over alpha^2 by a factor of the file's own (1.4 on a closed wing plate, 2.8-3.4 on an aircraft of
#: open surfaces). The factor is read on a probe wrap at PROBE_ALPHAS x the first size (about 1/64 of its faces; skipped
#: when even FACES_K_MAX would fit); the first wrap's faces are predicted as that factor x FACES_MARGIN x area / alpha^2,
#: priced at WRAP_S_PER_MFACE x (faces / 1 M)^WRAP_S_EXP seconds (the slowest file measured), and when that is more than
#: the wrap's planned time the first size is made coarser to fit - by the square root of the overshoot, never past
#: ALPHA_MAX_SHARE of the diagonal - and said. Sizes and counts only: the same file and time give the same size on any
#: machine. Lab sweep, batch 001: an aircraft of open surfaces (5.4 m) wrapped at 5.4 mm did not finish in 30 minutes
#: (a probe at 43 mm: 76,902 faces in 19 s; at 21 mm: 373,208 in 112 s)
RULE_TIME = "WALL-tmp3"
PROBE_ALPHAS = 8.0
#: the probe's own time limit, against the first wrap's planned time (it makes about 1/64 of its faces)
PROBE_TIME_SHARE = 0.25
FACES_MARGIN = 1.25
FACES_K_MAX = 4.0
#: the probe is skipped only when the first wrap, priced at FACES_K_MAX, would use at most this share of its time: a
#: file far slower per face than the price still fits (lab sweep, batch 001: a 0.44 mm wrap priced near 5 minutes did
#: not finish in 18; a thin open tube measured about 10 times its price)
PROBE_SKIP_SHARE = 0.1
WRAP_S_PER_MFACE = 450.0
WRAP_S_EXP = 1.3


def wrap_seconds(faces: float) -> float:
    """WALL-tmp3: the priced seconds of a wrap whose skin has `faces` faces."""
    return WRAP_S_PER_MFACE * (max(0.0, float(faces)) / 1e6) ** WRAP_S_EXP


def faces_for_seconds(seconds: float) -> float:
    """WALL-tmp3: the most skin faces a wrap priced at `seconds` may make."""
    return 1e6 * (max(0.0, float(seconds)) / WRAP_S_PER_MFACE) ** (1.0 / WRAP_S_EXP)


#: WALL-tmp14, THE FIRST WRAP IS PRICED FROM COUNTS: a wrap's seconds = PRICE_MARGIN x (a start-up term + a term for the
#: soup it reads + a term for the skin it makes, faces^PRICE_FACE_EXP), fitted on the sweep's logged wraps at the
#: standard offset (146 runs, batches 001/002 and the owner parts: measured / priced p50 0.86, p90 1.33 - the margin).
#: The probe's own seconds are never read: a probe of 8-9 thousand faces is mostly program start-up, and scaling its
#: time as if per face made both owner parts wrap at twice their planned size on loaded sweep VMs (a wrap at alpha
#: rounds inside corners and sets sharp edges back by about alpha). Sizes and counts only - the same file and deadline
#: plan the same wrap on any machine; the wrap's clock stays the safety stop (a size too slow there goes one size
#: coarser, said): files far slower per face than the price (a thin plate read from a few thousand large triangles,
#: 3-4.5 x) are caught there
RULE_PRICE = "WALL-tmp14"
PRICE_START_S = 63.4
PRICE_S_PER_MSOUP = 107.3
PRICE_S_PER_MFACE = 196.6
PRICE_FACE_EXP = 1.15
PRICE_MARGIN = 1.33
#: ...and a first wrap is always allowed at least this many faces (about its start-up time): a short share never makes
#: the first size the coarsest allowed through the price's fixed terms alone
PRICE_FACES_FLOOR = 50_000
#: WRAP-SIZE-1 (Areen, 6 Dec): THE WRAP IS MADE AT THE SIZE THE PART NEEDS - its own rule (sizes(), from the diagonal),
#: never coarsened to fit a time price (WALL-tmp3/14) nor a finer gap wrap refused for its predicted time; slower is
#: fine, a wrap is stopped only on a real stall or crawl (the watch, WATCH-1) or far past its counted faces (WALL-tmp29,
#: a count). b001_012: priced at 202 s it was allowed 50,000 faces and wrapped at 3.67 mm against the rule's 0.46 mm -
#: the wall 4 mm off the CAD, its sharp edges 5 mm at p95, refused by the fidelity gate. PRICED_SIZE = [True] restores
#: the price.
PRICED_SIZE = [False]


def wrap_price(faces: float, soup_triangles: float) -> float:
    """WALL-tmp14: the priced seconds of a wrap making `faces` faces from a soup of `soup_triangles`."""
    return PRICE_MARGIN * (PRICE_START_S + PRICE_S_PER_MSOUP * max(0.0, float(soup_triangles)) / 1e6
                           + PRICE_S_PER_MFACE * (max(0.0, float(faces)) / 1e6) ** PRICE_FACE_EXP)


def faces_for_price(seconds: float, soup_triangles: float) -> float:
    """WALL-tmp14: the most skin faces a wrap of this soup may make in `seconds` (at least PRICE_FACES_FLOOR)."""
    room = float(seconds) / PRICE_MARGIN - PRICE_START_S - PRICE_S_PER_MSOUP * max(0.0, float(soup_triangles)) / 1e6
    f = 1e6 * (max(0.0, room) / PRICE_S_PER_MFACE) ** (1.0 / PRICE_FACE_EXP)
    return max(float(PRICE_FACES_FLOOR), f)


#: WALL-tmp20: OPEN SHEETS. A file whose edges are open on more than SHEET_OPEN_SHARE of them (at least SHEET_MIN_OPEN)
#: is surfaces with no thickness (a stiffened panel structure drawn as sheets: lab 044, 47% open). When its wrap goes
#: inside (the hollow
#: guard), that is not a leak to seal: the flow sees both faces of every sheet. The wrap is kept at that size - each sheet
#: wrapped on both sides, 2 offsets thick - never escalated to seal (044: escalated to 61 mm, the stiffeners bridged,
#: 25% of the wall a cell off), at no finer than SHEET_CELL_SHARE of the plan's wall cell (the wrap rounds about 0.65 of
#: its size: under one wall cell)
SHEET_RULE = "WALL-tmp20"
SHEET_OPEN_SHARE = 0.1
SHEET_MIN_OPEN = 200
SHEET_CELL_SHARE = 0.6
#: WALL-tmp32, A SURFACE DRAWN WITH NO THICKNESS GETS THE THINNEST THICKNESS THE WALL CELL CAN CARRY: a sheet the flow
#: wets on both sides is wrapped two-sided, centred on the sheet, SHEET_THICK_SHARE of the plan's wall cell thick (a
#: smaller typed wall size gives a thinner sheet), and in a file of sheets the wrap is never finer than
#: SHEET_CELL_SHARE of the wall cell. Before, the two sides sat two wrap offsets apart (b001_002, an open fuselage
#: barrel of skin, frames and stringers: about 1.06 mm on a 32.8 mm wall cell) and the re-mesh read 81% of the wall as
#: thin: 20 million triangles, the hex core refused. Faces drawn with real thickness (closed pieces of the file) are
#: still laid back onto the file. Said once with the number
SHEET_THICK_RULE = "WALL-tmp32"
SHEET_THICK_SHARE = 0.25


def open_edge_share(F: np.ndarray, *, least: int = 0) -> float:
    """The share of a welded triangle set's edges that only one triangle has (0 when fewer than `least` are: a
    coarse closed body with one face missing is not a file of sheets)."""
    F = np.asarray(F, np.int64)
    if not len(F):
        return 0.0
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    _u, cnt = np.unique(E, axis=0, return_counts=True)
    n_open = int((cnt == 1).sum())
    return float(n_open) / float(len(cnt)) if n_open >= int(least) else 0.0


def closed_piece_faces(F: np.ndarray) -> np.ndarray:
    """WALL-tmp32: per triangle, whether it belongs to a piece of the welded triangle set (joined by shared edges) that
    has no open edge - a piece drawn with real thickness, not a sheet."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    F = np.asarray(F, np.int64)
    if not len(F):
        return np.zeros(0, bool)
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(len(F)), 3)
    u, inv, cnt = np.unique(E, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    # triangles sharing an edge are one piece
    order = np.argsort(inv, kind="stable")
    e_sorted, t_sorted = inv[order], owner[order]
    same = e_sorted[1:] == e_sorted[:-1]
    a, b = t_sorted[:-1][same], t_sorted[1:][same]
    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(F), len(F)))
    _n, lab = connected_components(g, directed=False)
    open_tri = owner[cnt[inv] == 1]
    bad = np.zeros(int(lab.max()) + 1, bool)
    bad[lab[open_tri]] = True
    return ~bad[lab]


def sheet_thickness_words(thickness_mm: float) -> str:
    """WALL-tmp32's sentence."""
    return (f"The surfaces drawn with no thickness were given {float(thickness_mm):.2g} mm so the flow can pass on both "
            "sides; a finer wall size gives a thinner sheet.")


def _rule_size(rec: dict, alpha: float, predicted: float) -> dict:
    """WRAP-SIZE-1: the first size is the part's own rule's; its counted faces are the plan WALL-tmp29 holds it to."""
    rec.update(faces_predicted=int(predicted), alpha_mm=round(alpha, 6), coarser=1.0, sized_by="part rule",
               size_rule="WRAP-SIZE-1", faces_allowed=int(max(predicted, PRICE_FACES_FLOOR)))
    return rec


def first_size(soup_stl: Path, workdir: Path, diag_mm: float, area_mm2: float, *, seconds: float,
               exe: str | None = None, soup_triangles: int | None = None, sheets: bool = False) -> tuple[float, dict]:
    """WALL-tmp3: (the wrap size to start at, its record) - sizes()'s alpha, or coarser so the first wrap's priced time
    fits `seconds`. WALL-tmp14: given `soup_triangles`, priced by wrap_price from counts only (the probe's seconds are
    recorded, never used). WALL-tmp20 (`sheets`): a probe that went inside does not set the size - it is priced as any
    other (record "probe_hollow")."""
    alpha, _offset = sizes(diag_mm)
    counts = soup_triangles is not None
    allowed = faces_for_price(seconds, soup_triangles or 0) if counts else faces_for_seconds(seconds)
    rec: dict = {"rule": RULE_TIME, "seconds": round(float(seconds), 1), "faces_allowed": int(allowed),
                 "alpha_first_mm": round(alpha, 6)}
    if counts:
        rec.update(price_rule=RULE_PRICE, soup_triangles=int(soup_triangles or 0))
        # the probe is skipped when even FACES_K_MAX faces per area would fit the allowed faces
        skip = FACES_K_MAX * area_mm2 / alpha ** 2 <= allowed if alpha > 0 else True
    else:
        skip = alpha <= 0 or (wrap_seconds(FACES_K_MAX * area_mm2 / alpha ** 2) <= PROBE_SKIP_SHARE * float(seconds))
    if alpha <= 0 or area_mm2 <= 0 or skip:
        return alpha, rec
    ap = PROBE_ALPHAS * alpha
    probe_stl = Path(workdir) / "wrap_probe.stl"
    r = run_alphawrap(soup_stl, probe_stl, ap, ap * OFFSET_SHARE,
                      timeout=max(WRAP_MIN_SECONDS, PROBE_TIME_SHARE * float(seconds)), exe=exe)
    hollow = False
    if r.get("ok") and probe_stl.exists():
        # a skin that went inside the body at the probe's size goes inside at every finer size too: the wrap's own
        # escalation starts at the probe's size instead of climbing to it (a thin open tube: four slow wraps saved)
        from meshpipeline.cad.alpha_wrap.mesh_ops import keep_main_outward, read_wall
        Vp, Fp = read_wall(probe_stl)
        Vp, Fp, _kept = keep_main_outward(Vp, Fp)
        hollow = bool(len(Fp)) and bool(hollow_share(Vp, Fp, ap * OFFSET_SHARE)["hollow"])
    probe_stl.unlink(missing_ok=True)
    if hollow and sheets:
        rec["probe_hollow"] = True
    elif hollow:
        rec["probe"] = {"alpha_mm": round(ap, 6), "faces": r.get("faces"), "hollow": True}
        a = min(ap, ALPHA_MAX_SHARE * float(diag_mm))
        rec.update(alpha_mm=round(a, 6), coarser=round(a / alpha, 3))
        return a, rec
    if not (r.get("ok") and r.get("faces")):
        rec["probe"] = {"alpha_mm": round(ap, 6), "failed": str(r.get("why") or "no faces")}
        if r.get("by_clock") or r.get("stuck"):
            # even the probe's size did not finish in its share (WATCH-1: or the watch found it stuck): the wrap starts
            # there (said: a trip, WALL-tmp21)
            a = min(ap, ALPHA_MAX_SHARE * float(diag_mm))
            rec["probe"]["by_clock" if r.get("by_clock") else "stuck"] = True
            if r.get("stuck"):
                rec["probe"]["watch"] = r.get("watch")
            rec.update(alpha_mm=round(a, 6), coarser=round(a / alpha, 3))
            return a, rec
        # no reading: the usual size, the wrap's own clock the backstop as before
        return alpha, rec
    k = float(r["faces"]) * ap ** 2 / area_mm2
    rec["probe"] = {"alpha_mm": round(ap, 6), "faces": r.get("faces"), "faces_per_area": round(k, 4)}
    if counts:
        # WALL-tmp21: a second probe at half the size - the faces a detailed part makes grow faster than alpha^-2 at
        # coarse sizes (owner shape B: 9,160 faces at 6.99 mm, 281,298 at 1.75 mm - 1.5 x the alpha^-2 reading; its
        # first wrap priced 244 s ran past 304 s). A count: the same file gives the same reading on any machine
        ap2 = ap / 2.0
        r2 = run_alphawrap(soup_stl, probe_stl, ap2, ap2 * OFFSET_SHARE,
                           timeout=max(WRAP_MIN_SECONDS, PROBE_TIME_SHARE * float(seconds)), exe=exe)
        probe_stl.unlink(missing_ok=True)
        if r2.get("ok") and r2.get("faces"):
            k2 = float(r2["faces"]) * ap2 ** 2 / area_mm2
            rec["probe"].update(half_alpha_mm=round(ap2, 6), half_faces=r2.get("faces"),
                                half_faces_per_area=round(k2, 4), half_seconds_measured=round(float(r2.get("seconds")
                                                                                                    or 0.0), 1))
            k = max(k, k2)
        elif r2.get("by_clock"):
            # (a trip: the one-probe reading is used, said with the wrap)
            rec["probe"]["half_by_clock"] = True
        elif r2.get("stuck"):
            # WATCH-1: the half-size probe stuck - the one-probe reading is used, said with the wrap
            rec["probe"].update(half_stuck=True, half_watch=r2.get("watch"))
    predicted = FACES_MARGIN * k * area_mm2 / alpha ** 2
    by_faces = max(1.0, float(np.sqrt(predicted / max(allowed, 1.0))))
    # ...and by the probe's own time: some files wrap far slower per face (a thin open tube: 14,714 faces in 25 s at
    # 3.5 mm, and 0.47 mm unfinished after 365 s). The time it measured, scaled as faces^WRAP_S_EXP ~ alpha^-2.6, must
    # fit too; this reading is the machine's, so it is taken on a ladder of sizes (steps of sqrt 2) - small swings in
    # the clock give the same size
    ps = float(r.get("seconds") or 0.0)
    by_time = 1.0
    if counts:
        # WALL-tmp14: the probe's seconds are recorded only. WALL-tmp21: the size is taken on the ladder of sizes (the
        # diagonal's, times LADDER_STEP) - plans a hair apart give the same wrap (joined tree 2: 2.0298 and 2.0195 mm
        # from 202.1 and 203.3 planned seconds, two walls)
        rec["probe"]["seconds_measured"] = round(ps, 1)
        k = int(np.ceil(np.log(by_faces) / np.log(LADDER_STEP) - LADDER_TOL)) if by_faces > 1.0 else 0
        by_faces = float(LADDER_STEP ** max(0, k))
        rec["ladder_step"] = max(0, k)
        if not PRICED_SIZE[0]:
            return alpha, _rule_size(rec, alpha, predicted)
        a = min(alpha * by_faces, ALPHA_MAX_SHARE * float(diag_mm))
        rec.update(faces_predicted=int(predicted), alpha_mm=round(a, 6), coarser=round(a / alpha, 3),
                   priced_s=round(wrap_price(predicted / (a / alpha) ** 2, soup_triangles or 0), 1))
        return a, rec
    if not PRICED_SIZE[0]:
        rec["probe"]["seconds"] = round(ps, 1)
        return alpha, _rule_size(rec, alpha, predicted)
    if ps > 0:
        need = PROBE_ALPHAS * (ps / max(float(seconds), 1.0)) ** (1.0 / (2.0 * WRAP_S_EXP))
        if need > 1.0:
            by_time = float(np.sqrt(2.0) ** np.ceil(np.log(need) / np.log(np.sqrt(2.0)) - 1e-9))
    rec["probe"]["seconds"] = round(ps, 1)
    a = min(alpha * max(by_faces, by_time), ALPHA_MAX_SHARE * float(diag_mm))
    rec.update(faces_predicted=int(predicted), alpha_mm=round(a, 6), coarser=round(a / alpha, 3),
               by_time=bool(by_time > by_faces))
    return a, rec


@dataclass
class Wrapped:
    """The skin that stayed outside, and how it was got."""
    V: np.ndarray
    F: np.ndarray
    alpha: float
    offset: float
    record: dict = field(default_factory=dict)


def wrap_outside(soup_stl: Path, workdir: Path, diag_mm: float, *, timeout: float, exe: str | None = None,
                 alpha: float | None = None, sheets: bool = False, stop: float | None = None,
                 faces_plan: float | None = None, sheet_offset: float | None = None) -> Wrapped:
    """THE WRAP THAT STAYS OUTSIDE: alpha from the diagonal (or `alpha`, WALL-tmp3's first size for the time, with the
    offset its OFFSET_SHARE - a wrap far coarser than its offset runs many times longer); when the hollow guard reads
    the skin as a double wall, alpha doubles (offset kept) up to ALPHA_MAX_SHARE of the diagonal. Raises WrapRefused
    (open surfaces, or the program failing) with plain words. (LAD-cfd-tmp21's fixed 5-minute first wrap is replaced by
    WALL-tmp3: the probe sizes the first wrap, the clock is the backstop.)"""
    from meshpipeline.cad.alpha_wrap.mesh_ops import keep_main_outward, read_wall
    workdir = Path(workdir)
    a0, offset = sizes(diag_mm)
    if alpha is not None and float(alpha) > a0:
        offset = float(alpha) * OFFSET_SHARE
    alpha = max(a0, float(alpha or 0.0))
    if sheets and sheet_offset:
        # WALL-tmp32: a file of sheets is wrapped half the sheet thickness off each face (kept through every step)
        offset = max(offset, float(sheet_offset))
    amax = ALPHA_MAX_SHARE * float(diag_mm)
    steps: list[dict] = []
    # WALL-tmp21: `timeout` is the plan's (a number); `stop` the run's real end (time.monotonic()), the safety stop only
    deadline = min(time.monotonic() + float(timeout), float(stop) if stop is not None else float("inf"))
    force_last = False
    while True:
        out_stl = workdir / "wrap_skin.stl"
        # WALL-tmp3: the clock is read BEFORE each wrap. A size that may still go coarser gets SLOW_TRY_SHARE of what
        # is left, so a wrap too slow at it leaves time for a coarser one (the last size allowed gets all of it); none
        # is started with less than WRAP_MIN_SECONDS left (lab sweep: a second wrap started after the clock ran out
        # and was refused "within -1 minutes")
        # WATCH-1: under the progress watch no clock moves the wrap to a coarser size; only a stuck size does
        left = float("inf") if WATCHED[0] else deadline - time.monotonic()
        coarser_left = alpha * TIME_STEP <= amax * 1.0001
        at_last = alpha >= amax * 0.9999
        if left < WRAP_MIN_SECONDS or force_last:
            # WALL-tmp13: the clock is only the safety stop - when it trips, the wrap goes on at the size it reached
            # (one size coarser when the last one was too slow, set below), given WRAP_MIN_SECONDS, said as made
            # coarser for the time; WALL-tmp17: a wrap that gives nothing in it is tried again twice as coarse.
            # WALL-tmp21: never refused for time - with no time at all the wrap starts at the coarsest size the plan
            # allows, and that size is always given LAST_WRAP_S
            if not steps and not at_last:
                alpha, at_last = amax, True
                offset = max(offset, alpha * OFFSET_SHARE)
            coarser_left = False
            last_for_time = True
        else:
            last_for_time = False
        if last_for_time:
            given = LAST_WRAP_S if at_last else WRAP_MIN_SECONDS
        else:
            # WALL-tmp17: the first try (priced to the stage's plan) is stopped only at FIRST_STOP_SHARE - the safety
            # stop sits past the plan, not on it; WALL-tmp21: every later size (the planned next one after a stop, or a
            # hollow skin's coarser one) gets all that is left - no clock-cut shares
            given = max(WRAP_MIN_SECONDS, FIRST_STOP_SHARE * left) if coarser_left and not steps else left
        # WALL-tmp29: every size but the coarsest allowed is held to its plan's faces (the coarsest always runs to its end)
        if faces_plan and not at_last:
            r = run_alphawrap(soup_stl, out_stl, alpha, offset, timeout=given, exe=exe, faces_plan=float(faces_plan))
        else:
            r = run_alphawrap(soup_stl, out_stl, alpha, offset, timeout=given, exe=exe)
        step = {"alpha_mm": alpha, "offset_mm": offset, "seconds": r.get("seconds"), "faces": r.get("faces")}
        if r.get("beyond"):
            step["beyond_plan"] = True
        if last_for_time:
            step["last_size_for_time"] = True
        if last_for_time and len(steps) == 0 and at_last and float(alpha) > a0 * 1.0001:
            step["coarsest_for_time"] = True
        steps.append(step)
        if not r["ok"] and r.get("stuck"):
            # WATCH-1: this size stalled or crawled (never a clock): it alone fails, the next planned coarser size
            # runs; said with the watch's sentence. At the coarsest size allowed: the wrap is stuck, said as such
            step.update(stuck=True, watch=r.get("watch"))
            if not at_last:
                alpha = min(alpha * TRIP_STEP, amax)
                offset = max(offset, alpha * OFFSET_SHARE)
                continue
            raise WrapRefused(f"the wrap program made no closed surface of this file even at its coarsest size "
                              f"({alpha:.3g} mm): {r.get('why')}",
                              {"rule": RULE, "steps": steps, "by_clock": False, "stuck": True})
        if not r["ok"] and r.get("by_clock"):
            step["too_slow"] = True
            if not at_last:
                # WALL-tmp3: too slow at this size - coarser (with its own offset: a wrap far coarser than its offset
                # runs many times longer), never past the largest size allowed; said with the delivered wall.
                # WALL-tmp21: the planned next size (TRIP_STEP; doubling once the clock is spent), never one read
                # off the clock, up to the coarsest the plan allows; said
                alpha = min(alpha * (ALPHA_STEP if last_for_time else TRIP_STEP), amax)
                offset = max(offset, alpha * OFFSET_SHARE)
                continue
            if given < LAST_WRAP_S:
                # the coarsest size stopped by what was left: once more with its own LAST_WRAP_S
                force_last = True
                continue
            raise WrapRefused(f"the wrap program made no closed surface of this file even at its coarsest size "
                              f"({alpha:.3g} mm) in {time_words(LAST_WRAP_S)}",
                              {"rule": RULE, "steps": steps, "by_clock": False, "stuck": True})
        if not r["ok"]:
            raise WrapRefused(f"the wrap could not be made ({r.get('why')})",
                              {"rule": RULE, "steps": steps, "by_clock": False})
        V, F = read_wall(out_stl)
        V, F, kept = keep_main_outward(V, F)
        guard = hollow_share(V, F, offset)
        step.update(hollow_share=guard["share_under_limit"], pieces=kept.get("pieces"),
                    pieces_dropped=kept.get("pieces_dropped"))
        if not guard["hollow"] or sheets:
            rec = {"rule": RULE, "alpha_mm": alpha, "offset_mm": offset, "steps": steps, "guard": guard,
                   "skin_triangles": int(len(F))}
            if guard["hollow"]:
                # WALL-tmp20: open sheets wrapped on both sides - kept, never escalated to seal
                rec["sheets"] = {"rule": SHEET_RULE, "thickness_mm": round(2.0 * offset, 4),
                                 "hollow_share": guard["share_under_limit"]}
                if sheet_offset:
                    # WALL-tmp32: the rule's thickness, or the wrap's own offset where its size needs a little more
                    rec["sheets"]["thickness_rule"] = SHEET_THICK_RULE
                    rec["sheets"]["thickness_asked_mm"] = round(2.0 * float(sheet_offset), 4)
            if len(steps) > 1:
                rec["sealed_openings_up_to_mm"] = round(ALPHA_STEP * alpha, 4)
            if any(s.get("stuck") for s in steps):
                # WATCH-1: a size the watch found stalled was left for the next coarser one - recorded and said
                rec["coarser_for_stuck"] = [s.get("watch") for s in steps if s.get("stuck")]
            if any(s.get("too_slow") or s.get("coarsest_for_time") for s in steps):
                # WALL-tmp3: the one clock-made choice of the wrap (the priced first size did not fit this machine's
                # time); recorded so a repeat run that differs here is read as such
                rec["coarser_for_time"] = True
            return Wrapped(V, F, alpha, offset, rec)
        # REPEATABLE: the escalation is bounded by its sizes (alpha doubles up to ALPHA_MAX_SHARE: at most 5 wraps),
        # never by the clock - the program's own time limit is the backstop, and says so
        if alpha * ALPHA_STEP > amax * 1.0001:
            share = 100.0 * ALPHA_MAX_SHARE
            raise WrapRefused(OPEN_SURFACES.format(alpha=f"{alpha:.3g}", share=share),
                              {"rule": RULE, "steps": steps, "guard": guard, "open_surfaces": True})
        alpha *= ALPHA_STEP


#: LAD-cfd-tmp16: THE SMALLEST GAP THAT CLOSES THE BODY. After the wrap that stays outside, smaller gaps are judged by
#: flooding the drawn file on a voxel grid (LAD-cfd-tmp20: cheap tests, not wraps); at most ONE finer wrap is made, at
#: the smallest size the floods held, never below GAP_FLOOR_STEPS halvings of the first size
GAP_RULE = "LAD-cfd-tmp16"
GAP_FLOOR_STEPS = 3
#: a skin's faces grow as 1 / alpha^2; a finer wrap predicted past this many faces is not made (said): every stage after
#: the wrap (projection, re-mesh, gate, layers) costs in proportion (lab hull: a 3.7 M-face wrap did not finish in 30 min)
SKIN_FACES_MAX = 2_500_000
#: a smaller wrap LEAKED when its enclosed volume falls short of the held wrap's by more than this many held wrap sizes
#: times the held skin's area: carving finer concave detail removes at most a layer about one wrap size deep over the
#: skin; air let inside the body through a gap removes the body's hollow
LEAK_LAYER_ALPHAS = 1.0
#: LAD-cfd-tmp20, THE GAPS ARE JUDGED BY FLOODS: the file drawn on a voxel grid of at most GAP_FLOOD_VOXELS (a voxel at
#: most a wrap size / GAP_JUDGE_VOXELS); per size, the walls grown that far, the air flooded from the border and grown
#: back - the body closed at that size. A size the grid cannot resolve (under GAP_JUDGE_VOXELS voxels) is not judged
RULE_FLOOD = "LAD-cfd-tmp20"
GAP_FLOOD_VOXELS = 32_000_000
GAP_JUDGE_VOXELS = 4.0
#: the sizes judged: half-octave steps down from the first
GAP_FLOOD_STEP = float(np.sqrt(2.0))
#: ...and the one finer wrap is made only when it is predicted (the first wrap's seconds x the faces' growth) under this,
#: and when it is at least this much finer than the first (else the first stands)
GAP_WRAP_MAX_S = 300.0
GAP_MIN_GAIN = 0.8
#: ...and its skin at most this many times the first's faces: every stage after the wrap costs in proportion (the
#: external batch: a rotor delivered in 31 minutes ran past 45 with the gap stepped down by repeated wraps)
GAP_FACES_GROWTH_MAX = 2.0
#: the finer wrap's own limit: this many times its prediction (never under 60 s)
GAP_WRAP_LIMIT_X = 2.0


def _skin_reading(V: np.ndarray, F: np.ndarray) -> tuple[float, float]:
    """(enclosed volume, area) of a wrap's outward skin, mm^3 and mm^2."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import volumes
    T = V[F]
    a = 0.5 * float(np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1).sum())
    return float(np.abs(volumes(V, F)).sum()), a


def flood_closed(V: np.ndarray, F: np.ndarray, alphas: list[float], *, voxels: int | None = None) -> dict:
    """LAD-cfd-tmp20: per wrap size in `alphas` (mm), the volume the file encloses once every gap narrower than about
    2 x that size is closed - the file drawn on a voxel grid, its walls grown by the size, the air flooded from the
    grid's border and grown back by it. {"voxel_mm", "seconds", "sizes": [{"alpha_mm", "judged", "enclosed_mm3"}]};
    a size under GAP_JUDGE_VOXELS voxels is not judged. Bounded by the grid's voxels, never the clock."""
    from scipy import ndimage

    from meshpipeline.engines import cad_fidelity as CF
    t0 = time.monotonic()
    V = np.asarray(V, float)
    F = np.asarray(F, np.int64)
    out: dict = {"rule": RULE_FLOOD, "sizes": []}
    if not len(F) or not alphas:
        return out
    c = V[F]
    lo, hi = V.min(axis=0), V.max(axis=0)
    span = np.maximum(hi - lo, 1e-12)
    voxels = int(voxels or GAP_FLOOD_VOXELS)
    h = min(alphas) / GAP_JUDGE_VOXELS
    plan = None
    for _ in range(40):
        pad = int(np.ceil(max(alphas) / h)) + 3
        dims = np.ceil(span / h).astype(np.int64) + 2 * pad + 1
        if float(np.prod(dims.astype(float))) <= voxels:
            plan = CF._raster_rows(c, h)
            if plan[-1] <= 4 * CF.SKIN_MAX_RASTER_POINTS:
                break
            plan = None
        h *= 1.25
    if plan is None:
        out["why"] = "the part does not fit the flood's grid"
        return out
    origin = lo - pad * h
    solid = np.zeros(tuple(int(d) for d in dims), dtype=bool)
    A, along, across, foot, n_al, n_ac, _total = plan
    cum = np.cumsum((n_ac + 1) * (n_al + 2) // 2 + n_al // 2 + n_ac + 1)
    start = 0
    while start < len(A):
        before = int(cum[start - 1]) if start else 0
        end = max(start + 1, int(np.searchsorted(cum, before + 2_000_000, side="right")))
        sl = slice(start, end)
        p = CF._raster_points(A[sl], along[sl], across[sl], foot[sl], n_al[sl], n_ac[sl])
        idx = np.clip(np.floor((p - origin) / h).astype(np.int64), 0, dims - 1)
        solid[idx[:, 0], idx[:, 1], idx[:, 2]] = True
        start = end
    d_wall = ndimage.distance_transform_edt(~solid).astype(np.float32)
    del solid
    for a in alphas:
        r = float(a) / h
        row: dict = {"alpha_mm": round(float(a), 6), "judged": bool(r >= GAP_JUDGE_VOXELS * 0.999)}
        if row["judged"]:
            grown = d_wall <= r
            lab, _n = ndimage.label(~grown)
            air = lab == lab[0, 0, 0]
            del lab, grown
            back = ndimage.distance_transform_edt(~air) <= r
            del air
            row["enclosed_mm3"] = round(float((~back).sum()) * h ** 3, 3)
        out["sizes"].append(row)
    out.update(voxel_mm=round(float(h), 6), grid=[int(d) for d in dims], seconds=round(time.monotonic() - t0, 1))
    return out


def smallest_gap(soup_stl: Path, workdir: Path, held: Wrapped, *, floor_alpha: float = 0.0,
                 exe: str | None = None, timeout: float = 600.0, soup: tuple | None = None,
                 seconds: float | None = None) -> Wrapped:
    """LAD-cfd-tmp16 / tmp20: THE SMALLEST GAP THAT CLOSES THE BODY. The wrap that stayed outside (`held`) seals every
    gap under 2 alpha, whatever the body's real leaks are; features wider than the true leaks but under that (a joint
    groove) are rounded off. Smaller sizes (half-octave steps down to GAP_FLOOR_STEPS halvings, and `floor_alpha`) are
    judged by floods of the drawn file (`soup` = (points, triangles), else read from `soup_stl`): a size holds when the
    body it closes falls short of the first size's by no more than LEAK_LAYER_ALPHAS x the held wrap size x the held
    skin's area; the stepping stops at the first leak. Then ONE finer wrap at the smallest size that held, made only
    when it is predicted under GAP_WRAP_MAX_S, SKIN_FACES_MAX faces and GAP_FACES_GROWTH_MAX x the first's faces, and
    is at least GAP_MIN_GAIN finer; it is checked
    as before (the hollow guard and the volume). Returns the finer wrap when it held (`held` itself otherwise), its
    record carrying "gap": the floods, the wrap, the gap used and why it was not smaller. WALL-tmp3: the finer wrap is
    not started when its predicted time is past `seconds` (the stage's plan for it) or when under WRAP_MIN_SECONDS of
    `timeout` (what is left of the wrap's share) remain; its own limit never runs past that share."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import keep_main_outward, read_wall
    workdir = Path(workdir)
    a0, offset = held.alpha, held.offset
    vol0, area0 = _skin_reading(held.V, held.F)
    faces0 = max(int(len(held.F)), 1)
    lowest = max(a0 / ALPHA_STEP ** GAP_FLOOR_STEPS, float(floor_alpha))
    steps = list(held.record.get("steps") or [])
    # WALL-tmp13: the first wrap's time PRICED from its faces (wrap_seconds), never as measured - the same file plans
    # the same finer wrap on an idle machine and a loaded one; the finer wrap's own limit is only the safety stop
    t_first = wrap_seconds(faces0)
    leak_mm3 = LEAK_LAYER_ALPHAS * a0 * area0
    gap: dict = {"rule": GAP_RULE, "first_alpha_mm": round(a0, 6), "volume_mm3": round(vol0, 3),
                 "leak_volume_mm3": round(leak_mm3, 3), "tries": []}
    # a wrap size that already leaked on the way up (the hollow guard) bounds the stepping from below
    leaked = max((float(s["alpha_mm"]) for s in steps[:-1] if s.get("hollow_share") is not None
                  and float(s["hollow_share"]) > HOLLOW_SHARE), default=None)
    # the one finer wrap's bounds first - its time, its faces, the floor: no flood is spent on a size never wrapped
    # WRAP-SIZE-1: no time bound on the finer wrap unless the price is restored (its counts still bound it)
    by_time = a0 * float(np.sqrt(t_first / GAP_WRAP_MAX_S)) if t_first > 0 and PRICED_SIZE[0] else 0.0
    by_faces = max(a0 * float(np.sqrt(faces0 / SKIN_FACES_MAX)), a0 / float(np.sqrt(GAP_FACES_GROWTH_MAX)))
    bound = max(by_time, by_faces, lowest)
    bound_why = "time" if bound == by_time else ("faces" if bound == by_faces else "floor")
    stop = ""
    alpha = a0
    sizes_ = [a0]
    if bound >= a0 * GAP_MIN_GAIN:
        stop = bound_why
        if bound_why != "floor":
            gap["faces_predicted"] = int(faces0 * (a0 / bound) ** 2)
    else:
        while sizes_[-1] / GAP_FLOOD_STEP > bound * 1.0001 and (leaked is None or sizes_[-1] / GAP_FLOOD_STEP > leaked):
            sizes_.append(sizes_[-1] / GAP_FLOOD_STEP)
        if (leaked is None or bound > leaked) and sizes_[-1] / bound > 1.05:
            sizes_.append(bound)
    if len(sizes_) < 2:
        stop = stop or ("leak" if leaked is not None else "floor")
    else:
        if soup is None:
            Vs, Fs = read_wall(Path(soup_stl))
        else:
            Vs, Fs = soup
        fl = flood_closed(Vs, Fs, sizes_)
        gap["flood"] = fl
        rows = fl.get("sizes") or []
        ref = rows[0].get("enclosed_mm3") if rows and rows[0].get("judged") else None
        if ref is None:
            stop = "coarse"
        for row in rows[1:]:
            if ref is None:
                break
            if not row.get("judged"):
                stop = "coarse"
                break
            if float(ref) - float(row["enclosed_mm3"]) > leak_mm3:
                leaked = float(row["alpha_mm"])
                stop = "leak"
                break
            alpha = float(row["alpha_mm"])
        else:
            stop = stop or ("leak" if leaked is not None and alpha > bound * 1.0001 else bound_why)
        if alpha < a0 and stop in ("time", "faces"):
            gap["faces_predicted"] = int(faces0 * (a0 / alpha) ** 2)
    best = held
    predicted_s = t_first * (a0 / alpha) ** 2
    if alpha < a0 * GAP_MIN_GAIN and seconds is not None and predicted_s > float(seconds) and PRICED_SIZE[0]:
        # WALL-tmp3: the finer wrap is not started past the stage's plan for it - said as "time" (WALL-tmp13: by the
        # plan only; what is left on the clock is not read here)
        stop = "time"
        gap.update(faces_predicted=int(faces0 * (a0 / alpha) ** 2), predicted_s=round(predicted_s, 1))
        alpha = a0
    if alpha < a0 * GAP_MIN_GAIN:
        limit = (min(max(60.0, GAP_WRAP_LIMIT_X * predicted_s), max(WRAP_MIN_SECONDS, float(timeout)))
                 if PRICED_SIZE[0] else max(WRAP_MIN_SECONDS, float(timeout)))
        out_stl = workdir / "wrap_skin_try.stl"
        # WALL-tmp29: held to its predicted faces
        r = run_alphawrap(soup_stl, out_stl, alpha, offset, timeout=limit, exe=exe,
                          faces_plan=faces0 * (a0 / alpha) ** 2, beyond_then="so the wrap already made was kept")
        t = {"alpha_mm": round(alpha, 6), "seconds": r.get("seconds"), "faces": r.get("faces"),
             "predicted_s": round(predicted_s, 1)}
        if r.get("beyond"):
            t["beyond_plan"] = True
        gap["tries"].append(t)
        if not r["ok"]:
            # the program failing (or its own clock) at a finer size is no leak: the held wrap stands, and is said
            t["failed"] = str(r.get("why") or "")
            if r.get("stuck"):
                t["watch"] = r.get("watch")       # WATCH-1: said with the wall
            stop = "failed"
        else:
            V, F = read_wall(out_stl)
            V, F, _kept = keep_main_outward(V, F)
            vol, _area = _skin_reading(V, F)
            guard = hollow_share(V, F, offset)
            t.update(volume_mm3=round(vol, 3), hollow_share=guard["share_under_limit"])
            if guard["hollow"] or vol0 - vol > leak_mm3:
                t["leaked"] = True
                leaked = alpha
                stop = "leak"
            else:
                out_stl.replace(workdir / "wrap_skin.stl")
                best = Wrapped(V, F, alpha, offset, {**held.record, "alpha_mm": alpha, "guard": guard,
                                                     "skin_triangles": int(len(F))})
    gap.update(alpha_mm=round(best.alpha, 6), sealed_gap_mm=round(2.0 * best.alpha, 4), stopped=stop or "floor",
               leaked_at_mm=round(2.0 * leaked, 4) if leaked is not None else None)
    best.record = {**best.record, "gap": gap}
    return best


def gap_words(gap: dict) -> str:
    """What the stepping down found, said after the sealed gap: the smallest that closes the part, or why it was not
    tried smaller."""
    from meshpipeline.cad.alpha_wrap.words import _mm
    if not isinstance(gap, dict) or not gap.get("sealed_gap_mm"):
        return ""
    stop = gap.get("stopped")
    if stop == "leak" and gap.get("leaked_at_mm"):
        return f"That is the smallest gap that keeps your part closed: at {_mm(gap['leaked_at_mm'])} air got inside it."
    if stop in ("faces", "time"):
        return "A smaller gap was not tried: the wrapped surface would have been too large to mesh in a sensible time."
    if stop == "coarse":
        return "Smaller gaps were not checked: the part is too large to check them quickly."
    if stop == "failed":
        return "A smaller gap could not be tried: the finer wrap did not finish."
    return "Your part stays closed at that size; it was not tried smaller."


__all__ = ["ALPHA_MAX_SHARE", "ALPHA_SHARE", "BINARY", "GAP_RULE", "HOLLOW_SHARE", "HOLLOW_THICK", "OFFSET_SHARE",
           "RULE", "RULE_FLOOD", "WrapRefused", "Wrapped", "binary", "flood_closed",
           "gap_words", "hollow_share", "run_alphawrap", "sizes", "smallest_gap", "wrap_outside"]
