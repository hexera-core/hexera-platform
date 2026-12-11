# Responsibility: Read a Rhino .3dm as exact CAD: its Breps, extrusions and surfaces become OpenCASCADE faces, edges and solids, written as one STEP.
# Owns: the openNURBS Brep topology read (vertices, edges, trims, loops, faces from each object's own serialised bytes), the NURBS -> OpenCASCADE conversion (knots, weights, orientation), the per-object fallback to the triangles the file stores, and the words that say which objects fell back.
# Boundaries: the file's own numbers, never scaled (the unit is the file's, read by cad/ingest/units.py); no repair beyond what OpenCASCADE's ShapeFix does to finish a face (its curves on the surface, its tolerances); one bad object never ends the read.
# Collaborates with: rhino3dm (openNURBS, MIT) for the file and the curve / surface data it exposes; cad/ingest/canonical.py (the caller); cad/ingest/readers.py (the stored triangles); OCP (OpenCASCADE).
"""Rhino .3dm -> exact OpenCASCADE shapes.

rhino3dm exposes a Brep's faces, edges, vertices and untrimmed surfaces, but not its trimming loops
(which edges bound which face, in what order and direction). Those are read from the object's own
openNURBS serialisation (`Brep.Encode()`), whose layout is ON_Brep::Write in opennurbs_brep_io.cpp:
three geometry arrays (2d curves, 3d curves, surfaces) and then the topology arrays (vertices,
edges, trims, loops, faces), each in a length-prefixed chunk. The topology is parsed, and each
trim's 2d curve is decoded back through rhino3dm; every 3d curve and surface comes from rhino3dm.

Each face is built on its exact NURBS surface, bounded by the file's own edges (shared between the
faces that meet there, so the faces are joined as Rhino joined them - nothing is sewn), in the loop
order and direction the file gives, each edge laid on the face by the trim's own 2d curve. Only
when that build fails is each edge projected onto its faces instead (ShapeFix), and only when that
fails too is the object carried as its triangles (rules RHINO-1..3 in docs/RULES.md).
"""
from __future__ import annotations

import math
import struct
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# openNURBS chunk type codes (opennurbs_3dm.h)
TCODE_SHORT = 0x80000000
TCODE_OPENNURBS_CLASS = 0x00027FFA
TCODE_OPENNURBS_CLASS_UUID = 0x0002FFFB
TCODE_OPENNURBS_CLASS_DATA = 0x0002FFFC
#: ON_Brep's class id (ON_OBJECT_IMPLEMENT(ON_Brep, ..., "60B5DBC5-E660-11d3-BFE4-0010830122F0"))
BREP_CLASS_ID = uuid.UUID("60b5dbc5-e660-11d3-bfe4-0010830122f0")

# ON_BrepTrim::TYPE and ON_BrepLoop::TYPE
TRIM_SINGULAR = 4
TRIM_CRVONSRF = 5
TRIM_PTONSRF = 6
LOOP_OUTER = 1
LOOP_INNER = 2
LOOP_SLIT = 3

#: Above this many triangles in all, the objects that fall back to triangles are not carried as
#: faceted solids beside the exact ones (each triangle would be a CAD face); see read_3dm_cad.
FALLBACK_MAX_TRIANGLES = 20_000
#: A file's absolute tolerance outside this range is not a tolerance anyone set; 0.001 is Rhino's
#: own default for a millimetre model.
_TOL_RANGE = (1e-7, 1.0)
_DEFAULT_TOL = 1e-3


class RhinoCadError(ValueError):
    """An object (or the file) that cannot be read as exact CAD. The message is plain words."""


# --------------------------------------------------------------------------------------------
# The topology of one Brep, from its openNURBS bytes (pure Python, no rhino3dm needed)
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Vertex:
    point: tuple[float, float, float]
    tol: float


@dataclass(frozen=True)
class Edge:
    curve: int                      # index into the Brep's 3d curves (m_C3)
    vertices: tuple[int, int]       # start, end (the same for a closed edge)
    tol: float


@dataclass(frozen=True)
class Trim:
    edge: int                       # -1: a singular trim (a surface pole), no edge
    rev3d: bool                     # the trim runs against its edge's direction
    kind: int
    loop: int
    curve2d: int = -1               # index into the Brep's 2d curves (m_C2)
    #: the part of that curve the trim uses, and whether it runs it backwards (ON_CurveProxy)
    proxy: tuple[float, float] = (0.0, 0.0)
    proxy_reversed: bool = False
    vertices: tuple[int, int] = (-1, -1)


@dataclass(frozen=True)
class Loop:
    trims: tuple[int, ...]
    kind: int
    face: int


@dataclass(frozen=True)
class Face:
    loops: tuple[int, ...]
    surface: int                    # index into the Brep's surfaces (m_S)
    rev: bool                       # the face's normal is opposite its surface's


@dataclass(frozen=True)
class BrepTopology:
    vertices: tuple[Vertex, ...]
    edges: tuple[Edge, ...]
    trims: tuple[Trim, ...]
    loops: tuple[Loop, ...]
    faces: tuple[Face, ...]
    #: each 2d trim curve as its own openNURBS object bytes (None: a null curve), for rhino3dm to
    #: decode - the curves are polymorphic (NURBS, line, polyline, arc, poly-curve)
    curves2d: tuple[bytes | None, ...] = ()


class _Bytes:
    """A cursor over an openNURBS archive buffer (little-endian; chunk lengths are 8 bytes from
    archive version 50 on, 4 before)."""

    def __init__(self, data: bytes, *, big_chunks: bool):
        self.data, self.pos, self.big = data, 0, big_chunks

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise RhinoCadError("the object's data ends early")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def u8(self) -> int:
        return self.take(1)[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def f64(self, n: int = 1):
        vals = struct.unpack(f"<{n}d", self.take(8 * n))
        return vals[0] if n == 1 else vals

    def ints(self) -> tuple[int, ...]:
        n = self.i32()
        if n < 0 or n > (len(self.data) - self.pos) // 4:
            raise RhinoCadError("the object's data is damaged")
        return struct.unpack(f"<{n}i", self.take(4 * n)) if n else ()

    def chunk(self) -> tuple[int, int]:
        """(typecode, end position) of the chunk starting here; the cursor moves into its body."""
        typecode = self.u32()
        if typecode & TCODE_SHORT:          # a short chunk carries a value, not a body
            self.take(8 if self.big else 4)
            return typecode, self.pos
        length = struct.unpack("<q" if self.big else "<i", self.take(8 if self.big else 4))[0]
        end = self.pos + length
        if length < 0 or end > len(self.data):
            raise RhinoCadError("the object's data is damaged")
        return typecode, end


def _array(r: _Bytes, read_one) -> tuple:
    _tc, end = r.chunk()
    major = r.u8() >> 4
    if major != 1:
        raise RhinoCadError("the object was written by an openNURBS this reader does not know")
    n = r.i32()
    if n < 0:
        raise RhinoCadError("the object's data is damaged")
    items = tuple(read_one(r) for _ in range(n))
    r.pos = end                       # later minor versions append (face ids, colours)
    return items


def _vertex(r: _Bytes) -> Vertex:
    r.i32()
    point = r.f64(3)
    r.ints()
    return Vertex(point=tuple(point), tol=r.f64())


def _edge(r: _Bytes) -> Edge:
    r.i32()
    c3i = r.i32()
    r.i32()                           # proxy reversed: rhino3dm's edge curve already applies it
    r.f64(2)                          # proxy domain
    v0, v1 = r.i32(), r.i32()
    r.ints()                          # trims
    tol = r.f64()
    r.f64(2)                          # domain (archive version >= 3)
    return Edge(curve=c3i, vertices=(v0, v1), tol=tol)


def _trim(r: _Bytes) -> Trim:
    r.i32()                           # index
    c2i = r.i32()
    proxy = r.f64(2)
    ei = r.i32()
    v0, v1 = r.i32(), r.i32()
    rev3d = r.i32() != 0
    kind = r.i32()
    r.i32()                           # iso
    li = r.i32()
    r.f64(2)                          # tolerances
    r.f64(2)                          # domain (the trim's own parameters, not its shape)
    flags = r.take(8)
    r.take(24)                        # reserved
    r.f64(2)                          # legacy tolerances
    return Trim(edge=ei, rev3d=rev3d, kind=kind, loop=li, curve2d=c2i, proxy=tuple(proxy),
                proxy_reversed=flags[0] == 1, vertices=(v0, v1))


def _object_blobs(r: _Bytes) -> tuple[bytes | None, ...]:
    """An ON_CurveArray / ON_SurfaceArray chunk: each element is a flag and, when set, one
    polymorphic object written by WriteObject (a class chunk) - kept as its bytes."""
    _tc, end = r.chunk()
    if r.u8() >> 4 != 1:
        raise RhinoCadError("the object was written by an openNURBS this reader does not know")
    n = r.i32()
    if n < 0:
        raise RhinoCadError("the object's data is damaged")
    out: list[bytes | None] = []
    for _ in range(n):
        if r.i32() == 0:
            out.append(None)
            continue
        start = r.pos
        _tc2, obj_end = r.chunk()
        out.append(r.data[start:obj_end])
        r.pos = obj_end
    r.pos = end
    return tuple(out)


def _loop(r: _Bytes) -> Loop:
    r.i32()
    trims = r.ints()
    kind = r.i32()
    return Loop(trims=tuple(trims), kind=kind, face=r.i32())


def _face(r: _Bytes) -> Face:
    r.i32()
    loops = r.ints()
    si = r.i32()
    rev = r.i32() != 0
    r.i32()                           # material channel
    return Face(loops=tuple(loops), surface=si, rev=rev)


def parse_brep_topology(data: bytes, archive3dm: int) -> BrepTopology:
    """The topology of the ON_Brep serialised in `data` (what rhino3dm's `Brep.Encode()` carries,
    base64-decoded): ON_BinaryArchive::WriteObject's class chunk around ON_Brep::Write."""
    if archive3dm < 3:
        raise RhinoCadError("the object was written by Rhino 2 or older")
    r = _Bytes(data, big_chunks=archive3dm >= 50)
    tc, end = r.chunk()
    if tc != TCODE_OPENNURBS_CLASS:
        raise RhinoCadError("the object's data is not an openNURBS object")
    tc, uend = r.chunk()
    if tc != TCODE_OPENNURBS_CLASS_UUID:
        raise RhinoCadError("the object's data is not an openNURBS object")
    if uuid.UUID(bytes_le=r.take(16)) != BREP_CLASS_ID:
        raise RhinoCadError("the object is not a Brep")
    r.pos = uend
    tc, _dend = r.chunk()
    if tc != TCODE_OPENNURBS_CLASS_DATA:
        raise RhinoCadError("the object's data is not an openNURBS object")
    if r.u8() >> 4 != 3:
        raise RhinoCadError("the Brep was written by an openNURBS this reader does not know")
    curves2d = _object_blobs(r)
    for _ in range(2):                # 3d curves, surfaces: rhino3dm gives these itself
        _tc, skip_to = r.chunk()
        r.pos = skip_to
    vertices = _array(r, _vertex)
    edges = _array(r, _edge)
    trims = _array(r, _trim)
    loops = _array(r, _loop)
    faces = _array(r, _face)
    topo = BrepTopology(vertices=vertices, edges=edges, trims=trims, loops=loops, faces=faces,
                        curves2d=curves2d)
    _check_indices(topo)
    return topo


def _check_indices(t: BrepTopology) -> None:
    nv, ne, nt, nl = len(t.vertices), len(t.edges), len(t.trims), len(t.loops)
    nc2 = len(t.curves2d)
    ok = (all(0 <= v < nv for e in t.edges for v in e.vertices)
          and all(-1 <= tr.edge < ne for tr in t.trims)
          and all(tr.curve2d < nc2 for tr in t.trims)
          and all(-1 <= v < nv for tr in t.trims for v in tr.vertices)
          and all(0 <= i < nt for lp in t.loops for i in lp.trims)
          and all(0 <= i < nl for f in t.faces for i in f.loops))
    if not ok:
        raise RhinoCadError("the Brep's topology points outside itself")


def oriented_loop(topo: BrepTopology, loop_index: int) -> list[tuple[int, bool]]:
    """(edge, reversed) in the order the loop runs: each trim uses its edge against the edge's own
    direction when rev3d is set. Singular trims (a pole of a sphere or cone) have no edge and are
    left out - OpenCASCADE adds the degenerate edge there itself."""
    out = []
    for ti in topo.loops[loop_index].trims:
        tr = topo.trims[ti]
        if tr.edge < 0 or tr.kind in (TRIM_SINGULAR, TRIM_CRVONSRF, TRIM_PTONSRF):
            continue
        out.append((tr.edge, tr.rev3d))
    return out


def pcurve_runs_backwards(trim: Trim) -> bool:
    """Whether a trim's 2d curve, taken as stored, runs against its edge: the trim reads its curve
    backwards when proxy_reversed, and runs against the edge when rev3d - two reversals cancel.
    OpenCASCADE keeps every curve of an edge running the edge's way."""
    return trim.proxy_reversed != trim.rev3d


def linear_knots(values, a: float, b: float) -> list[float]:
    """Knot values moved linearly onto [a, b] (the curve's shape is unchanged, only its parameter):
    a trim's parameters made to span its edge's, so OpenCASCADE starts from the same range."""
    v0, v1 = float(values[0]), float(values[-1])
    if not v1 > v0 or not b > a:
        raise RhinoCadError("a curve has an empty domain")
    s = (b - a) / (v1 - v0)
    out = [a + (float(v) - v0) * s for v in values]
    out[0], out[-1] = a, b
    return out


def face_loops(topo: BrepTopology, face_index: int) -> list[int]:
    """The loops that bound a face (outer first, as the file stores them); curves and points
    drawn on a face are not boundaries."""
    return [li for li in topo.faces[face_index].loops
            if topo.loops[li].kind in (LOOP_OUTER, LOOP_INNER, LOOP_SLIT)]


# --------------------------------------------------------------------------------------------
# openNURBS NURBS -> OpenCASCADE B-spline (pure math, then the OCP objects)
# --------------------------------------------------------------------------------------------

def occ_knots(knots, *, rel_tol: float = 1e-12) -> tuple[list[float], list[int]]:
    """openNURBS stores order + cv_count - 2 knots: the textbook vector without its first and last
    knot, which no point of the curve depends on. OpenCASCADE wants the full vector as distinct
    values with multiplicities, so the two end knots are put back (as copies of their neighbours)
    and equal values are merged."""
    ks = [float(k) for k in knots]
    if not ks:
        raise RhinoCadError("a curve or surface has no knots")
    full = [ks[0], *ks, ks[-1]]
    span = abs(full[-1] - full[0]) or 1.0
    values: list[float] = []
    mults: list[int] = []
    for k in full:
        if values and k < values[-1] - rel_tol * span:
            raise RhinoCadError("a knot vector decreases")
        if values and abs(k - values[-1]) <= rel_tol * span:
            mults[-1] += 1
        else:
            values.append(k)
            mults.append(1)
    return values, mults


def euclidean(cv4) -> tuple[tuple[float, float, float], float]:
    """openNURBS control points are homogeneous (x*w, y*w, z*w, w); OpenCASCADE takes the point and
    its weight apart."""
    x, y, z, w = (float(v) for v in cv4)
    if not w > 0.0:
        raise RhinoCadError("a control point has a weight of zero or less")
    return (x / w, y / w, z / w), w


def _check_counts(n_cv: int, order: int, mults: list[int]) -> None:
    if order < 2 or n_cv < order or sum(mults) != n_cv + order:
        raise RhinoCadError("a curve or surface has inconsistent knots")


def occ_bspline_curve(order: int, knots, cvs4):
    from OCP.Geom import Geom_BSplineCurve
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array1OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

    values, mults = occ_knots(knots)
    _check_counts(len(cvs4), order, mults)
    poles = TColgp_Array1OfPnt(1, len(cvs4))
    weights = TColStd_Array1OfReal(1, len(cvs4))
    rational = False
    for i, cv in enumerate(cvs4, start=1):
        p, w = euclidean(cv)
        poles.SetValue(i, gp_Pnt(*p))
        weights.SetValue(i, w)
        rational = rational or abs(w - 1.0) > 1e-12
    kn = TColStd_Array1OfReal(1, len(values))
    mu = TColStd_Array1OfInteger(1, len(values))
    for i, (v, m) in enumerate(zip(values, mults), start=1):
        kn.SetValue(i, v)
        mu.SetValue(i, m)
    c = Geom_BSplineCurve(poles, weights, kn, mu, order - 1, False) if rational else         Geom_BSplineCurve(poles, kn, mu, order - 1, False)
    return _clamped_curve(c, mults, order)


def _clamped_curve(c, mults, order):
    """An openNURBS periodic curve keeps unclamped end knots; STEP readers do not all take those
    back the same, so the curve is clamped at its own ends - same shape, same parameters."""
    if mults[0] < order or mults[-1] < order:
        c.Segment(c.FirstParameter(), c.LastParameter())
    return c


def occ_bspline_surface(order_u: int, order_v: int, knots_u, knots_v, grid4):
    """grid4[i][j]: the homogeneous control point i along u, j along v."""
    from OCP.Geom import Geom_BSplineSurface
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal, TColStd_Array2OfReal

    nu, nv = len(grid4), len(grid4[0]) if grid4 else 0
    uval, umul = occ_knots(knots_u)
    vval, vmul = occ_knots(knots_v)
    _check_counts(nu, order_u, umul)
    _check_counts(nv, order_v, vmul)
    poles = TColgp_Array2OfPnt(1, nu, 1, nv)
    weights = TColStd_Array2OfReal(1, nu, 1, nv)
    rational = False
    for i in range(nu):
        for j in range(nv):
            p, w = euclidean(grid4[i][j])
            poles.SetValue(i + 1, j + 1, gp_Pnt(*p))
            weights.SetValue(i + 1, j + 1, w)
            rational = rational or abs(w - 1.0) > 1e-12

    def arrays(values, mults):
        kn = TColStd_Array1OfReal(1, len(values))
        mu = TColStd_Array1OfInteger(1, len(values))
        for k, (v, m) in enumerate(zip(values, mults), start=1):
            kn.SetValue(k, v)
            mu.SetValue(k, m)
        return kn, mu

    uk, um = arrays(uval, umul)
    vk, vm = arrays(vval, vmul)
    srf = Geom_BSplineSurface(poles, weights, uk, vk, um, vm, order_u - 1, order_v - 1,
                              False, False) if rational else         Geom_BSplineSurface(poles, uk, vk, um, vm, order_u - 1, order_v - 1, False, False)
    if umul[0] < order_u or umul[-1] < order_u or vmul[0] < order_v or vmul[-1] < order_v:
        u0, u1, v0, v1 = srf.Bounds()
        srf.Segment(u0, u1, v0, v1)     # clamped at its own ends, as for a curve
    return srf


def occ_bspline_curve2d(order: int, knots, cvs4):
    """A 2d openNURBS curve (its control points carry z = 0) as an OpenCASCADE 2d B-spline."""
    from OCP.Geom2d import Geom2d_BSplineCurve
    from OCP.gp import gp_Pnt2d
    from OCP.TColgp import TColgp_Array1OfPnt2d
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

    values, mults = occ_knots(knots)
    _check_counts(len(cvs4), order, mults)
    poles = TColgp_Array1OfPnt2d(1, len(cvs4))
    weights = TColStd_Array1OfReal(1, len(cvs4))
    rational = False
    for i, cv in enumerate(cvs4, start=1):
        p, w = euclidean(cv)
        poles.SetValue(i, gp_Pnt2d(p[0], p[1]))
        weights.SetValue(i, w)
        rational = rational or abs(w - 1.0) > 1e-12
    kn = TColStd_Array1OfReal(1, len(values))
    mu = TColStd_Array1OfInteger(1, len(values))
    for i, (v, m) in enumerate(zip(values, mults), start=1):
        kn.SetValue(i, v)
        mu.SetValue(i, m)
    c = Geom2d_BSplineCurve(poles, weights, kn, mu, order - 1, False) if rational else         Geom2d_BSplineCurve(poles, kn, mu, order - 1, False)
    return _clamped_curve(c, mults, order)


def _onto_range(curve2d, a: float, b: float):
    """The same 2d B-spline with its parameter moved linearly onto [a, b]."""
    from OCP.TColStd import TColStd_Array1OfReal

    n = curve2d.NbKnots()
    new = linear_knots([curve2d.Knot(i) for i in range(1, n + 1)], a, b)
    arr = TColStd_Array1OfReal(1, n)
    for i, v in enumerate(new, start=1):
        arr.SetValue(i, v)
    curve2d.SetKnots(arr)
    return curve2d


class _Surface:
    """One Brep surface: its OpenCASCADE NURBS, and how a point of the file's trims (in the
    surface's own parameters) lands on that NURBS. Most Rhino surfaces ARE NURBS, so the map is
    the identity and a trim is used exactly; a revolved or swept surface's NURBS form runs at
    another pace (an arc's rational parameter is not its angle), so its trims are carried over
    point by point."""

    def __init__(self, srf):
        self.srf = srf
        self.ns = srf.ToNurbsSurface()
        self.occ = _surface_of(self.ns)
        self.identity = self._is_identity()

    def _is_identity(self) -> bool:
        du, dv = self.srf.Domain(0), self.srf.Domain(1)
        span = max(abs(du.T1 - du.T0), abs(dv.T1 - dv.T0), 1e-300)
        for a in (0.0, 0.1, 0.37, 0.5, 0.83, 1.0):
            for c in (0.0, 0.29, 0.5, 0.71, 1.0):
                u = du.T0 + (du.T1 - du.T0) * a
                v = dv.T0 + (dv.T1 - dv.T0) * c
                ok, s, t = self.srf.GetNurbsFormParameterFromSurfaceParameter(u, v)
                if not ok or abs(s - u) > 1e-11 * span or abs(t - v) > 1e-11 * span:
                    return False
        return True

    def nurbs_uv(self, u: float, v: float) -> tuple[float, float]:
        ok, s, t = self.srf.GetNurbsFormParameterFromSurfaceParameter(u, v)
        if not ok:
            raise RhinoCadError("a trim point has no place on its surface")
        return s, t


def _decode_curve(blob: bytes, header: dict):
    import base64

    import rhino3dm

    obj = rhino3dm.CommonObject.Decode({**header, "data": base64.b64encode(blob).decode()})
    if obj is None or not hasattr(obj, "ToNurbsCurve"):
        raise RhinoCadError("a trim curve could not be read")
    return obj


def _trim_pcurve(curve, trim: Trim, surface: _Surface):
    """The trim's curve on its surface's NURBS, running its edge's way (a singular trim: the
    trim's way). Exact for a NURBS surface; carried over point by point otherwise."""
    from OCP.Geom2dAPI import Geom2dAPI_Interpolate
    from OCP.gp import gp_Pnt2d
    from OCP.TColgp import TColgp_HArray1OfPnt2d

    p0, p1 = sorted(trim.proxy)
    if not p1 > p0:
        raise RhinoCadError("a trim has no length")
    backwards = pcurve_runs_backwards(trim) if trim.edge >= 0 else trim.proxy_reversed
    if surface.identity:
        nc = curve.ToNurbsCurve()
        if nc is None:
            raise RhinoCadError("a trim curve has no NURBS form")
        pts = nc.Points
        cvs = [(p.X, p.Y, p.Z, p.W) for p in (pts[i] for i in range(len(pts)))]
        c2 = occ_bspline_curve2d(nc.Order, list(nc.Knots), cvs)
        f, last = c2.FirstParameter(), c2.LastParameter()
        tiny = 1e-12 * max(1.0, abs(last - f))
        if p0 > f + tiny or p1 < last - tiny:
            c2.Segment(max(p0, f), min(p1, last))
        if backwards:
            c2.Reverse()
        return c2
    n = max(24, min(400, 6 * max(1, int(curve.SpanCount)) + 1))
    ts = [p0 + (p1 - p0) * k / (n - 1) for k in range(n)]
    if backwards:
        ts.reverse()
    uv = []
    for t in ts:
        p = curve.PointAt(t)
        s, w = surface.nurbs_uv(p.X, p.Y)
        if uv and abs(uv[-1][0] - s) + abs(uv[-1][1] - w) < 1e-14:
            continue
        uv.append((s, w))
    if len(uv) < 2:
        raise RhinoCadError("a trim has no length")
    arr = TColgp_HArray1OfPnt2d(1, len(uv))
    for i, (s, w) in enumerate(uv, start=1):
        arr.SetValue(i, gp_Pnt2d(s, w))
    interp = Geom2dAPI_Interpolate(arr, False, 1e-12)
    interp.Perform()
    if not interp.IsDone():
        raise RhinoCadError("a trim could not be carried onto its surface")
    return interp.Curve()


def _curve_of(nc):
    if nc is None:
        raise RhinoCadError("an edge has no curve")
    pts = nc.Points
    cvs = [(p.X, p.Y, p.Z, p.W) for p in (pts[i] for i in range(len(pts)))]
    return occ_bspline_curve(nc.Order, list(nc.Knots), cvs)


def _surface_of(ns):
    if ns is None:
        raise RhinoCadError("a face has no surface")
    pts = ns.Points
    nu, nv = pts.CountU, pts.CountV
    grid = []
    for i in range(nu):
        row = []
        for j in range(nv):
            p = pts.GetControlPoint(i, j)
            row.append((p.X, p.Y, p.Z, p.W))
        grid.append(row)
    return occ_bspline_surface(ns.OrderU, ns.OrderV, list(ns.KnotsU), list(ns.KnotsV), grid)


# --------------------------------------------------------------------------------------------
# One Brep -> one OpenCASCADE shape
# --------------------------------------------------------------------------------------------

def _encoded(brep) -> tuple[BrepTopology, dict]:
    import base64

    enc = brep.Encode()
    header = {k: enc[k] for k in ("version", "archive3dm", "opennurbs") if k in enc}
    return (parse_brep_topology(base64.b64decode(enc["data"]), int(enc.get("archive3dm", 60))),
            header)


def brep_topology(brep) -> BrepTopology:
    return _encoded(brep)[0]


def brep_to_occ(brep, tol: float):
    """The Brep as an OpenCASCADE solid (when its faces close) or shell, each face on its exact
    surface, bounded by the file's own edges (shared as the file shares them) and the file's own
    trim curves. When those trims cannot be used, the edges are laid onto the surfaces by
    OpenCASCADE instead (as for an IGES without trim curves). Raises RhinoCadError when neither
    gives every face as the file has it - the caller then falls back for the whole object."""
    topo, header = _encoded(brep)
    if not topo.faces:
        raise RhinoCadError("the Brep has no faces")
    if len(topo.faces) != len(brep.Faces) or len(topo.edges) != len(brep.Edges):
        raise RhinoCadError("the Brep's topology does not match its faces")
    try:
        return _build(brep, topo, header, tol, exact_trims=True)
    except Exception as exc:  # noqa: BLE001 - the projected build is the second way
        first = exc
    try:
        return _build(brep, topo, header, tol, exact_trims=False)
    except Exception as exc:  # noqa: BLE001
        raise RhinoCadError(f"{first}; laid on by projection: {exc}") from exc


def _build(brep, topo: BrepTopology, header: dict, tol: float, *, exact_trims: bool):
    from OCP.BRep import BRep_Builder
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.gp import gp_Pnt
    from OCP.ShapeFix import ShapeFix_Shape
    from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
    from OCP.TopoDS import (
        TopoDS_Edge,
        TopoDS_Face,
        TopoDS_Shell,
        TopoDS_Vertex,
        TopoDS_Wire,
    )

    b = BRep_Builder()

    verts = []
    for v in topo.vertices:
        tv = TopoDS_Vertex()
        b.MakeVertex(tv, gp_Pnt(*v.point), max(v.tol, tol))
        verts.append(tv)

    vtol = [max(v.tol, tol) for v in topo.vertices]
    edges = []
    ranges = []
    for ei, e in enumerate(topo.edges):
        curve = _curve_of(brep.Edges[ei].ToNurbsCurve())
        p0, p1 = curve.FirstParameter(), curve.LastParameter()
        i0, i1 = e.vertices
        a, z = curve.Value(p0), curve.Value(p1)
        pa, pz = gp_Pnt(*topo.vertices[i0].point), gp_Pnt(*topo.vertices[i1].point)
        if a.Distance(pa) + z.Distance(pz) > a.Distance(pz) + z.Distance(pa) + tol:
            raise RhinoCadError("an edge runs against its vertices")
        te = TopoDS_Edge()
        b.MakeEdge(te, curve, max(e.tol, tol))
        b.Add(te, verts[i0].Oriented(TopAbs_FORWARD))
        b.Add(te, verts[i1].Oriented(TopAbs_REVERSED))
        b.Range(te, p0, p1)
        # a vertex stays where the file puts it; its tolerance covers the curves' ends
        vtol[i0] = max(vtol[i0], a.Distance(pa) * 1.01 + tol)
        vtol[i1] = max(vtol[i1], z.Distance(pz) * 1.01 + tol)
        edges.append(te)
        ranges.append((p0, p1))
    for v, t in zip(verts, vtol):
        b.UpdateVertex(v, t)

    surfaces: dict[int, _Surface] = {}
    curves: dict[int, object] = {}

    def surface(si: int) -> _Surface:
        if si not in surfaces:
            if not 0 <= si < len(brep.Surfaces):
                raise RhinoCadError("a face points at no surface")
            surfaces[si] = _Surface(brep.Surfaces[si])
        return surfaces[si]

    def curve2d(ci: int):
        if ci not in curves:
            blob = topo.curves2d[ci] if 0 <= ci < len(topo.curves2d) else None
            if blob is None:
                raise RhinoCadError("a trim has no curve")
            curves[ci] = _decode_curve(blob, header)
        return curves[ci]

    shell = TopoDS_Shell()
    b.MakeShell(shell)
    n_wires = 0
    faced: set[int] = set()
    for fi, f in enumerate(topo.faces):
        srf = surface(f.surface)
        tf = TopoDS_Face()
        # OpenCASCADE keys an edge's curve on a face by the face's surface: two faces cut from one
        # Rhino surface (either side of where a closed surface meets itself) each get their own
        # copy, or the second face's curve for a shared edge would replace the first's
        b.MakeFace(tf, srf.occ if f.surface not in faced else _surface_of(srf.ns), tol)
        faced.add(f.surface)
        on_face: dict[int, dict[bool, object]] = {}     # edge -> {reversed use: its pcurve}
        for li in face_loops(topo, fi):
            tw = TopoDS_Wire()
            b.MakeWire(tw)
            n_used = 0
            for ti in topo.loops[li].trims:
                tr = topo.trims[ti]
                if tr.kind in (TRIM_CRVONSRF, TRIM_PTONSRF):
                    continue
                if tr.edge < 0:
                    if not exact_trims or tr.kind != TRIM_SINGULAR or tr.vertices[0] < 0:
                        continue            # OpenCASCADE adds the pole's edge itself
                    pc = _trim_pcurve(curve2d(tr.curve2d), tr, srf)
                    de = TopoDS_Edge()
                    b.MakeEdge(de)
                    b.UpdateEdge(de, pc, tf, tol)
                    b.Range(de, pc.FirstParameter(), pc.LastParameter())
                    b.Degenerated(de, True)
                    v = verts[tr.vertices[0]]
                    b.Add(de, v.Oriented(TopAbs_FORWARD))
                    b.Add(de, v.Oriented(TopAbs_REVERSED))
                    b.Add(tw, de)
                    n_used += 1
                    continue
                e = edges[tr.edge]
                if exact_trims:
                    pc = _trim_pcurve(curve2d(tr.curve2d), tr, srf)
                    a, z = ranges[tr.edge]
                    on_face.setdefault(tr.edge, {})[tr.rev3d] = _onto_range(pc, a, z)
                b.Add(tw, e.Reversed() if tr.rev3d else e)
                n_used += 1
            if n_used:
                b.Add(tf, tw)
                n_wires += 1
        for ei, uses in on_face.items():
            e = edges[ei]
            if len(uses) == 2:          # a seam: the same edge both ways on one face
                b.UpdateEdge(e, uses[False], uses[True], tf, tol)
            else:
                b.UpdateEdge(e, next(iter(uses.values())), tf, tol)
            b.SameParameter(e, False)
        b.Add(shell, tf.Reversed() if f.rev else tf)

    if exact_trims:
        # each edge's curves on its faces were read from the file in the trims' own pace;
        # OpenCASCADE re-paces them to the edge's (and raises a tolerance only where it must)
        _same_parameter(shell, tol)
        BRepLib.UpdateTolerances_s(shell, False)
        if _count(shell, "FACE") == len(topo.faces):
            if BRepCheck_Analyzer(shell).IsValid():
                return _as_solid_if_closed(shell)
            mended = _mend_invalid_faces(shell, tol)
            if mended is not None:
                return _as_solid_if_closed(mended)

    fix = ShapeFix_Shape(shell)
    fix.SetPrecision(tol)
    fix.SetMinTolerance(min(tol, 1e-7) if tol > 1e-7 else tol)
    fix.SetMaxTolerance(max(tol * 100.0, 1e-3))
    fix.Perform()
    fixed = fix.Shape()
    faces, wires = _count(fixed, "FACE"), _count(fixed, "WIRE")
    if faces != len(topo.faces):
        raise RhinoCadError(f"{faces} of {len(topo.faces)} faces came out")
    if wires < n_wires:
        raise RhinoCadError("a face lost a boundary")
    if not BRepCheck_Analyzer(fixed).IsValid():
        raise RhinoCadError("the faces built are not valid")
    return _as_solid_if_closed(fixed)


def _same_parameter(shell, tol: float) -> int:
    """Each edge's curves on its faces re-paced to the edge's own parameter. An edge whose file
    trims OpenCASCADE cannot re-pace (a sliver edge a hundredth of a millimetre long, say) gets its
    curves on its faces laid on by projection instead - that edge only. Returns how many."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib
    from OCP.ShapeFix import ShapeFix_Edge
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    ancestors = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shell, TopAbs_EDGE, TopAbs_FACE, ancestors)
    redone = 0
    for i in range(1, ancestors.Extent() + 1):
        edge = TopoDS.Edge_s(ancestors.FindKey(i))
        if BRep_Tool.Degenerated_s(edge):
            continue
        try:
            BRepLib.SameParameter_s(edge, tol)
            continue
        except Exception:  # noqa: BLE001 - re-laid below
            pass
        fix = ShapeFix_Edge()
        seen = []
        for f in ancestors.FindFromIndex(i):
            face = TopoDS.Face_s(f)
            if any(face.IsSame(s) for s in seen):
                continue
            seen.append(face)
            seam = BRep_Tool.IsClosed_s(edge, face)
            fix.FixRemovePCurve(edge, face)
            fix.FixAddPCurve(edge, face, seam, tol)
        fix.FixSameParameter(edge)
        redone += 1
    return redone


def _mend_invalid_faces(shell, tol: float):
    """Only the faces OpenCASCADE's checker flags get its face fixer (a sliver edge shorter than
    the tolerance, say), each in place; a face the fixer would cut in two, or that stays invalid,
    gives None - the whole object is then built another way."""
    from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError
    from OCP.ShapeBuild import ShapeBuild_ReShape
    from OCP.ShapeFix import ShapeFix_Face
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    check = BRepCheck_Analyzer(shell)
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shell, TopAbs_FACE, faces)
    ctx = ShapeBuild_ReShape()
    mended = 0
    for i in range(1, faces.Extent() + 1):
        face = TopoDS.Face_s(faces.FindKey(i))
        result = check.Result(face)
        if result is None or all(s == BRepCheck_NoError for s in result.Status()):
            continue
        fix = ShapeFix_Face(face)
        fix.SetContext(ctx)
        fix.SetPrecision(tol)
        fix.SetMaxTolerance(max(tol * 100.0, 1e-3))
        fix.Perform()
        if _count(fix.Result(), "FACE") != 1:
            return None
        mended += 1
    if not mended:
        return None
    out = ctx.Apply(shell)
    if _count(out, "FACE") != faces.Extent() or not BRepCheck_Analyzer(out).IsValid():
        return None
    return out


def _count(shape, kind: str) -> int:
    from OCP import TopAbs
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, getattr(TopAbs, f"TopAbs_{kind}"), m)
    return m.Extent()


#: A NURBS face is put on a plane, cylinder, cone, sphere or torus only when that surface lies
#: within this share of the model tolerance of it everywhere (Rhino's own primitives: ~1e-12).
ANALYTIC_GAP_SHARE = 0.01


def analytic_faces(shape, tol: float):
    """(shape, faces moved). Rhino stores its planes, cylinders, spheres, cones and tori as NURBS;
    the readers after this one (face labels, holes, fillets, shell features) know them by their
    analytic surface, as a STEP from other CAD gives it. Each NURBS face that IS one, within
    ANALYTIC_GAP_SHARE of the tolerance, is put on that surface - same edges, each edge laid on it
    again - and kept only when the face stays valid with the same area; else the NURBS face
    stays. The whole shape is returned unchanged unless it stays valid."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.ShapeBuild import ShapeBuild_ReShape
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    ctx = ShapeBuild_ReShape()
    moved = 0
    for i in range(1, faces.Extent() + 1):
        face = TopoDS.Face_s(faces.FindKey(i))
        try:
            new = _analytic_face(face, tol)
        except Exception:  # noqa: BLE001 - the NURBS face stays
            new = None
        if new is not None:
            ctx.Replace(face, new)
            moved += 1
    if not moved:
        return shape, 0
    out = ctx.Apply(shape)
    if _count(out, "FACE") != faces.Extent() or not BRepCheck_Analyzer(out).IsValid():
        return shape, 0
    a0, a1 = _measure(shape)[2], _measure(out)[2]
    if abs(a1 - a0) > 1e-6 * max(abs(a0), 1e-30):
        return shape, 0
    return out, moved


def _analytic_face(face, tol: float):
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.GeomConvert import GeomConvert_SurfToAnaSurf
    from OCP.ShapeFix import ShapeFix_Edge
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FORWARD, TopAbs_WIRE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS, TopoDS_Face
    from OCP.TopTools import TopTools_IndexedMapOfShape

    srf = BRep_Tool.Surface_s(face)
    if srf is None or srf.DynamicType().Name() != "Geom_BSplineSurface":
        return None
    conv = GeomConvert_SurfToAnaSurf(srf)
    ana = conv.ConvertToAnalytical(tol * ANALYTIC_GAP_SHARE)
    if ana is None or conv.Gap() > tol * ANALYTIC_GAP_SHARE:
        return None
    fwd = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(fwd, TopAbs_EDGE, edges)
    elist = [TopoDS.Edge_s(edges.FindKey(k)) for k in range(1, edges.Extent() + 1)]
    if any(BRep_Tool.Degenerated_s(e) for e in elist):
        return None                 # a pole: its curve on the new surface is not a projection
    if not _same_side(srf, ana):
        ana.UReverse()              # the face's outside stays its outside
    if ana.IsUPeriodic():
        _seam_at_zero(ana, [e for e in elist if BRep_Tool.IsClosed_s(e, fwd)])
    b = BRep_Builder()
    nf = TopoDS_Face()
    b.MakeFace(nf, ana, TopLoc_Location(), BRep_Tool.Tolerance_s(fwd))
    exp = TopExp_Explorer(fwd, TopAbs_WIRE)
    while exp.More():
        b.Add(nf, exp.Current())
        exp.Next()
    fix = ShapeFix_Edge()
    for e in elist:
        fix.FixAddPCurve(e, nf, BRep_Tool.IsClosed_s(e, fwd), tol)
        if BRep_Tool.CurveOnSurface_s(e, nf, 0.0, 0.0) is None:
            return None
        fix.FixSameParameter(e)
    if not BRepCheck_Analyzer(nf).IsValid():
        from OCP.ShapeFix import ShapeFix_Face

        sf = ShapeFix_Face(nf)
        sf.SetPrecision(tol)
        sf.Perform()
        nf = sf.Face()
        if _count(nf, "FACE") != 1 or not BRepCheck_Analyzer(nf).IsValid():
            return None
    a0, a1 = _measure(fwd)[2], _measure(nf)[2]
    if abs(a1 - a0) > 1e-6 * max(abs(a0), 1e-30):
        return None
    return nf.Oriented(face.Orientation())


def _same_side(srf, ana) -> bool:
    """Whether the analytic surface's normal points the NURBS surface's way (at its middle)."""
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.GeomLProp import GeomLProp_SLProps

    u0, u1, v0, v1 = srf.Bounds()
    here = GeomLProp_SLProps(srf, 0.5 * (u0 + u1), 0.5 * (v0 + v1), 1, 1e-9)
    if not here.IsNormalDefined():
        return True
    proj = GeomAPI_ProjectPointOnSurf(here.Value(), ana)
    if proj.NbPoints() == 0:
        return True
    u, v = proj.LowerDistanceParameters()
    there = GeomLProp_SLProps(ana, u, v, 1, 1e-9)
    return not there.IsNormalDefined() or here.Normal().Dot(there.Normal()) >= 0.0


def _seam_at_zero(ana, seams) -> None:
    """Turn a surface closed around its axis so its own start (u = 0) lies on the face's seam edge,
    where the NURBS face had it: the face's boundary then runs from 0 to 2*pi as before."""
    from OCP.BRep import BRep_Tool
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf

    if not seams:
        return
    e = seams[0]
    c, a, b = BRep_Tool.Curve_s(e, 0.0, 0.0), *BRep_Tool.Range_s(e)
    p = c.Value(0.5 * (a + b))
    proj = GeomAPI_ProjectPointOnSurf(p, ana)
    if proj.NbPoints() == 0:
        return
    u, _v = proj.LowerDistanceParameters()
    if 1e-12 < u < 2 * math.pi - 1e-12:
        ana.Rotate(ana.Position().Axis(), u)


def _as_solid_if_closed(shape):
    """Each closed shell becomes a solid, outward; open ones stay shells (MESH-1 sews them later)."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    shells = []
    exp = TopExp_Explorer(shape, TopAbs_SHELL)
    while exp.More():
        shells.append(TopoDS.Shell_s(exp.Current()))
        exp.Next()
    out = []
    for sh in shells:
        if BRep_Tool.IsClosed_s(sh):
            fs = ShapeFix_Solid()
            solid = fs.SolidFromShell(sh)
            if not solid.IsNull() and BRepCheck_Analyzer(solid).IsValid() \
                    and _volume(solid) > 0.0:
                out.append(solid)
                continue
        out.append(sh)
    if len(out) == 1:
        return out[0]
    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    for s in out:
        b.Add(comp, s)
    return comp


#: Relative accuracy asked of OCC's area/volume integration: its default rule is ~1% off on a
#: curved NURBS face, enough to call a sound STEP read-back different (and split a sphere).
_GPROP_EPS = 1e-7


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p, _GPROP_EPS)
    return float(p.Mass())


def _measure(shape) -> tuple[int, int, float, float]:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    area = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, area, _GPROP_EPS)
    return _count(shape, "FACE"), _count(shape, "WIRE"), float(area.Mass()), abs(_volume(shape))


def reads_back_the_same(shape) -> bool:
    """Whether the shape, written as STEP and read back by OpenCASCADE's own STEP reader (what
    every later stage does), is the same shape: as many faces and boundaries, the same area and
    volume to 0.1 %. A face closed on itself with a hole in it can come back cut and shrunk."""
    import tempfile

    from meshpipeline.cad.ingest.cad import read_step, write_step

    with tempfile.TemporaryDirectory(prefix="rhino3dm_") as tmp:
        path = Path(tmp) / "body.step"
        write_step(shape, path)
        back = read_step(path)
    f0, w0, a0, v0 = _measure(shape)
    f1, w1, a1, v1 = _measure(back)

    def near(x, y):
        return abs(x - y) <= 1e-3 * max(abs(x), abs(y), 1e-300)

    return f0 == f1 and w0 == w1 and near(a0, a1) and (v0 < 1e-300 or near(v0, v1))


def step_safe(shape) -> tuple[object, int]:
    """The body as it will survive the STEP every later stage reads: as built when it reads back
    the same; else with its closed faces cut once along their seam (each such face becomes two,
    the same surface - OpenCASCADE's STEP reader takes those back exactly). Returns the body and
    how many faces were added; raises when neither reads back the same."""
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed

    if reads_back_the_same(shape):
        return shape, 0
    div = ShapeUpgrade_ShapeDivideClosed(shape)
    div.SetNbSplitPoints(1)
    div.Perform()
    split = div.Result()
    if reads_back_the_same(split):
        return _as_solid_if_closed(split), _count(split, "FACE") - _count(shape, "FACE")
    raise RhinoCadError("the faces do not survive the STEP file")


def triangles_to_occ(points, tris):
    """Triangles as planar OpenCASCADE faces sharing their edges (no sewing needed), a solid when
    they close. For the objects that are meshes in the file, or whose exact surfaces failed."""
    import numpy as np
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.ShapeFix import ShapeFix_Shell
    from OCP.TopoDS import TopoDS_Shell, TopoDS_Vertex, TopoDS_Wire

    b = BRep_Builder()
    verts: dict[int, object] = {}
    edges: dict[tuple[int, int], object] = {}

    def vertex(i):
        if i not in verts:
            v = TopoDS_Vertex()
            b.MakeVertex(v, gp_Pnt(*map(float, points[i])), 1e-7)
            verts[i] = v
        return verts[i]

    def edge(i, j):
        key = (min(i, j), max(i, j))
        if key not in edges:
            edges[key] = BRepBuilderAPI_MakeEdge(vertex(key[0]), vertex(key[1])).Edge()
        e = edges[key]
        return e if (i, j) == key else e.Reversed()

    shell = TopoDS_Shell()
    b.MakeShell(shell)
    pts = np.asarray(points, dtype=np.float64)
    n = 0
    for a, bb, c in tris:
        a, bb, c = int(a), int(bb), int(c)
        if len({a, bb, c}) < 3:
            continue
        normal = np.cross(pts[bb] - pts[a], pts[c] - pts[a])
        length = float(np.linalg.norm(normal))
        if not length > 0.0:
            continue                 # a sliver with no area: no face
        w = TopoDS_Wire()
        b.MakeWire(w)
        for i, j in ((a, bb), (bb, c), (c, a)):
            b.Add(w, edge(i, j))
        # the plane's normal follows the triangle's winding, so the faces keep the mesh's sides
        plane = gp_Pln(gp_Pnt(*map(float, pts[a])), gp_Dir(*(normal / length)))
        mk = BRepBuilderAPI_MakeFace(plane, w, True)
        if mk.IsDone():
            b.Add(shell, mk.Face())
            n += 1
    if n == 0:
        raise RhinoCadError("the triangles make no face")
    fix = ShapeFix_Shell(shell)       # a mesh wound inconsistently is turned one way
    fix.Perform()
    return _as_solid_if_closed(fix.Shell() if fix.NbShells() == 1 else fix.Shape())


# --------------------------------------------------------------------------------------------
# The whole file
# --------------------------------------------------------------------------------------------

@dataclass
class Body:
    name: str
    shape: object
    exact: bool                      # True: NURBS surfaces; False: the file's triangles


@dataclass
class RhinoRead:
    bodies: list[Body] = field(default_factory=list)
    surface_objects: int = 0         # objects that are surfaces, solids or meshes
    mesh_objects: int = 0            # ... of them meshes in the file (whatever became of them)
    meshes: list[str] = field(default_factory=list)          # objects that are meshes
    from_triangles: list[str] = field(default_factory=list)  # exact read failed, triangles used
    left_out: list[str] = field(default_factory=list)        # neither could be read
    #: SubD objects: rhino3dm can neither turn them into NURBS nor mesh them
    subd: list[str] = field(default_factory=list)
    #: meshes (or fallen-back objects) with too many triangles to carry as CAD faces
    too_fine: list[str] = field(default_factory=list)
    tolerance: float = _DEFAULT_TOL
    fallback_triangles: int = 0
    #: faces closed on themselves that were cut along their seam so the STEP reads back exactly
    seam_splits: int = 0

    @property
    def exact_count(self) -> int:
        return sum(1 for b in self.bodies if b.exact)

    def notes(self) -> list[str]:
        """What a user is told, in plain words: never silent about an object not read exactly."""
        n = self.surface_objects
        out = []
        if self.meshes:
            k = len(self.meshes)
            out.append(f"{k} of {n} objects in this Rhino file {'is a mesh' if k == 1 else 'are meshes'}; "
                       f"{'it is' if k == 1 else 'they are'} meshed from {'its' if k == 1 else 'their'} triangles")
        if self.from_triangles:
            k = len(self.from_triangles)
            out.append(f"{k} of {n} objects could not be read as exact surfaces "
                       f"({_names(self.from_triangles)}); "
                       f"{'it is' if k == 1 else 'they are'} meshed from the triangles Rhino saved")
        if self.left_out:
            k = len(self.left_out)
            out.append(f"{k} of {n} objects could not be read at all and "
                       f"{'is' if k == 1 else 'are'} left out ({_names(self.left_out)})")
        if self.subd:
            k = len(self.subd)
            out.append(f"{k} of {n} objects {'is a SubD' if k == 1 else 'are SubD'}, which cannot be "
                       f"read here, and {'is' if k == 1 else 'are'} left out ({_names(self.subd)}); "
                       "in Rhino, turn SubD into NURBS (ToNURBS) to include it")
        if self.too_fine:
            k = len(self.too_fine)
            out.append(f"{k} of {n} objects would be read from {self.fallback_triangles:,} triangles, "
                       f"too fine to carry beside the exact surfaces, and {'is' if k == 1 else 'are'} "
                       f"left out ({_names(self.too_fine)})")
        return out


def _names(names: list[str], limit: int = 4) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def model_tolerance(model) -> float:
    try:
        tol = float(model.Settings.ModelAbsoluteTolerance)
    except Exception:  # noqa: BLE001 - an unreadable setting is Rhino's default
        return _DEFAULT_TOL
    return tol if _TOL_RANGE[0] <= tol <= _TOL_RANGE[1] else _DEFAULT_TOL


def _object_name(obj, layers: dict[int, str], index: int) -> str:
    name = (obj.Attributes.Name or "").strip()
    if name:
        return name
    layer = (layers.get(obj.Attributes.LayerIndex, "") or "").strip()
    if layer and layer.lower() not in ("default", "layer 01"):
        return layer
    return ""


def _brep_form(geom, rhino3dm):
    """The Brep an object is, or None when it is not a surface at all. A mesh answers "mesh"."""
    if isinstance(geom, rhino3dm.Mesh):
        return "mesh"
    if isinstance(geom, rhino3dm.Brep):
        return geom
    if isinstance(geom, rhino3dm.Extrusion):
        return geom.ToBrep(True)
    if isinstance(geom, rhino3dm.Surface):        # NurbsSurface, PlaneSurface, RevSurface, ...
        return rhino3dm.Brep.CreateFromSurface(geom)
    if isinstance(geom, rhino3dm.SubD):
        try:
            return rhino3dm.Brep.TryConvertBrep(geom) or "subd"
        except Exception:  # noqa: BLE001
            return "subd"
    return None


def _placed_objects(model, rhino3dm, *, depth: int = 0, xform=None, ids=None, idefs=None):
    """(object, geometry) for every object the model shows: the top-level ones, and each block
    instance's definition objects, placed by the instance's transform (blocks inside blocks too)."""
    if idefs is None:
        idefs = {str(d.Id): d for d in model.InstanceDefinitions}
    by_id = {str(o.Attributes.Id): o for o in model.Objects}
    pool = [by_id[i] for i in ids if i in by_id] if ids is not None else \
        [o for o in model.Objects if not o.Attributes.IsInstanceDefinitionObject]
    for obj in pool:
        geom = obj.Geometry
        if isinstance(geom, rhino3dm.InstanceReference):
            idef = idefs.get(str(geom.ParentIdefId))
            if idef is None or depth >= 8:
                continue
            x = geom.Xform if xform is None else xform * geom.Xform
            members = [str(i) for i in idef.GetObjectIds()]
            yield from _placed_objects(model, rhino3dm, depth=depth + 1, xform=x, ids=members,
                                       idefs=idefs)
            continue
        if xform is not None:
            geom = geom.Duplicate()
            geom.Transform(xform)
        yield obj, geom


#: What a model of SubD objects only is told (rhino3dm cannot turn SubD into NURBS or mesh it).
SUBD_ONLY = ("This Rhino file holds only SubD objects, which cannot be read here. In Rhino, turn "
             "them into NURBS (ToNURBS) and save again, or export a STEP.")


def surface_object_count(path) -> tuple[int, int]:
    """(objects that are surfaces, solids or meshes; SubD objects) - blocks counted by what they
    place - without converting any. Raises RhinoCadError when the file cannot be opened."""
    import rhino3dm

    model = rhino3dm.File3dm.Read(str(path))
    if model is None:
        raise RhinoCadError("the Rhino file could not be read")
    n = subd = 0
    for _obj, geom in _placed_objects(model, rhino3dm):
        if isinstance(geom, rhino3dm.SubD):
            subd += 1
        elif isinstance(geom, (rhino3dm.Mesh, rhino3dm.Brep, rhino3dm.Extrusion,
                               rhino3dm.Surface)):
            n += 1
    return n, subd


def read_3dm_cad(path, *, fallback_max_triangles: int = FALLBACK_MAX_TRIANGLES) -> RhinoRead:
    """Every surface, solid and mesh object of the file, each as an OpenCASCADE body. A Brep,
    extrusion or surface is read exactly; a mesh, or an object whose exact read fails, is carried
    as its triangles (a Brep's render meshes); an object neither way is left out. All of it is
    counted for the words in RhinoRead.notes()."""
    import rhino3dm

    from meshpipeline.cad.ingest.readers import _rhino_mesh_to_surface, _rhino_meshes

    model = rhino3dm.File3dm.Read(str(path))
    if model is None:
        raise RhinoCadError("the Rhino file could not be read")
    out = RhinoRead(tolerance=model_tolerance(model))
    layers = {i: model.Layers[i].Name for i in range(len(model.Layers))}
    pending = []                     # (place, name, label, SurfaceMesh) carried as triangles
    placed: list[tuple[int, Body]] = []          # bodies in the file's own order
    for k, (obj, geom) in enumerate(_placed_objects(model, rhino3dm)):
        form = _brep_form(geom, rhino3dm)
        if form is None:
            continue                 # curves, points, text, lights: not a surface
        out.surface_objects += 1
        out.mesh_objects += form == "mesh"
        name = _object_name(obj, layers, k)
        label = name or f"object {out.surface_objects}"
        if form not in ("mesh", "subd"):
            try:
                shape = brep_to_occ(form, out.tolerance)
                try:
                    shape, _n = analytic_faces(shape, out.tolerance)
                except Exception:  # noqa: BLE001 - the NURBS faces stand
                    pass
                shape, split = step_safe(shape)
                placed.append((k, Body(name=name, shape=shape, exact=True)))
                out.seam_splits += split
                continue
            except Exception:  # noqa: BLE001 - one bad object never ends the read
                pass
        meshes = _rhino_meshes(geom, rhino3dm) or []
        parts = [p for p in (_rhino_mesh_to_surface(m) for m in meshes) if p is not None]
        if not parts:
            (out.subd if form == "subd" else out.left_out).append(label)
            continue
        from meshpipeline.cad.ingest.surface import clean, concat

        try:
            surf = clean(concat(parts))
        except Exception:  # noqa: BLE001
            out.left_out.append(label)
            continue
        (out.meshes if form == "mesh" else out.from_triangles).append(label)
        pending.append((k, name, label, surf))
        out.fallback_triangles += int(surf.n_triangles)
    if out.fallback_triangles > fallback_max_triangles:
        # each triangle would be a CAD face: the caller reads the whole file as triangles
        # instead when it can, and otherwise these are left out - said either way
        for _k, _name, label, _surf in pending:
            for bucket in (out.meshes, out.from_triangles):
                if label in bucket:
                    bucket.remove(label)
            out.too_fine.append(label)
    else:
        for k, name, label, surf in pending:
            try:
                placed.append((k, Body(name=name, shape=triangles_to_occ(surf.points,
                                                                         surf.triangles),
                                       exact=False)))
            except Exception:  # noqa: BLE001
                for bucket in (out.meshes, out.from_triangles):
                    if label in bucket:
                        bucket.remove(label)
                out.left_out.append(label)
    out.bodies = [body for _k, body in sorted(placed, key=lambda kb: kb[0])]
    return out


def unique_names(names: list[str]) -> list[str]:
    """Body names made unique in order ("wing", "wing 2"); "" (unnamed) stays ""."""
    seen: dict[str, int] = {}
    out = []
    for name in names:
        if not name:
            out.append("")
            continue
        n = seen.get(name, 0) + 1
        seen[name] = n
        out.append(name if n == 1 else f"{name} {n}")
    return out


def planned_body_names(path) -> list[str]:
    """The names read_3dm_cad + write_bodies_step give the file's bodies, without converting any
    (an object later left out would still be listed)."""
    import rhino3dm

    model = rhino3dm.File3dm.Read(str(path))
    if model is None:
        raise RhinoCadError("the Rhino file could not be read")
    layers = {i: model.Layers[i].Name for i in range(len(model.Layers))}
    names = []
    for k, (obj, geom) in enumerate(_placed_objects(model, rhino3dm)):
        if isinstance(geom, (rhino3dm.Mesh, rhino3dm.Brep, rhino3dm.Extrusion, rhino3dm.Surface)):
            names.append(_object_name(obj, layers, k))
    return [n for n in unique_names(names) if n]


def write_bodies_step(bodies: list[Body], dest: Path) -> list[str]:
    """The bodies as one STEP, each a top-level shape named as in the file (the form
    cad/regions.components_of and fea_assembly.read_body_names read back), the numbers unchanged
    under a millimetre label (cad/ingest/cad.write_step says why that is exact). Returns the names
    written, made unique ("wing", "wing 2")."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("rhino"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    names = []
    for body, name in zip(bodies, unique_names([b.name for b in bodies])):
        label = tool.AddShape(body.shape, False)
        if name:
            TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))
            names.append(name)
    writer = STEPCAFControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")   # after the writer: it resets statics
    writer.SetNameMode(True)
    if not writer.Transfer(doc, STEPControl_AsIs):
        raise RhinoCadError("the Rhino model could not be written as STEP")
    if writer.Write(str(dest)) != IFSelect_RetDone:
        raise RhinoCadError("the STEP file could not be written")
    return names
