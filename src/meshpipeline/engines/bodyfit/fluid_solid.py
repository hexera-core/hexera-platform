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
JOB_FILE = "bodyfit_fluid_job.json"
RECORD_FILE = "bodyfit_fluid.json"
BREP_FILE = "bodyfit_fluid.brep"
#: the staged boundary's volume against the solid's: outside this band the two are not the same space
VOLUME_BAND = (0.5, 2.0)
#: a cap loop must match the lid's rim: its extent within this band of the rim's, its centre within half of it
LOOP_EXTENT_BAND = (0.6, 1.7)
#: the rim tolerance tried in turn, as a share of the opening's size
RIM_TOLS = (0.01, 0.04, 0.10)
#: a disc cap: this much wider than the opening, set this share of its size inside the mouth
DISC_GROW = 1.25
DISC_INSET = 0.03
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
                "(the CAD-fitted mesher takes parts up to {limit})"),
    "timed_out": "closing the fluid inside your part took longer than {minutes:g} minutes",
    "occ_failed": "the CAD kernel could not close the fluid inside your part's faces",
    "no_fluid": ("no closed space lies behind the openings: the inside reaches the outside through a hole "
                 "that is not one of your openings, or the openings are not where the file's holes are"),
    "port_off_fluid": "the opening {names} does not open into the fluid built from your CAD",
    "two_fluids": ("the inside of your part is {n} separate spaces ({groups}): no flow can pass from one to "
                   "the other (a closed valve, or a wall across the passage)"),
    "seed_outside": "the fluid built from your CAD is not the space the openings lead into",
    "volume_off": ("the fluid built from your CAD ({got:.3g} cm3) is not the size of the space the openings "
                   "enclose ({want:.3g} cm3)"),
    "invalid": "the fluid built from your CAD is not a valid solid",
}


def aside_words(code: str, **kw) -> str:
    """INS-51: the step-aside sentence the user reads (the standard meshers run instead)."""
    try:
        why = WORDS[code].format(**kw)
    except (KeyError, IndexError, ValueError):
        why = WORDS.get(code, code)
    return f"The CAD-fitted mesher stepped aside: {why}. The standard mesher builds this mesh instead."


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
    def __init__(self, code: str, **kw):
        super().__init__(code)
        self.code, self.kw = code, kw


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


def _rim_loop(edges: list, port: dict):
    """The part's B-rep loop along a lid's rim: the closed wire, from edges whose samples all lie on the rim,
    whose extent and centre match the rim's. (face, how, why) or (None, "", why)."""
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
        best = None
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
            score = abs(math.log(max(ext, 1e-12) / T)) + off / T
            if best is None or score < best[0]:
                best = (score, w, ext, off)
        if best is None:
            why = "no closed loop along the rim"
            continue
        _s, w, ext, off = best
        if not (LOOP_EXTENT_BAND[0] < ext / T < LOOP_EXTENT_BAND[1]) or off > 0.5 * T:
            why = f"the nearest loop is not the opening (extent {ext / T:.2f} of it, {off / T:.2f} off centre)"
            continue
        face, how = _face_from_wire(w)
        if face is not None:
            return face, how, f"the part's own loop round the opening ({how})"
        why = "the loop is neither flat nor fillable"
    return None, "", why


def _disc(port: dict):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    T = port_size(port)
    c = np.asarray(port["centroid"], float)
    rim = np.asarray(port.get("rim") or [], float).reshape(-1, 3)
    # inside the WHOLE rim: a mouth that is not flat (a saddle, a chamfer) dips below its centre
    low = min(0.0, float(((rim - c) @ n).min())) if len(rim) else 0.0
    c = c + (low - DISC_INSET * T) * n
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
        rec.update(code=stop.code, words=aside_words(stop.code, **stop.kw), rule_aside=RULE_ASIDE)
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
    caps: list[dict] = []
    if not fluid_domain:
        for p in ports:
            face, how, why = _rim_loop(edges, p)
            if face is None:
                rec["notes"].append(f"{p['name']}: {why} - a disc cap just inside the mouth")
                face, how = _disc(p), "disc"
            caps.append({"name": p["name"], "role": p["role"], "face": face, "how": how, "declared": True,
                         "port": p})
        caps += _seals(shape, faces, ports, diag, rec)
    rec["caps_loop"] = sum(c["how"] == "loop" for c in caps)
    rec["caps_filling"] = sum(c["how"] == "filling" for c in caps)
    rec["caps_disc"] = sum(c["how"] == "disc" for c in caps)
    seeds = [np.asarray(job["interior_point"], float)] if job.get("interior_point") else []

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
    vols: list = []
    images: list = []
    for _round in range(MAX_ROUNDS):
        vols, images = run_maker()
        rec["volumes"] = len(vols)
        chosen = {}
        for name, pts in _seed_points(ports, caps, images, seeds):
            for pt in pts:
                if in_material(pt):
                    continue
                hit = [i for i, s in enumerate(vols) if state(s, pt)]
                if hit:
                    chosen.setdefault(hit[0], []).append(name)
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
        if not bad:
            break
        rec["wrong_seals_dropped"] += len(bad)
        caps = [c for k, c in enumerate(caps) if k not in bad]
    if not chosen:
        raise _Stop("no_fluid")
    # every declared port reaches the fluid: its cap (or, on a fluid domain, its face) is a face of a chosen volume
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
    missing = [n for n, fs in port_faces.items() if not fs]
    if missing:
        raise _Stop("port_off_fluid", names=" and ".join(missing))
    # ONE connected fluid: the chosen volumes touch through a shared face, or they are separate spaces
    idx = sorted(chosen)
    pairs = [(a, b) for ai, a in enumerate(idx) for b in idx[ai + 1:]
             if _share_face(vols[a], vols[b])]
    groups = components(len(idx), [(idx.index(a), idx.index(b)) for a, b in pairs])
    if len(groups) > 1:
        names = []
        for g in groups:
            ns = sorted({n for j in g for n in chosen[idx[j]] if n != "__interior__"})
            names.append(", ".join(ns) if ns else "no opening")
        raise _Stop("two_fluids", n=len(groups), groups="; ".join(names))
    if seeds and not any(state(vols[i], seeds[0]) for i in idx):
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
    if not volume_agrees(vol, want):
        raise _Stop("volume_off", got=vol * 1e6, want=float(want or 0.0) * 1e6)
    out.mkdir(parents=True, exist_ok=True)
    BRepTools.Write_s(comp, str(out / BREP_FILE))
    rec["fluid_volumes"] = len(idx)
    rec["caps"] = [{"name": n, "role": next(p["role"] for p in ports if p["name"] == n),
                    "how": next((c["how"] for c in caps if c.get("declared") and c["name"] == n), "face"),
                    "faces": len(fs), "face_centroids": [_centroid(f) for f in fs],
                    "area_m2": float(sum(_area(f) for f in fs))} for n, fs in port_faces.items()]
    rec["sealed_on_fluid"] = sum(1 for k, c in enumerate(caps) if not c["declared"]
                                 and any(_share_any(vols[i], images[k]) for i in idx))
    rec["fluid_faces"] = sum(len(_explore(vols[i], "face")) for i in idx)
    rec["bbox_m"] = [*lo.tolist(), *hi.tolist()]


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


def _face_on_lid(face, port: dict) -> bool:
    """A fluid domain's port face: its centre within the lid (near the rim's plane and inside its extent)."""
    c = np.asarray(_centroid(face))
    n = np.asarray(port["normal"], float)
    n = n / (np.linalg.norm(n) or 1.0)
    T = port_size(port)
    off = c - np.asarray(port["centroid"], float)
    along = abs(float(off @ n))
    lateral = float(np.linalg.norm(off - (off @ n) * n))
    return along <= 0.02 * T and lateral <= 0.5 * T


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
