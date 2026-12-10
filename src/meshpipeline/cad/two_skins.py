# Responsibility: A SURFACE FILE THAT IS BOTH SIDES OF A SHEET (SURF-20): loose faces (no solid) that come in pairs
# facing each other at a near-even distance - the sheet's two skins - with the thin faces between them its edges.
# Found by rays fired both ways along each face's normal over the file's own tessellation; each pair's mid-faces made
# by the solid route's own machinery (cad/midsurface: the half-offsets of the two faces where they overlap, the offset
# of one free-form skin, a mid-face fitted through the midpoints), with no closed solid needed. The surface route then
# meshes the mid-faces as it meshes any surface (sewing, clean-up, gaps closed), at the measured thickness.
# Boundaries: geometry only, deterministic (a fixed seed), no model call, no store. Never raises from read(): a file
# that is not two skins, or whose pairs give no mid-face, reads None and the surface route goes on as before.
# Collaborates with: engines/surface_run.py (calls read, says what was found), cad/midsurface.py (mid-faces),
# cad/fea_measure.py and cad/fea_features.py (the labelled tessellation and the ray caster), cad/shell_pairs.py.
"""TWO SKINS OF A SHEET (SURF-20).

A face A and a face B are the two skins of one sheet when rays fired from A along its normal (either way: a loose
face's normal side is the file's, not the material's) first meet B nearly head on (normals within PAIR_DEG) at a
distance that is the same, within EVEN_SPREAD, wherever it is read. The file is two skins of a sheet when such pairs
cover SKIN_SHARE of its area once its edges (unpaired faces about one thickness wide) are set aside, and the
thickness is thin for the sheet (THIN_SHARE of its size). A face with no partner and wider than an edge is LEFT:
it is not meshed, and the run says so.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

import numpy as np

from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

RULE = "SURF-20"
#: rays read the pairs, spread over the faces by area, at least MIN_FACE_RAYS on every face; a fixed seed
RAYS = 12_000
MIN_FACE_RAYS = 16
#: a ray looks for the far skin at most this share of the file's diagonal away (a sheet is thin for its part)
REACH_SHARE = 0.1
#: the far skin is met nearly head on: the two normals within this angle (either sense)
PAIR_DEG = 12.0
#: B is A's partner when at least PAIR_MIN_RAYS and PAIR_SHARE of A's readings land on B
PAIR_MIN_RAYS = 3
PAIR_SHARE = 0.15
#: the pair's readings agree within this share of their median (an even sheet; a stamped sheet thins a little in its
#: draws, so wider than the solid route's 2%)
EVEN_SPREAD = 0.15
#: a reading under this share of the file's diagonal is the face itself or a face lying on it: read through
FLOOR_SHARE = 1e-5
#: the file is two skins when the pairs hold this share of its area, its edges set aside
SKIN_SHARE = 0.6
#: ... and the sheet is thin: its thickness at most this share of its size (the square root of one skin's area)
THIN_SHARE = 0.1
#: an unpaired face no wider than this many thicknesses is an edge of the sheet (its rim, a hole's wall)
EDGE_WALLS = 1.6
#: an unpaired face this small (area under this many thickness squares) is a sliver of the export: set aside, said
SLIVER_WALLS2 = 1.0
#: a pair farther apart than this many times the nearest partner of either face is two walls across a hollow
NEAREST_SLACK = 1.25
#: the sheet's pairs are within this band of its thickness (the area-weighted median of the pairs)
THICK_BAND = (1.0 / 3.0, 3.0)
#: two faces within this share of their distance of each other touch: no sheet's two skins (SURF-20)
TOUCH_SHARE = 0.5
#: the thickness range said is the pairs' at this share and its complement of the area they stand for
SPREAD_SHARE = 0.05
#: the last mid-face maker: points sampled a side, and how far from half a wall from the other face they may lie
MID_SAMPLES = 5
MID_EVEN = 0.1
#: two narrow flat faces (both no wider than EDGE_WALLS thicknesses) facing each other are a slot's or a rim's sides,
#: not the sheet, unless they lie the sheet's thickness apart (within this share)
RIM_SHARE = 0.15


@dataclass
class Pair:
    a: int
    b: int
    thickness_mm: float
    spread: float
    rays: int


@dataclass
class Skins:
    """What read() found. `mids`: the mid-faces (the file's units) with each one's thickness in mm."""
    faces: int = 0
    pairs: list[Pair] = field(default_factory=list)
    paired: list[int] = field(default_factory=list)
    edges: list[int] = field(default_factory=list)
    left: list[int] = field(default_factory=list)
    slivers: list[int] = field(default_factory=list)
    thickness_mm: float = 0.0
    thickness_lo_mm: float = 0.0
    thickness_hi_mm: float = 0.0
    paired_share: float = 0.0
    area_mm2: float = 0.0
    paired_mm2: float = 0.0           # both skins' paired faces: twice the mid-surface
    left_area_mm2: float = 0.0
    two_skins: bool = False
    why: str = ""
    mids: list = field(default_factory=list)
    mid_t_mm: list[float] = field(default_factory=list)
    mid_pair: list[int] = field(default_factory=list)          # the pair each mid-face is of
    no_mid: list[int] = field(default_factory=list)          # pairs (their index) that gave no mid-face
    spare: list[int] = field(default_factory=list)           # ... of those, pairs whose faces are both met by others
    holes_rounded: int = 0                                    # holes on a slope rounded out (ROUND_HOLES)
    cut_to_both: list[int] = field(default_factory=list)     # pairs whose mid-faces were cut to both skins
    past_skin: list[int] = field(default_factory=list)       # ... pairs whose mid-faces still run past a skin
    past_skin_mm: float = 0.0                                 # ... the farthest any of them runs past, mm
    bridges: int = 0                                          # SURF-22: junctions bridged between pairs' mid-faces
    bridged_mm: float = 0.0                                   # ... their length, mm
    bridge_gap_mm: float = 0.0                                # ... the widest gap bridged, mm
    bridge_kinds: dict = field(default_factory=dict)          # ... {slot / wedge / one against two / corner notch: n}
    bridges_refused: dict = field(default_factory=dict)       # ... {why: n}
    seconds: float = 0.0

    def summary(self) -> dict:
        """The record's view (JSON): counts, thickness, shares and the faces left."""
        return {"rule": RULE, "two_skins": self.two_skins, "why": self.why, "faces": self.faces,
                "pairs": len(self.pairs), "paired_faces": len(self.paired), "edge_faces": len(self.edges),
                "left_faces": [f"Face_{k + 1}" for k in self.left][:50], "left_area_mm2": round(self.left_area_mm2, 1),
                "sliver_faces": len(self.slivers),
                "thickness_mm": round(self.thickness_mm, 4), "thickness_lo_mm": round(self.thickness_lo_mm, 4),
                "thickness_hi_mm": round(self.thickness_hi_mm, 4), "paired_share": round(self.paired_share, 4),
                "area_mm2": round(self.area_mm2, 1), "mid_faces": len(self.mids),
                "pairs_without_mid": len(self.no_mid), "spare_pairs": len(self.spare),
                "holes_rounded": self.holes_rounded,
                "mids_cut_to_both_skins": len(self.cut_to_both),
                "pairs_past_a_skin": len(self.past_skin),
                "past_skin_faces": sorted({f"Face_{k + 1}" for i in self.past_skin if i < len(self.pairs)
                                           for k in (self.pairs[i].a, self.pairs[i].b)})[:50],
                "past_skin_mm": round(self.past_skin_mm, 3),
                "junctions_bridged": self.bridges, "bridged_mm": round(self.bridged_mm, 1),
                "bridge_kinds": self.bridge_kinds, "bridges_refused": self.bridges_refused,
                "bridge_gap_mm": round(self.bridge_gap_mm, 3),
                "seconds": round(self.seconds, 1)}


def _normals(s) -> np.ndarray:
    a, b, c = (s.xyz[s.tris[:, k]] for k in range(3))
    n = np.cross(b - a, c - a)
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    return n / ln[:, None]


def _rays(s, seed: int = 7) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(origins, unit normals, the triangle each starts on): RAYS spread by area, MIN_FACE_RAYS on every face."""
    rng = np.random.default_rng(seed)
    areas = np.asarray(s.areas, dtype=float)
    ok = areas > 0
    total = float(areas[ok].sum())
    if total <= 0:
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int)
    idx = rng.choice(len(areas), size=RAYS, p=np.where(ok, areas, 0.0) / total)
    more = []
    for lab in np.unique(s.label):
        mine = np.flatnonzero((s.label == lab) & ok)
        if len(mine):
            w = areas[mine] / areas[mine].sum()
            more.append(rng.choice(mine, size=MIN_FACE_RAYS, p=w))
    if more:
        idx = np.concatenate([idx, *more])
    r1, r2 = rng.random(len(idx)), rng.random(len(idx))
    q = np.sqrt(r1)
    t = s.xyz[s.tris[idx]]
    pts = (1 - q)[:, None] * t[:, 0] + (q * (1 - r2))[:, None] * t[:, 1] + (q * r2)[:, None] * t[:, 2]
    return pts, _normals(s)[idx], idx


def _readings(s, faces_n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per ray: (its face, the face across, the distance mm), nan/-1 where it read no skin across. Each ray is
    fired both ways along its triangle's normal; the nearer head-on reading of another face is kept."""
    from meshpipeline.cad import fea_features as ff

    P, N, tri = _rays(s)
    own = s.label[tri]
    diag = float(s.diag)
    reach = REACH_SHARE * diag
    floor = FLOOR_SHARE * diag
    caster = ff._Rays(s, 1e-9)
    tn = _normals(s)
    cos_min = math.cos(math.radians(PAIR_DEG))
    best_d = np.full(len(P), np.nan)
    best_l = np.full(len(P), -1, dtype=np.int64)
    for sign in (1.0, -1.0):
        D = sign * N
        start = P + D * floor
        d, cell = caster.hits(start, D, reach)
        hit = cell >= 0
        lab = np.where(hit, s.label[np.where(hit, cell, 0)], -1)
        cos = np.abs(np.einsum("ij,ij->i", tn[np.where(hit, cell, 0)], N))
        good = hit & (lab != own) & (cos >= cos_min) & np.isfinite(d)
        d = d + floor
        better = good & (np.isnan(best_d) | (d < best_d))
        best_d[better] = d[better]
        best_l[better] = lab[better]
    return own, best_l, best_d


def _pairs(own: np.ndarray, other: np.ndarray, dist: np.ndarray, m: int) -> list[Pair]:
    """The face pairs the rays read (PAIR_MIN_RAYS, PAIR_SHARE from either side) whose readings are even."""
    read = other >= 0
    per_face = np.bincount(own[read], minlength=m)
    by: dict[tuple[int, int], list[float]] = {}
    from_a: dict[tuple[int, int], int] = {}
    for a, b, d in zip(own[read].tolist(), other[read].tolist(), dist[read].tolist(), strict=True):
        key = (a, b) if a < b else (b, a)
        by.setdefault(key, []).append(d)
        from_a[(a, b)] = from_a.get((a, b), 0) + 1
    out = []
    for (a, b), ds in sorted(by.items()):
        na, nb = from_a.get((a, b), 0), from_a.get((b, a), 0)
        ok_a = na >= PAIR_MIN_RAYS and na >= PAIR_SHARE * max(per_face[a], 1)
        ok_b = nb >= PAIR_MIN_RAYS and nb >= PAIR_SHARE * max(per_face[b], 1)
        if not (ok_a or ok_b):
            continue
        arr = np.asarray(ds)
        med = float(np.median(arr))
        q1, q3 = np.percentile(arr, [15, 85])
        spread = float((q3 - q1) / med) if med > 0 else float("inf")
        if spread <= EVEN_SPREAD:
            out.append(Pair(a=a, b=b, thickness_mm=med, spread=spread, rays=len(ds)))
    # a face's own wall is its NEAREST partner: a pair farther than NEAREST_SLACK times the nearest of both its faces
    # is two walls looking at each other across a hollow (a channel's two flanges), not a sheet. Only a partner that
    # holds PAIR_SHARE of a face's own rays sets its nearest: a small face a step away does not unmake a big
    # face's wall
    nearest: dict[int, float] = {}
    for p in out:
        for k, o in ((p.a, p.b), (p.b, p.a)):
            if from_a.get((k, o), 0) >= max(PAIR_MIN_RAYS, PAIR_SHARE * max(per_face[k], 1)):
                nearest[k] = min(nearest.get(k, math.inf), p.thickness_mm)
    return [p for p in out
            if p.thickness_mm <= NEAREST_SLACK * min(nearest.get(p.a, math.inf), nearest.get(p.b, math.inf))]


def _rim_points(face, per_edge: int = 24) -> np.ndarray:
    """Points along a face's edges (its own units)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    pts = []
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        try:
            c = BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current()))
            a, b = c.FirstParameter(), c.LastParameter()
            for i in range(per_edge + 1):
                q = c.Value(a + (b - a) * i / per_edge)
                pts.append((q.X(), q.Y(), q.Z()))
        except Exception:  # noqa: BLE001 - an edge without a curve adds no points
            pass
        ex.Next()
    return np.array(pts) if pts else np.zeros((0, 3))


def _in_band(pairs: list[Pair], areas: np.ndarray) -> tuple[list[Pair], float]:
    """The pairs whose thickness is within THICK_BAND of the sheet's (the area-weighted median), and that median."""
    if not pairs:
        return [], 0.0
    w = np.array([min(areas[p.a], areas[p.b]) for p in pairs])
    t = np.array([p.thickness_mm for p in pairs])
    order = np.argsort(t)
    cum = np.cumsum(w[order]) / max(float(w.sum()), 1e-30)
    t_med = float(t[order][min(int(np.searchsorted(cum, 0.5)), len(t) - 1)])
    lo, hi = THICK_BAND
    return [p for p in pairs if lo * t_med <= p.thickness_mm <= hi * t_med], t_med


def _touch(fa, fb, reach: float, rims: dict | None = None) -> bool:
    """Do the edges of two faces come within `reach` (their own units) of each other? Two skins of a sheet stay a
    wall apart even at its rim; the two halves of a hole's bore share their edges."""
    from scipy.spatial import cKDTree

    rims = {} if rims is None else rims
    pa = rims.setdefault(id(fa), _rim_points(fa))
    pb = rims.setdefault(id(fb), _rim_points(fb))
    if not len(pa) or not len(pb):
        return False
    d, _i = cKDTree(pa).query(pb, k=1)
    return bool(float(d.min()) <= reach)


def _spread(pairs: list[Pair], areas: np.ndarray) -> tuple[float, float]:
    """The sheet's thickness range as it is said: the pairs' thicknesses at SPREAD_SHARE and 1 - SPREAD_SHARE of the
    area they stand for (a stray small pair does not set it)."""
    w = np.array([min(areas[p.a], areas[p.b]) for p in pairs])
    t = np.array([p.thickness_mm for p in pairs])
    order = np.argsort(t)
    cum = np.cumsum(w[order]) / max(float(w.sum()), 1e-30)
    lo = float(t[order][min(int(np.searchsorted(cum, SPREAD_SHARE)), len(t) - 1)])
    hi = float(t[order][min(int(np.searchsorted(cum, 1.0 - SPREAD_SHARE)), len(t) - 1)])
    return lo, hi


def _flat(face) -> bool:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    return BRepAdaptor_Surface(face, True).GetType() == GeomAbs_Plane


def detect(faces: list, *, mm_per_unit: float) -> Skins:
    """The pairs, edges and faces left of a file's loose faces (its own units, `mm_per_unit` mm each)."""
    from meshpipeline.cad import fea_measure as fm
    from meshpipeline.cad import midsurface as ms

    started = time.time()
    mm = float(mm_per_unit)
    got = Skins(faces=len(faces))
    if len(faces) < 2:
        got.why = "fewer than two faces"
        return got
    s, _f, _k = fm._brep_surface(ms._compound(faces), mm)
    if s is None or not len(s.tris):
        got.why = "the faces could not be tessellated"
        return got
    m = len(faces)
    own, other, dist = _readings(s, m)
    areas = np.array([ms._area(f) * mm * mm for f in faces])
    got.area_mm2 = float(areas.sum())
    pairs, t_med = _in_band(_pairs(own, other, dist, m), areas)
    if pairs:
        widths: dict[int, float] = {}

        def flat_width(k: int) -> float:
            if k not in widths:
                try:
                    widths[k] = ms.strip_width(faces[k]) * mm if _flat(faces[k]) else math.inf
                except Exception:  # noqa: BLE001 - unread: not taken for a rim
                    widths[k] = math.inf
            return widths[k]

        edge = EDGE_WALLS * t_med
        pairs = [p for p in pairs if not (flat_width(p.a) <= edge and flat_width(p.b) <= edge
                                          and abs(p.thickness_mm - t_med) > RIM_SHARE * t_med)]
        # the two skins of a sheet never touch (the metal is between them): two faces that come within TOUCH_SHARE
        # of their distance of each other are one wall seen from inside - a hole's bore read across its diameter
        rims: dict = {}
        pairs = [p for p in pairs if not _touch(faces[p.a], faces[p.b], TOUCH_SHARE * p.thickness_mm / mm, rims)]
        pairs, t_med = _in_band(pairs, areas)
    paired = sorted({k for p in pairs for k in (p.a, p.b)})
    if not pairs:
        got.why = "no two faces face each other across an even gap"
        got.left = list(range(m))
        got.seconds = time.time() - started
        return got
    # the thickness: the pairs' readings weighted by the area they stand for
    got.thickness_mm = t_med
    got.thickness_lo_mm, got.thickness_hi_mm = _spread(pairs, areas)
    # every face without a partner: an edge of the sheet (about one thickness wide), a sliver, or left
    t_of = {}
    for p in pairs:
        for k in (p.a, p.b):
            t_of[k] = p.thickness_mm
    edges: list[int] = []
    slivers: list[int] = []
    left: list[int] = []
    for k in range(m):
        if k in t_of:
            continue
        if areas[k] <= SLIVER_WALLS2 * got.thickness_mm ** 2:
            slivers.append(k)
            continue
        try:
            wide = ms.strip_width(faces[k]) * mm
        except Exception:  # noqa: BLE001 - a face whose width cannot be read is left, and said
            wide = float("inf")
        (edges if wide <= EDGE_WALLS * got.thickness_mm else left).append(k)
    got.pairs, got.paired, got.edges, got.left, got.slivers = pairs, paired, edges, left, slivers
    base = got.area_mm2 - float(areas[edges].sum()) - float(areas[slivers].sum())
    got.paired_share = float(areas[paired].sum()) / base if base > 0 else 0.0
    got.paired_mm2 = float(areas[paired].sum())
    got.left_area_mm2 = float(areas[left].sum())
    size = math.sqrt(max(float(areas[paired].sum()) / 2.0, 1e-12))
    if got.paired_share < SKIN_SHARE:
        got.why = f"the faces that face each other hold {100 * got.paired_share:.0f}% of the surface"
    elif got.thickness_mm > THIN_SHARE * size:
        got.why = f"the faces {got.thickness_mm:.3g} mm apart are not a thin sheet for its {size:.3g} mm size"
    else:
        got.two_skins = True
        got.why = (f"both sides of a {got.thickness_mm:.3g} mm sheet: {len(pairs)} face pairs hold "
                   f"{100 * got.paired_share:.0f}% of the surface")
    got.seconds = time.time() - started
    return got


def _mid_of(fa, fb, t_u: float, told: dict | None = None) -> list:
    """One pair's mid-faces (the file's units), by the solid route's own makers in its own order: the offset of one
    free-form skin (SHELL-50), the half-offsets where they overlap (SHELL-1), a mid-face fitted through the
    midpoints (SHELL-9); then kept only where both skins are (OVERLAP_TRIM). `told`, when given, gets what that did:
    "cut" (True when the mid-faces were cut back) and "past" (how far they still run past a skin, own units)."""
    from meshpipeline.cad import midsurface as ms

    fuzzy = 1e-4 * t_u
    small, big = (fa, fb) if ms._area(fa) <= ms._area(fb) else (fb, fa)
    got: list = []
    # (SURF-21: each maker in a forked child with MAKER_DEADLINE_S - one that never returns gives way to the next)
    if ms.offset_skins(fa, fb):
        try:
            got = _bounded(lambda: (ms.offset_mid(small, big, t_u, fuzzy)[0], None), MAKER_DEADLINE_S)[0]
        except Exception as exc:  # noqa: BLE001 - the next maker is tried
            logger.debug("two skins: offset mid-face failed (%s)", exc)
            got = []
    if not got:
        try:
            got = _bounded(lambda: (ms.overlap(_toward(fa, fb, 0.5 * t_u), _toward(fb, fa, 0.5 * t_u), fuzzy), None),
                           MAKER_DEADLINE_S)[0]
        except Exception as exc:  # noqa: BLE001
            logger.debug("two skins: half-offset mid-face failed (%s)", exc)
            got = []
    if not got:
        try:
            got = _bounded(lambda: (ms.fitted_mid_refined(small, big, t_u, fuzzy, wall_wide=True)[0], None),
                           MAKER_DEADLINE_S)[0]
        except Exception as exc:  # noqa: BLE001
            logger.debug("two skins: fitted mid-face failed (%s)", exc)
            got = []
    if not got:
        try:
            got = _bounded(lambda: (_half_offset_whole(small, big, t_u), None), MAKER_DEADLINE_S)[0]
        except Exception as exc:  # noqa: BLE001
            logger.warning("two skins: the last mid-face maker failed (%s: %s)", type(exc).__name__, str(exc)[:200])
            got = []
    got = list(got or [])
    if OVERLAP_TRIM and got:
        got, cut, past = _over_both(got, fa, fb, t_u)
        if told is not None:
            told.update(cut=cut, past=past)
    return got


#: SURF-21, NO MID-FACE STEP HOLDS THE RUN. Each pair's mid-face makers and its cut to where both skins are
#: (OVERLAP_TRIM) run in a forked child stopped after MAKER_DEADLINE_S / TRIM_DEADLINE_S seconds: a maker stopped
#: gives way to the next, a cut stopped keeps the mid-faces as made and tells the pair (as a cut that failed does).
#: Why: on a customer part the offset of one B-spline skin (OCC's simple offset, thickening it for the cut) never
#: returned - the run sat silent for over an hour three times. The faces come back as a binary BRep (every number
#: exact). Without fork (not Linux) each runs here, unbounded
MAKER_DEADLINE_S = 90.0
TRIM_DEADLINE_S = 30.0
#: (a hole's Boolean cut, ROUND_HOLES: stopped, that hole stays as the pairs cut it)
BOOL_DEADLINE_S = 30.0
#: (set in a child: what it runs is not forked again)
_CHILD = [False]


def fork_call(fn, limit: float, what: str = "a model step"):
    """`fn()` in a plain forked child, its result (which must pickle) back through a pipe; TimeoutError past `limit`
    seconds (the child killed), ValueError for its own exception. A plain fork, not multiprocessing: the shell mesh
    runs in a daemonic process, which multiprocessing does not let have children - there the bounded steps all
    failed at once ("daemonic processes are not allowed to have children") and the faces were never merged."""
    import os
    import pickle
    import select
    import signal

    if not hasattr(os, "fork") or limit <= 0 or _CHILD[0]:
        return fn()
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:                                        # the child: run, send, leave
        os.close(r_fd)
        try:
            _CHILD[0] = True
            try:
                data = pickle.dumps(("ok", fn()))
            except BaseException as exc:  # noqa: BLE001 - told to the parent, which raises it there
                data = pickle.dumps(("error", f"{type(exc).__name__}: {exc}"))
            with os.fdopen(w_fd, "wb") as fh:
                fh.write(data)
        finally:
            os._exit(0)
    os.close(w_fd)
    chunks: list[bytes] = []
    try:
        deadline = time.monotonic() + limit
        with os.fdopen(r_fd, "rb", buffering=0) as fh:
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([fh], [], [], left)[0]:
                    raise TimeoutError(f"{what} ran past {limit:.0f} s and was stopped")
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                chunks.append(chunk)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)
    if not chunks:
        raise ValueError(f"{what} ended without an answer")
    status, out = pickle.loads(b"".join(chunks))  # noqa: S301 - our own forked child's answer, through our own pipe
    if status != "ok":
        raise ValueError(out)
    return out


def _bounded(fn, limit: float) -> tuple[list, object]:
    """`fn()` -> (faces, extra) run in a forked child stopped after `limit` seconds (TimeoutError); `extra` must
    pickle. The faces come back in order with their orientation (a binary BRep)."""
    import os
    import tempfile

    if not hasattr(os, "fork") or limit <= 0 or _CHILD[0]:
        faces, extra = fn()
        return list(faces or []), extra
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shape

    with tempfile.TemporaryDirectory(prefix="two_skins_") as tmp:
        path = os.path.join(tmp, "faces.bin")

        def child():
            faces, extra = fn()
            faces = list(faces or [])
            comp = TopoDS_Compound()
            b = BRep_Builder()
            b.MakeCompound(comp)
            for f in faces:
                b.Add(comp, f)
            BinTools.Write_s(comp, path)
            return len(faces), extra

        n, extra = fork_call(child, limit)
        comp = TopoDS_Shape()
        if not BinTools.Read_s(comp, path):
            raise ValueError("the faces could not be read back")
    out = []
    ex = TopExp_Explorer(comp, TopAbs_FACE)
    while ex.More():
        out.append(TopoDS.Face_s(ex.Current()))
        ex.Next()
    if len(out) != n:
        raise ValueError(f"{len(out)} faces read back of {n}")
    return out, extra


#: a half-offset whose middle lies within this share of half the wall from the other face is on the right side
TOWARD_EVEN = 0.05


def _toward(face, other, half: float):
    """The face offset `half` toward `other` (cad/midsurface.toward, SHELL-1): both sides read first at the offset's
    middle (a point to a face, milliseconds), the face-to-face reading only when neither middle lies half the wall
    from `other`. midsurface.toward reads the second side face to face whenever the first side's middle is off: on a
    stamped part's curved B-spline skins that is 5 to 19 s a pair (25 s on one), 90 of its 116 s of mid-faces."""
    from meshpipeline.cad import midsurface as ms

    for sign in (1.0, -1.0):
        got = ms.half_offset(face, sign * half)
        quick = ms._centre_gap(got, other)
        if quick is not None and abs(quick - half) <= TOWARD_EVEN * half:
            return got
    return ms.toward(face, other, half)


def _half_offset_whole(small, big, t_u: float) -> list:
    """The last maker: the smaller face moved half the wall towards the other (its C1 pieces: an offset needs
    one), kept only when every sampled point of it lies half a wall from both faces (within MID_EVEN): the smaller
    face lies wholly over the other, so its outline is the mid-face's."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepOffset import BRepOffset_MakeSimpleOffset
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_C1
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideContinuity
    from OCP.TopAbs import TopAbs_IN

    from meshpipeline.cad import midsurface as ms

    def dist(face, q) -> float:
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(q).Vertex(), face)
        return float(d.Value()) if d.IsDone() and d.NbSolution() else math.inf

    try:
        div = ShapeUpgrade_ShapeDivideContinuity(small)
        div.SetSurfaceCriterion(GeomAbs_C1)
        div.Perform()
        pieces = ms._faces(div.Result())
    except Exception:  # noqa: BLE001 - not divided: the face as it is
        pieces = [small]
    out = []
    for piece in pieces:
        for sign in (1.0, -1.0):
            try:
                mk = BRepOffset_MakeSimpleOffset(piece, sign * 0.5 * t_u)
                mk.Perform()
                if not mk.IsDone():
                    continue
                faces = ms._faces(mk.GetResultShape())
            except Exception as exc:  # noqa: BLE001 - this side gives none
                logger.debug("two skins: half offset failed (%s)", exc)
                continue
            if not faces:
                continue
            ok = True
            for f in faces:
                u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
                surf = BRep_Tool.Surface_s(f)
                for i in range(1, MID_SAMPLES + 1):
                    for j in range(1, MID_SAMPLES + 1):
                        u = u0 + (u1 - u0) * i / (MID_SAMPLES + 1)
                        v = v0 + (v1 - v0) * j / (MID_SAMPLES + 1)
                        if BRepClass_FaceClassifier(f, gp_Pnt2d(u, v), 1e-6 * t_u).State() != TopAbs_IN:
                            continue
                        q: gp_Pnt = surf.Value(u, v)
                        if abs(dist(big, q) - 0.5 * t_u) > MID_EVEN * t_u:
                            ok = False
                            break
                    if not ok:
                        break
                if not ok:
                    break
            if ok:
                out.extend(faces)
                break
        else:
            return []      # a piece with no mid-face: none for the pair (a part of it would be told as whole)
    return out


# ---------------------------------------------------------------- mid-faces only where both skins are ----
#: SURF-20, A MID-FACE LIES ONLY WHERE BOTH SKINS ARE. A pair's two skins need not end in the same place: at a rim
#: or a corner one skin can stop short of the other (an edge face cut on a slant, a corner rounded on one side
#: only), and a mid-face made from one skin's outline there runs on past the other skin, out of the metal. Measured
#: on a real two-skin part, each mid-face against both skins of its pair: 0.001 mm off half the wall at the median
#: and 0.008 mm at p95, but at one rim corner the mid-face ran 2.6 mm past the end of one skin (4.6 mm from it,
#: against half the wall's 2.07). So every pair's mid-faces are read at points along their edges
#: (OVER_EDGE_SAMPLES an edge) and over them (MID_SAMPLES a side): how far each point lies past each skin's edge,
#: seen along the skin's normal (its nearest place on the skin against its foot on the skin's surface carried on).
#: Past either skin by more than OVER_WALLS of the wall anywhere, the mid-faces are cut to where both skins are:
#: each skin thickened OVER_SLAB walls to each side (its edges swept along its normals) and the mid-faces kept where
#: they lie inside both. The cut is kept when it leaves mid-faces with no point past either skin; else the
#: mid-faces are kept as made and the pair is told as running past a skin, with how far (`Skins.past_skin`).
OVERLAP_TRIM = True
OVER_WALLS = 0.05
OVER_EDGE_SAMPLES = 8
OVER_SLAB = 0.75


def _over_points(face) -> np.ndarray:
    """Points of a mid-face to read it by (its own units): along its edges, and a MID_SAMPLES grid over it."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    pts = [_rim_points(face, OVER_EDGE_SAMPLES)]
    try:
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        srf = BRepAdaptor_Surface(face)
        cls = BRepTopAdaptor_FClass2d(face, 1e-9)
        inner = []
        for i in range(1, MID_SAMPLES + 1):
            for j in range(1, MID_SAMPLES + 1):
                u = u0 + (u1 - u0) * i / (MID_SAMPLES + 1)
                v = v0 + (v1 - v0) * j / (MID_SAMPLES + 1)
                if cls.Perform(gp_Pnt2d(u, v)) == TopAbs_IN:
                    q = srf.Value(u, v)
                    inner.append((q.X(), q.Y(), q.Z()))
        if inner:
            pts.append(np.array(inner))
    except Exception:  # noqa: BLE001 - read along its edges only
        pass
    pts = [p for p in pts if len(p)]
    return np.vstack(pts) if pts else np.zeros((0, 3))


def _past(points: np.ndarray, skin, half: float) -> np.ndarray:
    """How far each point lies past the skin's edge, seen along its normal (own units): the point's distance to the
    skin and its distance to the skin's surface carried on are two sides of a right angle, and how far past is the
    third. A point with no foot on the surface is read against `half` (half the wall) instead."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt

    surf = BRep_Tool.Surface_s(skin)
    out = np.zeros(len(points))
    for i, p in enumerate(points):
        q = gp_Pnt(*map(float, p))
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(q).Vertex(), skin)
        if not (d.IsDone() and d.NbSolution()):
            out[i] = math.inf
            continue
        to_face = float(d.Value())
        try:
            proj = GeomAPI_ProjectPointOnSurf(q, surf)
            to_surf = float(proj.LowerDistance()) if proj.NbPoints() else half
        except Exception:  # noqa: BLE001 - read against half the wall
            to_surf = half
        out[i] = math.sqrt(max(to_face * to_face - min(to_surf, to_face) ** 2, 0.0))
    return out


def _worst_past(faces: list, fa, fb, t_u: float) -> float:
    """The farthest any point of the mid-faces lies past either skin (own units)."""
    worst = 0.0
    for f in faces:
        pts = _over_points(f)
        if len(pts):
            worst = max(worst, float(_past(pts, fa, 0.5 * t_u).max()), float(_past(pts, fb, 0.5 * t_u).max()))
    return worst


def _slabs(skin, reach: float) -> list:
    """The skin thickened `reach` (own units) to each side: two solids whose side walls are its edges swept along
    its normals, each turned outside out (the offset builds them either way round: inside out, a Boolean common
    keeps the whole face)."""
    from OCP.BRepLib import BRepLib
    from OCP.BRepOffset import BRepOffset_MakeSimpleOffset
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    out = []
    for sign in (1.0, -1.0):
        mk = BRepOffset_MakeSimpleOffset(skin, sign * reach)
        mk.SetBuildSolidFlag(True)
        mk.Perform()
        shape = mk.GetResultShape() if mk.IsDone() else None
        if shape is None or shape.IsNull() or shape.ShapeType() != TopAbs_SOLID:
            raise ValueError("the skin could not be thickened")
        solid = TopoDS.Solid_s(shape)
        BRepLib.OrientClosedSolid_s(solid)
        out.append(solid)
    return out


def _inside(faces: list, slabs: list, fuzzy: float) -> list:
    """The parts of the faces that lie inside either slab."""
    return [g for f in faces for slab in slabs for g in _boolean("common", f, slab, fuzzy)]


def _over_both(made: list, fa, fb, t_u: float) -> tuple[list, bool, float]:
    """OVERLAP_TRIM: (the mid-faces, whether they were cut back, how far they still run past a skin in own units)."""
    from meshpipeline.cad import midsurface as ms

    try:
        worst = _worst_past(made, fa, fb, t_u)
    except Exception as exc:  # noqa: BLE001 - not read: kept as made
        logger.debug("two skins: the mid-faces were not read against both skins (%s)", exc)
        return made, False, 0.0
    if worst <= OVER_WALLS * t_u:
        return made, False, 0.0
    fuzzy = 1e-4 * t_u

    def trim():
        cut_ = _inside(_inside(made, _slabs(fa, OVER_SLAB * t_u), fuzzy), _slabs(fb, OVER_SLAB * t_u), fuzzy)
        cut_ = [g for g in cut_ if ms._area(g) > 1e-6 * t_u * t_u]
        return cut_, (_worst_past(cut_, fa, fb, t_u) if cut_ else math.inf)

    try:
        # (SURF-21: the skins' thickening and the Booleans in a forked child with TRIM_DEADLINE_S - an offset of a
        # B-spline skin that never returned held a customer part for over an hour)
        cut, after = _bounded(trim, TRIM_DEADLINE_S)
    except Exception as exc:  # noqa: BLE001 - not cut: kept as made, and told
        logger.info("two skins: the mid-faces could not be cut to both skins (%s: %s)", type(exc).__name__, exc)
        cut, after = [], math.inf
    if cut and after <= OVER_WALLS * t_u and sum(ms._area(g) for g in cut) <= 1.001 * sum(ms._area(f) for f in made):
        logger.info("two skins: a mid-face ran %.3g past a skin's edge (%.2f walls): cut to where both skins are",
                    worst, worst / t_u)
        return cut, True, 0.0
    logger.warning("two skins: a mid-face runs %.3g past a skin's edge (%.2f walls) and could not be cut back to "
                   "where both skins are: kept as made, and told", worst, worst / t_u)
    return made, False, worst


def mid_surface(faces: list, got: Skins, *, mm_per_unit: float, deadline_s: float = 600.0) -> Skins:
    """The mid-faces of every pair (in place on `got`). A pair that gives none has its faces told left."""
    mm = float(mm_per_unit)
    started = time.time()
    for i, p in enumerate(got.pairs):
        if time.time() - started > deadline_s:
            got.no_mid.extend(range(i, len(got.pairs)))
            break
        told: dict = {}
        made = _mid_of(faces[p.a], faces[p.b], p.thickness_mm / mm, told)
        if not made:
            got.no_mid.append(i)
            continue
        if told.get("cut"):
            got.cut_to_both.append(i)
        if told.get("past"):
            got.past_skin.append(i)
            got.past_skin_mm = max(got.past_skin_mm, float(told["past"]) * mm)
        got.mids += made
        got.mid_t_mm += [p.thickness_mm] * len(made)
        got.mid_pair += [i] * len(made)
    if got.no_mid:
        with_mid = {k for i, p in enumerate(got.pairs) if i not in set(got.no_mid) for k in (p.a, p.b)}
        # a pair both of whose faces have their mid-face by another pair is a SPARE: the rays of a small face at a
        # bend's end also meet the big face beside its own partner (a stamped part: 4 of 90 pairs). Nothing of the
        # sheet is missing for it, and it is not told
        got.spare = [i for i in got.no_mid if got.pairs[i].a in with_mid and got.pairs[i].b in with_mid]
        got.no_mid = [i for i in got.no_mid if i not in set(got.spare)]
        lost = sorted({k for i in got.no_mid for k in (got.pairs[i].a, got.pairs[i].b)} - with_mid)
        got.left = sorted(set(got.left) | set(lost))
        from meshpipeline.cad import midsurface as ms

        got.left_area_mm2 += sum(ms._area(faces[k]) for k in lost) * mm * mm
    if ROUND_HOLES and got.mids:
        try:
            round_holes(faces, got, mm_per_unit=mm)
        except Exception as exc:  # noqa: BLE001 - the holes as the pairs cut them
            logger.warning("two skins: the holes on slopes were not rounded out (%s: %s)", type(exc).__name__,
                           str(exc)[:200])
    if _junctions_on() and len(got.mids) > 1:
        t_u = got.thickness_mm / mm
        try:
            made, rec = _bounded(lambda: _bridges(got.mids, t_u), JOIN_DEADLINE_S)
        except Exception as exc:  # noqa: BLE001 - the junctions as the pairs left them, and told by the sewing
            logger.warning("two skins: the junctions between pairs were not bridged (%s: %s)", type(exc).__name__,
                           str(exc)[:200])
            made, rec = [], {}
        rec = rec or {}
        src = rec.get("mids_from")
        if src is not None:                # (mid-faces lying over each other were cut back: those come first)
            got.mids, made = made[:len(src)], made[len(src):]
            got.mid_t_mm = [got.mid_t_mm[i] for i in src]
            got.mid_pair = [got.mid_pair[i] for i in src]
        for f, (k, length, gap) in zip(made, rec.get("made") or [], strict=False):
            got.mids.append(f)
            k_ = k if k >= 0 else 0
            got.mid_t_mm.append(got.mid_t_mm[k_])
            got.mid_pair.append(got.mid_pair[k_])
            got.bridges += 1
            got.bridged_mm += length * mm
            got.bridge_gap_mm = max(got.bridge_gap_mm, gap * mm)
        got.bridge_kinds = dict(rec.get("kinds") or {})
        got.bridges_refused = dict(rec.get("refused") or {})
        # (told always, made or not: the run's log says what the junctions got)
        logger.warning("two skins: junctions bridged: %d (%s), %.0f mm, gaps up to %.2f mm; refused: %d (%s)",
                       got.bridges, ", ".join(f"{v} {k}" for k, v in got.bridge_kinds.items()) or "none",
                       got.bridged_mm, got.bridge_gap_mm, sum(got.bridges_refused.values()),
                       "; ".join(f"{v} {k}" for k, v in got.bridges_refused.items()) or "none")
    elif not _junctions_on():
        logger.warning("two skins: junction bridges off (%s=0)", JOIN_ENV)
    got.seconds += time.time() - started
    return got


# ------------------------------------------------------------------------------ junctions between pairs ----
#: SURF-22, THE MID-FACES OF ADJOINING PAIRS MEET. Each pair's mid-face ends where its two skins both end, so at a
#: bend or a step whose skins split at different places (an inner corner sharp, the outer one rounded; a fillet
#: on one side only) the mid-faces of the pairs either side stop short of each other - half a wall to a wall apart.
#: The sewing then leaves them apart and each side is meshed alone, with no nodes shared: free edges inside the sheet
#: and knots of irregular nodes along them (a customer part: 12 such gaps of 1.5 to 4.2 mm, 261 mm open, 202 free
#: edges). So the mid-faces' edges are read at JOIN_SAMPLES points each; two edges of different mid-faces that face
#: each other along all their length - each one's points within JOIN_WALLS walls of the other, more than JOIN_MIN
#: walls apart somewhere, the middle of the gap on neither face - are bridged by a ruled face between the two edges.
#: The bridge holds both edges as they are, so the sewing joins it to both sides exactly and the mesher runs its rows
#: straight across. Only whole edges are bridged: bridging part of an edge was tried and left triangles at its ends
#: and the rest of the junction still open. A bridge that is not valid, or whose area is not about its length times
#: the gap, is not made (the gap is then told by the sewing as before). All in a forked child with JOIN_DEADLINE_S;
#: past it, or failing, the mid-faces are kept as made and the run is told.
JUNCTIONS = True
JOIN_ENV = "HEXERA_SHELL_BRIDGES"            # (lab and support: "0" turns the bridges off for a run)
JOIN_SAMPLES = 16
JOIN_WALLS = 1.1
JOIN_MIN = 0.05                              # (closer than this the sewing joins them: 0.21 mm at 4.15)
JOIN_TIP = 0.1                               # a wedge's end closer than this many walls is its tip (the sewing closes it)
NOTCH_WALLS = 3.0                            # a corner notch spans at most this many walls
NOTCH_TURN = 45.0                            # ... and turns by more than this at three corners at least
JOIN_DEADLINE_S = 60.0


def _junctions_on() -> bool:
    return JUNCTIONS and optional_env("HEXERA_SHELL_BRIDGES", "1").strip().lower() not in ("0", "off", "false", "no")


def _edge_samples(e, n: int):
    """(points (n, 3), parameters (n,)) along edge `e`, ends included."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(e)
    a, b = c.FirstParameter(), c.LastParameter()
    ts = np.linspace(a, b, n)
    pts = np.array([[c.Value(t).X(), c.Value(t).Y(), c.Value(t).Z()] for t in ts])
    return pts, ts


def _sub_edge(e, t0: float, t1: float):
    """The stretch of edge `e` between its parameters t0 < t1 (the edge itself when that is all of it)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge

    c = BRepAdaptor_Curve(e)
    a, b = c.FirstParameter(), c.LastParameter()
    tol = 1e-9 * max(1.0, abs(b - a))
    if abs(t0 - a) <= tol and abs(t1 - b) <= tol:
        return e
    return BRepBuilderAPI_MakeEdge(c.Curve().Curve(), t0, t1).Edge() if c.Is3DCurve() else None


def _run_back(e):
    """Edge `e` on its curve run the other way (BRepFill rules its faces along each curve's own parameter, whatever
    the edge's orientation: a pair turned by the flag alone came out a bow tie, half its area)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepLib import BRepLib

    BRepLib.BuildCurves3d_s(e)
    crv = BRep_Tool.Curve_s(e, 0.0, 0.0)
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(e)
    a, b = c.FirstParameter(), c.LastParameter()
    back = crv.Reversed()
    return BRepBuilderAPI_MakeEdge(back, crv.ReversedParameter(b), crv.ReversedParameter(a)).Edge()


def _edges_of(f) -> list:
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out, ex = [], TopExp_Explorer(f, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        if not any(e.IsSame(x) for x in out):
            out.append(e)
        ex.Next()
    return out


#: SURF-22, MID-FACES THAT LIE OVER EACH OTHER ARE CUT BACK. One skin face paired with two partners (a B-spline
#: skin whose flat and bend are one face, the other skin's split elsewhere) gives two mid-faces that both cover the
#: strip between the two splits, a fraction of a wall apart: their free edges meet at one end and open along the
#: junction (a customer part: wedges 15 to 153 mm long opening to 0.7 to 3.8 mm, most of its open length), and the
#: sewing cannot join them. So a mid-face's free edge that lies on another mid-face (within OVERLAP_ON walls all
#: along, off that face's own edges) is laid onto it and cuts it there; the piece of it lying over the first face is
#: left out. What is left meets the first face's edge within the sewing's reach. In the junctions' forked child.
OVERLAP_CUT = True
OVERLAP_ON = 0.15


def _cut_overlaps(mids: list, t_u: float, refused) -> tuple[list, list[int], int]:
    """SURF-22 (notes above): (the mid-faces with the overlapping strips cut away, for each the index of the mid-face
    it came from). `refused`: a Counter told why a strip was left."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepOffsetAPI import BRepOffsetAPI_NormalProjection
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_ListOfShape

    from meshpipeline.cad import midsurface as ms

    on = OVERLAP_ON * t_u
    faces, src = list(mids), list(range(len(mids)))

    def dist(p, shape) -> float:
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex(), shape)
        return float(d.Value()) if d.IsDone() and d.NbSolution() else math.inf

    k, n_cut = 0, 0
    while k < len(faces):
        a = faces[k]
        cut_any = False
        for e in _edges_of(a):
            if BRep_Tool.Degenerated_s(e) or BRep_Tool.IsClosed_s(e, a):
                continue
            pts, _ = _edge_samples(e, JOIN_SAMPLES)
            for j in range(len(faces)):
                if j == k:
                    continue
                b = faces[j]
                lo, hi = ms._box(b)
                if np.any(pts.min(axis=0) > hi + on) or np.any(pts.max(axis=0) < lo - on):
                    continue
                d_face = np.array([dist(p, b) for p in pts])
                if not np.all(d_face <= on):
                    continue
                # (off b's own edges in the middle: an edge both faces share is not an overlap)
                rim = _edges_of(b)
                inner = pts[len(pts) // 4: 3 * len(pts) // 4]
                if not all(min(dist(p, r) for r in rim) > 2.0 * on for p in inner):
                    continue
                try:
                    pj = BRepOffsetAPI_NormalProjection(b)
                    pj.Add(e)
                    pj.Build()
                    if not pj.IsDone():
                        raise ValueError("not projected")
                    sp = BRepAlgoAPI_Splitter()
                    args = TopTools_ListOfShape()
                    args.Append(b)
                    sp.SetArguments(args)
                    tools = TopTools_ListOfShape()
                    tools.Append(pj.Projection())
                    sp.SetTools(tools)
                    sp.Build()
                    pieces = []
                    ex = TopExp_Explorer(sp.Shape(), TopAbs_FACE)
                    while ex.More():
                        pieces.append(TopoDS.Face_s(ex.Current()))
                        ex.Next()
                except Exception as exc:  # noqa: BLE001 - this overlap left as it was
                    logger.debug("two skins: an overlap was not cut (%s)", exc)
                    refused["an overlap could not be cut"] += 1
                    continue
                if len(pieces) < 2:
                    refused["an overlap's edge did not cut across the face under it"] += 1
                    continue
                over = [np.median([dist(p, a) for p in _over_points(pc)]) <= 2.0 * on for pc in pieces]
                keep = [pc for pc, o in zip(pieces, over, strict=True) if not o]
                if not keep or len(keep) == len(pieces) or not all(BRepCheck_Analyzer(pc).IsValid() for pc in keep):
                    refused["an overlap's cut left no clear piece to take away"] += 1
                    continue
                faces[j:j + 1] = keep
                src[j:j + 1] = [src[j]] * len(keep)
                if j < k:
                    k += len(keep) - 1
                cut_any = True
                n_cut += 1
                break
            if cut_any:
                break
        if not cut_any:
            k += 1
    return faces, src, n_cut


def _bridges(mids: list, t_u: float) -> tuple[list, dict]:
    """SURF-22 (notes above): (the bridge faces, a record) in own units. The record: `made` [(the mid-face it starts
    from, its length, its widest gap)], `kinds` {kind: count}, `refused` {why: count}."""
    from collections import Counter

    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepFill import BRepFill
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import midsurface as ms

    reach, floor, tip = JOIN_WALLS * t_u, JOIN_MIN * t_u, JOIN_TIP * t_u
    refused: Counter = Counter()
    kinds: Counter = Counter()
    n_cut, src = 0, None
    if OVERLAP_CUT:
        mids, src, n_cut = _cut_overlaps(list(mids), t_u, refused)

    def vx(p):
        return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()

    def dist_to(p, shape) -> float:
        d = BRepExtrema_DistShapeShape(vx(p), shape)
        return float(d.Value()) if d.IsDone() and d.NbSolution() else math.inf

    # every mid-face's own edges: a seam (a closed face's edge met twice) and a degenerate edge are not edges of the
    # sheet; nor is an edge another mid-face already meets all along (within JOIN_MIN walls)
    edges = []                                    # (face index, edge, samples, parameters, box low, box high)
    for i, f in enumerate(mids):
        for e in _edges_of(f):
            if BRep_Tool.Degenerated_s(e) or BRep_Tool.IsClosed_s(e, f):
                continue
            pts, ts = _edge_samples(e, JOIN_SAMPLES)
            edges.append((i, e, pts, ts, pts.min(axis=0), pts.max(axis=0)))

    def near(ia, ib) -> bool:
        return bool(np.all(edges[ib][4] - reach <= edges[ia][5]) and np.all(edges[ia][4] - reach <= edges[ib][5]))

    dcache: dict = {}

    def d_to(ia, ib) -> np.ndarray:
        """Each sample of edge ia: its distance to edge ib."""
        if (ia, ib) not in dcache:
            dcache[(ia, ib)] = np.array([dist_to(p, edges[ib][1]) for p in edges[ia][2]])
        return dcache[(ia, ib)]

    joined: set[int] = set()
    for ia in range(len(edges)):
        best = np.full(JOIN_SAMPLES, math.inf)
        for ib in range(len(edges)):
            if edges[ib][0] != edges[ia][0] and near(ia, ib):
                best = np.minimum(best, d_to(ia, ib))
        if np.all(best <= floor):
            joined.add(ia)
    free = [k for k in range(len(edges)) if k not in joined]

    def off_faces(pa, pb, fa, fb) -> bool:
        """The middle of each crossing lies off both faces (else they lie over each other: a step, not a gap)."""
        for k in range(0, len(pa), max(1, len(pa) // 4)):
            gap = float(np.linalg.norm(pa[k] - pb[k]))
            if gap <= tip:
                continue
            m = 0.5 * (pa[k] + pb[k])
            if any(dist_to(m, mids[g]) < 0.3 * gap for g in (fa, fb)):
                return False
        return True

    out, made = [], []

    def bridge(ea, eb, fa, pa, pb, kind) -> bool:
        """A ruled face between edge ea (samples pa) and eb (samples pb), turned to run the same way."""
        same = np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[-1] - pb[-1])
        flip = np.linalg.norm(pa[0] - pb[-1]) + np.linalg.norm(pa[-1] - pb[0])
        pb_al = pb if same <= flip else pb[::-1]
        # (both ways round tried, the wider kept: which way BRepFill rules depends on the edges' curves and flags,
        # and the wrong way is a bow tie of half the area)
        from OCP.TopAbs import TopAbs_FORWARD
        from OCP.TopoDS import TopoDS

        ea_f, eb_f = TopoDS.Edge_s(ea.Oriented(TopAbs_FORWARD)), TopoDS.Edge_s(eb.Oriented(TopAbs_FORWARD))
        face, best = None, -1.0
        for eb_ in (eb_f, None):
            try:
                eb_ = eb_ if eb_ is not None else _run_back(eb_f)
                f_ = BRepFill.Face_s(ea_f, eb_)
            except Exception as exc:  # noqa: BLE001 - this way round not made
                logger.debug("two skins: a junction bridge was not made (%s)", exc)
                continue
            if f_.IsNull() or not BRepCheck_Analyzer(f_).IsValid():
                continue
            a_ = abs(ms._area(f_))
            if a_ > best:
                face, best = f_, a_
        if face is None:
            refused["the ruled face could not be made"] += 1
            return False
        length = float(np.linalg.norm(np.diff(pa, axis=0), axis=1).sum())
        gaps = np.linalg.norm(pa - pb_al, axis=1)
        a = best
        # (a bow tie - the two edges ruled against each other - has half the area: never let through)
        if not (0.75 * length * float(gaps.mean()) <= a <= 1.5 * length * float(gaps.max()) + 1e-12):
            logger.debug("two skins: a junction bridge of %.1f by %.2f-%.2f had area %.2f", length, float(gaps.min()),
                         float(gaps.max()), a)
            refused["its area was not its length times the gap"] += 1
            return False
        out.append(face)
        made.append((fa, length, float(gaps.max())))
        kinds[kind] += 1
        return True

    used: set[int] = set()
    # 1. two whole edges facing each other (a slot; a wedge when one end meets)
    for x, ia in enumerate(free):
        if ia in used:
            continue
        fa, ea, pa = edges[ia][0], edges[ia][1], edges[ia][2]
        for ib in free[x + 1:]:
            fb, eb, pb = edges[ib][0], edges[ib][1], edges[ib][2]
            if ib in used or fb == fa or not near(ia, ib):
                continue
            da = d_to(ia, ib)
            if not np.all(da <= reach) or da.max() <= floor:
                continue
            if not np.all(d_to(ib, ia) <= reach):
                continue
            same = np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[-1] - pb[-1])
            flip = np.linalg.norm(pa[0] - pb[-1]) + np.linalg.norm(pa[-1] - pb[0])
            pb_al = pb if same <= flip else pb[::-1]
            if not off_faces(pa, pb_al, fa, fb):
                refused["the faces lie over each other (a step)"] += 1
                continue
            ends = (np.linalg.norm(pa[0] - pb_al[0]), np.linalg.norm(pa[-1] - pb_al[-1]))
            if bridge(ea, eb, fa, pa, pb, "wedge" if min(ends) <= tip else "slot"):
                used.update((ia, ib))
                break
    # 2. one edge against two or more (the far side split at a vertex): the long edge cut at each of the far side's
    # vertices and each piece bridged to its own edge
    for ia in free:
        if ia in used:
            continue
        fa, ea, pa, ta = edges[ia][0], edges[ia][1], edges[ia][2], edges[ia][3]
        part = [ib for ib in free if ib not in used and edges[ib][0] != fa and near(ia, ib)
                and np.all(d_to(ib, ia) <= reach) and d_to(ib, ia).max() > floor]
        if len(part) < 2:
            continue
        D = np.array([d_to(ia, ib) for ib in part])
        owner = D.argmin(axis=0)
        if not np.all(D.min(axis=0) <= reach):
            continue
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve

        ca = BRepAdaptor_Curve(ea)
        if not ca.Is3DCurve():
            continue
        crv = ca.Curve().Curve()
        pieces = []
        for j, ib in enumerate(part):
            if not np.any(owner == j):
                continue
            pb = edges[ib][2]
            ps = []
            for p in (pb[0], pb[-1]):
                pr = GeomAPI_ProjectPointOnCurve(gp_Pnt(*map(float, p)), crv, ca.FirstParameter(), ca.LastParameter())
                if pr.NbPoints():
                    ps.append(pr.LowerDistanceParameter())
            if len(ps) == 2:
                pieces.append((min(ps), max(ps), ib))
        if len(pieces) < 2:
            continue
        pieces.sort()
        # (the pieces cover the long edge end to end, a break where the far side's two edges meet)
        cuts = [ta[0]] + [0.5 * (pieces[k][1] + pieces[k + 1][0]) for k in range(len(pieces) - 1)] + [ta[-1]]
        ok_all = True
        new_faces = []
        for k, (_t0, _t1, ib) in enumerate(pieces):
            sa = _sub_edge(ea, cuts[k], cuts[k + 1])
            if sa is None:
                ok_all = False
                break
            ps_, _ = _edge_samples(sa, JOIN_SAMPLES)
            n0 = len(out)
            if not bridge(sa, edges[ib][1], fa, ps_, edges[ib][2], "one against two"):
                ok_all = False
                break
            new_faces.append(n0)
        if not ok_all:
            for n0 in sorted(new_faces, reverse=True):     # (all of it or none: a half-bridged edge left triangles)
                out.pop(n0)
                made.pop(n0)
                kinds["one against two"] -= 1
            refused["one edge against two: a piece could not be bridged"] += 1
            continue
        used.add(ia)
        used.update(p[2] for p in pieces)
    kinds = Counter({k: v for k, v in kinds.items() if v > 0})
    # 3. a corner notch: a small closed loop of free edges where three or more faces meet, turning at its corners,
    # filled by a patch on its loop
    notches, why_n = _notches([*mids, *out], t_u)
    for f in notches:
        out.append(f)
        made.append((-1, 0.0, 0.0))
        kinds["corner notch"] += 1
    refused.update(why_n)
    # (the mid-faces as cut lead the faces handed back when any was cut: the caller swaps them in)
    if n_cut:
        kinds["overlap cut back"] = n_cut
    return [*(mids if n_cut else []), *out], {"made": made, "kinds": dict(kinds), "refused": dict(refused),
                                              "mids_from": src if n_cut else None}


def _notches(faces: list, t_u: float) -> tuple[list, dict]:
    """SURF-22: the patches for the corner notches of `faces` (sewn at JOIN_MIN walls), and why others were not
    patched {why: count}."""
    from collections import Counter

    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCP.GeomAbs import GeomAbs_C0
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    refused: Counter = Counter()
    sew = BRepBuilderAPI_Sewing(JOIN_MIN * t_u)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    fb = ShapeAnalysis_FreeBounds(sew.SewedShape(), JOIN_MIN * t_u, False, False)
    out = []
    ex = TopExp_Explorer(fb.GetClosedWires(), TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        ex.Next()
        es = []
        e_ex = TopExp_Explorer(w, TopAbs_EDGE)
        while e_ex.More():
            es.append(TopoDS.Edge_s(e_ex.Current()))
            e_ex.Next()
        pts = np.vstack([_edge_samples(e, 6)[0] for e in es])
        span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
        if span > NOTCH_WALLS * t_u:
            continue                                   # (the sheet's rim, a hole: not a notch)
        owners = set()
        for e in es:
            mid = _edge_samples(e, 3)[0][1]
            from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
            from OCP.gp import gp_Pnt

            v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, mid))).Vertex()
            ds = []
            for f in faces:
                d = BRepExtrema_DistShapeShape(v, f)
                ds.append(float(d.Value()) if d.IsDone() and d.NbSolution() else math.inf)
            owners.add(int(np.argmin(ds)))
        if len(owners) < 3:
            refused["a small loop of free edges on fewer than three faces (a hole)"] += 1
            continue
        # (corners: where the loop turns by more than NOTCH_TURN between edges)
        turns = 0
        for k, e in enumerate(es):
            p_, _ = _edge_samples(e, 4)
            q_, _ = _edge_samples(es[(k + 1) % len(es)], 4)
            a_ = p_[-1] - p_[-2]
            b_ = q_[1] - q_[0]
            if np.linalg.norm(p_[-1] - q_[0]) > np.linalg.norm(p_[-1] - q_[-1]):
                b_ = q_[-2] - q_[-1]
            na, nb = np.linalg.norm(a_), np.linalg.norm(b_)
            if na > 0 and nb > 0 and math.degrees(math.acos(max(-1.0, min(1.0, a_ @ b_ / (na * nb))))) > NOTCH_TURN:
                turns += 1
        if turns < 3:
            refused["a small loop of free edges with no corners (a hole)"] += 1
            continue
        try:
            mk = BRepOffsetAPI_MakeFilling()
            for e in es:
                mk.Add(e, GeomAbs_C0)
            mk.Build()
            face = TopoDS.Face_s(mk.Shape()) if mk.IsDone() else None
        except Exception as exc:  # noqa: BLE001 - this notch left as it was
            logger.debug("two skins: a corner notch was not patched (%s)", exc)
            face = None
        if face is None or face.IsNull() or not BRepCheck_Analyzer(face).IsValid():
            refused["a corner notch's patch could not be made"] += 1
            continue
        out.append(face)
    return out, dict(refused)


# ------------------------------------------------------------------------------- holes on their bores ----
#: SURF-20, A HOLE ON A SLOPE IS ROUNDED OUT. A pair's mid-face is where the two skins' half offsets overlap, so a
#: hole punched square to the part through a sloped or curved stretch of sheet (a bolt hole on a boss's flank) is cut
#: out as BOTH skins' holes laid over each other: two ellipses a wall's slope apart, with horns of metal where they
#: cross and the offset surface folding at the hole's edge (a stamped part: 9 elements of no area and 20 past
#: Nastran's limits there, and 10 minutes of the mesher's trials spent on them). Where the sheet's edge faces hold a
#: round bore (faces that fit one cylinder within BORE_FIT of its radius, BORE_TURN degrees round) and the hole is
#: cut wider than the bore by more than BORE_ROUND walls: when the hole is an inner wire of both faces of one pair,
#: that pair's mid-faces are made again with the hole filled and the bore cut out - the hole exactly the bore
#: (_on_bore_exact); else (the hole's rim spread over several faces) the mid-faces round it are cut back to a circle about the
#: bore's axis BORE_CLEAR walls past the hole's widest point: the hole is round, as wide as the pairs already cut it
#: at its widest, and its edge clean - only when no mid-face reaches BORE_INSIDE walls inside the bore (then the
#: hole is not the bore's: a stamped part's are within a hundredth of a wall). Left as cut when that would open
#: it into the outline or another hole.
#: (Filling it back to the bore was tried - the mid-faces' own surfaces carried on, a thin plate through their
#: points - and lay 0.15 to 0.8 walls off the sheet on the stamped part's flanks: not kept.)
ROUND_HOLES = True
BORE_FIT = 0.02
BORE_TURN = 300.0
BORE_ROUND = 0.1
BORE_CLEAR = 0.05
#: ... and only when no mid-face reaches more than this share of the wall inside the bore
BORE_INSIDE = 0.02
BORE_BINS = 36


def _nodes(face, defl: float, step: float | None = None) -> np.ndarray:
    """A face's tessellation nodes (its own units) and, with `step`, points inside it about `step` apart (a flat
    face's tessellation has none inside)."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh

    incremental_mesh(face, defl, 0.3, relative=False, parallel=False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return np.zeros((0, 3))
    trsf = loc.Transformation()
    pts = []
    for i in range(1, tri.NbNodes() + 1):
        p = tri.Node(i).Transformed(trsf)
        pts.append((p.X(), p.Y(), p.Z()))
    if step and len(pts) > 2:
        pts += _inside_points(face, np.array(pts), step)
    return np.array(pts)


def _inside_points(face, rim: np.ndarray, step: float) -> list:
    """Points on the face, inside its trim, about `step` apart (at most 120 a side)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    n = int(min(120, max(4, float(np.ptp(rim, axis=0).max()) / step)))
    srf = BRepAdaptor_Surface(face)
    cls = BRepTopAdaptor_FClass2d(face, 1e-9)
    out = []
    for u in np.linspace(u0, u1, n + 2)[1:-1]:
        for v in np.linspace(v0, v1, n + 2)[1:-1]:
            if cls.Perform(gp_Pnt2d(float(u), float(v))) == TopAbs_IN:
                q = srf.Value(float(u), float(v))
                out.append((q.X(), q.Y(), q.Z()))
    return out


def _cylinder(points: np.ndarray, normals: np.ndarray):
    """(a point on the axis, the axis, the radius, the turn in degrees) of the cylinder the points and normals lie on,
    or None when they do not (BORE_FIT)."""
    if len(points) < 12:
        return None
    w, v = np.linalg.eigh(normals.T @ normals)
    if w[0] > 0.02 * w.sum():
        return None                     # the normals are not all square to one axis
    d = v[:, 0]
    a = np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0])
    a /= np.linalg.norm(a)
    b = np.cross(d, a)
    xy = np.c_[points @ a, points @ b]
    m = np.c_[xy, np.ones(len(xy))]
    sol, *_ = np.linalg.lstsq(m, (xy ** 2).sum(axis=1), rcond=None)
    cx, cy = 0.5 * sol[0], 0.5 * sol[1]
    r = math.sqrt(max(sol[2] + cx * cx + cy * cy, 0.0))
    if r <= 0:
        return None
    rho = np.hypot(xy[:, 0] - cx, xy[:, 1] - cy)
    if float(np.abs(rho - r).max()) > BORE_FIT * r:
        return None
    ang = np.sort(np.degrees(np.arctan2(xy[:, 1] - cy, xy[:, 0] - cx)) % 360.0)
    gaps = np.diff(np.r_[ang, ang[0] + 360.0])
    turn = 360.0 - float(gaps.max())
    centre = cx * a + cy * b + float(np.mean(points @ d)) * d
    return centre, d, r, turn


def _face_points_normals(face, defl: float) -> tuple[np.ndarray, np.ndarray]:
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad.occ_box import incremental_mesh

    incremental_mesh(face, defl, 0.3, relative=False, parallel=False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return np.zeros((0, 3)), np.zeros((0, 3))
    trsf = loc.Transformation()
    xyz = np.array([[q.X(), q.Y(), q.Z()] for q in (tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1))])
    t = np.array([[tri.Triangle(i).Value(j) - 1 for j in (1, 2, 3)] for i in range(1, tri.NbTriangles() + 1)])
    n = np.cross(xyz[t[:, 1]] - xyz[t[:, 0]], xyz[t[:, 2]] - xyz[t[:, 0]])
    ln = np.linalg.norm(n, axis=1)
    ok = ln > 0
    return xyz[t[ok]].mean(axis=1), n[ok] / ln[ok][:, None]


def bores(faces: list, got: Skins, *, mm_per_unit: float) -> list[tuple]:
    """The sheet's round bores: (a point on the axis, the axis, the radius, its edge faces), own units - the edge
    faces (and faces left) that fit one cylinder together all the way round (BORE_TURN)."""
    t_u = got.thickness_mm / float(mm_per_unit)
    fits = []
    for k in sorted(set(got.edges) | set(got.left)):
        p, n = _face_points_normals(faces[k], 0.02 * t_u)
        c = _cylinder(p, n)
        if c is not None and c[2] < 50.0 * t_u:
            fits.append((k, c, p, n))
    out: list[tuple] = []
    used: set[int] = set()
    for i, (k, (c0, d, r, _turn), p, n) in enumerate(fits):
        if k in used:
            continue
        members, pts, nrm = [k], [p], [n]
        for k2, (c2, d2, r2, _t2), p2, n2 in fits[i + 1:]:
            if k2 in used or abs(r2 - r) > 3 * BORE_FIT * r or abs(abs(float(d @ d2)) - 1.0) > 1e-3:
                continue
            off = (c2 - c0) - float((c2 - c0) @ d) * d
            if float(np.linalg.norm(off)) <= 3 * BORE_FIT * r:
                members.append(k2)
                pts.append(p2)
                nrm.append(n2)
        c = _cylinder(np.vstack(pts), np.vstack(nrm))
        if c is not None and c[3] >= BORE_TURN:
            used.update(members)
            height = float(np.abs((np.vstack(pts) - c[0]) @ c[1]).max())
            out.append((c[0], c[1], c[2], members, height))
    return out


def _cyl_solid(c0: np.ndarray, d: np.ndarray, r: float, half: float):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    base = c0 - half * d
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*map(float, base)), gp_Dir(*map(float, d))), float(r),
                                    float(2.0 * half)).Shape()


def _boolean(kind: str, a, b, fuzzy: float) -> list:
    """The faces of `a` cut by / in common with `b` (SURF-21: in a forked child with BOOL_DEADLINE_S, unless this is
    one already)."""
    if not _CHILD[0]:
        return _bounded(lambda: (_boolean_here(kind, a, b, fuzzy), None), BOOL_DEADLINE_S)[0]
    return _boolean_here(kind, a, b, fuzzy)


def _boolean_here(kind: str, a, b, fuzzy: float) -> list:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
    from OCP.TopTools import TopTools_ListOfShape

    from meshpipeline.cad import midsurface as ms

    op = BRepAlgoAPI_Cut() if kind == "cut" else BRepAlgoAPI_Common()
    la, lb = TopTools_ListOfShape(), TopTools_ListOfShape()
    la.Append(a)
    lb.Append(b)
    op.SetArguments(la)
    op.SetTools(lb)
    op.SetFuzzyValue(fuzzy)
    op.SetRunParallel(False)
    op.Build()
    if not op.IsDone():
        raise ValueError(f"the {kind} failed")
    return [f for f in ms._faces(op.Shape()) if ms._area(f) > 0]


def _round_one(mids: list, ts_mm: list[float], bore: tuple, t_u: float, pairs: list[int] | None = None,
               seen: dict | None = None) -> tuple | None:
    """One bore's hole rounded out (ROUND_HOLES): the new mid-faces, their walls and pairs, or None to leave it."""
    from meshpipeline.cad import midsurface as ms

    c0, d, r, _members, height = bore
    seen = {} if seen is None else seen
    nodes = []
    for f in mids:                      # (each face sampled once for all the bores: the faces are kept in got.mids)
        if id(f) not in seen:
            seen[id(f)] = (f, _nodes(f, 0.05 * t_u, 0.5 * t_u))
        nodes.append(seen[id(f)][1])
    reach = r + 6.0 * t_u
    half = height + reach
    # only the sheet round this bore (never another stretch of the part its axis passes near): the mid-surface's
    # points near the bore set its plane there; a point counts when it lies near that plane (a sheet curving away
    # over the ring is allowed 0.7 of its distance out)
    close = []
    for q in nodes:
        if len(q):
            rel = q - c0
            h = rel @ d
            rho = np.linalg.norm(rel - np.outer(h, d), axis=1)
            close.append(q[(rho < r + 2.0 * t_u) & (np.abs(h) <= height + 2.0 * t_u)])
    close_pts = np.vstack(close) if close else np.zeros((0, 3))
    if len(close_pts) < 6:
        return None
    centre = close_pts.mean(axis=0)
    _w, v = np.linalg.eigh((close_pts - centre).T @ (close_pts - centre))
    plane_n = v[:, 0]
    near, rows = [], []
    for i, q in enumerate(nodes):
        if not len(q):
            continue
        rel = q - c0
        h = rel @ d
        rho = np.linalg.norm(rel - np.outer(h, d), axis=1)
        ang = (np.degrees(np.arctan2(rel @ _perp(d)[0], rel @ _perp(d)[1])) % 360.0)
        off = np.abs((q - centre) @ plane_n)
        keep = (rho < reach) & (np.abs(h) <= half) & (off <= t_u + 0.7 * rho)
        if keep.any():
            near.append(i)
            rows.append(np.c_[rho[keep], ang[keep], h[keep]])
    if not rows:
        return None
    pts = np.vstack(rows)
    bins = (pts[:, 1] // (360.0 / BORE_BINS)).astype(int)
    hole = np.full(BORE_BINS, np.inf)
    for b in range(BORE_BINS):
        sel = pts[bins == b, 0]
        if len(sel):
            hole[b] = float(sel.min())
    if not np.isfinite(hole).all():
        logger.info("two skins: hole r=%.3g: no sheet round it on every side (%d of %d directions)", r,
                    int(np.isfinite(hole).sum()), BORE_BINS)
        return None                     # open to the outline (or another hole) on some side: left as it is
    over, under = float(hole.max() - r), float(r - hole.min())
    logger.info("two skins: hole r=%.3g: cut %.3g wider and %.3g narrower than its bore", r, over, under)
    if max(over, under) <= BORE_ROUND * t_u:
        return None
    if over <= BORE_ROUND * t_u or under > BORE_INSIDE * t_u:
        return None                     # on its bore already, or not round its bore at all (metal inside it): as cut
    R1 = r + over + BORE_CLEAR * t_u
    for b in range(BORE_BINS):
        sel = pts[bins == b, 0]
        if not ((sel > R1 + 0.1 * t_u) & (sel < reach)).any():
            logger.info("two skins: hole r=%.3g: no sheet all round past %.3g", r, R1)
            return None                 # rounding it out would open it into the outline or another hole
    cyl = _cyl_solid(c0, d, R1, half)
    fuzzy = 1e-4 * t_u
    pairs = pairs if pairs is not None and len(pairs) == len(mids) else [-1] * len(mids)
    kept, kept_t, kept_p, before, after = [], [], [], 0.0, 0.0
    for i, f in enumerate(mids):
        q = nodes[i]
        if i in near and len(q):
            rel = q - c0
            rho = np.linalg.norm(rel - np.outer(rel @ d, d), axis=1)
            inside = (rho < R1) & (np.abs(rel @ d) <= half) & (np.abs((q - centre) @ plane_n) <= t_u + 0.7 * rho)
            if inside.any():
                cut = _boolean("cut", f, cyl, fuzzy)
                before += ms._area(f)
                after += sum(ms._area(g) for g in cut)
                for g in cut:
                    kept.append(g)
                    kept_t.append(ts_mm[i])
                    kept_p.append(pairs[i])
                continue
        kept.append(f)
        kept_t.append(ts_mm[i])
        kept_p.append(pairs[i])
    taken = before - after
    # what was taken lies between the hole as cut and the round one: never more than that ring's area
    if taken < 0 or taken > math.pi * (R1 * R1 - r * r) * 1.05:
        logger.info("two skins: hole r=%.3g: rounding it out took %.4g, more than its ring; left as cut", r, taken)
        return None
    logger.info("two skins: hole r=%.3g rounded out to %.3g (%.3g taken)", r, R1, taken)
    return kept, kept_t, kept_p


def _perp(d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    a = np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0])
    a /= np.linalg.norm(a)
    return a, np.cross(d, a)


def round_holes(faces: list, got: Skins, *, mm_per_unit: float) -> int:
    """ROUND_HOLES on `got.mids` in place: how many holes were drawn on their bores or rounded out."""
    t_u = got.thickness_mm / float(mm_per_unit)
    done = 0
    seen: dict = {}
    for bore in bores(faces, got, mm_per_unit=mm_per_unit):
        try:
            if _on_bore_exact(faces, got, bore, t_u):
                done += 1
                continue
            new = _round_one(list(got.mids), list(got.mid_t_mm), bore, t_u, list(got.mid_pair), seen)
        except Exception as exc:  # noqa: BLE001 - this hole as the pairs cut it
            logger.info("two skins: a hole was not rounded out (%s: %s)", type(exc).__name__, str(exc)[:120])
            new = None
        if new is not None:
            got.mids, got.mid_t_mm = new[0], new[1]
            got.mid_pair = new[2] if len(new) > 2 else [-1] * len(got.mids)
            done += 1
    got.holes_rounded = done
    return done


def _bore_wires(face, c0, d, r: float) -> list:
    """The face's inner wires lying on the bore all round."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    outer = BRepTools.OuterWire_s(face)
    out = []
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        ex.Next()
        if w.IsSame(outer):
            continue
        on = True
        ee = TopExp_Explorer(w, TopAbs_EDGE)
        while ee.More() and on:
            c = BRepAdaptor_Curve(TopoDS.Edge_s(ee.Current()))
            a, b = c.FirstParameter(), c.LastParameter()
            q = np.array([[c.Value(a + (b - a) * i / 6).X(), c.Value(a + (b - a) * i / 6).Y(),
                           c.Value(a + (b - a) * i / 6).Z()] for i in range(7)])
            rel = q - c0
            on = float(np.abs(np.linalg.norm(rel - np.outer(rel @ d, d), axis=1) - r).max()) <= BORE_FIT * r
            ee.Next()
        if on:
            out.append(w)
    return out


def _without_wires(face, drop: list):
    """The face with the inner wires `drop` filled (its own surface carried over them)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    outer = BRepTools.OuterWire_s(face)
    mk = BRepBuilderAPI_MakeFace(BRep_Tool.Surface_s(face), outer, True)
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        ex.Next()
        if not w.IsSame(outer) and not any(w.IsSame(x) for x in drop):
            mk.Add(w)
    if not mk.IsDone():
        return None
    f = mk.Face()
    from OCP.ShapeFix import ShapeFix_Face

    fix = ShapeFix_Face(f)
    fix.Perform()
    f = fix.Face()
    if face.Orientation() != f.Orientation():
        f.Orientation(face.Orientation())
    return f


def _on_bore_exact(faces: list, got: Skins, bore: tuple, t_u: float) -> bool:
    """A bore whose hole is an inner wire of both faces of one pair: that pair's mid-faces made again with the hole
    filled in both skins, and the bore cut out of them - the hole exactly where the bore crosses the mid-surface.
    False (nothing changed) when no such pair, the bore is already met within BORE_ROUND walls, or the new mid-faces
    are not one piece more than the bore takes."""
    from meshpipeline.cad import midsurface as ms

    c0, d, r, _members, height = bore
    for i, p in enumerate(got.pairs):
        wa, wb = _bore_wires(faces[p.a], c0, d, r), _bore_wires(faces[p.b], c0, d, r)
        if not wa or not wb:
            continue
        idx = [k for k, j in enumerate(got.mid_pair) if j == i]
        if not idx:
            return False
        old = [got.mids[k] for k in idx]
        nodes = np.vstack([_nodes(f, 0.05 * t_u) for f in old])
        rel = nodes - c0
        rho = np.linalg.norm(rel - np.outer(rel @ d, d), axis=1)
        near = rho < r + 2.0 * t_u
        if not near.any() or float(np.abs(rho[near].min() - r)) <= BORE_ROUND * t_u and                 float(rho[near & (rho < r + BORE_ROUND * t_u * 4)].max(initial=r) - r) <= BORE_ROUND * t_u:
            return False                 # the hole is on its bore already
        fa, fb = _without_wires(faces[p.a], wa), _without_wires(faces[p.b], wb)
        if fa is None or fb is None:
            return False
        filled = _mid_of(fa, fb, t_u)
        if not filled:
            return False
        cyl = _cyl_solid(c0, d, r, height + 8.0 * t_u)
        made = [g for f in filled for g in _boolean("cut", f, cyl, 1e-4 * t_u)]
        a_old, a_new = sum(ms._area(f) for f in old), sum(ms._area(f) for f in made)
        # the new mid-faces add at most the over-cut back: never less than before, never more than the bore's ring
        if not made or a_new < a_old - 1e-3 * a_old or a_new - a_old > math.pi * ((r + 2.0 * t_u) ** 2 - r * r):
            logger.info("two skins: hole r=%.3g: the pair made again measures %.4g against %.4g; left as cut", r,
                        a_new, a_old)
            return False
        keep = [k for k in range(len(got.mids)) if k not in set(idx)]
        got.mids = [got.mids[k] for k in keep] + made
        got.mid_t_mm = [got.mid_t_mm[k] for k in keep] + [p.thickness_mm] * len(made)
        got.mid_pair = [got.mid_pair[k] for k in keep] + [i] * len(made)
        logger.info("two skins: hole r=%.3g drawn on its bore (%.4g of mid-face given back)", r, a_new - a_old)
        return True
    return False


#: SURF-20a, SEWN HARDER INTO A SOLID FIRST: the two skins and their edges sewn at these shares of the measured
#: thickness, smallest first (never past a quarter of it: two skins a thickness apart are never sewn to each other),
#: faces smaller across than twice the tolerance left out (slivers of the export that sew to nothing). Kept when every
#: shell closes into a valid solid whose volume is a sheet's (VOLUME_BAND of the paired area over two times the
#: thickness): the part then takes the solid route's own mid-surface (cad/midsurface), joins, holes and all.
SEW_SHARES = (0.01, 0.03, 0.1, 0.25)
VOLUME_BAND = (0.6, 1.6)


@dataclass
class Solid:
    shape: object
    tol_mm: float
    left: list[int]           # faces left out (smaller across than twice the tolerance)
    left_area_mm2: float
    volume_mm3: float


def _across(face) -> float:
    from meshpipeline.cad import midsurface as ms

    lo, hi = ms._box(face)
    return float(np.linalg.norm(hi - lo))


def sew_solid(faces: list, got: Skins, *, mm_per_unit: float) -> Solid | None:
    """SURF-20a: the loose skins sewn into one or more valid solids of a sheet's volume, or None."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad import midsurface as ms

    mm = float(mm_per_unit)
    t_u = got.thickness_mm / mm
    paired_mm2 = sum(ms._area(faces[k]) for k in got.paired) * mm * mm
    want = 0.5 * paired_mm2 * got.thickness_mm
    across = [_across(f) for f in faces]
    for share in SEW_SHARES:
        tol = share * t_u
        left = [k for k, a in enumerate(across) if a <= 2.0 * tol]
        keep = [f for k, f in enumerate(faces) if k not in set(left)]
        sw = BRepBuilderAPI_Sewing(tol)
        for f in keep:
            sw.Add(f)
        sw.Perform()
        sewn = sw.SewedShape()
        if ms._free_edge_list(sewn):
            continue
        shells = ms._map(sewn, TopAbs_SHELL)
        made, ok = [], shells.Extent() > 0
        for i in range(1, shells.Extent() + 1):
            mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shells.FindKey(i)))
            if not mk.IsDone():
                ok = False
                break
            s = mk.Solid()
            BRepLib.OrientClosedSolid_s(s)
            fix = ShapeFix_Solid(s)
            fix.Perform()
            s = fix.Solid()
            if not BRepCheck_Analyzer(s).IsValid():
                ok = False
                break
            made.append(s)
        if not ok:
            continue
        vol = sum(abs(ms._volume(s)) for s in made) * mm ** 3
        if want <= 0 or not (VOLUME_BAND[0] * want <= vol <= VOLUME_BAND[1] * want):
            logger.info("two skins: sewn at %.3g mm into a solid of %.4g mm3, not a sheet's %.4g", tol * mm, vol, want)
            continue
        return Solid(shape=ms._compound(made), tol_mm=tol * mm, left=left,
                     left_area_mm2=sum(ms._area(faces[k]) for k in left) * mm * mm, volume_mm3=vol)
    return None


def read(shape, *, mm_per_unit: float, deadline_s: float = 600.0, mids: bool = True) -> Skins | None:
    """SURF-20: the file's loose faces read as two skins of a sheet, with their mid-faces made (`mids`); None when
    they are not (or nothing could be read): the surface route goes on as before. Never raises."""
    from meshpipeline.cad import midsurface as ms

    try:
        faces = ms._faces(shape)
        got = detect(faces, mm_per_unit=mm_per_unit)
        if not got.two_skins:
            logger.info("two skins: not read as two skins (%s)", got.why)
            return None
        if not mids:
            return got
        mid_surface(faces, got, mm_per_unit=mm_per_unit, deadline_s=deadline_s)
        return got if got.mids else None
    except Exception as exc:  # noqa: BLE001 - read as before
        logger.warning("two skins: not read (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def mid_shape(got: Skins):
    """The mid-faces as one compound (the file's units)."""
    from meshpipeline.cad import midsurface as ms

    return ms._compound(list(got.mids))


__all__ = ["RULE", "Pair", "Skins", "detect", "mid_shape", "mid_surface", "read"]
