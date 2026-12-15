# Responsibility: Read the geometry an FEA plan sizes from off a labelled triangle surface: how thick
# the wall is under every face, the sharp inside corners, and the round features (holes, fillets,
# notches and grooves) with their radii - each a hot spot with a place, a type and a size.
# Boundaries: numbers in, numbers out. It reads no file, stores nothing and asks no model; it plans
# nothing either (the refinement each hot spot gets is FEA build step 4's). cad/fea_measure.py builds
# the surface from a CAD file (one label per CAD face) or a triangle file (one per smooth region).
# Collaborates with: cad/fea_measure.py (the only caller), VTK's cell locator for the rays when it is
# installed (a plain numpy ray test otherwise).
"""FEA HOT SPOTS AND WALL THICKNESS, from triangles.

Everything here works in millimetres on a closed, outward-facing triangle surface whose triangles
each carry a label: the CAD face they belong to, or for a triangle file the smooth region.

* WALL THICKNESS: from points spread over every face, a ray along the inward normal to the first
  surface it meets. The length is the wall under that point (the "ray method" of thickness
  analysis). Each face keeps its thinnest and median reading; the part keeps its thinnest.
* SHARP INSIDE CORNERS: where two faces meet in a valley (re-entrant edge) and turn by at least
  SHARP_TURN_DEG. Their stress never converges under refinement, so each one is CAPPED.
* ROUND FEATURES: concave cylinders and tori, exact from the CAD where the face says so, fitted to
  the triangles otherwise. How far the concave arc goes round decides what it is: all the way round
  is a hole, at least NOTCH_SPAN_DEG is a notch (a groove when it also runs round an axis), less is
  a fillet. Convex rounds raise no stress and are not hot spots.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: A valley between two faces is a SHARP INSIDE CORNER when the faces turn by at least this much
#: (an L-bracket's unfilleted inside corner turns 90). Tangent joins (a fillet meeting its faces)
#: turn by almost nothing.
SHARP_TURN_DEG = 30.0
#: Triangles of a triangle file are one smooth region while neighbours turn by less than this.
SMOOTH_TURN_DEG = 25.0
#: Neighbouring triangles this close in direction lie on one flat (a triangle file's planes).
FLAT_TURN_DEG = 0.5
#: Two curved triangles of a triangle file are one round when their bends are this alike (the
#: larger curvature over the smaller): a shaft's 2 mm shoulder fillet and the 12 mm shaft it runs
#: into are tangent, but bend six times apart.
CURVATURE_RATIO = 1.6
#: A FILLET is a blend, small beside the part: a concave round of a radius over this share of the
#: part's diagonal is the part's own gentle curve (a blade's camber), not a hot spot.
FILLET_MAX_SHARE = 0.1
#: A concave arc that goes this far round is a whole HOLE.
HOLE_SPAN_DEG = 355.0
#: A concave arc of at least this much (and less than a hole) is a NOTCH or GROOVE; less is a FILLET.
#: A fillet blends two faces (90 degrees for a square corner); a notch's round bottom is a half circle.
NOTCH_SPAN_DEG = 150.0
#: A fit counts when the triangles sit within this fraction of its radius (root mean square).
FIT_TOLERANCE = 0.03
#: Wall-thickness rays across the whole part, and at least this many on every face.
THICKNESS_RAYS = 6000
MIN_FACE_RAYS = 8
#: The most hot spots the record keeps (sharpest and smallest first); the count says if more. The
#: plan refines only the ones kept, so this is a guard against a runaway count, set well above any
#: real part: a 6-body F1 car has 208 (200 dropped 4 holes and 4 fillets from its plan, 21 Oct).
MAX_HOT_SPOTS = 2000

#: hot-spot types
HOLE, FILLET, NOTCH, SHARP_CORNER = "hole", "fillet", "notch", "sharp_corner"


@dataclass
class Surface:
    """A closed triangle surface in millimetres, outward facing, every triangle labelled."""
    xyz: np.ndarray          # (n, 3) float, mm
    tris: np.ndarray         # (m, 3) int
    label: np.ndarray        # (m,) int - index into names
    names: list[str]         # Face_1..Face_N (a CAD file) or Region_1..Region_N (a triangle file)
    #: Which solid each label belongs to (a CAD file of several bodies), or None when unknown (a
    #: triangle file: a sealed cavity's wall is a separate piece of the same body there).
    body: np.ndarray | None = None
    #: Each label's own model tolerance in mm (the CAD face's), or None when unknown.
    tol_mm: np.ndarray | None = None
    #: Each label's tessellation error in mm (its triangulation's measured deflection from the CAD
    #: surface), or None when unknown (a triangle file).
    defl_mm: np.ndarray | None = None
    #: The label pairs (a, b), a < b, whose CAD faces share an edge at an acute convex angle (a TAPER, read
    #: on the exact B-rep), or None when unknown (a triangle file: the triangles' own edges are read).
    tapers: list[tuple[int, int]] | None = None
    #: The label pairs (a, b), a < b, whose CAD faces share an edge (the B-rep's own adjacency), or None when unknown
    #: (a triangle file: the welded triangles' edges are read).
    adjacency: list[tuple[int, int]] | None = None

    def __post_init__(self) -> None:
        a, b, c = (self.xyz[self.tris[:, k]] for k in range(3))
        cross = np.cross(b - a, c - a)
        twice = np.linalg.norm(cross, axis=1)
        self.areas = 0.5 * twice
        self.normals = cross / np.maximum(twice, 1e-300)[:, None]
        self.centroids = (a + b + c) / 3.0
        lo, hi = self.xyz.min(axis=0), self.xyz.max(axis=0)
        self.diag = float(np.linalg.norm(hi - lo)) or 1.0


@dataclass
class EdgePairs:
    """Every edge two triangles share: its two vertices, the two triangles, how far their normals
    turn across it (degrees) and whether it is a valley (concave)."""
    verts: np.ndarray        # (k, 2)
    tri_a: np.ndarray        # (k,)
    tri_b: np.ndarray        # (k,)
    turn_deg: np.ndarray     # (k,)
    concave: np.ndarray      # (k,) bool


def edge_pairs(s: Surface) -> EdgePairs:
    """The shared edges of the surface (an edge with one triangle, or more than two, is left out)."""
    m = len(s.tris)
    half = np.vstack([s.tris[:, [0, 1]], s.tris[:, [1, 2]], s.tris[:, [2, 0]]])
    owner = np.tile(np.arange(m), 3)
    key = np.sort(half, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    key, owner = key[order], owner[order]
    same = np.all(key[1:] == key[:-1], axis=1)
    # runs of exactly two: an edge whose next is the same and whose previous and after-next are not
    starts = np.flatnonzero(same)
    prev_same = np.concatenate([[False], same])[starts]
    next_same = np.concatenate([same, [False]])[starts + 1]
    pick = starts[~prev_same & ~next_same]
    ta, tb = owner[pick], owner[pick + 1]
    na, nb = s.normals[ta], s.normals[tb]
    turn = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", na, nb), -1.0, 1.0)))
    mid = 0.5 * (s.xyz[key[pick, 0]] + s.xyz[key[pick, 1]])
    # A VALLEY: each triangle's far side lies on the outward side of the other's plane
    lean = np.einsum("ij,ij->i", na, s.centroids[tb] - mid) + np.einsum("ij,ij->i", nb, s.centroids[ta] - mid)
    return EdgePairs(verts=key[pick], tri_a=ta, tri_b=tb, turn_deg=turn, concave=lean > 0)


# ------------------------------------------------------------------------- wall thickness ----
class _Rays:
    """First hit of a ray on the surface: VTK's static cell locator when VTK is installed, else a
    plain numpy test against every triangle (fine for the small parts the tests use)."""

    def __init__(self, s: Surface, tol: float = 0.0):
        self.s = s
        #: the line test's tolerance, mm (0.0: as it always was; cad/shell_pairs asks for more, SHELL-44)
        self.tol = float(tol)
        self.loc = None
        try:
            from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
            from vtkmodules.vtkCommonCore import vtkPoints
            from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData, vtkStaticCellLocator

            pts = vtkPoints()
            pts.SetData(numpy_to_vtk(np.ascontiguousarray(s.xyz, dtype=float), deep=True))
            cells = vtkCellArray()
            offsets = np.arange(0, 3 * len(s.tris) + 1, 3, dtype=np.int64)
            cells.SetData(numpy_to_vtkIdTypeArray(offsets, deep=True),
                          numpy_to_vtkIdTypeArray(np.ascontiguousarray(s.tris.ravel(), dtype=np.int64), deep=True))
            pd = vtkPolyData()
            pd.SetPoints(pts)
            pd.SetPolys(cells)
            loc = vtkStaticCellLocator()
            loc.SetDataSet(pd)
            loc.BuildLocator()
            self.pd, self.loc = pd, loc
        except ImportError:
            self.loc = None

    def hits(self, origins: np.ndarray, dirs: np.ndarray, reach: float) -> tuple[np.ndarray, np.ndarray]:
        """Distance along each unit direction to the first triangle met, and which triangle
        (nan and -1 where none within reach). Nothing is judged here: see wall_reach."""
        if self.loc is None:
            return _numpy_hits(self.s, origins, dirs, reach)
        from vtkmodules.vtkCommonCore import reference

        out = np.full(len(origins), np.nan)
        cell = np.full(len(origins), -1, dtype=np.int64)
        t, sub, cid = reference(0.0), reference(0), reference(0)
        x, pc = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        for i, (o, d) in enumerate(zip(origins, dirs, strict=True)):
            end = o + d * reach
            if self.loc.IntersectWithLine(o.tolist(), end.tolist(), self.tol, t, x, pc, sub, cid):  # type: ignore[call-overload]
                out[i] = float(t) * reach  # type: ignore[arg-type]
                cell[i] = int(cid)
        return out, cell


#: A ray that meets a triangle at more than about 80 degrees from its normal is GRAZING it: a ray
#: from a point beside an edge runs along the neighbouring face and "hits" it at once. That is not
#: a wall (a 100 mm ring read a 0.26 mm wall on its outer face that way), so it reads nothing; the
#: opposite side of a real wall is met nearly head on.
GRAZE_COS = 0.17
#: THE FLOOR UNDER A READING, as a fraction of the part's diagonal: a surface met closer than this
#: (or than twice the CAD faces' own tolerance, if that is more) is the place the ray started from -
#: a coincident face, two bodies touching, the tessellation's own wobble - and the ray goes on
#: through it. A 620 mm car read a 0.00064 mm "wall" in a pinned hole that way (20 Oct).
FLOOR_FRACTION = 1e-5
#: A ray goes on through at most this many surfaces that are not its wall (another body's face, or
#: one under the floor) before it gives up and reads nothing.
MAX_HOPS = 4
#: TWO FACES LYING ON EACH OTHER (a self-overlapping solid: a zero-thickness membrane on a wall, a
#: patch of a bore written twice with opposite sides). A ray from one meeting the other UNDER the floor,
#: where the two faces share no edge, proves they lie on each other there - no wall of one body ever
#: reads less than the floor between faces that do not meet. Every other reading of that same pair
#: closer than the two faces' own TESSELLATION ERROR (each triangulation's measured deflection, added)
#: is the same coincidence seen through two different sets of chords, not material; it is passed
#: through like the floor. A 536 mm 11-part bolted assembly's tube read 0.0055 mm "walls" that way, just
#: past its 0.0054 mm floor, where its membranes lie on its 1.2 mm wall: 2.8 um elements, 138M of them,
#: and a 961 GiB machine (job bf863215, 26 Oct). Faces with no measured deflection (a triangle file)
#: keep the floor alone. The band is THIS PAIR's, so a thin wall anywhere else is read as before.
COINCIDENT_BAND = 1.0
#: A FACE'S OWN TESSELLATION FOLDED ON ITSELF: a ray that leaves the material through the SAME face it started from,
#: closer than that face's own tessellation error (its triangulation's measured deflection, times this), is the
#: triangles folding over where the mesher could not follow the CAD surface - not a wall - and it goes on through,
#: as the floor does. A clean 77 mm drill-like part (abc_00018066_015, 6 Dec) has two ruled C0 B-spline flutes
#: OpenCASCADE tessellates 1.8 mm off their CAD (every other face 0.005 mm; 1.6% of their triangles flipped): their
#: rays met their own folded triangles 0.0008 mm away, a "thin spot" that asked for 0.0004 mm elements and a plan
#: of 622M elements. A face that is tessellated well has a deflection of about the chord asked (a 3000th of the
#: part), so only readings under that are passed through there.
SELF_BAND = 1.0
#: A ray that ends on a face meeting its own at an ACUTE CONVEX EDGE (the material between them
#: narrower than TAPER_DEG) is reading a TAPER: the wedge's thickness runs to nothing at that edge
#: however fine the mesh, so it is a sharp edge, not a wall. A flat strip beside a round read 0.08
#: to 0.44 mm that way on the F1 car, and a V-slot extrusion's 45 degree lip 0.05 mm where its
#: median is 1.2 mm. Across a rod whose round face is split in two halves the halves meet smoothly,
#: and that reading still counts.
TAPER_DEG = 88.0
#: A FACE'S WALL needs this many of its rays to agree: its wall is the thinnest reading that at
#: least this many readings (itself included) sit within AGREE_RATIO of, so one stray ray cannot set
#: a face's wall, nor the part's. A face fewer of its rays read (a sliver, a strip its rays only
#: graze) has no wall of its own: the faces round it cover the material under it.
AGREEING_RAYS = 3
AGREE_RATIO = 1.25
#: A WALL THAT IS THIN ONLY IN PLACES (PLAN-fea-3, 22 Oct): a face whose thinnest agreed reading
#: is under VARY_SHARE of its median reading is thin only where those readings are - a counterbore
#: that runs within 0.05 mm of a bore, on a face whose wall is 3 mm elsewhere (fea0221 asked for
#: 0.025 mm elements over the whole 660 mm2 face: 298M elements). Its readings under VARY_SHARE of
#: the median are THIN SPOTS, grouped where they lie within THIN_LINK sample spacings of each other,
#: and the rest of the face keeps the wall its other readings agree on.
VARY_SHARE = 0.5
THIN_LINK = 2.0
#: PLAN-fea-37, A THIN SPOT IS LOCAL: a group of thin readings is cut into pieces no wider than this many sample
#: spacings from their centre (halves along the group's own longest direction, so a copy of the face turned any
#: way is cut the same), each with its own thinnest reading and a ball of THIN_PAD spacings past its last reading.
#: One ball round a whole group was a 357 mm ball round a blade's 700 mm trailing edge: its 1.1 mm reading set
#: 0.56 mm elements over most of the blade (14M elements where 1-2M do)
THIN_PIECE = 0.5
THIN_PIECE_RULE = "PLAN-fea-37"
THIN_PAD = 0.5
#: at most this many thin spots on one face, and on the whole part (the thinnest kept)
MAX_THIN_SPOTS = 96
MAX_THIN_SPOTS_PART = 400
#: PLAN-fea-42, A WALL THAT THINS TOWARDS AN EDGE IS SIZED IN BANDS ALONG THAT EDGE (10 Dec). A blade's 125 mm
#: trailing edge: 286 thin readings on one side, the wall growing from 0.57 mm at the edge to 1.2 mm 3.8 mm in. As
#: thin spots only the MAX_THIN_SPOTS thinnest were kept, so 129 readings 0.97-1.2 mm thick stayed at the face's
#: 0.6 mm elements (1.6 through, 2 needed) and the kept ones made a scalloped row of balls. The thin readings that lie
#: along one edge of the face - at least TAPER_MIN_READINGS of them nearest that edge, starting within TAPER_START
#: sample spacings of it and running TAPER_LONG times farther along it than away from it, with no break of TAPER_GAP
#: spacings along the edge nor of THIN_LINK spacings going in from it - are one TAPER (a run over
#: less than TAPER_EDGE_SHARE of the edge is held to its own stretch of it, inside a ball round that stretch):
#: bands by the distance from the edge, each with the thinnest wall read at its
#: distance or farther (so no reading in a band is thinner than the band's wall), a new band where that wall has grown
#: by TAPER_BAND_RATIO, at most TAPER_MAX_BANDS (the nearest two in wall joined). Every reading of the run is in a
#: band: none is dropped. Thin readings that follow no edge stay thin spots (a counterbore near a bore).
TAPER_RULE = "PLAN-fea-42"
TAPER_MIN_READINGS = 8
TAPER_START = 1.5
TAPER_EDGE_SHARE = 0.5
TAPER_LONG = 3.0
TAPER_GAP = 4.0
TAPER_BAND_RATIO = 1.25
TAPER_MAX_BANDS = 6
#: PLAN-fea-37: every face's rays are drawn from a stream of its own, seeded by the face's triangle count and
#: area - two copies of one body read the same walls (three like blades were planned 30% apart in elements)
SAME_FACE_SAME_RAYS = True


def _numpy_hits(s: Surface, origins: np.ndarray, dirs: np.ndarray, reach: float) -> tuple[np.ndarray, np.ndarray]:
    a = s.xyz[s.tris[:, 0]]
    e1 = s.xyz[s.tris[:, 1]] - a
    e2 = s.xyz[s.tris[:, 2]] - a
    out = np.full(len(origins), np.nan)
    cell = np.full(len(origins), -1, dtype=np.int64)
    for i in range(0, len(origins), 64):
        o, d = origins[i:i + 64, None, :], dirs[i:i + 64, None, :]
        p = np.cross(d, e2[None])
        det = np.einsum("rtk,tk->rt", p, e1)
        ok = np.abs(det) > 1e-14
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        tv = o - a[None]
        u = np.einsum("rtk,rtk->rt", tv, p) * inv
        q = np.cross(tv, e1[None])
        v = np.einsum("rtk,rtk->rt", d, q) * inv
        t = np.einsum("tk,rtk->rt", e2, q) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0) & (t <= reach)
        t = np.where(hit, t, np.inf)
        best = t.min(axis=1)
        out[i:i + 64] = np.where(np.isfinite(best), best, np.nan)
        cell[i:i + 64] = np.where(np.isfinite(best), t.argmin(axis=1), -1)
    return out, cell


def wall_reach(s: Surface, origins: np.ndarray, dirs: np.ndarray, labels: np.ndarray, *, eps: float,
               lying_on: list | None = None, exit_label: np.ndarray | None = None,
               ray_tol: float = 0.0) -> np.ndarray:
    """How far each ray (from `eps` inside a face, along its inward normal) runs through the
    material before it LEAVES it - the wall under its start - or nan where that cannot be read.

    A surface met on the way is the far side of the wall only when it is a real exit:
    * it belongs to the body the ray started in: another body's face is two parts touching, not a
      wall, and the ray goes on through it;
    * it lies past the floor (FLOOR_FRACTION of the part, or twice either face's own tolerance): a
      surface closer than that is where the ray started, and the ray goes on through it;
    * the ray meets it head on enough (GRAZE_COS) and from inside the material, its outward normal
      along the ray. A ray that grazes a face, or meets one from outside (it slipped out of the
      solid through a crack in the tessellation), reads nothing;
    * it is not a TAPER: a face meeting the ray's own at an acute convex edge (TAPER_DEG);
    * it is not a face LYING ON the ray's own (COINCIDENT_BAND): a pair of faces of one body that share
      no edge and were read under the floor somewhere is read through out to their tessellation error
      (each such pair, as label pairs a < b, is appended to `lying_on` when it is given).

    `exit_label`, when given (an int array as long as the rays), is filled with the label of the face each
    ray left the material through, or -1 where it read no wall: the face across the wall (cad/
    shell_pairs reads its face pairs off it). It changes no reading.

    `ray_tol` (mm): the tolerance of the line test against the triangles. 0.0, as the FEA readings have always
    been made; the shell pairing asks for 1e-9 (cad/shell_pairs.RAY_TOL_MM, SHELL-44)."""
    rays = _Rays(s, ray_tol)
    m = len(s.names)
    pairs = edge_pairs(s)
    la, lb = s.label[pairs.tri_a], s.label[pairs.tri_b]
    # an acute convex edge: the faces' normals turn by more than 180 - TAPER_DEG across it
    acute = (la != lb) & ~pairs.concave & (pairs.turn_deg > 180.0 - TAPER_DEG)
    wedges = np.unique(np.concatenate([la[acute] * m + lb[acute], lb[acute] * m + la[acute]]))
    if s.tapers:
        # THE CAD'S OWN TAPERS too (27 Oct): two faces meeting at an acute edge whose triangles the welding did
        # not join (a coarser tessellation of a whole assembly) are still a taper - a cryostat's cylinder and
        # the shallow cone it runs into read a 0.0068 mm "wall" that way, 1.3 billion elements
        t = np.asarray(s.tapers, dtype=np.int64).reshape(-1, 2)
        wedges = np.unique(np.concatenate([wedges, t[:, 0] * m + t[:, 1], t[:, 1] * m + t[:, 0]]))
    out, lying = _walk(s, rays, origins, dirs, labels, eps=eps, wedges=wedges, m=m, exit_label=exit_label)
    if s.defl_mm is None or not len(lying):
        return out
    # FACES LYING ON EACH OTHER (COINCIDENT_BAND): only pairs that share no edge - two faces that meet
    # are read under the floor beside their edge by every ray started there, and that is no overlap
    met = np.unique(np.concatenate([la[la != lb] * m + lb[la != lb], lb[la != lb] * m + la[la != lb]]))
    lying = np.setdiff1d(lying, met)
    if not len(lying):
        return out
    if lying_on is not None:
        lying_on.extend(sorted({(int(min(k // m, k % m)), int(max(k // m, k % m))) for k in lying}))
    a, b = lying // m, lying % m
    band = COINCIDENT_BAND * (np.asarray(s.defl_mm, dtype=float)[a] + np.asarray(s.defl_mm, dtype=float)[b])
    keys = np.concatenate([lying, b * m + a])
    vals = np.concatenate([band, band])
    order = np.argsort(keys, kind="stable")
    out, _ = _walk(s, rays, origins, dirs, labels, eps=eps, wedges=wedges, m=m, band=(keys[order], vals[order]),
                   exit_label=exit_label)
    return out


def _walk(s: Surface, rays: _Rays, origins: np.ndarray, dirs: np.ndarray, labels: np.ndarray, *, eps: float,
          wedges: np.ndarray, m: int, band: tuple[np.ndarray, np.ndarray] | None = None,
          exit_label: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """wall_reach's rays, hop by hop: (each ray's wall or nan, the face pairs - start * m + hit - of one
    body met under the floor). `band`: (sorted pair keys, the floor each of those pairs is read past)."""
    n = len(origins)
    floor0 = FLOOR_FRACTION * s.diag
    no_tol = np.zeros(len(s.names))
    tol = s.tol_mm if s.tol_mm is not None else no_tol
    defl = np.asarray(s.defl_mm, dtype=float) if s.defl_mm is not None else None
    travelled = np.zeros(n)
    out = np.full(n, np.nan)
    if exit_label is not None:
        exit_label[:] = -1
    live = np.arange(n)
    pos = origins.copy()
    reach = 1.01 * s.diag
    under: list[np.ndarray] = []
    for _hop in range(MAX_HOPS + 1):
        if not len(live):
            break
        dist, cell = rays.hits(pos[live], dirs[live], reach)
        found = cell >= 0
        live, dist, cell = live[found], dist[found], cell[found]
        total = travelled[live] + dist + eps
        hit = s.label[cell]
        floor = np.maximum(floor0, 2.0 * np.maximum(tol[labels[live]], tol[hit]))
        foreign = (s.body[hit] != s.body[labels[live]]) if s.body is not None else np.zeros(len(live), dtype=bool)
        key = labels[live] * m + hit
        under.append(key[~foreign & (total < floor) & (hit != labels[live])])
        if band is not None and len(band[0]):
            at = np.clip(np.searchsorted(band[0], key), 0, len(band[0]) - 1)
            floor = np.where(band[0][at] == key, np.maximum(floor, band[1][at]), floor)
        if defl is not None:
            # SELF_BAND: a ray that leaves through its OWN face closer than that face's tessellation error
            floor = np.where(hit == labels[live], np.maximum(floor, SELF_BAND * defl[hit]), floor)
        through = foreign | (total < floor)
        cos = np.einsum("ij,ij->i", dirs[live], s.normals[cell])
        taper = np.isin(key, wedges)
        good = ~through & (cos >= GRAZE_COS) & ~taper
        out[live[good]] = total[good]
        if exit_label is not None:
            exit_label[live[good]] = hit[good]
        # on through the face that is not this ray's wall, from just past it
        live = live[through]
        travelled[live] = total[through]
        pos[live] = origins[live] + dirs[live] * travelled[live, None]
    return out, (np.unique(np.concatenate(under)) if under else np.zeros(0, dtype=np.int64))


def agreed_wall(readings) -> int | None:
    """Which of a face's readings (sorted, thinnest first) is its wall: the first that at least
    AGREEING_RAYS readings, itself included, sit within AGREE_RATIO of; None when none is."""
    d = np.asarray(readings, dtype=float)
    if len(d) < AGREEING_RAYS:
        return None
    backed = np.searchsorted(d, AGREE_RATIO * d, side="right") - np.arange(len(d)) >= AGREEING_RAYS
    return int(np.argmax(backed)) if backed.any() else None


def wall_thickness(s: Surface, *, rays: int = THICKNESS_RAYS, seed: int = 0, pairs: EdgePairs | None = None) -> dict:
    """The wall under every face: points spread over each face by area (a fixed seed, so a part
    reads the same twice), each with a ray along the inward normal until it leaves the material
    (wall_reach). A face's wall is the thinnest reading AGREEING_RAYS of its rays agree on.
    {"per_label": {label: (wall, median, point of the wall)}, "min": (value, label, point), "rays"}.
    `pairs`: the surface's edge pairs when the caller has them (PLAN-fea-42 reads a face's edges from them)."""
    rng = np.random.default_rng(seed)
    total = float(s.areas.sum()) or 1.0
    eps = 1e-6 * s.diag
    origins, dirs, labels, points = [], [], [], []
    for lab in np.unique(s.label):
        idx = np.flatnonzero((s.label == lab) & (s.areas > 0))
        if not len(idx):
            continue
        area = float(s.areas[idx].sum())
        n = max(MIN_FACE_RAYS, int(round(rays * area / total)))
        if SAME_FACE_SAME_RAYS:
            rng = np.random.default_rng([int(seed), int(len(idx)), int(round(area / max(total, 1e-300) * 1e6))])
        pick = idx[rng.choice(len(idx), size=n, p=s.areas[idx] / area)]
        r1, r2 = rng.random(n), rng.random(n)
        root = np.sqrt(r1)
        a, b, c = (s.xyz[s.tris[pick, k]] for k in range(3))
        p = (1 - root)[:, None] * a + (root * (1 - r2))[:, None] * b + (root * r2)[:, None] * c
        inward = -s.normals[pick]
        points.append(p)
        origins.append(p + inward * eps)
        dirs.append(inward)
        labels.append(np.full(n, lab))
    if not origins:
        return {"per_label": {}, "min": None, "rays": 0}
    P, O, D, L = (np.concatenate(x) for x in (points, origins, dirs, labels))
    lying: list[tuple[int, int]] = []
    dist = wall_reach(s, O, D, L, eps=eps, lying_on=lying)
    per: dict[int, tuple[float, float, np.ndarray]] = {}
    spots: dict[int, dict] = {}
    best = None
    for lab in np.unique(L):
        k = np.flatnonzero((L == lab) & np.isfinite(dist))
        order = k[np.argsort(dist[k], kind="stable")]
        at = agreed_wall(dist[order])
        if at is None:
            continue        # too few rays read a wall here, or they scatter: no wall of its own
        j = order[at]
        median = float(np.median(dist[k]))
        per[int(lab)] = (float(dist[j]), median, P[j])
        if best is None or dist[j] < best[0]:
            best = (float(dist[j]), int(lab), P[j])
        if dist[j] < VARY_SHARE * median:
            area = float(s.areas[s.label == lab].sum())
            if pairs is None:
                pairs = edge_pairs(s)
            found = thin_spots(P[k], dist[k], median, spacing=math.sqrt(area / max(len(k), 1)),
                               edges=face_edges(s, pairs, int(lab)))
            if found is not None:
                spots[int(lab)] = found
    # FACES THE TAPER RULE LEFT UNREAD (live run 2, 15 Dec: every blade face of a propeller meets the other at its sharp
    # edge, so none read a wall and "Thinnest wall" said the hub's 3.17 mm beside blade tips 0.12-0.27 mm thick): their
    # rays read again with tapers allowed, each face's MEDIAN reading - the wedge right at the sharp edge does not set
    # it. For what the part shows (`tapered`); the per-face walls the plans size from are unchanged.
    unread = [int(lab) for lab in np.unique(L) if int(lab) not in per]
    tapered = taper_walls(s, O, D, L, unread, eps=eps) if unread else {}
    return {"per_label": per, "min": best, "rays": int(len(O)), "thin": spots, "lying": sorted(set(lying)),
            "tapered": tapered}


def taper_walls(s: Surface, origins: np.ndarray, dirs: np.ndarray, labels: np.ndarray, faces: list[int], *,
                eps: float) -> dict[int, tuple[float, np.ndarray]]:
    """The faces' walls read with the taper rule off: {label: (median reading, the point nearest it)} for each face
    with at least AGREEING_RAYS readings."""
    sel = np.isin(labels, np.asarray(faces, dtype=labels.dtype))
    if not sel.any():
        return {}
    O, D, L = origins[sel], dirs[sel], labels[sel]
    out, _ = _walk(s, _Rays(s, 0.0), O, D, L, eps=eps, wedges=np.zeros(0, dtype=np.int64), m=len(s.names))
    got: dict[int, tuple[float, np.ndarray]] = {}
    for lab in faces:
        k = np.flatnonzero((L == lab) & np.isfinite(out))
        if len(k) < AGREEING_RAYS:
            continue
        med = float(np.median(out[k]))
        j = k[int(np.argmin(np.abs(out[k] - med)))]
        got[int(lab)] = (med, O[j] - D[j] * eps)
    return got


def face_edges(s: Surface, pairs: EdgePairs, lab: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The edges face `lab` shares with its neighbours, as segments: (their one ends, their other ends, the
    neighbour's label of each)."""
    la, lb = s.label[pairs.tri_a], s.label[pairs.tri_b]
    on = (la == lab) ^ (lb == lab)
    other = np.where(la[on] == lab, lb[on], la[on])
    return s.xyz[pairs.verts[on, 0]], s.xyz[pairs.verts[on, 1]], other.astype(np.int64)


def _to_segments(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Each point's nearest of the segments a-b: (the distance, the nearest point on it, the segment's index)."""
    ab = b - a
    ll = np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-300)
    dist, foot, seg = np.empty(len(p)), np.empty((len(p), 3)), np.empty(len(p), dtype=np.int64)
    step = max(1, 2_000_000 // max(len(a), 1))
    for i in range(0, len(p), step):
        q = p[i:i + step]
        u = np.clip(np.einsum("ijk,jk->ij", q[:, None, :] - a[None], ab) / ll[None], 0.0, 1.0)
        f = a[None] + u[:, :, None] * ab[None]
        d = np.linalg.norm(q[:, None, :] - f, axis=2)
        k = np.argmin(d, axis=1)
        rows = np.arange(len(q))
        dist[i:i + step], foot[i:i + step], seg[i:i + step] = d[rows, k], f[rows, k], k
    return dist, foot, seg


def _span(p: np.ndarray) -> float:
    """How far apart the farthest of the points are (from the one farthest from their middle: only distances decide,
    so a part turned any way reads the same)."""
    if len(p) < 2:
        return 0.0
    far = p[int(np.argmax(np.linalg.norm(p - p.mean(axis=0), axis=1)))]
    return float(np.linalg.norm(p - far, axis=1).max())


def _along(feet: np.ndarray, a: np.ndarray, b: np.ndarray, link: float) -> float:
    """How much of the edge a-b (its segments) lies beside the points `feet` on it: the length of the edge's pieces
    (each no longer than `link`) whose middle is within `link` of a foot. Measured ALONG the edge, so a run round a
    whole rim reads the rim's length, not its diameter."""
    if not len(feet) or not len(a):
        return 0.0
    from scipy.spatial import cKDTree

    ll = np.linalg.norm(b - a, axis=1)
    n = np.maximum(1, np.ceil(ll / max(link, 1e-300))).astype(np.int64)
    seg = np.repeat(np.arange(len(a)), n)
    k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
    mid = a[seg] + ((k + 0.5) / n[seg])[:, None] * (b - a)[seg]
    d, _ = cKDTree(feet).query(mid)
    return float((ll[seg] / n[seg])[d <= link].sum())


def _stretches(p: np.ndarray, link: float) -> list[np.ndarray]:
    """The points in groups no more than `link` apart from one to the next (which points, group by group, in the
    order of each group's first point)."""
    if len(p) < 2:
        return [np.arange(len(p))]
    from scipy.spatial import cKDTree

    near = cKDTree(p).query_pairs(link, output_type="ndarray")
    comp = components(len(p), near[:, 0], near[:, 1])
    return [np.flatnonzero(comp == c) for c in range(int(comp.max()) + 1)]


def taper_bands(d: np.ndarray, t: np.ndarray, spacing: float) -> list[dict]:
    """PLAN-fea-42: a taper's bands from its readings (distance from the edge `d`, wall `t`), nearest the edge first:
    [{"reach": how far from the edge the band holds, "thickness": the thinnest wall read at the band's distance or
    farther}]. The walls only grow outward, the last band reaches THIN_PAD spacings past the last reading."""
    order = np.argsort(d, kind="stable")
    d, t = np.asarray(d, float)[order], np.asarray(t, float)[order]
    farther = np.minimum.accumulate(t[::-1])[::-1]
    bands: list[list[float]] = []
    wall = float(farther[0])
    for i in range(1, len(d)):
        if farther[i] >= TAPER_BAND_RATIO * wall:
            bands.append([float(d[i]), wall])
            wall = float(farther[i])
    bands.append([float(d[-1]) + THIN_PAD * spacing, wall])
    while len(bands) > TAPER_MAX_BANDS:
        k = int(np.argmin([bands[i + 1][1] / bands[i][1] for i in range(len(bands) - 1)]))
        bands[k][0] = bands[k + 1][0]           # the thinner wall, held out to the farther reach
        del bands[k + 1]
    return [{"reach": r, "thickness": w} for r, w in bands]


#: THE WALL MUST THIN TOWARDS WHAT THE BANDS RUN ALONG: FIT_PCT % of a run's readings stand in a band whose wall is
#: within this many times of their own - TAPER_FIT for a taper along an edge (a strip that only CROSSES an edge is no
#: taper along it: a bore 0.5 mm under a plate's face put that face at 0.25 mm elements 5 mm in from both its end
#: edges, where the wall was up to 10 mm, 10 Dec), RUN_FIT for a run with no edge, whose balls reach where its
#: readings do not. Or the wall grows steadily with the distance (their rank correlation at least FIT_FOLLOWS): a
#: wall that thins steeply fits however few bands it is cut into. One that does neither is left to the next reading
#: of it: a taper as a run, a run as spots
TAPER_FIT, RUN_FIT, FIT_PCT, FIT_FOLLOWS = 3.0, 1.6, 75.0, 0.5


def bands_fit(d: np.ndarray, t: np.ndarray, bands: list[dict], limit: float) -> bool:
    """Whether the bands tell the walls: each reading (distance `d`, wall `t`) against the wall its band holds, or
    the wall against the distance."""
    d, t = np.asarray(d, float), np.asarray(t, float)
    held = np.array([b["thickness"] for b in bands])[
        np.minimum(np.searchsorted([b["reach"] for b in bands], d), len(bands) - 1)]
    if float(np.percentile(t / np.maximum(held, 1e-300), FIT_PCT)) <= limit:
        return True
    if np.ptp(d) <= 0.0 or np.ptp(t) <= 0.0:
        return False
    from scipy.stats import spearmanr
    follows = float(spearmanr(d, t)[0])
    return bool(np.isfinite(follows) and follows >= FIT_FOLLOWS)


def taper_runs(pts: np.ndarray, vals: np.ndarray, edges: tuple[np.ndarray, np.ndarray, np.ndarray] | None,
               spacing: float) -> tuple[list[dict], np.ndarray]:
    """PLAN-fea-42: the thin readings (`pts`, walls `vals`) that run along an edge of their face, as tapers:
    ([{"other": the label of the face across the edge, "length": the run's length along it, "readings": how many,
    "bands": taper_bands}], which readings they hold)."""
    used = np.zeros(len(pts), dtype=bool)
    if edges is None or not len(edges[0]) or len(pts) < TAPER_MIN_READINGS:
        return [], used
    a, b, other = edges
    dist, foot, seg = _to_segments(pts, a, b)
    near = other[seg]
    runs: list[list] = []               # [the neighbour, its readings, their distances from the edge, their feet on it]
    for o in np.unique(near):
        of_edge = np.flatnonzero(near == o)
        # ONE RUN IS UNBROKEN: along the edge (its readings' places on the edge no more than TAPER_GAP spacings
        # apart - two thin ends of one edge are two runs, the sound middle between them keeps its size) and away
        # from it (from the edge inward as far as the readings go on without a break of THIN_LINK spacings - a thin
        # spot farther into the face is no part of the run, or one band would reach out to it)
        for part in _stretches(foot[of_edge], TAPER_GAP * spacing):
            m = of_edge[part]
            m = m[np.argsort(dist[m], kind="stable")]
            if len(m) < TAPER_MIN_READINGS or float(dist[m[0]]) > TAPER_START * spacing:
                continue
            gap = np.flatnonzero(np.diff(dist[m]) > THIN_LINK * spacing)
            if len(gap):
                m = m[:int(gap[0]) + 1]
            sel = other == o
            if len(m) < TAPER_MIN_READINGS or \
                    _along(foot[m], a[sel], b[sel], THIN_LINK * spacing) < TAPER_LONG * float(dist[m].max()):
                continue                # as wide as it is long: a thin spot beside the edge, not a run along it
            runs.append([int(o), m, dist[m], foot[m]])
            used[m] = True
    # THE RUN'S ENDS: a thin reading beside a run but nearer another edge of the face (the face's corner, where the
    # run's edge meets the next one) is part of that run - no farther from the run's edge than its farthest reading
    # and a sample spacing, its place on that edge within THIN_LINK spacings of the run's own. Left out, each end of
    # a taper kept a ball of its own
    for run in runs:
        left = np.flatnonzero(~used)
        if not len(left):
            break
        sel = other == run[0]
        d2, f2, _ = _to_segments(pts[left], a[sel], b[sel])
        beside = d2 <= float(run[2].max()) + spacing
        left, d2, f2 = left[beside], d2[beside], f2[beside]
        while len(left):                # (one joins, and the next is then beside it: until none joins)
            gap = np.linalg.norm(f2[:, None, :] - run[3][None], axis=2).min(axis=1)
            join = gap <= THIN_LINK * spacing
            if not join.any():
                break
            run[1], run[2], run[3] = np.r_[run[1], left[join]], np.r_[run[2], d2[join]], np.vstack([run[3], f2[join]])
            used[left[join]] = True
            left, d2, f2 = left[~join], d2[~join], f2[~join]
    out: list[dict] = []
    for o, m, d, f in runs:
        whole = float(np.linalg.norm(b[other == o] - a[other == o], axis=1).sum())
        along = min(_along(f, a[other == o], b[other == o], THIN_LINK * spacing), whole)
        bands = taper_bands(d, vals[m], spacing)
        if not bands_fit(d, vals[m], bands, TAPER_FIT):
            used[m] = False             # the wall does not thin towards this edge: no taper along it
            continue
        one = {"other": o, "length": along, "readings": int(len(m)), "bands": bands}
        if along < TAPER_EDGE_SHARE * whole:
            # a STRETCH of the edge only: the bands hold inside a ball round the stretch (its middle, out to its
            # farthest reading's place on the edge and a sample spacing more), never along the rest of the edge
            mid = 0.5 * (f.min(axis=0) + f.max(axis=0))
            one["within"] = (mid, float(np.linalg.norm(f - mid, axis=1).max()) + spacing)
        out.append(one)
    return out, used


#: PLAN-fea-43 (10 Dec): A THIN RUN WITH NO EDGE ALONG IT (a strip left between two holes, a blade's rounded end
#: with no edge on it, a groove's floor) is sized in BANDS ROUND ITS THINNEST PART, the same way a taper is sized in
#: bands along its edge: the readings within one band (TAPER_BAND_RATIO) of the run's thinnest are its core, every
#: other reading is as far from the core as it stands, and the bands are taper_bands on that distance - so the sizes
#: follow the lines of equal wall whatever the shape, never a ball per piece with a size of its own (a strip between
#: two holes came as 27 balls, 10 Dec). Each band is held inside balls round the core's points, RUN_PITCH of them to
#: a radius, so their edge reads as one line; a run of more than MAX_RUN_BALLS spaces them wider, never drops one
RUN_RULE = "PLAN-fea-43"
RUN_PITCH = 3.0
MAX_RUN_BALLS = 120


def _spread(p: np.ndarray, pitch: float) -> np.ndarray:
    """The points thinned out until none is within `pitch` of another (every point dropped is within `pitch` of one
    kept); in the order given."""
    keep: list[int] = []
    left = np.ones(len(p), dtype=bool)
    for i in range(len(p)):
        if left[i]:
            keep.append(i)
            left &= np.linalg.norm(p - p[i], axis=1) > pitch
    return p[keep]


def thin_run(p: np.ndarray, v: np.ndarray, spacing: float,
             face: tuple[np.ndarray, np.ndarray] | None = None) -> dict | None:
    """PLAN-fea-43: one group of thin readings (`p`, walls `v`) as bands round its thinnest part: {"readings": how
    many, "bands": [{"thickness": the thinnest wall read in the band or farther out, "reach": how far from the core
    the band holds, "radius": its balls' radius, "at": their centres}]}, thinnest first. None for a group of fewer
    than TAPER_MIN_READINGS readings (a spot), or one whose bands do not tell the walls (bands_fit) - read on every
    reading of the `face` (points, walls) the bands reach, thin or not, when it is given: the balls hold them all."""
    if len(p) < TAPER_MIN_READINGS:
        return None
    from scipy.spatial import cKDTree

    core = p[v <= TAPER_BAND_RATIO * float(v.min())]
    core = core[np.lexsort(core.T[::-1])]       # (an order of their own: the same balls however the readings came)
    d, _ = cKDTree(core).query(p)
    bands = taper_bands(d, v, spacing)
    # THE WALL MUST THIN TOWARDS THAT PART: each reading against the wall its band holds. Where the distance from
    # the thinnest part does not tell the wall (a long strip thin by different amounts along it), a band would hold
    # the thinnest wall far along the strip - these stay local spots, each at its own wall
    fd, fv = d, v
    if face is not None and len(face[0]):
        every, _ = cKDTree(core).query(face[0])
        inside = every <= float(bands[-1]["reach"])
        if int(inside.sum()) >= len(p):
            fd, fv = every[inside], np.asarray(face[1], float)[inside]
    if not bands_fit(fd, fv, bands, RUN_FIT):
        return None
    widen = 1.0
    for _ in range(40):
        out: list[dict] = []
        balls = 0
        for b in bands:
            reach = max(float(b["reach"]), spacing)
            pitch = widen * reach / RUN_PITCH
            # (the core's own points while they stand closer than the pitch asked; else spread out, and each ball
            # the pitch wider so every point within the band's reach of the core is still inside one)
            at = core if pitch <= spacing else _spread(core, pitch)
            out.append({"thickness": float(b["thickness"]), "reach": reach,
                        "radius": reach + (0.0 if pitch <= spacing else pitch), "at": at})
            balls += len(at)
        if balls <= MAX_RUN_BALLS:
            break
        widen *= 1.5
    return {"readings": int(len(p)), "bands": out}


def thin_spots(points: np.ndarray, readings: np.ndarray, median: float, *, spacing: float,
               edges: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None) -> dict | None:
    """A face thin only in places: {"wall": the wall the rest of the face agrees on, "spots": [{"at",
    "radius", "thickness"}], "tapers": taper_runs, "runs": [thin_run], "dropped": the thinnest spot past
    MAX_THIN_SPOTS or None} - the
    readings under VARY_SHARE of the median that run along an edge of the face (`edges`: face_edges) are tapers
    (PLAN-fea-42); the others are grouped, a group of TAPER_MIN_READINGS or more a run sized in bands round its
    thinnest part (PLAN-fea-43), a smaller one into spots, each with the centre and the radius that covers its readings
    (plus one sample spacing, the most the thin region can run past the last reading that saw it), and the thinnest
    reading in it. None when the rest of the face reads no agreed wall (then the whole face keeps its thinnest)."""
    thin = readings < VARY_SHARE * median
    rest = np.sort(readings[~thin])
    at = agreed_wall(rest)
    if at is None or not thin.any():
        return None
    pts, vals = points[thin], readings[thin]
    tapers, in_taper = taper_runs(pts, vals, edges, spacing)
    pts, vals = pts[~in_taper], vals[~in_taper]
    # single-link groups: readings within THIN_LINK sample spacings of each other
    parent = list(range(len(pts)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    link = THIN_LINK * spacing
    for a in range(len(pts)):
        near = np.flatnonzero(np.linalg.norm(pts[a + 1:] - pts[a], axis=1) <= link) + a + 1
        for b in near:
            ra, rb = root(a), root(int(b))
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for i in range(len(pts)):
        groups.setdefault(root(i), []).append(i)
    out = []
    runs = []
    for members in groups.values():
        run = thin_run(pts[members], vals[members], spacing, face=(points, readings))
        if run is not None:
            runs.append(run)            # PLAN-fea-43: bands round its thinnest part, no ball per piece
            continue
        for piece in _pieces(pts[members], THIN_PIECE * spacing):
            p, v = pts[members][piece], vals[members][piece]
            centre = p.mean(axis=0)
            radius = float(np.max(np.linalg.norm(p - centre, axis=1))) + THIN_PAD * spacing
            out.append({"at": centre, "radius": radius, "thickness": float(v.min())})
    out.sort(key=lambda r: (r["thickness"], tuple(r["at"])))
    # (a spot past the cap is never left unsaid: the thinnest of them goes with the record, and the plan holds the
    # face's own wall to it - PLAN-fea-42)
    dropped = float(out[MAX_THIN_SPOTS]["thickness"]) if len(out) > MAX_THIN_SPOTS else None
    runs.sort(key=lambda r: (r["bands"][0]["thickness"], tuple(r["bands"][0]["at"][0])))
    return {"wall": float(rest[at]), "spots": out[:MAX_THIN_SPOTS], "tapers": tapers, "runs": runs,
            "dropped": dropped}


#: PLAN-fea-38: A JUNCTION is where a thin member runs into a much thicker one - a blade into its shank, a web into a
#: boss, a rib into a block: two faces sharing an edge whose median walls differ by at least this ratio, the edge
#: smooth or a valley over most of its length (an outside corner is no load path turning). The load turns there, so
#: the stress peaks there; the plan refines it as it does a fillet
JUNCTION_RATIO = 2.0
#: ...an edge counts as an outside corner when more than this share of its length turns convex by SHARP_TURN_DEG
JUNCTION_CONVEX_SHARE = 0.5


def junctions(s: Surface, pairs: EdgePairs, walls: dict[int, tuple[float, float]]) -> list[dict]:
    """PLAN-fea-38: the junctions of the part - [{"thin": label, "thick": label, "wall": the thin face's wall,
    "median": its median wall, "thick_median": the thick face's, "length": the shared edge's length}], longest first.
    `walls`: label -> (wall, median wall) of every face with a wall reading."""
    la, lb = s.label[pairs.tri_a], s.label[pairs.tri_b]
    cross = la != lb
    if not cross.any():
        return []
    m = max(len(s.names), 1)
    lo, hi = np.minimum(la, lb)[cross], np.maximum(la, lb)[cross]
    key = lo.astype(np.int64) * m + hi
    seg = np.linalg.norm(s.xyz[pairs.verts[cross, 0]] - s.xyz[pairs.verts[cross, 1]], axis=1)
    convex = ~pairs.concave[cross] & (pairs.turn_deg[cross] > SHARP_TURN_DEG)
    out = []
    for k in np.unique(key):
        sel = key == k
        a, b = int(k // m), int(k % m)
        if a not in walls or b not in walls:
            continue
        length = float(seg[sel].sum())
        if length <= 0 or float(seg[sel][convex[sel]].sum()) > JUNCTION_CONVEX_SHARE * length:
            continue
        thin, thick = (a, b) if walls[a][1] <= walls[b][1] else (b, a)
        if walls[thick][1] < JUNCTION_RATIO * walls[thin][1]:
            continue
        out.append({"thin": thin, "thick": thick, "wall": float(walls[thin][0]), "median": float(walls[thin][1]),
                    "thick_median": float(walls[thick][1]), "length": length})
    out.sort(key=lambda j: (-j["length"], j["thin"], j["thick"]))
    return out


def _pieces(p: np.ndarray, limit: float) -> list[np.ndarray]:
    """PLAN-fea-37: the readings `p` cut into pieces whose readings all lie within `limit` of the piece's centre: split
    round its two farthest readings (the one farthest from the centre, and the one farthest from that), each reading
    to the nearer, until each piece is within it. Only distances decide, so the cut does not depend on how the part
    is turned or placed. Indices into `p`."""
    todo, out = [np.arange(len(p))], []
    while todo:
        idx = todo.pop()
        q = p[idx] - p[idx].mean(axis=0)
        far = np.linalg.norm(q, axis=1)
        if len(idx) <= 1 or float(far.max()) <= limit:
            out.append(idx)
            continue
        a = q[int(np.argmax(far))]
        b = q[int(np.argmax(np.linalg.norm(q - a, axis=1)))]
        low = np.linalg.norm(q - a, axis=1) <= np.linalg.norm(q - b, axis=1)
        if low.all() or not low.any():
            low = np.arange(len(idx)) < len(idx) // 2
        todo += [idx[~low], idx[low]]
    return out


# ---------------------------------------------------------------------- sharp inside corners ----
def sharp_corners(s: Surface, pairs: EdgePairs, *, turn_deg: float = SHARP_TURN_DEG) -> list[dict]:
    """Every run of valley edges between the same two faces that turn by at least `turn_deg`:
    the faces, the air-side angle (90 for a square inside corner, smaller is sharper), the length
    and a point at its middle."""
    # read off the edges themselves, not the face labels: a triangle file's smooth region can run
    # round a part-filleted edge, so both sides of its sharp stretch carry the same label
    sel = np.flatnonzero(pairs.concave & (pairs.turn_deg >= turn_deg) & ~touching(s, pairs))
    if not len(sel):
        return []
    la, lb = s.label[pairs.tri_a[sel]], s.label[pairs.tri_b[sel]]
    lo, hi = np.minimum(la, lb), np.maximum(la, lb)
    # runs: edges of one face pair that share a vertex
    parent = list(range(len(sel)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[tuple[int, int, int], int] = {}
    for i, e in enumerate(sel):
        for v in pairs.verts[e]:
            key = (int(lo[i]), int(hi[i]), int(v))
            if key in seen:
                parent[root(i)] = root(seen[key])
            else:
                seen[key] = i
    runs: dict[int, list[int]] = {}
    for i in range(len(sel)):
        runs.setdefault(root(i), []).append(i)
    out = []
    for members in runs.values():
        e = sel[members]
        a, b = s.xyz[pairs.verts[e, 0]], s.xyz[pairs.verts[e, 1]]
        length = np.linalg.norm(b - a, axis=1)
        total = float(length.sum())
        if total <= 0:
            continue
        mids = 0.5 * (a + b)
        centre = (mids * length[:, None]).sum(axis=0) / total
        at = mids[int(np.argmin(np.linalg.norm(mids - centre, axis=1)))]
        turn = float((pairs.turn_deg[e] * length).sum() / total)
        out.append({"labels": (int(lo[members[0]]), int(hi[members[0]])), "turn_deg": turn,
                    "angle_deg": 180.0 - turn, "length_mm": total, "at_mm": at})
    out.sort(key=lambda c: (c["angle_deg"], -c["length_mm"]))
    return out


#: TWO FACES BACK TO BACK: a shared edge whose faces turn by more than 180 - CONTACT_DEG degrees (their air-side
#: angle under CONTACT_DEG) is where two surfaces lie against each other - two bodies pressed together, a part
#: on its pin - never an inside corner: no part has a corner of 0 to 10 degrees, and the landing gear of 1 Nov
#: had 412 of them, every one where two of its parts touch. Its real corners began at 54 degrees.
CONTACT_DEG = 10.0


def touching(s: Surface, pairs: EdgePairs) -> np.ndarray:
    """Which shared edges are a CONTACT, not a corner: they join two different bodies (across_bodies), or
    their two faces lie back to back (CONTACT_DEG)."""
    return across_bodies(s, pairs) | (pairs.turn_deg > 180.0 - CONTACT_DEG)


def across_bodies(s: Surface, pairs: EdgePairs) -> np.ndarray:
    """Which shared edges join triangles of two DIFFERENT bodies (False everywhere when the bodies are not
    known). TWO BODIES TOUCHING ARE A CONTACT, NOT A CORNER (1 Nov): where a bolt's head sits on a lug, or a
    link on its pin, the welded tessellation shares the edge the two parts meet along, and its two faces -
    one of each part, lying back to back - read as a valley turning by nearly 180 degrees: a "0 degree
    inside corner" no single part has. An IGES landing gear of 20 bodies reported 570 such corners."""
    if s.body is None or not len(pairs.tri_a):
        return np.zeros(len(pairs.tri_a), dtype=bool)
    body = np.asarray(s.body)
    return body[s.label[pairs.tri_a]] != body[s.label[pairs.tri_b]]


def contacts(s: Surface, pairs: EdgePairs) -> list[dict]:
    """Where two surfaces touch along an edge of the welded surface (touching), one entry per pair of faces
    that do: the two faces (labels), their bodies (0-based, None when the bodies are not known), how long the
    shared edges are in all and a point on them. Longest first."""
    cross = np.flatnonzero(touching(s, pairs))
    if not len(cross):
        return []
    la, lb = s.label[pairs.tri_a[cross]], s.label[pairs.tri_b[cross]]
    lo, hi = np.minimum(la, lb), np.maximum(la, lb)
    a, b = s.xyz[pairs.verts[cross, 0]], s.xyz[pairs.verts[cross, 1]]
    length = np.linalg.norm(b - a, axis=1)
    mids = 0.5 * (a + b)
    body = np.asarray(s.body) if s.body is not None else None
    out = []
    for key in sorted({(int(x), int(y)) for x, y in zip(lo.tolist(), hi.tolist(), strict=True)}):
        m = (lo == key[0]) & (hi == key[1])
        centre = mids[m].mean(axis=0)
        at = mids[m][int(np.argmin(np.linalg.norm(mids[m] - centre, axis=1)))]
        out.append({"labels": list(key), "bodies": None if body is None else [int(body[key[0]]), int(body[key[1]])],
                    "length_mm": float(length[m].sum()), "at_mm": at})
    out.sort(key=lambda c: (-c["length_mm"], c["labels"]))
    return out


# --------------------------------------------------------------------------- round features ----
@dataclass
class Arc:
    """A round surface: a cylinder (radius about its axis) or a torus (radius of its tube, about a
    circle round its axis). `span_deg` is how far the curved arc goes round; `around_deg` how far a
    torus runs round its axis. Concave: the material is on the far side from the centre."""
    kind: str                         # "cylinder" | "torus"
    radius: float                     # mm
    span_deg: float
    concave: bool
    axis: np.ndarray
    centre: np.ndarray                # a point on the axis (cylinder: the middle of its length)
    labels: set[int] = field(default_factory=set)
    length: float = 0.0               # a cylinder's extent along its axis, mm
    around_deg: float = 0.0           # a torus's run round its axis
    major: float = 0.0                # a torus's distance from axis to tube centre, mm
    basis: str = "exact"              # "exact" (the CAD's own surface) | "fit" (fitted to triangles)
    at: np.ndarray | None = None      # a point on the surface, for the pin
    points: np.ndarray | None = None  # points on the surface: where a cylinder's arc actually runs


def _covered_deg(angles: np.ndarray) -> float:
    """How far round a set of directions goes: 360 less the widest empty gap between them."""
    if len(angles) < 2:
        return 0.0
    a = np.sort(np.mod(angles, 2 * math.pi))
    gaps = np.diff(np.concatenate([a, [a[0] + 2 * math.pi]]))
    widest = float(gaps.max())
    # A RING DRAWN IN FACETS is closed: its widest gap is just one more facet (a coarse STL's
    # 20-sided hole leaves 18 degrees between its sides, a notch's open side 180)
    steps = gaps[gaps > 1e-6]
    if widest <= math.radians(30.0) and widest <= 2.5 * float(np.median(steps)):
        return 360.0
    return float(np.degrees(2 * math.pi - widest))


def _frame(axis: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    helper = np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(axis, helper)
    e1 /= np.linalg.norm(e1)
    return e1, np.cross(axis, e1)


def _circle(x: np.ndarray, y: np.ndarray, w: np.ndarray) -> tuple[float, float, float, float] | None:
    """Weighted least-squares circle (Kasa): centre, radius and the rms distance off it."""
    A = np.column_stack([2 * x, 2 * y, np.ones_like(x)]) * np.sqrt(w)[:, None]
    rhs = (x * x + y * y) * np.sqrt(w)
    try:
        (cx, cy, c), *_ = np.linalg.lstsq(A, rhs, rcond=None)
    except np.linalg.LinAlgError:
        return None
    r2 = c + cx * cx + cy * cy
    if not np.isfinite(r2) or r2 <= 0:
        return None
    r = math.sqrt(r2)
    off = np.hypot(x - cx, y - cy) - r
    return float(cx), float(cy), r, float(np.sqrt(np.average(off * off, weights=w)))


def _fit_cylinder(p: np.ndarray, n: np.ndarray, w: np.ndarray) -> Arc | None:
    m = (n * w[:, None]).T @ n / w.sum()
    vals, vecs = np.linalg.eigh(m)
    if vals[0] > 0.01 or vals[1] < 1e-4:          # normals not all square to one axis / all one way
        return None
    axis = vecs[:, 0]
    e1, e2 = _frame(axis)
    x, y = p @ e1, p @ e2
    fit = _circle(x, y, w)
    if fit is None:
        return None
    cx, cy, r, rms = fit
    if rms > FIT_TOLERANCE * r:
        return None
    nx, ny = n @ e1, n @ e2
    concave = float(np.sum(w * (nx * (x - cx) + ny * (y - cy)))) < 0
    z = p @ axis
    centre = cx * e1 + cy * e2 + axis * 0.5 * (z.min() + z.max())
    return Arc(kind="cylinder", radius=r, span_deg=_covered_deg(np.arctan2(ny, nx)), concave=concave,
               axis=axis, centre=centre, length=float(z.max() - z.min()), basis="fit")


def _fit_revolution(p: np.ndarray, n: np.ndarray, w: np.ndarray, diag: float) -> Arc | None:
    """A surface of revolution: every normal line meets the axis (a linear fit in line
    coordinates), then the profile in the axis's half-plane is fitted with a circle (the tube)."""
    c0 = np.average(p, axis=0, weights=w)
    scale = float(np.sqrt(np.average(np.sum((p - c0) ** 2, axis=1), weights=w))) or 1.0
    q = (p - c0) / scale
    rows = np.hstack([np.cross(q, n), n]) * np.sqrt(w)[:, None]
    _u, sv, vt = np.linalg.svd(rows, full_matrices=False)
    if sv[-2] <= 0 or sv[-1] / sv[-2] > 0.2:      # no single axis (a sphere, a plane, noise)
        return None
    a, mom = vt[-1, :3], vt[-1, 3:]
    na = float(np.linalg.norm(a))
    if na < 1e-6:
        return None
    axis = a / na
    on_axis = c0 + scale * np.cross(a, mom) / (na * na)
    d = p - on_axis
    z = d @ axis
    radial = d - z[:, None] * axis
    rho = np.linalg.norm(radial, axis=1)
    if np.any(rho <= 0):
        return None
    ru = radial / rho[:, None]
    fit = _circle(rho, z, w)
    if fit is None:
        return None
    r0, z0, r, rms = fit
    if rms > FIT_TOLERANCE * r or r > 0.5 * diag:
        return None
    n_rho, n_z = np.einsum("ij,ij->i", n, ru), n @ axis
    concave = float(np.sum(w * (n_rho * (rho - r0) + n_z * (z - z0)))) < 0
    e1, e2 = _frame(axis)
    return Arc(kind="torus", radius=r, span_deg=_covered_deg(np.arctan2(n_z, n_rho)), concave=concave,
               axis=axis, centre=on_axis + axis * z0, major=r0,
               around_deg=_covered_deg(np.arctan2(d @ e2, d @ e1)), basis="fit")


def face_samples(s: Surface, tri_idx: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One CAD face's tessellation as fit samples: its vertices (which lie ON the surface, where a
    triangle's centre sits inside a curve by the chord's sag), each with the area-weighted normal
    of its triangles in the face."""
    t = s.tris[tri_idx]
    verts, inv = np.unique(t.ravel(), return_inverse=True)
    nsum = np.zeros((len(verts), 3))
    w = np.zeros(len(verts))
    a = np.repeat(s.areas[tri_idx], 3)
    np.add.at(nsum, inv, np.repeat(s.normals[tri_idx], 3, axis=0) * a[:, None])
    np.add.at(w, inv, a / 3.0)
    return s.xyz[verts], _unit_rows(nsum), w


def patch_samples(s: Surface, pairs: EdgePairs, edges: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A triangle file's curved stretch as fit samples: the ends of the edges where the surface
    bends (curved_patches), each with the mean normal across its bends. A flat's big border
    triangle, taken into the stretch along with a fillet, adds its edge on the fillet and nothing
    from far across the flat."""
    v = pairs.verts[edges]
    n = _unit_rows(s.normals[pairs.tri_a[edges]] + s.normals[pairs.tri_b[edges]])
    length = np.linalg.norm(s.xyz[v[:, 1]] - s.xyz[v[:, 0]], axis=1)
    verts, inv = np.unique(v.ravel(), return_inverse=True)
    nsum = np.zeros((len(verts), 3))
    w = np.zeros(len(verts))
    np.add.at(nsum, inv, np.repeat(n * length[:, None], 2, axis=0))
    np.add.at(w, inv, np.repeat(length / 2.0, 2))
    return s.xyz[verts], _unit_rows(nsum), w


def _unit_rows(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=1), 1e-300)[:, None]


def fit_round(p: np.ndarray, n: np.ndarray, w: np.ndarray, diag: float) -> Arc | None:
    """A cylinder or a torus fitted to surface samples (points, unit normals, weights), or None when
    they are neither (flat, free-form, too few). Fitted twice: samples far off the first fit (where
    a stretch runs on into a neighbouring face) are set aside for the second."""
    if len(p) < 6 or w.sum() <= 0:
        return None
    mean = np.average(n, axis=0, weights=w)
    if np.linalg.norm(mean) > 1e-9:
        spread = np.degrees(np.arccos(np.clip(n @ (mean / np.linalg.norm(mean)), -1.0, 1.0)))
        if float(spread.max()) < 2.0:
            return None                            # flat
    keep = np.ones(len(p), dtype=bool)
    arc = None
    for _ in range(2):
        arc = _fit_cylinder(p[keep], n[keep], w[keep]) or _fit_revolution(p[keep], n[keep], w[keep], diag)
        if arc is None:
            return None
        off = _off(arc, p)
        cut = max(3.0 * float(np.median(off)), 0.02 * arc.radius)
        nxt = off <= cut
        if nxt.sum() < 6 or np.array_equal(nxt, keep):
            break
        keep = nxt
    assert arc is not None
    arc.at = _nearest(p[keep], w[keep])
    arc.points = p[keep]
    return arc


def _off(arc: Arc, p: np.ndarray) -> np.ndarray:
    d = p - arc.centre
    z = d @ arc.axis
    rho = np.linalg.norm(d - z[:, None] * arc.axis, axis=1)
    if arc.kind == "cylinder":
        return np.abs(rho - arc.radius)
    return np.abs(np.hypot(rho - arc.major, z) - arc.radius)


def _nearest(c: np.ndarray, w: np.ndarray) -> np.ndarray:
    mid = np.average(c, axis=0, weights=w) if w.sum() > 0 else c.mean(axis=0)
    return c[int(np.argmin(np.linalg.norm(c - mid, axis=1)))]


def merge_coaxial(arcs: list[Arc]) -> list[Arc]:
    """Cylinders of one radius on one axis are one feature: a hole a CAD system drew as two half
    cylinders goes all the way round. The merged arc is the angle their points actually cover
    round the axis, so a fillet split lengthwise into two pieces stays a 90 degree fillet."""
    out: list[Arc] = []
    for arc in sorted(arcs, key=lambda a: (a.kind, a.radius)):
        twin = None
        if arc.kind == "cylinder":
            for o in out:
                if o.kind != "cylinder" or abs(o.radius - arc.radius) > 0.01 * arc.radius:
                    continue
                if abs(float(o.axis @ arc.axis)) < 0.999 or o.concave != arc.concave:
                    continue
                d = arc.centre - o.centre
                if np.linalg.norm(d - (d @ o.axis) * o.axis) > 0.01 * arc.radius + 1e-9:
                    continue
                if abs(float(d @ o.axis)) > 0.5 * (o.length + arc.length) + 0.01 * arc.radius:
                    continue
                twin = o
                break
        if twin is None:
            out.append(arc)
            continue
        z = [s * 0.5 * twin.length for s in (-1, 1)]
        z += [float((arc.centre - twin.centre) @ twin.axis) + s * 0.5 * arc.length for s in (-1, 1)]
        lo, hi = min(z), max(z)
        twin.centre = twin.centre + twin.axis * 0.5 * (lo + hi)
        twin.length = float(hi - lo)
        if twin.points is not None and arc.points is not None:
            pts = np.vstack([twin.points, arc.points])
            e1, e2 = _frame(twin.axis)
            rel = pts - twin.centre
            twin.points = pts
            twin.span_deg = max(twin.span_deg, arc.span_deg, _covered_deg(np.arctan2(rel @ e2, rel @ e1)))
        else:                         # no points to read the cover from: the arcs side by side
            twin.span_deg = min(360.0, twin.span_deg + arc.span_deg)
        twin.labels |= arc.labels
        if arc.basis == "fit":
            twin.basis = "fit"
    return out


#: A BORE, NOT A HOLE (PLAN-fea-4, 27 Oct): a concave cylinder that shares its axis with a convex cylinder of
#: the same part, wider than it, ALL THE WAY ROUND (BORE_OUTER_SPAN_DEG), over at least BORE_OVERLAP of the
#: hole's own length, and at least BORE_LENGTH_WALLS times as long as the wall between them, is the inside of a
#: tube, a sleeve or a hollow shaft - the part's main wall, not a hole cut through a wall. A lug's hole beside
#: its half-round end, an eye, a washer's or a ring's hole - short against their wall - stay holes. The wall rule sizes it (PLAN-fea-3); a stress raiser where something meets or crosses it
#: is that feature's own zone. A tube's 533 mm bore sized as a hole (3 elements through its 1.2 mm wall along
#: its whole length) was 2.6M of job bf863215's 3.9M elements; a 0.5 mm-walled cryostat liner's, 158M.
BORE_OUTER_SPAN_DEG = HOLE_SPAN_DEG
BORE_OVERLAP = 0.5
BORE_LENGTH_WALLS = 5.0
#: the two axes are one within this share of the bore's radius (and to within about 1.5 degrees)
BORE_AXIS_SHARE = 0.01
BORE_AXIS_COS = 0.9997


def is_bore(hole: Arc, arcs: list[Arc]) -> Arc | None:
    """The convex cylinder `hole` is the bore of (see BORE_*), or None: it is a hole."""
    if hole.kind != "cylinder" or not hole.concave or hole.length <= 0:
        return None
    for o in arcs:
        if o is hole or o.kind != "cylinder" or o.concave or o.radius <= hole.radius:
            continue
        if o.span_deg < BORE_OUTER_SPAN_DEG or abs(float(o.axis @ hole.axis)) < BORE_AXIS_COS:
            continue
        d = o.centre - hole.centre
        if np.linalg.norm(d - (d @ hole.axis) * hole.axis) > BORE_AXIS_SHARE * hole.radius + 1e-9:
            continue
        t = float(d @ hole.axis)
        lo = max(-0.5 * hole.length, t - 0.5 * o.length)
        hi = min(0.5 * hole.length, t + 0.5 * o.length)
        if hi - lo >= BORE_OVERLAP * hole.length and hole.length >= BORE_LENGTH_WALLS * (o.radius - hole.radius):
            return o
    return None


#: A COLLAR IS A HOLE, NOT A BORE (PLAN-fea-n, collar): a "bore" shorter than COLLAR_LENGTH_RADII of its own radius, in a body
#: reaching at least COLLAR_BODY_DIAMETERS of its outer cylinder's diameter across its axis, is the turned-up or
#: turned-down collar of a hole through a wider wall (a flanged hole in a pressed pan) - a stress raiser like any hole
#: through the sheet, never the part's main wall. A tube, a sleeve or a ring is as wide as its outer cylinder, and a
#: tube's bore is long against its radius: both stay bores. A pressed pan's three 80 mm flanged holes (8.25 mm collars
#: of a 1.5 mm sheet, the pan 530 mm across) read as bores and the card said "Holes 4" (s05, 3 Dec).
COLLAR_LENGTH_RADII = 1.0
COLLAR_BODY_DIAMETERS = 2.0


def is_collar(hole: Arc, outer: Arc, across: float) -> bool:
    """Whether the bore `hole` (with its outer cylinder `outer`, is_bore) is a hole's collar (see COLLAR_*): `across`
    is its body's extent across the hole's axis (body_extent)."""
    if hole.length <= 0 or outer.radius <= 0:
        return False
    return (hole.length < COLLAR_LENGTH_RADII * hole.radius
            and float(across) >= COLLAR_BODY_DIAMETERS * 2.0 * outer.radius)


#: A SLOT IS ONE HOLE (PLAN-fea-n, slot): a hole is any closed loop through a wall, whatever its shape. A slot (an obround)
#: is drawn as two half-cylinder ends joined by flat sides, so each end reads as a NOTCH (a concave arc of 150 to 355
#: degrees). Two such ends of one radius (within SLOT_RADIUS_SHARE), on parallel axes (SLOT_AXIS_COS) at the same
#: place along them, each OPEN TOWARD THE OTHER - the middle of each arc's points lies on its far side from the other
#: end's axis (SLOT_FACING_COS) - are the two ends of one slot: one hole. Two notches bitten into a part's opposite
#: edges face each other with their arcs (their points lie toward each other), and notches side by side along one edge
#: open the same way: neither is a slot. An L bracket's three slots read as six notches and its holes as 2, not 5 (s06).
SLOT_RADIUS_SHARE = 0.01
SLOT_AXIS_COS = 0.999
SLOT_FACING_COS = 0.9
SLOT_END_SPAN_DEG = (150.0, 210.0)


def _open_side(arc: Arc) -> np.ndarray | None:
    """The unit direction from an arc's axis to the middle of its points, square to the axis; None without points."""
    if arc.points is None or not len(arc.points):
        return None
    rel = np.asarray(arc.points, dtype=float) - arc.centre
    rel = rel - np.outer(rel @ arc.axis, arc.axis)
    m = rel.mean(axis=0)
    n = float(np.linalg.norm(m))
    return m / n if n > 1e-12 else None


def slot_pairs(arcs: list[Arc]) -> list[tuple[Arc, Arc]]:
    """The pairs of concave arcs that are the two ends of one slot (see SLOT_*), nearest pairs first, each arc in at
    most one pair. Deterministic."""
    ends = [a for a in arcs if a.kind == "cylinder" and a.concave and a.length > 0
            and SLOT_END_SPAN_DEG[0] <= a.span_deg <= SLOT_END_SPAN_DEG[1]]
    sides = {id(a): _open_side(a) for a in ends}
    cands: list[tuple[float, int, int]] = []
    for i, a in enumerate(ends):
        for j in range(i + 1, len(ends)):
            b = ends[j]
            if abs(a.radius - b.radius) > SLOT_RADIUS_SHARE * max(a.radius, b.radius):
                continue
            if abs(float(a.axis @ b.axis)) < SLOT_AXIS_COS:
                continue
            d = b.centre - a.centre
            along = float(d @ a.axis)
            if abs(along) > 0.5 * max(a.length, b.length) + SLOT_RADIUS_SHARE * a.radius:
                continue                    # not at the same place along their axes
            across = d - along * a.axis
            gap = float(np.linalg.norm(across))
            if gap <= SLOT_RADIUS_SHARE * a.radius:
                continue                    # one axis: a hole drawn in halves (merge_coaxial's)
            u = across / gap
            sa, sb = sides[id(a)], sides[id(b)]
            if sa is None or sb is None:
                continue
            # each end's arc lies on its far side from the other end: a's points away from b, b's away from a
            if float(sa @ -u) < SLOT_FACING_COS or float(sb @ u) < SLOT_FACING_COS:
                continue
            cands.append((gap, i, j))
    used: set[int] = set()
    out: list[tuple[Arc, Arc]] = []
    for _gap, i, j in sorted(cands):
        if i in used or j in used:
            continue
        used.update((i, j))
        out.append((ends[i], ends[j]))
    return out


#: A CHANNEL, NOT A HOLE (PLAN-fea-4): a concave cylinder that runs at least CHANNEL_RUN of its body's whole
#: length along its own axis, in a body at least CHANNEL_ELONGATION times as long along that axis as it is
#: across it, is part of the section of a bar, an extrusion or a drilled shaft - every cross-section along the
#: body has it, so the load the body carries along its length runs past it, not round it. It is sized as the
#: wall it leaves (PLAN-fea-3), like a bore. A hole across a body (a plate's, a link's pin hole) or a short
#: one along it stays a hole. A 10 mm slotted extrusion's 2.5 mm centre channel, 1.5 m long, sized as a hole
#: (3 elements through its 0.25 mm wall along the whole length) was 87% of a 57M plan.
CHANNEL_RUN = 0.9
CHANNEL_ELONGATION = 5.0


def body_extent(xyz: np.ndarray, axis: np.ndarray) -> tuple[float, float]:
    """(how long a body's points run along `axis`, how far they spread across it at most)."""
    a = np.asarray(axis, dtype=float)
    a = a / max(float(np.linalg.norm(a)), 1e-300)
    e1, e2 = _frame(a)
    along = xyz @ a
    return float(along.max() - along.min()), float(max(np.ptp(xyz @ e1), np.ptp(xyz @ e2)))


def is_channel(hole: Arc, along: float, across: float) -> bool:
    """`hole` (a concave cylinder) runs the length of a long body (see CHANNEL_*): `along` and `across` are the
    body's extents along the hole's axis and across it (body_extent)."""
    if hole.kind != "cylinder" or not hole.concave or hole.length <= 0 or along <= 0:
        return False
    return hole.length >= CHANNEL_RUN * along and along >= CHANNEL_ELONGATION * across


#: RAISED OR SUNK DETAIL (PLAN-fea-12): faces standing off a flat face by no more than RELIEF_SHARE of their
#: body's diagonal - lettering, a logo, a shallow texture - on ONE side of it (raised above it, or sunk into
#: it), touching nothing but that face (and its own faces), are relief: shape only, carrying no load of their
#: own. Their walls, corners, fillets and rounds get no zone; one zone, as fine as the relief is high, keeps
#: their shape. The share is the edge-break share (PLAN-fea-12's ROUND_MICRO): a 15 mm printer part's 0.05 mm
#: lettering asked for 0.016 mm corners and walls of 2 elements through 0.06 mm strokes, 24.9M elements
#: (6.6 times the part without it). A chamfer or a fillet at a face's edge touches the next wall, and a thin
#: sheet's other side faces away from it, so neither is relief.
RELIEF_SHARE = 1e-3
#: a face is flat when its points lie within this share of the part's diagonal of one plane
FLAT_SHARE = 1e-6
#: two flat faces are one plane when their normals agree to this cosine (and their planes to FLAT_SHARE)
PLANE_COS = 0.9999


def _by_label(s: Surface) -> list[np.ndarray]:
    """Each label's triangles (indices into s.tris)."""
    order = np.argsort(s.label, kind="stable")
    cuts = np.searchsorted(s.label[order], np.arange(len(s.names) + 1))
    return [order[cuts[k]:cuts[k + 1]] for k in range(len(s.names))]


def relief_groups(s: Surface, pairs: EdgePairs) -> list[dict]:
    """The relief on the surface (see RELIEF_SHARE): [{"labels": set, "parent": label, "height": mm,
    "raised": bool}], each group the faces of one connected piece of relief on one flat face."""
    n = len(s.names)
    tris_of = _by_label(s)
    verts = [np.unique(s.tris[t]) for t in tris_of]
    area = np.array([float(s.areas[t].sum()) for t in tris_of])
    nbrs: list[set[int]] = [set() for _ in range(n)]
    open_label = np.zeros(n, dtype=bool)
    if s.adjacency is not None:
        # WHAT TOUCHES WHAT, read on the CAD's own edges: exact, whatever the tessellation left unwelded
        for a, b in s.adjacency:
            nbrs[a].add(b)
            nbrs[b].add(a)
    else:
        la, lb = s.label[pairs.tri_a], s.label[pairs.tri_b]
        cross = la != lb
        for a, b in set(zip(la[cross].tolist(), lb[cross].tolist(), strict=True)):
            nbrs[a].add(b)
            nbrs[b].add(a)
        # A TRIANGLE FILE'S FACE WITH AN EDGE NOT SHARED BY EXACTLY TWO TRIANGLES (open, or where touching bodies
        # were welded together) has neighbours the pairs cannot see: never relief - what it touches is unknown
        half = np.sort(np.vstack([s.tris[:, [0, 1]], s.tris[:, [1, 2]], s.tris[:, [2, 0]]]), axis=1)
        _u, inv, cnt = np.unique(half, axis=0, return_inverse=True, return_counts=True)
        odd = cnt[np.asarray(inv).ravel()] != 2
        open_label[np.unique(np.tile(s.label, 3)[odd])] = True
    # each body's diagonal (the CAD's solids; a triangle file's welded pieces)
    if s.body is not None and len(s.body) == n:
        body = np.asarray(s.body, dtype=np.int64)
    else:
        comp = components(len(s.tris), pairs.tri_a, pairs.tri_b)
        body = np.zeros(n, dtype=np.int64)
        body[s.label] = comp
    diag: dict[int, float] = {}
    for b in np.unique(body).tolist():
        ks = [k for k in np.flatnonzero(body == b).tolist() if len(verts[k])]
        vs = np.unique(np.concatenate([verts[k] for k in ks])) if ks else np.zeros(0, dtype=np.int64)
        diag[b] = float(np.linalg.norm(np.ptp(s.xyz[vs], axis=0))) if len(vs) else 0.0
    # the flat faces: their outward normal and plane
    tol = FLAT_SHARE * s.diag
    plane: dict[int, tuple[np.ndarray, float]] = {}
    for k in range(n):
        t = tris_of[k]
        if not len(t):
            continue
        nrm = (s.normals[t] * s.areas[t, None]).sum(axis=0)
        ln = float(np.linalg.norm(nrm))
        if ln <= 0:
            continue
        nrm = nrm / ln
        off = float(s.centroids[t[0]] @ nrm)
        if float(np.abs(s.xyz[verts[k]] @ nrm - off).max()) <= tol:
            plane[k] = (nrm, off)
    taken: set[int] = set()
    parented: set[int] = set()
    out: list[dict] = []
    for f in sorted(plane, key=lambda k: -area[k]):
        if f in parented or f in taken:
            continue
        nf, of = plane[f]
        h_max = RELIEF_SHARE * diag[int(body[f])]
        # the parent: this flat face and every flat face of its body in the same plane that touches it
        parent, stack = {f}, [f]
        while stack:
            for x in nbrs[stack.pop()]:
                if x not in parent and x in plane and body[x] == body[f] and float(plane[x][0] @ nf) >= PLANE_COS                         and abs(plane[x][1] - of) <= tol:
                    parent.add(x)
                    stack.append(x)
        parented |= parent
        if h_max <= tol:
            continue
        # every face of the body lying within h_max of the plane, on one side of it (a flat one facing the
        # same way as the parent, never away: that is a thin sheet's other side), reached from the parent
        side: dict[int, float] = {}
        seen: set[int] = set(parent)
        frontier = [g for p in parent for g in nbrs[p]]
        while frontier:
            g = frontier.pop()
            if g in seen:
                continue
            seen.add(g)
            if body[g] != body[f] or g in taken or not len(verts[g]) or open_label[g]:
                continue
            if g in plane and float(plane[g][0] @ nf) <= -PLANE_COS:
                continue
            d = s.xyz[verts[g]] @ nf - of
            lo, hi = float(d.min()), float(d.max())
            if hi > h_max or lo < -h_max or (lo < -tol and hi > tol):
                continue
            side[g] = hi if hi > tol else lo
            frontier.extend(x for x in nbrs[g] if x not in seen)
        # its connected pieces, each kept only when it touches nothing but itself and the parent
        left = set(side)
        while left:
            seed = left.pop()
            piece, stack = {seed}, [seed]
            while stack:
                for x in nbrs[stack.pop()]:
                    if x in left:
                        left.discard(x)
                        piece.add(x)
                        stack.append(x)
            if any(x not in piece and x not in parent for g in piece for x in nbrs[g]):
                continue
            hs = [side[g] for g in piece]
            height = max(abs(v) for v in hs)
            if height <= tol:
                continue
            out.append({"labels": piece, "parent": f, "height": height, "raised": max(hs) > 0})
            taken |= piece
    return out


def kind_of(arc: Arc, diag: float | None = None) -> tuple[str, str] | None:
    """(hot-spot type, shape word) for a concave round, None for a convex one - and None for a
    gently curved face that is no blend: a "fillet" whose radius is more than FILLET_MAX_SHARE of
    the part's diagonal (diag, in the surface's unit) is the part's own shape, not a stress raiser
    (a turbine blade's concave side read "Fillet, radius 205 mm", 22 Oct)."""
    if not arc.concave:
        return None
    if arc.kind == "cylinder" and arc.span_deg >= HOLE_SPAN_DEG:
        return HOLE, "hole"
    if arc.span_deg >= NOTCH_SPAN_DEG:
        groove = arc.kind == "torus" and arc.around_deg >= HOLE_SPAN_DEG
        return NOTCH, "groove" if groove else "notch"
    if diag and arc.radius > FILLET_MAX_SHARE * float(diag):
        return None
    return FILLET, "fillet"


# ----------------------------------------------------------------- triangle-file regions ----
def smooth_regions(s_tris: np.ndarray, pairs: EdgePairs, m: int) -> np.ndarray:
    """A triangle file's faces: triangles joined across every edge that turns by less than
    SMOOTH_TURN_DEG. Region numbers follow the triangles' own order, so a file reads the same twice."""
    join = pairs.turn_deg < SMOOTH_TURN_DEG
    return components(m, pairs.tri_a[join], pairs.tri_b[join])


def curved_patches(s: Surface, pairs: EdgePairs) -> list[tuple[np.ndarray, np.ndarray]]:
    """A triangle file's curved stretches, as (their triangles, their bending edges): triangles
    joined across edges that turn a little (more than a flat, less than a corner), and across the
    flat diagonals of those triangles - but never across a plane's own inside, so a fillet does
    not flood into the faces it blends, nor between triangles that bend unalike
    (CURVATURE_RATIO), so it does not run on into a tangent shaft either."""
    m = len(s.tris)
    curved = (pairs.turn_deg >= FLAT_TURN_DEG) & (pairs.turn_deg < SMOOTH_TURN_DEG)
    # how sharply each triangle bends: the turn across its bending edges over the distance between
    # the two triangles' centres, square to the edge
    ia, ib = pairs.tri_a[curved], pairs.tri_b[curved]
    e = s.xyz[pairs.verts[curved, 1]] - s.xyz[pairs.verts[curved, 0]]
    e = e / np.maximum(np.linalg.norm(e, axis=1), 1e-300)[:, None]
    gap = s.centroids[ib] - s.centroids[ia]
    across = np.linalg.norm(gap - np.einsum("ij,ij->i", gap, e)[:, None] * e, axis=1)
    bend = np.radians(pairs.turn_deg[curved]) / np.maximum(across, 1e-300)
    kappa = np.zeros(m)
    np.maximum.at(kappa, ia, bend)
    np.maximum.at(kappa, ib, bend)
    touching = kappa > 0
    ka, kb = kappa[pairs.tri_a], kappa[pairs.tri_b]
    alike = touching[pairs.tri_a] & touching[pairs.tri_b] & \
        (np.maximum(ka, kb) <= CURVATURE_RATIO * np.minimum(ka, kb))
    flat_inside = pairs.turn_deg < FLAT_TURN_DEG
    join = (curved | flat_inside) & alike
    comp = components(m, pairs.tri_a[join], pairs.tri_b[join])
    tris = np.flatnonzero(touching)
    bends = np.flatnonzero(curved & alike)
    t_groups = _groups(comp[tris], tris)
    e_groups = _groups(comp[pairs.tri_a[bends]], bends)
    return [(t_groups[c], e_groups[c]) for c in sorted(e_groups) if len(e_groups[c]) >= 3]


def _groups(keys: np.ndarray, values: np.ndarray) -> dict[int, np.ndarray]:
    order = np.argsort(keys, kind="stable")
    k, v = keys[order], values[order]
    cuts = np.flatnonzero(np.diff(k)) + 1
    return {int(chunk_k[0]): chunk_v for chunk_k, chunk_v in zip(np.split(k, cuts), np.split(v, cuts), strict=True)
            if len(chunk_k)}


def components(m: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(m, m))
    _n, comp = connected_components(g, directed=False)
    # renumber by first appearance, so the numbering follows the triangles' order
    _u, first = np.unique(comp, return_index=True)
    rank = np.empty(len(first), dtype=np.int64)
    rank[np.argsort(first)] = np.arange(len(first))
    return rank[comp]


def nesting_depth(xyz: np.ndarray, tris: np.ndarray, comp: np.ndarray) -> np.ndarray:
    """For each piece (comp: a piece number per triangle), how many other pieces enclose it: 0 for
    an outer skin, 1 for a sealed cavity's wall inside it, 2 for an island in that cavity. Read by
    the parity of a ray from one of its points through each piece whose box holds it."""
    n = int(comp.max()) + 1 if len(comp) else 0
    depth = np.zeros(n, dtype=np.int64)
    if n < 2:
        return depth
    pts = xyz[tris]                                          # (m, 3, 3)
    lo = np.full((n, 3), np.inf)
    hi = np.full((n, 3), -np.inf)
    np.minimum.at(lo, comp, pts.min(axis=1))
    np.maximum.at(hi, comp, pts.max(axis=1))
    first = np.zeros(n, dtype=np.int64)
    first[comp[::-1]] = np.arange(len(comp))[::-1]
    d = np.array([0.3119, 0.5741, 0.7570])
    d /= np.linalg.norm(d)
    # EACH PIECE'S TRIANGLES ONCE (1 Nov): the test below used to pick piece j's triangles out of the whole
    # surface for every pair (i, j) - a 2.8 MB elbow STL of many loose pieces spent over 30 minutes here.
    # The same triangles, in the same order (a stable sort), so every count - and the depth - is the same.
    # And a triangle the ray cannot reach is not tested: seen along the ray, the point must lie in the
    # triangle's shadow, so only triangles whose shadow's box (padded far past rounding) holds it are.
    order = np.argsort(comp, kind="stable")
    starts = np.searchsorted(comp[order], np.arange(n + 1))
    e1 = np.cross(d, [1.0, 0.0, 0.0])
    e1 /= np.linalg.norm(e1)
    plane = np.stack([e1, np.cross(d, e1)], axis=1)          # (3, 2): the view along the ray
    pad = 1e-9 * (float(np.abs(xyz).max()) + float(np.linalg.norm(xyz.max(axis=0) - xyz.min(axis=0))) + 1e-300)
    shadows: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    def shadow(j: int) -> tuple[np.ndarray, np.ndarray]:
        if j not in shadows:
            flat = pts[order[starts[j]:starts[j + 1]]] @ plane    # (k, 3, 2)
            shadows[j] = (flat.min(axis=1) - pad, flat.max(axis=1) + pad)
        return shadows[j]

    for i in range(n):
        o = xyz[tris[first[i], 0]]
        seen = o @ plane
        holds = np.flatnonzero(np.all(lo[i] >= lo, axis=1) & np.all(hi[i] <= hi, axis=1))
        for j in holds.tolist():
            if j == i:
                continue
            smin, smax = shadow(j)
            under = np.flatnonzero(np.all(smin <= seen, axis=1) & np.all(smax >= seen, axis=1))
            tj = pts[order[starts[j]:starts[j + 1]][under]]
            a, e1, e2 = tj[:, 0], tj[:, 1] - tj[:, 0], tj[:, 2] - tj[:, 0]
            p = np.cross(d, e2)
            det = np.einsum("ij,ij->i", p, e1)
            ok = np.abs(det) > 1e-14
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            tv = o - a
            u = np.einsum("ij,ij->i", tv, p) * inv
            q = np.cross(tv, e1)
            v = (q @ d) * inv
            t = np.einsum("ij,ij->i", e2, q) * inv
            if int(np.count_nonzero(ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0))) % 2 == 1:
                depth[i] += 1
    return depth


def bodies_of(tris: np.ndarray, pairs: EdgePairs) -> int:
    """How many separate pieces the triangles make (joined across shared edges)."""
    if not len(tris):
        return 0
    return int(components(len(tris), pairs.tri_a, pairs.tri_b).max() + 1)


__all__ = ["BORE_AXIS_COS", "BORE_AXIS_SHARE", "BORE_LENGTH_WALLS", "BORE_OUTER_SPAN_DEG", "BORE_OVERLAP", "is_bore",
           "FILLET", "HOLE", "HOLE_SPAN_DEG", "MAX_HOT_SPOTS", "NOTCH", "NOTCH_SPAN_DEG", "SHARP_CORNER",
           "SHARP_TURN_DEG", "SMOOTH_TURN_DEG", "THICKNESS_RAYS", "VARY_SHARE", "thin_spots", "Arc", "EdgePairs", "Surface",
           "agreed_wall", "bodies_of", "components", "wall_reach", "curved_patches", "edge_pairs", "face_samples", "fit_round", "kind_of", "merge_coaxial", "nesting_depth", "patch_samples",
           "sharp_corners", "smooth_regions", "wall_thickness"]
