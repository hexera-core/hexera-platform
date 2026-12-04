"""AIR-tmp1 test shapes, built with the CAD kernel: files that ARE the air round a part (expected True) and parts that
merely have inner faces (expected False). Each builder takes `s`, the length of a millimetre in the shape's unit
(1.0 for millimetres, 1e-3 for metres), so the same shape is tried in both."""
from __future__ import annotations

import math


def _box(x0, y0, z0, x1, y1, z1):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape()


def _cut(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    c = BRepAlgoAPI_Cut(a, b)
    c.Build()
    return c.Shape()


def _fuse(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    c = BRepAlgoAPI_Fuse(a, b)
    c.Build()
    return c.Shape()


def _sphere(c, r):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeSphere(gp_Pnt(*c), r).Shape()


def _cyl(base, axis, r, h):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*base), gp_Dir(*axis)), r, h).Shape()


def _fillet_all(shape, r):
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    mk = BRepFilletAPI_MakeFillet(shape)
    e = TopExp_Explorer(shape, TopAbs_EDGE)
    while e.More():
        mk.Add(r, TopoDS.Edge_s(e.Current()))
        e.Next()
    mk.Build()
    return mk.Shape() if mk.IsDone() else shape


def naca_wing(chord, span, *, s=1.0, t=0.12, y0=0.0, x0=0.0, z0=0.0, along=-1.0):
    """A NACA 00xx wing (B-spline skin, sharp trailing edge): chord along +x, span from y0 along `along` * y."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TColgp import TColgp_Array1OfPnt
    n = 60
    xs = [0.5 * (1 - math.cos(math.pi * i / n)) for i in range(n + 1)]

    def yt(x):
        return 5 * t * (0.2969 * math.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2 + 0.2843 * x ** 3 - 0.1036 * x ** 4)
    pts = [(x, yt(x)) for x in reversed(xs)] + [(x, -yt(x)) for x in xs[1:]]
    pts[0] = (1.0, 0.0)
    pts[-1] = (1.0, 0.0)
    arr = TColgp_Array1OfPnt(1, len(pts))
    for i, (x, z) in enumerate(pts):
        arr.SetValue(i + 1, gp_Pnt(x0 + x * chord * s, y0 * s, z0 + z * chord * s))
    curve = GeomAPI_PointsToBSpline(arr, 3, 8).Curve()
    edge = BRepBuilderAPI_MakeEdge(curve).Edge()
    wire = BRepBuilderAPI_MakeWire(edge).Wire()
    face = BRepBuilderAPI_MakeFace(wire, True).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, along * span * s, 0)).Shape()


def ahmed_block(s=1.0, *, x0=0.0, y0=0.0, z0=0.0, L=1044.0, W=389.0, H=288.0):
    """An Ahmed-like body: a block with rounded front edges, on four stilts reaching z0."""
    body = _fillet_all(_box(x0 * s, y0 * s, (z0 + 50) * s, (x0 + L) * s, (y0 + W) * s, (z0 + 50 + H) * s), 60 * s)
    for dx in (150, L - 150):
        for dy in (80, W - 80):
            body = _fuse(body, _cyl(((x0 + dx) * s, (y0 + dy) * s, z0 * s), (0, 0, 1), 15 * s, 60 * s))
    return body


def bullet_domain(s, *, r, length, x0):
    """A bullet far field: a cylinder along +x capped in front by a half sphere."""
    cyl = _cyl((x0 * s, 0, 0), (1, 0, 0), r * s, length * s)
    return _fuse(cyl, _sphere((x0 * s, 0, 0), r * s))


def scaled(shape, k: float):
    """The shape scaled by `k` about the origin (a millimetre model made a metre one)."""
    if k == 1.0:
        return shape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf
    t = gp_Trsf()
    t.SetScale(gp_Pnt(0, 0, 0), float(k))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


# ---------------------------------------------------------------------------------------------- the set ----
def positives(s=1.0) -> dict:
    """Files that are the air round a part, by name: (shape, expected role of a touched face or None). Built in
    millimetres and scaled (the kernel's own tolerances are millimetre-sized)."""
    return {k: (scaled(v, s), role) for k, (v, role) in _positives(1.0).items()}


def negatives(s=1.0) -> dict:
    """Parts with inner faces that are NOT the air round anything (built in millimetres and scaled)."""
    return {k: scaled(v, s) for k, v in _negatives(1.0).items()}


def _positives(s=1.0) -> dict:
    out = {}
    out["box_minus_sphere"] = (_cut(_box(-1000 * s, -1000 * s, -1000 * s, 1000 * s, 1000 * s, 1000 * s),
                                    _sphere((0, 0, 0), 50 * s)), None)
    out["box_minus_ahmed_on_floor"] = (_cut(_box(-3000 * s, -2000 * s, 0, 8000 * s, 2400 * s, 3000 * s),
                                            ahmed_block(s, x0=0, y0=0, z0=0)), "ground")
    half = _box(-2000 * s, -3000 * s, -1500 * s, 4000 * s, 0, 1500 * s)
    out["half_box_minus_half_wing"] = (_cut(half, naca_wing(300, 900, s=s, y0=0.0, along=-1.0)), "symmetry")
    cyl = _cyl((-3000 * s, 0, 0), (1, 0, 0), 2500 * s, 9000 * s)
    out["cylinder_minus_naca_wing"] = (_cut(cyl, naca_wing(400, 1200, s=s, y0=600, x0=-200, along=-1.0)), None)
    body = _fillet_all(_box(-300 * s, -100 * s, -100 * s, 300 * s, 100 * s, 100 * s), 40 * s)
    out["bullet_minus_body"] = (_cut(bullet_domain(s, r=1500, length=6000, x0=-1000), body), None)
    # the same air drawn as loose sheets: a box's six faces and a body's skin, no solid
    out["sheets_box_round_body"] = (_faces_of(_box(-2000 * s, -1500 * s, -1500 * s, 4000 * s, 1500 * s, 1500 * s),
                                              body), None)
    return out


def half_wing_with_reference_sheets(s=1.0, *, big=100_000.0):
    """A half wing's open skin (no root face: the root lies on y = 0) and three square sheets `big` across meeting at
    its root's leading edge - one in the root's plane (y = 0), one through the chord (z = 0, cutting the wing), one
    at the leading edge (x = 0): a CAD tool's reference planes exported with the part."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt
    wing = naca_wing(300, 900, s=s, y0=0.0, along=-1.0)
    keep = []
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    e = TopExp_Explorer(wing, TopAbs_FACE)
    while e.More():
        f = TopoDS.Face_s(e.Current())
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        bb = Bnd_Box()
        BRepBndLib.Add_s(f, bb, False)
        b = bb.Get()
        if not (abs(b[1]) < 1e-6 * s and abs(b[4]) < 1e-6 * s):      # the root face, lying in y = 0
            keep.append(f)
        e.Next()
    L = big * s
    sheets = [BRepBuilderAPI_MakeFace(gp_Pln(gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))),
                                      0.0, L, -L, 0.0).Face(),
              BRepBuilderAPI_MakeFace(gp_Pln(gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0), gp_Dir(0, 1, 0))),
                                      -L, 0.0, 0.0, L).Face(),
              BRepBuilderAPI_MakeFace(gp_Pln(gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0), gp_Dir(0, 0, 1))),
                                      0.0, L, 0.0, L).Face()]
    return _faces_of(*keep, *sheets)


def _faces_of(*shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for sh in shapes:
        e = TopExp_Explorer(sh, TopAbs_FACE)
        while e.More():
            b.Add(comp, e.Current())
            e.Next()
    return comp


def _negatives(s=1.0) -> dict:
    out = {}
    outer = _fillet_all(_box(0, 0, 0, 200 * s, 120 * s, 80 * s), 8 * s)
    out["hollow_casting"] = _cut(outer, _fillet_all(_box(15 * s, 15 * s, 15 * s, 185 * s, 105 * s, 65 * s), 5 * s))
    shell = _fuse(_fuse(_cyl((0, 0, 0), (1, 0, 0), 300 * s, 1200 * s), _sphere((0, 0, 0), 300 * s)),
                  _sphere((1200 * s, 0, 0), 300 * s))
    inner = _fuse(_fuse(_cyl((0, 0, 0), (1, 0, 0), 288 * s, 1200 * s), _sphere((0, 0, 0), 288 * s)),
                  _sphere((1200 * s, 0, 0), 288 * s))
    out["pressure_vessel"] = _cut(shell, inner)
    out["box_with_through_hole"] = _cut(_box(0, 0, 0, 100 * s, 100 * s, 40 * s),
                                        _cyl((50 * s, 50 * s, -1 * s), (0, 0, 1), 15 * s, 42 * s))
    run = _cyl((-100 * s, 0, 0), (1, 0, 0), 25 * s, 200 * s)
    branch = _cyl((0, 0, 0), (0, 0, 1), 25 * s, 100 * s)
    bore = _fuse(_cyl((-101 * s, 0, 0), (1, 0, 0), 20 * s, 202 * s), _cyl((0, 0, 0), (0, 0, 1), 20 * s, 101 * s))
    out["pipe_tee"] = _cut(_fuse(run, branch), bore)
    car = _fillet_all(_box(0, 0, 150 * s, 4200 * s, 1800 * s, 900 * s), 120 * s)
    car = _fuse(car, _fillet_all(_box(1200 * s, 150 * s, 900 * s, 3200 * s, 1650 * s, 1400 * s), 150 * s))
    for x in (800, 3400):
        for y in (0, 1550):
            car = _fuse(car, _cyl((x * s, y * s, 330 * s), (0, 1, 0), 330 * s, 250 * s))
    out["solid_car"] = car
    plate = _box(0, 0, 0, 300 * s, 200 * s, 10 * s)
    for i in range(6):
        for j in range(4):
            plate = _cut(plate, _cyl(((25 + 50 * i) * s, (25 + 50 * j) * s, -1 * s), (0, 0, 1), 10 * s, 12 * s))
    out["perforated_block"] = plate
    out["plain_sphere"] = _sphere((0, 0, 0), 100 * s)
    # the fluid in a square duct round a ball that nearly fills it: the duct is a wall, not a far field
    out["duct_round_a_ball"] = _cut(_box(-1000 * s, -150 * s, -150 * s, 1000 * s, 150 * s, 150 * s),
                                    _sphere((0, 0, 0), 120 * s))
    out["solid_block_small_void"] = _cut(_box(0, 0, 0, 100 * s, 100 * s, 100 * s), _sphere((50 * s, 50 * s, 50 * s),
                                                                                             10 * s))
    return out


def write_step(shape, path, unit: str = "MM") -> None:
    """The shape (millimetres in memory) written as STEP declaring `unit` ("MM", "M", ...)."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Controller, STEPControl_Writer

    from meshpipeline.cad.air_region import set_step_unit
    STEPControl_Controller.Init_s()
    before = Interface_Static.IVal_s("write.step.unit")
    set_step_unit(unit)
    try:
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        if w.Write(str(path)) != IFSelect_RetDone:
            raise RuntimeError(f"not written: {path}")
    finally:
        Interface_Static.SetIVal_s("write.step.unit", before)
