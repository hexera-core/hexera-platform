# Responsibility: THE LAYOUT PLAN (SHMESH-181) - what a model may decide about a shell mesh's layout before the first
# mesh (rings round each hole, rows across each strip, node counts per side, size and mapped/free per face), the ids it
# names things by (stable for one midsurface.brep), the draft it edits (describe_layout) and the report of what the mesh
# made of each wish (report).
# Boundaries: reads the mid-surface (OpenCASCADE, gmsh for the draft); meshes nothing; never raises from a hook - a wish
# that cannot be met falls back to the mesher's own choice for that feature, said in the report.
# Collaborates with: engines/gmsh/shell_adapter.py (mesh_shell(plan=...), the hooks), shell_structured.py (washers),
# shell_features.py (strip rows), docs/RULES.md SHMESH-181.
"""THE LAYOUT PLAN CONTRACT (SHMESH-181).

    describe_layout(brep, record, requirements=None, mm_per_unit=1.0) -> {"version": 1, "mm_per_unit", "faces": [..],
        "edges": [..], "holes": [..], "strips": [..]} - everything the model is shown BEFORE meshing, each with the
        mesher's own DEFAULT choice (a draft to edit) and xyz anchors ("at", mm) to label pictures with. Ids are stable
        for one midsurface.brep: F<k> its k-th sewn face (record["surface_faces"] order), E<k> its k-th edge (OpenCASCADE
        MapShapes order), H<k> its k-th hole (an inner loop of one face, bounding that face only), all 1-based.
      faces:  {"id", "mid", "kind" ("plane", "cylinder", ...), "area_mm2", "four_sided", "sides_mm", "edges": [E..],
               "at", "default": {"size_mm", "mapped"}}
      edges:  {"id", "kind" ("line", "circle", ...), "length_mm", "faces": [F..], "free", "at", "default": {"count"}}
      holes:  {"id", "face", "shape" ("round", "slot", "square", "other"), "diameter_mm", "edges": [E..], "to_edge_mm",
               "to_hole_mm", "to_line_mm" (nearest feature line: an edge two faces share), "at",
               "default": {"rings", "ring_mm", "count"} (rings 0: no washer by default, "why" says why)}
      strips: {"id" (its face F..), "long": [E..], "ends": [E..], "width_mm", "length_mm", "turn_deg", "at",
               "default": {"rows"}} - narrow four-sided faces (fillets, bends, groove floors)
    PLAN (every key and field optional): {"holes": {H: {"rings": int, "ring_mm": float (all rings' width, rim to the
        outer ring), "count": int (elements round), "washer_layers": 1 | 2 (SHMESH-191: the first mesh's concentric
        washer in one ring or two even layers; by rule where not said - shell_first_washer.washer_layers)}},
        "strips": {F or E (a long edge of the strip): {"rows": int}}, "sides": {E: int (segments)},
        "faces": {F: {"size_mm": float, "mapped": bool}},
        "counts": {E: int (SHMESH-192, the part-wide count plan - engines/gmsh/shell_count_plan: the segments on that
        edge alone, even; unlike "sides" it is not carried along a run of faces - the plan has matched them already)}}
    mesh_shell(..., plan=None): plan None is today's mesh, unchanged. A plan's entries are WISHES: counts must close
    round a face and match along a run of faces, rings must fit; the mesher resolves, never fails a mesh for a wish, and
    returns applied["layout"] = {"entries": [{"kind", "id", "field", "wanted", "got", "status": "met" | "changed" |
    "not possible" | "unknown id", "why"}], "met", "changed", "not_possible"} - got measured on the delivered mesh.
"""
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: SHMESH-181: the plan's own version (describe_layout's output carries it)
VERSION = 1
#: the strip step's smallest element, as a share of the wished strips' size, where no detail-at-features level is set
FMIN_SHARE = 0.5
#: the plan's kinds and each kind's fields
FIELDS = {"holes": ("rings", "ring_mm", "count", "washer_layers"), "strips": ("rows",), "sides": ("count",),
          "faces": ("size_mm", "mapped"), "counts": ("count",)}
#: samples along each edge (its polyline: how a gmsh curve or a mesh node is found on it)
EDGE_SAMPLES = 200
#: a two-curve turn at or over this is a corner of a face's outline (as shell_features.SMOOTH_DEG)
CORNER_DEG = 30.0
#: a hole's rings are read at most this many rows out
RINGS_MAX = 8
#: wished rings at most (a wish past it is held to it, said)
RINGS_WISH_MAX = 6
#: the most elements round one hole a limit check raises a wished count to
COUNT_MAX = 400
#: a measured size within this share of the wish is met; a ring width within RING_TOL
SIZE_TOL = 0.15
RING_TOL = 0.2
#: a face reads as mapped when all its elements are quads and at least this share of its inner nodes have 4 elements
MAPPED_SHARE = 0.9

#: the plan in force for one mesh_shell call (a plain dict: forked and spawned children take it with the module state)
_NOW: dict[str, Any] = {"plan": None, "index": None, "notes": [], "kf": {}, "tag_of": None, "mm": 1.0}


class _Shapes:
    """The mid-surface's OpenCASCADE faces, read once per process (never module state: they do not travel)."""
    path: str | None = None
    faces: list = []


# ------------------------------------------------------------------------------------------------ plan in force

def active() -> bool:
    """Is a layout plan in force (a hook does nothing when not)?"""
    return bool(_NOW["plan"])


#: a ring row wished is held inside this share of the user's outer aspect limit (smoothing still moves its nodes)
ASPECT_MARGIN = 0.85


def limits_of(requirements: dict | None) -> dict:
    """The user's limits a wish is checked against: the outer aspect ratio and the shortest edge (None: not given)."""
    r = requirements or {}
    asp = None
    for x in r.get("limits") or []:
        if isinstance(x, dict) and str(x.get("measure", "")).startswith("aspect") and str(x.get("op")) in ("<=", "<"):
            v = x.get("outer") if isinstance(x.get("outer"), (int, float)) else x.get("target")
            if isinstance(v, (int, float)) and v > 1:
                asp = float(v) if asp is None else min(asp, float(v))
    low = (r.get("sizes") or {}).get("min_edge_mm")
    return {"aspect": asp, "min_edge_mm": float(low) if isinstance(low, (int, float)) and low > 0 else None}


def begin(plan: dict | None, brep: Path | str, mm: float, limits: dict | None = None) -> None:
    """mesh_shell's start: `plan` in force for its run (None: nothing changes). Never raises: a plan that cannot be read
    is no plan (said in the report). `limits` (limits_of): the user's limits each ring wish is held inside."""
    _NOW.update(plan=None, index=None, notes=[], kf={}, tag_of=None, mm=float(mm), bad=None, held={},
                limits=dict(limits or {}))
    if not plan:
        return
    try:
        _NOW["index"] = build_index(brep)
        _NOW["plan"] = normalise(plan)
    except Exception as exc:  # noqa: BLE001 - no plan: the mesh as today, said
        logger.warning("layout plan not taken: %s", exc)
        _NOW.update(plan=None, index=None, bad=f"the plan could not be read ({type(exc).__name__}: {exc})"[:200])


def hole_wishes(field: str) -> list[tuple[str, np.ndarray, Any]]:
    """SHMESH-191: the plan's wishes for one hole field, each as (hole id, its centre in mm, the wish); [] with no
    plan or no such wish."""
    if not active() or not _NOW["plan"]["holes"] or not _NOW.get("index"):
        return []
    at = {h["id"]: np.asarray(h["centre"], dtype=float) * float(_NOW.get("mm") or 1.0) for h in _NOW["index"]["holes"]}
    return [(k, at[k], w[field]) for k, w in _NOW["plan"]["holes"].items()
            if k in at and isinstance(w, dict) and w.get(field) is not None]


def plan_now() -> dict | None:
    """The plan in force (normalised), or None."""
    return _NOW["plan"]


def end() -> None:
    _NOW.update(plan=None, index=None, notes=[], kf={}, tag_of=None, held={})


def normalise(plan: dict) -> dict:
    """The plan with its ids upper-cased and its values made numbers; entries of no known kind dropped."""
    out: dict[str, dict] = {k: {} for k in FIELDS}
    for kind in FIELDS:
        for key, val in dict(plan.get(kind) or {}).items():
            out[kind][str(key).strip().upper()] = val
    return out


def note(kind: str, id_: str, field: str | None, status: str, why: str, value: Any = None) -> None:
    """A hook's word on one wish (kept with the mesh it was made for: take_notes)."""
    _NOW["notes"].append({"kind": kind, "id": id_, "field": field, "status": status, "why": why,
                          **({"value": value} if value is not None else {})})


def reset_notes() -> None:
    _NOW["notes"] = []


def take_notes() -> list[dict]:
    got = list(_NOW["notes"])
    _NOW["notes"] = []
    return got


# ------------------------------------------------------------------------------------------------ OpenCASCADE

def _read(brep: Path | str):
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(brep), BRep_Builder()):
        raise ValueError("the mid-surface could not be read")
    return shape


def _kind_name(t) -> str:
    """An OpenCASCADE GeomAbs type's plain name ("line", "circle", "plane", "bspline", ...)."""
    name = str(getattr(t, "name", None) or t).split(".")[-1]
    name = name.replace("GeomAbs_", "").lower()
    return {"bsplinecurve": "bspline", "bsplinesurface": "bspline", "beziercurve": "bezier",
            "beziersurface": "bezier", "othercurve": "other", "othersurface": "other",
            "offsetcurve": "offset", "offsetsurface": "offset", "surfaceofrevolution": "revolution",
            "surfaceofextrusion": "extrusion"}.get(name, name)


def _poly(edge, n: int = EDGE_SAMPLES) -> np.ndarray:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    a = BRepAdaptor_Curve(edge)
    u0, u1 = a.FirstParameter(), a.LastParameter()
    out = []
    for u in np.linspace(u0, u1, n):
        p = a.Value(float(u))
        out.append((p.X(), p.Y(), p.Z()))
    return np.asarray(out, dtype=float)


def _edge_kind(edge) -> str:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    try:
        return _kind_name(BRepAdaptor_Curve(edge).GetType())
    except Exception:  # noqa: BLE001
        return "other"


def _face_kind(face) -> str:
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    try:
        return _kind_name(BRepAdaptor_Surface(face).GetType())
    except Exception:  # noqa: BLE001
        return "other"


def _face_points(face, n: int = 24) -> np.ndarray:
    """Points inside the face: a UV grid kept where the face's own classifier says IN (at least its centre of mass
    when none is)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN

    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    out = []
    if all(math.isfinite(x) for x in (u0, u1, v0, v1)) and u1 > u0 and v1 > v0:
        surf = BRep_Tool.Surface_s(face)
        cls = BRepTopAdaptor_FClass2d(face, 1e-9)
        for i in range(n):
            for j in range(n):
                u = u0 + (u1 - u0) * (i + 0.5) / n
                v = v0 + (v1 - v0) * (j + 0.5) / n
                if cls.Perform(gp_Pnt2d(u, v)) == TopAbs_IN:
                    p = surf.Value(u, v)
                    out.append((p.X(), p.Y(), p.Z()))
    if not out:
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps

        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, g)
        c = g.CentreOfMass()
        out.append((c.X(), c.Y(), c.Z()))
    return np.asarray(out, dtype=float)


def _wires(face) -> tuple[Any, list]:
    """(the face's outer wire, its other wires)."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad import midsurface as ms

    outer = BRepTools.OuterWire_s(face)
    m = ms._map(face, TopAbs_WIRE)
    inner = [TopoDS.Wire_s(m.FindKey(i)) for i in range(1, m.Extent() + 1) if not m.FindKey(i).IsSame(outer)]
    return outer, inner


def _ordered(wire, face) -> list:
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools_WireExplorer

    out = []
    ex = BRepTools_WireExplorer(wire, face)
    while ex.More():
        e = ex.Current()
        if not BRep_Tool.Degenerated_s(e):
            out.append(e)
        ex.Next()
    return out


def _tangents(edge) -> tuple[np.ndarray, np.ndarray]:
    """The edge's unit tangents at its start and end, along the edge as it runs in its wire."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_REVERSED

    a = BRepAdaptor_Curve(edge)
    out = []
    for u in (a.FirstParameter(), a.LastParameter()):
        p, d = gp_Pnt(), gp_Vec()
        a.D1(u, p, d)
        v = np.array([d.X(), d.Y(), d.Z()])
        out.append(v / max(float(np.linalg.norm(v)), 1e-300))
    if edge.Orientation() == TopAbs_REVERSED:
        return -out[1], -out[0]
    return out[0], out[1]


def _sides(face, edge_index) -> list[list[int]] | None:
    """The face's outline as four sides of edge indices (runs joined at under CORNER_DEG), or None (holes, or not four
    corners)."""
    outer, inner = _wires(face)
    if inner:
        return None
    es = _ordered(outer, face)
    if len(es) < 2:
        return None
    tans = [_tangents(e) for e in es]
    cut = []
    for i in range(len(es)):
        a = tans[i][1]
        b = tans[(i + 1) % len(es)][0]
        turn = math.degrees(math.acos(max(-1.0, min(1.0, float(a @ b)))))
        if turn >= CORNER_DEG:
            cut.append(i)
    if len(cut) != 4:
        return None
    out = []
    for k in range(4):
        a, b = cut[k], cut[(k + 1) % 4]
        run, i = [], (a + 1) % len(es)
        while True:
            run.append(edge_index(es[i]))
            if i == b:
                break
            i = (i + 1) % len(es)
        out.append(run)
    return out


def build_index(brep: Path | str) -> dict:
    """The mid-surface's ids and the geometry each is found by again (model units): faces (bbox, centroid, area,
    inner points, kind, sides), edges (polyline, length, faces, free, closed), holes (face, edges, centre, radius, rim
    points). Plain numbers and arrays only (it travels to forked and spawned children)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    from meshpipeline.cad import midsurface as ms

    shape = _read(brep)
    fmap = ms._map(shape, TopAbs_FACE)
    emap = ms._map(shape, TopAbs_EDGE)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    faces = ms._faces(shape)

    def eid(e) -> int:
        return int(emap.FindIndex(e))

    edges = []
    for i in range(1, emap.Extent() + 1):
        e = emap.FindKey(i)
        e_ = TopoDS.Edge_s(e)
        if BRep_Tool.Degenerated_s(e_):
            P = np.zeros((0, 3))
        else:
            P = _poly(e_)
        fs: set[int] = set()
        j = e2f.FindIndex(e)
        if j:
            for f in e2f.FindFromIndex(j):
                fs.add(int(fmap.FindIndex(f)))
        L = float(np.linalg.norm(np.diff(P, axis=0), axis=1).sum()) if len(P) > 1 else 0.0
        edges.append({"id": f"E{i}", "poly": P, "length": L, "faces": sorted(fs), "free": len(fs) == 1,
                      "closed": bool(len(P) > 1 and float(np.linalg.norm(P[0] - P[-1])) <= 1e-9 * max(L, 1e-300) + 1e-12),
                      "kind": _edge_kind(e_), "degenerate": len(P) == 0})
    face_rows = []
    holes = []
    for k, f in enumerate(faces):
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        c = g.CentreOfMass()
        pts = _face_points(f)
        try:
            sides = _sides(f, eid)
        except Exception:  # noqa: BLE001
            sides = None
        es = sorted({eid(x) for x in _ordered(_wires(f)[0], f)})
        _outer, inner = _wires(f)
        for w in inner:
            ids = [eid(x) for x in _ordered(w, f)]
            if not ids or any(not edges[i - 1]["free"] for i in ids):
                continue                 # (a loop another face shares is no hole: a joint)
            R = np.vstack([edges[i - 1]["poly"] for i in ids if len(edges[i - 1]["poly"])])
            ctr = R.mean(axis=0)
            rad = float(np.linalg.norm(R - ctr, axis=1).mean())
            holes.append({"id": f"H{len(holes) + 1}", "face": k + 1, "edges": ids, "centre": ctr, "r": rad,
                          "rim": R, "shape": _hole_shape(R, ctr, rad, [edges[i - 1]["kind"] for i in ids])})
            es += ids
        allp = np.vstack([pts] + [edges[i - 1]["poly"] for i in es if len(edges[i - 1]["poly"])])
        face_rows.append({"id": f"F{k + 1}", "centroid": np.array([c.X(), c.Y(), c.Z()]), "area": float(g.Mass()),
                          "pts": pts, "lo": allp.min(axis=0), "hi": allp.max(axis=0), "kind": _face_kind(f),
                          "sides": sides, "edges": sorted(set(es))})
    return {"brep": str(brep), "faces": face_rows, "edges": edges, "holes": holes}


def _hole_shape(R: np.ndarray, c: np.ndarray, r: float, kinds: list[str]) -> str:
    d = np.linalg.norm(R - c, axis=1)
    if r > 0 and float(np.abs(d - r).max()) <= 0.03 * r:
        return "round"
    if kinds.count("line") == 4 and len(kinds) == 4:
        return "square"
    if "circle" in kinds and "line" in kinds:
        return "slot"
    return "other"


def _faces_occ(path: str) -> list:
    if _Shapes.path != path:
        from meshpipeline.cad import midsurface as ms

        _Shapes.faces = ms._faces(_read(path))
        _Shapes.path = path
    return _Shapes.faces


def _dist_to_face(face, p: np.ndarray) -> float:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(x) for x in p])).Vertex()
    d = BRepExtrema_DistShapeShape(v, face)
    return float(d.Value()) if d.IsDone() else math.inf


def _seg_dist(X: np.ndarray, P: np.ndarray) -> np.ndarray:
    """Each point of X (m, 3) to the polyline P (n, 3): the distance to its nearest segment."""
    if len(P) == 0:
        return np.full(len(X), np.inf)
    if len(P) == 1:
        return np.linalg.norm(X - P[0], axis=1)
    A, B = P[:-1], P[1:]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(axis=1), 1e-300)
    out = np.full(len(X), np.inf)
    for s in range(0, len(X), 512):
        x = X[s:s + 512]
        t = np.clip(((x[:, None, :] - A[None]) * AB[None]).sum(axis=2) / L2[None], 0.0, 1.0)
        q = A[None] + t[..., None] * AB[None]
        out[s:s + 512] = np.linalg.norm(x[:, None, :] - q, axis=2).min(axis=1)
    return out


def _seg_param(X: np.ndarray, P: np.ndarray) -> np.ndarray:
    """Each point's place along the polyline (arc length of its nearest point)."""
    A, B = P[:-1], P[1:]
    AB = B - A
    L2 = np.maximum((AB * AB).sum(axis=1), 1e-300)
    cum = np.concatenate([[0.0], np.cumsum(np.sqrt(L2))])
    t = np.clip(((X[:, None, :] - A[None]) * AB[None]).sum(axis=2) / L2[None], 0.0, 1.0)
    q = A[None] + t[..., None] * AB[None]
    d = np.linalg.norm(X[:, None, :] - q, axis=2)
    j = d.argmin(axis=1)
    return cum[j] + t[np.arange(len(X)), j] * np.sqrt(L2[j])


def _tol(e: dict) -> float:
    return 1e-3 * max(e["length"], 1e-9) + 1e-9


# ------------------------------------------------------------------------------------------------ gmsh side

def bind(gmsh, tag_of: dict[int, int], facts: list[dict]) -> None:
    """The mesher's sewn faces (facts: _faces_and_facts of the brep gmsh read - it may be cut at seams) to the plan's
    F ids, by place; and the live tag map (gmsh surface -> sewn face), kept by reference (imprints update it)."""
    _NOW["tag_of"] = tag_of
    idx = _NOW["index"]
    if idx is None:
        return
    kf: dict[int, str] = {}
    F = idx["faces"]
    for k, fact in enumerate(facts):
        c = np.asarray(fact["centroid"], dtype=float)
        a = float(fact["area"])
        same = [f for f in F if float(np.linalg.norm(f["centroid"] - c)) <= 1e-6 * max(1.0, float(np.abs(c).max()))
                and abs(f["area"] - a) <= 1e-6 * max(a, 1e-12)]
        if len(same) == 1:
            kf[k] = same[0]["id"]
            continue
        try:
            p = _face_points(fact["normal_face"], 6)[0]
            near = [f for f in F if np.all(p >= f["lo"] - 1e-6 * (1 + np.abs(p))) and
                    np.all(p <= f["hi"] + 1e-6 * (1 + np.abs(p)))]
            occ = _faces_occ(idx["brep"])
            best = min(near, key=lambda f: _dist_to_face(occ[int(f["id"][1:]) - 1], p)) if near else None
            if best is not None:
                kf[k] = best["id"]
        except Exception as exc:  # noqa: BLE001 - that face's wishes are not found (said)
            logger.debug("layout: face %d not bound: %s", k, exc)
    _NOW["kf"] = kf


def face_id(t: int) -> str | None:
    """The plan's F id of gmsh surface t (after bind)."""
    tag_of = _NOW.get("tag_of") or {}
    k = tag_of.get(int(t))
    return None if k is None else (_NOW.get("kf") or {}).get(int(k))


def _edge(eid: str) -> dict | None:
    idx = _NOW["index"]
    try:
        return idx["edges"][int(eid[1:]) - 1] if idx and eid.startswith("E") else None
    except (ValueError, IndexError):
        return None


def curves_on(gmsh, eid: str) -> list[int]:
    """The gmsh curves lying on edge `eid` (its pieces after any cut), in no order."""
    e = _edge(eid)
    if e is None or e["degenerate"]:
        return []
    lo, hi = e["poly"].min(axis=0), e["poly"].max(axis=0)
    tol = _tol(e)
    out = []
    for _d, c in gmsh.model.getEntities(1):
        try:
            b0, b1 = gmsh.model.getParametrizationBounds(1, int(c))
            X = np.asarray(gmsh.model.getValue(1, int(c), list(np.linspace(b0[0], b1[0], 5)[1:4])),
                           dtype=float).reshape(-1, 3)
        except Exception:  # noqa: BLE001, S112 - a curve gmsh cannot evaluate lies on no edge of the plan
            continue
        if np.any(X < lo - tol) or np.any(X > hi + tol):
            continue
        if float(_seg_dist(X, e["poly"]).max()) <= tol:
            out.append(int(c))
    return out


def edge_of_curve(gmsh, c: int, among: list[str]) -> str | None:
    """Which of the edges `among` gmsh curve c lies on, or None."""
    for eid in among:
        if int(c) in curves_on(gmsh, eid):
            return eid
    return None


# ------------------------------------------------------------------------------------------------ hooks

def face_size(fid: str | None) -> float | None:
    """The wished size (mm) on face fid, or None."""
    if not active() or fid is None:
        return None
    w = _NOW["plan"]["faces"].get(fid)
    try:
        s = float(w.get("size_mm")) if isinstance(w, dict) and w.get("size_mm") is not None else None
    except (TypeError, ValueError):
        note("faces", fid, "size_mm", "not possible", "the size is not a number")
        return None
    if s is not None and not (s > 0 and math.isfinite(s)):
        note("faces", fid, "size_mm", "not possible", "the size must be above 0")
        return None
    return s


def apply_face_sizes(rows: list[dict]) -> float | None:
    """The wished sizes into the plan's rows (in place, by bound face); the smallest wished (mm) or None."""
    if not active():
        return None
    least = None
    for k, fid in sorted((_NOW.get("kf") or {}).items()):
        s = face_size(fid)
        if s is None or not 0 <= k < len(rows):
            continue
        rows[k]["size_mm"] = s
        if "curve_mm" in rows[k]:
            rows[k]["curve_mm"] = min(float(rows[k]["curve_mm"]), s)
        least = s if least is None else min(least, s)
    for fid in _NOW["plan"]["faces"]:
        if fid not in set((_NOW.get("kf") or {}).values()):
            note("faces", fid, None, "not possible", "no face of this mesh lies on it (left out, or no such face)")
    return least


def face_mapped(t: int) -> bool | None:
    """The wish for surface t: True mapped, False free, None no wish."""
    if not active():
        return None
    w = _NOW["plan"]["faces"].get(face_id(t) or "")
    if isinstance(w, dict) and w.get("mapped") is not None:
        return bool(w["mapped"])
    return None


def free_faces(tag_of: dict[int, int]) -> set[int]:
    """The surfaces wished free (kept out of every mapped step)."""
    return {t for t in tag_of if face_mapped(t) is False} if active() else set()


def _rows_val(w) -> int | None:
    try:
        r = int(w.get("rows")) if isinstance(w, dict) and w.get("rows") is not None else None
    except (TypeError, ValueError):
        return None
    return r if r is not None and r >= 1 else None


def strip_rows(gmsh, t: int, long_curves: list[int] | None = None) -> tuple[str, int] | None:
    """The wished rows across strip t: (the plan's key, rows), by its face id or an edge id among its long sides."""
    if not active():
        return None
    S = _NOW["plan"]["strips"]
    if not S:
        return None
    fid = face_id(t)
    if fid and fid in S and _rows_val(S[fid]):
        return fid, int(_rows_val(S[fid]))
    for key, w in S.items():
        if not key.startswith("E") or not _rows_val(w):
            continue
        on = set(curves_on(gmsh, key))
        if long_curves is not None and on & {abs(int(c)) for c in long_curves}:
            return key, int(_rows_val(w))
        if long_curves is None and fid is not None:
            e = _edge(key)
            if e is not None and int(fid[1:]) in e["faces"]:
                return key, int(_rows_val(w))
    return None


def wished_strips(gmsh, faces: list[int]) -> set[int]:
    """The surfaces among `faces` the plan wants laid as rows (rows wished across them, or mapped wished)."""
    if not active() or not (_NOW["plan"]["strips"] or _NOW["plan"]["faces"]):
        return set()
    return {int(t) for t in faces if face_mapped(t) is True or strip_rows(gmsh, t) is not None}


def counted() -> bool:
    """SHMESH-192: the plan in force carries the part-wide count plan."""
    return bool(active() and _NOW["plan"].get("counts"))


def hole_of(centre: np.ndarray, r: float) -> str | None:
    """The plan's H id of the hole round `centre` (model units, radius r), or None."""
    idx = _NOW["index"]
    return None if idx is None else _hole_in(idx, centre, r)


def hole_wish(centre: np.ndarray, r: float) -> tuple[str, dict] | None:
    if not active() or not _NOW["plan"]["holes"]:
        return None
    hid = hole_of(centre, r)
    w = _NOW["plan"]["holes"].get(hid or "")
    return (hid, w) if hid and isinstance(w, dict) and w else None


def washer_wish(hid: str, w: dict, r_mm: float, cnt: int, rows: int, ratio: float) -> tuple[int, int, float]:
    """A round hole's washer (elements round, rows, outer radius over the hole's) with the wish in: count made even
    (the quad mesher halves it), rings held to 1..RINGS_WISH_MAX, the width wished, else each row as wide as the
    mesher's own rows. Every change from the wish said."""
    n, rws, rat = int(cnt), int(rows), float(ratio)
    if w.get("count") is not None:
        try:
            want = int(w["count"])
        except (TypeError, ValueError):
            want = 0
        if want < 4:
            note("holes", hid, "count", "not possible", "a ring needs at least 4 elements round")
        else:
            n = want + want % 2
            if n != want:
                note("holes", hid, "count", "changed", "made even: the quad mesher needs an even count round a ring",
                     value=n)
    row_w = (rat - 1.0) * r_mm / max(rws, 1)
    if w.get("rings") is not None:
        try:
            want_r = int(w["rings"])
        except (TypeError, ValueError):
            want_r = 0
        if want_r < 1:
            note("holes", hid, "rings", "not possible", "rings must be 1 or more (a free mesh round a hole: no wish)")
        else:
            rws = min(want_r, RINGS_WISH_MAX)
            if rws != want_r:
                note("holes", hid, "rings", "changed", f"at most {RINGS_WISH_MAX} rings round a hole", value=rws)
    if w.get("ring_mm") is not None:
        try:
            rat = 1.0 + max(float(w["ring_mm"]), 1e-9) / max(r_mm, 1e-12)
        except (TypeError, ValueError):
            note("holes", hid, "ring_mm", "not possible", "the width is not a number")
    elif rws != rows:
        rat = 1.0 + rws * row_w / max(r_mm, 1e-12)
    return _held_in_limits(hid, n, rws, rat, r_mm, w)


def _held_in_limits(hid: str, n: int, rws: int, rat: float, r_mm: float, w: dict) -> tuple[int, int, float]:
    """SHMESH-181: a wished washer held inside the user's limits before it is meshed (a plan mesh with one element past
    an outer limit is set aside whole by the judge): each row at least the shortest edge wide, and each row's
    length round the hole over its width (inner and outer rim) inside ASPECT_MARGIN of the aspect limit - more
    elements round for rows too narrow, fewer for rows too wide, widened when the count alone cannot. Said."""
    lim = _NOW.get("limits") or {}
    asp, low = lim.get("aspect"), lim.get("min_edge_mm")
    if r_mm <= 0 or rws < 1:
        return n, rws, rat
    n0, rat0 = n, rat
    if low and (rat - 1.0) * r_mm / rws < low:
        rat = 1.0 + rws * low / r_mm
    if asp:
        a = ASPECT_MARGIN * float(asp)
        two_pi = 2.0 * math.pi
        width = (rat - 1.0) * r_mm / rws
        if two_pi * rat * r_mm / n > a * width:            # rows too narrow for their length: more round
            n = int(math.ceil(two_pi * rat * r_mm / (a * width)))
            n += n % 2
            if n > COUNT_MAX:
                n = COUNT_MAX
                width = two_pi * rat * r_mm / (a * n)
                rat = 1.0 + rws * width / r_mm
        elif width > a * two_pi * r_mm / n:                # rows too wide for the inner rim's length: fewer round
            n = max(4, int(math.floor(a * two_pi * r_mm / width)))
            n -= n % 2
    if n != n0:
        note("holes", hid, "count", "changed", f"changed to {n}: aspect limit (each ring row's length round the hole "
             f"over its width inside {ASPECT_MARGIN:g} x {float(asp):g})", value=n)
    if abs(rat - rat0) > 1e-9:
        note("holes", hid, "ring_mm", "changed", f"changed to {(rat - 1.0) * r_mm:.3g} mm: "
             + ("shortest edge (each row at least that wide)" if low and (rat0 - 1.0) * r_mm / rws < low
                else "aspect limit"), value=round((rat - 1.0) * r_mm, 3))
    return n, rws, rat


def washer_after(hid: str, info: dict, w_obj) -> None:
    """What the room checks did to a wished washer (said when they narrowed it)."""
    if w_obj is None and info.get("washer"):
        note("holes", hid, None, "changed", "not a round hole: its ring follows its rim at the mesher's own rows and "
             "count")
        return
    if w_obj is None:
        why = str(info.get("why") or "no ring could be made round it")
        note("holes", hid, None, "not possible", f"no washer: {why}")
        return
    if info.get("layout_back"):
        note("holes", hid, None, "not possible", str(info["layout_back"]))
        return
    if info.get("layout_rows"):
        note("holes", hid, "rings", "changed", str(info["layout_rows"]), value=int(info.get("planned_rows") or 1))
    if info.get("shrunk_width_mm") is not None:
        note("holes", hid, "ring_mm", "changed", "narrowed: too close to an edge or another hole",
             value=float(info["shrunk_width_mm"]))
    if info.get("one_ring"):
        note("holes", hid, "rings", "changed", str(info["one_ring"]))


def hold_sides(gmsh, hold: dict[int, int], pinned: set[int] | frozenset = frozenset()) -> None:
    """The wished side counts into the quad mesher's held counts (in place): each edge's curves take the count spread
    by length, every piece even (the quad mesher halves a held count). Said where it cannot."""
    if not active():
        return
    for eid, k in sorted(_NOW["plan"]["sides"].items()):
        try:
            want = int(k if not isinstance(k, dict) else k.get("count"))
        except (TypeError, ValueError):
            note("sides", eid, "count", "not possible", "the count is not a whole number")
            continue
        cs = sorted(curves_on(gmsh, eid))
        if not cs:
            note("sides", eid, "count", "not possible", "this edge is not in the mesh (no such edge, or left out)")
            continue
        # (rows across four-sided faces need one count on opposite sides: the count goes to every side of the run)
        run = _run_of(_NOW["index"], int(eid[1:]))
        sides_c = [sorted({c for i in s for c in curves_on(gmsh, f"E{i}")}) for s in run]
        sides_c = [s for s in sides_c if s] or [cs]
        if any(set(s) & set(pinned) for s in sides_c):
            note("sides", eid, "count", "not possible", "a hole's ring or box on its run of rows holds its count")
            continue
        n = max(want, 2 * max(len(s) for s in sides_c))
        n += n % 2
        why = "made even on each piece: the quad mesher needs an even count on every curve it shares"
        four = _run_faces(_NOW["index"], run)
        if four and not all(face_mapped_id(f"F{k}") is True for k in four) and n % 4 == 0 and len(sides_c[0]) == 1:
            # (SHMESH-180: along a four-sided face the quad mesher halves a count and rounds the half up to odd - a
            # held 16 came out 18 after the strips beside it were laid at 16 and the rows bent; the count is set to
            # what it will keep, here, for the whole run, unless every four-sided face on the run is wished mapped)
            n += 2
            why = ("set to 2 more than a multiple of 4: along a four-sided face the quad mesher keeps only such "
                   "counts (wish the run's faces mapped to keep another even count)")
        for s in sides_c:
            L = [float(gmsh.model.occ.getMass(1, c)) for c in s]
            for c, m in zip(s, _spread(n, L, even=True), strict=True):
                hold[int(c)] = int(m)
                _NOW.setdefault("held", {})[int(c)] = int(m)
        if n != want:
            note("sides", eid, "count", "changed", why, value=n)


def _curves_on_run(gmsh, run: list[str]) -> list[int]:
    """SHMESH-192c: the gmsh curves lying on a run of edges the mesher joined into one (SHMESH-144): every sampled
    point of the curve on one of the run's edges."""
    es = [e for e in (_edge(i) for i in run) if e is not None and not e["degenerate"]]
    if len(es) < 2:
        return []
    lo = np.min([e["poly"].min(axis=0) for e in es], axis=0)
    hi = np.max([e["poly"].max(axis=0) for e in es], axis=0)
    tol = max(_tol(e) for e in es)
    out = []
    for _d, c in gmsh.model.getEntities(1):
        try:
            b0, b1 = gmsh.model.getParametrizationBounds(1, int(c))
            X = np.asarray(gmsh.model.getValue(1, int(c), list(np.linspace(b0[0], b1[0], 9)[1:8])),
                           dtype=float).reshape(-1, 3)
        except Exception:  # noqa: BLE001, S112 - a curve gmsh cannot evaluate lies on no run
            continue
        if np.any(X < lo - tol) or np.any(X > hi + tol):
            continue
        d = np.min([_seg_dist(X, e["poly"]) for e in es], axis=0)
        if float(d.max()) <= tol:
            out.append(int(c))
    return out


def hold_counts(gmsh, hold: dict[int, int], pinned: set[int] | frozenset = frozenset()) -> None:
    """SHMESH-192: the part-wide count plan's count on every edge (the plan's "counts") into the quad mesher's held
    counts (in place): each edge's curves take its count, spread by length where the edge is cut in pieces, every
    piece even (an odd count stands on an edge in one piece). An edge another step holds already (a ring, a box, a grid of the first mesh) keeps that count (said)."""
    if not active():
        return
    for eid, k in sorted((_NOW["plan"].get("counts") or {}).items()):
        try:
            want = int(k if not isinstance(k, dict) else k.get("count"))
        except (TypeError, ValueError):
            note("counts", eid, "count", "not possible", "the count is not a whole number")
            continue
        run = [str(x).strip().upper() for x in (k.get("run") or [])] if isinstance(k, dict) else []
        cs = sorted({c for i in (run or [eid]) for c in curves_on(gmsh, i)} | set(_curves_on_run(gmsh, run)))
        if not cs:
            note("counts", eid, "count", "not possible", "this edge is not in the mesh (no such edge, or left out)")
            continue
        if any(c in hold or c in pinned for c in cs):
            note("counts", eid, "count", "not possible", "another step holds this edge's count (a ring, a box, a grid)")
            continue
        # (an odd count is the plan's word that every face of the edge is laid as rows: kept on an edge in one piece)
        odd = bool(want % 2) and len(cs) == 1
        n = max(want, (1 if odd else 2) * len(cs))
        n += 0 if odd else n % 2
        lens = [float(gmsh.model.occ.getMass(1, c)) for c in cs]
        for c, m in zip(cs, _spread(n, lens, even=not odd), strict=True):
            hold[int(c)] = int(m)
            _NOW.setdefault("held", {})[int(c)] = int(m)
        if n != want:
            note("counts", eid, "count", "changed", "made even on each piece of the edge", value=n)


def held_curves() -> dict[int, int]:
    """The curves the plan's side counts were put on (gmsh curve -> its held count), for the strip step: a strip whose
    side the plan holds takes that count instead of falling back."""
    return dict(_NOW.get("held") or {}) if active() else {}


def face_mapped_id(fid: str) -> bool | None:
    """The plan's mapped wish on face fid (True / False), or None."""
    if not active():
        return None
    w = _NOW["plan"]["faces"].get(fid)
    return bool(w["mapped"]) if isinstance(w, dict) and w.get("mapped") is not None else None


def _run_faces(idx: dict | None, run: list[list[int]]) -> set[int]:
    """The four-sided faces a run of sides crosses (face numbers)."""
    if idx is None:
        return set()
    out: set[int] = set()
    on = {i for s in run for i in s}
    for i in on:
        for fk in idx["edges"][i - 1]["faces"]:
            sides = idx["faces"][fk - 1]["sides"] or []
            if len(sides) == 4 and any(i in s for s in sides):
                out.add(int(fk))
    return out


def _run_of(idx: dict | None, e: int) -> list[list[int]]:
    """The sides (edge numbers) one count runs along from edge e: across each four-sided face to its opposite side,
    and on (the run of rows a count on e sets)."""
    if idx is None:
        return [[e]]
    out: list[list[int]] = []
    seen: set[int] = set()
    todo = [[e]]
    while todo:
        s = todo.pop()
        if set(s) & seen:
            continue
        seen |= set(s)
        out.append(list(s))
        for i in s:
            for fk in idx["edges"][i - 1]["faces"]:
                sides = idx["faces"][fk - 1]["sides"] or []
                if len(sides) != 4:
                    continue
                for j, side in enumerate(sides):
                    if i in side:
                        todo.append(list(sides[(j + 2) % 4]))
    return out


def _spread(total: int, lengths: list[float], even: bool) -> list[int]:
    unit = 2 if even else 1
    k = max(total // unit, len(lengths))
    raw = [k * x / max(sum(lengths), 1e-300) for x in lengths]
    out = [max(1, int(math.floor(v))) for v in raw]
    while sum(out) < k:
        i = max(range(len(out)), key=lambda j: raw[j] - out[j])
        out[i] += 1
    while sum(out) > k:
        i = max(range(len(out)), key=lambda j: out[j] - raw[j] if out[j] > 1 else -1e9)
        out[i] -= 1
    return [unit * v for v in out]


def feature_notes(P, faces: list[int]) -> None:
    """The feature plan's word on each wished strip and mapped face (it was made in a forked process)."""
    if not active():
        return
    if P is None:
        why = "the strip step did not run on this mesh (its route has none here, or it failed)"
        for key in _NOW["plan"]["strips"]:
            note("strips", key, "rows", "not possible", why)
        for key, w in _NOW["plan"]["faces"].items():
            if isinstance(w, dict) and w.get("mapped") is True:
                note("faces", key, "mapped", "not possible", why)
        return
    for t in sorted(faces):
        fid = face_id(t)
        if fid is None:
            continue
        step = str((getattr(P, "steps", None) or {}).get(t, ""))
        lay = (getattr(P, "layout", None) or {}).get(t)
        if lay:
            key, want = lay
            if t in P.mapped and int(P.mapped[t][1]) != int(want):
                note("strips", key, "rows", "changed", step or "the counts round it set another", value=int(P.mapped[t][1]))
            elif t not in P.mapped:
                note("strips", key, "rows", "not possible", step or "its rows could not be laid")
        m = face_mapped(t)
        if m is True and t not in P.mapped:
            note("faces", fid, "mapped", "not possible", step or "it could not be laid as rows")


# ------------------------------------------------------------------------------------------------ the report

def _edges_of_mesh(Q: np.ndarray, T: np.ndarray) -> np.ndarray:
    E = [np.column_stack([Q[:, i], Q[:, (i + 1) % 4]]) for i in range(4)] if len(Q) else []
    E += [np.column_stack([T[:, i], T[:, (i + 1) % 3]]) for i in range(3)] if len(T) else []
    if not E:
        return np.zeros((0, 2), dtype=np.int64)
    E = np.sort(np.vstack(E), axis=1)
    return np.unique(E, axis=0)


def _on_edge(xyz: np.ndarray, e: dict, mm: float, tol: float) -> np.ndarray:
    P = e["poly"] * mm
    lo, hi = P.min(axis=0) - tol, P.max(axis=0) + tol
    cand = np.flatnonzero(np.all((xyz >= lo) & (xyz <= hi), axis=1))
    if not len(cand):
        return cand
    d = _seg_dist(xyz[cand], P)
    return cand[d <= tol]


def _segments(xyz: np.ndarray, e: dict, mm: float, tol: float) -> int:
    nodes = _on_edge(xyz, e, mm, tol)
    if e["closed"]:
        return int(len(nodes))
    return max(int(len(nodes)) - 1, 0)


def _rings(xyz: np.ndarray, Q: np.ndarray, adj: list[set[int]], rim: np.ndarray, centre: np.ndarray
           ) -> tuple[int, float | None]:
    """Rows of quads round a hole: layers of nodes out from its rim, each as many as the rim's and joined by that many
    quads (a ring); and how far out the last such layer stands (mm, from the rim's mean radius)."""
    n0 = len(rim)
    if n0 < 3:
        return 0, None
    r0 = float(np.linalg.norm(xyz[rim] - centre, axis=1).mean())
    seen = {int(x) for x in rim}
    layer = {int(x) for x in rim}
    qs = [{int(x) for x in q} for q in Q]
    by_node: dict[int, list[int]] = {}
    for i, q in enumerate(Q):
        for x in q:
            by_node.setdefault(int(x), []).append(i)
    rings, width = 0, None
    for _ in range(RINGS_MAX):
        nxt = {y for x in layer for y in adj[x]} - seen
        if len(nxt) != n0:
            break
        both = layer | nxt
        quads = {i for x in layer for i in by_node.get(x, []) if qs[i] <= both}
        if len(quads) != n0:
            break
        rings += 1
        width = float(np.linalg.norm(xyz[list(nxt)] - centre, axis=1).mean()) - r0
        seen |= nxt
        layer = nxt
    return rings, width


def report(mesh, plan: dict | None, notes: list | None = None) -> dict | None:
    """The plan report on the delivered mesh (module notes); None with no plan. Never raises."""
    if not plan:
        return None
    try:
        return _report(mesh, normalise(plan), list(notes or []) + list(_NOW.get("notes") or []))
    except Exception as exc:  # noqa: BLE001 - the mesh is delivered; its report says it could not be made
        logger.warning("layout report failed: %s", exc)
        return {"entries": [], "error": f"the plan report could not be made ({type(exc).__name__}: {exc})"[:300]}


def _report(mesh, plan: dict, notes: list[dict]) -> dict:
    idx = _NOW.get("index")
    entries: list[dict] = []
    if idx is None:
        why = _NOW.get("bad") or "the plan was not taken"
        for kind in FIELDS:
            for key in plan[kind]:
                entries.append({"kind": kind, "id": key, "field": None, "status": "not possible", "why": why})
        return _summed(entries)
    mm = float(_NOW.get("mm") or 1.0)
    xyz = np.asarray(mesh.xyz, dtype=float)
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    E = _edges_of_mesh(Q, T)
    h_med = float(np.median(np.linalg.norm(xyz[E[:, 0]] - xyz[E[:, 1]], axis=1))) if len(E) else 1.0
    tol = 0.03 * h_med
    adj: list[set[int]] = [set() for _ in range(len(xyz))]
    for a, b in E:
        adj[int(a)].add(int(b))
        adj[int(b)].add(int(a))
    ids = {"holes": {h["id"]: h for h in idx["holes"]}, "faces": {f["id"]: f for f in idx["faces"]},
           "edges": {e["id"]: e for e in idx["edges"]}}

    def said(kind: str, key: str, field: str | None) -> dict | None:
        got = [n for n in notes if n["kind"] == kind and n["id"] == key and n.get("field") in (field, None)]
        return got[-1] if got else None

    def add(kind, key, field, wanted, got, ok: bool, default_why: str = "the mesher's own steps set another") -> None:
        n = said(kind, key, field)
        if ok:
            status, why = "met", ""
        elif n is not None and n["status"] == "not possible":
            status, why = "not possible", n["why"]
        else:
            status, why = "changed", (n["why"] if n is not None else default_why)
        entries.append({"kind": kind, "id": key, "field": field, "wanted": wanted, "got": got, "status": status,
                        "why": why})

    # holes
    for key, w in plan["holes"].items():
        h = ids["holes"].get(key)
        if h is None or not isinstance(w, dict):
            entries.append({"kind": "holes", "id": key, "field": None, "status": "unknown id",
                            "why": "no hole has this id" if h is None else "a hole's wish is {rings, ring_mm, count}"})
            continue
        am = next((n for n in reversed(notes) if n["kind"] == "holes" and n["id"] == key
                   and n.get("field") == "amended"), None)
        if am is not None and isinstance(am.get("value"), dict):
            # SHMESH-185: the mesher amended this wish to what fits the hole's face better (said): measured against that
            w = {**w, **am["value"]}
        n_before = len(entries)
        rim = np.unique(np.concatenate([_on_edge(xyz, ids["edges"][f"E{i}"], mm, tol) for i in h["edges"]]))
        rings, width = _rings(xyz, Q, adj, rim, h["centre"] * mm)
        if w.get("count") is not None:
            add("holes", key, "count", w["count"], int(len(rim)), int(len(rim)) == _int(w["count"]))
        if w.get("rings") is not None:
            add("holes", key, "rings", w["rings"], rings, rings == _int(w["rings"]))
        if w.get("ring_mm") is not None:
            ok = width is not None and abs(width - float(w["ring_mm"])) <= RING_TOL * float(w["ring_mm"])
            add("holes", key, "ring_mm", w["ring_mm"], None if width is None else round(width, 2), ok)
        if w.get("washer_layers") is not None:
            # (SHMESH-191: the layers the washer step laid, as it said)
            n_l = said("holes", key, "washer_layers")
            got_l = None if n_l is None else n_l.get("value")
            add("holes", key, "washer_layers", w["washer_layers"], got_l, got_l == _int(w["washer_layers"]),
                default_why="the first mesh's washer step did not reach this hole")
        if am is not None:
            for e in entries[n_before:]:
                e["why"] = (e["why"] + "; " if e["why"] else "") + f"amended: {am['why']}"
    # sides
    for key, k in plan["sides"].items():
        e = ids["edges"].get(key)
        if e is None or e["degenerate"]:
            entries.append({"kind": "sides", "id": key, "field": "count", "status": "unknown id",
                            "why": "no edge has this id"})
            continue
        want = _int(k if not isinstance(k, dict) else k.get("count"))
        got = _segments(xyz, e, mm, tol)
        why = "the mesher's own steps set another"
        n_e = int(key[1:])
        for fk in e["faces"]:
            f = ids["faces"].get(f"F{fk}")
            sides = (f or {}).get("sides") or []
            for j, s in enumerate(sides):
                if n_e in s and len(sides) == 4:
                    opp = sides[(j + 2) % 4]
                    if sum(_segments(xyz, ids["edges"][f"E{i}"], mm, tol) for i in opp) == got:
                        why = (f"its run of rows (across F{fk}, opposite sides keep one count) was set to {got} by "
                               f"another of the mesher's steps")
        add("sides", key, "count", want, got, got == want, default_why=why)
    # strips
    for key, w in plan["strips"].items():
        fids = _strip_faces(idx, key)
        if not fids:
            entries.append({"kind": "strips", "id": key, "field": "rows", "status": "unknown id",
                            "why": "no four-sided face has this id or this edge as a long side"})
            continue
        f = ids["faces"][fids[0]]
        ends = _ends(idx, f)
        got = min(sum(_segments(xyz, ids["edges"][f"E{i}"], mm, tol) for i in end) for end in ends) if ends else None
        add("strips", key, "rows", _rows_val(w), got, got == _rows_val(w))
    # faces
    if plan["faces"]:
        owner = _classify(idx, xyz, Q, T, mm)
        nq = len(Q)
        for key, w in plan["faces"].items():
            f = ids["faces"].get(key)
            if f is None or not isinstance(w, dict):
                entries.append({"kind": "faces", "id": key, "field": None, "status": "unknown id",
                                "why": "no face has this id" if f is None else "a face's wish is {size_mm, mapped}"})
                continue
            k = int(key[1:]) - 1
            els = np.flatnonzero(owner == k)
            qs, ts = els[els < nq], els[els >= nq] - nq
            if w.get("size_mm") is not None:
                EE = _edges_of_mesh(Q[qs], T[ts])
                s = float(np.median(np.linalg.norm(xyz[EE[:, 0]] - xyz[EE[:, 1]], axis=1))) if len(EE) else None
                ok = s is not None and abs(s - float(w["size_mm"])) <= SIZE_TOL * float(w["size_mm"])
                add("faces", key, "size_mm", w["size_mm"], None if s is None else round(s, 2), ok)
            if w.get("mapped") is not None:
                m, share = _mapped(Q[qs], T[ts], owner, Q, T)
                add("faces", key, "mapped", bool(w["mapped"]), {"mapped": m, "four_quads_share": share},
                    m == bool(w["mapped"]))
    # SHMESH-192: the count plan's edges, measured on the mesh
    for key, w in (plan.get("counts") or {}).items():
        e = ids["edges"].get(key)
        want = _int(w if not isinstance(w, dict) else w.get("count"))
        if e is None or want is None or e["degenerate"]:
            entries.append({"kind": "counts", "id": key, "field": "count", "status": "unknown id",
                            "why": "no edge has this id" if e is None else "a count is a whole number"})
            continue
        run = [ids["edges"].get(str(x).strip().upper()) for x in (w.get("run") or [])] if isinstance(w, dict) else []
        run = [x for x in run if x is not None and not x["degenerate"]]
        if len(run) > 1:
            # (a run of edges counted as one: the mesh's nodes on any of them)
            on = np.unique(np.concatenate([_on_edge(xyz, x, mm, tol) for x in run]))
            got = max(int(len(on)) - 1, 0)
        else:
            got = _segments(xyz, e, mm, tol)
        add("counts", key, "count", want, got, got == want)
    return _summed(entries)


def _int(x) -> int | None:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _summed(entries: list[dict]) -> dict:
    return {"entries": entries, "met": sum(e["status"] == "met" for e in entries),
            "changed": sum(e["status"] == "changed" for e in entries),
            "not_possible": sum(e["status"] in ("not possible", "unknown id") for e in entries)}


def _strip_faces(idx: dict, key: str) -> list[str]:
    if key.startswith("F"):
        f = next((x for x in idx["faces"] if x["id"] == key), None)
        return [key] if f is not None and f["sides"] else []
    try:
        i = int(key[1:])
    except ValueError:
        return []
    out = []
    for f in idx["faces"]:
        if f["sides"] and any(i in s for s in _longs(f, idx)):
            out.append(f["id"])
    return out


def _len_of(idx: dict, side: list[int]) -> float:
    return sum(idx["edges"][i - 1]["length"] for i in side)


def _longs(f: dict, idx: dict | None = None) -> list[list[int]]:
    s = f["sides"]
    idx = idx if idx is not None else _NOW["index"]
    if idx is None or not s:
        return []
    if _len_of(idx, s[0]) + _len_of(idx, s[2]) >= _len_of(idx, s[1]) + _len_of(idx, s[3]):
        return [s[0], s[2]]
    return [s[1], s[3]]


def _ends(idx: dict, f: dict) -> list[list[int]]:
    s = f["sides"]
    if not s:
        return []
    if _len_of(idx, s[0]) + _len_of(idx, s[2]) >= _len_of(idx, s[1]) + _len_of(idx, s[3]):
        return [s[1], s[3]]
    return [s[0], s[2]]


def _classify(idx: dict, xyz: np.ndarray, Q: np.ndarray, T: np.ndarray, mm: float) -> np.ndarray:
    """Each element's face (0-based, its centre's nearest face sample)."""
    from scipy.spatial import cKDTree

    pts = [f["pts"] * mm for f in idx["faces"]]
    lab = np.concatenate([np.full(len(p), k) for k, p in enumerate(pts)])
    tree = cKDTree(np.vstack(pts))
    cen = np.vstack([xyz[Q].mean(axis=1) if len(Q) else np.zeros((0, 3)),
                     xyz[T].mean(axis=1) if len(T) else np.zeros((0, 3))])
    _d, j = tree.query(cen)
    return lab[j]


def _mapped(Qf: np.ndarray, Tf: np.ndarray, owner: np.ndarray, Q: np.ndarray, T: np.ndarray) -> tuple[bool, float]:
    """Does a face's mesh read as mapped: no triangle, and its inner nodes (every element round them its own) with
    four quads each (MAPPED_SHARE of them)."""
    if not len(Qf):
        return False, 0.0
    from collections import Counter

    cnt_all = Counter(int(x) for x in np.concatenate([Q.ravel(), T.ravel()]))
    cnt_f = Counter(int(x) for x in Qf.ravel())
    inner = [n for n, c in cnt_f.items() if cnt_all[n] == c]
    if not inner:
        return len(Tf) == 0, 1.0 if len(Tf) == 0 else 0.0
    share = sum(cnt_f[n] == 4 for n in inner) / len(inner)
    return bool(len(Tf) == 0 and share >= MAPPED_SHARE), round(float(share), 3)


# ------------------------------------------------------------------------------------------------ the draft

def _unit(v) -> list[float]:
    n = float(np.linalg.norm(v))
    return [float(x) / n for x in v] if n > 0 else [0.0, 0.0, 0.0]


def describe_layout(brep: Path | str, record: dict, requirements: dict | None = None,
                    mm_per_unit: float = 1.0) -> dict:
    """The draft layout a model edits (module notes). Raises only when the mid-surface cannot be read; each default
    the draft cannot work out is left None."""
    from meshpipeline.engines.gmsh import shell_features as SF

    mm = float(mm_per_unit)
    idx = build_index(brep)
    defaults = _defaults(brep, record, requirements, mm, idx)
    size_of = defaults.get("size") or {}
    F, E = idx["faces"], idx["edges"]
    owners = list(record.get("surface_faces") or [])
    faces_out, strips_out = [], []
    for k, f in enumerate(F):
        size = size_of.get(k)
        sides_mm = [round(_len_of(idx, s) * mm, 3) for s in f["sides"]] if f["sides"] else None
        per = sum(E[i - 1]["length"] for i in f["edges"]) * mm
        width = 2.0 * f["area"] * mm * mm / per if per > 0 else 0.0
        strip = bool(f["sides"] and f["kind"] != "plane" and size and width < SF.NARROW * size)
        at = [round(float(x) * mm, 4) for x in f["pts"][len(f["pts"]) // 2]]
        faces_out.append({"id": f["id"], "mid": owners[k] if k < len(owners) else None, "kind": f["kind"],
                          "area_mm2": round(f["area"] * mm * mm, 3), "four_sided": bool(f["sides"]),
                          "sides_mm": sides_mm, "edges": [f"E{i}" for i in f["edges"]], "at": at,
                          "sides": [[f"E{i}" for i in s] for s in f["sides"]] if f["sides"] else None,
                          "default": {"size_mm": None if size is None else round(size, 3),
                                      "mapped": bool(strip and defaults.get("strips_on"))}})
        if f["sides"] and size:
            longs, ends = _longs(f, idx), _ends(idx, f)
            L = 0.5 * sum(_len_of(idx, s) for s in longs) * mm
            Wd = 0.5 * sum(_len_of(idx, s) for s in ends) * mm
            if Wd < SF.NARROW * size or strip:
                turn = _turn(f, mm)
                fmin = defaults.get("fmin") or 0.5 * size
                rows = SF.rows_across(Wd, turn, size=size, fmin=fmin, high=defaults.get("high"))
                strips_out.append({"id": f["id"], "long": [f"E{i}" for s in longs for i in s],
                                   "ends": [f"E{i}" for s in ends for i in s], "width_mm": round(Wd, 3),
                                   "length_mm": round(L, 3), "turn_deg": round(math.degrees(turn), 1), "at": at,
                                   "default": {"rows": int(rows)}})
    edges_out = []
    for e in E:
        if e["degenerate"]:
            continue
        sz = [size_of.get(k - 1) for k in e["faces"] if size_of.get(k - 1)]
        P = e["poly"]
        edges_out.append({"id": e["id"], "kind": e["kind"], "length_mm": round(e["length"] * mm, 3),
                          "faces": [f"F{k}" for k in e["faces"]], "free": e["free"], "closed": e["closed"],
                          "ends": [[float(x) * mm for x in P[0]], [float(x) * mm for x in P[-1]]],
                          "dirs": [_unit(P[1] - P[0]), _unit(P[-1] - P[-2])],
                          "at": [round(float(x) * mm, 4) for x in P[len(P) // 2]],
                          "default": {"count": max(1, int(round(e["length"] * mm / min(sz)))) if sz else None}})
    holes_out = _holes_out(idx, mm, defaults.get("holes") or {})
    return {"version": VERSION, "mm_per_unit": mm, "faces": faces_out, "edges": edges_out, "holes": holes_out,
            "strips": strips_out, "limits": {"low_mm": defaults.get("low"), "high_mm": defaults.get("high")}}


def _turn(f: dict, mm: float) -> float:
    """The angle a strip's surface turns across it (radians): from its kind and width (a cylinder of radius R over a
    width W turns W / R); 0 for a flat face; approximate for others."""
    if f["kind"] == "plane":
        return 0.0
    P = f["pts"]
    if len(P) < 3:
        return 0.0
    c = P.mean(axis=0)
    _u, s, vt = np.linalg.svd(P - c)
    return float(min(math.pi, 4.0 * s[-1] / max(s[0], 1e-300))) if s[0] > 0 else 0.0


def _holes_out(idx: dict, mm: float, defaults: dict) -> list[dict]:
    from scipy.spatial import cKDTree

    E = idx["edges"]
    hole_e = {i for h in idx["holes"] for i in h["edges"]}
    outer = [e["poly"] for e in E if e["free"] and int(e["id"][1:]) not in hole_e and len(e["poly"])]
    shared = [e["poly"] for e in E if not e["free"] and len(e["poly"])]
    t_out = cKDTree(np.vstack(outer)) if outer else None
    t_sh = cKDTree(np.vstack(shared)) if shared else None
    out = []
    for h in idx["holes"]:
        R = h["rim"]
        to_edge = float(t_out.query(R)[0].min()) * mm if t_out is not None else None
        to_line = float(t_sh.query(R)[0].min()) * mm if t_sh is not None else None
        to_hole = min((float(np.linalg.norm(o["centre"] - h["centre"])) - o["r"] - h["r"]
                       for o in idx["holes"] if o is not h), default=None)
        d = defaults.get(h["id"]) or {}
        out.append({"id": h["id"], "face": f"F{h['face']}", "shape": h["shape"],
                    "diameter_mm": round(2 * h["r"] * mm, 3), "edges": [f"E{i}" for i in h["edges"]],
                    "to_edge_mm": None if to_edge is None else round(to_edge, 3),
                    "to_hole_mm": None if to_hole is None else round(to_hole * mm, 3),
                    "to_line_mm": None if to_line is None else round(to_line, 3),
                    "at": [round(float(x) * mm, 4) for x in h["centre"]],
                    "default": {"rings": int(d.get("rings") or 0), "ring_mm": d.get("ring_mm"),
                                "count": d.get("count"), **({"why": d["why"]} if d.get("why") else {})}})
    return out


def _defaults(brep, record: dict, requirements: dict | None, mm: float, idx: dict) -> dict:
    """The mesher's own choices the draft starts from: each face's size, the level's smallest element and longest
    edge, whether the strip step runs, and each hole's washer (its planned rings, width and count). What cannot be
    worked out is left out (never raises)."""
    from meshpipeline.engines import shell_plan as plan_rules
    from meshpipeline.engines.gmsh import shell_adapter as SA

    out: dict[str, Any] = {}
    try:
        owners = list(record["surface_faces"])
        facts, rows = SA._plan_rows(Path(brep), record, owners, mm)
        sp = SA._plan_sizes(rows, facts, mm, record=record, owners=owners, target=None, correction=1.0,
                            requirements=requirements, own_spots=(),
                            interior_of=lambda bent_: SA._interior_faces(Path(brep), bent_))
        sizing = sp["sizing"] or {}
        out["size"] = {k: float(r["size_mm"]) for k, r in enumerate(rows)}
        fd = sizing.get("feature_detail")
        if fd and sizing.get("global_mm"):
            out["fmin"] = float(fd["fraction"]) * float(sizing["global_mm"])
            out["strips_on"] = True
        out["high"] = sizing.get("high_mm")
        out["low"] = sizing.get("low_mm")
        out["holes"] = _washer_defaults(brep, facts, rows, sizing, mm, idx, plan_rules, record, requirements)
    except Exception as exc:  # noqa: BLE001 - the draft without the defaults it could not work out
        logger.warning("layout draft: defaults not worked out: %s", exc)
    return out


def _washer_defaults(brep, facts, rows, sizing, mm, idx, plan_rules, record: dict, requirements: dict | None) -> dict:
    import gmsh

    from meshpipeline.engines.gmsh import shell_structured as ST

    started = not gmsh.isInitialized()
    if started:
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    out: dict[str, dict] = {}
    name = "shell_layout_draft"
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(name)
        gmsh.model.occ.importShapes(str(brep), highestDimOnly=False)
        gmsh.model.occ.synchronize()
        cents = np.array([f["centroid"] for f in facts])
        tag_of: dict[int, int] = {}
        free = np.ones(len(facts), dtype=bool)
        for _d, t in sorted(gmsh.model.getEntities(2)):
            c = np.array(gmsh.model.occ.getCenterOfMass(2, t))
            dist = np.where(free, np.linalg.norm(cents - c, axis=1), np.inf)
            k = int(np.argmin(dist))
            free[k] = False
            tag_of[int(t)] = k

        from meshpipeline.engines import shell_requirements as SR
        from meshpipeline.engines.gmsh import shell_adapter as SA

        finest = sizing.get("floor_mm")

        def hole_size(r_mm: float, k: int) -> float:
            # (the mesh's own hole sizes: shell_adapter._mesh_once_core's hole_size, its sized branches)
            h0, _rule = plan_rules.curve_size(r_mm, wall=rows[k]["wall_mm"])
            if finest is not None:
                h0 = SR.curved_size(r_mm, 0.0, floor=finest, rule=(
                    rows[k]["size_mm"] if sizing.get("global_mm") is not None else h0), per_turn=SR.HOLE_PER_TURN)
            elif "place" in rows[k]:
                h0 = SR.curved_size(r_mm, 0.0, floor=0.0, rule=rows[k]["size_mm"], per_turn=SR.HOLE_PER_TURN)
            return min(h0, rows[k]["size_mm"])

        owners = list(record.get("surface_faces") or [])
        mids_of = {m["id"]: m for m in record.get("mids") or []}
        names = {k: (owners[k], str(mids_of.get(owners[k], {}).get("body", "")))
                 for k in set(tag_of.values()) if k < len(owners)}
        g = sizing.get("global_mm")
        ws, _skipped, lines = ST.plan_washers(
            gmsh, tag_of, {t: float(rows[k]["size_mm"]) for t, k in tag_of.items()}, hole_size, mm, names=names,
            across=ST.WASHER_ACROSS_USER if g is not None else ST.WASHER_ACROSS, low_mm=sizing.get("low_mm"),
            high_mm=sizing.get("high_mm"), low_soft=not SA._edge_hard(requirements)[0], curved=True)
        for w in ws:
            hid = _hole_in(idx, w.centre, w.r)
            if hid:
                out[hid] = {"rings": int(w.rows), "ring_mm": round((w.R - w.r) * mm, 3), "count": int(w.n)}
        for ln in lines:
            if ln.get("washer") is False:
                c = np.asarray(ln.get("at_mm") or [0, 0, 0], dtype=float) / mm
                hid = _hole_in(idx, c, 0.5 * float(ln.get("diameter_mm") or 0.0) / mm)
                if hid and hid not in out:
                    out[hid] = {"rings": 0, "why": str(ln.get("why") or "")}
    finally:
        try:
            gmsh.model.remove()
        except Exception:  # noqa: BLE001
            pass
        if started:
            gmsh.finalize()
    return out


def _hole_in(idx: dict, centre: np.ndarray, r: float) -> str | None:
    for h in idx["holes"]:
        if float(np.linalg.norm(h["centre"] - np.asarray(centre, dtype=float))) <= 0.25 * max(min(h["r"], r or h["r"]),
                                                                                               1e-12):
            return h["id"]
    return None
