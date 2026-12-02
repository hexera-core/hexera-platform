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
    no_mid: list[int] = field(default_factory=list)          # pairs (their index) that gave no mid-face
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
                "pairs_without_mid": len(self.no_mid), "seconds": round(self.seconds, 1)}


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


def _mid_of(fa, fb, t_u: float) -> list:
    """One pair's mid-faces (the file's units), by the solid route's own makers in its own order: the offset of one
    free-form skin (SHELL-50), the half-offsets where they overlap (SHELL-1), a mid-face fitted through the
    midpoints (SHELL-9)."""
    from meshpipeline.cad import midsurface as ms

    fuzzy = 1e-4 * t_u
    small, big = (fa, fb) if ms._area(fa) <= ms._area(fb) else (fb, fa)
    got: list = []
    if ms.offset_skins(fa, fb):
        try:
            got = ms.offset_mid(small, big, t_u, fuzzy)[0]
        except Exception as exc:  # noqa: BLE001 - the next maker is tried
            logger.debug("two skins: offset mid-face failed (%s)", exc)
            got = []
    if not got:
        try:
            got = ms.mid_faces(fa, fb, t_u, fuzzy)
        except Exception as exc:  # noqa: BLE001
            logger.debug("two skins: half-offset mid-face failed (%s)", exc)
            got = []
    if not got:
        try:
            got = ms.fitted_mid_refined(small, big, t_u, fuzzy, wall_wide=True)[0]
        except Exception as exc:  # noqa: BLE001
            logger.debug("two skins: fitted mid-face failed (%s)", exc)
            got = []
    if not got:
        got = _half_offset_whole(small, big, t_u)
    return list(got or [])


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


def mid_surface(faces: list, got: Skins, *, mm_per_unit: float, deadline_s: float = 600.0) -> Skins:
    """The mid-faces of every pair (in place on `got`). A pair that gives none has its faces told left."""
    mm = float(mm_per_unit)
    started = time.time()
    for i, p in enumerate(got.pairs):
        if time.time() - started > deadline_s:
            got.no_mid.extend(range(i, len(got.pairs)))
            break
        made = _mid_of(faces[p.a], faces[p.b], p.thickness_mm / mm)
        if not made:
            got.no_mid.append(i)
            continue
        got.mids += made
        got.mid_t_mm += [p.thickness_mm] * len(made)
    if got.no_mid:
        with_mid = {k for i, p in enumerate(got.pairs) if i not in set(got.no_mid) for k in (p.a, p.b)}
        lost = sorted({k for i in got.no_mid for k in (got.pairs[i].a, got.pairs[i].b)} - with_mid)
        got.left = sorted(set(got.left) | set(lost))
        from meshpipeline.cad import midsurface as ms

        got.left_area_mm2 += sum(ms._area(faces[k]) for k in lost) * mm * mm
    got.seconds += time.time() - started
    return got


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
