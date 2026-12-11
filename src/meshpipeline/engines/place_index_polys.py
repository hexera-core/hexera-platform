"""CHAT-llm13 stage 3: A DELIVERED SHELL OR BRICK MESH, PLACE BY PLACE - the same index the chat reads for a solid of
tetrahedra (engines/place_index), for the meshes the viewer draws as their real elements (quads and triangles:
engines/gmsh/spec.py's FEA hook, `polygon_response`): a mid-surface shell, a shell with its thick regions kept solid,
and a solid of swept bricks.

Their drawn surfaces are grouped by part (or mid-face, or the kept solid), not by CAD face - so each group is split
into its SMOOTH REGIONS (neighbouring elements whose normals turn less than FEATURE_DEG), the places a user picks: a
bore wall, a flange face, one plate of a panel. A pick is matched to its region by where the picked face is (its centre
and area, carried on the pick: application/mesh_lookup).

Per region: elements (quads, triangles), element edge [smallest, median, largest], area, centre, box; each quality
measure the view colours by (engines/fea_view_quality.shell_fields - the result's own figures and limits) as worst and
typical there, with the count past the limit; round regions (a bore, a fillet) their radius and elements round a
quarter turn (the FEA checks' count, engines/fea_checks.measure); on bricks, the RESULT'S OWN BRICK ROWS
(engines/solid_shape.measure: scaled Jacobian at the corners, edge ratio, corner angles, warp) for the bricks that
carry the region's faces; on a shell, the plate thickness of each mid-face (cad/midsurface's shell.json).

Numbers only, rounded. Never fatal.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from meshpipeline.engines.place_index import _TO_MM, RULE, VERSION, _decode, _r, _stats

logger = logging.getLogger(__name__)

#: neighbouring elements whose normals turn more than this are on two regions (a CAD edge)
FEATURE_DEG = 30.0
#: regions kept at most (the largest first), and the smallest region kept, in elements
MAX_REGIONS = 600
MIN_REGION = 2
#: a region is round (a bore, a fillet, a pipe) when its points sit on a circle round its axis within this share
ROUND_FIT = 0.04
_BRICK_KINDS = {8: "CHEXA", 6: "CPENTA"}


def _edges(polys: Sequence[Sequence[int]]) -> tuple[np.ndarray, np.ndarray]:
    """Every polygon edge, sorted node pairs, with the polygon it belongs to."""
    a, b, own = [], [], []
    for i, p in enumerate(polys):
        k = len(p)
        for j in range(k):
            u, v = int(p[j]), int(p[(j + 1) % k])
            a.append(min(u, v))
            b.append(max(u, v))
            own.append(i)
    return np.stack([np.asarray(a), np.asarray(b)], axis=1), np.asarray(own)


def regions(P: np.ndarray, polys: Sequence[Sequence[int]], normals: np.ndarray) -> np.ndarray:
    """A label per polygon: the smooth regions of a drawn surface (normals turning less than FEATURE_DEG across a
    shared edge, the edge shared by exactly two polygons)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = len(polys)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    e, own = _edges(polys)
    key = e[:, 0] * (int(P.shape[0]) + 1) + e[:, 1]
    order = np.argsort(key, kind="stable")
    key, own = key[order], own[order]
    same = np.nonzero(key[1:] == key[:-1])[0]
    # an edge shared by more than two polygons (a T-joint of plates) splits there
    triple = set(np.nonzero(key[2:] == key[:-2])[0].tolist())
    keep = np.asarray([i for i in same if i not in triple and (i - 1) not in triple], dtype=np.int64)
    if not len(keep):
        return np.arange(n, dtype=np.int64)
    a, b = own[keep], own[keep + 1]
    smooth = np.einsum("ij,ij->i", normals[a], normals[b]) >= math.cos(math.radians(FEATURE_DEG))
    a, b = a[smooth], b[smooth]
    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
    _k, labels = connected_components(g, directed=False)
    return labels.astype(np.int64)


def _round(points: np.ndarray, normals: np.ndarray) -> float | None:
    """The radius of a region whose surface turns round one axis (a bore, a fillet, a pipe), or None: the axis is the
    direction its normals do not turn in; the points must sit on a circle round it within ROUND_FIT."""
    if len(normals) < 6 or len(points) < 6:
        return None
    w, v = np.linalg.eigh(normals.T @ normals / len(normals))
    if w[1] < 0.05:              # the normals barely turn: a flat face
        return None
    axis = v[:, 0]
    if w[0] > 0.05:              # they turn in two directions: a sphere or a free surface, not round one axis
        return None
    u = np.cross(axis, [1.0, 0.0, 0.0])
    if np.linalg.norm(u) < 0.1:
        u = np.cross(axis, [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    t = np.cross(axis, u)
    x, y = points @ u, points @ t
    A = np.stack([x, y, np.ones_like(x)], axis=1)
    c, *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
    cx, cy = c[0] / 2.0, c[1] / 2.0
    r2 = c[2] + cx * cx + cy * cy
    if r2 <= 0:
        return None
    r = math.sqrt(r2)
    d = np.hypot(x - cx, y - cy)
    return r if float(np.abs(d - r).max()) <= ROUND_FIT * r else None


def _quality_of(metrics: Mapping, arrays: Mapping | None, sel: np.ndarray) -> dict:
    """Each measure the view colours by, at these polygons of a patch: worst, typical, limit, count past it."""
    out: dict[str, dict] = {}
    if not isinstance(arrays, Mapping):
        return out
    for key, m in metrics.items():
        if not isinstance(m, Mapping):
            continue
        v = _decode(arrays.get(f"{key}_b64"))
        if len(v) <= int(sel.max(initial=-1)):
            continue
        v = v[sel]
        v = v[np.isfinite(v)]
        if not len(v):
            continue
        low, limit = bool(m.get("low")), float(m.get("limit") or 0.0)
        out[str(key)] = {"label": str(m.get("label") or key), "worst": _r(v.min() if low else v.max()),
                         "typical": _r(np.median(v)), "limit": _r(limit), "low": low,
                         "past_limit": int(np.count_nonzero(v < limit if low else v > limit))}
    return out


def _bricks(mesh: Mapping, P: np.ndarray) -> tuple[dict[str, np.ndarray], dict[tuple, int]] | None:
    """The mesh's bricks and wedges by kind (corner nodes) and each boundary quad -> (kind, brick) it belongs to."""
    blocks: dict[str, list[np.ndarray]] = {}
    for b in mesh.get("cells") or ():
        b = np.asarray(b, dtype=np.int64)
        kind = _BRICK_KINDS.get(int(b.shape[1])) if b.ndim == 2 and len(b) else None
        if kind:
            blocks.setdefault(kind, []).append(b)
    if not blocks:
        return None
    from meshpipeline.engines.solid_shape import _QUADS
    cells = {k: np.concatenate(v) for k, v in blocks.items()}
    owner: dict[tuple, int] = {}
    for kind, conn in cells.items():
        tag = 0 if kind == "CHEXA" else 1
        for f in _QUADS[kind]:
            q = np.sort(conn[:, list(f)], axis=1)
            for i, row in enumerate(q.tolist()):
                owner[tuple(row)] = tag * 10**9 + i
    return cells, owner


def _brick_rows(P: np.ndarray, cells: Mapping[str, np.ndarray], which: Mapping[str, np.ndarray]) -> dict:
    """The result's own brick rows (engines/solid_shape.measure) on these bricks: per measure the worst, how many are
    past the limit, the limit and its direction, the bricks measured."""
    from meshpipeline.engines.solid_shape import LIMITS, measure
    blocks = [SimpleNamespace(kind=k, body="here", conn=cells[k][np.unique(ix)] + 1)
              for k, ix in which.items() if len(ix)]
    if not blocks:
        return {}
    got = measure(SimpleNamespace(nodes=P, blocks=blocks))
    labels = {k: lab for k, lab, *_rest in LIMITS}
    out = {}
    for key, f in (got.get("figures") or {}).items():
        out[key] = {"label": labels.get(key, key), "worst": _r(f["worst"]), "op": f["op"], "limit": _r(f["limit"]),
                    "past_limit": int(f.get("past") or 0)}
    if out:
        out["_bricks"] = {"measured": int(got.get("elements") or sum(len(b.conn) for b in blocks)),
                          "folded_or_flat": int(got.get("invalid") or 0)}
    return out


def _mids(workspace: Any) -> dict[str, dict]:
    """A shell's mid-faces (cad/midsurface's shell.json): id -> {body, the CAD faces it is the middle of, thickness}."""
    try:
        rec = json.loads((Path(workspace) / "shell.json").read_text())
    except (OSError, ValueError, TypeError):
        return {}
    out: dict[str, dict] = {}
    for m in rec.get("mids") or () if isinstance(rec, Mapping) else ():
        if isinstance(m, Mapping) and m.get("id"):
            row: dict[str, Any] = {"body": str(m.get("body") or "")}
            if m.get("faces"):
                row["faces"] = [str(f) for f in m["faces"]][:12]
            if isinstance(m.get("thickness_mm"), (int, float)):
                row["thickness_mm"] = _r(float(m["thickness_mm"]))
            out[str(m["id"])] = row
    return out


def kind_of(workspace: Any) -> str:
    """"brick" for a delivered solid of bricks and wedges (quality.json fea.shell: no plate element, solid elements),
    else "shell" (plates, with or without thick regions kept solid)."""
    try:
        shell = (json.loads((Path(workspace) / "quality.json").read_text()).get("fea") or {}).get("shell") or {}
        if int(shell.get("plate_elements") or 0) == 0 and int(shell.get("solid_elements") or 0) > 0:
            return "brick"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return "shell"


def build(mesh: Mapping | None, *, units: str, quality_fields: Mapping | None = None,
          workspace: Any = None, kind: str = "shell") -> dict | None:
    """The index of a mesh drawn as its elements (read_msh's by-face form: `points`, `patches` [(name, polygons of 3
    or 4 nodes)], `cells`). `kind`: "shell" (plates, perhaps with a kept solid) or "brick". None with no surface.
    Never raises."""
    try:
        if not mesh or not mesh.get("patches"):
            return None
        k = _TO_MM.get(str(units or "m").lower(), 1000.0)
        P = np.asarray(mesh["points"], dtype=np.float64) * k
        f = dict(quality_fields or {})
        metrics: Mapping = f["metrics"] if isinstance(f.get("metrics"), Mapping) else {}
        per_patch: Mapping = f["patches"] if isinstance(f.get("patches"), Mapping) else {}
        bricks = _bricks(mesh, P) if kind == "brick" else None
        mids = _mids(workspace) if workspace is not None and kind == "shell" else {}
        faces: dict[str, dict] = {}
        parts: dict[str, dict] = {}
        elements = 0
        for pname, polys in mesh["patches"]:
            polys = [list(p) for p in polys or () if len(p) in (3, 4)]
            if not polys:
                continue
            pname = str(pname)
            elements += len(polys)
            n, area, cen = _poly_geometry(P, polys)
            labels = regions(P, polys, n)
            parts[pname] = {"elements": len(polys), "quads": sum(1 for p in polys if len(p) == 4),
                            "trias": sum(1 for p in polys if len(p) == 3), "regions": 0}
            mid = mids.get(pname)
            if mid:
                parts[pname]["mid_face"] = mid
            ids, counts = np.unique(labels, return_counts=True)
            big = [int(i) for i, c in sorted(zip(ids, counts), key=lambda ic: -ic[1]) if c >= MIN_REGION]
            for r_no, lab in enumerate(big, start=1):
                sel = np.nonzero(labels == lab)[0]
                rp = [polys[i] for i in sel]
                e, _own = _edges(rp)
                e = np.unique(e, axis=0)
                lengths = np.linalg.norm(P[e[:, 1]] - P[e[:, 0]], axis=1)
                nodes = np.unique(np.concatenate([np.asarray(p) for p in rp]))
                a = area[sel]
                c = (cen[sel] * a[:, None]).sum(axis=0) / max(float(a.sum()), 1e-30)
                row: dict[str, Any] = {
                    "part": pname, "elements": int(len(sel)), "quads": sum(1 for p in rp if len(p) == 4),
                    "trias": sum(1 for p in rp if len(p) == 3), "edge_mm": _stats(lengths),
                    "area_mm2": _r(a.sum(), 3), "centre_mm": [_r(v, 3) for v in c],
                    "box_mm": [[_r(v, 3) for v in P[nodes].min(axis=0)], [_r(v, 3) for v in P[nodes].max(axis=0)]]}
                nn = n[sel]
                mean_n = nn.mean(axis=0)
                if float(np.linalg.norm(mean_n)) > 0.98:          # a flat region: which way it faces
                    row["normal"] = [_r(v, 3) for v in mean_n / np.linalg.norm(mean_n)]
                rad = _round(P[nodes], nn)
                med = float(np.median(lengths)) if len(lengths) else 0.0
                if rad and med > 0:
                    # the FEA checks' own count round a hole or fillet: a quarter turn of the radius over the size
                    q = math.pi / 2.0 * rad / med
                    row.update({"radius_mm": _r(rad), "per_quarter_turn": _r(q, 2),
                                "elements_around": _r(4.0 * q, 1)})
                quality = _quality_of(metrics, per_patch.get(pname), sel)
                if quality:
                    row["quality"] = quality
                if mid and "thickness_mm" in mid:
                    row["thickness_mm"] = mid["thickness_mm"]
                if bricks:
                    cells, owner = bricks
                    which: dict[str, list[int]] = {}
                    for p in rp:
                        if len(p) == 4:
                            o = owner.get(tuple(sorted(int(v) for v in p)))
                            if o is not None:
                                which.setdefault("CHEXA" if o < 10**9 else "CPENTA", []).append(o % 10**9)
                    got = _brick_rows(P, cells, {kk: np.asarray(v, dtype=np.int64) for kk, v in which.items()})
                    if got:
                        row["bricks_measured"] = got.pop("_bricks")
                        row["bricks"] = got
                name = pname if len(big) == 1 else f"{pname}_R{r_no}"
                faces[name] = row
                parts[pname]["regions"] += 1
                if len(faces) >= MAX_REGIONS:
                    break
            if len(faces) >= MAX_REGIONS:
                break
        if not faces:
            return None
        out: dict[str, Any] = {"version": VERSION, "rule": RULE, "unit": "mm", "kind": kind, "faces": faces,
                               "parts": parts, "elements": elements,
                               "places_are": "smooth regions of the drawn surface (split at edges turning more than "
                                             f"{FEATURE_DEG:g} degrees); a pick is matched to one by where it is"}
        if mids:
            out["mid_faces"] = mids
        if bricks:
            cells, _owner = bricks
            whole = _brick_rows(P, cells, {kk: np.arange(len(v)) for kk, v in cells.items()})
            if whole:
                out["bricks_measured"] = whole.pop("_bricks")
                out["bricks"] = whole
        logger.info("place index (%s): %d regions over %d parts (%s)", kind, len(faces), len(parts), RULE)
        return out
    except Exception as exc:  # noqa: BLE001 - the delivery never waits on it
        logger.warning("place index (%s): not built (%s: %s)", kind, type(exc).__name__, str(exc)[:200])
        return None


def _poly_geometry(P: np.ndarray, polys: list[list[int]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per polygon in its own order: unit normal, area, centre."""
    n = np.zeros((len(polys), 3))
    area = np.zeros(len(polys))
    cen = np.zeros((len(polys), 3))
    for size in (3, 4):
        idx = np.asarray([i for i, p in enumerate(polys) if len(p) == size], dtype=np.int64)
        if not len(idx):
            continue
        x = P[np.asarray([polys[i] for i in idx], dtype=np.int64)]
        v = (0.5 * np.cross(x[:, 2] - x[:, 0], x[:, 3] - x[:, 1]) if size == 4
             else 0.5 * np.cross(x[:, 1] - x[:, 0], x[:, 2] - x[:, 0]))
        a = np.linalg.norm(v, axis=1)
        n[idx] = v / np.where(a > 0, a, 1.0)[:, None]
        area[idx] = a
        cen[idx] = x.mean(axis=1)
    return n, area, cen


__all__ = ["FEATURE_DEG", "MAX_REGIONS", "build", "regions"]
