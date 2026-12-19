# Responsibility: How far a built mesh's boundary sits from the CAD surface, in mm - the largest gap, the 95th
#                 percentile and where the largest sits - and the places where the gap is past a size-relative bar
#                 (bad spots the engineer and the checker look at), for FEA and CFD meshes alike.
# Boundaries: reads the mesh's boundary triangles (mesh_facts.npz MX/MT/MF) and the part's surface: the CAD's fine
#             tessellation (cad_fine.npz beside the scene, made once per run in a child) or, for a triangle input,
#             the input's own triangles (the scene's). It measures; it never judges a mesh good or bad.
# Collaborates with: engineer/session.py (puts it in the build's numbers), engineer/picture_set.py (the bad-spot kind),
#                    engineer/cfd_cut.py (the fine tessellation for its CAD line), engines/fea_engineer.py and
#                    engines/cfd_engineer.py (the delivered quality record).
"""THE GAP TO THE CAD, IN MILLIMETRES.

The volume against the CAD's (off_pct) says a mesh holds more or less than the part does, never where or by how much
at any one place: a boundary that floats 0.4 mm off a fillet and one that cuts 0.4 mm into it cancel in the volume.
This measures each place: points on every boundary triangle of the mesh (its corners, edge middles and centre, where a
flat element over a curved face sags most) and each one's exact distance to the part's surface.

THE BAR is the user's when they gave one: a checklist line that holds the gap to a tolerance ("within 0.1 mm of the
CAD") is the bar everywhere. Else it is relative to the element there, never a fixed mm: a flat element over a curve
always sags (by h^2 / 8R for an element h on a radius R), so a gap is only a bad spot past GAP_SHARE of the local
element's size - h^2 / 8R > h / 4 is h > 2R: the element is then wider than the curve's diameter, or the boundary left
the CAD. A CFD mesh is measured on its wall only (never its far-field box or the
top of its layers)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: a gap past this share of the local element's size is a bad spot, when the user set no tolerance: the sag of a flat
#: element h over a radius R is h^2 / 8R, which passes h / 4 just when h > 2R (the element is wider than the curve)
GAP_SHARE = 0.25
#: the most boundary triangles measured (more are sampled, seeded, and the result says how many were)
MAX_TRIANGLES = 150_000
#: bad spots kept, worst (gap over the bar) first
MAX_SPOTS = 3
#: a bad spot's close-up radius in its elements' sizes at the least (the curve and the elements on it fill the
#: picture); it widens to take in the whole area the spot is
SPOT_ELEMENTS = 3.0
#: a CFD mesh with no wall tags: boundary triangles farther outside the part's box than this share of its diagonal
#: (the far-field box) are not the wall
OUTSIDE_SHARE = 0.02
#: the fine tessellation for a triangle input or the light fallback: no reference triangle longer than this share of
#: the part's diagonal (a long CAD strip read at its centre misses the nearest point)
LONGEST_SHARE = 1.0 / 200.0
FINE_FILE = "cad_fine.npz"

_CACHE: dict[str, tuple[float, Any]] = {}


def fine_cad(scene_path: str | Path) -> tuple[np.ndarray, np.ndarray] | None:
    """The part's fine tessellation (nodes mm, triangles) kept beside the scene as cad_fine.npz, made once per run
    in a child (routes/gmsh_fea `fine`); None when the scene has no job to make it from or the child made none."""
    sdir = Path(scene_path).parent
    npz = sdir / FINE_FILE
    if not npz.exists():
        job_path = sdir / "job.json"
        if not job_path.exists():
            return None
        from meshpipeline.engineer.routes.base import run_child, write_json
        job = json.loads(job_path.read_text(encoding="utf-8"))
        fj = sdir / "fine_job.json"
        write_json(fj, {"cad": job["cad"], "unit_to_mm": job.get("unit_to_mm", 1.0), "out": str(sdir)})
        run_child("meshpipeline.engineer.routes.gmsh_fea", ["fine", str(fj)], log=sdir / "fine.log", watch=sdir)
        if not npz.exists():
            return None
    a = np.load(npz)
    return np.asarray(a["X"], float), np.asarray(a["T"], np.int64)


def reference(scene) -> tuple[np.ndarray, str] | None:
    """The part's surface as triangles (m, 3, 3) in mm and what it is: a triangle input's own triangles, else the
    CAD's fine tessellation, else the scene's light one (said, with its own error). None when the part has none."""
    path = str(getattr(scene, "path", ""))
    stamp = Path(path).stat().st_mtime if path and Path(path).exists() else 0.0
    got = _CACHE.get(path) if path else None
    if got is not None and got[0] == stamp:
        return got[1]
    loaded = (getattr(scene, "facts", None) or {}).get("loaded") or {}
    X, T = np.asarray(getattr(scene, "X", np.zeros((0, 3))), float), np.asarray(getattr(scene, "T", []), np.int64)
    if loaded.get("surface"):
        tris, what = X[T] if len(T) else np.zeros((0, 3, 3)), "the input's own triangle surface"
    else:
        fine = None
        try:
            fine = fine_cad(path) if path else None
        except Exception:      # noqa: BLE001 - the light tessellation stands in, and the result says so
            logger.info("cad gap: no fine tessellation of the CAD", exc_info=True)
        if fine is not None and len(fine[1]):
            tris, what = fine[0][fine[1]], "the CAD surface (its fine tessellation)"
        else:
            tris = X[T] if len(T) else np.zeros((0, 3, 3))
            what = "the CAD's light tessellation (the fine one could not be made; its own chord error is in the gap)"
    if not len(tris):
        return None
    diag = float(getattr(scene, "diag", 0.0) or np.linalg.norm(np.ptp(tris.reshape(-1, 3), axis=0)) or 1.0)
    tris = _split_long(tris, diag * LONGEST_SHARE)
    out = (tris, what)
    if path:
        # one run's part at a time: its reference is read once, not once per build
        _CACHE.clear()
        _CACHE[path] = (stamp, out)
    return out


def _split_long(tris: np.ndarray, longest: float) -> np.ndarray:
    """Every triangle whose longest edge is over `longest` halved across it until none is (cad_fidelity.fine_faces)."""
    from meshpipeline.engines.cad_fidelity import Surface, fine_faces
    pts = tris.reshape(-1, 3)
    s = fine_faces(Surface(pts, np.arange(len(pts), dtype=np.int64).reshape(-1, 3)), longest)
    return s.points[s.tris]


def _wall(mesh, box: list[float] | None, diag: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The boundary triangles that lie on the part: (m, 3, 3) mm, each one's mean edge (its element size) and its
    three node numbers (which triangles touch)."""
    X, T, F = np.asarray(mesh.MX, float), np.asarray(mesh.MT, np.int64), np.asarray(mesh.MF, np.int64)
    if not len(T):
        return np.zeros((0, 3, 3)), np.zeros(0), np.zeros((0, 3), np.int64)
    tags = (mesh.facts or {}).get("wall_surface_tags")
    keep = np.ones(len(T), bool)
    if tags is not None and len(F) == len(T):
        keep &= np.isin(F, np.asarray(list(tags), np.int64))
    tri = X[T]
    if box is not None and len(box) == 6:
        lo, hi = np.asarray(box[:3], float), np.asarray(box[3:], float)
        c = tri.mean(axis=1)
        out = np.linalg.norm(np.maximum(0.0, np.maximum(lo - c, c - hi)), axis=1)
        keep &= out <= OUTSIDE_SHARE * diag
    tri = tri[keep]
    size = (np.linalg.norm(tri[:, 1] - tri[:, 0], axis=1) + np.linalg.norm(tri[:, 2] - tri[:, 1], axis=1)
            + np.linalg.norm(tri[:, 0] - tri[:, 2], axis=1)) / 3.0
    return tri, size, T[keep]


def _points(tri: np.ndarray) -> np.ndarray:
    """Seven points on each triangle: corners, edge middles, centre - (m, 7, 3)."""
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    return np.stack([a, b, c, 0.5 * (a + b), 0.5 * (b + c), 0.5 * (c + a), (a + b + c) / 3.0], axis=1)


def _weighted_pct(v: np.ndarray, w: np.ndarray, q: float) -> float:
    order = np.argsort(v)
    cw = np.cumsum(w[order])
    if not len(cw) or cw[-1] <= 0:
        return float(np.percentile(v, q)) if len(v) else 0.0
    return float(v[order][min(int(np.searchsorted(cw, q / 100.0 * cw[-1])), len(v) - 1)])


def _r(v: float, nd: int = 4) -> float:
    return round(float(v), nd)


def measure(scene, mesh, tolerance: tuple[float, str] | None = None) -> dict[str, Any] | None:
    """The gap from the mesh's boundary to the part's surface: max and area-weighted 95th percentile (mm), where the
    max sits and the face there, the share of the boundary past the bar, and the bad spots past it. `tolerance`: the
    user's (mm, the checklist line's id), the bar everywhere; else GAP_SHARE of the element there. None when the mesh
    has no boundary on the part or the part no surface."""
    from meshpipeline.engines.fea_assembly_deck import _nearest

    ref = reference(scene)
    if ref is None:
        return None
    cad, against = ref
    diag = float(getattr(scene, "diag", 0.0) or 1.0)
    # a flow mesh (its facts carry "cfd"): the far-field box is not the wall
    box = list(getattr(scene, "box", []) or []) if "cfd" in (mesh.facts or {}) else None
    tri, size, nodes = _wall(mesh, box, diag)
    if not len(tri):
        return None
    total = len(tri)
    if total > MAX_TRIANGLES:
        pick = np.sort(np.random.default_rng(0).choice(total, MAX_TRIANGLES, replace=False))
        tri, size, nodes = tri[pick], size[pick], nodes[pick]
    pts = _points(tri)
    d = _nearest(pts.reshape(-1, 3), cad).reshape(len(tri), 7)
    worst_k = d.argmax(axis=1)
    gap = d[np.arange(len(tri)), worst_k]
    at = pts[np.arange(len(tri)), worst_k]
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    bar = np.full(len(size), float(tolerance[0])) if tolerance else GAP_SHARE * size
    over = gap > bar
    i = int(gap.argmax())
    out: dict[str, Any] = {
        "max_mm": _r(gap[i]), "p95_mm": _r(_weighted_pct(gap, area, 95.0)),
        "median_mm": _r(_weighted_pct(gap, area, 50.0)),
        "max_at_mm": [_r(v) for v in at[i]], "element_size_at_max_mm": _r(size[i]),
        "over_bar_pct": _r(100.0 * float(area[over].sum()) / max(float(area.sum()), 1e-300), 2),
        "bar": (f"{tolerance[0]:g} mm, your tolerance (line {tolerance[1]})" if tolerance
                else f"{GAP_SHARE:g} of the element size there"), "against": against,
        "triangles_measured": int(len(tri)), **({"triangles_on_wall": int(total)} if total > len(tri) else {}),
        "meaning": "how far the mesh's boundary sits from the part's surface, mm (the largest, and 95% of the boundary "
                   "area within p95); past the bar it is a bad spot"}
    try:
        near = scene.nearest(out["max_at_mm"])
        if near.get("face"):
            out["max_face"] = near["face"]
    except Exception:      # noqa: BLE001 - the place stands without its face
        pass
    out["spots"] = _spots(scene, gap, size, at, over, bar, nodes)
    return out


def _areas(nodes: np.ndarray) -> np.ndarray:
    """Which area each triangle is in: triangles that share a node are one area (union-find over the nodes)."""
    parent = np.arange(len(nodes))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = int(parent[i])
        return i

    first: dict[int, int] = {}
    for k, row in enumerate(nodes.tolist()):
        for n in row:
            j = first.setdefault(n, k)
            a, b = root(k), root(j)
            if a != b:
                parent[max(a, b)] = min(a, b)
    return np.array([root(k) for k in range(len(nodes))], dtype=np.int64)


def _spots(scene, gap: np.ndarray, size: np.ndarray, at: np.ndarray, over: np.ndarray, bar: np.ndarray,
           nodes: np.ndarray) -> list[dict[str, Any]]:
    """The places past the bar: each area of touching past-bar triangles is one spot (one place off the CAD is one
    close-up, however the mesh falls on it), at its worst triangle (gap over its bar), worst area first."""
    idx = np.nonzero(over)[0]
    if not len(idx):
        return []
    area = _areas(nodes[idx])
    ratio = gap[idx] / np.maximum(bar[idx], 1e-12)
    spots: list[dict[str, Any]] = []
    # worst first; ties go to the lower triangle number, so any numpy picks the same place
    for j in idx[np.lexsort((idx, -ratio))]:
        a = area[np.searchsorted(idx, j)]
        if any(s["_area"] == a for s in spots):
            continue
        p = at[j]
        members = idx[area == a]
        reach = float(np.linalg.norm(at[members] - p, axis=1).max())
        r = max(SPOT_ELEMENTS * float(size[j]), 3.0 * float(gap[j]), reach + float(size[j]))
        row = {"at_mm": [_r(v) for v in p], "radius_mm": _r(r), "gap_mm": _r(gap[j]), "element_mm": _r(size[j]),
               "bar_mm": _r(bar[j]), "triangles_past_bar": int(len(members)), "_area": a}
        try:
            face = scene.nearest(row["at_mm"]).get("face")
            if face:
                row["face"] = face
        except Exception:      # noqa: BLE001 - the spot stands without its face
            pass
        spots.append(row)
        if len(spots) >= MAX_SPOTS:
            break
    for s in spots:
        s.pop("_area")
    return spots


def keep(facts_path: str | Path, gap: dict[str, Any]) -> None:
    """The gap written into the build's mesh_facts.json, so every later read of the build has it."""
    p = Path(facts_path)
    facts = json.loads(p.read_text(encoding="utf-8"))
    facts["gap_to_cad"] = gap
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(facts, default=float), encoding="utf-8")
    tmp.replace(p)


def brief(gap: dict[str, Any] | None) -> dict[str, Any] | None:
    """The gap as the build's numbers carry it (the spots are listed with the build's other bad spots)."""
    if not gap:
        return None
    return {k: v for k, v in gap.items() if k != "spots"} | {"spots_past_bar": len(gap.get("spots") or [])}
