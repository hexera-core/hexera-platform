# Responsibility: Verify a Rhino .3dm is read as exact CAD (RHINO-1): the openNURBS topology read, the NURBS conversion math, and the whole file becoming the canonical STEP.
"""The pure parts (topology bytes, knots, weights, orientation, the words) run everywhere; the
OpenCASCADE parts need OCP; the whole-file parts need rhino3dm too and skip without it."""
from __future__ import annotations

import math
import struct
import uuid

import pytest

from meshpipeline.cad.ingest import rhino_cad as rc

# --------------------------------------------------------------------------------------------
# a tiny openNURBS writer for the topology a Brep serialises (ON_Brep::Write's layout)
# --------------------------------------------------------------------------------------------

ANON = 0x40008000


def _chunk(tc: int, body: bytes, big: bool) -> bytes:
    return struct.pack("<I", tc) + struct.pack("<q" if big else "<i", len(body)) + body


def _ints(values) -> bytes:
    return struct.pack("<i", len(values)) + b"".join(struct.pack("<i", v) for v in values)


def _d(*xs) -> bytes:
    return struct.pack(f"<{len(xs)}d", *xs)


def _array(items: list[bytes], big: bool, minor: int = 0, tail: bytes = b"") -> bytes:
    return _chunk(ANON, bytes([16 + minor]) + struct.pack("<i", len(items)) + b"".join(items)
                  + tail, big)


def _brep_bytes(*, big: bool = True, class_id: uuid.UUID = rc.BREP_CLASS_ID) -> bytes:
    """A one-face Brep: a square loop of four edges, edge 2 used backwards through a reversed
    proxy, plus a singular trim (a pole) between trims 1 and 2."""
    fake_curve = _chunk(rc.TCODE_OPENNURBS_CLASS, b"curve bytes", big)
    c2 = _chunk(ANON, b"\x10" + struct.pack("<i", 2) + struct.pack("<i", 1) + fake_curve
                + struct.pack("<i", 0), big)
    c3 = _array([], big)
    srf = _array([], big)
    corners = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    verts = [struct.pack("<i", i) + _d(*p) + _ints([i, (i + 3) % 4]) + _d(1e-6)
             for i, p in enumerate(corners)]
    edges = [struct.pack("<i", i) + struct.pack("<ii", i, 0) + _d(0.0, 1.0)
             + struct.pack("<ii", i, (i + 1) % 4) + _ints([i]) + _d(1e-5) + _d(0.0, 1.0)
             for i in range(4)]

    def trim(i, ei, rev3d, kind, proxy_rev, vi=(0, 0)):
        flags = bytes([1 if proxy_rev else 0]) + b"\0" * 7
        return (struct.pack("<ii", i, 0) + _d(0.25, 0.75) + struct.pack("<i", ei)
                + struct.pack("<ii", *vi) + struct.pack("<iiii", int(rev3d), kind, 0, 0)
                + _d(1e-6, 1e-6) + _d(0.0, 1.0) + flags + b"\0" * 24 + _d(0.0, 0.0))

    trims = [trim(0, 0, False, 2, False), trim(1, 1, False, 2, False),
             trim(2, -1, False, rc.TRIM_SINGULAR, False, (2, 2)),
             trim(3, 2, True, 2, True), trim(4, 3, False, 1, False)]
    loops = [struct.pack("<i", 0) + _ints([0, 1, 2, 3, 4]) + struct.pack("<ii", rc.LOOP_OUTER, 0)]
    faces = [struct.pack("<i", 0) + _ints([0]) + struct.pack("<iii", 0, 1, 0)]
    face_ids = uuid.uuid4().bytes_le                 # chunk version 1.1 appends the face ids
    data = (b"\x33" + c2 + c3 + srf + _array(verts, big) + _array(edges, big)
            + _array(trims, big) + _array(loops, big) + _array(faces, big, 1, face_ids)
            + _d(0, 0, 0) + _d(1, 1, 0))
    uid = _chunk(rc.TCODE_OPENNURBS_CLASS_UUID, class_id.bytes_le + b"\0" * 4, big)
    return _chunk(rc.TCODE_OPENNURBS_CLASS,
                  uid + _chunk(rc.TCODE_OPENNURBS_CLASS_DATA, data, big), big)


@pytest.mark.parametrize("big", [True, False])
def test_the_brep_topology_is_read_from_its_openNURBS_bytes(big):
    topo = rc.parse_brep_topology(_brep_bytes(big=big), 60 if big else 40)
    assert len(topo.vertices) == 4 and topo.vertices[2].point == (1.0, 1.0, 0.0)
    assert [e.vertices for e in topo.edges] == [(0, 1), (1, 2), (2, 3), (3, 0)]
    assert len(topo.trims) == 5 and topo.trims[3].rev3d and topo.trims[3].proxy_reversed
    assert topo.trims[3].proxy == (0.25, 0.75) and topo.trims[2].edge == -1
    assert topo.trims[2].vertices == (2, 2)
    assert topo.loops[0].trims == (0, 1, 2, 3, 4) and topo.loops[0].kind == rc.LOOP_OUTER
    assert topo.faces[0].loops == (0,) and topo.faces[0].surface == 0 and topo.faces[0].rev
    # the 2d curves are kept as their own object bytes (a null curve as None)
    assert topo.curves2d[0].endswith(b"curve bytes") and topo.curves2d[1] is None


def test_a_loop_runs_its_edges_in_order_each_way_the_trim_says_and_skips_a_pole():
    topo = rc.parse_brep_topology(_brep_bytes(), 60)
    assert rc.oriented_loop(topo, 0) == [(0, False), (1, False), (2, True), (3, False)]
    assert rc.face_loops(topo, 0) == [0]


def test_an_object_that_is_not_a_brep_or_is_cut_short_is_refused_in_words():
    with pytest.raises(rc.RhinoCadError, match="not a Brep"):
        rc.parse_brep_topology(_brep_bytes(class_id=uuid.uuid4()), 60)
    with pytest.raises(rc.RhinoCadError):
        rc.parse_brep_topology(_brep_bytes()[:-40], 60)
    with pytest.raises(rc.RhinoCadError, match="Rhino 2"):
        rc.parse_brep_topology(_brep_bytes(), 2)


# --------------------------------------------------------------------------------------------
# the conversion math (pure)
# --------------------------------------------------------------------------------------------

def test_openNURBS_knots_get_their_two_end_knots_back_as_multiplicities():
    # Rhino's full circle: order 3, 9 control points, 10 knots (order + count - 2)
    h = math.pi / 2
    values, mults = rc.occ_knots([0, 0, h, h, 2 * h, 2 * h, 3 * h, 3 * h, 4 * h, 4 * h])
    assert values == pytest.approx([0, h, 2 * h, 3 * h, 4 * h])
    assert mults == [3, 2, 2, 2, 3] and sum(mults) == 9 + 3
    # an unclamped (periodic-form) vector: the restored ends double the first and last knot
    values, mults = rc.occ_knots(range(9))
    assert values == list(range(9)) and mults == [2] + [1] * 7 + [2] and sum(mults) == 7 + 4
    with pytest.raises(rc.RhinoCadError, match="decreases"):
        rc.occ_knots([0, 1, 0.5])


def test_homogeneous_control_points_are_split_into_point_and_weight():
    # a quarter-circle corner as openNURBS stores it: (x*w, y*w, z*w, w)
    p, w = rc.euclidean((1.0, 1.0, -1.0, 0.5))
    assert p == (2.0, 2.0, -2.0) and w == 0.5
    with pytest.raises(rc.RhinoCadError, match="weight"):
        rc.euclidean((1, 1, 1, 0))


def test_a_trims_curve_runs_its_edges_way_after_both_reversals():
    def t(rev3d, proxy_reversed):
        return rc.Trim(edge=0, rev3d=rev3d, kind=2, loop=0, proxy_reversed=proxy_reversed)

    assert not rc.pcurve_runs_backwards(t(False, False))
    assert rc.pcurve_runs_backwards(t(True, False))
    assert rc.pcurve_runs_backwards(t(False, True))
    assert not rc.pcurve_runs_backwards(t(True, True))


def test_knots_moved_onto_an_edges_range_keep_their_spacing():
    assert rc.linear_knots([0.0, 0.5, 2.0], 10.0, 14.0) == [10.0, 11.0, 14.0]
    with pytest.raises(rc.RhinoCadError):
        rc.linear_knots([1.0, 1.0], 0.0, 1.0)


def test_body_names_are_made_unique_in_order_and_unnamed_stay_unnamed():
    assert rc.unique_names(["wing", "", "wing", "flap", "wing"]) == \
        ["wing", "", "wing 2", "flap", "wing 3"]


def test_every_object_not_read_exactly_is_said_in_plain_words():
    read = rc.RhinoRead(surface_objects=14, meshes=["a", "b", "c"], from_triangles=["hull"],
                        left_out=["logo"])
    notes = read.notes()
    assert notes[0] == "3 of 14 objects in this Rhino file are meshes; they are meshed from " \
                       "their triangles"
    assert "1 of 14 objects could not be read as exact surfaces (hull)" in notes[1]
    assert "1 of 14 objects could not be read at all and is left out (logo)" == notes[2]
    assert rc.RhinoRead(surface_objects=2).notes() == []
    subd = rc.RhinoRead(surface_objects=3, subd=["blob", "knob"]).notes()
    assert subd == ["2 of 3 objects are SubD, which cannot be read here, and are left out "
                    "(blob, knob); in Rhino, turn SubD into NURBS (ToNURBS) to include it"]


# --------------------------------------------------------------------------------------------
# OpenCASCADE pieces
# --------------------------------------------------------------------------------------------

def test_a_rational_nurbs_circle_is_exact_in_opencascade():
    pytest.importorskip("OCP")
    s = math.sqrt(0.5)
    cvs = [(5, 0, 0, 1), (5 * s, 5 * s, 0, s), (0, 5, 0, 1), (-5 * s, 5 * s, 0, s), (-5, 0, 0, 1),
           (-5 * s, -5 * s, 0, s), (0, -5, 0, 1), (5 * s, -5 * s, 0, s), (5, 0, 0, 1)]
    h = math.pi / 2
    c = rc.occ_bspline_curve(3, [0, 0, h, h, 2 * h, 2 * h, 3 * h, 3 * h, 4 * h, 4 * h], cvs)
    for k in range(17):
        p = c.Value(c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * k / 16)
        assert math.hypot(p.X(), p.Y()) == pytest.approx(5.0, abs=1e-12)


def test_triangles_become_a_closed_solid_with_the_meshes_sides():
    pytest.importorskip("OCP")
    import numpy as np

    pts = np.array([(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0),
                    (0, 0, 2), (2, 0, 2), (2, 2, 2), (0, 2, 2)], float)
    quads = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
    tris = [t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]
    shape = rc.triangles_to_occ(pts, tris)
    assert shape.ShapeType().name == "TopAbs_SOLID"
    assert rc._volume(shape) == pytest.approx(8.0)


# --------------------------------------------------------------------------------------------
# whole files (rhino3dm)
# --------------------------------------------------------------------------------------------

def _model(r3, unit="Millimeters"):
    m = r3.File3dm()
    m.Settings.ModelUnitSystem = getattr(r3.UnitSystem, unit)
    m.Settings.ModelAbsoluteTolerance = 0.001
    return m


def _attrs(r3, name):
    a = r3.ObjectAttributes()
    a.Name = name
    return a


def _faces(path):
    from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.ingest.cad import read_step

    shape = read_step(path)
    fm = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fm)
    out = []
    for i in range(1, fm.Extent() + 1):
        wm = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(fm.FindKey(i), TopAbs_WIRE, wm)
        out.append((fm.FindKey(i), wm.Extent()))
    return shape, out


def _kind(face) -> str:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopoDS import TopoDS

    return str(BRepAdaptor_Surface(TopoDS.Face_s(face)).GetType()).rsplit("_", 1)[-1]


def _centroid(face):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    p = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, p)
    c = p.CentreOfMass()
    return (c.X(), c.Y(), c.Z())


def _volume(shape):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p, 1e-7)
    return abs(p.Mass())


def test_a_plate_with_a_through_hole_is_read_exactly_hole_and_all(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.contracts.intake_formats import GeometryKind

    pl = r3.Polyline(0)
    for x, y in ((0, 0), (100, 0), (100, 60), (0, 60), (0, 0)):
        pl.Add(x, y, 0)
    plate = r3.Extrusion.Create(pl.ToPolylineCurve(), 10.0, True)
    assert plate.AddInnerProfile(r3.NurbsCurve.CreateFromCircle(r3.Circle(r3.Point3d(50, 30, 0),
                                                                          10.0)))
    m = _model(r3)
    m.Objects.AddExtrusion(plate, _attrs(r3, "plate"))
    src = tmp_path / "plate.3dm"
    m.Write(str(src), 7)
    canonical = canonicalise(src, tmp_path / "out", stem="source")
    assert canonical.kind is GeometryKind.cad and canonical.path.name == "source.step"
    assert canonical.source_format == "3dm" and canonical.notes == ()
    shape, faces = _faces(canonical.path)
    assert len(faces) == 7 and canonical.stats["solids"] == 1
    # both caps keep the hole as a second boundary
    assert sorted(w for _f, w in faces) == [1, 1, 1, 1, 1, 2, 2]
    # Rhino's NURBS planes and hole wall arrive as planes and a cylinder, as from other CAD
    assert sorted(_kind(f) for f, _w in faces) == ["Cylinder"] + ["Plane"] * 6
    assert _volume(shape) == pytest.approx(100 * 60 * 10 - math.pi * 100 * 10, rel=1e-6)


@pytest.mark.parametrize("unit,expected", [("Inches", "in"), ("Meters", "m")])
def test_curved_solids_are_exact_and_keep_the_files_unit(tmp_path, unit, expected):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.cad.unit_evidence import read_declared_unit

    m = _model(r3, unit)
    m.Objects.AddBrep(r3.Brep.CreateFromCylinder(r3.Cylinder(r3.Circle(1.0), 3.0), True, True),
                      _attrs(r3, "rod"))
    m.Objects.AddBrep(r3.Brep.CreateFromSphere(r3.Sphere(r3.Point3d(5, 0, 0), 1.5)),
                      _attrs(r3, "ball"))
    src = tmp_path / "curved.3dm"
    m.Write(str(src), 7)
    canonical = canonicalise(src, tmp_path / "out", stem="source")
    shape, _faces_ = _faces(canonical.path)
    assert canonical.stats["solids"] == 2 and canonical.regions == ("rod", "ball")
    assert _volume(shape) == pytest.approx(math.pi * 3.0 + 4 / 3 * math.pi * 1.5 ** 3, rel=1e-5)
    # the numbers are the file's own; the unit travels in the sidecar, as for a BREP
    evidence = read_declared_unit(canonical.path)
    assert evidence.resolved and evidence.unit.value == expected


def test_the_steps_faces_are_the_rhino_faces_in_the_files_order_every_time(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import canonicalise

    brep = r3.Brep.CreateFromBox(r3.Box(r3.BoundingBox(0, 0, 0, 40, 30, 20)))
    m = _model(r3)
    m.Objects.AddBrep(brep, _attrs(r3, "block"))
    src = tmp_path / "box.3dm"
    m.Write(str(src), 7)
    runs = []
    for k in range(2):
        canonical = canonicalise(src, tmp_path / f"out{k}", stem="source")
        _shape, faces = _faces(canonical.path)
        runs.append([_centroid(f) for f, _w in faces])
    assert runs[0] == runs[1]
    for k, c in enumerate(runs[0]):
        face = brep.Faces[k]
        du, dv = face.Domain(0), face.Domain(1)
        mid = face.PointAt((du.T0 + du.T1) / 2, (dv.T0 + dv.T1) / 2)
        assert c == pytest.approx((mid.X, mid.Y, mid.Z), abs=1e-9)


def test_a_mesh_beside_a_brep_is_carried_as_its_triangles_and_said(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import canonicalise

    m = _model(r3)
    mesh = r3.Mesh()
    for p in ((60, 0, 0), (80, 0, 0), (80, 20, 0), (60, 20, 0),
              (60, 0, 20), (80, 0, 20), (80, 20, 20), (60, 20, 20)):
        mesh.Vertices.Add(*p)
    for q in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        mesh.Faces.AddFace(*q)
    m.Objects.AddMesh(mesh, _attrs(r3, "mesh_box"))
    m.Objects.AddBrep(r3.Brep.CreateFromBox(r3.Box(r3.BoundingBox(0, 0, 0, 40, 30, 20))),
                      _attrs(r3, "brep_box"))
    src = tmp_path / "mixed.3dm"
    m.Write(str(src), 7)
    canonical = canonicalise(src, tmp_path / "out", stem="source")
    assert canonical.kind.value == "cad" and canonical.stats["solids"] == 2
    assert canonical.notes == ("1 of 2 objects in this Rhino file is a mesh; it is meshed from "
                               "its triangles",)
    # ... and said on the part stage, under the check (RHINO-2)
    from meshpipeline.application.fea_check import fea_view

    view = fea_view({**canonical.facts(), "solids": 2})
    assert view["file_notes"] == ["1 of 2 objects in this Rhino file is a mesh; it is meshed from "
                                  "its triangles."]
    shape, faces = _faces(canonical.path)
    assert len(faces) == 6 + 12 and _volume(shape) == pytest.approx(24000 + 8000)
    # too many triangles to carry as CAD faces: never dropped silently
    read = rc.read_3dm_cad(src, fallback_max_triangles=5)
    assert read.too_fine == ["mesh_box"] and read.exact_count == 1
    assert "too fine" in read.notes()[0]


def test_one_object_that_cannot_be_read_never_ends_the_upload(tmp_path, monkeypatch):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import canonicalise

    m = _model(r3)
    for name, x in (("left", 0), ("right", 20)):
        m.Objects.AddBrep(r3.Brep.CreateFromBox(r3.Box(r3.BoundingBox(x, 0, 0, x + 10, 10, 10))),
                          _attrs(r3, name))
    src = tmp_path / "two.3dm"
    m.Write(str(src), 7)
    real = rc.brep_to_occ
    calls = []

    def first_fails(brep, tol):
        calls.append(1)
        if len(calls) == 1:
            raise rc.RhinoCadError("broken on purpose")
        return real(brep, tol)

    monkeypatch.setattr(rc, "brep_to_occ", first_fails)
    canonical = canonicalise(src, tmp_path / "out", stem="source")
    assert canonical.stats["solids"] == 1
    assert canonical.notes == ("1 of 2 objects could not be read at all and is left out (left)",)


def test_the_bodies_names_are_known_before_anything_is_converted(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.regions import regions_of

    m = _model(r3)
    for name, x in (("left", 0), ("right", 20)):
        m.Objects.AddBrep(r3.Brep.CreateFromBox(r3.Box(r3.BoundingBox(x, 0, 0, x + 10, 10, 10))),
                          _attrs(r3, name))
    src = tmp_path / "named.3dm"
    m.Write(str(src), 7)
    got = regions_of(src)
    assert got.names == ("left", "right") and got.source_format == "3dm"


def test_a_rhino_file_of_curves_only_is_refused_at_upload_in_plain_words(tmp_path):
    r3 = pytest.importorskip("rhino3dm")
    from meshpipeline.cad.ingest import check_upload

    m = _model(r3)
    m.Objects.AddCurve(r3.LineCurve(r3.Point3d(0, 0, 0), r3.Point3d(1, 0, 0)))
    src = tmp_path / "curves.3dm"
    m.Write(str(src), 7)
    verdict = check_upload(src, ".3dm")
    assert not verdict.ok and "no surfaces, solids or meshes" in verdict.refusal
