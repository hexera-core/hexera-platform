# Responsibility: VIEW-health1 - the part's edges sorted by how many faces use each (open: one, shared: two, branching:
#       three or more) and the faces that sit in no solid, packed small for the stage's "Health" view: where a CAD file
#       is open or badly joined, not only that it is.
# Owns: the classing, the drawing payload (edges.json-style base64 arrays, one class byte per drawn edge), its budget,
#       the counts kept on the check's facts, and the clean check's own places carried beside them.
# Boundaries: reads a shape the scout already read and meshed for the view (cad/scout.write_view_stl) or the view
#       skin's triangles; changes nothing, decides nothing, stores nothing. Never raises from `read_cad_health` /
#       `read_triangle_health`: a part not classed simply has no Health view.
# Collaborates with: application/geometry_check (computes it in the scout, stores the payload beside the skin),
#       api/v1/geometry (serves the stored payload), ui/js/viewer/geometry_stage.js (draws it),
#       agents/intake/reply_writer (the chat's one fact line).
from __future__ import annotations

import base64
import logging
import math
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "VIEW-health1"
#: where the counts sit on the check's facts ({"open", "shared", "branching", "loose_faces", ..., "object_key"})
FACT_KEY = "edge_health"
#: the drawing payload, stored beside the skin under sessions/<id>/geometry_check/
OBJECT_NAME = "edge_health.json"
#: the payload rides on the facts from the reading to the store under this key, and is popped before they are kept
PAYLOAD_KEY = "_edge_health_payload"
VERSION = 1

#: the class byte of a drawn edge (only problem edges are drawn from here; shared edges are the skin's own lines)
OPEN, BRANCHING = 1, 2
#: THE BUDGET: points drawn for the problem edges in all. A model of 20,000 unsewn faces has some 80,000 open edges;
#: past the budget each curved edge is drawn with fewer points (never fewer than its two ends), so the payload stays
#: a few megabytes at most and the counts stay exact.
MAX_POINTS = 300_000
#: points along a curved edge when the budget allows; a circle gets one point per ARC_STEP_DEG of its arc
CURVE_POINTS = 12
ARC_STEP_DEG = 15.0
#: the loose faces' tint is drawn from at most this many triangles (merged by vertex clustering past it)
LOOSE_MAX_TRIANGLES = 80_000
#: the clean check's findings that are already drawn as edges or as the loose tint: their places are not repeated
DRAWN_AS_EDGES = frozenset({"open_shell", "open_boundary", "non_manifold_edges", "sewn"})
#: the clean check's other findings, in the words the stage's legend and the chat use
SPOT_WORDS = {
    "self_intersection": "the surface passes through itself",
    "bodies_overlap": "parts pass into each other",
    "invalid_brep": "faulty geometry",
    "loose_tolerance": "a gap the file papers over",
    "degenerate_faces": "a face with no area",
    "duplicate_faces": "a face written twice",
    "inside_out": "a body turned inside out",
    "zero_volume": "a closed sheet with no volume",
    "inconsistent_orientation": "faces that disagree which side is out",
    "non_manifold_vertices": "surfaces that meet at a single point",
}
#: places kept per payload (the clean check lists at most ten per reason)
MAX_SPOTS = 40


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


# #
# the classing
# #

def classify(shape) -> dict:
    """Every edge of `shape` by how many face sides use it: {"open": [edges used once], "branching": [edges used three
    times or more], "shared": count used twice, "edges": count classed}. A seam (a cylinder's own closing edge) is
    used twice by its one face, so it is shared; a degenerate edge (a cone's tip) is not an edge on the part and is
    not counted. Edges in no face (a loose wire) are not counted either."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    open_, branching = [], []
    shared = 0
    for i in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge_s(emap.FindKey(i))
        if BRep_Tool.Degenerated_s(edge):
            continue
        # (the list read by its ends: iterating an OpenCASCADE list from Python costs a third of a millisecond an edge,
        # 25 s on a model of 80,000 edges; an edge has one or two faces but on a branching edge)
        got = emap.FindFromIndex(i)
        size = got.Size()
        if size == 0:
            continue
        if size == 1:
            faces = [got.First()]
        elif size == 2:
            a, b = got.First(), got.Last()
            faces = [a] if a.IsSame(b) else [a, b]
        else:
            faces = []
            for f in got:
                if not any(f.IsSame(g) for g in faces):
                    faces.append(f)
        uses = sum(2 if BRep_Tool.IsClosed_s(edge, TopoDS.Face_s(f)) else 1 for f in faces)
        if uses == 1:
            open_.append(edge)
        elif uses == 2:
            shared += 1
        else:
            branching.append(edge)
    return {"open": open_, "branching": branching, "shared": shared,
            "edges": len(open_) + len(branching) + shared}


def _polyline(edge, curve_points: int) -> np.ndarray:
    """An edge drawn as points along it: its two ends for a straight edge, one point per ARC_STEP_DEG of a circle's
    arc, `curve_points` along any other curve - never fewer than its two ends."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

    c = BRepAdaptor_Curve(edge)
    t0, t1 = float(c.FirstParameter()), float(c.LastParameter())
    kind = c.GetType()
    if kind == GeomAbs_Line or curve_points <= 2:
        n = 2
    elif kind == GeomAbs_Circle:
        n = max(3, min(curve_points * 3, int(math.ceil(abs(t1 - t0) / math.radians(ARC_STEP_DEG))) + 1))
    else:
        n = curve_points
    out = np.empty((n, 3))
    for k in range(n):
        p = c.Value(t0 + (t1 - t0) * k / (n - 1))
        out[k] = (p.X(), p.Y(), p.Z())
    return out


def _edges_block(groups: list[tuple[int, list]], max_points: int = MAX_POINTS) -> dict:
    """The problem edges as VTK polylines: `points_b64` (float32 x3), `lines_b64` ([n, i0..in-1] uint32 per edge),
    `class_b64` (one uint8 per edge: OPEN or BRANCHING), `count`. Curved edges are drawn with fewer points when the
    budget asks (their ends always)."""
    total = sum(len(edges) for _, edges in groups)
    if not total:
        return {}
    per = CURVE_POINTS if total * CURVE_POINTS <= max_points else max(2, max_points // total)
    pts: list[np.ndarray] = []
    cells: list[np.ndarray] = []
    classes: list[int] = []
    base = 0
    for cls, edges in groups:
        for e in edges:
            try:
                p = _polyline(e, per)
            except Exception:  # noqa: BLE001 - an edge with no curve is not drawn; it is still counted
                p = np.zeros((0, 3))
            if len(p) < 2 or not np.all(np.isfinite(p)):
                continue
            pts.append(p)
            cells.append(np.concatenate([[len(p)], np.arange(base, base + len(p))]).astype(np.uint32))
            classes.append(cls)
            base += len(p)
    if not pts:
        return {}
    return {"points_b64": _b64(np.concatenate(pts).astype(np.float32)), "lines_b64": _b64(np.concatenate(cells)),
            "class_b64": _b64(np.asarray(classes, dtype=np.uint8)), "count": len(classes)}


def _tris_block(tris: np.ndarray, max_triangles: int = LOOSE_MAX_TRIANGLES) -> dict:
    """Triangles (n, 3, 3) as a small welded surface: `points_b64` (float32 x3), `tris_b64` (uint32 x3), `count`."""
    from meshpipeline.render.skin_mesh import _weld, simplified

    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    if not len(tris):
        return {}
    verts, faces = _weld(simplified(tris, max_triangles))
    if not len(faces):
        return {}
    return {"points_b64": _b64(verts.astype(np.float32)), "tris_b64": _b64(faces.astype(np.uint32)),
            "count": int(len(faces))}


def _loose_triangles(shape, loose: list[int]) -> np.ndarray:
    """The triangles the view mesh already holds for the faces at `loose` (0-based, MapShapes order), written out
    through OpenCASCADE's STL writer (its own loops, not Python's) and read back as an (n, 3, 3) array."""
    from OCP.BRep import BRep_Builder
    from OCP.StlAPI import StlAPI_Writer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS_Compound
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.stl_io import read_binary_corners

    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for k in loose:
        if 0 <= k < fmap.Extent():
            builder.Add(comp, fmap.FindKey(k + 1))
    with tempfile.TemporaryDirectory(prefix="edge_health_") as tmp:
        path = Path(tmp) / "loose.stl"
        writer = StlAPI_Writer()
        writer.ASCIIMode = False
        if not writer.Write(comp, str(path)) or not path.exists():
            return np.zeros((0, 3, 3))
        return np.asarray(read_binary_corners(path), dtype=np.float64).reshape(-1, 3, 3)


def counts_of(payload: Mapping | None) -> dict:
    """The counts the check's facts keep (FACT_KEY), from a payload. Pure."""
    c = (payload or {}).get("counts") if isinstance(payload, Mapping) else None
    return {k: v for k, v in dict(c or {}).items() if v is not None}


def read_cad_health(meshed_shape, *, place_scale: float | None = 1.0, max_points: int = MAX_POINTS) -> dict | None:
    """VIEW-health1 for a CAD part: the drawing payload of `meshed_shape` - the scout's view copy, scaled to metres
    and meshed for the stage (cad/scout.write_view_stl) - or None when it cannot be read. `place_scale` turns the
    clean check's places (in OpenCASCADE's reading of the file) into the same metres; it rides on the payload for
    `with_check_places`. Never raises."""
    t0 = time.time()
    try:
        from OCP.TopAbs import TopAbs_FACE

        from meshpipeline.cad.fea_assembly import _map, loose_face_indices

        got = classify(meshed_shape)
        n_solids, loose = loose_face_indices(meshed_shape)
        faces = int(_map(meshed_shape, TopAbs_FACE).Extent())
        payload: dict[str, Any] = {
            "version": VERSION, "rule": RULE, "units": "m", "basis": "cad",
            "counts": {"open": len(got["open"]), "shared": int(got["shared"]), "branching": len(got["branching"]),
                       "loose_faces": len(loose), "faces": faces, "solids": int(n_solids)},
            "place_scale": float(place_scale) if place_scale else None}
        edges = _edges_block([(OPEN, got["open"]), (BRANCHING, got["branching"])], max_points)
        if edges:
            payload["edges"] = edges
        if loose:
            tint = _tris_block(_loose_triangles(meshed_shape, loose))
            if tint:
                payload["loose"] = tint
        payload["seconds"] = round(time.time() - t0, 3)
        return payload
    except Exception as exc:  # noqa: BLE001 - no Health view for this part, never a failed check
        logger.warning("edge health: not read (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def read_triangle_health(tris_m, *, max_points: int = MAX_POINTS) -> dict | None:
    """VIEW-health1 for a triangle file (STL, OBJ...): its triangle edges by how many triangles use each, the open
    and branching ones joined into runs - an "edge" here is one connected run of them, what a user would call one
    open rim. `tris_m` (n, 3, 3) in metres (the view skin). No loose faces (a triangle file has no solids to be
    outside of). None when it cannot be read. Never raises."""
    t0 = time.time()
    try:
        from meshpipeline.render.skin_mesh import _weld

        tris = np.asarray(tris_m, dtype=np.float64).reshape(-1, 3, 3)
        if not len(tris):
            return None
        verts, faces = _weld(tris)
        e = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
        uniq, counts = np.unique(e, axis=0, return_counts=True)
        open_seg, branch_seg = uniq[counts == 1], uniq[counts >= 3]
        payload: dict[str, Any] = {
            "version": VERSION, "rule": RULE, "units": "m", "basis": "triangles",
            "counts": {"open": _runs(open_seg), "shared": None, "branching": _runs(branch_seg), "loose_faces": 0},
            "place_scale": 1.0}
        segs = [(OPEN, open_seg), (BRANCHING, branch_seg)]
        n = sum(len(s) for _, s in segs)
        if n:
            keep = max(1, max_points // 2)
            cells, classes, used = [], [], []
            for cls, s in segs:
                s = s[:: max(1, int(math.ceil(n / keep)))] if n > keep else s
                cells.append(s)
                classes.append(np.full(len(s), cls, dtype=np.uint8))
                used.append(s.reshape(-1))
            seg = np.concatenate(cells)
            ids, inv = np.unique(np.concatenate(used), return_inverse=True)
            lines = np.empty((len(seg), 3), dtype=np.uint32)
            lines[:, 0] = 2
            lines[:, 1:] = inv.reshape(-1, 2)
            payload["edges"] = {"points_b64": _b64(verts[ids].astype(np.float32)), "lines_b64": _b64(lines.reshape(-1)),
                                "class_b64": _b64(np.concatenate(classes)), "count": int(len(seg))}
        payload["seconds"] = round(time.time() - t0, 3)
        return payload
    except Exception as exc:  # noqa: BLE001 - no Health view for this part, never a failed check
        logger.warning("edge health: triangles not read (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def _runs(seg: np.ndarray) -> int:
    """How many connected runs a set of segments (k, 2) makes. Pure."""
    if not len(seg):
        return 0
    ids, inv = np.unique(seg.reshape(-1), return_inverse=True)
    parent = np.arange(len(ids))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    pairs = inv.reshape(-1, 2)
    for a, b in pairs:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[ra] = rb
    return len({find(i) for i in range(len(ids))})


def with_check_places(payload: dict, validity: Mapping | None) -> dict:
    """The clean check's own places (cad/validity: each reason's `places`, `at` in the reading's coordinates) on the
    payload as `spots` [{"at_m", "words"}], in the payload's metres - the findings already drawn as edges or as the
    loose tint left out. In place; returns the payload. Pure."""
    spots: list[dict] = []
    scale = payload.get("place_scale")
    if not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale <= 0:
        validity = None                                   # the places cannot be put in metres: none drawn
    for r in (validity or {}).get("reasons") or ():
        if not isinstance(r, Mapping) or str(r.get("code") or "") in DRAWN_AS_EDGES:
            continue
        words = SPOT_WORDS.get(str(r.get("code") or ""))
        if not words:
            continue
        for p in r.get("places") or ():
            if not isinstance(p, Mapping) or p.get("loose_face"):
                continue
            at = p.get("at")
            if not isinstance(at, (list, tuple)) or len(at) != 3:
                continue
            try:
                xyz = [float(v) * scale for v in at]
            except (TypeError, ValueError):
                continue
            if all(math.isfinite(v) for v in xyz):
                spots.append({"at_m": [round(v, 9) for v in xyz], "words": words})
            if len(spots) >= MAX_SPOTS:
                break
    payload["spots"] = spots
    payload.setdefault("counts", {})["check_spots"] = len(spots)
    return payload


def words(counts: Mapping | None) -> str:
    """The counts in the stage's own words, for the chat's fact line: "12 open edges, 3 edges where more than two
    faces meet, 20,437 loose faces" - or "all edges closed, nothing loose". "" with no counts. Pure."""
    c = dict(counts or {})
    if not c:
        return ""
    parts = []
    n_open, n_branch, n_loose = int(c.get("open") or 0), int(c.get("branching") or 0), int(c.get("loose_faces") or 0)
    if n_open:
        parts.append(f"{n_open:,} open edge{'s' if n_open != 1 else ''} (used by one face only)")
    if n_branch:
        parts.append(f"{n_branch:,} edge{'s' if n_branch != 1 else ''} where more than two faces meet")
    if n_loose:
        parts.append(f"{n_loose:,} loose face{'s' if n_loose != 1 else ''} (in no solid)")
    spots = int(c.get("check_spots") or 0)
    if spots:
        parts.append(f"{spots:,} other place{'s' if spots != 1 else ''} the clean check flagged")
    return ", ".join(parts) if parts else "all edges closed, nothing loose"


__all__ = ["BRANCHING", "FACT_KEY", "MAX_POINTS", "OBJECT_NAME", "OPEN", "PAYLOAD_KEY", "RULE", "classify",
           "counts_of", "read_cad_health", "read_triangle_health", "with_check_places", "words"]
