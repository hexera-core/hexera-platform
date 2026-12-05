# Responsibility: WRAP-7 - THE INSIDE WRAP of an internal flow: the fluid's closed wall built by wrapping the part's
# inside from seeds just inside the openings the user confirmed, with one oversized flat lid on each opening, when the
# fluid cannot be built from the CAD solid or staged from its surface.
# Owns: each opening's plane (free rays from the confirmed centre, checked against the rim it sits on), the lids, the
# seeds, the wrap size (alpha = the narrowest passage / 4, offset = alpha / 10), the wrap's checks (pieces, leak,
# openings reached), the patches (each lid's faces that opening's, the rest wall), the side branches it closed off,
# and the record every plain sentence (WRAP-8) is made from.
# Boundaries: millimetres inside, the part's own triangles in; the GPL program hexera-alphawrap (--seeds mode) runs as a
# separate process; the projection, the sized remesh and the wall gate are the outside wrap's own (WRAP-3..5). It
# writes no staging record (cad/alpha_wrap/inside_stage.py does) and decides no engine.
# Collaborates with: deploy/docker/alphawrap.cpp, cad/alpha_wrap/project.py, remesh.py, gate.py, measure.py,
# cad/inside_space.py (the leak test and the flood grid), cad/thin_features.py (the passage width on the skin).
"""WRAP-7: THE INSIDE WRAP, IN ONE PARAGRAPH.

The fluid of a flow through a part is the space its openings lead into. When the CAD kernel cannot close that space
(overlapping bodies, open shells, a rim no lid can span), CGAL's alpha wrap can still find it: started from points
just inside each confirmed opening instead of from outside, the wrap grows through the part's inside and stops on its
walls - its result is the closed boundary of that space, `offset` inside the walls. Each opening is closed by a flat
disc in the opening's plane, 1.5 times the opening's half-size (and wider than the rim it sits on), so no rim shape -
jagged, stepped or not quite flat - can leave a way out. The wrap is fed the part's own triangles, never a staged wall.
Its size: alpha = the narrowest passage / 4 (a ball of that size passes every passage twice over), offset = alpha / 10.
Then: one piece per space the seeds reached; a skin outside the part's own box is a LEAK (said: which lid it got past,
or the unmarked hole it got out by, its place and size); an inlet whose space holds no outlet is a wall or a closed
valve in the way (said: where the spaces come nearest, and how thick the wall is there); more spaces than one is
said too. The skin is pulled back onto the part (WRAP-3), each lid's faces become that opening's patch, the rest
wall; remeshed (WRAP-4) and gated (WRAP-5) with the patches kept. A side branch narrower than the wrap can enter is
closed off - found by a flood of the part's inside and said with its place, never silent.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RULE = "WRAP-7"
#: each lid's radius against the opening's half-size (circle: d/2; rectangle: half its diagonal), and against the rim
LID_HALF = 1.5
LID_RIM = 1.2
#: an opening whose lid lies over several pieces of the skin takes the piece with most of the lid's faces within this
#: share of its outline round its centre (lid_faces: one opening, one space)
LID_CORE_SHARE = 0.5
#: the wrap size against the narrowest passage, the offset against the wrap size
ALPHA_PER_PASSAGE = 0.25
OFFSET_SHARE = 0.1
#: the first wrap, before any passage is measured, is sized from the smallest opening: alpha = its size / 8, and never
#: coarser than the part's diagonal / FIRST_ALPHA_DIAG (a 200 mm butterfly valve read alpha 24 mm from its bore alone,
#: and the disc and stem inside came out rounded by 6 mm over 5% of the wall)
FIRST_ALPHA_PER_OPENING = 0.125
FIRST_ALPHA_DIAG = 150.0
#: the wall handed on sits within this share of the smallest opening's size from the part's inside faces over 95% of it
FAR_P95_SHARE = 0.03
#: ...and never under this share of the wrap size, which no wrap follows a corner closer than (00243436: 0.095 mm at
#: alpha 0.75 on a 3 mm smallest opening)
FAR_P95_ALPHAS = 0.25
#: lids whose planes are within about 45 degrees of each other can lie over each other
LID_NEIGHBOUR_COS = 0.7
#: a measured narrowest passage asks a second wrap only when it wants alpha this much under the first one's
REWRAP_SHARE = 0.8
#: and that wrap is at most this many times finer (its cost grows with the square: 145189's 8x finer took 12 minutes)
FINER_MAX = 4.0
#: the narrowest passage is this area-weighted percentile of the skin's passage widths
NARROW_PCT = 2.0
#: the skin's triangles are estimated as the part's area over this x alpha^2; over SKIN_FACES_MAX the wrap is refused
SKIN_AREA_PER_FACE = 0.433
SKIN_FACES_MAX = 6_000_000
#: the wrap program's memory cap (GB); INT-tmp48: no share of a clock - it runs while it progresses
WRAP_GB = 24.0
#: a skin farther than this many offsets past the part's own box got out: a leak
LEAK_OFFSETS = 0.5
#: free rays shot from each confirmed centre to find its plane
PLANE_RAYS = 600
#: the rim check: the wall's section just inside the lid plane must surround the centre over this share of the turn
RIM_COVER = 0.7
RIM_BAND = (0.25, 1.6)
#: a skin face is a lid's when it lies on the lid's plane (within max(3 offsets, 3% of the half-size)) inside the
#: disc and faces along its normal within this angle
LID_FACE_DEG = 20.0
#: a lid border point within this many alphas of the wall's section at the lid plane is put on it (the patch's edge)
RIM_SNAP_ALPHAS = 0.5
#: the projection back onto the part reaches this many offsets (the outside wrap's own: farther pulled the lid's
#: corner points onto the wall and the patches came out half their size in the smoke)
REACH_OFFSETS = 3.0
#: THE LID'S CORNER BAND: the wrap rounds the corner between a lid and the wall by about alpha; the faces of that
#: round (off the part by more than BAND_OFF_OFFSETS offsets, within BAND_ALPHAS x alpha of the lid's plane, joined to
#: the lid's flat faces) are the opening's too, so the patch spans the whole mouth
BAND_ALPHAS = 1.5
BAND_OFF_OFFSETS = 2.0
#: the side-branch check: a part face the inside flood reaches but farther than this many alphas from the skin
LOST_ALPHAS = 3.0
LOST_GRID_CELLS = 24_000_000
LOST_AREA_SHARE = 0.002
#: a part face is one of the fluid's inside faces when its centre lies within this many offsets of the raw skin
WET_OFFSETS = 3.0

BIN_ARGS = ("--seeds",)
#: a hole marked not an opening is closed only when at least this many of its PLANE_RAYS get out of the part (a mouth
#: on its outside has about half of them)
CLOSED_MIN_RAYS_OUT = PLANE_RAYS // 4


class InsideRefused(RuntimeError):
    """The inside wrap cannot make the fluid's wall; `code` says which kind, `words` say why and what to do, `users`
    says whether it is the user's (or the CAD's) to settle rather than ours."""

    def __init__(self, code: str, words: str, record: dict | None = None, *, users: bool = True) -> None:
        super().__init__(words)
        self.code, self.words, self.record, self.users = code, words, record or {}, users


@dataclass
class Opening:
    """A confirmed opening in millimetres: where it is, how big, which way is out of the fluid."""
    name: str
    role: str
    centre: np.ndarray
    half: float                          # half-size: d/2, or half the rectangle's diagonal
    size: float                          # the opening's size across (the narrowest of its sides)
    area: float
    normal: np.ndarray = field(default_factory=lambda: np.zeros(3))
    lid_radius: float = 0.0
    plane: dict = field(default_factory=dict)
    seed: np.ndarray | None = None
    #: THE MOUTH'S OUTLINE: per RIM_BINS angle round the centre (in the lid's plane), how far out the wall's section
    #: just inside the mouth lies (its innermost point there); None when it does not ring the centre
    rim: np.ndarray | None = None
    #: INT-tmp47: a ring opening's inner radius (the centre body's, as declared); 0 for a plain opening
    inner: float = 0.0


def closed_of(holes: list) -> list[Opening]:
    """The holes the user marked NOT an opening (engines/workspace_facts.read_closed_holes), as openings of role
    "closed": each gets a lid like an opening's, but its faces are wall - the hole is sealed where it opens."""
    rows = [{**h, "type": "inlet"} for h in holes or [] if isinstance(h, dict)]
    out = openings_of(rows)
    for o in out:
        o.role = "closed"
    return out


def openings_of(intake_patches: list) -> list[Opening]:
    """The confirmed inlets and outlets with a place (near_mm) and a size, in millimetres. An opening with no place or
    no size cannot be lidded: not in the list (the caller says so)."""
    out = []
    for p in intake_patches or []:
        if not isinstance(p, dict) or str(p.get("type") or "").strip() not in ("inlet", "outlet"):
            continue
        near = p.get("near_mm")
        if not isinstance(near, (list, tuple)) or len(near) != 3:
            continue
        d, w, h, a = (p.get(k) for k in ("diameter_mm", "width_mm", "height_mm", "area_mm2"))
        if w and h:
            half, size, area = 0.5 * math.hypot(float(w), float(h)), min(float(w), float(h)), float(w) * float(h)
        elif d:
            half, size, area = 0.5 * float(d), float(d), math.pi * 0.25 * float(d) ** 2
        elif a:
            dd = math.sqrt(4.0 * float(a) / math.pi)
            half, size, area = 0.5 * dd, dd, float(a)
        else:
            continue
        inner = 0.0
        di = p.get("inner_diameter_mm")
        if d and not (w and h) and di and 0.0 < float(di) < float(d):
            # INT-tmp47: a ring round a centre body - its plane, outline and lid from the declared OUTER size; the flow
            # crosses the ring only
            inner = 0.5 * float(di)
            area = math.pi * (half * half - inner * inner)
        out.append(Opening(name=str(p["name"]), role=str(p["type"]).strip(), centre=np.asarray(near, float),
                           half=half, size=size, area=area, inner=inner))
    return out


# ------------------------------------------------------------------------------------------- geometry helpers ----
def _locator(T: np.ndarray):
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    V = np.ascontiguousarray(T.reshape(-1, 3), np.float64)
    F = np.arange(len(V), dtype=np.int64).reshape(-1, 3)
    pts = vtk.vtkPoints()
    pts.SetData(numpy_to_vtk(V, deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(F), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(F), 1), 3), F]).ravel(), deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    return loc, pd


def free_lengths(loc, origin: np.ndarray, dirs: np.ndarray, reach: float) -> np.ndarray:
    """How far each ray from `origin` runs before it meets the part (inf: it gets out of reach)."""
    import vtk
    tt = vtk.reference(0.0)
    hit = [0.0, 0.0, 0.0]
    pc = [0.0, 0.0, 0.0]
    sub = vtk.reference(0)
    cid = vtk.reference(0)
    out = np.full(len(dirs), np.inf)
    o = np.asarray(origin, float)
    for i, d in enumerate(dirs):
        if loc.IntersectWithLine(o, o + reach * d, 1e-9, tt, hit, pc, sub, cid):
            out[i] = float(np.linalg.norm(np.asarray(hit) - o))
    return out


def sphere_dirs(n: int) -> np.ndarray:
    """n directions spread evenly over the sphere (a Fibonacci lattice: the same every run)."""
    k = np.arange(n) + 0.5
    phi = np.arccos(1.0 - 2.0 * k / n)
    th = np.pi * (1.0 + 5 ** 0.5) * k
    return np.column_stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)])


def plane_section(T: np.ndarray, c: np.ndarray, n: np.ndarray) -> np.ndarray:
    """The segments (k, 2, 3) where the plane through c with normal n cuts the triangles T."""
    s = (T - c) @ n
    sg = np.sign(s)
    cut = ~((sg > 0).all(axis=1) | (sg < 0).all(axis=1)) & ~(sg == 0).all(axis=1)
    if not cut.any():
        return np.zeros((0, 2, 3))
    Tc, sc = T[cut], s[cut]
    segs = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        sa, sb = sc[:, a], sc[:, b]
        cross = (sa * sb < 0)
        t = np.where(cross, sa / np.where(cross, sa - sb, 1.0), 0.0)
        segs.append(np.where(cross[:, None], Tc[:, a] + t[:, None] * (Tc[:, b] - Tc[:, a]), np.nan))
    P = np.stack(segs, axis=1)                         # (k, 3 edges, 3)
    ok = ~np.isnan(P[:, :, 0])
    two = ok.sum(axis=1) >= 2
    out = []
    for row, m in zip(P[two], ok[two], strict=True):
        q = row[m]
        out.append(q[:2])
    return np.asarray(out) if out else np.zeros((0, 2, 3))


#: INT-tmp47: a ring opening's outline is read beyond this share of its declared inner radius - the bore round the
#: centre body, not the body's own edge (a fan's hub read as the mouth, its 380 mm2 disc lidded and seeded)
RING_RIM_INNER = 1.05


def rim_band(o: Opening) -> tuple[float, float]:
    """The radii (mm) the mouth's rim is read between: RIM_BAND of the half-size, and outside a ring's centre body."""
    lo = RIM_BAND[0] * o.half
    if o.inner > 0.0:
        lo = max(lo, RING_RIM_INNER * o.inner)
    return lo, RIM_BAND[1] * o.half


def rim_reading(T: np.ndarray, o: Opening, n: np.ndarray, depth: float) -> dict:
    """The wall's section just inside the lid plane (`depth` in along -n): how much of the turn round the centre it
    covers within the rim band, and how far out the rim lies (its 90th percentile)."""
    c = o.centre - depth * n
    seg = plane_section(T, c, n)
    if not len(seg):
        return {"cover": 0.0, "rim_mm": None, "segments": 0}
    P = seg.reshape(-1, 3) - c
    P = P - np.outer(P @ n, n)
    r = np.linalg.norm(P, axis=1)
    lo, hi = rim_band(o)
    band = (r >= lo) & (r <= hi)
    if not band.any():
        return {"cover": 0.0, "rim_mm": None, "segments": int(len(seg)), "nearest_mm": round(float(r.min()), 4)}
    u = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    ang = np.arctan2(P[band] @ v, P[band] @ u)
    bins = np.unique(np.floor((ang + np.pi) / (2 * np.pi) * 36).astype(int) % 36)
    return {"cover": round(len(bins) / 36.0, 3), "rim_mm": round(float(np.percentile(r[band], 90)), 4),
            "segments": int(len(seg)), "nearest_mm": round(float(r.min()), 4)}


#: a lid reaches at most this share of the way to the nearest other opening's centre (never under its own mouth)
LID_NEIGHBOUR_SHARE = 0.45
#: the mouth's outline is read in this many angles round its centre
RIM_BINS = 72
#: and is kept when it rings the centre over this share of the angles (the gaps between are filled from either side)
RIM_PROFILE_COVER = 0.6


def plane_basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    u = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    return u, np.cross(n, u)


def rim_profile(T: np.ndarray, o: Opening, n: np.ndarray, depth: float) -> np.ndarray | None:
    """THE MOUTH'S OUTLINE (o.rim): the wall's section just inside the mouth (`depth` in along -n), its innermost
    point in each of RIM_BINS angles within the rim band - the bore's own edge, not a counterbore, gasket step or
    flange face beyond it. Angles with no point take their neighbours'. None when under RIM_PROFILE_COVER rings it."""
    c = o.centre - depth * n
    seg = plane_section(T, c, n)
    if not len(seg):
        return None
    P = seg.reshape(-1, 3) - c
    P = P - np.outer(P @ n, n)
    r = np.linalg.norm(P, axis=1)
    lo, hi = rim_band(o)
    band = (r >= lo) & (r <= hi)
    if not band.any():
        return None
    u, v = plane_basis(n)
    k = (np.floor((np.arctan2(P[band] @ v, P[band] @ u) + np.pi) / (2 * np.pi) * RIM_BINS).astype(int)) % RIM_BINS
    prof = np.full(RIM_BINS, np.inf)
    np.minimum.at(prof, k, r[band])
    have = np.isfinite(prof)
    if have.mean() < RIM_PROFILE_COVER:
        return None
    idx = np.arange(RIM_BINS)
    hv = idx[have]
    prof[~have] = np.interp(idx[~have], np.concatenate([hv - RIM_BINS, hv, hv + RIM_BINS]),
                            np.tile(prof[have], 3))
    return prof


def rim_at(o: Opening, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(radius in the lid's plane, the mouth's outline at that angle) for points X; the outline is +inf with none."""
    rel = X - o.centre
    ax = rel @ o.normal
    flat = rel - np.outer(ax, o.normal)
    rad = np.linalg.norm(flat, axis=1)
    if o.rim is None:
        return rad, np.full(len(X), np.inf)
    u, v = plane_basis(o.normal)
    k = (np.floor((np.arctan2(flat @ v, flat @ u) + np.pi) / (2 * np.pi) * RIM_BINS).astype(int)) % RIM_BINS
    return rad, o.rim[k]


def mouth_areas(part_T: np.ndarray, intake_patches: list) -> dict[str, float]:
    """INS-54 FOR THE PORT GATE: each confirmed opening's MOUTH as the part has it at the place the user marked - its
    plane (find_plane) and its outline (rim_profile), the area that outline encloses (mm2). A recess or a counterbore
    confirmed at a size round a narrower bore reads the bore's own mouth. {} for an opening whose outline is not read."""
    T = np.asarray(part_T, np.float64).reshape(-1, 3, 3)
    if not len(T):
        return {}
    diag = float(np.linalg.norm(np.ptp(T.reshape(-1, 3), axis=0)))
    loc, _pd = _locator(T)
    out: dict[str, float] = {}
    for o in openings_of(intake_patches):
        find_plane(loc, T, o, diag)
        got = []
        # read at the mouth and deeper in (a quarter and half its half-size): the narrowest is the passage itself, a
        # shallow recess or gasket step at the face is not
        for depth in (0.05, 0.25, 0.5):
            r = rim_profile(T, o, o.normal, depth * o.half)
            if r is not None:
                # INT-tmp47: a ring's mouth is its outline less the centre body inside it
                got.append(float(0.5 * (np.asarray(r, float) ** 2).sum() * (2.0 * np.pi / len(r)))
                           - math.pi * o.inner * o.inner)
        if got:
            out[o.name] = min(got)
    return out


def find_plane(loc, T: np.ndarray, o: Opening, diag: float) -> None:
    """THE OPENING'S PLANE (sets o.normal, o.lid_radius, o.plane): free rays from the confirmed centre. The rays
    that get out of the part's reach point out of the opening (their mean is the first guess); the long rays on the
    other side run down the passage (their mean, turned, is the second); the plane of the part's points near the
    centre is the third. Each is held to the rim it sits on - the wall's section just inside that plane must ring the
    centre (RIM_COVER of the turn within RIM_BAND of the half-size): a centre on a stepped or counter-bored mouth can
    see rays get out sideways, and the rim says which plane is the mouth's. The best-ringed plane is kept; its normal
    points out of the part (the side the rays got out by)."""
    dirs = sphere_dirs(PLANE_RAYS)
    reach = 2.0 * diag
    L = free_lengths(loc, o.centre, dirs, reach)
    esc = ~np.isfinite(L)
    cands: list[tuple[str, np.ndarray]] = []
    if esc.any():
        m = dirs[esc].mean(axis=0)
        if np.linalg.norm(m) > 1e-6:
            n1 = m / np.linalg.norm(m)
            cands.append(("rays out", n1))
            inner = (dirs @ n1 < -0.3) & (L > 2.0 * o.half)
            if inner.any():
                w = np.where(np.isfinite(L[inner]), L[inner], reach)
                m2 = -(dirs[inner] * w[:, None]).sum(axis=0)
                if np.linalg.norm(m2) > 1e-6:
                    cands.append(("passage", m2 / np.linalg.norm(m2)))
    P = T.reshape(-1, 3)
    near = P[np.linalg.norm(P - o.centre, axis=1) <= 1.5 * o.half]
    if len(near) >= 3:
        _u, _s, vt = np.linalg.svd(near - near.mean(axis=0), full_matrices=False)
        cands.append(("rim points", vt[2] / np.linalg.norm(vt[2])))
    if not cands:
        o.normal = np.array([0.0, 0.0, 1.0])
        o.plane = {"from": "none", "rim_ok": False, "escaping_rays": 0}
        o.lid_radius = LID_HALF * o.half
        return
    out_dir = dirs[esc].mean(axis=0) if esc.any() else None
    depth = 0.05 * o.half
    best = None
    for name, n in cands:
        if out_dir is not None and float(n @ out_dir) < 0:
            n = -n
        elif out_dir is None:
            # no ray got out: the normal points away from the part's mass near the centre
            if len(near) and float(((near - o.centre) @ n).mean()) > 0:
                n = -n
        rd = rim_reading(T, o, n, depth)
        score = rd["cover"]
        if best is None or score > best[2]["cover"] + 1e-9:
            best = (name, n, rd)
    assert best is not None
    name, n, rd = best
    # THE PLANE REFINED ON THE FACE ROUND THE MOUTH: the part's points lying about in the chosen plane, round the rim
    # (a flange or end face), fitted as a plane - the rays' mean leans by a degree or so (00212239: a 0.7 degree lid
    # left a sliver pocket under it at a corner step, read as a separate space)
    rel = P - o.centre
    ax = rel @ n
    rad = np.linalg.norm(rel - np.outer(ax, n), axis=1)
    rim_r = float(rd.get("rim_mm") or o.half)
    ring = P[(np.abs(ax) <= 0.03 * o.half) & (rad >= 0.6 * min(rim_r, o.half)) & (rad <= 1.6 * max(rim_r, o.half))]
    if len(ring) >= 6:
        q = ring - ring.mean(axis=0)
        _u2, sv, vt2 = np.linalg.svd(q, full_matrices=False)
        n2 = vt2[2] / np.linalg.norm(vt2[2])
        if sv[2] <= 0.02 * sv[0] and abs(float(n2 @ n)) >= math.cos(math.radians(5.0)):
            n = n2 if float(n2 @ n) > 0 else -n2
            name += " (refined on the face round it)"
    o.normal = n
    o.lid_radius = max(LID_HALF * o.half, LID_RIM * float(rd.get("rim_mm") or 0.0))
    o.rim = rim_profile(T, o, n, depth)
    o.plane = {"from": name, "rim_cover": rd["cover"], "rim_mm": rd.get("rim_mm"),
               "rim_ok": bool(rd["cover"] >= RIM_COVER), "escaping_rays": int(esc.sum()),
               "candidates": len(cands),
               "outline_mm": None if o.rim is None else [round(float(o.rim.min()), 3), round(float(o.rim.max()), 3)]}


def disc(c: np.ndarray, n: np.ndarray, R: float, rings: int = 12, seg: int = 96) -> np.ndarray:
    """A flat disc of concentric rings (no long thin fan triangles), as triangles (k, 3, 3)."""
    n = n / np.linalg.norm(n)
    u = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    pts = [np.asarray(c, float)]
    idx = [[0]]
    for r in range(1, rings + 1):
        m = max(6, int(round(seg * r / rings)))
        ang = np.linspace(0.0, 2.0 * np.pi, m, endpoint=False)
        idx.append(list(range(len(pts), len(pts) + m)))
        pts += [c + (R * r / rings) * (np.cos(a) * u + np.sin(a) * v) for a in ang]
    P = np.asarray(pts)
    tris = []
    for r in range(1, rings + 1):
        a, b = idx[r - 1], idx[r]
        if len(a) == 1:
            tris += [[a[0], b[i], b[(i + 1) % len(b)]] for i in range(len(b))]
            continue
        ta = np.linspace(0, 1, len(a), endpoint=False)
        tb = np.linspace(0, 1, len(b), endpoint=False)
        i = j = 0
        while i < len(a) or j < len(b):
            ai, bj = a[i % len(a)], b[j % len(b)]
            na = ta[i + 1] if i + 1 < len(a) else 1.0
            nb = tb[j + 1] if j + 1 < len(b) else 1.0
            if (na <= nb and i < len(a)) or j >= len(b):
                tris.append([ai, a[(i + 1) % len(a)], bj])
                i += 1
            else:
                tris.append([ai, b[(j + 1) % len(b)], bj])
                j += 1
    return P[np.asarray(tris)]


#: INT-tmp47: a seed lies in the part's material when its winding number about the part's own triangles is over this
SEED_METAL_WINDING = 0.5
#: ...and then a free point is searched round the opening: this many angles on each ring
SEED_RING_ANGLES = 12
#: the rings searched, as shares of the half-size (a ring opening's mid-ring first)
SEED_RING_SHARES = (0.5, 0.75, 0.9)


def material_test(part_T: np.ndarray):
    """INT-tmp47: points (k, 3, mm) -> True where they lie inside the part's material (the winding number of the part's
    own triangles over SEED_METAL_WINDING; a surface wound either way)."""
    from meshpipeline.cad.crossings import _winding
    T = np.asarray(part_T, np.float64).reshape(-1, 3, 3)

    def inside(P: np.ndarray) -> np.ndarray:
        Q = np.asarray(P, np.float64).reshape(-1, 3)
        if not len(T) or not len(Q):
            return np.zeros(len(Q), bool)
        w = _winding(Q, T, chunk=max(2_000, 1_000_000 // len(Q)))
        return np.abs(w) > SEED_METAL_WINDING
    return inside


def place_seed(sd, o: Opening, offset: float, in_material=None) -> np.ndarray:
    """A point just inside the opening: its centre moved a quarter of its half-size (at least 5 offsets) in along -n,
    deeper (up to its half-size) while it stands nearer the part or the lid than 2 offsets.

    INT-tmp47: never in the part's material (`in_material`, material_test): a point there is passed over, and a free
    point is searched round the opening (rings of SEED_RING_SHARES of its half-size, SEED_RING_ANGLES angles, at each
    depth). A ring opening (o.inner) is searched round its mid-ring first - its centre is the centre body's axis."""
    depths = (max(0.25 * o.half, 5.0 * offset), 0.5 * o.half, 0.75 * o.half, o.half)

    def first_free(P: np.ndarray) -> np.ndarray | None:
        d, _ = sd.query(P)
        ok = np.asarray(d, float).reshape(-1) > 2.0 * offset
        if in_material is not None and ok.any():
            ok[ok] = ~np.asarray(in_material(P[ok]), bool)
        return P[int(np.argmax(ok))] if ok.any() else None

    rings: list[float] = []
    if o.inner > 0.0:
        rings.append(0.5 * (o.inner + o.half))
    if o.inner > 0.0 or in_material is not None:
        rings += [s * o.half for s in SEED_RING_SHARES if s * o.half > RING_RIM_INNER * o.inner]
    u, v = plane_basis(o.normal)
    ang = np.linspace(0.0, 2.0 * np.pi, SEED_RING_ANGLES, endpoint=False)
    ring_dirs = np.cos(ang)[:, None] * u + np.sin(ang)[:, None] * v
    on_axis = o.inner <= 0.0
    for depth in depths:
        c = o.centre - depth * o.normal
        if on_axis:
            got = first_free(c[None])
            if got is not None:
                return got
    for depth in depths:
        c = o.centre - depth * o.normal
        for r in rings:
            got = first_free(c + r * ring_dirs)
            if got is not None:
                return got
    return o.centre - depths[0] * o.normal


# ------------------------------------------------------------------------------------------- the wrap program ----
def run_inside_program(soup_stl: Path, seeds_xyz: Path, out_stl: Path, alpha: float, offset: float, *,
                       gb: float = WRAP_GB, exe: str | None = None) -> dict:
    """One seeded wrap by hexera-alphawrap --seeds: {"ok", "seconds", "faces", "why", "memory"}. Its address space is
    capped at `gb` GB: a wrap that needs more ends with "memory" true. INT-tmp48: it runs to its end while it gives
    progress tokens (its output, its skin file growing) and is stopped only on a stall or a crawl ("stalled" true,
    the watch's sentence in "words") - never at a time."""
    import resource
    import subprocess

    from meshpipeline.cad.alpha_wrap.wrap import binary
    from meshpipeline.engines.watched_step import run_captured, stop_words
    exe = exe or binary()
    if not exe:
        return {"ok": False, "why": "the wrap program (hexera-alphawrap) is not installed on this machine"}
    cap = int(gb * 1024 ** 3)

    def limit() -> None:                               # pragma: no cover - runs in the child
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    t0 = time.monotonic()
    from meshpipeline.cad.alpha_wrap import watched as WA
    if WA.on():
        return _run_inside_watched(exe, soup_stl, seeds_xyz, out_stl, alpha, offset, limit, t0)
    then = "so the wrap at this size was given up"
    try:
        r = run_captured([exe, "--seeds", str(seeds_xyz), str(soup_stl), str(out_stl), repr(float(alpha)),
                          repr(float(offset))], "wrap", log_path=Path(out_stl).with_suffix(".log"),
                         outputs=[out_stl], preexec_fn=limit, plain="wrapping of the part")
    except subprocess.TimeoutExpired as exc:
        facts = getattr(getattr(exc, "record", None), "facts", lambda **_k: None)(then=then)
        return {"ok": False, "stalled": True, "seconds": round(time.monotonic() - t0, 1),
                "why": stop_words(exc, then=then), **({"watch": facts} if facts else {})}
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
        err = r.stderr.strip()
        out["memory"] = "bad_alloc" in err or r.returncode in (-6, -9, 134, 137)
        out["why"] = (err.splitlines() or [f"exit {r.returncode}"])[-1][:300]
    return out


def _run_inside_watched(exe: str, soup_stl: Path, seeds_xyz: Path, out_stl: Path, alpha: float, offset: float,
                        limit, t0: float) -> dict:
    """WATCH-1 (the owner, 5 Dec): the seeded wrap under the progress watch - no clock stops it; a wrap the watch finds
    stalled or crawling fails alone ("timed_out" as before, so its caller keeps the coarser wrap or tells it), with
    the watch's plain sentence ("watch")."""
    import functools
    import subprocess

    from meshpipeline.cad.alpha_wrap import watched as WA
    log = Path(out_stl).with_suffix(".log")
    log.unlink(missing_ok=True)
    Path(out_stl).unlink(missing_ok=True)
    kind, counters, total_counter = WA.wrap_kind(exe)
    got = WA.run_child([exe, "--seeds", str(seeds_xyz), str(soup_stl), str(out_stl), repr(float(alpha)),
                        repr(float(offset))], kind, log_path=log, outputs=[out_stl], counters=counters,
                       total_counter=total_counter, plain=f"wrap at {float(alpha):.3g} mm",
                       popen=functools.partial(subprocess.Popen, preexec_fn=limit))
    seconds = round(time.monotonic() - t0, 1)
    if got.stopped:
        facts = got.record.facts(then="so the next planned wrap was used") or {}
        # ("stalled" too: wrap_inside keeps the coarser wrap, or refuses in the watch's words, on it - INT-tmp48)
        return {"ok": False, "timed_out": True, "stuck": True, "stalled": True, "watch": facts, "seconds": seconds,
                "why": str(facts.get("words") or "")}
    text = log.read_text(errors="replace") if log.is_file() else ""
    rc = got.returncode
    out: dict = {"ok": rc == 0 and Path(out_stl).is_file(), "rc": rc, "seconds": seconds}
    for line in reversed(text.strip().splitlines()):
        if line.startswith("{"):
            try:
                out.update({k: v for k, v in json.loads(line).items() if k != "seconds"})
            except ValueError:
                pass
            break
    if not out["ok"]:
        err = [ln for ln in text.strip().splitlines() if not ln.startswith(("{", "[aw]"))]
        out["memory"] = "bad_alloc" in text or rc in (-6, -9, 134, 137)
        out["why"] = (err or [f"exit {rc}"])[-1][:300]
    return out


# ------------------------------------------------------------------------------------------- after the wrap ----
def lid_faces(V: np.ndarray, F: np.ndarray, ops: list[Opening], offset: float, *, one_piece: bool = True) -> np.ndarray:
    """Per skin face: 0 the wall, k the k-th opening's patch (1-based) - a face on that lid's plane (within
    max(3 offsets, 3% of its half-size)), inside its disc, facing along its normal within LID_FACE_DEG.

    ONE OPENING, ONE SPACE (`one_piece`): an opening's patch lies on one piece of the skin - the piece holding most of
    the lid's faces round its centre (within LID_CORE_SHARE of its outline; all of its faces when none lie there). Side
    by side mouths in one plane, parted by thin walls (00272115's six inlet slots 0.7 mm apart), each fell inside the
    first one's disc: that opening's name went onto every duct, the spaces read as holding each other's openings and
    the mesher's passages repeated one name ("outlet_6 and outlet_6 came out with no faces"). A face of another piece
    is left to that piece's own opening."""
    lab = np.zeros(len(F), np.int64)
    if not len(F):
        return lab
    C = V[F].mean(axis=1)
    N = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    area = 0.5 * np.linalg.norm(N, axis=1)
    N /= np.maximum(np.linalg.norm(N, axis=1), 1e-300)[:, None]
    cosl = math.cos(math.radians(LID_FACE_DEG))
    pl = None
    for k, o in enumerate(ops, 1):
        rel = C - o.centre
        ax = rel @ o.normal
        rad, rim = rim_at(o, C)
        tol = max(3.0 * offset, 0.03 * o.half)
        # inside the disc AND inside the mouth's own outline: lid faces over a recess, a gasket step or a flange face
        # beyond the bore's edge close that space as wall (the lab's valve had a saw-toothed star of a patch there)
        on = (np.abs(ax) <= tol) & (rad <= np.minimum(o.lid_radius, rim + offset)) & (N @ o.normal >= cosl)
        if one_piece and on.any():
            if pl is None:
                from meshpipeline.cad.alpha_wrap.mesh_ops import pieces
                pl = pieces(F, len(V))
            if len(np.unique(pl[on])) > 1:
                core = on & (rad <= LID_CORE_SHARE * np.minimum(np.minimum(rim, o.lid_radius), o.half))
                pick = core if core.any() else on
                share = np.bincount(pl[pick], weights=area[pick], minlength=int(pl.max()) + 1)
                on &= pl == int(np.argmax(share))
        lab[on & (lab == 0)] = k
    return lab


def grow_lid_bands(V: np.ndarray, F: np.ndarray, lab: np.ndarray, ops: list[Opening], part_sd, alpha: float,
                   offset: float) -> tuple[np.ndarray, dict]:
    """Each opening's patch grown from its flat lid faces into the round between the lid and the wall (BAND_ALPHAS,
    BAND_OFF_OFFSETS): faces joined to the patch by an edge, near the lid's plane, inside its disc, not lying on the
    part, and not facing back into the part. The patch then spans the mouth up to the wall."""
    lab = np.asarray(lab, np.int64).copy()
    if not len(F):
        return lab, {}
    C = V[F].mean(axis=1)
    N = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    N /= np.maximum(np.linalg.norm(N, axis=1), 1e-300)[:, None]
    d, _ = part_sd.query(C)
    off_part = d > BAND_OFF_OFFSETS * offset
    E = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(len(F)), 3)
    o_ = np.lexsort((E[:, 1], E[:, 0]))
    Es, fs = E[o_], fid[o_]
    same = np.all(Es[1:] == Es[:-1], axis=1)
    a, b = fs[:-1][same], fs[1:][same]
    nb: list[list[int]] = [[] for _ in range(len(F))]
    for x, y in zip(a.tolist(), b.tolist(), strict=True):
        nb[x].append(y)
        nb[y].append(x)
    rec = {}
    for k, o in enumerate(ops, 1):
        rel = C - o.centre
        ax = rel @ o.normal
        rad, rim = rim_at(o, C)
        ok = ((np.abs(ax) <= BAND_ALPHAS * alpha) & (rad <= np.minimum(o.lid_radius, rim + offset)) & off_part
              & (N @ o.normal > -0.2) & (lab == 0))
        front = [int(f) for f in np.flatnonzero(lab == k)]
        grown = 0
        while front:
            nxt = []
            for f in front:
                for g in nb[f]:
                    if ok[g] and lab[g] == 0:
                        lab[g] = k
                        grown += 1
                        nxt.append(g)
            front = nxt
        rec[o.name] = grown
    return lab, rec


def flatten_lids(V: np.ndarray, F: np.ndarray, lab: np.ndarray, ops: list[Opening]) -> tuple[np.ndarray, dict]:
    """Each opening's patch laid flat in its lid's plane: the corner band (grow_lid_bands) rises up the wall by about
    alpha, and left curved it made the patch about a fifth larger than the mouth (smoke: 96 mm2 on a 78.5 mm2 bore).
    Every point of the patch moves along the lid's normal onto the plane, so the patch spans the mouth up to the
    wall and the wall meets it at the rim. A move that makes a flat triangle or a crossing is undone."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V0 = V.copy()
    rec: dict = {}
    for k, o in enumerate(ops, 1):
        vs = np.unique(F[lab == k].ravel())
        if not len(vs):
            continue
        ax = (V[vs] - o.centre) @ o.normal
        V[vs] = V[vs] - np.outer(ax, o.normal)
        rec[o.name] = {"points": int(len(vs)), "move_max_mm": round(float(np.abs(ax).max()), 5)}
    moved = np.any(V != V0, axis=1)
    undone = 0
    for _ in range(8):
        T = V[F]
        ar2 = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
        el = np.linalg.norm(T - np.roll(T, 1, axis=1), axis=2).max(axis=1)
        bad = np.union1d(np.flatnonzero(ar2 < 1e-3 * el * el), wall_crossings(V, F))
        if not len(bad):
            break
        vv = np.unique(F[bad].ravel())
        vv = vv[moved[vv]]
        if not len(vv):
            ring = np.unique(F[np.isin(F, F[bad].ravel()).any(axis=1)].ravel())
            vv = ring[moved[ring]]
            if not len(vv):
                break
        V[vv] = V0[vv]
        moved[vv] = False
        undone += int(len(vv))
    rec["undone"] = undone
    return V, rec


def round_rims(V: np.ndarray, F: np.ndarray, lab: np.ndarray, ops: list[Opening], alpha: float) -> tuple[np.ndarray, dict]:
    """Each patch's edge onto the mouth's own outline: a point on the edge between the patch and the wall, lying in
    the lid's plane within 1.5 alpha of the outline, moves along its radius onto it - so the opening's outline is the
    bore's circle (or slot), never a saw-tooth of the wrap's triangles. A move that makes a flat triangle or a
    crossing is undone."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V0 = V.copy()
    rec: dict = {}
    for k, o in enumerate(ops, 1):
        if o.rim is None:
            continue
        on_lid = np.zeros(len(V), bool)
        on_wall = np.zeros(len(V), bool)
        on_lid[F[lab == k].ravel()] = True
        on_wall[F[lab != k].ravel()] = True
        b = np.flatnonzero(on_lid & on_wall)
        if not len(b):
            continue
        rad, rim = rim_at(o, V[b])
        ok = np.isfinite(rim) & (np.abs(rad - rim) <= 1.5 * alpha) & (rad > 1e-9)
        rel = V[b] - o.centre
        flat = rel - np.outer(rel @ o.normal, o.normal)
        unit = flat / np.maximum(rad, 1e-30)[:, None]
        V[b[ok]] = o.centre + unit[ok] * rim[ok][:, None]
        rec[o.name] = {"edge_points": int(len(b)), "rounded": int(ok.sum()),
                       "move_max_mm": round(float(np.abs(rad - rim)[ok].max()), 4) if ok.any() else 0.0}
    moved = np.any(V != V0, axis=1)
    undone = 0
    for _ in range(8):
        T = V[F]
        ar2 = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
        el = np.linalg.norm(T - np.roll(T, 1, axis=1), axis=2).max(axis=1)
        bad = np.union1d(np.flatnonzero(ar2 < 1e-3 * el * el), wall_crossings(V, F))
        if not len(bad):
            break
        vv = np.unique(F[bad].ravel())
        vv = vv[moved[vv]]
        if not len(vv):
            break
        V[vv] = V0[vv]
        moved[vv] = False
        undone += int(len(vv))
    rec["undone"] = undone
    return V, rec


def snap_rims(V: np.ndarray, F: np.ndarray, lab: np.ndarray, part_T: np.ndarray, ops: list[Opening],
              alpha: float, offset: float) -> tuple[np.ndarray, dict]:
    """Each patch's edge onto the opening's own rim: the wall's section 2 offsets inside the lid plane, put back onto
    the plane; border points of a patch within RIM_SNAP_ALPHAS x alpha of it go onto it (the wrap rounds the corner
    between lid and wall by about alpha: without this the patch came out 8-11% small in the lab). A move that makes a
    flat triangle or a crossing is undone."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V0 = V.copy()
    rec: dict = {}
    for k, o in enumerate(ops, 1):
        seg = plane_section(part_T, o.centre - 2.0 * offset * o.normal, o.normal)
        if not len(seg):
            continue
        seg = seg + 2.0 * offset * o.normal
        mid = seg.mean(axis=1) - o.centre
        rr = np.linalg.norm(mid - np.outer(mid @ o.normal, o.normal), axis=1)
        seg = seg[rr <= o.lid_radius]
        if not len(seg):
            continue
        on_lid = np.zeros(len(V), bool)
        on_wall = np.zeros(len(V), bool)
        on_lid[F[lab == k].ravel()] = True
        on_wall[F[lab != k].ravel()] = True
        border = np.flatnonzero(on_lid & on_wall)
        if not len(border):
            continue
        A, B = seg[:, 0], seg[:, 1]
        P = V[border]
        best = np.full(len(P), np.inf)
        bq = P.copy()
        for s in range(0, len(A), 400):
            a, b = A[s:s + 400], B[s:s + 400]
            ab = b - a
            t = np.clip(np.einsum("pij,ij->pi", P[:, None, :] - a[None], ab) / np.maximum((ab * ab).sum(1), 1e-30), 0, 1)
            q = a[None] + t[..., None] * ab[None]
            dd = np.linalg.norm(q - P[:, None, :], axis=2)
            j = dd.argmin(axis=1)
            dj = dd[np.arange(len(P)), j]
            up = dj < best
            best[up] = dj[up]
            bq[up] = q[np.arange(len(P)), j][up]
        ok = best <= RIM_SNAP_ALPHAS * alpha
        V[border[ok]] = bq[ok]
        rec[o.name] = {"border_points": int(len(border)), "snapped": int(ok.sum()),
                       "snap_p50_max_mm": [round(float(np.median(best)), 5), round(float(best.max()), 5)]}
    moved = np.any(V != V0, axis=1)
    undone = 0
    for _ in range(8):
        T = V[F]
        ar2 = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
        el = np.linalg.norm(T - np.roll(T, 1, axis=1), axis=2).max(axis=1)
        bad = np.flatnonzero(ar2 < 1e-3 * el * el)
        bad = np.union1d(bad, wall_crossings(V, F))
        if not len(bad):
            break
        vv = np.unique(F[bad].ravel())
        vv = vv[moved[vv]]
        if not len(vv):
            ring = np.unique(F[np.isin(F, F[bad].ravel()).any(axis=1)].ravel())
            vv = ring[moved[ring]]
            if not len(vv):
                break
        V[vv] = V0[vv]
        moved[vv] = False
        undone += int(len(vv))
    rec["undone"] = undone
    return V, rec


def piece_openings(F: np.ndarray, nv: int, lab: np.ndarray, ops: list[Opening]) -> tuple[np.ndarray, list[set]]:
    """(piece label per face, the openings each piece holds) of the skin."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import pieces
    pl = pieces(F, nv)
    groups: list[set[str]] = [set() for _ in range(int(pl.max()) + 1 if len(pl) else 0)]
    for p, k in zip(pl.tolist(), lab.tolist(), strict=True):
        if k > 0:
            groups[p].add(ops[k - 1].name)
    return pl, groups


def nearest_between(V: np.ndarray, F: np.ndarray, pl: np.ndarray, a: int, b: int) -> tuple[np.ndarray, float]:
    """Where pieces a and b of the skin come nearest: (the middle point, the gap between them, mm)."""
    from scipy.spatial import cKDTree
    va = np.unique(F[pl == a].ravel())
    vb = np.unique(F[pl == b].ravel())
    d, j = cKDTree(V[vb]).query(V[va])
    i = int(np.argmin(d))
    return 0.5 * (V[va[i]] + V[vb[j[i]]]), float(d[i])


def inside_sides(part_T: np.ndarray, V: np.ndarray, F: np.ndarray, offset: float, diag: float) -> np.ndarray:
    """Per part triangle, which side the fluid the skin bounds is on: +1 the side its normal points to, -1 the
    other, 0 not one of the fluid's inside faces (its centre farther than WET_OFFSETS offsets from the skin)."""
    from meshpipeline.cad.inside_space import _closest_on_triangles
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    c = part_T.mean(axis=1)
    d, j = SurfaceDistance(V[F], max(diag / 300.0, 1e-9)).query(c)
    q = _closest_on_triangles(c, V[F][j])
    n = np.cross(part_T[:, 1] - part_T[:, 0], part_T[:, 2] - part_T[:, 0])
    side = np.where(np.einsum("ij,ij->i", q - c, n) >= 0.0, 1, -1).astype(np.int8)
    return np.where(d <= WET_OFFSETS * offset, side, 0).astype(np.int8)


def part_passage_width(part_T: np.ndarray, sides: np.ndarray) -> float | None:
    """The narrowest passage (mm) measured on the PART's own inside faces (the ones the skin lies along, each read
    on its fluid side): the area-weighted NARROW_PCT percentile of the gap across the fluid. Read on the part, not on
    the skin: the skin rounds the corners between its lids and walls, and those rounds read as passages a millimetre
    wide on a 10 mm bore (lab and smoke). None when nothing is measured."""
    from meshpipeline.cad.alpha_wrap.measure import _wq
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas
    from meshpipeline.cad.thin_features import measure_from_triangles
    if not (sides != 0).any():
        return None
    fld = measure_from_triangles(part_T, wet_sides=sides)
    gp = np.asarray(fld.fluid_gap_m if fld.fluid_gap_m is not None else [], float)
    if not len(gp):
        return None
    A = areas(*_vf(part_T))
    ok = np.isfinite(gp) & (gp > 0.0) & (sides != 0)
    if not ok.any():
        return None
    return float(_wq(gp[ok], A[ok], NARROW_PCT / 100.0))


#: INT-tmp44: a finer wrap is never under this share of the clearance bound (the wrap seals gaps up to twice its size,
#: so at half the bound it seals every clearance): a 40 mm fan's 0.1 mm rotor gaps asked a wrap 4 times finer than its
#: first (0.096 against 0.383 mm) - 18 minutes of wrap, projection, remesh and gate, and no mesh
CLEARANCE_SEAL_SHARE = 0.5


def inside_clearances(part_T: np.ndarray, sides: np.ndarray, diag: float) -> dict | None:
    """INT-tmp44: the clearances of the part's inside faces as the plan reads them - CFDREQ-57's passage field (chords
    on the part's own faces wound out of the fluid, at the staged field's spacing) split by engines/passage
    .clearance_split - as widths in mm: {"main_mm", "under_mm", "narrowest_mm", "wall_share", "fluid_share"}; None when
    there is none or it cannot be read. (The face probe of part_passage_width sees no wider than its neighbours: on the
    fans it read the hub-to-frame annulus as under a millimetre.)"""
    try:
        from meshpipeline.cad.alpha_wrap.mesh_ops import weld
        from meshpipeline.engines import passage as PA
        from meshpipeline.engines.radius_field import local_radius
        wet = np.asarray(sides) != 0
        if not wet.any():
            return None
        T = np.asarray(part_T, float)[wet].copy()
        flip = np.asarray(sides)[wet] > 0           # the fluid on the normal side: turned to face out of the fluid
        T[flip] = T[flip][:, ::-1]
        V, F = weld(T, tol=1e-9 * max(float(diag), 1.0))
        if len(F) < 4:
            return None
        pts, fs = PA.at_field_spacing(V, F, float(diag))
        r = np.asarray(local_radius(pts, fs, None, diag * 1e-5, diag / 2.0, oriented=True, read_sharp_edges=True),
                       float)
        a = PA.point_areas(pts, fs)
        split = PA.clearance_split(r, a)
        if split is None:
            return None
        keep = ~np.asarray(split["mask"], bool) & np.isfinite(r)
        narrowest = 2.0 * float(PA.weighted_percentile(r[keep], a[keep], NARROW_PCT))
    except Exception:  # noqa: BLE001 - the wrap sized as before
        return None
    return {"rule": split["rule"], "passage_mm": round(narrowest, 4), "main_mm": round(2.0 * float(split["main"]), 4),
            "under_mm": round(2.0 * float(split["under"]), 4), "narrowest_mm": round(2.0 * float(split["narrowest"]), 5),
            "wall_share": round(float(split["wall_share"]), 4), "fluid_share": round(float(split["fluid_share"]), 4)}


def closed_off(part_T: np.ndarray, lids_T: np.ndarray, seeds: np.ndarray, V: np.ndarray, F: np.ndarray,
               alpha: float) -> dict:
    """THE SIDE BRANCHES THE WRAP CLOSED OFF: the part's inside flooded on a grid from the seeds (the part and the
    lids are its walls, as the leak test floods it); a part face the flood reaches but which lies farther than
    LOST_ALPHAS x alpha from the skin is fluid the wrap left out. Grouped into places, the largest first; the grid's
    cube says how narrow a branch it can still see."""
    from scipy import ndimage
    from scipy.spatial import cKDTree

    from meshpipeline.cad.alpha_wrap.measure import sample_points
    from meshpipeline.cad.inside_space import Grid, _label, raster
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    allT = np.concatenate([part_T, lids_T])
    P = part_T.reshape(-1, 3)
    lo, hi = P.min(axis=0), P.max(axis=0)
    grid = Grid.around(lo, hi, cells=LOST_GRID_CELLS, h_max=0.5 * alpha)
    W = np.zeros(grid.n, bool)
    W[raster(allT, grid)] = True
    W = W.reshape(grid.shape)
    lab, _n = _label(~W)
    reached = np.zeros_like(W)
    for s in seeds:
        ijk = grid.index(s)
        if not W[ijk] and lab[ijk] > 0:
            reached |= lab == lab[ijk]
    rec: dict = {"cube_mm": round(grid.h, 5), "sees_branches_wider_than_mm": round(2.0 * grid.h, 4)}
    if not reached.any():
        rec["read"] = False
        return rec
    border = (reached[0].any() or reached[-1].any() or reached[:, 0].any() or reached[:, -1].any()
              or reached[:, :, 0].any() or reached[:, :, -1].any())
    if border:
        # the flood got out of the part (by a gap narrower than the wrap, which the wrap bridges): the outside is no
        # branch the wrap closed off, so nothing is read (00212239 read its whole outside as 71% "closed off")
        rec["read"] = False
        rec["flood_got_out"] = True
        return rec
    rec["read"] = True
    # a part face is flood-wetted when a reached cube touches it: sample the faces, look one cube out on both sides
    S = sample_points(part_T, 60_000, seed=5)
    tree = cKDTree(part_T.mean(axis=1))
    _d, own = tree.query(S)
    nT = np.cross(part_T[:, 1] - part_T[:, 0], part_T[:, 2] - part_T[:, 0])
    nT /= np.maximum(np.linalg.norm(nT, axis=1), 1e-300)[:, None]
    wet = np.zeros(len(S), bool)
    for sgn in (1.0, -1.0):
        q = S + sgn * 0.9 * grid.h * nT[own]
        ijk = np.clip(np.floor((q - grid.origin) / grid.h).astype(int), 0, np.asarray(grid.shape) - 1)
        wet |= reached[ijk[:, 0], ijk[:, 1], ijk[:, 2]]
    dS, _ = SurfaceDistance(V[F], max(alpha, float(np.linalg.norm(hi - lo)) / 300.0)).query(S[wet])
    far = dS > LOST_ALPHAS * alpha
    rec["wetted_samples"] = int(wet.sum())
    rec["lost_share"] = round(float(far.sum()) / max(int(wet.sum()), 1), 5)
    spots: list[dict] = []
    if far.any():
        Q = S[wet][far]
        g = max(4.0 * alpha, float(np.linalg.norm(hi - lo)) / 100.0)
        ijk = np.floor((Q - Q.min(axis=0)) / g).astype(np.int64)
        vol = np.zeros(tuple(ijk.max(axis=0) + 1), bool)
        vol[tuple(ijk.T)] = True
        lb, nl = ndimage.label(vol, structure=np.ones((3, 3, 3)))
        pl = lb[tuple(ijk.T)]
        for k in range(1, nl + 1):
            s = pl == k
            spots.append({"centre_mm": [round(float(x), 2) for x in Q[s].mean(axis=0)],
                          "size_mm": round(float(np.linalg.norm(np.ptp(Q[s], axis=0))), 2),
                          "share": round(float(s.sum()) / max(int(wet.sum()), 1), 5)})
        spots.sort(key=lambda s: -s["share"])
    rec["spots"] = spots[:8]
    rec["said"] = bool(spots and rec["lost_share"] >= LOST_AREA_SHARE)
    return rec


# ------------------------------------------------------------------------------------------- the whole wrap ----
@dataclass
class InsideWall:
    """The fluid's wall (mm, one closed piece, outward = out of the fluid) and its patches."""
    V: np.ndarray
    F: np.ndarray
    labels: np.ndarray                   # 0 wall, k the k-th opening
    openings: list[Opening]
    interior: np.ndarray
    record: dict
    #: the part's own inside faces (mm), wound out of the fluid: where CFDREQ-57 reads the passages
    inside_T: np.ndarray = field(default_factory=lambda: np.zeros((0, 3, 3)))


def _worst_wall_spot(part_sd, V: np.ndarray, F: np.ndarray) -> list[float] | None:
    """INT-tmp18: where the wall lies farthest from the part (mm, the face centre farthest off it); None when unread."""
    try:
        if not len(F):
            return None
        cen = np.asarray(V, float)[np.asarray(F)].mean(axis=1)
        d, _t = part_sd.query(cen)
        return _r(cen[int(np.argmax(d))], 1)
    except Exception:  # noqa: BLE001 - the concern is told without its place
        return None


def _sizes_from(narrowest: float) -> tuple[float, float]:
    alpha = ALPHA_PER_PASSAGE * float(narrowest)
    return alpha, OFFSET_SHARE * alpha


def wrap_inside(part_T: np.ndarray, ops: list[Opening], workdir: Path, *,
                narrowest_mm: float | None = None, hmax_mm: float | None = None, seal_mm: float | None = None,
                log=print, program=run_inside_program, closed: list[Opening] | None = None) -> InsideWall:
    """WRAP-7 end to end on the part's own triangles (mm): planes, lids, seeds, the wrap (twice when the measured
    narrowest passage asks a finer one), its checks, the projection, the patches, the remesh and the gate, the
    closed-off branches and the distances. Raises InsideRefused with the code and plain words."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import measure as M
    from meshpipeline.cad.alpha_wrap import project as PJ
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import words as WD
    from meshpipeline.cad.alpha_wrap.mesh_ops import areas, float32_round, read_wall, volumes, write_stl
    from meshpipeline.cad.surface_wrap import SurfaceDistance

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()           # INT-tmp48: for the record's seconds only - no step here is stopped by a clock
    part_T = np.asarray(part_T, np.float64).reshape(-1, 3, 3)
    P = part_T.reshape(-1, 3)
    lo, hi = P.min(axis=0), P.max(axis=0)
    diag = float(np.linalg.norm(hi - lo))
    rec: dict = {"rule": RULE, "part_triangles": int(len(part_T)), "diag_mm": round(diag, 4), "steps_s": {}}

    def step(name: str, since: float) -> float:
        now = time.monotonic()
        rec["steps_s"][name] = round(now - since, 1)
        log(f"[inside wrap] {name}: {rec['steps_s'][name]} s")
        return now

    def refuse(code: str, users: bool = True, **kw):
        words = WD.inside_refused_words(code, **kw)
        rec.update(refused=code, words=words, refusal=kw)
        (workdir / "inside_wrap_record.json").write_text(json.dumps(rec, indent=1, default=_jsonable))
        raise InsideRefused(code, words, rec, users=users)

    if not len(part_T):
        refuse("no_part", users=False)
    roles = [o.role for o in ops]
    if "inlet" not in roles or "outlet" not in roles:
        refuse("too_few_openings", names=[o.name for o in ops])
    t = time.monotonic()
    loc, _pd = _locator(part_T)
    for o in ops:
        find_plane(loc, part_T, o, diag)
    # the holes the user marked not an opening: their planes and lids too (their lids are wall)
    closed = [c for c in (closed or []) if not any(float(np.linalg.norm(c.centre - o.centre)) < 0.5 * o.half
                                                   for o in ops)]
    for c in closed:
        find_plane(loc, part_T, c, diag)
    # only a hole on the part's outside is closed (rays from it get out: a mouth); a step or seat inside the passage
    # the user marked not an opening is left - a lid there would cut the fluid
    inside_marks = [c.name for c in closed if int(c.plane.get("escaping_rays") or 0) < CLOSED_MIN_RAYS_OUT]
    closed = [c for c in closed if c.name not in inside_marks]
    if inside_marks:
        rec["closed_holes_inside_left"] = inside_marks
    for c in closed:
        # a marked hole's lid spans its own mouth (the bore's outline), never a ring candidate's outer size
        c.lid_radius = LID_RIM * float(c.rim.max()) if c.rim is not None else LID_HALF * c.half
    # LIDS NEVER OVERLAP: each lid at most LID_NEIGHBOUR_SHARE of the way to the nearest other opening's centre, but
    # always over its own mouth (1.05 x its outline) - 16 slots on a cone (00194383) had 1.5 x half-diagonal discs
    # lying over each other and out past the part, and the flood filled the space between them and the cone
    # ...a neighbour only when its mouth lies about in this lid's plane (a lid in another plane, or a parallel one far
    # off, cannot lie over it: 00210530's eye lid was cut to the hub by the outlet round the corner, and the fluid got
    # out round it)
    allo = [*ops, *closed]
    for o in allo:
        others = [float(np.linalg.norm(o.centre - q.centre)) for q in allo if q is not o
                  and abs(float(o.normal @ q.normal)) >= LID_NEIGHBOUR_COS
                  and abs(float((q.centre - o.centre) @ o.normal)) <= max(o.half, q.half)]
        if others:
            cap = LID_NEIGHBOUR_SHARE * min(others)
            floor = 1.05 * float(o.rim.max()) if o.rim is not None else 1.05 * o.half
            o.lid_radius = max(min(o.lid_radius, cap), floor)
    rec["closed_holes"] = {c.name: {"centre_mm": _r(c.centre), "normal": _r(c.normal, 5), "half_mm": round(c.half, 4),
                                    "lid_radius_mm": round(c.lid_radius, 4), **c.plane} for c in closed}
    rec["openings"] = {o.name: {"role": o.role, "centre_mm": _r(o.centre), "normal": _r(o.normal, 5),
                                "half_mm": round(o.half, 4), "lid_radius_mm": round(o.lid_radius, 4), **o.plane}
                       for o in ops}
    t = step("planes", t)
    # the wrap size: the given narrowest passage, else first from the smallest opening (alpha = its size / 8)
    d_min = min(o.size for o in ops)
    if narrowest_mm:
        alpha, offset = _sizes_from(narrowest_mm)
        rec["alpha_from"] = "the narrowest passage given"
    else:
        a0 = min(FIRST_ALPHA_PER_OPENING * d_min, diag / FIRST_ALPHA_DIAG)
        alpha, offset = a0, OFFSET_SHARE * a0
        rec["alpha_from"] = ("the smallest opening (its size / 8)" if a0 < diag / FIRST_ALPHA_DIAG
                             else f"the part's size (its diagonal / {FIRST_ALPHA_DIAG:g})")
    if seal_mm and min(0.5 * float(seal_mm), 0.25 * d_min) > alpha:
        # INS-8: the leak size the user confirmed - gaps up to it sealed (the wrap seals about 2 x alpha), never so
        # coarse that the smallest opening is under 4 wrap sizes across
        a_s = min(0.5 * float(seal_mm), 0.25 * d_min)
        alpha, offset = a_s, OFFSET_SHARE * a_s
        rec["alpha_from"] = "the leak size you confirmed (alpha = half of it)"
    A_part = float(areas(*_vf(part_T)).sum())
    alpha_floor = math.sqrt(A_part / (SKIN_AREA_PER_FACE * SKIN_FACES_MAX))
    rec["part_area_mm2"] = round(A_part, 3)
    rec["alpha_floor_mm"] = round(alpha_floor, 6)
    if alpha < alpha_floor:
        if alpha_floor > COARSEN_PER_OPENING * d_min:
            refuse("too_big", users=False, faces=A_part / (SKIN_AREA_PER_FACE * alpha * alpha),
                   alpha=alpha, d_min=d_min)
        if alpha_floor > 0.25 * d_min:
            # INT-tmp20: a part too big against its smallest opening is wrapped ONCE coarser - at the wall's own face
            # limit, never past half the smallest opening (the gap the wrap may close, SMALL_GAP_SHARE) - and told;
            # an opening the coarser wrap cannot get into is left as wall by the stage (INT-tmp19)
            rec["coarsened"] = {"rule": RULE_COARSEN, "from_mm": round(alpha, 4), "alpha_mm": round(alpha_floor, 4),
                                "d_min_mm": round(d_min, 4),
                                "faces_at_first": int(A_part / (SKIN_AREA_PER_FACE * alpha * alpha))}
            log(f"[inside wrap] too big at alpha {alpha:.3g} mm: wrapped once coarser at {alpha_floor:.3g} mm "
                f"({RULE_COARSEN})")
        rec["alpha_held_to_floor_from_mm"] = round(alpha, 6)
        alpha, offset = alpha_floor, OFFSET_SHARE * alpha_floor
    # THE HOLES MARKED NOT AN OPENING ARE NOT LIDDED UP FRONT (a ring-sized lid on an O-ring groove outside cut a
    # venturi's bore in two): the wrap runs without them; when it gets out, the marked hole it got out by - the one
    # nearest the bridge a coarser wrap lays across the way out - is lidded as wall and the wrap runs again, at most
    # SEAL_ROUNDS times. A way out by no marked hole is refused (where, how wide, and how to settle it).
    sealed: list[Opening] = []
    seal_state: dict = {"all_tried": False, "trimmed": False}

    def soup_of() -> tuple[np.ndarray, np.ndarray, object]:
        lids = [disc(o.centre, o.normal, o.lid_radius) for o in [*ops, *sealed]]
        lT = np.concatenate(lids) if lids else np.zeros((0, 3, 3))
        sT = np.concatenate([part_T, lT])
        return lT, sT, SurfaceDistance(sT, max(diag / 300.0, 1e-9))
    lids_T, soup_T, sd_soup = soup_of()
    attempts: list[dict] = []
    V = F = None
    attempt = 0
    coarse = None
    escalated: dict = {}
    in_metal = material_test(part_T)          # INT-tmp47: no seed in the part's material
    while True:
        for o in ops:
            o.seed = place_seed(sd_soup, o, offset, in_metal)
        seeds = np.asarray([o.seed for o in ops])
        soup = workdir / "inside_soup.stl"
        write_stl(soup, *_vf(soup_T))
        np.savetxt(workdir / "inside_seeds.xyz", seeds, fmt="%.10g")
        out = workdir / "inside_skin.stl"
        r = program(soup, workdir / "inside_seeds.xyz", out, alpha, offset)
        a_rec = {"alpha_mm": round(alpha, 6), "offset_mm": round(offset, 7),
                 **{k: r.get(k) for k in ("seconds", "faces", "why", "memory", "stalled", "watch")}}
        attempts.append(a_rec)
        rec["attempts"] = attempts
        if not r.get("ok") and coarse is not None:
            # #38 / INT-tmp48: the finer wrap STALLED (a stall or a crawl, never a clock) or ran out of memory: that step
            # alone failed and the next planned step - the coarser wrap already built - is the fluid, its sealed gap
            # size said with the watch's own sentence
            V, F, alpha, offset = coarse
            a_rec["finer_failed_kept_coarser"] = True
            rec["alpha_from"] += ("; a finer wrap " + ("ran out of memory" if r.get("memory") else
                                                       "stopped making progress") + ", so the coarser one is kept")
            if r.get("watch"):
                rec["finer_wrap_stopped"] = r["watch"]
            break
        if not r.get("ok"):
            if r.get("memory"):
                refuse("memory", users=False, alpha=alpha, gb=WRAP_GB)
            if r.get("stalled"):
                refuse("stalled", users=False, words=r.get("why"))
            refuse("program", users=False, why=r.get("why"))
        V, F = read_wall(out)
        vols = volumes(V, F)
        if len(vols):
            keep = np.abs(vols) > 1e-6 * float(np.abs(vols).max())
            from meshpipeline.cad.alpha_wrap.mesh_ops import pieces
            pl0 = pieces(F, len(V))
            F = F[keep[pl0]]
            used = np.unique(F)
            remap = -np.ones(len(V), np.int64)
            remap[used] = np.arange(len(used))
            V, F = V[used], remap[F]
        a_rec["skin_faces"] = int(len(F))
        out_by = float(max((lo - V.min(axis=0)).max(), (V.max(axis=0) - hi).max())) if len(F) else 0.0
        if out_by > LEAK_OFFSETS * offset and coarse is not None:
            # the finer wrap got out through a gap the coarser one sealed (145189: a 1.1 mm slot at alpha 0.3): the
            # coarser wrap is the fluid, its sealed gap size said
            V, F, alpha, offset = coarse
            a_rec["finer_got_out_kept_coarser"] = True
            rec["alpha_from"] += "; a finer wrap got out through a narrow gap, so the coarser one is kept"
            break
        if out_by > LEAK_OFFSETS * offset and seal_state.get("all") and seal_state["trimmed"] \
                and not seal_state.get("restored"):
            pass
        elif out_by > LEAK_OFFSETS * offset and (not closed or seal_state["all_tried"]) and not escalated.get("done"):
            # IT GOT OUT BY NO MARKED HOLE: where and how wide (the bridge a coarser wrap lays across it). Past an
            # opening's own lid (its eye wider than the lid the neighbours allowed: 00210530's annulus round the hub),
            # that lid is laid at its full size once; a gap small against the smallest opening is closed by the
            # coarser wrap that stays in, said with its place; a wide one stays the user's to mark (refused below)
            br = None
            try:
                br = sealed_bridge(part_T, lids_T, ops, alpha, d_min, workdir, program, lo, hi)
            except Exception:  # noqa: BLE001 - not located: the refusal's own locating follows
                br = None
            at = None if br is None or br.get("at") is None else np.asarray(br["at"], float)
            past = None
            if at is not None and br is not None:
                for o in ops:
                    rel = at - o.centre
                    ax = float(rel @ o.normal)
                    rad = float(np.linalg.norm(rel - ax * o.normal))
                    if rad <= LID_HALF * o.half + 2.0 * float(br["alpha_mm"]) and abs(ax) <= max(0.5 * o.half,
                                                                                               4.0 * offset):
                        past = o
                        break
            full = None if past is None else max(LID_HALF * past.half,
                                                 LID_RIM * float(past.rim.max()) if past.rim is not None else 0.0)
            if past is not None and full is not None and full > 1.01 * past.lid_radius \
                    and past.name not in escalated.setdefault("lids_widened", []):
                escalated["lids_widened"].append(past.name)
                a_rec["got_out_past_lid"] = {"opening": past.name, "lid_from_mm": round(past.lid_radius, 4),
                                             "lid_to_mm": round(full, 4)}
                past.lid_radius = full
                lids_T, soup_T, sd_soup = soup_of()
                continue
            cap = ESCALATE_PER_OPENING * d_min
            if past is None and alpha < 0.999 * cap:
                # the coarser wrap that stays in, as the locator found it, else the largest allowed (the locator
                # doubles, and may step past a size that holds)
                a_in = float(br["alpha_mm"]) if br is not None else cap
                if a_in > cap * 1.0001:
                    a_in, at = cap, None
                gap = float(br.get("extent_mm") or br["width_mm"]) if (br is not None and at is not None) else 2.0 * a_in
                gap = min(gap, 2.0 * a_in)
                if gap <= SMALL_GAP_SHARE * d_min * 1.0001:
                    escalated["done"] = True
                    escalated["gap"] = {"at_mm": None if at is None else _r(at, 2), "width_mm": round(gap, 3),
                                        "alpha_from_mm": round(alpha, 6), "alpha_mm": round(a_in, 6),
                                        "smallest_opening_mm": round(d_min, 4)}
                    rec["small_gap_closed"] = escalated["gap"]
                    a_rec["got_out_small_gap"] = escalated["gap"]
                    alpha, offset = a_in, OFFSET_SHARE * a_in
                    rec["alpha_from"] += (f"; it got out by a gap narrower than half the smallest opening, so it is "
                                          f"wrapped coarser (alpha {a_in:.3g} mm)")
                    attempt, coarse = 1, None
                    continue
            escalated["done"] = True
        if out_by > LEAK_OFFSETS * offset:
            if seal_state.get("all") and seal_state["trimmed"] and not seal_state.get("restored"):
                # the reached lids alone let it out again: every marked hole stays lidded
                seal_state["restored"] = True
                sealed[:] = seal_state["all"]
                lids_T, soup_T, sd_soup = soup_of()
                continue
            if closed and not seal_state["all_tried"]:
                # it got out: every hole marked not an opening (on the part's outside) is lidded as wall at once and
                # the wrap runs again; the lids the fluid then reaches are the holes it got out by (next step)
                seal_state["all_tried"] = True
                sealed[:] = list(closed)
                a_rec["got_out"] = "lidding every hole marked not an opening"
                lids_T, soup_T, sd_soup = soup_of()
                continue
            break
        if sealed and not seal_state["trimmed"]:
            # only the marked holes the fluid reaches keep their lids (a bolt hole's lid on the outside is never
            # touched from inside): wrapped again with those alone, to be sure it stays in
            seal_state["trimmed"] = True
            on = lid_faces(V, F, sealed, offset)
            reached = [c for k, c in enumerate(sealed, 1) if (on == k).any()]
            a_rec["marked_holes_reached"] = [c.name for c in reached]
            if len(reached) < len(sealed):
                seal_state["all"] = list(sealed)
                sealed[:] = reached
                lids_T, soup_T, sd_soup = soup_of()
                continue
        elif seal_state.get("all") and seal_state["trimmed"] and seal_state.get("checked") is None:
            seal_state["checked"] = True
        if attempt == 1 or narrowest_mm:
            break
        attempt = 1
        # the narrowest passage of the space the first wrap reached: a finer wrap when it asks one
        sides_1 = inside_sides(part_T, V, F, offset, diag)
        w = part_passage_width(part_T, sides_1)
        a_rec["narrowest_passage_mm"] = None if w is None else round(w, 5)
        if w is None or ALPHA_PER_PASSAGE * w >= REWRAP_SHARE * alpha:
            break
        a2 = max(ALPHA_PER_PASSAGE * w, alpha_floor, alpha / FINER_MAX)
        clear = inside_clearances(part_T, sides_1, diag) if a2 < REWRAP_SHARE * alpha else None
        if clear is not None:
            # INT-tmp44: the clearances far narrower than the main passage do not size the wrap - it is sized to the
            # narrowest passage left and stays coarse enough to seal them (2 x alpha at least their bound), as the
            # plan on its wall says them closed over
            a_rec["clearances_set_aside"] = clear
            rec["clearances_set_aside"] = clear
            a_rec["narrowest_passage_mm"] = clear["passage_mm"]
            a2 = max(ALPHA_PER_PASSAGE * float(clear["passage_mm"]), alpha_floor, alpha / FINER_MAX,
                     CLEARANCE_SEAL_SHARE * float(clear["under_mm"]))
            a_rec["finer_wrap_held_by_clearances"] = True
        if a2 >= REWRAP_SHARE * alpha:
            if not a_rec.get("finer_wrap_held_by_clearances"):
                a_rec["finer_wrap_held_by_floor"] = True
            break
        coarse = (V, F, alpha, offset)
        attempt = 1
        alpha, offset = a2, OFFSET_SHARE * a2
        rec["alpha_from"] = ("half the clearance bound of the passages measured on the first wrap (the gaps under it "
                             "are sealed)"
                             if a_rec.get("finer_wrap_held_by_clearances")
                             else "the narrowest passage measured on the first wrap / 4")
    assert V is not None and F is not None
    rec["sealed_marked"] = [c.name for c in sealed]
    rec["alpha_mm"], rec["offset_mm"] = round(alpha, 6), round(offset, 7)
    rec["sealed_gap_mm"] = round(2.0 * alpha, 5)
    t = step("wrap", t)
    if not len(F):
        refuse("empty", users=False)
    # THE CHECKS: a leak (skin past the part's own box), the spaces and the openings each holds
    beyond = float(max((lo - V.min(axis=0)).max(), (V.max(axis=0) - hi).max()))
    rec["beyond_part_box_mm"] = round(beyond, 5)
    lab = lid_faces(V, F, ops, offset)
    pl, groups = piece_openings(F, len(V), lab, ops)
    if len(groups) > 1:
        # a piece whose openings the inlet's piece already holds is a fragment (a sliver pocket under a lid at a
        # step): it is no other space
        gi0 = next((k for k, g in enumerate(groups) if any(by_role == "inlet" for by_role in
                                                            [o.role for o in ops if o.name in g])), None)
        if gi0 is not None:
            for k, g in enumerate(groups):
                if k != gi0 and g and g <= groups[gi0]:
                    groups[k] = set()
    if len(groups) > 1 and any(groups) and not all(groups):
        # a piece that holds no opening is no fluid the openings lead into (a 0.7 mm3 speck on a spray bar, a thin
        # slab cut off between a fan's hub and its lid): dropped, said in the record
        keep = np.isin(pl, [k for k, g in enumerate(groups) if g])
        rec["pieces_without_openings_dropped"] = int(sum(1 for g in groups if not g))
        F = F[keep]
        used = np.unique(F)
        remap = -np.ones(len(V), np.int64)
        remap[used] = np.arange(len(used))
        V, F = V[used], remap[F]
        lab = lid_faces(V, F, ops, offset)
        pl, groups = piece_openings(F, len(V), lab, ops)
        beyond = float(max((lo - V.min(axis=0)).max(), (V.max(axis=0) - hi).max()))
        rec["beyond_part_box_mm"] = round(beyond, 5)
    rec["spaces"] = [{"openings": sorted(g), "faces": int((pl == k).sum())} for k, g in enumerate(groups)]
    if beyond > LEAK_OFFSETS * offset:
        _leak_refusal(refuse, part_T, lids_T, ops, V, F, pl, groups, lo, hi, offset, alpha=alpha, d_min=d_min,
                      workdir=workdir, program=program)
    by_name = {o.name: o for o in ops}
    reached_names: set[str] = set().union(*groups) if groups else set()
    missing = [o.name for o in ops if o.name not in reached_names]
    if missing:
        refuse("not_reached", names=missing, planes={n: rec["openings"][n] for n in missing})
    inlets = [o.name for o in ops if o.role == "inlet"]
    gi = next(k for k, g in enumerate(groups) if inlets[0] in g)
    outlets_in = [n for n in groups[gi] if by_name[n].role == "outlet"]
    if len([g for g in groups if g]) > 1:
        # SEPARATE SPACES ARE NOT REFUSED HERE: every space keeps its own closed wall and lids, and the meshers' own
        # rules decide, as for any staged fluid of separate passages (INS-40: a passage no inlet opens into is left
        # out and told; INS-39: separate passages meshed side by side). The wrap only gives the told line its facts:
        # which openings, where the spaces come nearest and how thick the wall is there
        apart = []
        for k2 in [k for k, g in enumerate(groups) if g and k != gi]:
            at, gap = nearest_between(V, F, pl, gi, k2)
            wall = max(gap - 2.0 * offset, 0.0)
            apart.append({"openings": sorted(groups[k2]), "at_mm": _r(at, 2), "wall_mm": round(wall, 3),
                          "seam": bool(wall <= 2.0 * offset)})
        rec["spaces_apart"] = {"inlet": inlets[0], "reached": sorted(groups[gi]), "apart": apart,
                               "words": WD.inside_apart_words(inlets[0], apart)}
        log(f"[inside wrap] separate spaces: {rec['spaces_apart']['words']}")
    if not outlets_in and len([g for g in groups if g]) == 1:
        refuse("no_way_through", inlet=inlets[0], others=[o.name for o in ops if o.role == "outlet"],
               groups=[sorted(g) for g in groups if g], at=None, wall_mm=None, seam=False)
    # the lids are shaped (laid flat, their edges on the mouths' outlines) first; when that leaves the wall unclean,
    # once more with the lids only laid flat, then once more with neither
    for shaped in (2, 1, 0):
        # THE PROJECTION back onto the part (and the lids), then the patches on the projected skin and their rims
        wet = np.ones(len(soup_T), bool)
        Vp, prec = PJ.project_back(V, F, soup_T, wet, offset, reach_offsets=REACH_OFFSETS)
        rec["projection"] = prec
        part_sd = SurfaceDistance(part_T, max(diag / 300.0, 1e-9))
        lab, brec = grow_lid_bands(Vp, F, lid_faces(Vp, F, ops, offset), ops, part_sd, alpha, offset)
        rec["lid_bands"] = brec
        if shaped >= 1:
            Vp, rec["lids_flat"] = flatten_lids(Vp, F, lab, ops)
        if shaped >= 2:
            Vp, rec["rims_round"] = round_rims(Vp, F, lab, ops, alpha)
        t = step("projection", t)
        # THE SIZED REMESH with the patches kept (each its own reference through mmgs), then THE GATE
        hmax = float(hmax_mm) if hmax_mm else max(d_min / 3.0, 4.0 * alpha)
        hmin = 0.5 * alpha
        try:
            W, WF, rrec = RM.remesh(Vp, F, workdir / "inside_remesh", hmax=hmax, hmin=hmin, thin_floor=2.0 * offset,
                                    patch=lab, panel_hausd_share=RM.WRAP_PANEL_HAUSD_SHARE)
        except RM.WallTooBig as exc:
            refuse("too_big_wall", users=False, why=exc.words)
        except RuntimeError as exc:
            refuse("program", users=False, why=str(exc))
        WL = rrec.pop("patch_labels")
        rec["remesh"] = rrec
        t = step("remesh", t)
        target, _lim, _rad = RM.size_field(W, WF, hmax=hmax, hmin=hmin, thin_floor=2.0 * offset)
        tol = 0.5 * float((rrec.get("hausdorff_mm") or [hmax / 20.0])[0])
        W2, WF2, grec = G.gate(W, WF, tol=tol, target=target)
        W2 = float32_round(W2)
        grec["checks"] = G.checks(W2, WF2)
        if not grec["checks"]["passes"] and grec["checks"]["crossing_triangles"]:
            # crossings the float32 rounding made (the meshers read float32 STL): smoothed away locally
            W2, grec["float32_smoothing"] = RM.smooth_crossings(W2, WF2)
            W2 = float32_round(W2)
            grec["checks"] = G.checks(W2, WF2)
        rec["gate"] = grec
        if not grec["checks"]["passes"] and grec["checks"]["pieces"] > 1:
            # separate spaces: each piece its own closed outward wall is clean
            from meshpipeline.cad.alpha_wrap.mesh_ops import pieces as _pieces
            ck = grec["checks"]
            pv = volumes(W2, WF2, _pieces(WF2, len(W2)))
            grec["checks"]["passes"] = bool(ck["open_edges"] == 0 and ck["shared_edges"] == 0
                                            and ck["crossing_triangles"] == 0 and (pv > 0).all())
            grec["checks"]["separate_spaces"] = int(len(pv))
        if not grec["checks"]["passes"] and any(x.get("seam") for x in (rec.get("spaces_apart") or {}).get("apart") or []):
            # separate spaces that TOUCH (two bodies meeting with no gap): their walls cannot both stand there, so no
            # clean wall can be made - said with the fact, the user's (or the CAD's) to settle
            sa = rec["spaces_apart"]
            refuse("touching_spaces", inlet=sa["inlet"], apart=sa["apart"])
        if not grec["checks"]["passes"] and shaped:
            # the lids laid flat and their edges put on the mouths' outlines left a fold the remesh could not clear
            # (00212239: one shared edge, 3 crossings): once more with the lids as the projection left them
            rec.setdefault("lids_shaping_undone", []).append({"kept": "flat lids" if shaped == 2 else "nothing",
                                                              **grec["checks"]})
            continue
        if G.handed_on(grec["checks"]):
            # WALL-join1: only flat folds or needles left (WALL-tmp37) - handed on, placed; the rim clean (INT-tmp5)
            # and the fill's fold mend take them where they are
            from meshpipeline.cad.alpha_wrap.stage import _folds_handed_on
            rec["folds_handed_on"] = _folds_handed_on(grec["checks"])
        elif not grec["checks"]["passes"]:
            ck = grec["checks"]
            refuse("not_clean", users=False, open_edges=ck["open_edges"], crossing=ck["crossing_triangles"],
                   pieces=ck["pieces"])
        break
    L2 = _labels_after(W, WF, WL, W2, WF2)
    # a face lying on a lid inside its disc is that opening's, whatever the remesh and the gate carried
    geo = lid_faces(W2, WF2, ops, offset)
    L2 = np.where(geo > 0, geo, L2)
    L2, _b = grow_lid_bands(W2, WF2, L2, ops, part_sd, alpha, offset)
    t = step("gate", t)
    # THE NUMBERS: the wall against the part's inside faces, the rounding, the closed-off branches, the patches
    # the part's inside faces: the ones the raw skin lies along (its offset, with room for the float rounding); the
    # outer skin of a thin wall lies a wall's thickness farther and is not one of them
    sides = inside_sides(part_T, V, F, offset, diag)
    wet_part = sides != 0
    rec["inside_faces_share"] = round(float(wet_part.mean()), 4)
    # the wall measured against the part: not the lids laid on holes the user marked not an opening (they close a
    # hole, they follow no face of the part)
    # ...nor any face lying on an opening's lid that its patch did not take (58 small outlets on a spray bar: the lid
    # round each read as wall 0.4 mm off the part, and the guard below refused a wall that follows the part)
    on_sealed = lid_faces(W2, WF2, [*ops, *sealed], offset, one_piece=False) > 0
    wf = WF2[(L2 == 0) & ~on_sealed]
    used = np.unique(wf)
    remap = -np.ones(len(W2), np.int64)
    remap[used] = np.arange(len(used))
    rec["distances"] = M.distances(part_T, wet_part, W2[used], remap[wf], offset=offset)
    p95 = float((rec["distances"] or {}).get("wall_to_file_p95_mm") or 0.0)
    far_limit = max(FAR_P95_SHARE * d_min, FAR_P95_ALPHAS * alpha)
    if p95 > far_limit:
        # INT-tmp18 (was a refusal): a wall that far from the part does not stand for its faces there (a 200 mm
        # butterfly valve at alpha 24 mm: 6.4 mm over 5% of the wall, 33 mm at the worst) - it is handed on with the
        # concern told on the result (how far, and where the worst is), so the rest of the part is meshed
        rec["far"] = {"rule": RULE_FAR, "p95_mm": round(p95, 4), "limit_mm": round(far_limit, 4),
                      "max_mm": (rec["distances"] or {}).get("wall_to_file_max_mm"),
                      "worst_at_mm": _worst_wall_spot(part_sd, W2[used], remap[wf])}
        log(f"[inside wrap] the wall sits {p95:.3g} mm from the part over 5% of it (limit {far_limit:.3g} mm): "
            f"handed on with the concern told ({RULE_FAR})")
    rec["closed_off"] = closed_off(part_T, lids_T, np.asarray([o.seed for o in ops]), V, F, alpha)
    if sealed:
        # WRAP-8: each hole marked not an opening that the wrap got out by, and that was then closed, is said
        rec["sealed_holes"] = [{"name": c.name, "size_mm": round(c.size, 3), "at_mm": _r(c.centre, 2),
                                "reached": True} for c in sealed]
    A2 = areas(W2, WF2)
    rec["patches"] = {o.name: {"faces": int((L2 == k).sum()), "area_mm2": round(float(A2[L2 == k].sum()), 4),
                               "opening_area_mm2": round(o.area, 4)} for k, o in enumerate(ops, 1)}
    rec["wall_triangles"] = int(len(WF2))
    rec["volume_mm3"] = round(float(volumes(W2, WF2).sum()), 4)
    step("measures", t)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    (workdir / "inside_wrap_record.json").write_text(json.dumps(rec, indent=1, default=_jsonable))
    inlet = next(o for o in ops if o.role == "inlet")
    inside_T = part_T[wet_part].copy()
    flip = sides[wet_part] > 0                     # the fluid on the normal side: turned to face out of the fluid
    inside_T[flip] = inside_T[flip][:, ::-1]
    return InsideWall(V=W2, F=WF2, labels=L2, openings=ops, interior=np.asarray(inlet.seed, float), record=rec,
                      inside_T=inside_T)


#: the leak's way out is found on a grid of at most this many cubes
NECK_GRID_CELLS = 16_000_000


def leak_neck(soup_T: np.ndarray, seed: np.ndarray, *, cells: int = NECK_GRID_CELLS) -> tuple[np.ndarray, float] | None:
    """WHERE THE FLUID GETS OUT: the part and its lids drawn into a grid of cubes, the free space's distance to them,
    and the widest way from the seed to the grid's border (the largest clearance t at which they still join). Its
    narrowest place - cubes at clearance t touching both the seed's side and the border's side once t is raised one
    step - is the hole the fluid gets out by: (its middle, its width 2 t, mm). None when the seed is sealed in or the
    grid cannot place it."""
    from scipy import ndimage

    from meshpipeline.cad.inside_space import Grid, raster
    P = soup_T.reshape(-1, 3)
    grid = Grid.around(P.min(axis=0), P.max(axis=0), cells=cells)
    W = np.zeros(grid.n, bool)
    W[raster(soup_T, grid)] = True
    W = W.reshape(grid.shape)
    D = ndimage.distance_transform_edt(~W)
    s = _neck_start(grid, W, D, soup_T, np.asarray(seed, float))
    if s is None:
        return None
    border = np.zeros_like(W)
    border[[0, -1], :, :] = border[:, [0, -1], :] = border[:, :, [0, -1]] = True
    st = ndimage.generate_binary_structure(3, 1)

    def joined(t: float) -> tuple[bool, np.ndarray, int]:
        lab, _n = ndimage.label(D >= t, structure=st)
        me = int(lab[s])
        return bool(me and (lab[border] == me).any()), lab, me
    levels = np.unique(D[(D > 0) & (D <= D[s])])
    if not len(levels) or not joined(float(levels[0]))[0]:
        return None
    lo_i, hi_i = 0, len(levels) - 1
    while lo_i < hi_i:                       # the largest level at which the seed still reaches the border
        mid = (lo_i + hi_i + 1) // 2
        if joined(float(levels[mid]))[0]:
            lo_i = mid
        else:
            hi_i = mid - 1
    t = float(levels[lo_i])
    if lo_i + 1 >= len(levels):
        return None
    _ok, lab_up, me_up = joined(float(levels[lo_i + 1]))
    if not me_up:
        return None
    out_labels = set(np.unique(lab_up[border]).tolist()) - {0}
    seed_side = ndimage.binary_dilation(lab_up == me_up, structure=st)
    out_side = ndimage.binary_dilation(np.isin(lab_up, list(out_labels)), structure=st)
    neck = (D >= t) & (lab_up == 0) & seed_side & out_side
    if not neck.any():
        neck = (D >= t) & (D < float(levels[lo_i + 1])) & seed_side
    if not neck.any():
        return None
    return grid.centre(np.argwhere(neck).mean(axis=0)), 2.0 * t * grid.h


def _neck_start(grid, W: np.ndarray, D: np.ndarray, soup_T: np.ndarray, seed: np.ndarray):
    """INT-tmp12: where the widest way out is measured from. An opening's seed stands just inside its lid: the search
    took only clearances up to the seed's own, so a hole wider than twice that gave no place (b001_075: seeds 1.9 mm
    from their lids, a 5.8 mm way out), and a seed whose cube held the lid gave none either. The nearest free cube the
    line from the seed reaches without crossing a triangle stands in for a wall cube, then up the clearance to the
    passage's middle. None when there is no such cube."""
    from meshpipeline.cad.leak_grid import climb, start_cube
    T = np.asarray(soup_T, float).reshape(-1, 3, 3)
    s = start_cube(~W, grid.origin, grid.h, grid.index(seed), seed, T, T.min(axis=1), T.max(axis=1))
    return None if s is None else climb(~W, D, s)


#: the leak locator doubles the wrap size up to this many times (never past half the smallest opening)
LEAK_STEPS = 4
#: WRAP-7, A SMALL GAP IS CLOSED BY A COARSER WRAP: a way out by an unmarked gap at most this share of the smallest
#: confirmed opening is closed by wrapping coarser - never past ESCALATE_PER_OPENING x that opening (the lab's own
#: wrap size, at which the smallest opening is still 4 wrap sizes across) - and said; a wider gap is a hole the
#: flow could take (half the smallest opening's width is a quarter of its area and more), the user's to mark
SMALL_GAP_SHARE = 0.5
ESCALATE_PER_OPENING = 0.25
#: INT-tmp20: a wrap the face limit holds coarser than ESCALATE_PER_OPENING x the smallest opening goes coarser ONCE,
#: told, up to this share of it (the widest gap the wrap may close, SMALL_GAP_SHARE); past it it is refused as before
RULE_COARSEN = "INT-tmp20"
COARSEN_PER_OPENING = SMALL_GAP_SHARE
#: INT-tmp18: a wall farther from the part's inside faces than the wrap's limit is handed on with a told concern
RULE_FAR = "INT-tmp18"


def sealed_bridge(part_T, lids_T, ops, alpha: float, d_min: float, workdir: Path, program,
                  lo, hi) -> dict | None:
    """WHERE AND HOW WIDE THE WAY OUT IS, by the wrap itself: the wrap size doubles until the wrap stays in the part's
    box (never past half the smallest opening, where the seeds' own openings would close); the skin that then stands
    farther than 3 offsets from the part and off every lid is the bridge it laid across the hole - its middle is the
    hole's place, its extent the hole's size. None when no size up to that stays in."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_wall, write_stl
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    soup_T = np.concatenate([part_T, lids_T])
    diag = float(np.linalg.norm(np.ptp(soup_T.reshape(-1, 3), axis=0)))
    sd = SurfaceDistance(soup_T, max(diag / 300.0, 1e-9))
    sdp = SurfaceDistance(part_T, max(diag / 300.0, 1e-9))
    soup = workdir / "inside_soup.stl"
    write_stl(soup, *_vf(soup_T))
    in_metal = material_test(part_T)          # INT-tmp47: no seed in the part's material
    a = float(alpha)
    for _k in range(LEAK_STEPS):
        a *= 2.0
        if a > 0.5 * d_min:
            return None
        off = OFFSET_SHARE * a
        seeds = np.asarray([place_seed(sd, o, off, in_metal) for o in ops])
        np.savetxt(workdir / "leak_seeds.xyz", seeds, fmt="%.10g")
        out = workdir / "leak_skin.stl"
        r = program(soup, workdir / "leak_seeds.xyz", out, a, off)
        if not r.get("ok"):
            return None
        V, F = read_wall(out)
        if not len(F):
            return None
        beyond = float(max((lo - V.min(axis=0)).max(), (V.max(axis=0) - hi).max()))
        if beyond > LEAK_OFFSETS * off:
            continue
        C = V[F].mean(axis=1)
        d, _ = sdp.query(C)
        on_lid = lid_faces(V, F, ops, off, one_piece=False) > 0
        # ...and the rounds the coarser wrap lays in each lid's corner (within 2 wrap sizes of the lid's plane, inside
        # its disc and a little more) are not the bridge either
        near_lid = np.zeros(len(F), bool)
        for o in ops:
            rel = C - o.centre
            ax = rel @ o.normal
            rad = np.linalg.norm(rel - np.outer(ax, o.normal), axis=1)
            near_lid |= (np.abs(ax) <= 2.0 * a) & (rad <= 1.2 * o.lid_radius)
        br = (d > 3.0 * off) & ~on_lid & ~near_lid
        if not br.any():
            return {"alpha_mm": a, "at": None, "width_mm": 2.0 * a}
        # the bridge over the hole stands farthest off the part (a lid's rounded corner stands about alpha off):
        # the joined group of off-part faces that reaches farthest
        from meshpipeline.cad.alpha_wrap.mesh_ops import pieces
        idx = np.flatnonzero(br)
        gl = pieces(F[idx], len(V))
        best = max(range(int(gl.max()) + 1), key=lambda g: float(d[idx[gl == g]].max()))
        P = C[idx[gl == best]]
        ext = float(np.linalg.norm(np.ptp(P, axis=0)))
        return {"alpha_mm": a, "at": P.mean(axis=0).tolist(), "width_mm": min(ext, 2.0 * a) if ext > 0 else 2.0 * a,
                "extent_mm": ext}
    return None


def _leak_refusal(refuse, part_T, lids_T, ops, V, F, pl, groups, lo, hi, offset, *, alpha=None, d_min=None,
                  workdir=None, program=None) -> None:
    """A skin past the part's own box: the wrap got out. Where: the bridge a coarser wrap lays across the way out
    (sealed_bridge), else the grid's widest way (leak_neck); near a lid (within its disc, about its plane) it got
    past that lid, else it got out by a hole that is not marked as an opening."""
    out_pieces = set()
    for k in range(int(pl.max()) + 1):
        Vk = V[np.unique(F[pl == k].ravel())]
        if (Vk.min(axis=0) < lo - LEAK_OFFSETS * offset).any() or (Vk.max(axis=0) > hi + LEAK_OFFSETS * offset).any():
            out_pieces.add(k)
    leaked = [o for o in ops if any(o.name in groups[k] for k in out_pieces)] or list(ops)
    soup = np.concatenate([part_T, lids_T])
    at, width = None, None
    if program is not None and alpha and d_min and workdir is not None:
        try:
            br = sealed_bridge(part_T, lids_T, ops, alpha, d_min, Path(workdir), program, lo, hi)
        except Exception:  # noqa: BLE001 - the grid's reading next
            br = None
        if br is not None and br.get("at") is not None:
            at, width = np.asarray(br["at"], float), float(br["width_mm"])
    for o in ([] if at is not None else leaked):
        try:
            got = leak_neck(soup, o.seed)
        except Exception:  # noqa: BLE001 - no place found: the plain sentence without it
            got = None
        if got is not None:
            at, width = np.asarray(got[0], float), float(got[1])
            break
    lid = None
    if at is not None:
        for o in ops:
            rel = at - o.centre
            ax = float(rel @ o.normal)
            rad = float(np.linalg.norm(rel - ax * o.normal))
            if rad <= 1.25 * o.lid_radius and abs(ax) <= max(0.5 * o.half, 4.0 * offset):
                lid = o.name
                break
    refuse("leak", from_opening=leaked[0].name, lid=lid, at=None if at is None else at.tolist(), width_mm=width)


def _labels_after(V0, F0, L0, V1, F1) -> np.ndarray:
    """The patch of each face of the gated wall: the patch of the nearest face before the gate (by centre)."""
    from scipy.spatial import cKDTree
    if len(F0) == len(F1) and np.array_equal(F0, F1):
        return np.asarray(L0)
    _d, j = cKDTree(V0[F0].mean(axis=1)).query(V1[F1].mean(axis=1))
    return np.asarray(L0)[j]


def _vf(T: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    T = np.asarray(T, np.float64).reshape(-1, 3, 3)
    return T.reshape(-1, 3), np.arange(3 * len(T), dtype=np.int64).reshape(-1, 3)


def _r(v, nd: int = 4) -> list:
    return [round(float(x), nd) for x in np.asarray(v, float).ravel()]


def _jsonable(v):
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, set):
        return sorted(v)
    return str(v)


__all__ = ["ALPHA_PER_PASSAGE", "LID_HALF", "OFFSET_SHARE", "RULE", "InsideRefused", "InsideWall", "Opening",
           "closed_off", "disc", "find_plane", "lid_faces", "openings_of", "plane_section", "rim_reading",
           "run_inside_program", "wrap_inside"]
