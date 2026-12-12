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
from collections import Counter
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
    mid_why: list[str] = field(default_factory=list)          # SURF-25: why each mid-face is a face of its own
    mid_src: list[int] = field(default_factory=list)          # SURF-25: the maker's face each came from (-1: none)
    counts: list = field(default_factory=list)                # SURF-25: [(step, faces after it)]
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
    restored: dict = field(default_factory=dict)              # SURF-23: {pair: the step that took its mid-face}
    pair_skin: dict = field(default_factory=dict)             # SURF-23: {pair: its smaller skin's area, own units}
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
                "holes_rounded": self.holes_rounded, "faces_by_step": [[k, n] for k, n in self.counts],
                "mids_cut_to_both_skins": len(self.cut_to_both),
                "pairs_past_a_skin": len(self.past_skin),
                "past_skin_faces": sorted({f"Face_{k + 1}" for i in self.past_skin if i < len(self.pairs)
                                           for k in (self.pairs[i].a, self.pairs[i].b)})[:50],
                "past_skin_mm": round(self.past_skin_mm, 3),
                "junctions_bridged": self.bridges, "bridged_mm": round(self.bridged_mm, 1),
                "bridge_kinds": self.bridge_kinds, "bridges_refused": self.bridges_refused,
                "bridge_gap_mm": round(self.bridge_gap_mm, 3),
                "mids_put_back": len(self.restored),
                "mids_put_back_by": dict(sorted(Counter(self.restored.values()).items())),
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
    want = abs(ms._area(small))

    tries: list = []                              # (SURF-23: each maker tried - name, area or None, what came of it)
    barred: list = []                             # (area, faces) a maker gave under the bar

    def whole(name: str, faces_) -> list:
        """The maker's faces when they cover the pair (MAKER_AREA of the smaller skin, at least), else []."""
        faces_ = list(faces_ or [])
        have = sum(abs(ms._area(f)) for f in faces_)
        if faces_ and have < MAKER_AREA * want:
            logger.info("two skins: a mid-face maker gave %.1f of a pair's %.1f: the next one tried", have, want)
            tries.append((name, have, "under the bar"))
            barred.append((have, faces_))
            return []
        tries.append((name, have, "kept" if faces_ else "none"))
        return faces_

    def attempt(name: str, make) -> list:
        # (SURF-21: each maker in a forked child with MAKER_DEADLINE_S - one that never returns gives way to the next)
        try:
            return whole(name, _bounded(lambda: (make(), None), MAKER_DEADLINE_S)[0])
        except Stalled as exc:
            tries.append((name, None, f"stopped ({str(exc)[:80]})"))
        except Exception as exc:  # noqa: BLE001 - the next maker is tried
            tries.append((name, None, f"failed ({type(exc).__name__}: {str(exc)[:80]})"))
            logger.debug("two skins: %s mid-face failed (%s)", name, exc)
        return []

    got: list = []
    if ms.offset_skins(fa, fb):
        got = attempt("offset", lambda: ms.offset_mid(small, big, t_u, fuzzy)[0])
    if not got:
        got = attempt("half-offsets", lambda: ms.overlap(_toward(fa, fb, 0.5 * t_u), _toward(fb, fa, 0.5 * t_u),
                                                          fuzzy))
    if not got:
        got = attempt("fitted", lambda: ms.fitted_mid_refined(small, big, t_u, fuzzy, wall_wide=True)[0])
    if not got:
        got = attempt("half offset whole", lambda: _half_offset_whole(small, big, t_u))
    if not got and barred:
        # (SURF-23: the bar only ever hands the pair to a maker that covers more - never to nothing. Every maker under
        # it, or failed: the most any gave, as the makers gave it before the bar)
        have, got = max(barred, key=lambda x: x[0])
        tries.append(("the most under the bar", have, "kept"))
        logger.warning("two skins: no mid-face maker covered %.0f%% of a pair's %.1f; the most one gave (%.1f) kept",
                       100.0 * MAKER_AREA, want, have)
    if not got:
        logger.warning("two skins: no mid-face maker gave a face for a pair (%s)",
                       "; ".join(f"{n}: {w}" for n, _a, w in tries) or "none tried")
    got = list(got or [])
    if told is not None:
        told["made"] = list(got)                  # (the maker's faces, before any cut: KEPT's reference)
        told["tries"] = list(tries)
        told["skin"] = want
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
#: SURF-20, A MID-FACE COVERS ITS PAIR. A maker's mid-faces are kept only when their area is at least MAKER_AREA of the
#: pair's smaller skin; less, and the next maker is tried. A groove floor with two bolt holes (a B-spline skin of three
#: wires): the offset and the fitted makers both gave a lens of 5.8 mm2 for a 2,468 mm2 floor, taken as made - the
#: floor was missing from the mid-surface, the holes with it. The last maker gave 2,449 mm2. (A tenth, not more: two
#: skins split at different places pair faces that overlap only in part - a mid-face of a quarter of the smaller skin
#: is right there)
MAKER_AREA = 0.1
TRIM_DEADLINE_S = 30.0
#: (a hole's Boolean cut, ROUND_HOLES: stopped, that hole stays as the pairs cut it)
BOOL_DEADLINE_S = 30.0
#: (set in a child: what it runs is not forked again)
_CHILD = [False]
#: SURF-21b, A BOUND IS WORK, NOT THE WALL CLOCK. Every bounded step's limit is counted in the child's own CPU seconds
#: (Linux /proc), not seconds on the wall: on a machine loaded by other work (a real part run beside six test runs) the
#: wall-clock bound stopped the junctions' step at 60 s and threw away every bridge it had made - a loaded machine gave
#: another model than an idle one. A step that reports its units of work (_unit) is bounded per unit: the limit is
#: the CPU spent since the last unit began, so a long run of quick units is never stopped. A child that uses no CPU at
#: all for STALL_WALL_S on the wall (blocked, not working) is stopped too. Where /proc cannot be read, the wall clock.
STALL_WALL_S = 900.0
_FEED: list = [None]                  # (in a child: the pipe to the parent, for units begun and checkpoints)
_SKIP: set = set()                    # (in a child: the units to pass over - they stalled on an earlier try)
_UNITS = [0]


class Stalled(TimeoutError):
    """A bounded step stopped: `unit` (the number of the unit of work it stalled in, None when it reported none),
    `label` (what that unit was), `ckpt` (the last checkpoint it sent, None if none)."""

    def __init__(self, msg: str, unit=None, label: str = "", ckpt=None):
        super().__init__(msg)
        self.unit, self.label, self.ckpt = unit, label, ckpt
        self.partial = None


def _send(msg) -> None:
    import pickle
    import struct

    fh = _FEED[0]
    if fh is None:
        return
    data = pickle.dumps(msg)
    fh.write(struct.pack("<Q", len(data)) + data)
    fh.flush()


def _unit(label: str = "") -> bool:
    """SURF-21b: a unit of work begins (numbered in order: a deterministic step numbers its units the same each run).
    True when this unit is to be passed over - it stalled on an earlier try."""
    n = _UNITS[0]
    _UNITS[0] += 1
    if _FEED[0] is not None:
        _send(("unit", n, label))
    return n in _SKIP


def _work_s() -> float:
    """SURF-21b: the CPU seconds this process and its children that have ended have used."""
    import os

    t = os.times()
    return t.user + t.system + t.children_user + t.children_system


def _cpu_s(pid: int) -> float | None:
    """The CPU seconds (user + system, all threads) process `pid` has used; None when /proc cannot tell."""
    import os

    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read().decode("ascii", "replace")
        fields = raw[raw.rindex(")") + 2:].split()
        return (int(fields[11]) + int(fields[12])) / float(os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


def fork_call(fn, limit: float, what: str = "a model step", skip=None):
    """`fn()` in a plain forked child, its result (which must pickle) back through a pipe; Stalled (a TimeoutError)
    past `limit` CPU seconds in one unit of work (SURF-21b; the child killed), ValueError for its own exception. A
    plain fork, not multiprocessing: the shell mesh runs in a daemonic process, which multiprocessing does not let
    have children - there the bounded steps all failed at once ("daemonic processes are not allowed to have
    children") and the faces were never merged. `skip`: units the child passes over."""
    import os
    import pickle
    import select
    import signal
    import struct

    if not hasattr(os, "fork") or limit <= 0 or _CHILD[0]:
        return fn()
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:                                        # the child: run, send, leave
        os.close(r_fd)
        try:
            _CHILD[0] = True
            _SKIP.clear()
            _SKIP.update(skip or ())
            _UNITS[0] = 0
            with os.fdopen(w_fd, "wb") as fh:
                _FEED[0] = fh
                try:
                    msg = ("ok", fn())
                    pickle.dumps(msg)
                except BaseException as exc:  # noqa: BLE001 - told to the parent, which raises it there
                    msg = ("error", f"{type(exc).__name__}: {exc}")
                _send(msg)
        finally:
            os._exit(0)
    os.close(w_fd)
    buf = b""
    result = None
    unit, label, ckpt = None, "", None
    try:
        with os.fdopen(r_fd, "rb", buffering=0) as fh:
            cpu0 = _cpu_s(pid)
            wall0 = time.monotonic()
            cpu_seen, cpu_seen_at = cpu0, wall0
            eof = False
            while not eof and result is None:
                if select.select([fh], [], [], 0.5)[0]:
                    chunk = fh.read(1 << 20)
                    eof = not chunk
                    buf += chunk
                    while len(buf) >= 8:
                        size = struct.unpack("<Q", buf[:8])[0]
                        if len(buf) < 8 + size:
                            break
                        msg = pickle.loads(buf[8:8 + size])  # noqa: S301 - our own forked child, our own pipe
                        buf = buf[8 + size:]
                        if msg[0] == "unit":
                            unit, label = msg[1], msg[2]
                            cpu0, wall0 = _cpu_s(pid), time.monotonic()
                        elif msg[0] == "ckpt":
                            ckpt = msg[1]
                        else:
                            result = msg
                    if result is not None or eof:
                        break
                now = time.monotonic()
                cpu = _cpu_s(pid)
                if cpu is None or cpu0 is None:
                    spent = now - wall0                       # (no /proc: the wall clock, as before)
                    stuck = False
                else:
                    spent = cpu - cpu0
                    if cpu_seen is None or cpu > cpu_seen + 1e-6:
                        cpu_seen, cpu_seen_at = cpu, now
                    stuck = now - cpu_seen_at > STALL_WALL_S
                if spent > limit or stuck:
                    where = f" (in {label})" if label else ""
                    why = f"used no CPU for {STALL_WALL_S:.0f} s" if stuck else f"ran past {limit:.0f} CPU s"
                    raise Stalled(f"{what} {why}{where} and was stopped", unit, label, ckpt)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)
    if result is None:
        raise ValueError(f"{what} ended without an answer")
    status, out = result
    if status != "ok":
        raise ValueError(out)
    return out


_CKPT_PATH: list = [None]             # (in a _bounded child: where its checkpoints' faces are written)


def shape_to(shape, path: str) -> None:
    """SURF-21b: a shape handed back from a forked child. Binary BRep (every number exact), read back here first: the
    binary reader rebuilds each surface through its checking constructor, and an offset of a B-spline with a C0 knot
    (made by BRepOffset without that check - IGES B-splines often have one) is refused on reading ("EXCEPTION in
    BinTools_SurfaceSet::ReadSurface"): the step's whole result was lost. Such a shape is written as BRep text, which
    reads it back. Written beside `path` and moved there whole."""
    import os

    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    tmp = path + ".tmp"
    BinTools.Write_s(shape, tmp)
    try:
        ok = BinTools.Read_s(TopoDS_Shape(), tmp)
    except Exception:  # noqa: BLE001 - refused on reading: text below
        ok = False
    if not ok:
        BRepTools.Write_s(shape, tmp)
        try:
            ok = BRepTools.Read_s(TopoDS_Shape(), tmp, BRep_Builder())
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            raise ValueError("the shape could not be written so that it reads back")
    os.replace(tmp, path)


def shape_from(shape, path: str) -> bool:
    """The shape shape_to wrote: binary BRep, else BRep text."""
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools

    try:
        if BinTools.Read_s(shape, path):
            return True
    except Exception:  # noqa: BLE001 - not binary: the text reader
        pass
    try:
        return bool(BRepTools.Read_s(shape, path, BRep_Builder()))
    except Exception:  # noqa: BLE001
        return False


def _faces_to(faces, path: str) -> None:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for f in faces:
        b.Add(comp, f)
    shape_to(comp, path)


def _faces_from(path: str, n: int) -> list:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Shape

    comp = TopoDS_Shape()
    if not shape_from(comp, path):
        raise ValueError("the faces could not be read back")
    out = []
    ex = TopExp_Explorer(comp, TopAbs_FACE)
    while ex.More():
        out.append(TopoDS.Face_s(ex.Current()))
        ex.Next()
    if len(out) != n:
        raise ValueError(f"{len(out)} faces read back of {n}")
    return out


def _checkpoint(faces, extra) -> None:
    """SURF-21b: in a _bounded child, the work finished so far (faces, extra as the step would hand them back): kept
    by the parent when a later unit stalls."""
    if _CKPT_PATH[0] is None or _FEED[0] is None:
        return
    faces = list(faces)
    _faces_to(faces, _CKPT_PATH[0])
    _send(("ckpt", (len(faces), extra)))


def _bounded(fn, limit: float, skip=None) -> tuple[list, object]:
    """`fn()` -> (faces, extra) run in a forked child stopped after `limit` CPU seconds in one unit of work (Stalled,
    with `partial` the last checkpoint's (faces, extra) when one was sent); `extra` must pickle. The faces come back
    in order with their orientation (a binary BRep)."""
    import os
    import tempfile

    if not hasattr(os, "fork") or limit <= 0 or _CHILD[0]:
        faces, extra = fn()
        return list(faces or []), extra
    with tempfile.TemporaryDirectory(prefix="two_skins_") as tmp:
        path = os.path.join(tmp, "faces.bin")

        def child():
            _CKPT_PATH[0] = path + ".ckpt"
            faces, extra = fn()
            faces = list(faces or [])
            _faces_to(faces, path)
            return len(faces), extra

        try:
            n, extra = fork_call(child, limit, skip=skip)
        except Stalled as exc:
            if exc.ckpt is not None:
                try:
                    exc.partial = (_faces_from(path + ".ckpt", exc.ckpt[0]), exc.ckpt[1])
                except Exception as exc2:  # noqa: BLE001 - nothing kept from the stalled step
                    logger.debug("two skins: a checkpoint was not read back (%s)", exc2)
            raise
        return _faces_from(path, n), extra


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

    a_made = sum(ms._area(f) for f in made)
    whys = []
    for name, fn in (("slabs", trim), ("rims", lambda: _cut_at_rims(made, fa, fb, t_u))):
        try:
            # (SURF-21: the skins' thickening and the Booleans in a forked child with TRIM_DEADLINE_S - an offset of
            # a B-spline skin that never returned held a customer part for over an hour)
            cut, after = _bounded(fn, TRIM_DEADLINE_S)
        except Exception as exc:  # noqa: BLE001 - not cut this way: the next, else kept as made, and told
            logger.info("two skins: the mid-faces could not be cut to both skins by %s (%s: %s)", name,
                        type(exc).__name__, exc)
            whys.append(f"{name}: {type(exc).__name__}: {str(exc)[:80]}")
            continue
        if not cut:
            whys.append(f"{name}: nothing left")
        elif after > OVER_WALLS * t_u:
            whys.append(f"{name}: still {after / t_u:.2f} walls past")
        elif sum(ms._area(g) for g in cut) > 1.001 * a_made:
            whys.append(f"{name}: the cut grew the area")
        elif (much := _cut_took_too_much(made, cut, worst, t_u)) is not None:
            logger.info("two skins: a cut to both skins was undone (%s): %s", name, much)
            whys.append(f"{name}: undone, {much}")
        else:
            logger.info("two skins: a mid-face ran %.3g past a skin's edge (%.2f walls): cut to where both skins are "
                        "(%s)", worst, worst / t_u, name)
            return cut, True, 0.0
    logger.warning("two skins: a mid-face runs %.3g past a skin's edge (%.2f walls) and could not be cut back to "
                   "where both skins are: kept as made, and told (%s)", worst, worst / t_u, "; ".join(whys))
    return made, False, worst


def _rim_walls(skin, reach: float, only=None) -> list:
    """The skin's edges (`only` those, when given) swept along its normals `reach` to each side: one ruled face an
    edge (the side walls of the skin thickened, made without offsetting the skin itself)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepFill import BRepFill
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array1OfPnt
    from OCP.TopAbs import TopAbs_REVERSED

    srf = BRepAdaptor_Surface(skin)
    flip = -1.0 if skin.Orientation() == TopAbs_REVERSED else 1.0
    walls = []
    for e in _edges_of(skin):
        if BRep_Tool.Degenerated_s(e) or (only is not None and not any(e.IsSame(x) for x in only)):
            continue
        c3, c2 = BRepAdaptor_Curve(e), BRepAdaptor_Curve2d(e, skin)
        n = 17
        qs, ds = [], []
        for t in np.linspace(c3.FirstParameter(), c3.LastParameter(), n):
            uv = c2.Value(float(t))
            pr = BRepLProp_SLProps(srf, uv.X(), uv.Y(), 1, 1e-9)
            if not pr.IsNormalDefined():
                break
            nn = pr.Normal()
            p = c3.Value(float(t))
            qs.append(np.array([p.X(), p.Y(), p.Z()]))
            ds.append(flip * reach * np.array([nn.X(), nn.Y(), nn.Z()]))
        else:
            # (each wall carried on past its edge's ends by the reach, along the edge: the walls of two edges meeting at
            # a corner of the rim overlap there, so a thin strip past the corner is cut off whole)
            for at, nxt in ((0, 1), (-1, -2)):
                tg = qs[at] - qs[nxt]
                ln_ = float(np.linalg.norm(tg))
                if ln_ > 0:
                    q_end = qs[at] + reach * tg / ln_
                    if at == 0:
                        qs.insert(0, q_end)
                        ds.insert(0, ds[0])
                    else:
                        qs.append(q_end)
                        ds.append(ds[-1])
            lo_, hi_ = TColgp_Array1OfPnt(1, len(qs)), TColgp_Array1OfPnt(1, len(qs))
            for k, (q, d) in enumerate(zip(qs, ds, strict=True)):
                lo_.SetValue(k + 1, gp_Pnt(*map(float, q - d)))
                hi_.SetValue(k + 1, gp_Pnt(*map(float, q + d)))
            try:
                a = BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(lo_).Curve()).Edge()
                b = BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(hi_).Curve()).Edge()
                w = BRepFill.Face_s(a, b)
            except Exception as exc:  # noqa: BLE001 - this edge's wall not made
                logger.debug("two skins: a skin edge's wall was not made (%s)", exc)
                continue
            if not w.IsNull() and BRepCheck_Analyzer(w).IsValid():
                walls.append(w)
    return walls


RIM_PAST_MIDDLE = 0.002
#: SURF-20, THE CUT TAKES ONLY A SLIVER (hard rule). A piece the rim cut leaves out must be small and thin: at most
#: RIM_DROP_SHARE of its mid-face's area, no wider (twice its area over its outline) than CUT_WIDE_PAST times the
#: overrun measured on the pair. And the whole cut (either way) is undone
#: when it takes more area than CUT_AREA_PAST times (the overrun x the mid-faces' outline), or leaves a mid-face out
#: whole. Why: on the customer part (5a9e4dd72) the cut judged by the triangles' middles took whole narrow
#: mid-faces - the band of faces round the big opening over two thirds of its loop, the groove's fillet strip along
#: the groove, a ring beside a bolt hole - whose two skins end a little apart, so the whole narrow face read as past:
#: free edges 217 -> 482, open length 274 -> 667 mm
RIM_DROP_SHARE = 0.2
CUT_WIDE_PAST = 1.5
CUT_AREA_PAST = 1.5


def _outline(faces: list) -> float:
    """The length of the faces' edges (own units)."""
    from OCP.BRep import BRep_Tool

    total = 0.0
    for f in faces:
        for e in _edges_of(f):
            if BRep_Tool.Degenerated_s(e):
                continue
            q, _ = _edge_samples(e, 17)
            total += float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum())
    return total


def _cut_took_too_much(made: list, cut: list, worst: float, t_u: float) -> str | None:
    """Why the cut of the mid-faces `made` to `cut` is to be undone (None when it may stand): it took more area than
    the overrun can hold, or more than RIM_DROP_SHARE of any one mid-face (one left out whole among them)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import midsurface as ms

    a_made = sum(abs(ms._area(f)) for f in made)
    a_cut = sum(abs(ms._area(f)) for f in cut)
    allowed = CUT_AREA_PAST * worst * _outline(made)
    if a_made - a_cut > allowed + 1e-9 * a_made:
        return f"it took {a_made - a_cut:.3g} of {a_made:.3g} (the overrun holds {allowed:.3g})"
    # (each piece is of the mid-face it lies on: a point inside it on that face)
    kept = [0.0] * len(made)
    for g in cut:
        pts = _over_points(g)
        if not len(pts):
            continue
        p = pts[len(pts) // 2] if len(pts) > 2 * OVER_EDGE_SAMPLES else pts.mean(axis=0)
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
        d = [float(BRepExtrema_DistShapeShape(v, f).Value()) for f in made]
        kept[int(np.argmin(d))] += abs(ms._area(g))
    for f, a_k in zip(made, kept, strict=True):
        a_f = abs(ms._area(f))
        if a_k < (1.0 - RIM_DROP_SHARE) * a_f:
            return "it left a mid-face out whole" if a_k <= 1e-9 * a_f else \
                f"it took {1 - a_k / a_f:.0%} of a mid-face"
    return None


def _middles_past(face, skin, t_u: float) -> float:
    """How far past the skin the middles of the face's own triangles lie, at the median (own units)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location

    BRepMesh_IncrementalMesh(face, 0.05 * t_u, False, 0.3)
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    if tri is None or tri.NbTriangles() == 0:
        return 0.0
    mids = []
    for k in range(1, tri.NbTriangles() + 1):
        a, b, c = tri.Triangle(k).Get()
        p = [tri.Node(x) for x in (a, b, c)]
        mids.append([sum(q.X() for q in p) / 3, sum(q.Y() for q in p) / 3, sum(q.Z() for q in p) / 3])
    mids = np.array(mids)[:: max(1, len(mids) // 60)]
    return float(np.median(_past(mids, skin, 0.5 * t_u)))


def _cut_at_rims(made: list, fa, fb, t_u: float, overrun_only: bool = False) -> tuple[list, float]:
    """OVERLAP_TRIM's second way, with no offset of a skin (one past its bend's radius fails): each skin's edges
    swept along its normals (_rim_walls) split the mid-faces; the pieces past that skin are left out. (the pieces,
    how far they still run past a skin)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_ListOfShape

    from meshpipeline.cad import midsurface as ms

    reach = OVER_SLAB * t_u
    pieces = list(made)
    worst = _worst_past(made, fa, fb, t_u)
    for skin in (fa, fb):
        walls = _rim_walls(skin, reach)
        out = []
        for m in pieces:
            lo, hi = ms._box(m)
            near = []
            for w in walls:
                wl, wh = ms._box(w)
                if np.all(wh >= lo - reach) and np.all(wl <= hi + reach):
                    near.append(w)
            if not near:
                out.append(m)
                continue
            sp = BRepAlgoAPI_Splitter()
            args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
            args.Append(m)
            for w in near:
                tools.Append(w)
            sp.SetArguments(args)
            sp.SetTools(tools)
            sp.SetFuzzyValue(1e-4 * t_u)
            sp.Build()
            subs = []
            ex = TopExp_Explorer(sp.Shape(), TopAbs_FACE)
            while ex.More():
                subs.append(TopoDS.Face_s(ex.Current()))
                ex.Next()
            # (a piece is past the skin when the middles of its own small triangles lie past it, most of them: a
            # thin strip touches the rim all along its cut side, so its edge points read nought - its triangles'
            # middles all lie inside it, past the rim)
            # (and only a sliver goes: small against its mid-face, and thin - never a whole face, never a strip
            # wider than the overrun measured)
            a_m = abs(ms._area(m))
            keep = []
            body = max(subs, key=lambda x: abs(ms._area(x))) if subs else None
            for s_ in subs:
                a_s = abs(ms._area(s_))
                wide = 2.0 * a_s / max(_outline([s_]), 1e-12)
                if overrun_only:
                    # (SURF-23's put-back: any piece past the skin goes, whatever its size - but never the body, the
                    # largest piece of the face)
                    sliver = len(subs) > 1 and s_ is not body
                else:
                    sliver = (len(subs) > 1 and a_s <= RIM_DROP_SHARE * a_m
                              and wide <= CUT_WIDE_PAST * worst)
                if not sliver or _middles_past(s_, skin, t_u) <= RIM_PAST_MIDDLE * t_u:
                    keep.append(s_)
            out.extend(keep if keep else [m])
        pieces = [g for g in out if ms._area(g) > 1e-6 * t_u * t_u]
    return pieces, (_worst_past(pieces, fa, fb, t_u) if pieces else math.inf)


def _gentle_cut(made: list, fa, fb, t_u: float) -> tuple[list | None, str]:
    """SURF-23: a put-back pair's mid-faces cut at the skins' rims, in a forked child - first slivers only
    (_cut_at_rims: a piece at most RIM_DROP_SHARE of its face, no wider than CUT_WIDE_PAST x the overrun), then the
    overrun only (every piece past a skin but the face's body, its largest piece). A cut is had only when it takes no
    more than the overrun can hold (CUT_AREA_PAST x the overrun x the outline) and leaves it running less far past.
    (the faces or None, what was done or why not)."""
    worst = _worst_past(made, fa, fb, t_u)
    if worst <= OVER_WALLS * t_u:
        return None, "it does not run past a skin"
    a_made = sum(abs(_area_of(f)) for f in made)
    allowed = CUT_AREA_PAST * worst * _outline(made)
    whys = []
    for name, only in (("slivers only", False), ("the overrun only", True)):
        try:
            cut, after = _bounded(lambda only_=only: _cut_at_rims(made, fa, fb, t_u, overrun_only=only_),
                                  TRIM_DEADLINE_S)
        except Exception as exc:  # noqa: BLE001 - the next way
            whys.append(f"{name}: {type(exc).__name__}")
            continue
        taken = a_made - sum(abs(_area_of(f)) for f in cut)
        if not cut:
            whys.append(f"{name}: nothing left")
        elif after >= worst:
            whys.append(f"{name}: still {after / t_u:.2f} walls past")
        elif taken > allowed + 1e-9 * a_made:
            whys.append(f"{name}: it took {taken:.3g} of {a_made:.3g} (the overrun holds {allowed:.3g})")
        else:
            return list(cut), f"{name}, {taken:.3g} of {a_made:.3g} taken, {after / t_u:.2f} walls past after"
    return None, "; ".join(whys)


def _area_of(f) -> float:
    from meshpipeline.cad import midsurface as ms

    return float(ms._area(f))


def mid_surface(faces: list, got: Skins, *, mm_per_unit: float, deadline_s: float = 600.0) -> Skins:
    """The mid-faces of every pair (in place on `got`). A pair that gives none has its faces told left."""
    mm = float(mm_per_unit)
    started = time.time()
    cpu0 = _work_s()
    made_of: dict[int, list] = {}                 # (SURF-23: each pair's mid-faces as its maker gave them)
    made_n = 0                                    # (SURF-25: the makers' faces, before any cut)
    tries_of: dict[int, list] = {}                # (SURF-23: each pair's makers, as tried)
    for i, p in enumerate(got.pairs):
        # (SURF-21b: the CPU this process and its finished children spent, not the wall clock - a loaded machine
        # must give the same mid-faces as an idle one)
        if _work_s() - cpu0 > deadline_s:
            got.no_mid.extend(range(i, len(got.pairs)))
            for j in range(i, len(got.pairs)):
                tries_of[j] = [("none tried", None, f"the stage's {deadline_s:.0f} CPU s ran out")]
            logger.warning("two skins: the mid-face stage's %.0f CPU s ran out: %d pair(s) of %d got no mid-face",
                           deadline_s, len(got.pairs) - i, len(got.pairs))
            break
        told: dict = {}
        made = _mid_of(faces[p.a], faces[p.b], p.thickness_mm / mm, told)
        tries_of[i] = told.get("tries") or []
        if "skin" in told:
            got.pair_skin[i] = float(told["skin"])
        if not made:
            got.no_mid.append(i)
            continue
        made_of[i] = told.get("made") or list(made)
        n_made = len(made_of[i])
        maker = next((n_ for n_, _a, w in reversed(told.get("tries") or []) if str(w).startswith("kept")), "a maker")
        made_n += n_made
        if len(made) == n_made:
            why_ = [f"{maker}'s face {k + 1} of {n_made}" for k in range(n_made)]
        else:
            why_ = [f"{maker}'s {n_made} face(s), {len(made)} pieces after the cut to both skins"] * len(made)
        if told.get("cut"):
            got.cut_to_both.append(i)
        if told.get("past"):
            got.past_skin.append(i)
            got.past_skin_mm = max(got.past_skin_mm, float(told["past"]) * mm)
        got.mids += made
        got.mid_t_mm += [p.thickness_mm] * len(made)
        got.mid_pair += [i] * len(made)
        got.mid_why += why_
        got.mid_src += ([made_n - n_made + k for k in range(n_made)] if len(made) == n_made
                        else [made_n - n_made] * len(made))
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
    snaps = {"the cut to where both skins are": (list(got.mids), list(got.mid_pair))}
    got.counts = [("makers", made_n), ("cut to both skins", len(got.mids))]
    if ROUND_HOLES and got.mids:
        try:
            round_holes(faces, got, mm_per_unit=mm)
        except Exception as exc:  # noqa: BLE001 - the holes as the pairs cut them
            logger.warning("two skins: the holes on slopes were not rounded out (%s: %s)", type(exc).__name__,
                           str(exc)[:200])
    snaps["rounding the holes on slopes"] = (list(got.mids), list(got.mid_pair))
    if len(got.mid_why) != len(got.mids):         # (the holes re-made faces: each said as of its pair)
        got.mid_why = [f"re-made by the holes' rounding (pair {i})" for i in got.mid_pair]
        got.mid_src = [-1] * len(got.mids)
    got.counts.append(("holes rounded", len(got.mids)))

    def guard(put_back: bool, when: str) -> set:
        if not (KEPT and (made_of or tries_of)):
            return set()
        try:
            return _kept(got, made_of, snaps, got.thickness_mm / mm, mm=mm, tries=tries_of, put_back=put_back,
                         when=when, recut=lambda i, fs: _gentle_cut(fs, faces[got.pairs[i].a], faces[got.pairs[i].b],
                                                                    got.pairs[i].thickness_mm / mm))
        except Exception as exc:  # noqa: BLE001 - not checked: told
            logger.warning("two skins: the mid-faces were not checked against their makers' (%s: %s)",
                           type(exc).__name__, str(exc)[:200])
            return set()

    def junctions() -> None:
        if _junctions_on() and len(got.mids) > 1:
            t_u = got.thickness_mm / mm
            try:
                made, rec = _bridges_kept(got.mids, t_u)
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
                many = Counter(src)
                got.mid_src = [got.mid_src[i] if i < len(got.mid_src) else -1 for i in src]
                got.mid_why = [got.mid_why[i] + (f"; one of {many[i]} pieces the junctions cut it into"
                                                  if many[i] > 1 else "") for i in src]
            kinds_ = list(rec.get("kind_of") or [])
            for j, (f, (k, length, gap)) in enumerate(zip(made, rec.get("made") or [], strict=False)):
                got.mids.append(f)
                got.mid_why.append(f"a junction's own face ({kinds_[j] if j < len(kinds_) else 'bridge'})")
                got.mid_src.append(-1)
                k_ = k if k >= 0 else 0
                got.mid_t_mm.append(got.mid_t_mm[k_])
                got.mid_pair.append(got.mid_pair[k_])
                got.bridges += 1
                got.bridged_mm += length * mm
                got.bridge_gap_mm = max(got.bridge_gap_mm, gap * mm)
            got.bridge_kinds = dict(Counter(got.bridge_kinds) + Counter(rec.get("kinds") or {}))  # (both runs)
            got.bridges_refused = dict(rec.get("refused") or {})
            got.counts += [(f"junctions: {k}", n) for k, n in rec.get("counts") or []]
            if MERGE_BACK:
                try:
                    n_m = _merge_back(got, t_u)
                except Exception as exc:  # noqa: BLE001 - the pieces as they are, told
                    logger.warning("two skins: pieces of one maker face were not made one again (%s: %s)",
                                   type(exc).__name__, str(exc)[:200])
                    n_m = 0
                got.counts.append(("pieces of one maker face made one", len(got.mids)))
                if n_m:
                    logger.warning("two skins: %d maker face(s) cut into pieces by the junctions made one face again",
                                   n_m)
            if rec.get("slow"):
                logger.warning("two skins: %d junction step(s) ran past %.0f CPU s and were passed over, the rest kept: %s",
                               len(rec["slow"]), JOIN_DEADLINE_S, "; ".join(rec["slow"])[:400])
            # (told always, made or not: the run's log says what the junctions got)
            logger.warning("two skins: junctions bridged: %d (%s), %.0f mm, gaps up to %.2f mm; refused: %d (%s)",
                           got.bridges, ", ".join(f"{v} {k}" for k, v in got.bridge_kinds.items()) or "none",
                           got.bridged_mm, got.bridge_gap_mm, sum(got.bridges_refused.values()),
                           "; ".join(f"{v} {k}" for k, v in got.bridges_refused.items()) or "none")
        elif not _junctions_on():
            logger.warning("two skins: junction bridges off (%s=0)", JOIN_ENV)

    # SURF-23: a pair the cut or the holes took is put back BEFORE the junctions, which then split, snap, cut back and
    # bridge it like any other (put back after them, a maker's face of the same area as the cut one broke a band: the
    # junctions' work on its edges - split at the neighbours' corners, seams made one, overlaps cut back - was gone)
    if guard(True, "before the junctions"):
        snaps = {k: (list(got.mids), list(got.mid_pair)) for k in snaps}
    junctions()
    # (one the junctions took is put back after them, and the junctions are run once more over the whole, so it
    # joins its neighbours as the others do; then told only)
    if guard(True, "after the junctions"):
        junctions()
        guard(False, "after the junctions again")
    got.counts.append(("the model's end", len(got.mids)))
    _faces_table(got, made_n, mm)
    got.seconds += time.time() - started
    return got


#: SURF-23, NO PAIR LOSES ITS MID-FACE (hard rule). At the end of the two-skin model stage - after the cut to where
#: both skins are, the holes rounded out, the junctions' cuts, bridges, patches and seams - every pair that had a
#: mid-face from its maker still has at least KEPT_SHARE of that area in the model, and the whole mid-surface at least
#: KEPT_TOTAL of the makers' area (held to what the cut to where both skins are left). A point of the maker's faces is
#: kept when it lies over a face of the model: within KEPT_WALLS walls of one of the pair's own faces, or within
#: OVERLAP_ON walls of another pair's face (where the junctions cut a mid-face back because it lay over that one) -
#: and in both cases with its nearest point INSIDE that face, never on its edge (a neighbour beside a narrow strip
#: reaches the strip's points only at its own edge: it does not keep them). A pair that fails goes back to its maker's
#: faces (as made, uncut) and the log names the step that took it (the first step after which it was under
#: KEPT_SHARE). The makers' bar never leaves a pair with nothing (_mid_of keeps the most any maker gave), and every
#: pair's row - each maker tried with its area or why it gave none, the area after the cut, at the end, the share kept,
#: the step - is logged at WARNING as one table. Why: on the customer part a round of cut and junction changes left
#: whole narrow mid-faces out - the band round the big opening, the groove's fillet strip, the face by a bolt hole:
#: open length 274 -> 669 mm - and no guard on any one step fired; the first guard then missed pairs no maker made at
#: all and points a neighbour reached at its edge.
KEPT = True
KEPT_SHARE = 0.8
KEPT_TOTAL = 0.98
KEPT_WALLS = 0.1
KEPT_POINTS = 240                                # (points per pair, at most)
KEPT_STEP_WALLS = 0.5                            # (the points about this many walls apart)
KEPT_SPLIT_MAX = 40                              # (a triangle split at most this many ways a side)
KEPT_MIN_WALLS2 = 1.0                            # (a maker's face smaller than this many walls squared: never put back alone)
KEPT_PIECE = 0.9                                 # (a face of a put-back pair this much over its maker's faces: a piece of them)


def _kept_points(faces: list, t_u: float) -> tuple[np.ndarray, np.ndarray]:
    """(points, their areas) on `faces`, spread evenly: each of OCC's own triangles (on copies) split into sub-
    triangles about KEPT_STEP_WALLS walls across, each sub-triangle's middle taken ON the surface (by its parameters),
    weighted by its area; at most KEPT_POINTS, drawn by area. (The triangles' own middles were the first measure: a
    flat face of 4,855 mm2 read from 4 points, each a quarter of the face - a cut taking a 3 mm sliver read as a
    quarter, a half or three quarters of the face lost, and the face was put back uncut.)"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    step = KEPT_STEP_WALLS * t_u
    pts, ws = [], []
    for f in faces:
        g = TopoDS.Face_s(BRepBuilderAPI_Copy(f).Shape())
        BRepMesh_IncrementalMesh(g, 0.1 * t_u, False, 0.3)
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(g, loc)
        if tri is None:
            continue
        tr = loc.Transformation()
        srf = BRepAdaptor_Surface(g) if tri.HasUVNodes() else None
        for k in range(1, tri.NbTriangles() + 1):
            ids = tri.Triangle(k).Get()
            a, b, c = (np.array(tri.Node(x).Transformed(tr).Coord()) for x in ids)
            area = 0.5 * float(np.linalg.norm(np.cross(b - a, c - a)))
            if area <= 0.0:
                continue
            longest = max(float(np.linalg.norm(b - a)), float(np.linalg.norm(c - b)), float(np.linalg.norm(a - c)))
            n = max(1, min(KEPT_SPLIT_MAX, math.ceil(longest / step)))
            uv = [np.array(tri.UVNode(x).Coord()) for x in ids] if srf is not None else None
            # (the n x n sub-triangles' middles, in barycentric terms)
            for i in range(n):
                for j in range(n - i):
                    for up in ((0,) if i + j == n - 1 else (0, 1)):
                        if up:
                            l1, l2 = (i + 2.0 / 3.0) / n, (j + 2.0 / 3.0) / n
                        else:
                            l1, l2 = (i + 1.0 / 3.0) / n, (j + 1.0 / 3.0) / n
                        l0 = 1.0 - l1 - l2
                        if uv is not None:
                            u, v = l0 * uv[0] + l1 * uv[1] + l2 * uv[2]
                            q = srf.Value(float(u), float(v))
                            pts.append(np.array([q.X(), q.Y(), q.Z()]))
                        else:
                            pts.append(l0 * a + l1 * b + l2 * c)
                        ws.append(area / (n * n))
    if not pts:
        return np.zeros((0, 3)), np.zeros(0)
    P, W = np.array(pts), np.array(ws)
    if len(P) > KEPT_POINTS:
        pick = np.random.default_rng(0).choice(len(P), KEPT_POINTS, replace=False, p=W / W.sum())
        P, W = P[pick], np.full(KEPT_POINTS, W.sum() / KEPT_POINTS)
    return P, W


def _hits(P: np.ndarray, faces: list, boxes: list, tol: float, done=None) -> np.ndarray:
    """SURF-23: which points of P lie over one of `faces` - within tol, the nearest point inside the face (not on its
    edge or corner). `done`: points already kept (not looked at again)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape, BRepExtrema_IsInFace
    from OCP.gp import gp_Pnt

    hit = np.zeros(len(P), dtype=bool) if done is None else done.copy()
    for k, p in enumerate(P):
        if hit[k]:
            continue
        v = None
        for f, (lo, hi) in zip(faces, boxes, strict=True):
            if np.any(p < lo - tol) or np.any(p > hi + tol):
                continue
            v = v or BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
            d = BRepExtrema_DistShapeShape(v, f)
            if not (d.IsDone() and d.NbSolution()) or d.Value() > tol:
                continue
            if any(d.SupportTypeShape2(n) == BRepExtrema_IsInFace for n in range(1, d.NbSolution() + 1)):
                hit[k] = True
                break
    return hit


def _covered(P: np.ndarray, W: np.ndarray, faces: list, boxes: list, tol: float) -> float:
    """The area-weighted share of points P (weights W) lying over one of `faces` (_hits)."""
    if not len(P) or W.sum() <= 0:
        return 1.0
    return float(W[_hits(P, faces, boxes, tol)].sum() / W.sum())


def _kept(got, made_of: dict, snaps: dict, t_u: float, mm: float = 1.0, tries: dict | None = None,
          recut=None, put_back: bool = True, when: str = "at the end") -> set:
    """KEPT (SURF-23): each pair's share of its maker's mid-face left in the model; a pair under KEPT_SHARE (or the
    pairs losing most, while the whole is under KEPT_TOTAL) put back to its maker's faces, told with the step; every
    pair's row logged."""
    from meshpipeline.cad import midsurface as ms

    tries = tries or {}
    tol, tol_other = KEPT_WALLS * t_u, max(KEPT_WALLS, OVERLAP_ON) * t_u
    pts = {i: _kept_points(fs, t_u) for i, fs in made_of.items()}
    area = {i: float(sum(abs(ms._area(f)) for f in fs)) for i, fs in made_of.items()}

    def shares(mids_: list, pair_: list, which) -> dict:
        boxes = [ms._box(f) for f in mids_]
        out = {}
        for i in which:
            P, W = pts[i]
            if not len(P) or W.sum() <= 0:
                out[i] = 1.0
                continue
            own = [k for k, pr in enumerate(pair_) if pr == i]
            hit = _hits(P, [mids_[k] for k in own], [boxes[k] for k in own], tol)
            if W[hit].sum() < KEPT_SHARE * W.sum() or not hit.all():
                other = [k for k, pr in enumerate(pair_) if pr != i]
                hit = _hits(P, [mids_[k] for k in other], [boxes[k] for k in other], tol_other, done=hit)
            out[i] = float(W[hit].sum() / W.sum())
        return out

    def own_area(mids_: list, pair_: list) -> dict:
        out: dict = {}
        for f, pr in zip(mids_, pair_, strict=False):
            out[pr] = out.get(pr, 0.0) + abs(ms._area(f))
        return out

    now = shares(got.mids, got.mid_pair, made_of)
    # (the whole held to what the cut to where both skins are left - that cut takes the overruns, by its own census
    # guard; each pair to its maker's area)
    first = next(iter(snaps.values()), None)
    base = shares(first[0], first[1], made_of) if first is not None else dict.fromkeys(made_of, 1.0)
    total = sum(area[i] * base[i] for i in made_of)
    left = sum(area[i] * min(now[i], base[i]) for i in made_of)
    # (a maker's face under KEPT_MIN_WALLS2 of a wall squared is smaller than one element: the junctions' patches
    # stand for it, and put back it would lie over them - counted in the whole, never put back alone)
    small = {i for i in made_of if area[i] < KEPT_MIN_WALLS2 * t_u * t_u}
    bad = {i for i in made_of if now[i] < KEPT_SHARE and i not in small}
    for i in sorted(set(made_of) - small, key=lambda i_: -area[i_] * (base[i_] - min(now[i_], base[i_]))):
        if left + sum(area[j] * (base[j] - min(now[j], base[j])) for j in bad) >= KEPT_TOTAL * total:
            break
        bad.add(i)
    # (the step that took it: the first snapshot after which the pair was under its share)
    steps = list(snaps.items())
    by: dict = {}
    for i in sorted(made_of):
        if now[i] >= KEPT_SHARE and i not in bad:
            continue
        by[i] = "the junctions' cuts, patches and seams"
        for name, (mids_s, pair_s) in steps:
            if shares(mids_s, pair_s, [i])[i] < KEPT_SHARE:
                by[i] = name
                break
    cut_area = own_area(*first) if first is not None else {}
    end_area = own_area(got.mids, got.mid_pair)
    if not put_back:
        bad = set()
    _pair_table(got, made_of, tries, area, cut_area, end_area, now, by, bad, mm, small, when)
    if not bad:
        logger.info("two skins: every pair keeps its mid-face (%.1f%% of the cut mid-faces' area in the model)",
                    100.0 * left / max(total, 1e-12))
        return set()
    back: dict = {}
    for i in sorted(bad):
        got.restored[i] = by[i]
        back[i] = list(made_of[i])
        how = "as its maker made it"
        # (a pair the cut to where both skins are took: as made, its overrun is back in and the neighbours will not
        # sew there - the gentle cut first, slivers only, kept when the maker's face is still KEPT_SHARE in it)
        if recut is not None and by[i] == next(iter(snaps), None):
            try:
                gentle, why = recut(i, made_of[i])
            except Exception as exc:  # noqa: BLE001 - as made
                gentle, why = None, f"{type(exc).__name__}: {str(exc)[:80]}"
            if gentle:
                back[i] = list(gentle)
                P, W = pts[i]
                share = 1.0 if not len(P) or W.sum() <= 0 else \
                    float(W[_hits(P, gentle, [ms._box(f) for f in gentle], tol)].sum() / W.sum())
                how = f"cut gently ({why}; {100.0 * share:.0f}% of the maker's face covered)"
            else:
                how = f"as its maker made it (no gentle cut: {why})"
        logger.warning("two skins: pair %d kept only %.0f%% of its mid-face (%.1f of %.1f mm2): put back %s; taken "
                       "by %s", i, 100.0 * now[i], area[i] * now[i] * mm * mm, area[i] * mm * mm, how, by[i])
    # (the pair's own faces out - those still marked as its - and its maker's faces in)
    # (only the pieces of its maker's faces: a bridge or patch the junctions made and marked with the pair - most of
    # it off the maker's faces - stays, else putting the pair back opened the junctions round it)
    boxes_of = {i: [ms._box(f) for f in made_of[i]] for i in bad}
    keep = []
    for k, pr in enumerate(got.mid_pair):
        if pr in bad:
            P, W = _kept_points([got.mids[k]], t_u)
            if not len(P) or W[_hits(P, made_of[pr], boxes_of[pr], tol)].sum() >= KEPT_PIECE * W.sum():
                continue
        keep.append(k)
    t_of = {pr: got.mid_t_mm[k] for k, pr in enumerate(got.mid_pair)}
    got.mids = [got.mids[k] for k in keep]
    got.mid_t_mm = [got.mid_t_mm[k] for k in keep]
    got.mid_pair = [got.mid_pair[k] for k in keep]
    got.mid_why = [got.mid_why[k] if k < len(got.mid_why) else "?" for k in keep]
    got.mid_src = [got.mid_src[k] if k < len(got.mid_src) else -1 for k in keep]
    rest_boxes = [ms._box(f) for f in got.mids]
    for i in sorted(bad):
        for f in _put_back_checked(i, back[i], area[i], got.mids, got.mid_pair, rest_boxes, t_u, mm):
            got.mids.append(f)
            got.mid_t_mm.append(t_of.get(i, got.pairs[i].thickness_mm))
            got.mid_pair.append(i)
            got.mid_why.append(f"put back from its maker (SURF-23, taken by {by.get(i, '?')})")
            got.mid_src.append(-1)
    return bad


#: SURF-23: a put-back face whose nearest other mid-face is farther than this share of the wall shares no edge with
#: the rest - it floats
KEPT_FLOAT_WALLS = 0.01


def _put_back_checked(i: int, faces: list, made_area: float, mids: list, pairs: list, boxes: list, t_u: float,
                      mm: float) -> list:
    """SURF-23: a put-back pair's faces, checked against the model left: each one's area lying over another pair's
    mid-face (within OVERLAP_ON walls, inside it) is measured and told; a piece that shares no edge with the rest (no
    other mid-face within KEPT_FLOAT_WALLS walls) is dropped when it is a sliver (at most RIM_DROP_SHARE of the
    pair's maker area), else kept and told. The faces to put in."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    from meshpipeline.cad import midsurface as ms

    out = []
    a2 = mm * mm
    for f in faces:
        a_f = abs(ms._area(f))
        others = [k for k, pr in enumerate(pairs) if pr != i]
        P, W = _kept_points([f], t_u)
        over = 0.0
        if len(P) and W.sum() > 0 and others:
            hit = _hits(P, [mids[k] for k in others], [boxes[k] for k in others], OVERLAP_ON * t_u)
            over = a_f * float(W[hit].sum() / W.sum())
        lo, hi = ms._box(f)
        gap = math.inf
        for k, g in enumerate(mids):
            glo, ghi = boxes[k]
            if np.any(glo > hi + t_u) or np.any(ghi < lo - t_u):
                continue
            d = BRepExtrema_DistShapeShape(f, g)
            if d.IsDone() and d.NbSolution():
                gap = min(gap, float(d.Value()))
                if gap <= KEPT_FLOAT_WALLS * t_u:
                    break
        floats = gap > KEPT_FLOAT_WALLS * t_u
        if over > 0.0 or floats:
            logger.warning("two skins: pair %d put back: a face of %.1f mm2 lies %.1f mm2 over other pairs' mid-faces%s",
                           i, a_f * a2, over * a2,
                           "" if not floats else (f" and shares no edge with the rest ({gap * mm:.2f} mm off): "
                                                  + ("dropped (a sliver)" if a_f <= RIM_DROP_SHARE * made_area
                                                     else "kept")))
        if floats and a_f <= RIM_DROP_SHARE * made_area:
            continue
        out.append(f)
    return out


#: SURF-25, EVERY FACE SAID: the two-skin model's face count after each step (makers, cut, holes, each junction step,
#: the end) and per final face its pair, area, narrowest width and why it is a face of its own - in the log at
#: WARNING. Why: on the customer part the model handed the mesher 221 faces for the makers' 86 (median 4 elements a
#: face, the band round the opening cut into segments with thin patches between): where they came from was unread
FACES_TABLE = True
#: SURF-25b, A SPLIT STAYS ONLY WHERE AN EDGE IS NEEDED. After the junctions, the pieces one maker face was cut into
#: that still meet each other along an edge on the same surface are made one face again (OCC's unify-same-domain,
#: faces only: the outline keeps every vertex a junction put on it). Not where another face meets that edge (a
#: bridge or patch built to it): there the edge is a real boundary. Kept only when the merged faces are valid and
#: hold the pieces' area (MERGE_AREA)
MERGE_BACK = True
MERGE_AREA = 1e-3


def _merge_back(got, t_u: float) -> int:
    """MERGE_BACK on `got` in place: how many maker faces' pieces were made one again."""
    from collections import defaultdict

    from OCP.BRep import BRep_Builder
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopoDS import TopoDS_Shell

    from meshpipeline.cad import midsurface as ms

    if len(got.mid_src) != len(got.mids):
        return 0
    groups: dict = defaultdict(list)
    for k, s_ in enumerate(got.mid_src):
        if s_ >= 0:
            groups[s_].append(k)
    done = 0
    swap: dict = {}
    for _s, ks in sorted(groups.items()):
        if len(ks) < 2:
            continue
        pieces = [got.mids[k] for k in ks]
        # (an edge two pieces share that a face of another lies along is a real boundary: left as it is)
        inner = []
        for a_ in range(len(pieces)):
            for b_ in range(a_ + 1, len(pieces)):
                inner += [e for e in _edges_of(pieces[a_]) if any(e.IsSame(x) for x in _edges_of(pieces[b_]))]
        if not inner:
            continue
        others = [f for k, f in enumerate(got.mids) if k not in set(ks)]
        lo_hi = [ms._box(f) for f in others]
        needed = False
        for e in inner:
            pts, _ = _edge_samples(e, 5)
            for f, (lo, hi) in zip(others, lo_hi, strict=True):
                if np.any(pts.min(axis=0) > hi + 1e-3 * t_u) or np.any(pts.max(axis=0) < lo - 1e-3 * t_u):
                    continue
                if any(float(e_d) <= 1e-3 * t_u for e_d in _edge_near(pts, f)):
                    needed = True
                    break
            if needed:
                break
        if needed:
            continue
        shell = TopoDS_Shell()
        bb = BRep_Builder()
        bb.MakeShell(shell)
        for f in pieces:
            bb.Add(shell, f)
        u = ShapeUpgrade_UnifySameDomain(shell, False, True, False)
        u.Build()
        merged = ms._faces(u.Shape())
        if not merged or len(merged) >= len(pieces) or not all(BRepCheck_Analyzer(f).IsValid() for f in merged):
            continue
        a0, a1 = sum(abs(ms._area(f)) for f in pieces), sum(abs(ms._area(f)) for f in merged)
        if abs(a1 - a0) > MERGE_AREA * max(a0, 1e-12):
            continue
        swap[ks[0]] = merged
        for k in ks[1:]:
            swap[k] = []
        done += 1
    if not swap:
        return 0
    mids, t_mm, pair, why, src = [], [], [], [], []
    for k, f in enumerate(got.mids):
        new = swap.get(k, [f])
        for g in new:
            mids.append(g)
            t_mm.append(got.mid_t_mm[k])
            pair.append(got.mid_pair[k])
            why.append(got.mid_why[k].split("; one of")[0] + ("; made one again from the junctions' pieces"
                                                                 if k in swap else "") if k < len(got.mid_why)
                       else "?")
            src.append(got.mid_src[k])
    got.mids, got.mid_t_mm, got.mid_pair, got.mid_why, got.mid_src = mids, t_mm, pair, why, src
    return done


def _edge_near(pts: np.ndarray, face) -> list[float]:
    """Each point's distance to the nearest of the face's edges (own units)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    out = []
    es = list(_edges_of(face))
    for p in pts:
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
        out.append(min((float(BRepExtrema_DistShapeShape(v, e).Value()) for e in es), default=math.inf))
    return out


def _faces_table(got, made_n: int, mm: float) -> None:
    from meshpipeline.cad import midsurface as ms

    if not FACES_TABLE:
        return
    n = len(got.mids)
    logger.warning("two skins: faces by step - %s (%.2f x the makers')",
                   " | ".join(f"{k} {v}" for k, v in got.counts), n / max(made_n, 1))
    rows = []
    for k, f in enumerate(got.mids):
        try:
            w = ms.strip_width(f) * mm
        except Exception:  # noqa: BLE001 - unread: said
            w = float("nan")
        why = got.mid_why[k] if k < len(got.mid_why) else "?"
        pair = got.mid_pair[k] if k < len(got.mid_pair) else -1
        rows.append(f"{k:4d} | {pair:4d} | {abs(ms._area(f)) * mm * mm:9.1f} | {w:7.2f} | {why}")
    logger.warning("two skins: the model's faces - face | pair | area mm2 | narrowest mm | why its own face; %d "
                   "faces\n%s", n, "\n".join(rows))


def _pair_table(got, made_of: dict, tries: dict, area: dict, cut_area: dict, end_area: dict, now: dict, by: dict,
                bad: set, mm: float, small: set = frozenset(), when: str = "at the end") -> None:
    """SURF-23: one WARNING table, a row per pair: each maker tried (its area, or why it gave none), the area its
    maker gave, after the cut to where both skins are, at the end (the pair's own faces), the share of the maker's
    faces still in the model, the step that took it, and what was done. Areas in mm2."""
    a2 = mm * mm
    rows = []
    sum_made = sum_end = 0.0
    for i in range(len(got.pairs)):
        tried = "; ".join(f"{n} {'-' if a is None else f'{a * a2:.1f}'} {w}" for n, a, w in tries.get(i, []))
        skin = getattr(got, "pair_skin", {}).get(i)
        tried = (f"skin {skin * a2:.1f}; " if skin is not None else "") + tried
        if i in made_of:
            sum_made += area[i]
            sum_end += end_area.get(i, 0.0)
            what = "PUT BACK" if i in bad else ("small" if i in by and i in small else ("short" if i in by else "ok"))
            rows.append(f"  {i:4d} | {area[i] * a2:9.1f} | {cut_area.get(i, 0.0) * a2:9.1f} | "
                        f"{end_area.get(i, 0.0) * a2:9.1f} | {100.0 * now[i]:4.0f}% | {what:8s} | {by.get(i, '-')} | "
                        f"{tried}")
        else:
            why = "spare (both faces have a mid-face by another pair)" if i in set(got.spare) else "NO MID-FACE"
            rows.append(f"  {i:4d} | {'-':>9s} | {'-':>9s} | {'-':>9s} |    - | {why} | {tried}")
    logger.warning(f"two skins: mid-faces by pair, {when} (mm2) - pair | maker gave | after the cut | now | kept | "
                   "done | taken by | makers tried; %d pairs, %d with a mid-face (%d faces from the makers, %d in the "
                   "model now), %.1f made, %.1f at the end, %d put back, %d with none\n%s", len(got.pairs),
                   len(made_of), sum(len(v) for v in made_of.values()), len(got.mids), sum_made * a2, sum_end * a2,
                   len(bad), len(got.no_mid), "\n".join(rows))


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
NOTCH_ROUND = 0.08                           # a loop whose radius varies less than this share is round: a hole
#: A corner where three bends meet is left as a knot of small faces - the corner's own mid-face, the bridges and the
#: notch patch round it - each meshed alone: a fan of slivers at every corner of a tray (78 triangles on 4 corners).
#: So the small faces joined to a notch patch (each and all of them within NOTCH_WALLS walls) are made one patch:
#: filled on their outer loop through points of the faces themselves, kept only when valid, within CORNER_DEV walls
#: of the faces it stands for and of about their area (CORNER_AREA). Else the faces are kept as they were.
CORNER_ONE = True
CORNER_DEV = 0.25
CORNER_AREA = (0.9, 1.2)
#: ... and a band - a narrow four-sided mid-face (at most NOTCH_WALLS walls across, STRIP_LONG_WALLS times as long)
#: with the bridges along its long sides - is made one face the same way, its ends one curve each where they run
#: along a corner patch: a bridge between two mid-faces counted apart (16 and 18 along 64 mm) was a row of triangles
BAND_ONE = True
STRIP_LONG_WALLS = 1.5
JOIN_DEADLINE_S = 60.0                       # (SURF-21b: CPU seconds in one unit of the junctions work)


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
            if _unit(f"an overlap at mid-face {k}"):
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


#: SURF-22, A STEP IS CUT BACK. Two neighbouring mid-faces that run over each other - each one's free edge lying over
#: the other, a fraction of a wall to a wall apart, the two edges meeting at one end (the customer part: 11 of its
#: junctions, overlaps of 0.7 to 3.8 mm over 15 to 150 mm) - were refused as "a step" and left open. The second
#: face is cut at the first one's edge (that edge swept along the first face's normals, STEP_CUT) and the piece of
#: it lying over the first face is left out: the two edges then face each other across the step, closed by the
#: sewing or a bridge. Only where both edges lie over the other face (a face's edge landing on another's middle - a
#: T - is no step).
STEP_CUT = True
STEP_OVER = 0.02                             # (walls: a point past a face's rim by no more than this lies over it)
STEP_SHARE = 0.5                             # (... and this share of an edge's points over the other face)
STEP_DEPTH = 0.1                             # (walls: and one of them lies this far in from its rim - else the two
#                                              faces only cross at a shallow angle, a V, not a lap)


def _depth_in(pts: np.ndarray, face, t_u: float) -> float:
    """How far in from the face's rim, along the face, the deepest of the points lies (own units)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    rim = list(_edges_of(face))
    best = 0.0
    for p in pts:
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
        d_f = BRepExtrema_DistShapeShape(v, face)
        if not (d_f.IsDone() and d_f.NbSolution()):
            continue
        d_r = min(float(BRepExtrema_DistShapeShape(v, e).Value()) for e in rim) if rim else 0.0
        best = max(best, math.sqrt(max(0.0, d_r * d_r - float(d_f.Value()) ** 2)))
    return best


def _over(pts: np.ndarray, face, t_u: float) -> np.ndarray:
    """Each point: whether it lies over `face` - within JOIN_WALLS walls of it, its foot inside its rim."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    out = np.zeros(len(pts), dtype=bool)
    past = _past(pts, face, 0.5 * t_u)
    for i, p in enumerate(pts):
        if past[i] > STEP_OVER * t_u:
            continue
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex(), face)
        out[i] = bool(d.IsDone() and d.NbSolution() and d.Value() <= JOIN_WALLS * t_u)
    return out


def _middles_over(face, other, t_u: float) -> float:
    """The share of the face's own triangles whose middles lie over `other`."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location

    BRepMesh_IncrementalMesh(face, 0.05 * t_u, False, 0.3)
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    if tri is None or tri.NbTriangles() == 0:
        return 0.0
    mids = []
    for k in range(1, tri.NbTriangles() + 1):
        a, b, c = tri.Triangle(k).Get()
        p = [tri.Node(x) for x in (a, b, c)]
        mids.append([sum(q.X() for q in p) / 3, sum(q.Y() for q in p) / 3, sum(q.Z() for q in p) / 3])
    mids = np.array(mids)[:: max(1, len(mids) // 60)]
    return float(np.mean(_over(mids, other, t_u)))


#: (... and the cut face's new edge is then given up for the first face's own edge: the cut face remade as one patch
#: on its other edges and that edge, through its own points - one seam, shared, where the two lie a fraction of a
#: wall apart; the cut face kept as cut when the remade one strays, the two then bridged)
STEP_ONTO = True


def _onto_edge(piece, e, t_u: float):
    """The face `piece` remade with its edges along the edge `e` (within JOIN_WALLS walls of it, all along) given up
    for `e` itself - a short straight edge closing each end where they part - or None when it cannot be."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GeomAbs import GeomAbs_C2
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array1OfPnt
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS

    reach = JOIN_WALLS * t_u
    pe, _ = _edge_samples(e, 64)
    rest, d_along = [], 0.0
    n_along = 0
    for x in _edges_of(piece):
        if BRep_Tool.Degenerated_s(x):
            continue
        q, _ = _edge_samples(x, JOIN_SAMPLES)
        d = float(np.max(np.min(np.linalg.norm(q[:, None, :] - pe[None, :, :], axis=2), axis=1)))
        if d <= reach:
            n_along += 1
            d_along = max(d_along, d)
        else:
            rest.append(x)
    if not n_along or not rest:
        return None
    verts = []
    for x in rest:
        ex = TopExp_Explorer(x, TopAbs_VERTEX)
        while ex.More():
            verts.append(TopoDS.Vertex_s(ex.Current()))
            ex.Next()
    ends = []
    for v in verts:
        if sum(1 for w in verts if w.IsSame(v)) == 1 and not any(w.IsSame(v) for w in ends):
            ends.append(v)
    if len(ends) != 2:
        return None
    pa = [np.array(BRep_Tool.Pnt_s(v).Coord()) for v in ends]
    pb = [np.array(BRep_Tool.Pnt_s(v).Coord()) for v in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e))]
    if (np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[1] - pb[1])
            > np.linalg.norm(pa[0] - pb[1]) + np.linalg.norm(pa[1] - pb[0])):
        pb = pb[::-1]
    # (where the two part, the edge of the cut face running into that end is bent over its last few walls to meet
    # `e`'s end - a short edge closing the gap left the plate no valid face)
    for a_, b_, v in zip(pa, pb, ends, strict=True):
        gap = float(np.linalg.norm(a_ - b_))
        if gap > reach:
            return None
        if gap <= 1e-3 * t_u:
            continue
        i = next(i for i, x in enumerate(rest) if TopExp.FirstVertex_s(x).IsSame(v) or TopExp.LastVertex_s(x).IsSame(v))
        q, _ = _edge_samples(rest[i], 41)
        if np.linalg.norm(q[0] - a_) < np.linalg.norm(q[-1] - a_):
            q = q[::-1]                                   # (from its far end to this one)
        run = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(q, axis=0), axis=1))])
        ramp = np.clip((run - (run[-1] - min(run[-1], 5.0 * t_u))) / max(min(run[-1], 5.0 * t_u), 1e-12), 0.0, 1.0)
        q = q + (3 * ramp ** 2 - 2 * ramp ** 3)[:, None] * (b_ - a_)[None, :]
        arr = TColgp_Array1OfPnt(1, len(q))
        for k_, x in enumerate(q):
            arr.SetValue(k_ + 1, gp_Pnt(*map(float, x)))
        try:
            rest[i] = BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(arr, 3, 8, GeomAbs_C2, 1e-4 * t_u).Curve()).Edge()
        except Exception as exc:  # noqa: BLE001 - not moved
            logger.debug("two skins: a step's end was not bent (%s)", exc)
            return None
    es = [*rest, e]
    # (the face's own points near the moved edge would pull the patch back to where the edge was: kept off it by a
    # few times the move)
    patch, why = _fill_patch(es, [piece], t_u, dev_max=max(CORNER_DEV * t_u, d_along + 0.05 * t_u),
                             clear=0.15 + 4.0 * d_along / t_u)
    if patch is None:
        logger.debug("two skins: a step's cut face was not moved onto the edge (%s)", why)
    return patch


def _cut_steps(mids: list, t_u: float, refused) -> tuple[list, list[int], int]:
    """SURF-22 (STEP_CUT): (the mid-faces with each step's overlap cut off the second face, for each the index of
    the mid-face it came from, how many were cut)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_ListOfShape

    from meshpipeline.cad import midsurface as ms

    reach = JOIN_WALLS * t_u
    faces, src = list(mids), list(range(len(mids)))

    def free_edges(f):
        return [e for e in _edges_of(f) if not BRep_Tool.Degenerated_s(e) and not BRep_Tool.IsClosed_s(e, f)]

    k, n = 0, 0
    tried: set = set()
    done: set = set()                        # (pairs of source mid-faces already cut: their seam is made)
    while k < len(faces):
        a = faces[k]
        cut = False
        for e in free_edges(a):
            pts, _ = _edge_samples(e, JOIN_SAMPLES)
            for j in range(len(faces)):
                if j == k or frozenset((src[k], src[j])) in done:
                    continue
                b = faces[j]
                lo, hi = ms._box(b)
                if np.any(pts.min(axis=0) > hi + reach) or np.any(pts.max(axis=0) < lo - reach):
                    continue
                key = (id(a), id(b), tuple(np.round(pts[0], 6)), tuple(np.round(pts[-1], 6)))
                if key in tried:
                    continue
                tried.add(key)
                if _unit(f"a step between mid-faces {k} and {j}"):
                    continue
                if float(np.mean(_over(pts, b, t_u))) < STEP_SHARE:
                    continue
                # (a step, not a T: an edge of b lies over a too, beside e)
                mutual = False
                for eb in free_edges(b):
                    qb, _ = _edge_samples(eb, JOIN_SAMPLES)
                    near_e = min(float(np.min(np.linalg.norm(pts - q, axis=1))) for q in qb) <= reach
                    if near_e and float(np.mean(_over(qb, a, t_u))) >= STEP_SHARE:
                        mutual = True
                        break
                if not mutual or _depth_in(pts, b, t_u) < STEP_DEPTH * t_u:
                    continue
                try:
                    walls = _rim_walls(a, reach, only=[e])
                    if not walls:
                        raise ValueError("no wall")
                    sp = BRepAlgoAPI_Splitter()
                    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
                    args.Append(b)
                    for w in walls:
                        tools.Append(w)
                    sp.SetArguments(args)
                    sp.SetTools(tools)
                    sp.SetFuzzyValue(1e-4 * t_u)
                    sp.Build()
                    pieces = []
                    ex = TopExp_Explorer(sp.Shape(), TopAbs_FACE)
                    while ex.More():
                        pieces.append(TopoDS.Face_s(ex.Current()))
                        ex.Next()
                except Exception as exc:  # noqa: BLE001 - this step left as it was
                    logger.debug("two skins: a step was not cut (%s)", exc)
                    refused["a step could not be cut"] += 1
                    continue
                if len(pieces) < 2:
                    continue                 # (the edge only touches b: nothing lies over it)
                keep = [pc for pc in pieces if _middles_over(pc, a, t_u) < 0.5]
                n_b = len([x for x in _edges_of(b) if not BRep_Tool.Degenerated_s(x)])
                if not keep or len(keep) == len(pieces) or not all(BRepCheck_Analyzer(pc).IsValid() for pc in keep) \
                        or any(len(_edges_of(pc)) > n_b + 2 for pc in keep):
                    refused["a step's cut left no clear piece to take away"] += 1
                    continue
                if STEP_ONTO and len(keep) == 1:
                    moved = _onto_edge(keep[0], e, t_u)
                    if moved is not None and _fits(moved, [keep[0]], [f for f in faces if not f.IsSame(b)], t_u) \
                            is None:
                        keep = [moved]
                done.add(frozenset((src[k], src[j])))
                faces[j:j + 1] = keep
                src[j:j + 1] = [src[j]] * len(keep)
                if j < k:
                    k += len(keep) - 1
                cut = True
                n += 1
                break
            if cut:
                break
        if not cut:
            k += 1
    return faces, src, n


#: SURF-22, A NEAR-COINCIDENT SEAM IS MADE ONE. Two neighbouring mid-faces of different pairs whose edges run along
#: each other a hair apart - more than the part's sewing tolerance, less than SNAP_WALLS of the wall - are sewn here at
#: SNAP_WALLS, so they leave with one shared edge. On the customer part (its own overlap census): 161 edges lay on
#: another mid-face along their whole length but 0.01 to 0.3 mm off (28 pairs of faces, about 1,100 mm of seam; the
#: longest 128 mm at a constant 0.043 mm) against a sewing tolerance of 0.042 mm: never sewn, each a slit of free edges
#: in the mesh - most of the "steps" the junctions refused. Kept only when every face comes back valid and fewer edges
#: are left free.
SNAP = True
SNAP_WALLS = 0.06
SNAP_ENV = "HEXERA_SHELL_SNAP"               # (lab and support: "0" turns the seams' snap off for a run)


def _snap(faces: list, t_u: float):
    """SNAP: (the faces with each near-coincident seam made one shared edge, in their order, how many seams), or None
    when there is none or it could not be done (the faces then go as they were). A seam: an edge of one face and an
    edge of another, each lying on the other all along (within SNAP_WALLS) and not already joined (more than 1e-4
    walls apart somewhere). Only the faces of such seams are sewn, at SNAP_WALLS, and the sewing is kept only when it
    joins exactly those edges (two free edges fewer a seam): a sewing that also joined edges meeting only in part put
    new corners in the faces and triangles in the mesh."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex, BRepBuilderAPI_Sewing
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    tol, tight = SNAP_WALLS * t_u, 1e-4 * t_u

    def far(pts, e) -> float:
        return max(float(BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex(),
                                                    e).Value()) for p in pts)

    es = []
    for k, f in enumerate(faces):
        for e in _edges_of(f):
            if BRep_Tool.Degenerated_s(e) or BRep_Tool.IsClosed_s(e, f):
                continue
            pts, _ = _edge_samples(e, 9)
            es.append((k, e, pts, pts.min(axis=0), pts.max(axis=0)))
    seams, who = 0, set()
    taken: set = set()
    for x in range(len(es)):
        if x in taken:
            continue
        kx, ex_, px, lx, hx = es[x]
        for y in range(x + 1, len(es)):
            ky, ey, py, ly, hy = es[y]
            if y in taken or ky == kx or np.any(lx > hy + tol) or np.any(ly > hx + tol):
                continue
            d1 = far(px, ey)
            if d1 > tol:
                continue
            d2 = far(py, ex_)
            if d2 > tol or max(d1, d2) <= tight:
                continue
            seams += 1
            who |= {kx, ky}
            taken |= {x, y}
            break
    if not seams:
        return None

    def free_at(fs, tol_) -> int:
        sw = BRepBuilderAPI_Sewing(tol_)
        for f in fs:
            sw.Add(f)
        sw.Perform()
        return sw.NbFreeEdges()

    sub = sorted(who)
    try:
        sew = BRepBuilderAPI_Sewing(tol)
        for k in sub:
            sew.Add(faces[k])
        sew.Perform()
        got = list(faces)
        for k in sub:
            g = sew.Modified(faces[k]) if sew.IsModified(faces[k]) else faces[k]
            if g.IsNull() or g.ShapeType() != TopAbs_FACE:
                return None
            g = TopoDS.Face_s(g)
            if not BRepCheck_Analyzer(g).IsValid():
                return None
            got[k] = g
    except Exception as exc:  # noqa: BLE001 - the faces as they were
        logger.debug("two skins: the seams were not made one (%s)", exc)
        return None
    before, after = free_at([faces[k] for k in sub], tight), free_at([got[k] for k in sub], tight)
    if before - after != 2 * seams:
        logger.info("two skins: %d near-coincident seams not made one: the sewing joined %d free edges, not %d",
                    seams, before - after, 2 * seams)
        return None
    logger.info("two skins: %d near-coincident seams made one", seams)
    return got, seams


#: SURF-22, SIDE BY SIDE. Two mid-faces whose free edges run along each other 0.05 to 1.1 walls apart, each side
#: split into edges at its own places (two skins split at different places give that): no edge faces one whole edge
#: of the other, so the edge-to-edge bridges refused them ("side by side"). Each face's free edges lying along the
#: other's are chained into runs; a run and the one run facing it, about the same length (SIDE_RATIO), are ruled into
#: a strip (one face per edge pair of the loft). Kept only when the strip is valid and meshes, its area is its length
#: times the gap, its middle lies off both faces (not folded over one), and it closes most of both runs (the pair's
#: free length drops by at least SIDE_CLOSES of the two runs). On the air-spring look-alike (la_air_open): 8 refused
#: side by side, between a wall's mid-face and the floor's round a 240 mm corner.
SIDE = False                                  # (off until la_air_open meshes better with it: trias 24 -> 40)
SIDE_ENV = "HEXERA_SHELL_SIDE"               # (lab and support: "0" turns the side-by-side strips off for a run)
SIDE_RATIO = 0.6
SIDE_CLOSES = 0.75
SIDE_OFF = 0.2                                # (the strip's middle: at least this share of its gap off either face)


def _side_strips(mids, edges, free, used, near, d_to, reach, floor, t_u, out, made, kind_of, kinds, refused) -> None:
    """SIDE: ruled strips between facing runs of free edges of two mid-faces; appended to out / made / kind_of, the
    edges taken added to `used`, each refusal counted in `refused`."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepTools import BRepTools
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_HSequenceOfShape

    from meshpipeline.cad import midsurface as ms

    def rest() -> list:
        return [k for k in free if k not in used]

    def to_run(ia, run) -> np.ndarray:
        """Each sample of edge ia: its distance to the nearest edge of `run`."""
        ds = [d_to(ia, ib) for ib in run if near(ia, ib)]
        return np.min(ds, axis=0) if ds else np.full(len(edges[ia][2]), np.inf)

    def runs(ks) -> list[list]:
        """ks chained: edges whose ends meet (within the sewing's reach) in one run."""
        parent = {k: k for k in ks}

        def root(k):
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        def tiny(k) -> bool:
            return float(np.linalg.norm(np.diff(edges[k][2], axis=0), axis=1).sum()) <= floor

        def degree(p) -> int:
            """How many edges of the run (longer than the sewing's reach) end at point p."""
            return sum(1 for k in ks if not tiny(k)
                       and min(np.linalg.norm(edges[k][2][0] - p), np.linalg.norm(edges[k][2][-1] - p)) <= floor)

        # (joined only where exactly two edges meet: a run never forks - three edges at a point, a small face's loop
        # meeting a long edge, start runs of their own)
        for x, a in enumerate(ks):
            for b in ks[x + 1:]:
                pa, pb = edges[a][2], edges[b][2]
                for i in (0, -1):
                    for j in (0, -1):
                        if np.linalg.norm(pa[i] - pb[j]) <= floor and degree(pa[i]) <= 2:
                            parent[root(a)] = root(b)
        grp: dict = {}
        for k in ks:
            grp.setdefault(root(k), []).append(k)
        return list(grp.values())

    def wire_of(es):
        seq = TopTools_HSequenceOfShape()
        for e in es:
            seq.Append(e)
        got = TopTools_HSequenceOfShape()
        ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(seq, floor, False, got)
        return TopoDS.Wire_s(got.Value(1)) if got.Length() == 1 else None

    def ends(ks) -> list:
        """A run's two free ends (the end points no other edge of it meets); [] for a closed run."""
        pts = [edges[k][2][i] for k in ks for i in (0, -1)
               if float(np.linalg.norm(np.diff(edges[k][2], axis=0), axis=1).sum()) > floor]
        lone = [p for x, p in enumerate(pts) if not any(np.linalg.norm(p - q) <= floor
                                                        for y, q in enumerate(pts) if y != x)]
        return lone if len(lone) == 2 else []

    def trimmed(ks, at: list) -> list:
        """A run's edges with each end cut back to the foot of the nearest point of `at` (the far run's ends) on the
        edge it ends with - only that edge, and only when the foot lies inside it by more than the sewing's reach;
        its own edges when `at` is empty."""
        es = {k: (edges[k][1], edges[k][3][0], edges[k][3][-1]) for k in ks}
        if not at:
            return [v[0] for v in es.values()]
        for r in ends(ks):
            p = min(at, key=lambda a_: float(np.linalg.norm(a_ - r)))
            # (the edge the run ends with at r; which of its ends is r)
            k = min(ks, key=lambda k_: min(float(np.linalg.norm(edges[k_][2][0] - r)),
                                           float(np.linalg.norm(edges[k_][2][-1] - r))))
            at0 = float(np.linalg.norm(edges[k][2][0] - r)) <= float(np.linalg.norm(edges[k][2][-1] - r))
            e, t0, t1 = es[k]
            # (the foot by the edge's own dense points: the curve's projection could land on a far stretch of an
            # edge running round the part)
            qd, td = _edge_samples(e, 400)
            x_ = int(np.argmin(np.linalg.norm(qd - p, axis=1)))
            tp, foot_ = float(td[x_]), qd[x_]
            a_, b_ = (tp, t1) if at0 else (t0, tp)
            if b_ - a_ <= 1e-9:
                continue
            try:
                piece = _sub_edge(e, a_, b_)
            except Exception:  # noqa: BLE001 - left whole
                piece = None
            if piece is None:
                continue
            cut_off = float(np.linalg.norm(foot_ - r))
            if cut_off <= floor or float(np.linalg.norm(np.diff(_edge_samples(piece, 5)[0], axis=0),
                                                        axis=1).sum()) <= floor:
                continue
            es[k] = (piece, a_, b_)
        return [v[0] for v in es.values()]

    def ordered(es):
        """A run's edges in order along it: [(edge, its samples along the run, their parameters)], or None when they
        do not chain end to end (edges shorter than the sewing's reach are points of the run)."""
        parts = []
        for e in es:
            q, ts_ = _edge_samples(e, 9)
            n_ = int(min(400, max(33, math.ceil(float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum())
                                                / (0.1 * t_u)))))
            q, ts_ = _edge_samples(e, n_)
            if float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) > floor:
                parts.append((e, q, np.asarray(ts_, dtype=float)))
        if not parts:
            return None
        ends_ = [(k, i) for k in range(len(parts)) for i in (0, -1)]

        def lone(k, i) -> bool:
            p = parts[k][1][i]
            return not any(np.linalg.norm(p - parts[j][1][m]) <= floor for j, m in ends_ if j != k)

        start = next(((k, i) for k, i in ends_ if lone(k, i)), None)
        if start is None:
            return None
        k, i = start
        seq = [(parts[k][0], parts[k][1][::(1 if i == 0 else -1)], parts[k][2][::(1 if i == 0 else -1)])]
        left_ = [j for j in range(len(parts)) if j != k]
        while left_:
            tail = seq[-1][1][-1]
            j = min(left_, key=lambda j_: min(np.linalg.norm(parts[j_][1][0] - tail),
                                              np.linalg.norm(parts[j_][1][-1] - tail)))
            if np.linalg.norm(parts[j][1][0] - tail) <= floor:
                seq.append(parts[j])
            elif np.linalg.norm(parts[j][1][-1] - tail) <= floor:
                seq.append((parts[j][0], parts[j][1][::-1], parts[j][2][::-1]))
            else:
                logger.debug("two skins: a side-by-side run breaks at %s", np.round(tail, 2).tolist())
                return None
            left_.remove(j)
        return seq

    def at_share(seq, f: float):
        """The point a share f of the way along an ordered run: (its edge's place in the run, its parameter)."""
        lens = [float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) for _e, q, _t in seq]
        x = f * sum(lens)
        for k, (_e, q, ts_) in enumerate(seq):
            if x <= lens[k] + 1e-12 or k == len(seq) - 1:
                cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(q, axis=0), axis=1))])
                return k, float(np.interp(min(x, cum[-1]), cum, ts_))
            x -= lens[k]
        return len(seq) - 1, float(seq[-1][2][-1])

    def ruled_pieces(ea_, eb_) -> list:
        """The strip between two runs as ruled faces between their own edges' pieces: both runs cut at each other's
        vertices (by share of length along them) so each piece faces one piece - the faces sew to the runs edge
        to edge. [] when not made."""
        from OCP.BRepFill import BRepFill
        from OCP.TopAbs import TopAbs_FORWARD

        sa, sb = ordered(ea_), ordered(eb_)
        if sa is None or sb is None:
            return []
        if (np.linalg.norm(sa[0][1][0] - sb[0][1][0]) + np.linalg.norm(sa[-1][1][-1] - sb[-1][1][-1])
                > np.linalg.norm(sa[0][1][0] - sb[-1][1][-1]) + np.linalg.norm(sa[-1][1][-1] - sb[0][1][0])):
            sb = [(e, q[::-1], t_[::-1]) for e, q, t_ in reversed(sb)]

        def line(seq):
            """The run as one polyline: its points and the share of the run's length at each."""
            pts_ = np.vstack([q for _e, q, _t in seq])
            cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts_, axis=0), axis=1))])
            return pts_, cum / max(cum[-1], 1e-12), cum[-1]

        def corners(seq) -> list:
            """The shares where the run's edges meet."""
            lens = [float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) for _e, q, _t in seq]
            return list(np.cumsum(lens)[:-1] / sum(lens))

        pa_, sha, ta_ = line(sa)
        pb_, shb, tb_ = line(sb)

        def foot(p, pts_, sh) -> float:
            return float(sh[int(np.argmin(np.linalg.norm(pts_ - p, axis=1)))])

        # (each run's corners with their feet on the other: the pieces face each other by place, not by share of
        # length - a run going round a corner the other cuts across would twist the strip)
        pairs_ = [(0.0, 0.0), (1.0, 1.0)]
        for f in corners(sa):
            pairs_.append((f, foot(pa_[int(np.argmin(np.abs(sha - f)))], pb_, shb)))
        for f in corners(sb):
            pairs_.append((foot(pb_[int(np.argmin(np.abs(shb - f)))], pa_, sha), f))
        pairs_.sort()
        step_a, step_b = floor / max(ta_, 1e-12), floor / max(tb_, 1e-12)
        keep_ = [pairs_[0]]
        for fa_, fb_ in pairs_[1:-1]:
            if fa_ - keep_[-1][0] > step_a and fb_ - keep_[-1][1] > step_b and 1.0 - fa_ > step_a \
                    and 1.0 - fb_ > step_b:
                keep_.append((fa_, fb_))
        keep_.append((1.0, 1.0))
        faces_ = []
        for (a0, b0), (a1, b1) in zip(keep_, keep_[1:], strict=False):
            pcs = []
            for seq, f0, f1 in ((sa, a0, a1), (sb, b0, b1)):
                m = 0.5 * (f0 + f1)
                k, _ = at_share(seq, m)
                k0, p0 = at_share(seq, f0)
                k1, p1 = at_share(seq, f1)
                e = seq[k][0]
                ts_ = seq[k][2]
                p0 = p0 if k0 == k else float(ts_[0])
                p1 = p1 if k1 == k else float(ts_[-1])
                try:
                    sub = _sub_edge(e, min(p0, p1), max(p0, p1)) if abs(p1 - p0) > 1e-12 else None
                except Exception as exc:  # noqa: BLE001 - not made: no strip
                    logger.debug("two skins: a side-by-side piece's edge was not made (%s)", exc)
                    sub = None
                if sub is None:
                    return []
                pcs.append(TopoDS.Edge_s(sub.Oriented(TopAbs_FORWARD)))
            # (ruled start to start along each curve's own parameter: the far piece turned so its start lies by this
            # piece's start - the wider of the two ways round is a long piece ruled corner to corner)
            best_, face_ = math.inf, None
            qa_ = _edge_samples(pcs[0], 2)[0]
            for b_ in (pcs[1], _run_back(pcs[1])):
                qb_ = _edge_samples(b_, 2)[0]
                miss_ = float(np.linalg.norm(qa_[0] - qb_[0]) + np.linalg.norm(qa_[-1] - qb_[-1]))
                if miss_ >= best_:
                    continue
                try:
                    f_ = BRepFill.Face_s(pcs[0], b_)
                except Exception as exc:  # noqa: BLE001 - this way round not made
                    logger.debug("two skins: a side-by-side piece was not made (%s)", exc)
                    continue
                if f_.IsNull() or not BRepCheck_Analyzer(f_).IsValid():
                    continue
                face_, best_ = f_, miss_
            if face_ is None:
                return []
            faces_.append(face_)
        return faces_

    def e_length(es) -> float:
        return float(sum(np.linalg.norm(np.diff(_edge_samples(e, 9)[0], axis=0), axis=1).sum() for e in es))

    def length(ks) -> float:
        return float(sum(np.linalg.norm(np.diff(edges[k][2], axis=0), axis=1).sum() for k in ks))

    def middle_off(strip, fs_a, fs_b) -> float:
        """The share of the strip's inner points lying off both sides' faces (each at least SIDE_OFF of its gap
        away)."""
        n_ok = n = 0
        for f in strip:
            u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
            srf = BRepAdaptor_Surface(f)
            for u in (0.2, 0.35, 0.5, 0.65, 0.8):
                for v in (0.35, 0.5, 0.65):
                    q = srf.Value(u0 + u * (u1 - u0), v0 + v * (v1 - v0))
                    p = np.array([q.X(), q.Y(), q.Z()])
                    da = min(dist_to(p, mids[g]) for g in fs_a)
                    db = min(dist_to(p, mids[g]) for g in fs_b)
                    if da + db <= floor:
                        continue
                    n += 1
                    n_ok += min(da, db) >= SIDE_OFF * 0.5 * (da + db)
        return n_ok / n if n else 0.0

    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    def dist_to(p, shape) -> float:
        return float(BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex(),
                                                shape).Value())

    # the free edges lying along another face's free edges all their length (not already joined), chained into runs
    # across faces (each skin split at its own places: a run crosses from face to face)
    cand = []
    for ia in rest():
        d = to_run(ia, [ib for ib in rest() if edges[ib][0] != edges[ia][0]])
        if np.all(d <= reach) and d.max() > floor:
            cand.append(ia)
    logger.debug("two skins: side by side: %d free edges lie along another face's, in %d runs", len(cand), len(runs(cand)))
    def jobs():
        """(a run, the run of other faces' edges lying along it): each run against each far run in turn, the
        longest first."""
        for ra in sorted(runs(cand), key=length, reverse=True):
            ra = [k for k in ra if k not in used]
            if not ra or _unit(f"side by side at mid-face {edges[ra[0]][0]}"):
                continue
            fs_a = {edges[k][0] for k in ra}
            # (the far side: the free edges of other faces lying along this run all their length, in runs; then
            # the part of this run lying along each)
            far = [ib for ib in cand if edges[ib][0] not in fs_a and np.all(to_run(ib, ra) <= reach)]
            for gb in sorted(runs(far), key=length, reverse=True):
                gb = [k for k in gb if k not in used]
                ga = [ia for ia in ra if ia not in used and np.all(to_run(ia, gb) <= reach)] if gb else []
                if not ga:
                    continue
                gas, gbs = runs(ga), runs(gb)
                if len(gas) != 1 or len(gbs) != 1:
                    refused["side by side: a side is not one run of edges"] += 1
                    logger.debug("two skins: side by side at mid-face %d: runs of %s and %s edges",
                                 edges[ra[0]][0], [len(g) for g in gas], [len(g) for g in gbs])
                    continue
                yield gas[0], gbs[0]

    for ga, gb in jobs():
        if any(k in used for k in (*ga, *gb)):
            continue
        fs_a, fs_b = {edges[k][0] for k in ga}, {edges[k][0] for k in gb}
        fa, fb = min(fs_a), min(fs_b)
        # (each run cut back to where the other ends: a run reaching past the far run's end twisted the strip)
        ea, eb = trimmed(ga, ends(gb)), trimmed(gb, ends(ga))
        la, lb = e_length(ea), e_length(eb)
        if min(la, lb) < SIDE_RATIO * max(la, lb):
            refused["side by side: the two runs differ in length"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: runs %.1f and %.1f long", fa, fb, la, lb)
            if logger.isEnabledFor(logging.DEBUG):
                for nm_, es_, ks_ in (("a", ea, ga), ("b", eb, gb)):
                    for e_ in es_:
                        q_ = _edge_samples(e_, 3)[0]
                        logger.debug("two skins:   run %s edge %s -> %s -> %s", nm_, *(np.round(x_, 1).tolist() for x_ in q_))
                    for k_ in ks_:
                        q_ = edges[k_][2]
                        logger.debug("two skins:   run %s untrimmed (face %d) %s -> %s", nm_, edges[k_][0],
                                     np.round(q_[0], 1).tolist(), np.round(q_[-1], 1).tolist())
            continue
        # (each run one edge, the two ruled into one face - both ways round tried, the wider kept: the wrong way is a
        # bow tie)
        strip = ruled_pieces(ea, eb)
        if not strip or not all(BRepCheck_Analyzer(f).IsValid() for f in strip):
            refused["side by side: the strip could not be made"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: no strip (%d faces) between runs of %d and %d "
                         "edges, %.1f and %.1f mm", fa, fb, len(strip), len(ga), len(gb), la, lb)
            continue
        gaps = np.concatenate([to_run(k, gb) for k in ga])
        ln = 0.5 * (la + lb)
        area = float(sum(abs(ms._area(f)) for f in strip))
        if not (0.5 * ln * float(gaps.mean()) <= area <= 1.5 * ln * float(gaps.max()) + 1e-12):
            refused["side by side: its area was not its length times the gap"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: %.1f long, gaps %.2f-%.2f, area %.1f",
                         fa, fb, ln, float(gaps.min()), float(gaps.max()), area)
            if logger.isEnabledFor(logging.DEBUG):
                for nm_, es_ in (("a", ea), ("b", eb)):
                    for e_ in es_:
                        q_ = _edge_samples(e_, 3)[0]
                        logger.debug("two skins:   run %s edge %s -> %s -> %s", nm_, *(np.round(x_, 1).tolist() for x_ in q_))
                for f_ in strip:
                    logger.debug("two skins:   piece area %.1f edges %s", abs(ms._area(f_)),
                                 [round(e_length([x_]), 1) for x_ in _edges_of(f_)])
            continue
        off = middle_off(strip, fs_a, fs_b)
        if off < 2.0 / 3.0:
            refused["side by side: the strip folds over a face"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: %.0f%% of its middle off the faces",
                         fa, fb, 100 * off)
            continue
        if not all(_meshes(f, t_u) for f in strip):
            refused["side by side: the strip did not mesh"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: the strip did not mesh (%d faces, %.1f and %.1f "
                         "long, area %.1f; the faces not meshed: %s)", fa, fb, len(strip), la, lb, area,
                         [(k_, round(abs(ms._area(f_)), 2), [round(e_length([e_]), 2) for e_ in _edges_of(f_)])
                          for k_, f_ in enumerate(strip) if not _meshes(f_, t_u)])
            continue
        near_fs = [mids[g] for g in sorted(fs_a | fs_b)]
        before = _free_length(near_fs, floor)
        after = _free_length([*near_fs, *strip], floor)
        # (the strip's two ends stay free: up to the widest gap each)
        if before - after < SIDE_CLOSES * (la + lb) - 2.0 * float(gaps.max()):
            refused["side by side: the strip did not sew to both runs"] += 1
            logger.debug("two skins: side by side at mid-faces %d and %d: free %.1f -> %.1f for runs %.1f + %.1f; the runs "
                         "off the strip by up to %s", fa, fb, before, after, la, lb,
                         [round(max(dist_to(q_, strip[0]) for q_ in _edge_samples(e_, 9)[0]), 3) for e_ in (*ea, *eb)])
            continue
        for f in strip:
            out.append(f)
            made.append((fa, ln / len(strip), float(gaps.max())))
            kind_of.append("side by side")
        kinds["side by side"] += 1
        used.update(ga)
        used.update(gb)
        logger.debug("two skins: side by side at mid-faces %d and %d: a strip %.1f long, %.2f-%.2f wide, %d faces",
                     fa, fb, ln, float(gaps.min()), float(gaps.max()), len(strip))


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
    n_ov = n_step = n_snap = 0
    out, made, kind_of = [], [], []
    counts: list = []                             # (SURF-25: faces after each step)

    def count(step: str) -> None:
        counts.append((step, len(mids) + len(out)))

    def pack():
        """(the faces, the record) as handed back for the work done so far."""
        k_ = Counter({k: v for k, v in kinds.items() if v > 0})
        if n_ov > 0:
            k_["overlap cut back"] = n_ov
        if n_step > 0:
            k_["step cut back"] = n_step
        if n_snap > 0:
            k_["seam made one"] = n_snap
        return [*(mids if n_cut else []), *out], {"made": list(made), "kinds": dict(k_), "refused": dict(refused),
                                                  "mids_from": src if n_cut else None, "kind_of": list(kind_of),
                                                  "counts": list(counts)}

    if OVERLAP_CUT:
        mids, src, n_ov = _cut_overlaps(list(mids), t_u, refused)
        n_cut = n_ov
    count("overlaps cut back")
    if STEP_CUT:
        mids, src_s, n_step = _cut_steps(list(mids), t_u, refused)
        if n_step:
            src = [(src[i] if src is not None else i) for i in src_s]
            n_cut += n_step
    count("steps cut back")
    _checkpoint(*pack())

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
        if _unit(f"reading mid-face {edges[ia][0]}'s edges"):
            joined.add(ia)                         # (passed over: this edge is not bridged)
            continue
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
        kind_of.append(kind)
        kinds[kind] += 1
        _checkpoint(*pack())
        return True

    used: set[int] = set()
    side_left: list = []
    # 1. two whole edges facing each other (a slot; a wedge when one end meets)
    for x, ia in enumerate(free):
        if ia in used or _unit(f"a junction at mid-face {edges[ia][0]}"):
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
                # (a step when an edge lies over the other face - else the two edges lie side by side, the crossing
                # running along one face: told apart, so a run says which it met)
                lap = max(float(np.mean(_over(pa, mids[fb], t_u))), float(np.mean(_over(pb, mids[fa], t_u))))
                if lap >= STEP_SHARE:
                    refused["the faces lie over each other (a step)"] += 1
                else:
                    side_left.append((ia, ib))      # (counted after the chains' strips: they may close it)
                if logger.isEnabledFor(logging.DEBUG):
                    k_ = len(pa) // 2
                    m_ = 0.5 * (pa[k_] + pb_al[k_])
                    logger.debug("two skins: %s: mid-faces %d and %d, edges %.1f and %.1f long, %.2f to %.2f apart; "
                                 "the crossing's middle %.2f / %.2f off the faces; over %.2f / %.2f; at %s",
                                 "a step" if lap >= STEP_SHARE else "side by side", fa, fb,
                                 float(np.sum(np.linalg.norm(np.diff(pa, axis=0), axis=1))),
                                 float(np.sum(np.linalg.norm(np.diff(pb, axis=0), axis=1))),
                                 float(np.min(np.linalg.norm(pa - pb_al, axis=1))),
                                 float(np.max(np.linalg.norm(pa - pb_al, axis=1))),
                                 dist_to(m_, mids[fa]), dist_to(m_, mids[fb]),
                                 float(np.mean(_over(pa, mids[fb], t_u))), float(np.mean(_over(pb, mids[fa], t_u))),
                                 np.round(pa[k_], 1).tolist())
                continue
            ends = (np.linalg.norm(pa[0] - pb_al[0]), np.linalg.norm(pa[-1] - pb_al[-1]))
            if bridge(ea, eb, fa, pa, pb, "wedge" if min(ends) <= tip else "slot"):
                used.update((ia, ib))
                break
    count("slots and wedges")
    # 2. one edge against two or more (the far side split at a vertex): the long edge cut at each of the far side's
    # vertices and each piece bridged to its own edge
    for ia in free:
        if ia in used or _unit(f"one edge against two at mid-face {edges[ia][0]}"):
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
                kind_of.pop(n0)
                kinds["one against two"] -= 1
            refused["one edge against two: a piece could not be bridged"] += 1
            continue
        used.add(ia)
        used.update(p[2] for p in pieces)
    count("one against two")
    # 2b. side by side: two mid-faces whose free edges run along each other, each side split into edges at its own
    # places - the runs of edges chained, and a ruled strip laid between the two runs
    if SIDE and os.environ.get(SIDE_ENV, "1").strip().lower() not in ("0", "off") and not _unit("side by side"):
        _side_strips(mids, edges, free, used, near, d_to, reach, floor, t_u, out, made, kind_of, kinds, refused)
    for ia, ib in side_left:
        if ia not in used or ib not in used:
            refused["the edges lie side by side, not facing (the gap runs along a face)"] += 1
    kinds = Counter({k: v for k, v in kinds.items() if v > 0})
    count("side by side")
    _checkpoint(*pack())
    # 3. a corner notch: a small closed loop of free edges where three or more faces meet, turning at its corners,
    # filled by a patch on its loop
    notches, why_n = _notches([*mids, *out], t_u)
    for f in notches:
        out.append(f)
        made.append((-1, 0.0, 0.0))
        kind_of.append("corner notch")
        kinds["corner notch"] += 1
    refused.update(why_n)
    count("corner notches")
    _checkpoint(*pack())
    # 4. each corner's knot of small faces round a notch patch made one patch
    n_mid = len(mids)
    if CORNER_ONE and notches:
        drop, patches, why_c, p_kinds = _knot_patches(
            [*mids, *out], range(len(out) - len(notches) + n_mid, len(out) + n_mid), t_u, n_mid=n_mid,
            slots=[n_mid + j for j, k in enumerate(kind_of) if k in ("slot", "wedge", "side by side")])
        refused.update(why_c)
        if drop:
            keep_m = [i for i in range(n_mid) if i not in drop]
            at = {old: new for new, old in enumerate(keep_m)}
            mids_ = [mids[i] for i in keep_m]
            centres = [_centre(m) for m in mids_]

            def nearest_kept(face) -> int:
                c = _centre(face)
                return int(np.argmin([np.linalg.norm(c - x) for x in centres])) if centres else -1

            out_, made_, kind_ = [], [], []
            for j, (f, m, k) in enumerate(zip(out, made, kind_of, strict=True)):
                if j + n_mid in drop:
                    continue
                fa = m[0]
                out_.append(f)
                made_.append((at[fa] if fa in at else (nearest_kept(f) if fa >= 0 else -1), m[1], m[2]))
                kind_.append(k)
            for p, pk in zip(patches, p_kinds, strict=True):
                out_.append(p)
                made_.append((nearest_kept(p), 0.0, 0.0))
                kind_.append(pk)
            src = [src[i] for i in keep_m] if n_cut else keep_m
            mids, out, made, kind_of = mids_, out_, made_, kind_
            n_cut = n_cut or -1                  # (the mid-faces handed back: some were taken into a corner patch)
            kinds = Counter(kind_of)
    count("corner and band patches")
    # 5. near-coincident seams made one (SNAP)
    if SNAP and optional_env("HEXERA_SHELL_SNAP", "1").strip().lower() not in ("0", "off") \
            and not _unit("seams made one"):
        snapped = _snap([*mids, *out], t_u)
        if snapped is not None:
            faces_, n_seams = snapped
            if n_seams > 0:
                mids, out = faces_[:len(mids)], faces_[len(mids):]
                n_cut = n_cut or -1                  # (the mid-faces handed back: their seams are shared now)
                n_snap = n_seams
    count("seams made one")
    # (the mid-faces as cut lead the faces handed back when any was cut or taken: the caller swaps them in)
    return pack()


#: SURF-21b for the junctions: a unit of their work (one edge read, one junction tried, one loop, one corner) that
#: runs past JOIN_DEADLINE_S CPU seconds is passed over and the step run again without it (deterministic: the same
#: units in the same order), up to JOIN_SKIPS times; past that, the bridges made up to the stall are kept
JOIN_SKIPS = 4


def _bridges_kept(mids: list, t_u: float) -> tuple[list, dict]:
    """SURF-22 in its forked child (SURF-21b): (faces, record) as _bridges, the record's "slow" naming every unit
    passed over."""
    skip: set = set()
    slow: list[str] = []
    while True:
        try:
            made, rec = _bounded(lambda: _bridges(mids, t_u), JOIN_DEADLINE_S, skip=skip)
            break
        except Stalled as exc:
            slow.append(exc.label or "the junctions' step")
            if exc.unit is None or exc.unit in skip or len(skip) >= JOIN_SKIPS:
                if exc.partial is None:
                    raise
                made, rec = exc.partial              # (the bridges made up to the stall: kept)
                break
            skip.add(exc.unit)
    rec = dict(rec or {})
    rec["slow"] = slow
    return made, rec


def _centre(f) -> np.ndarray:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(f, b)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2])


def _corner_patches(faces: list, seeds, t_u: float) -> tuple[set, list, dict]:
    """SURF-22 (CORNER_ONE): (the indices of `faces` taken into corner patches, the patches, why others were not
    made {why: count}). Each seed (a notch patch) and the small faces joined to it, edge to edge, become one patch."""
    taken, patches, why, _kinds = _knot_patches(faces, seeds, t_u)
    return taken, patches, why


def _knot_patches(faces: list, seeds, t_u: float, n_mid: int = 0, slots=()) -> tuple[set, list, dict, list]:
    """SURF-22 (CORNER_ONE, BAND_ONE): (the indices of `faces` taken, the patches, why others were not made, each
    patch's kind). Corners: each seed (a notch patch) and the small faces joined to it. Bands (BAND_ONE): each
    narrow four-sided mid-face (of the first `n_mid`) with the bridges (`slots`) along its long sides. A band's end
    that runs along a corner patch's side is one new curve, shared by both: the band is then a plain four-sided
    strip and the corner a plain three-sided patch (a band's three short ends against the corner's nine sides left
    a bridge's two long sides at 16 and 18 elements: a row of triangles along it)."""
    from collections import Counter

    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.GeomAbs import GeomAbs_C2
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array1OfPnt

    refused: Counter = Counter()
    lim, floor = NOTCH_WALLS * t_u, JOIN_MIN * t_u
    seeds = list(seeds)
    slots = set(slots)
    boxes = []
    for f in faces:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib

        b = Bnd_Box()
        BRepBndLib.Add_s(f, b)
        x0, y0, z0, x1, y1, z1 = b.Get()
        boxes.append((np.array([x0, y0, z0]), np.array([x1, y1, z1])))
    small = [bool(np.linalg.norm(hi - lo) <= lim) for lo, hi in boxes]

    def vx(p):
        return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()

    samples: dict = {}

    def edge_pts(i):
        if i not in samples:
            samples[i] = [_edge_samples(e, 5)[0] for e in _edges_of(faces[i])
                          if not BRep_Tool.Degenerated_s(e)]
        return samples[i]

    def on(pts, shape) -> bool:
        return all(float(BRepExtrema_DistShapeShape(vx(p), shape).Value()) <= floor for p in pts)

    def touch(i, j) -> bool:
        """Faces i and j share an edge: one of i's edges lies on j's boundary all along (within JOIN_MIN walls)."""
        if not (np.all(boxes[j][0] - floor <= boxes[i][1]) and np.all(boxes[i][0] - floor <= boxes[j][1])):
            return False
        for pts in edge_pts(i):
            if all(min(float(BRepExtrema_DistShapeShape(vx(p), e).Value()) for e in _edges_of(faces[j])) <= floor
                   for p in pts):
                return True
        return False

    def same_edge(a, b) -> bool:
        return on(_edge_samples(a, 5)[0], b) and on(_edge_samples(b, 5)[0], a)

    # 1. the corners' groups and their loops
    taken: set = set()
    corners = []                                      # [(group, loop edges)]
    for s in seeds:
        if s in taken or not small[s] or _unit("a corner's small faces"):
            continue
        group, todo = {s}, [s]
        while todo:
            i = todo.pop()
            for j in range(len(faces)):
                if j not in group and j not in taken and small[j] and (touch(i, j) or touch(j, i)):
                    group.add(j)
                    todo.append(j)
        if len(group) < 3:
            continue                                   # (a notch patch with one or two neighbours: nothing to join)
        es = _loop_of([faces[i] for i in sorted(group)], floor)
        if es is None:
            refused["a corner's small faces do not close round one loop"] += 1
            continue
        rim = np.vstack([_edge_samples(e, 40)[0] for e in es])
        if float(np.linalg.norm(rim.max(axis=0) - rim.min(axis=0))) > lim:
            refused["a corner's small faces span more than a notch"] += 1
            continue
        corners.append((group, es))
        taken |= group
    # 2. the bands: a narrow four-sided mid-face and the bridges along its long sides
    bands = []                                        # [(group, long edges, [end chain, end chain])]
    if BAND_ONE:
        for i in range(n_mid):
            if i in taken or _unit("a band of bridges"):
                continue
            es_i = [e for e in _edges_of(faces[i]) if not BRep_Tool.Degenerated_s(e)]
            if len(es_i) != 4:
                continue
            ln = [float(np.linalg.norm(np.diff(_edge_samples(e, 17)[0], axis=0), axis=1).sum()) for e in es_i]
            order = np.argsort(ln)
            if ln[order[1]] > lim or ln[order[2]] < STRIP_LONG_WALLS * ln[order[1]]:
                continue                               # (not narrow, or not long)
            group = {i} | {j for j in slots if j not in taken and touch(j, i)}
            if len(group) < 2:
                continue
            es = _loop_of([faces[k] for k in sorted(group)], floor)
            if es is None:
                refused["a band's faces do not close round one loop"] += 1
                continue
            le = [float(np.linalg.norm(np.diff(_edge_samples(e, 17)[0], axis=0), axis=1).sum()) for e in es]
            longs = [k for k, x in enumerate(le) if x >= 0.5 * max(le)]
            if len(longs) != 2:
                refused["a band's loop has no two long sides"] += 1
                continue
            a_, b_ = longs
            ends = [[es[k] for k in range(a_ + 1, b_)], [es[k % len(es)] for k in range(b_ + 1, a_ + len(es))]]
            if not all(ends):
                refused["a band's loop has no two ends"] += 1
                continue
            bands.append((group, [es[a_], es[b_]], ends))
            taken |= group
    # 3. each band end that runs along a corner's side: one new curve for both
    joint: dict = {}                                  # (band, end) -> (corner, the new edge, the end's edges)

    def merged(chain):
        """One edge through a chain of edges, in order (each turned to follow on)."""
        runs = [_edge_samples(e, 13)[0] for e in chain]
        pts = [runs[0]]
        if len(runs) > 1 and min(np.linalg.norm(runs[0][0] - runs[1][[0, -1]], axis=1)) < \
                min(np.linalg.norm(runs[0][-1] - runs[1][[0, -1]], axis=1)):
            pts[0] = runs[0][::-1]
        for r in runs[1:]:
            if np.linalg.norm(pts[-1][-1] - r[-1]) < np.linalg.norm(pts[-1][-1] - r[0]):
                r = r[::-1]
            pts.append(r[1:])
        p_ = np.vstack(pts)
        arr = TColgp_Array1OfPnt(1, len(p_))
        for k, q in enumerate(p_):
            arr.SetValue(k + 1, gp_Pnt(*map(float, q)))
        return BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(arr, 3, 8, GeomAbs_C2, 1e-3 * t_u).Curve()).Edge()

    def free_end(chain, group) -> bool:
        """No face but the band's own lies along this end: the sheet's own rim there."""
        for e in chain:
            pts = _edge_samples(e, 5)[0]
            lo_, hi_ = pts.min(axis=0) - floor, pts.max(axis=0) + floor
            for k in range(len(faces)):
                if k in group or not (np.all(boxes[k][0] <= hi_) and np.all(lo_ <= boxes[k][1])):
                    continue
                if on(pts, faces[k]):
                    return False
        return True

    for bi, (g_, _l, ends) in enumerate(bands):
        for ei, chain in enumerate(ends):
            if len(chain) < 2:
                continue
            ci = next((ci for ci, (_cg, ces) in enumerate(corners)
                       if all(any(same_edge(e, c) for c in ces) for e in chain)), None)
            if ci is None and not free_end(chain, g_):
                continue                               # (another face along it: the end kept as its edges)
            try:
                joint[(bi, ei)] = (-1 if ci is None else ci, merged(chain), chain)
            except Exception as exc:  # noqa: BLE001 - this end kept as its edges
                logger.debug("two skins: a band's end was not made one curve (%s)", exc)
    # 4. the patches: corners first (their sides the new curves), a band then on its own sides
    patches, kinds_out, done_c, groups_out = [], [], {}, []
    for ci, (group, es) in enumerate(corners):
        loop = list(es)
        for (cj, edge, chain) in joint.values():
            if cj == ci:
                loop = [e for e in loop if not any(same_edge(e, c) for c in chain)] + [edge]
        patch, why = _fill_patch(loop, [faces[k] for k in sorted(group)], t_u)
        if patch is None and len(loop) != len(es):      # (the new curves refused: the corner on its own edges)
            for key in [k for k, v in joint.items() if v[0] == ci]:
                del joint[key]
            patch, why = _fill_patch(list(es), [faces[k] for k in sorted(group)], t_u)
        if patch is None:
            for key in [k for k, v in joint.items() if v[0] == ci]:
                del joint[key]
            refused[f"a corner's {why}"] += 1
            taken -= group
            continue
        done_c[ci] = patch
        patches.append(patch)
        groups_out.append(group)
        kinds_out.append("corner made one patch")
    for bi, (group, longs, ends) in enumerate(bands):
        loop = [longs[0], longs[1]]
        for ei, chain in enumerate(ends):
            j_ = joint.get((bi, ei))
            loop += [j_[1]] if j_ is not None else list(chain)
        patch, why = _fill_patch(loop, [faces[k] for k in sorted(group)], t_u)
        if patch is None:
            if any((bi, ei) in joint for ei in (0, 1)):
                # (the corner already holds the new curve: this band left as made would open there - so that
                # corner is made again on its own edges)
                for ei in (0, 1):
                    j_ = joint.pop((bi, ei), None)
                    if j_ is None or j_[0] not in done_c:
                        continue
                    ci = j_[0]
                    old = done_c.pop(ci)
                    k_ = next(k for k, p in enumerate(patches) if p is old)
                    redo, _w = _fill_patch(list(corners[ci][1]), [faces[k] for k in sorted(corners[ci][0])], t_u)
                    if redo is None:
                        patches.pop(k_)
                        kinds_out.pop(k_)
                        groups_out.pop(k_)
                        taken -= corners[ci][0]
                    else:
                        patches[k_] = redo
                        done_c[ci] = redo
            refused[f"a band's {why}"] += 1
            taken -= group
            continue
        patches.append(patch)
        groups_out.append(group)
        kinds_out.append("band made one face")
    # 5. the hard rule: a patch stands in for its faces only when it meshes and sews into their place
    keep_p, keep_k = [], []
    for patch, group, kind in zip(patches, groups_out, kinds_out, strict=True):
        why = _fits(patch, [faces[k] for k in sorted(group)], faces, t_u)
        if why is not None:
            logger.info("two skins: a %s was not put in (%s): its %d faces kept", kind.split(" made")[0], why,
                        len(group))
            refused[f"a {kind.split(' made')[0]}'s patch was not put in ({why.split(' (')[0]}): its faces kept"] += 1
            taken -= group
            continue
        keep_p.append(patch)
        keep_k.append(kind)
    return taken, keep_p, dict(refused), keep_k


def _free_length(faces: list, floor: float) -> float:
    """The length of the free edges of `faces` sewn at `floor` (own units)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.GCPnts import GCPnts_AbscissaPoint

    sew = BRepBuilderAPI_Sewing(floor)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    total = 0.0
    for k in range(1, sew.NbFreeEdges() + 1):
        try:
            total += float(GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(sew.FreeEdge(k))))
        except Exception as exc:  # noqa: BLE001 - a degenerate edge: no length
            logger.debug("two skins: a free edge had no length (%s)", exc)
    return total


def _meshes(face, t_u: float) -> bool:
    """The face meshes: OCC's own mesher covers it (its triangles' area within 3% of the face's own)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location

    from meshpipeline.cad import midsurface as ms

    try:
        BRepMesh_IncrementalMesh(face, 0.1 * t_u, False, 0.3)
        tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    except Exception:  # noqa: BLE001 - not meshed
        return False
    if tri is None or tri.NbTriangles() == 0:
        return False
    got = 0.0
    for k in range(1, tri.NbTriangles() + 1):
        a, b, c = (np.array(tri.Node(x).Coord()) for x in tri.Triangle(k).Get())
        got += 0.5 * float(np.linalg.norm(np.cross(b - a, c - a)))
    want = abs(ms._area(face))
    return want > 0 and abs(got - want) <= 0.03 * want


#: SURF-22, A REPLACEMENT IS PUT IN OR NOTHING IS TAKEN (hard rule). Faces taken into a replacement (a corner's or a
#: band's one patch, a step's cut face moved onto its neighbour's edge) leave only when the replacement is made, is
#: meshed by OCC's own mesher over its whole area, and sews into their place: the free edges round it, with every
#: face beside it, no longer than round the faces it replaces (JOIN_MIN walls of slack). Else the originals stay.
#: (On the customer part a window showed an empty L-shaped cut-out of about 10 x 15 mm where a knot of small faces
#: had been: free edges and open length both rose.)
FIT_SLACK_WALLS = 0.5


def _fits(patch, olds: list, faces: list, t_u: float) -> str | None:
    """None when `patch` may stand in for the faces `olds` among `faces`; else why not."""
    from meshpipeline.cad import midsurface as ms

    floor = JOIN_MIN * t_u
    if patch is None or patch.IsNull():
        return "not made"
    if not _meshes(patch, t_u):
        return "it did not mesh"
    lo = np.min([ms._box(f)[0] for f in olds], axis=0) - JOIN_WALLS * t_u
    hi = np.max([ms._box(f)[1] for f in olds], axis=0) + JOIN_WALLS * t_u
    near = []
    for f in faces:
        if any(f.IsSame(o) for o in olds):
            continue
        b_lo, b_hi = ms._box(f)
        if np.all(b_lo <= hi) and np.all(lo <= b_hi):
            near.append(f)
    before = _free_length([*olds, *near], floor)
    after = _free_length([patch, *near], floor)
    if after > before + FIT_SLACK_WALLS * t_u:
        return f"it did not sew in their place ({after - before:.2f} more free edge)"
    return None


def _loop_of(grp: list, floor: float) -> list | None:
    """The edges, in order, of the one closed loop round the faces `grp` sewn at `floor`; None when they do not
    close round one loop."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    sew = BRepBuilderAPI_Sewing(floor)
    for f in grp:
        sew.Add(f)
    sew.Perform()
    fb = ShapeAnalysis_FreeBounds(sew.SewedShape(), floor, False, False)
    wires = []
    ex = TopExp_Explorer(fb.GetClosedWires(), TopAbs_WIRE)
    while ex.More():
        wires.append(TopoDS.Wire_s(ex.Current()))
        ex.Next()
    if len(wires) != 1 or not fb.GetOpenWires().IsNull() and TopExp_Explorer(fb.GetOpenWires(), TopAbs_EDGE).More():
        return None
    es = []
    w_ex = BRepTools_WireExplorer(wires[0])
    while w_ex.More():
        es.append(TopoDS.Edge_s(w_ex.Current()))
        w_ex.Next()
    return es or None


def _fill_patch(es: list, grp: list, t_u: float, dev_max: float | None = None, clear: float = 0.15):
    """(one filling patch on the loop `es` through points of the faces `grp` - those more than `clear` walls off the
    loop - None) or (None, why): kept only when valid, within CORNER_DEV walls of the faces (`dev_max` own units, when
    given) and within CORNER_AREA of their area."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCP.GeomAbs import GeomAbs_C0
    from OCP.gp import gp_Pnt
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad import midsurface as ms

    rim = np.vstack([_edge_samples(e, 40)[0] for e in es])
    # (points of the faces themselves, off the rim, hold the patch to them: a plate on the loop alone bulged 1.2
    # walls off a corner)
    inner = []
    for f in grp:
        BRepMesh_IncrementalMesh(f, 0.08 * t_u, False, 0.3)
        tri = BRep_Tool.Triangulation_s(f, TopLoc_Location())
        if tri is not None:
            inner.extend([tri.Node(k).X(), tri.Node(k).Y(), tri.Node(k).Z()] for k in range(1, tri.NbNodes() + 1))
    pts = np.array(inner).reshape(-1, 3)
    if len(pts):
        d_rim = np.min(np.linalg.norm(pts[:, None, :] - rim[None, :, :], axis=2), axis=1)
        pts = pts[d_rim > clear * t_u]
        _, ui = np.unique(np.round(pts / (0.01 * t_u)), axis=0, return_index=True)
        pts = pts[np.sort(ui)]
        pts = pts[:: max(1, len(pts) // 40)]
    try:
        mk = BRepOffsetAPI_MakeFilling(3, 15, 2, False, 1e-5, 1e-4, 1e-2, 0.1, 8, 9)
        for p in pts:
            mk.Add(gp_Pnt(*map(float, p)))
        for e in es:
            mk.Add(e, GeomAbs_C0)
        mk.Build()
        patch = TopoDS.Face_s(mk.Shape()) if mk.IsDone() else None
    except Exception as exc:  # noqa: BLE001 - left as its faces
        logger.debug("two skins: a patch was not made (%s)", exc)
        patch = None
    if patch is None or patch.IsNull() or not BRepCheck_Analyzer(patch).IsValid():
        return None, "one patch could not be made"
    a_new, a_old = abs(ms._area(patch)), sum(abs(ms._area(f)) for f in grp)
    BRepMesh_IncrementalMesh(patch, 0.08 * t_u, False, 0.3)
    tri = BRep_Tool.Triangulation_s(patch, TopLoc_Location())
    dev = 0.0
    if tri is not None:
        for k in range(1, tri.NbNodes() + 1):
            v = BRepBuilderAPI_MakeVertex(tri.Node(k)).Vertex()
            dev = max(dev, min(float(BRepExtrema_DistShapeShape(v, f).Value()) for f in grp))
    lim = CORNER_DEV * t_u if dev_max is None else dev_max
    if not (CORNER_AREA[0] * a_old <= a_new <= CORNER_AREA[1] * a_old) or dev > lim:
        logger.debug("two skins: a patch strayed (area %.2f for %.2f, %.2f off)", a_new, a_old, dev)
        return None, "one patch strayed from its faces"
    return patch, None


def _loop_shape(pts: np.ndarray) -> tuple[float, bool]:
    """(how wide a closed loop is - across its narrower way in its own plane, own units; whether it is round: its
    points within NOTCH_ROUND of one radius from their middle)."""
    c = pts.mean(axis=0)
    q = pts - c
    _u, _s, vt = np.linalg.svd(q, full_matrices=False)
    uv = q @ vt[:2].T                                   # (the loop laid in its own plane)
    width = float(np.ptp(uv[:, 1]))
    r = np.linalg.norm(uv, axis=1)
    round_ = bool(r.mean() > 0 and r.std() <= NOTCH_ROUND * r.mean())
    return width, round_


#: SURF-22c, NO SLIVER OF A NOTCH IS A FACE. A corner notch narrower than the sliver rule (midsurface.SLIVER_WALLS of
#: the wall) or under NOTCH_MIN_WALLS2 wall squared of area gets no patch: no face of zero area or of a few tenths of a
#: mm2 is handed to the mesher (the customer part: 21 notch patches of 0.0 to 26.8 mm2, two of no area, each its own
#: face). The mesh's own closing (SURF-13) shuts a gap that small
NOTCH_MIN_WALLS2 = 0.1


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
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    refused: Counter = Counter()
    sew = BRepBuilderAPI_Sewing(JOIN_MIN * t_u)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    if sewn.ShapeType() == TopAbs_FACE:
        # (one face alone: the free bounds are read off a shell)
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Shell

        sh = TopoDS_Shell()
        BRep_Builder().MakeShell(sh)
        BRep_Builder().Add(sh, sewn)
        sewn = sh
    fb = ShapeAnalysis_FreeBounds(sewn, JOIN_MIN * t_u, False, False)
    out = []
    ex = TopExp_Explorer(fb.GetClosedWires(), TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        ex.Next()
        if _unit("a small loop of free edges"):
            continue
        es = []
        e_ex = TopExp_Explorer(w, TopAbs_EDGE)
        while e_ex.More():
            es.append(TopoDS.Edge_s(e_ex.Current()))
            e_ex.Next()
        pts = np.vstack([_edge_samples(e, 13)[0][:-1] for e in es])   # (each end once: the middle unbiased)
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
        # (a notch: on three faces or more and turning at three corners or more - a corner patch missing; or narrow,
        # at most JOIN_WALLS walls across, and not round - a slot left between pairs. A hole is round, or wider)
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
        width, round_ = _loop_shape(pts)
        from meshpipeline.cad import midsurface as ms_

        if width < ms_.SLIVER_WALLS * t_u:
            refused["a corner notch under the sliver rule: no patch (the mesh closes it)"] += 1
            continue
        corner = len(owners) >= 3 and turns >= 3
        narrow = width <= JOIN_WALLS * t_u and not round_
        if not (corner or narrow):
            if round_:
                refused["a small round loop of free edges (a hole)"] += 1
            elif len(owners) < 3:
                refused["a small loop of free edges on fewer than three faces, wider than a wall (a hole)"] += 1
            else:
                refused["a small loop of free edges with no corners, wider than a wall (a hole)"] += 1
            continue
        # (one patch on the loop; again with the loop's own gaps allowed - its edges are joined at JOIN_MIN walls,
        # past the plate's own 1e-4; else a fan of small patches from the loop's middle, never left open)
        why = ""
        face = None
        for tol3d in (1e-4, JOIN_MIN * t_u):
            try:
                mk = BRepOffsetAPI_MakeFilling(3, 15, 2, False, 1e-5, tol3d, 1e-2, 0.1, 8, 9)
                for e in es:
                    mk.Add(e, GeomAbs_C0)
                mk.Build()
                face = TopoDS.Face_s(mk.Shape()) if mk.IsDone() else None
                why = "" if mk.IsDone() else "the plate did not build"
            except Exception as exc:  # noqa: BLE001 - tried again, then a fan
                why = f"{type(exc).__name__}: {str(exc)[:60]}"
                face = None
            if face is not None and not face.IsNull() and BRepCheck_Analyzer(face).IsValid():
                break
            why = why or "the patch was not a valid face"
            face = None
        if face is not None and abs(ms_._area(face)) < NOTCH_MIN_WALLS2 * t_u * t_u:
            refused["a corner notch under the sliver rule: no patch (the mesh closes it)"] += 1
            continue
        if face is not None:
            out.append(face)
            continue
        fan = _fan(w, t_u)
        if fan:
            logger.info("two skins: a corner notch's one patch failed (%s): filled by a fan of %d", why, len(fan))
            refused[f"a corner notch's one patch failed ({why}): a fan instead"] += 1
            out.extend(fan)
            continue
        refused[f"a corner notch's patch could not be made ({why}), nor a fan"] += 1
    return out, dict(refused)


def _fan(w, t_u: float) -> list:
    """SURF-22: a loop of free edges filled by a fan - one small patch an edge, each from the edge to the loop's
    middle, the spokes shared - [] when any piece fails."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_C0
    from OCP.gp import gp_Pnt
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS

    es, vs = [], []
    w_ex = BRepTools_WireExplorer(w)
    while w_ex.More():
        es.append(TopoDS.Edge_s(w_ex.Current()))
        vs.append(w_ex.CurrentVertex())
        w_ex.Next()
    if len(es) < 2:
        return []
    pts = np.vstack([_edge_samples(e, 13)[0][:-1] for e in es])
    vc = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, pts.mean(axis=0)))).Vertex()
    spokes = {}
    out = []
    try:
        for e in es:
            ends = [TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)]
            if ends[0].IsSame(ends[1]):
                return []                            # (a closed edge alone: no fan)
            for v in ends:
                key = next((k for k in spokes if k.IsSame(v)), None)
                if key is None:
                    if BRep_Tool.Pnt_s(v).Distance(BRep_Tool.Pnt_s(vc)) <= 1e-6 * t_u:
                        return []
                    spokes[v] = BRepBuilderAPI_MakeEdge(vc, v).Edge()
            mk = BRepOffsetAPI_MakeFilling(3, 15, 2, False, 1e-5, 0.5 * JOIN_MIN * t_u, 1e-2, 0.1, 8, 9)
            mk.Add(e, GeomAbs_C0)
            for v in ends:
                mk.Add(spokes[next(k for k in spokes if k.IsSame(v))], GeomAbs_C0)
            mk.Build()
            if not mk.IsDone():
                return []
            f = TopoDS.Face_s(mk.Shape())
            if f.IsNull() or not BRepCheck_Analyzer(f).IsValid():
                return []
            out.append(f)
    except Exception as exc:  # noqa: BLE001 - no fan: told by the caller
        logger.debug("two skins: a fan was not made (%s)", exc)
        return []
    return out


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
