# Responsibility: Read a plate-like solid body as a 2.5D PRISM STACK - the sweep axis (the normal of its largest flat
# face), the levels its flat faces sit at, each slab between two levels with its cross-section, and the ARRANGEMENT:
# every slab's section laid on the first level and cut against the others, so each cell of it is either wholly in
# or wholly out of every slab. Both the swept hex mesh (engines/plate_sweep.py) and the projected plate shell
# (engines/model_deck.py) are built on it, so a cell's column is the same material in both.
# Boundaries: pure OpenCASCADE reading and boolean work on one body; it meshes nothing and writes only the
# arrangement B-rep it is asked for.
# Collaborates with: engines/plate_sweep.py (the hex sweep and the plate shell), engines/bolt_joints.py (the holes it
# reads are the same cylinders), cad/midsurface.py (its face map and compound helpers).
"""THE PRISM READING OF A PLATE.

A milled plate is a 2.5D body: every face is either flat and square to one axis (a floor, a rib top, the plate's two
skins) or runs along that axis (pocket walls, their milled corner radii, through-holes). Such a body is a stack of
prisms: between two consecutive levels its material is one cross-section swept straight. The reading:

- AXIS: the normal of the body's largest flat face; the two in-plane axes follow the global axes when they can.
- CROSS HOLES: a hole whose axis lies across the sweep axis (a tapped blind hole in a plate's edge) cannot be swept.
  It is filled for the sweep, its volume kept (`filled_mm3`), and it is kept in `cross_holes` for the bolt reading.
- LEVELS and SLABS: the levels of the flat faces square to the axis; each slab is the body between two of them, and
  it is PRISMATIC when its volume is its section's area times its height (and every face of it is flat on a level or
  runs along the axis). A slab that is not is named in `not_prismatic` with why.
- ARRANGEMENT: every prismatic slab's section moved to the first level and cut against each other (OpenCASCADE's
  general fuse): its faces (cells) share their edges, and `occupied[c, s]` says whether cell c is material in slab s.
  Sum over cells of area x occupied height is the body's volume: checked (`volume_check`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: a face runs along the axis when every sampled normal is within this of square to it (sin of the angle)
ALONG_TOL = 1e-4
#: levels closer than this share of the body's diagonal are one level
LEVEL_TOL = 1e-6
#: a slab is prismatic when its volume and its section's area x height agree to this share
PRISM_TOL = 1e-5
#: a hole across the axis is filled when its radius is under this share of the plate's height
CROSS_HOLE_SHARE = 0.75


@dataclass
class Hole:
    """A round hole of a body: a concave cylinder face. Millimetres, global coordinates."""
    centre: np.ndarray            # (3,) the axis point at the middle of the face's extent along the axis
    axis: np.ndarray              # (3,) unit
    radius: float
    length: float                 # its extent along the axis
    ends: tuple[float, float]     # the axis parameters of its two ends, from `centre`
    face: int                     # its face index in the body's face map (0-based)
    through: bool = False         # along the sweep axis, the plate's whole height


@dataclass
class Slab:
    lo: float
    hi: float
    prismatic: bool
    area: float
    volume: float
    why: str = ""
    section: object = None        # the section faces on the slab's own lower level (TopoDS compound)


@dataclass
class Prism:
    """The reading of one body. Lengths in millimetres; levels along `axis` from `origin`."""
    axis: np.ndarray
    e1: np.ndarray
    e2: np.ndarray
    origin: np.ndarray
    levels: list[float]
    slabs: list[Slab]
    cells: list = field(default_factory=list)              # TopoDS_Face on the first level
    cell_points: np.ndarray | None = None                   # (c, 3) a point inside each cell
    cell_areas: np.ndarray | None = None                    # (c,)
    occupied: np.ndarray | None = None                      # (c, s) bool
    holes: list[Hole] = field(default_factory=list)          # through the plate, along the axis
    cross_holes: list[Hole] = field(default_factory=list)    # across the axis (filled for the sweep)
    kept_through: list[Hole] = field(default_factory=list)   # across the axis, right through or big: never filled
    filled_mm3: float = 0.0
    volume_mm3: float = 0.0
    swept_volume_mm3: float = 0.0
    not_prismatic: list[str] = field(default_factory=list)
    not_sweepable: list[str] = field(default_factory=list)  # faces that are neither flat on a level nor along the axis
    notes: list[str] = field(default_factory=list)

    @property
    def sweepable(self) -> bool:
        return bool(self.cells) and not self.not_prismatic

    @property
    def height(self) -> float:
        return float(self.levels[-1] - self.levels[0]) if self.levels else 0.0

    def column(self, c: int) -> tuple[float, float]:
        """Cell c's occupied height and the level of its material's middle (from origin, along the axis)."""
        hs = np.array([s.hi - s.lo for s in self.slabs])
        mids = np.array([(s.hi + s.lo) / 2 for s in self.slabs])
        occ = self.occupied[c]
        t = float(hs[occ].sum())
        return t, (float((hs[occ] * mids[occ]).sum() / t) if t > 0 else 0.0)

    def volume_check(self) -> float:
        """Sum over the cells of area x occupied height, against the swept body's volume (relative error)."""
        if self.occupied is None or not self.swept_volume_mm3:
            return float("nan")
        hs = np.array([s.hi - s.lo for s in self.slabs])
        v = float((self.cell_areas[:, None] * self.occupied * hs[None, :]).sum())
        return (v - self.swept_volume_mm3) / self.swept_volume_mm3


# ----------------------------------------------------------------------------------------------------------- OCC

def _v(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


def faces_of(shape) -> list:
    from meshpipeline.cad import midsurface as ms

    return ms._faces(shape)


def solids_of(shape) -> list:
    from meshpipeline.cad import mixed_split as mx

    return mx._solids(shape)


def volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return float(g.Mass())


def area(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, g)
    return float(g.Mass())


def bbox(shape) -> tuple[np.ndarray, np.ndarray]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]), np.array([x1, y1, z1])


def _face_normal_samples(face, n: int = 5) -> np.ndarray:
    """Unit normals of the face's surface on an n x n grid of its parameter box (orientation ignored)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt, gp_Vec

    s = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    out = []
    for a in np.linspace(0.05, 0.95, n):
        for b in np.linspace(0.05, 0.95, n):
            p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
            s.D1(u0 + a * (u1 - u0), v0 + b * (v1 - v0), p, du, dv)
            nn = np.cross(_v(du), _v(dv))
            ln = np.linalg.norm(nn)
            if ln > 1e-12:
                out.append(nn / ln)
    return np.array(out) if out else np.zeros((0, 3))


def _plane(face) -> tuple[np.ndarray, np.ndarray] | None:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane

    s = BRepAdaptor_Surface(face)
    if s.GetType() != GeomAbs_Plane:
        return None
    pl = s.Plane()
    return _v(pl.Location()), _v(pl.Axis().Direction())


def holes_of(solid) -> list[Hole]:
    """Every concave cylinder face of `solid` (a hole, or a part of one), with its axis and extent."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_REVERSED

    out = []
    for k, f in enumerate(faces_of(solid)):
        s = BRepAdaptor_Surface(f)
        if s.GetType() != GeomAbs_Cylinder:
            continue
        cyl = s.Cylinder()
        loc, ax, r = _v(cyl.Axis().Location()), _v(cyl.Axis().Direction()), float(cyl.Radius())
        u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        s.D1((u0 + u1) / 2, (v0 + v1) / 2, p, du, dv)
        n = np.cross(_v(du), _v(dv))
        if f.Orientation() == TopAbs_REVERSED:
            n = -n
        pt = _v(p)
        radial = (pt - loc) - np.dot(pt - loc, ax) * ax
        if np.dot(n, radial) >= 0:           # the outward normal points away from the axis: a boss, not a hole
            continue
        lo, hi = bbox(f)
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        t = (corners - loc) @ ax
        # the box of a cylinder face pads by the radius across the axis; along it the box is exact for an axis on
        # a global direction, and close otherwise - read the ends from the face's v range instead
        a, b = sorted((v0, v1)) if abs(v1 - v0) > 1e-9 else (float(t.min()), float(t.max()))
        c = loc + ax * (a + b) / 2
        out.append(Hole(centre=c, axis=ax, radius=r, length=float(b - a), ends=(-(b - a) / 2, (b - a) / 2),
                        face=k))
    return out


def _axis_frame(d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two in-plane axes for sweep axis d: global axes when d is one."""
    k = int(np.argmax(np.abs(d)))
    if abs(abs(d[k]) - 1.0) < 1e-9:
        others = [i for i in range(3) if i != k]
        e1 = np.zeros(3)
        e1[others[0]] = 1.0
        e2 = np.cross(d, e1)
        return e1, e2 / np.linalg.norm(e2)
    a = np.eye(3)[int(np.argmin(np.abs(d)))]
    e1 = a - np.dot(a, d) * d
    e1 /= np.linalg.norm(e1)
    return e1, np.cross(d, e1)


def _box(origin, d, e1, lo_xy, hi_xy, lo, hi):
    """A box along the frame (e1, e2, d): [lo_xy, hi_xy] in plane, [lo, hi] along d, from origin."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    e2 = np.cross(d, e1)
    p = origin + e1 * lo_xy[0] + e2 * lo_xy[1] + d * lo
    ax = gp_Ax2(gp_Pnt(*p), gp_Dir(*d), gp_Dir(*e1))
    return BRepPrimAPI_MakeBox(ax, float(hi_xy[0] - lo_xy[0]), float(hi_xy[1] - lo_xy[1]), float(hi - lo)).Shape()


def _common(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common

    op = BRepAlgoAPI_Common(a, b)
    return op.Shape() if op.IsDone() else None


def _fill(solid, holes: list[Hole]):
    """The solid with the given holes filled (each a cylinder fused in over its own extent)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopTools import TopTools_ListOfShape

    if not holes:
        return solid
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(solid)
    for h in holes:
        p = h.centre + h.axis * h.ends[0]
        tools.Append(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*h.axis)), h.radius * 1.0005,
                                              h.length).Shape())
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetRunParallel(False)
    op.Build()
    if not op.IsDone():
        return solid
    u = ShapeUpgrade_UnifySameDomain(op.Shape(), True, True, True)
    u.Build()
    got = solids_of(u.Shape())
    return got[0] if len(got) == 1 else solid


def _translated(shape, v: np.ndarray):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec

    t = gp_Trsf()
    t.SetTranslation(gp_Vec(*[float(x) for x in v]))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def interior_point(face) -> np.ndarray:
    """A point strictly inside a face: the middle of its largest triangle."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location

    lo, hi = bbox(face)
    BRepMesh_IncrementalMesh(face, max(float(np.linalg.norm(hi - lo)) / 50, 1e-3), False, 0.5, False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        raise ValueError("face has no triangulation")
    tr = loc.Transformation()
    best, pt = -1.0, None
    for i in range(1, tri.NbTriangles() + 1):
        a, b, c = tri.Triangle(i).Get()
        p = [_v(tri.Node(j).Transformed(tr)) for j in (a, b, c)]
        ar = float(np.linalg.norm(np.cross(p[1] - p[0], p[2] - p[0])))
        if ar > best:
            best, pt = ar, (p[0] + p[1] + p[2]) / 3
    return pt


def inside(face, p: np.ndarray, tol: float) -> bool:
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    return BRepClass_FaceClassifier(face, gp_Pnt(*[float(x) for x in p]), tol).State() == TopAbs_IN


# ------------------------------------------------------------------------------------------------------- reading

#: PLAN-hex1, THE SWEEP NEVER LOSES A HOLE THAT GOES RIGHT THROUGH (11 Dec). A plate with two bores along its length
#: (dia 14.3, a customer-like part and a generated 150 x 100 x 20 plate) was swept through its thickness with both
#: bores filled: 19% more material than the part has, and no bore in the mesh. Now (1) a hole across the sweep axis
#: is filled only when it is BLIND (material past one of its ends) AND SMALL (FILL_MAX_SHARE of the body's volume
#: or less: a tapped hole in a plate's edge); (2) when the
#: largest flat face's normal cannot sweep the body with nothing filled, the other flat faces' normals and the
#: holes' own axes are tried, at most AXIS_TRIES, and the first that sweeps the whole body (its through holes
#: kept) is the axis; (3) none does: the first reading stands, its through holes not filled, so the body is not a prism stack
#: there and the route's bricks-and-tetrahedra mesh (engines/plate_fallback) keeps the part as it is.
RULE_AXIS = "PLAN-hex1"
AXIS_TRIES = 6
#: a hole is blind when a point this many radii past one of its ends is inside the body (past a drill's cone tip)
BLIND_PAST = 1.2
#: a blind hole across the sweep is filled only when it is this share of the body's volume or less (a tapped hole in
#: a plate's edge is; the real part's two blind dia 14.3 x 60 bores were 2.0% each and were lost: 4.0% more material)
FILL_MAX_SHARE = 0.005


def _through(solid, h: Hole) -> bool:
    """Whether hole `h` is open at both ends: a point BLIND_PAST radii past each end is outside the body."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    for end in h.ends:
        p = h.centre + h.axis * (end + math.copysign(BLIND_PAST * h.radius, end))
        c = BRepClass3d_SolidClassifier(solid, gp_Pnt(float(p[0]), float(p[1]), float(p[2])), 1e-6)
        if c.State() in (TopAbs_IN, TopAbs_ON):
            return False
    return True


def _axis_name(d: np.ndarray) -> str:
    k = int(np.argmax(np.abs(d)))
    return "XYZ"[k] if abs(abs(float(d[k])) - 1.0) < 1e-6 else "(" + ", ".join(f"{float(v):.3g}" for v in d) + ")"


def read(solid, *, fill_cross_holes: bool = True, axis=None) -> Prism:
    """The prism reading of one solid (millimetres). Never raises for a body that is not a prism stack: it says why
    in not_sweepable / not_prismatic and leaves `cells` empty when no arrangement can be made. `axis`: sweep along
    this direction; None (PLAN-hex1): the largest flat face's normal, else - when that cannot sweep the body - the
    first other flat face's normal or hole's axis that can."""
    first = _read(solid, fill_cross_holes=fill_cross_holes, axis=axis)
    if axis is not None or first.sweepable:
        return first                    # (a blind hole filled for the sweep is the plate's own reading, as before)
    try:
        tried = [first.axis]
        cands = [h.axis for h in holes_of(solid)]
        planes = sorted(((area(f), _plane(f)) for f in faces_of(solid)), key=lambda t: -t[0])
        cands += [pl[1] for _a, pl in planes if pl is not None]
        normals = [np.asarray(pl[1], float) / max(float(np.linalg.norm(pl[1])), 1e-300)
                   for _a, pl in planes if pl is not None]
        for d in cands:
            d = np.asarray(d, float) / max(float(np.linalg.norm(d)), 1e-300)
            if any(abs(abs(float(np.dot(d, u))) - 1.0) < 1e-6 for u in tried):
                continue
            if any(1e-6 < abs(float(np.dot(d, n))) < 1.0 - 1e-6 for n in normals):
                continue                # a flat face neither across nor along it: no prism stack along d (cheap)
            if len(tried) > AXIS_TRIES:
                break
            tried.append(d)
            got = _read(solid, fill_cross_holes=fill_cross_holes, axis=d)
            if got.sweepable:
                why = (f"{len(first.kept_through)} hole(s) that are right through the body or too big to fill lie "
                       f"across its largest flat face"
                       if first.kept_through else "the body is not a stack of prisms along its largest flat face's "
                                                  "normal")
                got.notes.insert(0, f"Swept along {_axis_name(got.axis)}, not along the largest flat face's normal "
                                    f"({_axis_name(first.axis)}): {why}, and along {_axis_name(got.axis)} the "
                                    f"whole body is swept with every through hole kept.")
                return got
    except Exception:  # noqa: BLE001 - the first reading stands
        pass
    return first


def _read(solid, *, fill_cross_holes: bool = True, axis=None) -> Prism:
    faces = faces_of(solid)
    lo, hi = bbox(solid)
    diag = float(np.linalg.norm(hi - lo))
    tol = max(LEVEL_TOL * diag, 1e-7)
    planes = []
    for k, f in enumerate(faces):
        pl = _plane(f)
        if pl is not None:
            planes.append((area(f), k, pl))
    if not planes:
        return Prism(axis=np.array([0.0, 0.0, 1.0]), e1=np.array([1.0, 0, 0]), e2=np.array([0, 1.0, 0]),
                     origin=lo, levels=[], slabs=[], not_sweepable=["the body has no flat face"],
                     volume_mm3=volume(solid))
    planes.sort(key=lambda t: -t[0])
    d = planes[0][2][1] if axis is None else np.asarray(axis, float)
    d = d / np.linalg.norm(d)
    k = int(np.argmax(np.abs(d)))
    if d[k] < 0:
        d = -d
    e1, e2 = _axis_frame(d)
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    origin = np.array([float((corners @ e1).min()), float((corners @ e2).min()), float((corners @ d).min())])
    origin = e1 * origin[0] + e2 * origin[1] + d * origin[2]
    vol = volume(solid)
    pr = Prism(axis=d, e1=e1, e2=e2, origin=origin, levels=[], slabs=[], volume_mm3=vol)

    # holes: along the axis (through) and across it (filled)
    height = float((corners @ d).max() - (corners @ d).min())
    for h in holes_of(solid):
        along = abs(float(np.dot(h.axis, d)))
        if along > 1 - 1e-6:
            h.through = h.length >= height - 1e-3 * max(height, 1.0)
            pr.holes.append(h)
        elif along < 1e-6 and h.radius < CROSS_HOLE_SHARE * height:
            if _through(solid, h) or math.pi * h.radius ** 2 * h.length > FILL_MAX_SHARE * vol:
                # PLAN-hex1: open at both ends, or a bore too big to be a tapped hole - a feature of the part, never
                # filled (the body is then not a prism stack along this axis: another axis is tried, else bricks and
                # tetrahedra keep it)
                pr.kept_through.append(h)
            else:
                pr.cross_holes.append(h)
    body = solid
    if fill_cross_holes and pr.cross_holes:
        filled = _fill(solid, pr.cross_holes)
        if filled is not solid:
            body = filled
            pr.filled_mm3 = volume(body) - vol
            pr.notes.append(f"{len(pr.cross_holes)} hole(s) across the sweep axis (tapped holes in the plate's "
                            f"edge) are filled for the sweep: {pr.filled_mm3:.0f} mm3 of material added there.")
    pr.swept_volume_mm3 = volume(body)

    # faces: flat on a level, along the axis, or neither
    levels = []
    for k, f in enumerate(faces_of(body)):
        pl = _plane(f)
        if pl is not None and abs(abs(float(np.dot(pl[1], d))) - 1.0) < 1e-9:
            levels.append(float(np.dot(pl[0] - origin, d)))
            continue
        ns = _face_normal_samples(f)
        if len(ns) and float(np.abs(ns @ d).max()) <= ALONG_TOL:
            continue
        pr.not_sweepable.append(f"Face_{k + 1}")
    levels.sort()
    merged: list[float] = []
    for z in levels:
        if not merged or z - merged[-1] > tol:
            merged.append(z)
    pr.levels = merged
    if len(merged) < 2:
        pr.not_sweepable.append("fewer than two levels")
        return pr

    # slabs
    blo = np.array([float((corners @ e1).min()), float((corners @ e2).min())]) - (np.array([(origin @ e1),
                                                                                         (origin @ e2)]))
    margin = 0.05 * diag + 1.0
    lo_xy, hi_xy = blo - margin, blo + np.array([float(np.ptp(corners @ e1)), float(np.ptp(corners @ e2))]) + margin
    for a, b in zip(merged[:-1], merged[1:], strict=True):
        piece = _common(body, _box(origin, d, e1, lo_xy, hi_xy, a, b))
        v = volume(piece) if piece is not None else 0.0
        sec, ar, ok, why = [], 0.0, True, ""
        top_area = 0.0
        if piece is None or v <= 1e-9 * max(vol, 1.0):
            pr.slabs.append(Slab(a, b, False, 0.0, 0.0, "no material"))
            continue
        for f in faces_of(piece):
            pl = _plane(f)
            if pl is not None and abs(abs(float(np.dot(pl[1], d))) - 1.0) < 1e-9:
                z = float(np.dot(pl[0] - origin, d))
                if abs(z - a) <= tol * 10:
                    sec.append(f)
                    ar += area(f)
                elif abs(z - b) <= tol * 10:
                    top_area += area(f)
                else:
                    ok, why = False, "a flat face inside the slab"
                continue
            ns = _face_normal_samples(f)
            if len(ns) and float(np.abs(ns @ d).max()) > ALONG_TOL:
                ok, why = False, "a face that neither lies on a level nor runs along the axis"
        h = b - a
        if ok and (abs(v - ar * h) > PRISM_TOL * max(v, 1e-9) * 10 or abs(top_area - ar) > PRISM_TOL * 10 * ar):
            ok, why = False, f"its volume {v:.4g} is not its section's area x height {ar * h:.4g}"
        from meshpipeline.cad import midsurface as ms

        s = Slab(a, b, ok, ar, v, why, section=ms._compound(sec))
        pr.slabs.append(s)
        if not ok:
            pr.not_prismatic.append(f"slab {a:.4g}-{b:.4g} mm: {why}")
    _arrange(pr, tol)
    return pr


def _arrange(pr: Prism, tol: float) -> None:
    """Cut every prismatic slab's section, moved to the first level, against the others; read each cell's area, a
    point inside it and the slabs it is material in."""
    from OCP.BOPAlgo import BOPAlgo_Builder

    from meshpipeline.cad import midsurface as ms

    z0 = pr.levels[0]
    moved = []
    b = BOPAlgo_Builder()
    for s in pr.slabs:
        if not s.prismatic:
            continue
        m = _translated(s.section, -pr.axis * (s.lo - z0))
        moved.append((s, m))
        for f in faces_of(m):
            b.AddArgument(f)
    if not moved:
        return
    single = [f for _s, m in moved for f in faces_of(m)]
    if len(single) == 1:
        # one flat slab of one face (a plain plate): the face is the one cell (the builder wants two arguments)
        cells = single
    else:
        b.SetFuzzyValue(tol)
        b.SetRunParallel(False)
        b.SetNonDestructive(True)
        b.Perform()
        if b.HasErrors():
            pr.not_prismatic.append("the slabs' sections could not be laid over each other")
            return
        cells = faces_of(b.Shape())
    pts = np.array([interior_point(c) for c in cells])
    areas = np.array([area(c) for c in cells])
    occ = np.zeros((len(cells), len(pr.slabs)), dtype=bool)
    for j, s in enumerate(pr.slabs):
        if not s.prismatic:
            continue
        m = next(mm for ss, mm in moved if ss is s)
        fs = faces_of(m)
        for i, p in enumerate(pts):
            occ[i, j] = any(inside(f, p, tol * 10) for f in fs)
    keep = occ.any(axis=1)
    pr.cells = [c for c, k in zip(cells, keep, strict=True) if k]
    pr.cell_points, pr.cell_areas, pr.occupied = pts[keep], areas[keep], occ[keep]
    err = pr.volume_check()
    if not math.isfinite(err) or abs(err) > 1e-4:
        pr.not_prismatic.append(f"the cells' columns do not add up to the body's volume ({err:+.2%})")
    pr.notes.append(f"{len(pr.cells)} cells over {sum(s.prismatic for s in pr.slabs)} slabs; columns add up to "
                    f"the swept volume within {abs(err):.1e}")
    del ms


def write_cells(pr: Prism, path, *, level: float | None = None) -> None:
    """The arrangement's cells as one compound B-rep, moved to `level` (from origin along the axis; the first
    level when None)."""
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad import midsurface as ms

    c = ms._compound(pr.cells)
    if level is not None:
        c = _translated(c, pr.axis * (level - pr.levels[0]))
    BRepTools.Write_s(c, str(path))


__all__ = ["Hole", "Prism", "Slab", "area", "bbox", "faces_of", "holes_of", "inside", "interior_point", "read",
           "solids_of", "volume", "write_cells"]
