# Responsibility: AIR-tmp1..4 - a file that holds THE AIR ROUND A PART, or big sheets round a small part, read by
# measurement: which faces are the enclosure (or stray reference sheets) and which are the body the flow goes round,
# how sure that reading is, which enclosure faces the body touches (a symmetry plane, the ground), and the body itself
# as a closed solid for the external-flow meshers.
# Owns: the rule's numbers (RATIO_ASK, RATIO_SURE, FILL_MIN, ON_HULL_SHARE, TOUCH_SPAN) and its record (AirRegion).
# Boundaries: OpenCASCADE shapes in the file's own unit; no engine, no storage, no model call, nothing about what
# the part is called or the file's name. The geometry check (application/geometry_check._air_region) folds the
# reading into its proposal; the materializer (application/geometry_materializer.air_body_path) writes the body file
# the meshers stage.
"""AIR-tmp1: A FILE THAT IS THE AIR ROUND A PART, MEASURED.

Every face is tessellated and the convex hull of all its points is taken. A face is an ENCLOSURE face when it is a
simple surface (a plane, a cylinder, a cone, a sphere - or any face whose points lie in one plane) and lies on that
hull (ON_HULL_SHARE of its points on it). Every other face is a BODY face. The file is read as the air round a body
(or as big sheets drawn round a small body) when:
  1. there are enclosure faces AND body faces;
  2. the enclosure is RATIO_ASK or more times the body across (the diagonals of their boxes) - a far field is
     typically 10-100 body lengths; a hollow casting, a pressure vessel, a block with a through-hole, a pipe
     fitting or a perforated block have their inner faces as wide as the part, a solid car has no enclosure;
  3. for a solid: it fills at least FILL_MIN of its hull (the air is all of the enclosure but the hollow).
Sure (confidence SURE) at RATIO_SURE or more; between RATIO_ASK and RATIO_SURE the geometry check ASKS the user.

AIR-tmp2: SHEETS THAT CUT THROUGH THE BODY are reference sheets (a CAD tool's construction planes), never a domain
face: left out of the mesh, and said. A set of sheets that closes no space round the body is not a far field either:
the sheets the body does not touch are left out the same way.

AIR-tmp3: A FLAT ENCLOSURE FACE THE BODY TOUCHES (the body's points within TOUCH_TOL of its plane over at least
TOUCH_SPAN of the body's width both ways in that plane, the body wholly on one side) is a symmetry plane - or the
ground when it is under the body along the up axis. A half model's root lies on its symmetry plane.

AIR-tmp4: THE BODY'S SIZE IS THE PART'S SIZE. The name, the dimensions, the reference length, the unit sanity check
and every cell size are the body's, never the enclosure's (said apart, as "the air round it").
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np

logger = logging.getLogger(__name__)

RULE = "AIR-tmp1"
#: the enclosure at least this many times the body across (box diagonals) for the file to be read as the air round it
RATIO_ASK = 3.0
#: ...and at least this many times for the reading to be sure (a far field 3.5+ body lengths each way): below, asked
RATIO_SURE = 8.0
#: a solid read as air fills at least this share of its hull (a box less a body that is a fifth of it across fills 0.99)
FILL_MIN = 0.8
#: a face lies on the hull when at least this share of its points does
ON_HULL_SHARE = 0.98
#: a point lies on the hull, or in a face's plane, within this share of the whole model's diagonal
HULL_TOL = 2e-3
#: a body point touches a plane within this share of the BODY's diagonal (tight: a rounded leading edge grazing a
#: plane along one line must not read as a face lying on it)
TOUCH_TOL = 2e-4
#: a touch spans at least this share of the body's own width along both directions of the plane
TOUCH_SPAN = 0.2
#: the room between the body and the enclosure on its nearest open side, over the body's size: under CLEAR_MIN the
#: outer faces are walls round the part (a duct, a casing), not a far field; at CLEAR_SURE or more (with RATIO_SURE)
#: the reading is sure, between it is asked (far fields are several body lengths each way)
CLEAR_MIN = 0.25
CLEAR_SURE = 1.0
#: the confidence of a sure reading and of one that is asked
SURE = 0.9
ASK = 0.6
#: a tessellation of at most this many points is read (more are thinned evenly)
MAX_POINTS = 400_000

_PLANE, _CYL, _CONE, _SPHERE = 0, 1, 2, 3


@dataclass
class Sheet:
    """One enclosure face: its index in face order, its kind and, when flat, its plane."""
    face: int
    kind: str                                         # plane | cylinder | cone | sphere
    area: float
    normal: tuple[float, float, float] | None = None  # a flat face's normal (unit, pointing at the body when touched)
    offset: float = 0.0                               # n . x = offset
    role: str = "far"                                 # far | symmetry | ground | reference | ask


@dataclass
class AirRegion:
    """What the rule read. `found` False: the file is the part itself (every other field says why not)."""
    found: bool
    confidence: float = 0.0
    kind: str = ""                     # solid_hollow | solid_notch | sheets_closed | sheets_open
    reason: str = ""                   # one plain line, said to the user
    question: str = ""                 # set when the reading is asked, not proposed
    ratio: float = 0.0
    fill: float | None = None
    #: the room round the body on its nearest open side, over its size (None: not measured)
    clearance: float | None = None
    body_faces: list[int] = field(default_factory=list)
    sheets: list[Sheet] = field(default_factory=list)
    body_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    body_max: tuple[float, float, float] = (0.0, 0.0, 0.0)
    all_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    all_max: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def body_size(self) -> tuple[float, float, float]:
        return tuple(float(b - a) for a, b in zip(self.body_min, self.body_max, strict=True))  # type: ignore[return-value]

    @property
    def enclosure_size(self) -> tuple[float, float, float]:
        return tuple(float(b - a) for a, b in zip(self.all_min, self.all_max, strict=True))  # type: ignore[return-value]

    def roles(self, role: str) -> list[Sheet]:
        return [s for s in self.sheets if s.role == role]

    def as_dict(self, to_mm: float = 1.0) -> dict:
        def mm(v):
            return [round(float(x) * to_mm, 3) for x in v]
        return {"rule": RULE, "found": self.found, "confidence": round(self.confidence, 2), "kind": self.kind,
                "reason": self.reason, "question": self.question, "ratio": round(self.ratio, 2),
                "fill": None if self.fill is None else round(self.fill, 4),
                "clearance": None if self.clearance is None else round(self.clearance, 3),
                "body_faces": len(self.body_faces), "body_min_mm": mm(self.body_min), "body_max_mm": mm(self.body_max),
                "body_size_mm": mm(self.body_size), "enclosure_size_mm": mm(self.enclosure_size),
                "sheets": [{"face": s.face, "kind": s.kind, "role": s.role,
                            **({"normal": [round(x, 5) for x in s.normal], "offset_mm": round(s.offset * to_mm, 3)}
                               if s.normal else {})} for s in self.sheets]}


# ---------------------------------------------------------------------------------------------- measuring ----
def _faces(shape) -> list:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    out, e = [], TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        out.append(TopoDS.Face_s(e.Current()))
        e.Next()
    return out


def _solids(shape) -> list:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    out, e = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while e.More():
        out.append(TopoDS.Solid_s(e.Current()))
        e.Next()
    return out


def _face_points(face) -> np.ndarray:
    """The face's tessellation nodes (k, 3), placed."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return np.zeros((0, 3))
    trsf = loc.Transformation()
    pts = []
    for i in range(1, tri.NbNodes() + 1):
        p = tri.Node(i).Transformed(trsf)
        pts.append((p.X(), p.Y(), p.Z()))
    return np.asarray(pts, float).reshape(-1, 3)


def _kind(face) -> int:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    try:
        return int(BRepAdaptor_Surface(face).GetType())
    except Exception:  # noqa: BLE001 - a face the kernel cannot type is a body face
        return -1


def _area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return abs(float(g.Mass()))


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return abs(float(g.Mass()))


def _plane_fit(p: np.ndarray) -> tuple[np.ndarray, float, float]:
    """(unit normal, offset, the largest distance of a point from the plane) of the best plane through `p`."""
    c = p.mean(axis=0)
    _u, _s, vt = np.linalg.svd(p - c, full_matrices=False)
    n = vt[-1]
    d = (p - c) @ n
    return n, float(n @ c), float(np.abs(d).max()) if len(d) else 0.0


def _box(p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return p.min(axis=0), p.max(axis=0)


def _v3(a) -> tuple[float, float, float]:
    return float(a[0]), float(a[1]), float(a[2])


@dataclass
class _Measured:
    faces: list
    points: list[np.ndarray]
    kinds: list[int]
    flat: list[tuple[np.ndarray, float] | None]


def _measure(shape) -> _Measured:
    """Every face's points (on a copy of the shape: the caller's own tessellation is left alone), its surface kind and,
    when its points lie in one plane, that plane."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy

    from meshpipeline.cad.occ_box import incremental_mesh
    work = BRepBuilderAPI_Copy(shape, True, False).Shape()
    # relative deflection: each face is meshed against its own size, so a small body inside a large box is read as
    # finely as the box
    incremental_mesh(work, 0.05, 0.5, relative=True, parallel=True)
    faces = _faces(work)
    pts = [_face_points(f) for f in faces]
    kinds, flat = [], []
    for f, p in zip(faces, pts, strict=True):
        k = _kind(f)
        pl = None
        if len(p) >= 3:
            n, off, worst = _plane_fit(p)
            # a face of any kind whose points lie in one plane (to a thousandth of its own size) is flat
            if k == _PLANE or worst <= 1e-3 * float(np.linalg.norm(np.ptp(p, axis=0))):
                pl = (n, off)
                k = _PLANE
        kinds.append(k)
        flat.append(pl)
    return _Measured(faces, pts, kinds, flat)


def _hull_distance(points: np.ndarray, sample: np.ndarray):
    """The hull of `sample` and, per point of `points`, its signed distance to it (0 on it, negative inside)."""
    from scipy.spatial import ConvexHull
    hull = ConvexHull(sample)
    eq = hull.equations
    d = points @ eq[:, :3].T + eq[:, 3]
    return hull, d.max(axis=1)


# ---------------------------------------------------------------------------------------------- the rule ----
def read(shape, *, up_axis: int = 2) -> AirRegion:
    """AIR-tmp1..3 on an OpenCASCADE shape (solids or sheets, the file's own unit). `up_axis`: 0, 1 or 2 (the ground
    lies under the body along it). Never raises: a shape that cannot be read is not an air region."""
    try:
        return _read(shape, up_axis=int(up_axis))
    except Exception as exc:  # noqa: BLE001 - a reading that fails leaves the file read as the part, as before
        logger.warning("air region: not read (%s)", exc, exc_info=True)
        return AirRegion(found=False, reason=f"not read: {type(exc).__name__}")


def _read(shape, *, up_axis: int) -> AirRegion:
    m = _measure(shape)
    have = [i for i, p in enumerate(m.points) if len(p)]
    if len(have) < 2:
        return AirRegion(found=False, reason="fewer than two faces")
    allp = np.vstack([m.points[i] for i in have])
    lo, hi = _box(allp)
    diag = float(np.linalg.norm(hi - lo))
    if not diag > 0:
        return AirRegion(found=False, reason="no size")
    sample = allp
    if len(sample) > MAX_POINTS:
        sample = sample[np.linspace(0, len(sample) - 1, MAX_POINTS).astype(int)]
    try:
        hull, _d = _hull_distance(sample[:1], sample)
    except Exception:  # noqa: BLE001 - a flat model (one sheet) has no hull: it is the part
        return AirRegion(found=False, reason="the model is flat")
    eq = hull.equations
    tol = HULL_TOL * diag
    simple = {_PLANE: "plane", _CYL: "cylinder", _CONE: "cone", _SPHERE: "sphere"}
    sheets: list[Sheet] = []
    body: list[int] = []
    for i in have:
        p = m.points[i]
        dist = (p @ eq[:, :3].T + eq[:, 3]).max(axis=1)
        # within a share of the model, and never looser than a thousandth of the face itself: a small body face near
        # the outside (a body set against its symmetry plane) is not read as lying on it
        ftol = min(tol, max(1e-3 * float(np.linalg.norm(np.ptp(p, axis=0))), 1e-9 * diag))
        on = float((dist >= -ftol).mean())
        if m.kinds[i] in simple and on >= ON_HULL_SHARE:
            fl = m.flat[i]
            sheets.append(Sheet(face=i, kind=simple[m.kinds[i]], area=_area(m.faces[i]),
                                normal=None if fl is None else _v3(fl[0]), offset=0.0 if fl is None else float(fl[1])))
        else:
            body.append(i)
    if not sheets:
        return AirRegion(found=False, reason="no simple face on the outside: the file is the part")
    if not body:
        return AirRegion(found=False, reason="every face is on the outside: the file is the part")
    # a small flat face on the outside inside the body's own box (a half body's root face lying in its symmetry
    # plane) is the body's, not the enclosure's
    bp = np.vstack([m.points[i] for i in body])
    blo, bhi = _box(bp)
    bdiag = float(np.linalg.norm(bhi - blo))
    pad = 0.05 * bdiag
    keep = []
    for s in sheets:
        p = m.points[s.face]
        if (float(np.linalg.norm(np.ptp(p, axis=0))) < 2.0 * bdiag and (p >= blo - pad).all()
                and (p <= bhi + pad).all()):
            body.append(s.face)
        else:
            keep.append(s)
    sheets = keep
    if not sheets:
        return AirRegion(found=False, reason="no simple face on the outside: the file is the part")
    out = AirRegion(found=False, all_min=_v3(lo), all_max=_v3(hi), sheets=sheets, body_faces=body)
    bp = np.vstack([m.points[i] for i in body])
    blo, bhi = _box(bp)
    out.body_min, out.body_max = _v3(blo), _v3(bhi)
    bdiag = float(np.linalg.norm(bhi - blo))
    out.ratio = diag / max(bdiag, 1e-300)
    solids = _solids(shape)
    if out.ratio < RATIO_ASK:
        out.reason = (f"the inner faces are {1.0 / out.ratio:.0%} of the model across: they are the part's own "
                      "(a hollow, a bore), not a body in the air")
        return out
    if solids:
        vol = sum(_volume(s) for s in solids)
        out.fill = vol / max(float(hull.volume), 1e-300)
        if out.fill < FILL_MIN:
            out.reason = f"the solid fills {out.fill:.0%} of its outline: it is the part, not the air round one"
            return out
    _roles(out, m, bp, bdiag, up_axis=up_axis, solid=bool(solids))
    far = out.roles("far") + out.roles("symmetry") + out.roles("ground")
    if not far and not solids:
        out.reason = "the big sheets cut through the part: they are reference planes"
    # the kind of file
    if solids:
        from OCP.TopAbs import TopAbs_SHELL
        from OCP.TopExp import TopExp_Explorer
        shells = 0
        e = TopExp_Explorer(solids[0], TopAbs_SHELL)
        while e.More():
            shells += 1
            e.Next()
        out.kind = "solid_hollow" if shells > 1 or len(solids) > 1 else "solid_notch"
    else:
        out.kind = "sheets_closed" if _closes(out, m, hull) else "sheets_open"
        if out.kind == "sheets_open":
            # AIR-tmp2: sheets that close no space round the body are not a far field: the untouched ones are left out
            for s in out.sheets:
                if s.role == "far":
                    s.role = "reference"
    clear = _clearance(out, bdiag)
    out.clearance = clear
    if clear is not None and clear < CLEAR_MIN:
        out.reason = (f"the part comes within {clear:.0%} of its own size of the outer faces on one side: they are "
                      "walls round it (a duct, a casing), not a far field")
        return out
    out.found = True
    out.confidence = SURE if out.ratio >= RATIO_SURE and (clear is None or clear >= CLEAR_SURE) else ASK
    big = max(out.enclosure_size)
    small = max(out.body_size)
    if out.kind.startswith("solid"):
        out.reason = (f"the solid is the air round a part: an outer {_shape_word(out)} {big:.4g} across with a "
                      f"part-shaped hollow {small:.4g} across ({out.ratio:.0f} times smaller)")
    elif out.kind == "sheets_closed":
        out.reason = (f"the outer sheets close the air round a part {small:.4g} across ({out.ratio:.0f} times "
                      "smaller)")
    else:
        out.reason = (f"{len(out.sheets)} big flat sheet{'s' if len(out.sheets) != 1 else ''} {big:.4g} across stand "
                      f"round a part {small:.4g} across ({out.ratio:.0f} times smaller)")
    if any(s.role == "ask" for s in out.sheets) or out.confidence < SURE:
        out.confidence = min(out.confidence, ASK)
        out.question = ("This file looks like the air around a part, not the part itself: is that right?")
    return out


def _clearance(out: AirRegion, bdiag: float) -> float | None:
    """AIR-tmp1: the smallest room between the body's box and the enclosure's, over the body's own size, on every side
    but those a symmetry plane or the ground lies on (the body sits there). None for sheets that close nothing (they
    are no far field) or when every side is such a plane."""
    if out.kind == "sheets_open" or bdiag <= 0:
        return None
    lo, hi = np.asarray(out.all_min), np.asarray(out.all_max)
    blo, bhi = np.asarray(out.body_min), np.asarray(out.body_max)
    laid = []
    for s in out.roles("symmetry") + out.roles("ground"):
        if s.normal is None:
            continue
        ax = int(np.argmax(np.abs(s.normal)))
        # the normal points at the body: + along the axis is the plane on the low side
        laid.append((ax, 0 if s.normal[ax] > 0 else 1))
    gaps = []
    for ax in range(3):
        for side, gap in ((0, blo[ax] - lo[ax]), (1, hi[ax] - bhi[ax])):
            if (ax, side) not in laid:
                gaps.append(float(gap) / bdiag)
    return min(gaps) if gaps else None


def _shape_word(out: AirRegion) -> str:
    kinds = {s.kind for s in out.sheets if s.role != "reference"}
    if kinds == {"plane"}:
        return "box"
    if "sphere" in kinds and "cylinder" not in kinds:
        return "sphere"
    if "cylinder" in kinds or "cone" in kinds:
        return "cylinder" if "sphere" not in kinds else "rounded domain"
    return "enclosure"


def _roles(out: AirRegion, m: _Measured, bp: np.ndarray, bdiag: float, *, up_axis: int, solid: bool) -> None:
    """AIR-tmp2 + AIR-tmp3: each flat sheet that cuts through the body is a reference sheet; each the body touches is a
    symmetry plane or the ground; the rest stay far field."""
    ttol = TOUCH_TOL * bdiag
    blo, bhi = bp.min(axis=0), bp.max(axis=0)
    for s in out.sheets:
        if s.normal is None:
            continue
        n = np.asarray(s.normal)
        d = bp @ n - s.offset
        if not solid and d.min() < -ttol and d.max() > ttol:
            s.role = "reference"
            continue
        near = bp[np.abs(d) <= ttol]
        if len(near) < 3:
            continue
        # the touch's span along the plane's two directions against the body's own width along them
        a = np.eye(3)[int(np.argmin(np.abs(n)))]
        u = np.cross(n, a)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        spans = []
        for w in (u, v):
            bw = float(np.ptp(bp @ w))
            spans.append(float(np.ptp(near @ w)) / bw if bw > 0 else 1.0)
        if min(spans) < TOUCH_SPAN:
            continue
        # the normal made to point at the body
        if d.mean() < 0:
            s.normal = _v3(-n)
            s.offset = -s.offset
            n = -n
        ax = int(np.argmax(np.abs(n)))
        aligned = abs(float(n[ax])) > math.cos(math.radians(5.0))
        if aligned and ax == int(up_axis) and n[ax] > 0:
            s.role = "ground"            # under the body along the up axis
        elif aligned and ax == int(up_axis):
            s.role = "ask"               # over the body: a symmetry plane or a ceiling - asked
        else:
            s.role = "symmetry"
    del blo, bhi


def _closes(out: AirRegion, m: _Measured, hull) -> bool:
    """Whether the enclosure sheets (not the reference ones) cover the hull round the body: their area at least 90% of
    the hull's surface."""
    area = sum(s.area for s in out.sheets if s.role != "reference")
    return area >= 0.9 * float(hull.area)


# ---------------------------------------------------------------------------------------------- the body ----
def body_shape(shape, reading: AirRegion):
    """AIR-tmp4: the body the flow goes round, as a closed solid where one can be made (else its sewn faces):
    - a solid with inner shells: each inner shell made a solid of its own (the hollow, turned outside in);
    - a solid with a notch in its outer face (a half model): the enclosure's box less the air;
    - sheets: the body faces sewn, a half body closed on the plane it touches.
    Returns (shape, words) - words "" when a closed solid was made, else why not."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    faces = _faces(shape)
    if reading.kind == "solid_hollow":
        return _inner_solids(shape)
    if reading.kind == "solid_notch":
        return _box_less(shape, reading)
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for i in reading.body_faces:
        b.Add(comp, faces[i])
    return _sew_close(comp, reading)


def _inner_solids(shape):
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepClass3d import BRepClass3d
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    n = 0
    for so in _solids(shape):
        outer = BRepClass3d.OuterShell_s(so)
        e = TopExp_Explorer(so, TopAbs_SHELL)
        while e.More():
            sh = TopoDS.Shell_s(e.Current())
            if not sh.IsSame(outer):
                mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(sh.Reversed()))
                if mk.IsDone():
                    b.Add(comp, _oriented(mk.Solid()))
                    n += 1
            e.Next()
    return comp, ("" if n else "no inner shell made a solid")


def _oriented(solid):
    """A solid whose volume reads negative (a shell turned the wrong way) turned outside out."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, g)
    return solid.Reversed() if g.Mass() < 0 else solid


def _box_less(shape, reading: AirRegion):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    lo, hi = reading.all_min, reading.all_max
    box = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
    cut = BRepAlgoAPI_Cut(box, shape)
    cut.SetFuzzyValue(1e-7 * math.dist(lo, hi))
    cut.Build()
    if not cut.IsDone():
        return shape, "the box less the air could not be cut"
    return cut.Shape(), ("" if _solids(cut.Shape()) else "the box less the air left no solid")


def _sew_close(comp, reading: AirRegion):
    """The body faces sewn into one skin; free edges lying in a touched plane are closed by a flat face there (a half
    model's root); a closed skin becomes a solid."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    size = math.dist(reading.body_min, reading.body_max)
    sew = BRepBuilderAPI_Sewing(1e-4 * size)
    sew.Add(comp)
    sew.Perform()
    skin = sew.SewedShape()
    caps = _plane_caps(skin, reading)
    if caps:
        sew = BRepBuilderAPI_Sewing(1e-4 * size)
        sew.Add(skin)
        for c in caps:
            sew.Add(c)
        sew.Perform()
        skin = sew.SewedShape()
    e = TopExp_Explorer(skin, TopAbs_SHELL)
    shells = []
    while e.More():
        shells.append(TopoDS.Shell_s(e.Current()))
        e.Next()
    if len(shells) == 1:
        sh = shells[0]
        from OCP.BRep import BRep_Tool
        if BRep_Tool.IsClosed_s(sh):
            mk = BRepBuilderAPI_MakeSolid(sh)
            if mk.IsDone():
                return _oriented(mk.Solid()), ""
    return skin, "the body's faces do not close"


def _plane_caps(skin, reading: AirRegion) -> list:
    """Flat faces closing the skin's free-edge loops that lie in a symmetry or ground plane the body touches."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    planes = [s for s in reading.sheets if s.role in ("symmetry", "ground", "ask") and s.normal]
    if not planes:
        return []
    size = math.dist(reading.body_min, reading.body_max)
    fb = ShapeAnalysis_FreeBounds(skin, 1e-4 * size, False, False)
    closed = fb.GetClosedWires()
    caps = []
    e = TopExp_Explorer(closed, TopAbs_WIRE)
    while e.More():
        w = TopoDS.Wire_s(e.Current())
        p = _wire_points(w)
        if len(p) >= 3:
            for s in planes:
                if np.abs(p @ np.asarray(s.normal) - s.offset).max() <= TOUCH_TOL * size:
                    mk = BRepBuilderAPI_MakeFace(w, True)
                    if mk.IsDone():
                        caps.append(mk.Face())
                    break
        e.Next()
    return caps


def _wire_points(w) -> np.ndarray:
    from OCP.BRepAdaptor import BRepAdaptor_CompCurve
    c = BRepAdaptor_CompCurve(w)
    a, b = c.FirstParameter(), c.LastParameter()
    out = []
    for t in np.linspace(a, b, 64):
        p = c.Value(float(t))
        out.append((p.X(), p.Y(), p.Z()))
    return np.asarray(out)


def mirrored(body, sheet: Sheet):
    """AIR-tmp5: a half body set on its symmetry plane made whole - the body and its mirror image in that plane, fused
    (solids) or sewn (sheets), so every external mesher builds it free in the flow (only one of them has a symmetry
    plane setting)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf
    n = np.asarray(sheet.normal, float)
    p0 = n * float(sheet.offset)
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(*map(float, p0)), gp_Dir(*map(float, n))))
    image = BRepBuilderAPI_Transform(body, t, True).Shape()
    if _solids(body):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
        fu = BRepAlgoAPI_Fuse(body, image)
        fu.SetFuzzyValue(1e-7)
        fu.Build()
        if fu.IsDone():
            from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
            u = ShapeUpgrade_UnifySameDomain(fu.Shape(), True, True, False)
            u.Build()
            return u.Shape()
        return body
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    bb = Bnd_Box()
    BRepBndLib.Add_s(body, bb, False)
    lo = bb.Get()
    sew = BRepBuilderAPI_Sewing(1e-4 * math.dist(lo[:3], lo[3:]))
    sew.Add(body)
    sew.Add(image)
    sew.Perform()
    return sew.SewedShape()


def _closed_solid(shape):
    """The shape as a closed solid when its skin closes (else None)."""
    sol = _solids(shape)
    if sol:
        return shape
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    e = TopExp_Explorer(shape, TopAbs_SHELL)
    shells = []
    while e.More():
        shells.append(TopoDS.Shell_s(e.Current()))
        e.Next()
    if len(shells) == 1 and BRep_Tool.IsClosed_s(shells[0]):
        mk = BRepBuilderAPI_MakeSolid(shells[0])
        if mk.IsDone():
            return _oriented(mk.Solid())
    return None


#: the STEP writer's name for each unit a file can declare
_STEP_UNIT = {"mm": "MM", "m": "M", "cm": "CM", "in": "INCH"}


def write_step_like(shape, dest, source) -> None:
    """The shape written as STEP in the unit `source` declares (cad/unit_evidence.parser_applied_unit), so the body
    file reads back in exactly the coordinates the upload read in, under the same confirmed unit."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Controller, STEPControl_Writer

    from meshpipeline.cad.unit_evidence import parser_applied_unit
    unit = _STEP_UNIT.get(str(getattr(parser_applied_unit(source), "value", "mm")), "MM")
    STEPControl_Controller.Init_s()
    before = Interface_Static.IVal_s("write.step.unit")
    set_step_unit(unit)
    try:
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        if w.Write(str(dest)) != IFSelect_RetDone:
            raise RuntimeError("the body could not be written")
    finally:
        Interface_Static.SetIVal_s("write.step.unit", before)


def set_step_unit(name: str) -> None:
    """The STEP writer's unit set by name ("MM", "M", ...). The writer reads the setting's NUMBER: setting its text
    alone leaves files in millimetres, so the number whose text is `name` is looked up and set."""
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Controller
    STEPControl_Controller.Init_s()          # the STEP settings exist only once the STEP controller is set up
    for i in range(1, 16):
        if Interface_Static.SetIVal_s("write.step.unit", i) and Interface_Static.CVal_s("write.step.unit") == name:
            return
    Interface_Static.SetIVal_s("write.step.unit", 2)       # not a unit the writer knows: millimetres


def extract_body(source, dest, *, up_axis: int = 2, reading: AirRegion | None = None) -> dict:
    """AIR-tmp4/5: the body of a file read as the air round a part, written to `dest` (STEP, the source's unit):
    the hollow as a solid, a half body mirrored whole on its symmetry plane, stray sheets left out. Returns
    {"found", "path" (None when nothing was written), "closed", "mirrored", "reading", "words"}; never raises."""
    from pathlib import Path
    try:
        from meshpipeline.cad.scout import read_cad
        shape = read_cad(source)
        r = reading if reading is not None else read(shape, up_axis=up_axis)
        if not r.found:
            return {"found": False, "path": None, "reading": r, "words": r.reason}
        body, why = body_shape(shape, r)
        sym = [s for s in r.sheets if s.role == "symmetry" and s.normal]
        twin = False
        if len(sym) == 1:
            body = mirrored(body, sym[0])
            twin = True
        solid = _closed_solid(body)
        if solid is not None:
            body = solid
        write_step_like(body, Path(dest), source)
        return {"found": True, "path": str(dest), "closed": solid is not None, "mirrored": twin, "reading": r,
                "words": "" if solid is not None else (why or "the body's faces do not close")}
    except Exception as exc:  # noqa: BLE001 - the file is then meshed as uploaded, as before
        logger.warning("air region: the body was not extracted (%s)", exc, exc_info=True)
        return {"found": False, "path": None, "reading": None, "words": f"not extracted: {type(exc).__name__}"}


def user_line(rec: dict, *, to_mm: float = 1.0) -> str:
    """AIR-tmp4: the one plain line the user reads: their file was read as the air round the part, the part's size and
    the enclosure's apart, and what was done with the rest."""
    r: AirRegion | None = rec.get("reading")
    if r is None or not r.found:
        return ""

    def n(v: float) -> str:
        v = float(v) * to_mm
        return f"{v:,.0f}" if v >= 100 else f"{v:.3g}"
    size = list(r.body_size)
    sym = r.roles("symmetry")
    if rec.get("mirrored") and sym and sym[0].normal:
        size[int(np.argmax(np.abs(sym[0].normal)))] *= 2.0      # the whole part, as it is meshed
    body = " x ".join(n(v) for v in size)
    box = " x ".join(n(v) for v in r.enclosure_size)
    if r.kind.startswith("solid") or r.kind == "sheets_closed":
        line = (f"Your file was read as the air around the part, not the part itself: the part is {body} mm, the air "
                f"box round it {box} mm. I mesh the part with a far field of my own.")
    else:
        k = len(r.roles("reference"))
        line = (f"Your file holds the part ({body} mm) and {k} large flat sheet{'s' if k != 1 else ''} ({box} mm) "
                "that are not part of it; I left the sheets out.")
    if rec.get("mirrored"):
        line += " The part was cut in half on a flat face; I mirrored it to make the whole part."
    return line


__all__ = ["ASK", "FILL_MIN", "RATIO_ASK", "RATIO_SURE", "RULE", "SURE", "AirRegion", "Sheet", "body_shape",
           "extract_body", "mirrored", "read", "set_step_unit", "user_line", "write_step_like"]
