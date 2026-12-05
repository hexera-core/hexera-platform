# Responsibility: Build the fluid of an internal flow as ONE closed CAD solid from the part's own B-rep and the openings the product's staging read and the user confirmed - the CAD-fitted route meshes this solid's faces - or say in plain words why it cannot be built.
# Owns: the caps at the declared openings, the sealing of every other hole that sees the outside, the choice of the fluid among the closed volumes, the checks on it (INS-50) and the step-aside reasons (INS-51); bodyfit_fluid.brep and bodyfit_fluid.json.
# Boundaries: OpenCASCADE only, in metres, in its own process (python -m ... <workspace>): a slow boolean costs only this step, under the planned-work bound and a guard clock the caller holds. It reads the openings, never re-derives them (cad/internal_surface's staging owns them) and decides no mesh.
# Collaborates with: engines/bodyfit/internal.py (writes the job, runs this, reads the record), cad/cad_tessellate.seam_holes (INS-21's seam holes), engines/bodyfit/internal_mesh.py (meshes the solid, names its faces from the record).
"""THE FLUID AS ONE CLOSED CAD SOLID (rules INS-50, INS-51).

INS-50  A part's fluid is the closed volume OpenCASCADE's MakerVolume makes from every face of the part plus a
        cap at each declared opening: the B-rep loop of the part that runs along the staged lid's rim (a plane
        face on it when it is flat, a filling surface when it is not), else a disc in the lid's plane set just
        inside the mouth. Every other hole of the part that sees the outside (an inner wire of a face, or a
        hole across a tube's seam, INS-21) is sealed as wall, as the product's staging seals it - except a hole
        coaxial with a declared opening, about its size, at its mouth or joined to it by open space (the port's
        own bore, INS-26). The fluid is the volume(s) holding the staging's interior point and the points just
        inside each cap, outside the part's material. A sealed cap that ends inside that fluid cut the flow
        and is dropped, and the build is redone. A fluid-domain upload is its own solids, unchanged. The solid
        is kept only when every declared opening's cap is a face of it, it is one connected fluid, it holds
        the staging's interior point, OpenCASCADE calls it valid, and its volume is within VOLUME_BAND of the
        staged fluid boundary's.
INS-51  Where it cannot be built the CAD-fitted mesher steps aside in plain words and the standard meshers run:
        the reasons are the WORDS keys below.
INS-52  A cap on an opening whose rim is not flat (a saddle mouth, a slot through a curved wall) is a filling
        surface on the part's own loop round the opening, kept only when it meets the part nowhere but along that
        loop (it does not cut into the passage), it stays within CAP_BULGE of the rim's plane, and - once the fluid
        is built - the fluid's faces from it cover CAP_COVER of its area (it closes the fluid). A cap that fails a
        check gives way to the disc just inside the whole rim, and the build is redone.
INS-53  The fluid is the space FILLED FROM THE INLET: the volume behind the inlet's cap and every volume joined to it
        through a face (never through a cap or the part's material); an outlet whose cap is not on that space is not
        reached. SEPARATE SPACES that each hold an inlet and an outlet of their own (a cross-drilled block's separate
        drillings, side-by-side ducts) are each a flow of their own: the fluid is all of them, side by side, each
        written as its own solid too (SPACE_BREP) for the mesher to mesh one by one; spaces of which one lacks an inlet
        or an outlet stay not reached. Where the fluid cannot be built, the record carries the PROBLEM the stage can show: where the fill
        escapes (the point and the gap's size, found by the product's own flood, INS-5, on the CAD faces and caps,
        with the leak size that would close it, INS-8), which inlet does not reach which outlet, which opening could
        not be capped, which bodies overlap (CAD repair's), or that the mesher itself failed.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np

RULE_SOLID = "INS-50"
RULE_ASIDE = "INS-51"
RULE_CAP = "INS-52"
RULE_FILL = "INS-53"
#: INS-52: where a cap meets the part, every point within this share of the opening's size of its own loop...
CAP_CUT_TOL = 0.03
#: ...every point of the cap within this share of the opening's size of the rim's plane...
CAP_BULGE = 0.5
#: ...and the fluid's faces from the cap cover at least this share of its area
CAP_COVER = 0.9
#: INS-53: the flood that finds where the fill escapes (the product's leak test grid, INS-5)
LEAK_GRID_CELLS = 2_000_000
#: INS-53: bodies overlap when they share more than this share of the smaller one's volume (looked for on a failed
#: build only, on parts of at most MAX_OVERLAP_SOLIDS bodies, at most MAX_OVERLAP_PAIRS pairs whose boxes meet)
OVERLAP_SHARE = 1e-3
MAX_OVERLAP_SOLIDS = 40
MAX_OVERLAP_PAIRS = 60
#: INS-53: what each failure is, for the stage: the user's to settle (leak, not_connected, cap_failed, overlap,
#: one_opening) or the mesher's own (ours)
PROBLEM_KIND = {"too_few_ports": "one_opening", "no_fluid": "leak", "leak": "leak", "port_off_fluid": "cap_failed",
                "two_fluids": "not_connected", "overlap": "overlap",
                # INT-tmp47: the staged fluid's point lies in the part's metal (engines/bodyfit/internal)
                "seed_in_metal": "openings"}
JOB_FILE = "bodyfit_fluid_job.json"
RECORD_FILE = "bodyfit_fluid.json"
BREP_FILE = "bodyfit_fluid.brep"
#: INT-tmp27: the solid built whose volume disagreed with the staged wall's, kept for the inside wrap to arbitrate
HELD_BREP = "bodyfit_fluid_held.brep"
#: INS-53: each separate space of a fluid of several, as its own solid (k from 1)
SPACE_BREP = "bodyfit_fluid_s{k}.brep"
#: the staged boundary's volume against the solid's: outside this band the two are not the same space
VOLUME_BAND = (0.5, 2.0)
#: a cap loop must match the lid's rim: its extent within this band of the rim's, its centre within half of it
LOOP_EXTENT_BAND = (0.6, 1.7)
#: the rim tolerance tried in turn, as a share of the opening's size
RIM_TOLS = (0.01, 0.04, 0.10)
#: a disc cap: this much wider than the opening, set this share of its size inside the mouth
DISC_GROW = 1.25
DISC_INSET = 0.03
#: INT-tmp38: a disc cap stands for the opening only while it sits within this share of the opening's size below the
#: lid's centre; a rim that dips deeper is not one flat mouth (a slit along the bore, a notch), and the disc set below
#: all of it would end the passage short of the opening - the build stops on that cap instead
RULE_DISC_DEPTH = "INT-tmp38"
DISC_DEPTH_MAX = 0.1
#: how far inside a cap the seeds are tried, as shares of the opening's size
SEED_DEPTHS = (0.02, 0.05, 0.1, 0.2, 0.35, 0.5)
#: at most this many drop-and-rebuild rounds for sealed caps that ended inside the fluid
MAX_ROUNDS = 4
#: INS-26 (cad_tessellate._is_port_mouth): a hole is a port's own bore when coaxial (normals within this cosine),
#: within a quarter of the port's radius of its axis, and at least 0.75 of its radius
MOUTH_COS = 0.99

WORDS = {
    "not_cad": "the file is not a CAD solid, so there are no CAD faces to fit the mesh to",
    "too_few_ports": "it needs at least one inlet and one outlet to build the fluid between them",
    "read_failed": "your CAD file could not be read as a solid",
    "too_big": ("your part has {faces} faces; closing the fluid inside that many would take too long "
                "(hex core takes parts up to {limit})"),
    "timed_out": "closing the fluid inside your part took longer than {minutes:g} minutes",
    "occ_failed": "the CAD kernel could not close the fluid inside your part's faces",
    "no_fluid": ("no closed space lies behind the openings: the inside reaches the outside through a hole "
                 "that is not one of your openings, or the openings are not where the file's holes are"),
    "leak": ("the space filled from {inlet} gets out at about ({x:.1f}, {y:.1f}, {z:.1f}) mm through {through} "
             "that is not one of your openings{offer}"),
    "port_off_fluid": ("the opening {names} could not be capped: its rim is not a closed loop a lid can span (a "
                       "notched or threaded rim, or a slot that is not one clean loop)"),
    "two_fluids": ("{inlet} does not reach {outlets}: the inside of your part is {n} separate spaces ({groups}), "
                   "so no flow can pass between them (a closed valve, or a wall across the passage)"),
    "overlap": ("{n} bodies of your part overlap each other (near ({x:.1f}, {y:.1f}, {z:.1f}) mm), so the space "
                "between them is not one closed fluid; the overlap needs CAD repair"),
    "seed_outside": "the fluid built from your CAD is not the space the openings lead into",
    "volume_off": ("the fluid built from your CAD ({got:.3g} cm3) is not the size of the space the openings "
                   "enclose ({want:.3g} cm3)"),
    "invalid": "the fluid built from your CAD is not a valid solid",
}


def why_words(code: str, **kw) -> str:
    """The reason alone, as a sentence (INS-53's problem words)."""
    try:
        why = WORDS[code].format(**kw)
    except (KeyError, IndexError, ValueError):
        why = WORDS.get(code, code)
    return why


#: INS-51: the step-aside's lead and its close when the standard meshers run next
ASIDE_LEAD = "Hex core stepped aside: "
ASIDE_TAIL = "The standard mesher builds this mesh instead."
#: INT-tmp7: ...and its close when the user named the hex core (nothing else runs)
PINNED_TAIL = "Settle what it says, then run again, or pick another mesher."


def aside_words(code: str, **kw) -> str:
    """INS-51: the step-aside sentence the user reads (the standard meshers run instead)."""
    return f"{ASIDE_LEAD}{why_words(code, **kw)}. {ASIDE_TAIL}"


# ------------------------------------------------------------------------------------------- pure helpers ----
def rim_of(lid_tris: np.ndarray) -> np.ndarray:
    """The rim of a staged lid: the points of the edges only one of its triangles uses (metres, (n, 3))."""
    t = np.asarray(lid_tris, float).reshape(-1, 3, 3)
    if not len(t):
        return np.zeros((0, 3))
    V, inv = np.unique(np.round(t.reshape(-1, 3), 12), axis=0, return_inverse=True)
    F = inv.reshape(-1, 3)
    e = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    u, c = np.unique(e, axis=0, return_counts=True)
    open_e = u[c == 1]
    if not len(open_e):
        return V
    a, b = V[open_e[:, 0]], V[open_e[:, 1]]
    # the rim sampled densely enough that a B-rep edge along it is near a sample everywhere
    k = np.linspace(0.0, 1.0, 5)[:, None, None]
    return (a[None] + k * (b - a)[None]).reshape(-1, 3)


def extent(points: np.ndarray) -> float:
    p = np.asarray(points, float).reshape(-1, 3)
    if len(p) < 2:
        return 0.0
    if len(p) > 400:
        p = p[np.linspace(0, len(p) - 1, 400).astype(int)]
    return float(np.max(np.linalg.norm(p[:, None, :] - p[None, :, :], axis=2)))


def port_size(port: dict) -> float:
    """How big an opening is across: its rim's extent, else the diameter of its area."""
    rim = np.asarray(port.get("rim") or [], float).reshape(-1, 3)
    s = extent(rim) if len(rim) else 0.0
    if s <= 0.0:
        s = 2.0 * math.sqrt(max(float(port.get("area") or 0.0), 0.0) / math.pi)
    return s


def is_port_mouth(c, n, r_hole: float, ports: list[dict], clear) -> bool:
    """INS-26: a hole (centre c, plane normal n, radius r_hole) that is a declared port's own bore."""
    for p in ports:
        pc, pn = np.asarray(p["centroid"], float), np.asarray(p["normal"], float)
        pn = pn / (np.linalg.norm(pn) or 1.0)
        pr = 0.5 * port_size(p)
        if abs(float(np.dot(n, pn))) < MOUTH_COS:
            continue
        off = np.asarray(c, float) - pc
        axial = float(off @ pn)
        lateral = math.sqrt(max(float(off @ off) - axial * axial, 0.0))
        if lateral > 0.25 * pr or r_hole < 0.75 * pr:
            continue
        if abs(axial) <= 0.25 * pr or clear(c, pc):
            return True
    return False


def components(n: int, shared: list[tuple[int, int]]) -> list[list[int]]:
    """Connected groups of n items given the pairs that touch."""
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in shared:
        parent[find(a)] = find(b)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return sorted(groups.values(), key=lambda g: g[0])


def volume_agrees(got: float, want: float | None) -> bool:
    if not want or want <= 0.0 or got <= 0.0:
        return True
    r = got / want
    return VOLUME_BAND[0] <= r <= VOLUME_BAND[1]


# ------------------------------------------------------------------------------------------- the builder ----
class _Stop(Exception):
    def __init__(self, code: str, problem: dict | None = None, **kw):
        super().__init__(code)
        self.code, self.kw, self.problem = code, kw, problem or {}


def problem_of(code: str, words: str, extra: dict | None = None) -> dict:
    """INS-53: the problem the stage shows - its kind (the user's to settle, or the mesher's own), the sentence, and
    where (millimetres) and which openings, when known."""
    kind = PROBLEM_KIND.get(code, "ours")
    return {"rule": RULE_FILL, "kind": kind, "code": code, "users_to_settle": kind != "ours", "words": words,
            **(extra or {})}


def read_shape(cad_path: Path, scale: float):
    """The CAD file's shape in metres (the same readers and scale the product's tessellation uses)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    from meshpipeline.cad.cad_tessellate import is_iges
    from meshpipeline.cad.iges_read import iges_reader
    if cad_path.suffix.lower() == ".brep":
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, str(cad_path), BRep_Builder()):
            raise _Stop("read_failed")
    else:
        reader = iges_reader() if is_iges(cad_path) else STEPControl_Reader()
        if reader.ReadFile(str(cad_path)) != IFSelect_RetDone:
            raise _Stop("read_failed")
        reader.TransferRoots()
        shape = reader.OneShape()
    if abs(scale - 1.0) > 1e-12:
        tr = gp_Trsf()
        tr.SetScaleFactor(float(scale))
        shape = BRepBuilderAPI_Transform(shape, tr, True).Shape()
    return shape


def _explore(shape, kind):
    """The distinct sub-shapes of one kind (each once, however many faces share it)."""
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID, TopAbs_WIRE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape
    cast = {"solid": TopoDS.Solid_s, "face": TopoDS.Face_s, "edge": TopoDS.Edge_s, "wire": TopoDS.Wire_s}[kind]
    ta = {"solid": TopAbs_SOLID, "face": TopAbs_FACE, "edge": TopAbs_EDGE, "wire": TopAbs_WIRE}[kind]
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, ta, m)
    return [cast(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def _edge_samples(edge, n: int = 9) -> np.ndarray | None:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    if BRep_Tool.Degenerated_s(edge):
        return None
    try:
        c = BRepAdaptor_Curve(edge)
    except Exception:  # noqa: BLE001 - an edge with no curve is no rim
        return None
    a, b = c.FirstParameter(), c.LastParameter()
    pts = [c.Value(a + (b - a) * k / (n - 1)) for k in range(n)]
    return np.array([[p.X(), p.Y(), p.Z()] for p in pts])


def _face_from_wire(wire):
    """A face spanning a closed wire: planar when it is flat, else a filling surface; None when neither."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    mf = BRepBuilderAPI_MakeFace(wire, True)
    if mf.IsDone():
        return mf.Face(), "loop"
    try:
        from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
        from OCP.GeomAbs import GeomAbs_C0
        from OCP.TopoDS import TopoDS
        fl = BRepOffsetAPI_MakeFilling()
        for ed in _explore(wire, "edge"):
            fl.Add(ed, GeomAbs_C0)
        fl.Build()
        if fl.IsDone():
            return TopoDS.Face_s(fl.Shape()), "filling"
    except Exception:  # noqa: BLE001 - no filling: the caller falls back
        pass
    return None, ""


def ring_cap_frame(port: dict) -> tuple[np.ndarray, np.ndarray, float]:
    """INT-tmp47: a ring opening's cap - (centre, unit normal, radius) of the flat disc in the mouth's plane spanning the
    ring's OUTER rim (the bore the declared outer size found). The staged lid is the bore less the centre body, so its
    rim runs round both; the outer rim's centre is the rim's middle and its radius the rim's farthest point in the
    plane. Not inset: a centre body's end lies in that plane, and a disc set below it would cut the body, not the
    flow."""
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    rim = np.asarray(port.get("rim") or [], float).reshape(-1, 3)
    c = np.asarray(port["centroid"], float)
    if len(rim) < 3:
        return c, n, 0.5 * port_size(port)
    c = 0.5 * (rim.min(0) + rim.max(0))
    off = rim - c
    lat = off - np.outer(off @ n, n)
    return c, n, float(np.linalg.norm(lat, axis=1).max())


def _ring_cap(port: dict):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt
    c, n, r = ring_cap_frame(port)
    circ = gp_Circ(gp_Ax2(gp_Pnt(*[float(v) for v in c]), gp_Dir(*[float(v) for v in n])), r)
    w = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(circ).Edge()).Wire()
    return BRepBuilderAPI_MakeFace(w, True).Face()


def _rim_loop(edges: list, port: dict, boxed: list | None = None):
    """The part's B-rep loop along a lid's rim: the closed wire, from edges whose samples all lie on the rim,
    whose extent and centre match the rim's, its cap sound by INS-52 when the part's faces are given (`boxed`).
    (face, how, why) or (None, "", why)."""
    from OCP.BRep import BRep_Tool
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS, TopoDS_Vertex
    from OCP.TopTools import TopTools_HSequenceOfShape
    from scipy.spatial import cKDTree
    rim = np.asarray(port.get("rim") or [], float).reshape(-1, 3)
    if len(rim) < 3:
        return None, "", "no rim"
    T = extent(rim)
    centre = 0.5 * (rim.min(0) + rim.max(0))
    tree = cKDTree(rim)
    why = "no edges along the rim"
    for tf in RIM_TOLS:
        tol = max(tf * T, 1e-9)
        near = [ed for ed, s in edges if float(tree.query(s)[0].max()) < tol
                and float(np.linalg.norm(s - centre, axis=1).max()) < 1.2 * T]
        if not near:
            continue
        seq = TopTools_HSequenceOfShape()
        for ed in near:
            seq.Append(ed)
        wires = TopTools_HSequenceOfShape()
        ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(seq, max(1e-9, 1e-4 * T), False, wires)
        found = []
        for i in range(1, wires.Length() + 1):
            w = TopoDS.Wire_s(wires.Value(i))
            v1, v2 = TopoDS_Vertex(), TopoDS_Vertex()
            TopExp.Vertices_s(w, v1, v2)
            if v1.IsNull() or v2.IsNull() or BRep_Tool.Pnt_s(v1).Distance(BRep_Tool.Pnt_s(v2)) > max(1e-9, 1e-3 * T):
                continue
            pts = [s for s in (_edge_samples(e) for e in _explore(w, "edge")) if s is not None]
            if not pts:
                continue
            P = np.vstack(pts)
            ext = extent(P)
            off = float(np.linalg.norm(0.5 * (P.min(0) + P.max(0)) - centre))
            found.append((abs(math.log(max(ext, 1e-12) / T)) + off / T, i, w, ext, off))
        if not found:
            why = "no closed loop along the rim"
            continue
        # INS-52: the loops along the rim, nearest the rim first; one whose cap is unsound gives way to the next. A
        # thin-walled throat has two loops in the mouth's plane (139975: the metal's outer crease, 9 mm, and the
        # bore's, 8 mm, 0.5 mm apart): the outer one's cap cuts the metal, the bore's closes the fluid at the mouth
        for _s, _i, w, ext, off in sorted(found, key=lambda f: (f[0], f[1])):
            if not (LOOP_EXTENT_BAND[0] < ext / T < LOOP_EXTENT_BAND[1]) or off > 0.5 * T:
                why = f"the nearest loop is not the opening (extent {ext / T:.2f} of it, {off / T:.2f} off centre)"
                continue
            face, how = _face_from_wire(w)
            if face is None:
                why = "the loop is neither flat nor fillable"
                continue
            fault = cap_fault(face, w, boxed, T) if boxed is not None else ""
            if not fault:
                return face, how, f"the part's own loop round the opening ({how})"
            why = fault
    return None, "", why


def _disc_offset(port: dict) -> float:
    """How far along the opening's normal a disc cap sits from the lid's centre (metres, <= 0): inside the WHOLE
    rim - a mouth that is not flat (a saddle, a chamfer) dips below its centre - and DISC_INSET of its size more."""
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    c = np.asarray(port["centroid"], float)
    rim = np.asarray(port.get("rim") or [], float).reshape(-1, 3)
    low = min(0.0, float(((rim - c) @ n).min())) if len(rim) else 0.0
    return low - DISC_INSET * port_size(port)


def disc_depth(port: dict) -> float:
    """INT-tmp38: how deep below the lid's centre a disc cap would sit, as a share of the opening's size."""
    T = port_size(port)
    return -_disc_offset(port) / T if T > 0.0 else 0.0


def _disc(port: dict):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    T = port_size(port)
    c = np.asarray(port["centroid"], float) + _disc_offset(port) * n
    circ = gp_Circ(gp_Ax2(gp_Pnt(*c), gp_Dir(*n)), 0.5 * DISC_GROW * T)
    w = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(circ).Edge()).Wire()
    return BRepBuilderAPI_MakeFace(w, True).Face()


def build(job: dict, out_dir: Path) -> dict:
    """INS-50 on one job (see the module); returns the record, writes the brep when ok."""
    t0 = time.monotonic()
    rec: dict = {"rule": RULE_SOLID, "notes": [], "ok": False}
    try:
        _build(job, Path(out_dir), rec)
        rec["ok"] = True
    except _Stop as stop:
        why = why_words(stop.code, **stop.kw)
        rec.update(code=stop.code, words=aside_words(stop.code, **stop.kw), rule_aside=RULE_ASIDE,
                   problem=problem_of(stop.code, why[:1].upper() + why[1:] + ".", stop.problem))
    rec["seconds"] = round(time.monotonic() - t0, 1)
    return rec


def _build(job: dict, out: Path, rec: dict) -> None:
    from OCP.Bnd import Bnd_Box
    from OCP.BOPAlgo import BOPAlgo_MakerVolume
    from OCP.BRep import BRep_Builder
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_IN, TopAbs_INTERNAL
    from OCP.TopoDS import TopoDS_Compound

    ports = [p for p in job.get("ports") or [] if p.get("role") in ("inlet", "outlet")]
    if len(ports) < 2:
        raise _Stop("too_few_ports")
    shape = read_shape(Path(job["cad"]), float(job.get("scale") or 1.0))
    solids = _explore(shape, "solid")
    faces = _explore(shape, "face")
    rec.update(solids=len(solids), faces=len(faces))
    # INT-tmp41: each solid body's own volume, so a fluid that IS one of them is told (region_sanity)
    from meshpipeline.engines.bodyfit.region_sanity import MAX_SOLIDS
    try:
        vols_ = []
        for s in solids[:MAX_SOLIDS]:
            g_ = GProp_GProps()
            BRepGProp.VolumeProperties_s(s, g_)
            vols_.append(abs(float(g_.Mass())))
        rec["solid_volumes_m3"] = vols_
    except Exception:  # noqa: BLE001 - a record only
        rec["solid_volumes_m3"] = []
    limit = int(job.get("max_faces") or 0)
    if limit and len(faces) > limit:
        raise _Stop("too_big", faces=len(faces), limit=limit)
    fluid_domain = bool(job.get("fluid_domain"))
    if fluid_domain and not solids:
        raise _Stop("read_failed")
    bb = Bnd_Box()
    BRepBndLib.Add_s(shape, bb)
    lo = np.array(bb.CornerMin().Coord())
    hi = np.array(bb.CornerMax().Coord())
    diag = float(np.linalg.norm(hi - lo)) or 1.0

    def state(sol, pt) -> bool:
        cl = BRepClass3d_SolidClassifier(sol)
        cl.Perform(gp_Pnt(*[float(v) for v in pt]), 1e-7 * diag)
        return cl.State() == TopAbs_IN

    def in_material(pt) -> bool:
        return (not fluid_domain) and any(state(s, pt) for s in solids)

    edges = [(ed, s) for ed in _explore(shape, "edge") for s in [_edge_samples(ed)] if s is not None]
    boxed = _boxed(faces)
    caps: list[dict] = []
    if not fluid_domain:
        for p in ports:
            if p.get("centre_body"):
                # INT-tmp47: a ring round a centre body - the cap is the flat disc on its outer rim, in the mouth's
                # plane (a hub's struts split the bore's own loop, and the body's end lies in that plane)
                caps.append({"name": p["name"], "role": p["role"], "face": _ring_cap(p), "how": "ring",
                             "declared": True, "port": p})
                continue
            face, how, why = _rim_loop(edges, p, boxed)
            if face is None:
                rec["notes"].append(f"{p['name']}: {why} - a disc cap just inside the mouth")
                face, how = _disc(p), "disc"
            caps.append({"name": p["name"], "role": p["role"], "face": face, "how": how, "declared": True,
                         "port": p})
        caps += _seals(shape, faces, ports, diag, rec)
    seeds = [np.asarray(job["interior_point"], float)] if job.get("interior_point") else []

    def count_caps():
        rec["caps_loop"] = sum(c["how"] == "loop" for c in caps)
        rec["caps_filling"] = sum(c["how"] == "filling" for c in caps)
        rec["caps_disc"] = sum(c["how"] == "disc" for c in caps)
    count_caps()

    def problem(code: str, **kw):
        """A failure the user may settle: overlapping bodies come first (CAD repair's), else this one."""
        ov = _overlap(solids, diag) if len(solids) > 1 and not fluid_domain else None
        if ov is not None:
            return _Stop("overlap", {"at_mm": [round(v * 1000.0, 1) for v in ov[1]], "bodies": ov[0]},
                         n=ov[0], x=ov[1][0] * 1000.0, y=ov[1][1] * 1000.0, z=ov[1][2] * 1000.0)
        return _Stop(code, kw.pop("_problem", None), **kw)

    def deep_discs(names: list[str]) -> None:
        """INT-tmp38: a disc cap set deeper than DISC_DEPTH_MAX below its lid is not the opening - the build stops on
        it (port_off_fluid), and the run meshes the staged wall with its own lid instead (INT-tmp15)."""
        deep = [c for c in caps if c["name"] in names and c["how"] == "disc"
                and disc_depth(c["port"]) > DISC_DEPTH_MAX]
        if not deep:
            return
        rec["disc_too_deep"] = {c["name"]: round(disc_depth(c["port"]), 4) for c in deep}
        rec["notes"].append(f"{RULE_DISC_DEPTH}: " + "; ".join(
            f"{c['name']}: its rim dips so far that a disc inside all of it sits {disc_depth(c['port']):.0%} of the "
            "opening's size below the lid, short of the opening" for c in deep))
        missing = [c["name"] for c in deep]
        raise problem("port_off_fluid", names=" and ".join(missing),
                      _problem={"openings": missing, "caps": dict.fromkeys(missing, "disc"), "rule": RULE_DISC_DEPTH,
                                "at_mm": [[round(v * 1000.0, 1) for v in c["port"]["centroid"]] for c in deep]})

    deep_discs([c["name"] for c in caps if c["declared"]])

    def run_maker():
        mv = BOPAlgo_MakerVolume()
        for f in faces:
            mv.AddArgument(f)
        for c in caps:
            mv.AddArgument(c["face"])
        mv.SetIntersect(True)
        mv.SetRunParallel(bool(job.get("parallel", True)))
        mv.SetFuzzyValue(1e-6 * diag)
        mv.Perform()
        if mv.HasErrors():
            raise _Stop("occ_failed")
        vols = _explore(mv.Shape(), "solid")
        images = []
        for c in caps:
            lst = mv.Modified(c["face"])
            images.append(list(lst) if lst.Size() else [c["face"]])
        return vols, images

    rec["wrong_seals_dropped"] = 0
    chosen: dict[int, list[str]] = {}
    point_of: dict[str, list[float]] = {}
    vols: list = []
    images: list = []
    for _round in range(MAX_ROUNDS):
        vols, images = run_maker()
        rec["volumes"] = len(vols)
        chosen = {}
        point_of.clear()
        for name, pts in _seed_points(ports, caps, images, seeds):
            for pt in pts:
                if in_material(pt):
                    continue
                hit = [i for i, s in enumerate(vols) if state(s, pt)]
                if hit:
                    chosen.setdefault(hit[0], []).append(name)
                    point_of[name] = [float(v) for v in pt]
                    break
        bad = set()
        for k, c in enumerate(caps):
            if c["declared"]:
                continue
            cnt, internal = 0, False
            for i in chosen:
                for f in _explore(vols[i], "face"):
                    if any(f.IsSame(x) for x in images[k]):
                        cnt += 1
                        internal |= f.Orientation() == TopAbs_INTERNAL
            if internal or cnt >= 2:
                bad.add(k)
        # INS-52: a declared cap that does not close the fluid (the fluid's faces from it cover too little of it)
        # gives way to the disc just inside the whole rim
        to_disc = set()
        for k, c in enumerate(caps):
            if not c["declared"] or c["how"] == "disc":
                continue
            on = sum(_area(f) for i in chosen for f in _explore(vols[i], "face")
                     if any(f.IsSame(x) for x in images[k]))
            whole = _area(c["face"])
            if c["port"].get("centre_body") and float(c["port"].get("area") or 0.0) > 0.0:
                # INT-tmp47: a ring's cap spans the bore; the fluid crosses only the ring round the centre body (the
                # staged lid's area)
                whole = min(whole, float(c["port"]["area"]))
            if whole > 0.0 and on / whole < CAP_COVER:
                to_disc.add(k)
                rec["notes"].append(f"{c['name']}: its {c['how']} cap closed {on / whole:.0%} of itself on the fluid "
                                    "- a disc cap just inside the mouth")
        if not bad and not to_disc:
            break
        rec["wrong_seals_dropped"] += len(bad)
        for k in to_disc:
            caps[k] = {**caps[k], "face": _disc(caps[k]["port"]), "how": "disc"}
        deep_discs([caps[k]["name"] for k in to_disc])
        caps = [c for k, c in enumerate(caps) if k not in bad]
        count_caps()
    if not chosen:
        # INS-53: the fill from the inlet escapes - found by the product's own flood on the CAD faces and caps
        code, kw = _leak(faces, caps, ports, diag, in_material, job)
        raise problem(code, **kw)
    # every declared port opens into the fluid: its cap (or, on a fluid domain, its face) is a face of a chosen volume
    port_faces: dict[str, list] = {}
    for p in ports:
        got = []
        for i in chosen:
            for f in _explore(vols[i], "face"):
                if fluid_domain:
                    if _face_on_lid(f, p):
                        got.append(f)
                else:
                    k = next(k for k, c in enumerate(caps) if c["declared"] and c["name"] == p["name"])
                    if any(f.IsSame(x) for x in images[k]):
                        got.append(f)
        port_faces[p["name"]] = got
    if fluid_domain:
        # INT-tmp34: a face two lids take (a ring and the disc it rims, confirmed as two openings on one end) is one
        # opening's only - else the mesh's surface step finds no face of its own for the other and the run ends
        port_faces = _one_claim_each(port_faces, ports)
    missing = [n for n, fs in port_faces.items() if not fs]
    if missing:
        how = {c["name"]: c["how"] for c in caps if c.get("declared")}
        raise problem("port_off_fluid", names=" and ".join(missing),
                      _problem={"openings": missing, "caps": {n: how.get(n) for n in missing},
                                "at_mm": [[round(v * 1000.0, 1) for v in next(p["centroid"] for p in ports
                                                                               if p["name"] == n)]
                                          for n in missing]})
    # INS-53: the fluid is the space FILLED FROM THE INLET - the inlet's volume and every chosen volume joined to it
    # through a face; an opening on a space the fill does not reach is not reached
    idx = sorted(chosen)
    pairs = [(a, b) for ai, a in enumerate(idx) for b in idx[ai + 1:]
             if _share_face(vols[a], vols[b])]
    groups = components(len(idx), [(idx.index(a), idx.index(b)) for a, b in pairs])
    if len(groups) > 1:
        # INS-53: a space with no opening of its own between two that have one is fluid too - the volumes the
        # boolean cut a connected passage into (a seal or a part's face across it); before it the fill read such a
        # passage as separate spaces
        bridge = [i for i in range(len(vols)) if i not in chosen and _fluid_volume(vols[i], in_material, state, diag)]
        if bridge:
            allv = idx + bridge
            links = [(a, b) for ai, a in enumerate(allv) for b in allv[ai + 1:] if _share_face(vols[a], vols[b])]
            comps = components(len(allv), [(allv.index(a), allv.index(b)) for a, b in links])
            joined = [[allv[j] for j in g] for g in comps if any(allv[j] in chosen for j in g)]
            if len(joined) < len(groups):
                rec["bridging_volumes"] = sum(1 for g in joined for v in g if v not in chosen)
                for g in joined:
                    for v in g:
                        chosen.setdefault(v, ["__bridge__"])
                idx = sorted(chosen)
                pairs = [(a, b) for ai, a in enumerate(idx) for b in idx[ai + 1:] if _share_face(vols[a], vols[b])]
                groups = components(len(idx), [(idx.index(a), idx.index(b)) for a, b in pairs])
    role_of = {p["name"]: p["role"] for p in ports}
    held = [{n for j in g for n in chosen[idx[j]] if n in role_of} for g in groups]
    spaces = len(groups) > 1 and all({"inlet", "outlet"} <= {role_of[n] for n in h} for h in held)
    if len(groups) > 1 and spaces:
        # INS-53, SEPARATE SPACES: every space holds an inlet and an outlet of its own (a cross-drilled block's
        # separate drillings, side-by-side ducts) - each is a flow of its own, so each is the fluid filled from its own
        # inlet, kept side by side in the solid; the mesher meshes each and puts them in one mesh (LAD-cfd-25)
        rec["notes"].append(f"the inside of the part is {len(groups)} separate spaces, each with its own inlet and "
                            "outlet: each is meshed as a flow of its own")
    want_all = None
    if len(groups) > 1 and not spaces:
        # INT-tmp16: the spaces that hold an inlet AND an outlet are meshed; each other space is told and left out
        # (its openings as wall); only when no space holds both does the run stop on it, as before
        kept, left = fed_spaces(held, role_of)
        if kept:
            want_all = _volume_of([vols[idx[j]] for g in groups for j in g])
            told: list[dict] = []
            gone: set[str] = set()
            for k in left:
                ns = sorted(n for n in held[k] if n in role_of)
                at = _centre_mm([vols[idx[j]] for j in groups[k]])
                told.append({"openings": ns, "at_mm": at, "words": space_left_words(ns, at), "rule": RULE_SPACES})
                gone.update(ns)
            rec["spaces_left_out"] = told
            rec["notes"] += [t["words"] for t in told]
            groups_kept = [[idx[j] for j in groups[k]] for k in kept]
            idx = sorted(i for g in groups_kept for i in g)
            groups = [[idx.index(i) for i in g] for g in groups_kept]
            held = [{n for j in g for n in chosen[idx[j]] if n in role_of} for g in groups]
            spaces = len(groups) > 1
            port_faces = {n: fs for n, fs in port_faces.items() if n not in gone}
            ports = [p for p in ports if p["name"] not in gone]
            first_in = next((p["name"] for p in ports if p["role"] == "inlet"), None)
            if first_in and point_of.get(first_in):
                rec["interior_point"] = point_of[first_in]       # a point in the space meshed (its inlet's seed)
    if len(groups) > 1 and not spaces:
        names = []
        for g in groups:
            ns = sorted({n for j in g for n in chosen[idx[j]] if n not in ("__interior__", "__bridge__")})
            names.append(", ".join(ns) if ns else "no opening")
        inlets = [p["name"] for p in ports if p["role"] == "inlet"] or [ports[0]["name"]]
        fill = next((g for g in groups if inlets[0] in {n for j in g for n in chosen[idx[j]]}), groups[0])
        filled = {n for j in fill for n in chosen[idx[j]]}
        cut_off = [p["name"] for p in ports if p["name"] not in filled]
        # where the spaces come nearest each other and how thick the part is between them there, for the stage
        where = _separation([vols[idx[j]] for j in fill], [vols[idx[j]] for g in groups if g is not fill for j in g])
        raise problem("two_fluids", n=len(groups), groups="; ".join(names), inlet=inlets[0],
                      outlets=" or ".join(cut_off) or "the other openings",
                      _problem={"inlet": inlets[0], "not_reached": cut_off, "spaces": names, **where})
    if seeds and want_all is None and not any(state(vols[i], seeds[0]) for i in idx):
        # (with spaces left out, INT-tmp16, the staging's one point may lie in one of them: each kept space has its
        # own point, its inlet's seed)
        raise _Stop("seed_outside")
    comp = TopoDS_Compound()
    bld = BRep_Builder()
    bld.MakeCompound(comp)
    for i in idx:
        bld.Add(comp, vols[i])
    if not BRepCheck_Analyzer(comp).IsValid():
        raise _Stop("invalid")
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(comp, g)
    vol = abs(float(g.Mass()))
    rec["volume_m3"] = vol
    want = job.get("staged_volume_m3")
    rec["staged_volume_m3"] = want
    agrees = volume_agrees(vol if want_all is None else want_all, want)
    out.mkdir(parents=True, exist_ok=True)
    # INT-tmp27: a solid whose volume disagrees with the staged wall's is kept aside (HELD_BREP), every record field
    # written, for the inside wrap to arbitrate - the staged wall may be the one in the wrong
    BRepTools.Write_s(comp, str(out / (BREP_FILE if agrees else HELD_BREP)))
    rec["fluid_volumes"] = len(idx)
    if spaces:
        rec["spaces"] = _write_spaces(out, [[vols[idx[j]] for j in g] for g in groups], held, ports, point_of)
    rec["caps"] = [{"name": n, "role": next(p["role"] for p in ports if p["name"] == n),
                    "how": next((c["how"] for c in caps if c.get("declared") and c["name"] == n), "face"),
                    "faces": len(fs), "face_centroids": [_centroid(f) for f in fs],
                    # INT-tmp34: each face's area beside its centre, so the mesh's surface step tells apart faces
                    # whose centres coincide
                    "face_areas": [_area(f) for f in fs],
                    # INT-tmp49: each face's rim box, so the mesh's surface step takes a face for the opening only
                    # where it lies on this face, never on a centre that merely coincides
                    "face_boxes": [rim_box(face_rim(f)) for f in fs],
                    "area_m2": float(sum(_area(f) for f in fs))} for n, fs in port_faces.items()]
    rec["sealed_on_fluid"] = sum(1 for k, c in enumerate(caps) if not c["declared"]
                                 and any(_share_any(vols[i], images[k]) for i in idx))
    rec["fluid_faces"] = sum(len(_explore(vols[i], "face")) for i in idx)
    rec["bbox_m"] = [*lo.tolist(), *hi.tolist()]
    if not agrees:
        rec["held_brep"] = HELD_BREP
        raise _Stop("volume_off", got=vol * 1e6, want=float(want or 0.0) * 1e6)


#: INT-tmp34: ONE FACE, ONE OPENING ON A FLUID DOMAIN. In the lab, an end face split into a ring and the disc it rims,
#: confirmed as two openings; each opening's lid took both faces (their centres coincide), the mesh's surface step gave
#: both to the first and found "no CAD face for the opening" outlet_2 - the run ended at its first step. A face more
#: than one lid takes goes to the opening whose own area it matches best (by ratio), and an opening left with no
#: face takes back, from one holding several, the face that matches it best.
RULE_ONE_CLAIM = "INT-tmp34"


def face_owners(face_areas: list[float], claims: list[list[str]], port_area: dict[str, float]) -> list[str]:
    """INT-tmp34: the one opening each face goes to. `claims[k]`: the openings whose lid takes face k (in port order);
    a face one lid takes is that opening's; of several, the one whose own area (`port_area`) is nearest the face's by
    ratio (the first on a tie or with no area). Then an opening that claimed a face but holds none takes, from an
    opening holding two or more, the face of its claim nearest its own area."""
    def miss(a: float, name: str) -> float:
        pa = float(port_area.get(name) or 0.0)
        return abs(math.log(a / pa)) if a > 0.0 and pa > 0.0 else math.inf
    def best(a: float, ns: list[str]) -> str:
        return min(ns, key=lambda n: (miss(a, n), ns.index(n)))
    owner = [ns[0] if len(ns) == 1 else best(a, ns) for a, ns in zip(face_areas, claims, strict=True)]
    for name in dict.fromkeys(n for ns in claims for n in ns):
        if name in owner:
            continue
        held = {o: owner.count(o) for o in owner}
        mine = [k for k, ns in enumerate(claims) if name in ns and held.get(owner[k], 0) >= 2]
        if mine:
            k = min(mine, key=lambda j: (miss(face_areas[j], name), j))
            owner[k] = name
    return owner


def _one_claim_each(port_faces: dict[str, list], ports: list[dict]) -> dict[str, list]:
    """INT-tmp34 on the CAD faces: each face once (TopoDS IsSame), its owner by face_owners."""
    faces: list = []
    claims: list[list[str]] = []
    for name, fs in port_faces.items():
        for f in fs:
            k = next((j for j, g in enumerate(faces) if g.IsSame(f)), None)
            if k is None:
                faces.append(f)
                claims.append([name])
            elif name not in claims[k]:
                claims[k].append(name)
    if all(len(c) == 1 for c in claims):
        return port_faces
    owner = face_owners([_area(f) for f in faces], claims, {p["name"]: float(p.get("area") or 0.0) for p in ports})
    out: dict[str, list] = {n: [] for n in port_faces}
    for f, o in zip(faces, owner, strict=True):
        out[o].append(f)
    return out


#: INT-tmp16: a fluid of separate spaces where not every space is fed meshes the spaces that hold an inlet AND an
#: outlet and tells each other space; only when none holds both does two_fluids stop the run
RULE_SPACES = "INT-tmp16"


def fed_spaces(held: list[set], role_of: dict[str, str]) -> tuple[list[int], list[int]]:
    """INT-tmp16: (the spaces holding an inlet and an outlet, the others) by index into `held` (each space's openings)."""
    kept = [k for k, h in enumerate(held) if {"inlet", "outlet"} <= {role_of.get(n, "") for n in h}]
    return kept, [k for k in range(len(held)) if k not in kept]


def space_left_words(openings: list[str], at_mm) -> str:
    """INT-tmp16: the sentence for a space left out (no inlet and outlet of its own)."""
    where = ""
    try:
        x, y, z = (float(v) for v in at_mm)
        where = f" at about ({x:.1f}, {y:.1f}, {z:.1f}) mm"
    except (TypeError, ValueError):
        pass
    if not openings:
        return f"the space{where} has no opening, so it was not meshed"
    names = openings[0] if len(openings) == 1 else ", ".join(openings[:-1]) + " and " + openings[-1]
    return (f"the space{where} holds only {names}, with no inlet and outlet of its own, so it was not meshed: open "
            "the way between it and the rest in the CAD, or mark an inlet and an outlet on it, to mesh it")


def _volume_of(vols: list) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    total = 0.0
    for v in vols:
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(v, g)
        total += abs(float(g.Mass()))
    return total


def _centre_mm(vols: list) -> list[float] | None:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    try:
        m, c = 0.0, np.zeros(3)
        for v in vols:
            g = GProp_GProps()
            BRepGProp.VolumeProperties_s(v, g)
            w = abs(float(g.Mass()))
            p = g.CentreOfMass()
            c += w * np.array([p.X(), p.Y(), p.Z()])
            m += w
        return [round(float(x) * 1000.0, 1) + 0.0 for x in c / m] if m > 0 else None
    except Exception:  # noqa: BLE001 - told without its place
        return None


def _write_spaces(out: Path, groups: list[list], held: list[set], ports: list[dict],
                  point_of: dict[str, list[float]]) -> list[dict]:
    """INS-53's separate spaces, each its own solid (SPACE_BREP, k from 1): [{"brep", "openings" (in the declared
    order), "point" (a point inside it, metres: its first inlet's seed), "volume_m3"}]."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.GProp import GProp_GProps
    from OCP.TopoDS import TopoDS_Compound
    spaces = []
    for k, (vs, names) in enumerate(zip(groups, held, strict=True), start=1):
        comp = TopoDS_Compound()
        bld = BRep_Builder()
        bld.MakeCompound(comp)
        for v in vs:
            bld.Add(comp, v)
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(comp, g)
        name = SPACE_BREP.format(k=k)
        BRepTools.Write_s(comp, str(out / name))
        order = [p["name"] for p in ports if p["name"] in names]
        first = next((n for n in order if next(p["role"] for p in ports if p["name"] == n) == "inlet"), order[0])
        spaces.append({"brep": name, "openings": order, "point": point_of.get(first),
                       "volume_m3": abs(float(g.Mass()))})
    return spaces


def nice_up(x: float) -> float:
    """A round size at or above x (steps of half its power of ten): 0.37 -> 0.4, 1.2 -> 1.5, 7.2 -> 7.5."""
    if x <= 0.0:
        return 0.0
    mag = 10.0 ** math.floor(math.log10(x))
    return round(math.ceil(x / mag * 2.0 - 1e-9) / 2.0 * mag, 9)


def leak_offer(gap_mm: float | None, user_mm: float) -> tuple[str, float | None]:
    """INS-53 with INS-8: what the stage offers for a leak gap_mm wide when the user's leak size is user_mm - (the
    words after the leak's place, the leak size that would seal it or None)."""
    if gap_mm is None or not math.isfinite(gap_mm):
        return "; it is too wide to seal as a leak - is one of your openings missing?", None
    if user_mm and user_mm >= gap_mm:
        return (f"; your leak size ({user_mm:.3g} mm) closes it for the standard mesher, but this mesher fits the CAD "
                "faces and cannot close a gap in them"), None
    size = nice_up(1.25 * gap_mm)
    return f"; set the leak size on the picture to {size:g} mm to seal it", size


def _leak(faces, caps, ports, diag, in_material, job) -> tuple[str, dict]:
    """INS-53: where the fill from the inlet gets out of the CAD faces and caps - the product's own flood (INS-5,
    cad/inside_space.leak_test) from just inside the inlet's cap. ("leak", its words and problem) when found, else
    ("no_fluid", {})."""
    inlet = next((p for p in ports if p["role"] == "inlet"), ports[0])
    try:
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Compound

        from meshpipeline.cad.cad_tessellate import _triangles_of
        from meshpipeline.cad.inside_space import leak_test
        comp = TopoDS_Compound()
        bld = BRep_Builder()
        bld.MakeCompound(comp)
        for f in faces:
            bld.Add(comp, f)
        for c in caps:
            bld.Add(comp, c["face"])
        from meshpipeline.cad.occ_box import incremental_mesh
        incremental_mesh(comp, 2e-3 * diag, 0.5)
        T = np.asarray(_triangles_of(comp), float).reshape(-1, 3, 3)
        if not len(T):
            return "no_fluid", {}
        V, inv = np.unique(T.reshape(-1, 3), axis=0, return_inverse=True)
        F = inv.reshape(-1, 3)
        n = np.asarray(inlet["normal"], float)
        n = n / (np.linalg.norm(n) or 1.0)
        size = port_size(inlet)
        rim = np.asarray(inlet.get("rim") or [], float).reshape(-1, 3)
        c0 = np.asarray(inlet["centroid"], float)
        # past the cap, whichever it is (below the whole rim), and deep enough that the flood's thickened wall (up to
        # four cubes) does not swallow it: the deepest of the seed depths first
        c0 = c0 + (min(0.0, float(((rim - c0) @ n).min())) if len(rim) else 0.0) * n
        seed = next((c0 - fr * size * n for fr in sorted(SEED_DEPTHS, reverse=True) if fr > 2.0 * DISC_INSET
                     and not in_material(c0 - fr * size * n)), None)
        if seed is None:
            return "no_fluid", {}
        leak, _facts = leak_test(V, F, seed, cells=int(job.get("leak_cells") or LEAK_GRID_CELLS))
    except Exception:  # noqa: BLE001 - no place found: the plain sentence stands
        return "no_fluid", {}
    if leak is None:
        return "no_fluid", {}
    at = [round(float(v) * 1000.0, 1) for v in leak.point]
    gap = float(leak.width) * 1000.0 if math.isfinite(leak.width) else None
    user = float(job.get("close_leaks_m") or 0.0) * 1000.0
    offer, seal = leak_offer(gap, user)
    through = f"a gap about {gap:.2g} mm wide" if gap is not None else "a wide way"
    return "leak", {"inlet": inlet["name"], "x": at[0], "y": at[1], "z": at[2], "through": through, "offer": offer,
                    "_problem": {"inlet": inlet["name"], "at_mm": at, "gap_mm": None if gap is None else round(gap, 3),
                                 "close_leaks_up_to_mm": seal, "user_close_leaks_mm": user or None}}


def _overlap(solids, diag) -> tuple[int, list] | None:
    """INS-53: bodies of the part that overlap each other (CAD repair's to settle): (how many bodies, the middle of the
    first overlap, metres) or None. Only on a failed build, on at most MAX_OVERLAP_PAIRS pairs whose boxes meet."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    if len(solids) > MAX_OVERLAP_SOLIDS:
        return None
    boxes = []
    vols = []
    for s in solids:
        b = Bnd_Box()
        BRepBndLib.Add_s(s, b)
        boxes.append(b)
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(s, g)
        vols.append(abs(float(g.Mass())))
    hit: set[int] = set()
    where = None
    tried = 0
    for i in range(len(solids)):
        for j in range(i + 1, len(solids)):
            if boxes[i].IsOut(boxes[j]) or tried >= MAX_OVERLAP_PAIRS:
                continue
            tried += 1
            v = 0.0
            g = GProp_GProps()
            try:
                com = BRepAlgoAPI_Common(solids[i], solids[j])
                if com.IsDone():
                    BRepGProp.VolumeProperties_s(com.Shape(), g)
                    v = abs(float(g.Mass()))
            except Exception:  # noqa: BLE001 - a pair the kernel cannot intersect is not called overlapping
                v = 0.0
            if v > OVERLAP_SHARE * min(vols[i], vols[j]) and v > 0.0:
                hit.update((i, j))
                if where is None:
                    c = g.CentreOfMass()
                    where = [c.X(), c.Y(), c.Z()]
    return (len(hit), where) if hit and where is not None else None


def _boxed(faces) -> list:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    out = []
    for f in faces:
        b = Bnd_Box()
        BRepBndLib.Add_s(f, b)
        out.append((f, b))
    return out


def _to_polyline(P: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Each point's distance to the nearest of the segments a->b."""
    d = b - a
    L2 = np.einsum("ij,ij->i", d, d)
    L2[L2 <= 0.0] = 1e-30
    out = np.empty(len(P))
    for i in range(0, len(P), 256):
        p = P[i:i + 256, None, :]
        t = np.clip(np.einsum("ijk,jk->ij", p - a[None], d) / L2[None], 0.0, 1.0)
        q = a[None] + t[..., None] * d[None]
        out[i:i + 256] = np.linalg.norm(p - q, axis=-1).min(axis=1)
    return out


def cap_fault(face, wire, boxed, size: float) -> str:
    """INS-52: why a cap on the loop `wire` (an opening `size` across) is not kept - it meets the part away from its
    own loop (it cuts into the passage), or it bulges away from the rim's plane - or "" when it is sound."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepBndLib import BRepBndLib
    from OCP.TopoDS import TopoDS_Compound
    segs_a, segs_b, rim = [], [], []
    for e in _explore(wire, "edge"):
        s = _edge_samples(e, 65)
        if s is None:
            continue
        segs_a.append(s[:-1])
        segs_b.append(s[1:])
        rim.append(s)
    if not rim:
        return ""
    A, B, R = np.vstack(segs_a), np.vstack(segs_b), np.vstack(rim)
    # it bulges: the cap's own points far off the rim's plane
    c = R.mean(axis=0)
    _u, _s, vt = np.linalg.svd(R - c, full_matrices=False)
    pts = _cap_points([face], nmax=49)
    if pts:
        off = np.abs((np.asarray(pts) - c) @ vt[2])
        rim_off = float(np.abs((R - c) @ vt[2]).max())
        if float(off.max()) - rim_off > CAP_BULGE * size:
            return f"the cap bulges {float(off.max()) / size:.2f} of the opening's size off the rim"
    # it cuts into the passage: where it meets the part's faces, away from its own loop
    cb = Bnd_Box()
    BRepBndLib.Add_s(face, cb)
    cb.Enlarge(0.01 * size)
    comp = TopoDS_Compound()
    bld = BRep_Builder()
    bld.MakeCompound(comp)
    n = 0
    for f, b in boxed:
        if not b.IsOut(cb):
            bld.Add(comp, f)
            n += 1
    if not n:
        return ""
    try:
        sec = BRepAlgoAPI_Section(comp, face)
        if not sec.IsDone():
            return ""
        got = [s for ed in _explore(sec.Shape(), "edge") for s in [_edge_samples(ed, 9)] if s is not None]
    except Exception:  # noqa: BLE001 - a section the kernel cannot make is not a cut
        return ""
    if not got:
        return ""
    far = float(_to_polyline(np.vstack(got), A, B).max())
    if far > CAP_CUT_TOL * size:
        return f"the cap meets the part {far / size:.2f} of the opening's size away from its rim (it cuts the passage)"
    return ""


def _seed_points(ports, caps, images, seeds):
    """(name, points to try in turn) per declared port - the centre, then points over its cap, each a little
    inside - and the staging's interior point."""
    out = []
    for p in ports:
        n = np.asarray(p["normal"], float)
        n = n / (np.linalg.norm(n) or 1.0)
        T = port_size(p)
        bases = [np.asarray(p["centroid"], float)]
        k = next((k for k, c in enumerate(caps) if c.get("declared") and c["name"] == p["name"]), None)
        if k is not None:
            bases += _cap_points(images[k])
        # inside the cap first (the staged normal points out of the fluid); the other side second, as the lab did (a
        # lid whose normal was read from its plane alone may point either way)
        pts = [b - fr * T * n for b in bases for fr in SEED_DEPTHS] + [b + fr * T * n for b in bases
                                                                       for fr in SEED_DEPTHS]
        out.append((p["name"], pts))
    if seeds:
        out.append(("__interior__", list(seeds)))
    return out


def _cap_points(faces, nmax: int = 24) -> list:
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN
    from OCP.TopoDS import TopoDS
    out = []
    for f in faces:
        f = TopoDS.Face_s(f)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
        srf = BRep_Tool.Surface_s(f)
        fc = BRepTopAdaptor_FClass2d(f, 1e-9)
        for i in range(1, 8):
            for j in range(1, 8):
                uv = gp_Pnt2d(u0 + (u1 - u0) * i / 8, v0 + (v1 - v0) * j / 8)
                if fc.Perform(uv) == TopAbs_IN:
                    q = srf.Value(uv.X(), uv.Y())
                    out.append(np.array([q.X(), q.Y(), q.Z()]))
    if len(out) > nmax:
        out = [out[i] for i in np.linspace(0, len(out) - 1, nmax).astype(int)]
    return out


def _seals(shape, faces, ports, diag, rec) -> list[dict]:
    """INS-50's sealing: every hole of the part that sees the outside, not a declared port's own bore, capped."""
    from OCP.BRepIntCurveSurface import BRepIntCurveSurface_Inter
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    from meshpipeline.cad.cad_tessellate import seam_holes

    def sees_outside(c, n) -> bool:
        for sgn in (1.0, -1.0):
            ray = BRepIntCurveSurface_Inter()
            ray.Init(shape, gp_Lin(gp_Pnt(*c), gp_Dir(*(sgn * n))), 1e-7 * diag)
            hit = False
            while ray.More():
                if ray.W() > 1e-5 * diag:
                    hit = True
                    break
                ray.Next()
            if not hit:
                return True
        return False

    def clear(a, b) -> bool:
        d = np.asarray(b, float) - np.asarray(a, float)
        L = float(np.linalg.norm(d))
        if L <= 0.0:
            return True
        ray = BRepIntCurveSurface_Inter()
        ray.Init(shape, gp_Lin(gp_Pnt(*a), gp_Dir(*(d / L))), 1e-9)
        while ray.More():
            if 1e-6 * L < ray.W() < L * (1.0 - 1e-3):
                return False
            ray.Next()
        return True

    out: list[dict] = []
    n_skip = n_fail = n_mouth = 0
    for f in faces:
        wires = _explore(f, "wire")
        try:
            extra = seam_holes(f)
        except Exception:  # noqa: BLE001 - a face whose seam cannot be read has no seam holes
            extra = []
        if len(wires) < 2 and not extra:
            continue
        ow = BRepTools.OuterWire_s(f)
        for w in wires + extra:
            if w.IsSame(ow):
                continue
            pts = [s for s in (_edge_samples(e) for e in _explore(w, "edge")) if s is not None]
            if not pts:
                continue
            P = np.vstack(pts)
            c = 0.5 * (P.min(0) + P.max(0))
            _u, _s, vt = np.linalg.svd(P - c)
            nrm = vt[2] / (np.linalg.norm(vt[2]) or 1.0)
            if is_port_mouth(c, nrm, 0.5 * extent(P), ports, clear):
                n_mouth += 1
                continue
            if not sees_outside(c, nrm):
                n_skip += 1
                continue
            face, how = _face_from_wire(w)
            if face is None:
                n_fail += 1
                continue
            out.append({"name": "sealed", "role": "wall", "face": face, "how": how, "declared": False})
    rec.update(holes_sealed=len(out), holes_port_mouth=n_mouth, holes_not_seeing_outside=n_skip,
               holes_cap_failed=n_fail)
    return out


def _fluid_volume(sol, in_material, state, diag: float) -> bool:
    """A volume of the boolean that holds fluid: a point inside it (its centre, else a 4 x 4 x 4 sample of its box) is
    not in the part's material."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(sol, g)
    if abs(float(g.Mass())) < (1e-6 * diag) ** 3:
        return False
    c = g.CentreOfMass()
    cands = [(c.X(), c.Y(), c.Z())]
    bb = Bnd_Box()
    BRepBndLib.Add_s(sol, bb)
    lo, hi = np.array(bb.CornerMin().Coord()), np.array(bb.CornerMax().Coord())
    t = (np.arange(4) + 0.5) / 4.0
    cands += [tuple(lo + (hi - lo) * np.array([a, b, cc])) for a in t for b in t for cc in t]
    for pt in cands:
        if state(sol, pt):
            return not in_material(pt)
    return False


def _separation(a_vols, b_vols) -> dict:
    """INS-53: where two spaces of the fluid come nearest each other ({at_mm: the midpoint, wall_mm: the distance -
    the thickness of the part between them there; 0 when they touch without sharing a face}), {} when unknown."""
    try:
        from OCP.BRep import BRep_Builder
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.TopoDS import TopoDS_Compound
        ca, cb = TopoDS_Compound(), TopoDS_Compound()
        bld = BRep_Builder()
        bld.MakeCompound(ca)
        bld.MakeCompound(cb)
        for v in a_vols:
            bld.Add(ca, v)
        for v in b_vols:
            bld.Add(cb, v)
        d = BRepExtrema_DistShapeShape(ca, cb)
        if not d.IsDone() or d.NbSolution() < 1:
            return {}
        p1, p2 = np.array(d.PointOnShape1(1).Coord()), np.array(d.PointOnShape2(1).Coord())
        return {"at_mm": [round(float(v) * 1000.0, 2) for v in 0.5 * (p1 + p2)],
                "wall_mm": round(float(d.Value()) * 1000.0, 3)}
    except Exception:  # noqa: BLE001 - the record without the place
        return {}


def _share_face(a, b) -> bool:
    fb = _explore(b, "face")
    return any(any(fa.IsSame(x) for x in fb) for fa in _explore(a, "face"))


def _share_any(vol, faces) -> bool:
    return any(any(f.IsSame(x) for x in faces) for f in _explore(vol, "face"))


def _centroid(face) -> list[float]:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    c = g.CentreOfMass()
    return [c.X(), c.Y(), c.Z()]


def _area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return abs(float(g.Mass()))


#: INT-tmp49: A FACE IS AN OPENING'S ONLY WHEN IT LIES ON THE OPENING'S LID. A fluid domain's port face was found by
#: its centre alone (near the lid's plane, within half the opening's size of the lid's centre): a cyclone's flat lid -
#: a ring round its 51 mm outlet mouth, in the mouth's plane, its centre on the same axis - was taken as the outlet
#: too, and the delivered outlet was 24.6 times the opening (49,824 mm2 against 2,023). Now every point along the
#: face's edges must lie on the staged lid: within LID_REACH of the opening's size of the lid's triangles (with no
#: triangles staged: of its plane, and within half its size of its centre). The face's centre still lies on the lid's
#: plane (a ring's centre is in its hole, so it is not asked to lie on the triangles).
RULE_ON_LID = "INT-tmp49"
LID_REACH = 0.05
#: points read along each edge of a face for its rim (on the CAD kernel's side and on gmsh's, internal_mesh)
RIM_SAMPLES = 33


def points_to_triangles(points, tris) -> np.ndarray:
    """Each point's distance to the nearest of the triangles (any one unit in, the same out)."""
    p = np.asarray(points, dtype=float).reshape(-1, 3)
    t = np.asarray(tris, dtype=float).reshape(-1, 3, 3)
    if not len(t):
        return np.full(len(p), np.inf)
    a, b, c = t[:, 0], t[:, 1], t[:, 2]
    n = np.cross(b - a, c - a)
    nn = np.linalg.norm(n, axis=1)
    un = n / np.maximum(nn, 1e-300)[:, None]
    out = np.empty(len(p))
    step = max(1, 200_000 // len(t))
    for s in range(0, len(p), step):
        q = p[s:s + step]
        h = np.einsum("nmk,mk->nm", q[:, None, :] - a[None], un)
        f = q[:, None, :] - h[..., None] * un[None]
        inside = np.broadcast_to(nn[None] > 0.0, h.shape).copy()
        for u, v in ((a, b), (b, c), (c, a)):
            inside &= np.einsum("nmk,mk->nm", np.cross((v - u)[None], f - u[None]), n) >= 0.0
        d = np.where(inside, np.abs(h), np.inf)
        for u, v in ((a, b), (b, c), (c, a)):
            uv = v - u
            w = np.einsum("nmk,mk->nm", q[:, None, :] - u[None], uv) / np.maximum(np.einsum("mk,mk->m", uv, uv),
                                                                                     1e-300)[None]
            foot = u[None] + np.clip(w, 0.0, 1.0)[..., None] * uv[None]
            d = np.minimum(d, np.linalg.norm(q[:, None, :] - foot, axis=2))
        out[s:s + step] = d.min(axis=1)
    return out


def on_lid(points, port: dict) -> bool:
    """INT-tmp49: every point lies on the opening's staged lid - within LID_REACH of its size of the lid's triangles
    (`port["lid"]`), or, with none staged, of the lid's plane and within half its size of its centre."""
    P = np.asarray(points, float).reshape(-1, 3)
    if not len(P):
        return False
    T = port_size(port)
    reach = LID_REACH * T
    lid = np.asarray(port.get("lid") or [], float).reshape(-1, 3, 3)
    if len(lid):
        return float(points_to_triangles(P, lid).max()) <= reach
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    off = P - np.asarray(port["centroid"], float)
    along = np.abs(off @ n)
    lateral = np.linalg.norm(off - np.outer(off @ n, n), axis=1)
    return float(along.max()) <= reach and float(lateral.max()) <= 0.5 * T + reach


def face_rim(face, n: int = RIM_SAMPLES) -> np.ndarray:
    """INT-tmp49: the points along every edge of a face (RIM_SAMPLES on each; (k, 3), the shape's units)."""
    got = [s for ed in _explore(face, "edge") for s in [_edge_samples(ed, n)] if s is not None]
    return np.vstack(got) if got else np.zeros((0, 3))


def rim_box(points) -> list[float]:
    """INT-tmp49: the box of a face's rim points [x0, y0, z0, x1, y1, z1] ([] when there are none)."""
    P = np.asarray(points, float).reshape(-1, 3)
    return [*P.min(axis=0).tolist(), *P.max(axis=0).tolist()] if len(P) else []


def _face_on_lid(face, port: dict) -> bool:
    """A fluid domain's port face: its centre near the lid (on the rim's plane, inside its extent) and, INT-tmp49,
    every point along its edges on the staged lid itself (on_lid)."""
    c = np.asarray(_centroid(face))
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    T = port_size(port)
    off = c - np.asarray(port["centroid"], float)
    along = abs(float(off @ n))
    lateral = float(np.linalg.norm(off - (off @ n) * n))
    if not (along <= 0.02 * T and lateral <= 0.5 * T):
        return False
    rim = face_rim(face)
    return on_lid(rim, port) if len(rim) else True


# ------------------------------------------------------------------------------------------- the process ----
def main(argv: list[str]) -> int:
    ws = Path(argv[0])
    job = json.loads((ws / JOB_FILE).read_text())
    rec = build(job, ws)
    (ws / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
    print("BODYFIT_FLUID", json.dumps({k: v for k, v in rec.items() if k != "caps"}, default=float), flush=True)
    return 0 if rec.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
