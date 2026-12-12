# Responsibility: CHAT-llm13 2b - a close-up picture of a delivered mesh at one place, drawn from the stored viewer
# surface: the element edges there seen straight on, the place ringed, a scale bar, the CAD's own sharp edges over it
# when the part's skin is given, and the same view further out beside it so it is plain where on the part it is.
# Owns: reading the viewer payload's patches (triangles, polygons, polyMesh faces alike), the window round the place,
# the camera (down the faces' mean normal there), the two-panel PNG.
# Boundaries: pure - numpy and offscreen matplotlib over a payload it is handed; it reads no store and calls no model.
# A picture it cannot make is None, never raised.
# Collaborates with: application/mesh_closeup (the place, the look, the cache).
"""THE MESH AT A PLACE, AS A PICTURE.

Two panels, one PNG: left, the close-up (the faces whose middle lies inside a cube of `half_mm` round the place); right,
the same camera four times further out. Dark lines are element edges; a red ring marks the place; dark red lines are
the CAD's sharp edges where the part's skin (geometry_check's skin.json, its `edges` block) is given and lies in the
mesh's frame. Faces are drawn back to front, shaded by how square-on they face the camera; none is culled, because a
flow mesh's wall faces point into the part.
"""
from __future__ import annotations

import base64
import io
import logging
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "CHAT-llm13"
PANEL_PX = 560
#: the most faces drawn in one panel (the nearest kept)
MAX_FACES = 9000
CONTEXT_FACTOR = 4.0
EDGE = "#1b1f24"
CAD_EDGE = "#9b1c1c"
RING = "#e0262b"


def _scale(units: str) -> float:
    """The payload's length unit in mm."""
    return {"m": 1000.0, "mm": 1.0, "cm": 10.0, "in": 25.4, "um": 1e-3}.get(str(units or "m").lower(), 1000.0)


def faces_mm(surface: Mapping) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[np.ndarray]] | None:
    """Every drawn face of the payload in mm: (centres (F,3), unit normals (F,3), areas (F,), corner lists). None with
    no drawable patch."""
    k = _scale(str(surface.get("mesh_units") or "m"))
    polys_all: list[np.ndarray] = []
    for p in surface.get("patches") or ():
        if not isinstance(p, Mapping):
            continue
        try:
            if p.get("points_b64") and p.get("polys_b64"):
                pts = np.frombuffer(base64.b64decode(p["points_b64"]), dtype="<f4").reshape(-1, 3).astype(float) * k
                rec = np.frombuffer(base64.b64decode(p["polys_b64"]), dtype="<u4").astype(np.int64)
                if len(rec) and len(rec) % 4 == 0 and np.all(rec[::4] == 3):
                    tri = rec.reshape(-1, 4)[:, 1:]
                    polys_all.extend(pts[tri])
                    continue
                i = 0
                while i < len(rec):
                    n = int(rec[i])
                    polys_all.append(pts[rec[i + 1:i + 1 + n]])
                    i += n + 1
            elif p.get("positions_b64"):
                pos = np.frombuffer(base64.b64decode(p["positions_b64"]), dtype="<f4").astype(float) * k
                if len(pos) % 9 == 0:
                    polys_all.extend(pos.reshape(-1, 3, 3))
        except (ValueError, TypeError, IndexError):
            continue
    if not polys_all:
        return None
    cen = np.array([q.mean(axis=0) for q in polys_all])
    nrm = np.zeros_like(cen)
    for i, q in enumerate(polys_all):
        a = np.zeros(3)
        for j in range(1, len(q) - 1):
            a += 0.5 * np.cross(q[j] - q[0], q[j + 1] - q[0])
        nrm[i] = a
    area = np.linalg.norm(nrm, axis=1)
    nrm = nrm / np.where(area > 0, area, 1.0)[:, None]
    return cen, nrm, area, polys_all


def view_normal(cen: np.ndarray, nrm: np.ndarray, area: np.ndarray, at: np.ndarray, half: float,
                hint: Sequence[float] | None = None) -> np.ndarray:
    """The camera's direction at the place: the faces' area-weighted mean normal near it (signs made to agree), else
    the hint (a pick's own normal), else out from the part's middle."""
    near = np.flatnonzero(np.max(np.abs(cen - at), axis=1) <= half * 0.5)
    if len(near):
        ref = nrm[near[np.argmax(area[near])]]
        s = np.sign(nrm[near] @ ref)
        s[s == 0] = 1.0
        m = (nrm[near] * (area[near] * s)[:, None]).sum(axis=0)
        if np.linalg.norm(m) > 0.3 * float(area[near].sum()):
            return m / np.linalg.norm(m)
    if hint is not None and len(hint) == 3 and np.linalg.norm(np.asarray(hint, float)) > 0:
        h = np.asarray(hint, float)
        return h / np.linalg.norm(h)
    out = at - cen.mean(axis=0)
    return out / np.linalg.norm(out) if np.linalg.norm(out) > 0 else np.array([0.0, 0.0, 1.0])


def _basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    up = np.array([0.0, 0.0, 1.0]) if abs(n[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(up, n)
    u /= np.linalg.norm(u)
    return u, np.cross(n, u)


def _cad_segments(skin: Mapping | None, k: float) -> np.ndarray:
    """The skin's sharp edges as segments (S, 2, 3) in mm; empty with none."""
    e = (skin or {}).get("edges") if isinstance(skin, Mapping) else None
    if not isinstance(e, Mapping) or not e.get("points_b64") or not e.get("lines_b64"):
        return np.zeros((0, 2, 3))
    try:
        pts = np.frombuffer(base64.b64decode(e["points_b64"]), dtype="<f4").reshape(-1, 3).astype(float) * k
        raw = base64.b64decode(e["lines_b64"])
        lines = np.frombuffer(raw, dtype="<u4").astype(np.int64)
        if len(lines) % 3 == 0 and len(lines) and np.all(lines[::3] == 2):
            ab = lines.reshape(-1, 3)[:, 1:]
        elif len(lines) % 2 == 0:
            ab = lines.reshape(-1, 2)
        else:
            return np.zeros((0, 2, 3))
        return pts[ab]
    except (ValueError, TypeError, IndexError):
        return np.zeros((0, 2, 3))


def _panel(ax, faces, at, n, u, v, half: float, segs: np.ndarray, *, ring_mm: float, title: str) -> int:
    from matplotlib.collections import LineCollection, PolyCollection
    cen, _nrm, _area, polys = faces
    d = cen - at
    sel = np.flatnonzero(np.max(np.abs(d), axis=1) <= half)
    if len(sel) > MAX_FACES:
        sel = sel[np.argsort(np.linalg.norm(d[sel], axis=1))[:MAX_FACES]]
    depth = d[sel] @ n
    order = sel[np.argsort(depth)]
    verts = [np.stack([(polys[i] - at) @ u, (polys[i] - at) @ v], axis=1) for i in order]
    shade = 0.55 + 0.4 * np.abs(faces[1][order] @ n)
    colours = np.clip(np.stack([shade * 0.86, shade * 0.89, shade * 0.93, np.ones_like(shade)], axis=1), 0, 1)
    lw = 0.45 if len(order) < 2500 else 0.25
    ax.add_collection(PolyCollection(verts, facecolors=colours, edgecolors=EDGE, linewidths=lw))
    if len(segs):
        m = segs.mean(axis=1) - at
        keep = np.max(np.abs(m), axis=1) <= half
        if keep.any():
            s = segs[keep] - at
            ax.add_collection(LineCollection(np.stack([s @ u, s @ v], axis=2), colors=CAD_EDGE, linewidths=1.3))
    from matplotlib.patches import Circle
    ax.add_patch(Circle((0, 0), max(ring_mm, half * 0.04), fill=False, edgecolor=RING, linewidth=2.0))
    ax.set_xlim(-half, half)
    ax.set_ylim(-half, half)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    bar = _nice(half * 0.4)
    ax.plot([-half * 0.92, -half * 0.92 + bar], [-half * 0.9] * 2, color="black", linewidth=3)
    ax.text(-half * 0.92, -half * 0.84, f"{bar:g} mm", fontsize=9)
    ax.set_title(title, fontsize=10)
    return len(order)


def _nice(x: float) -> float:
    if x <= 0:
        return 1.0
    p = 10 ** np.floor(np.log10(x))
    for m in (5, 2, 1):
        if m * p <= x:
            return float(m * p)
    return float(p)


def picture(surface: Mapping, at_mm: Sequence[float], half_mm: float, *, skin: Mapping | None = None,
            normal_hint: Sequence[float] | None = None, ring_mm: float = 0.0,
            faces: Any = None) -> tuple[bytes, dict] | None:
    """(PNG, what was drawn) for the place, or None when nothing of the mesh is there. `faces` = faces_mm(surface)
    when the caller has it already. Never raises."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        f = faces if faces is not None else faces_mm(surface)
        if f is None:
            return None
        at = np.asarray([float(x) for x in at_mm[:3]])
        half = float(half_mm)
        if not np.isfinite(at).all() or half <= 0:
            return None
        n = view_normal(f[0], f[1], f[2], at, half, normal_hint)
        u, v = _basis(n)
        segs = _cad_segments(skin, _scale(str((skin or {}).get("mesh_units") or "m"))) if skin else np.zeros((0, 2, 3))
        fig, axes = plt.subplots(1, 2, figsize=(2 * PANEL_PX / 100, PANEL_PX / 100), dpi=100)
        drawn = _panel(axes[0], f, at, n, u, v, half, segs, ring_mm=ring_mm,
                       title=f"close up ({_mm(2 * half)} mm across)")
        if drawn == 0:
            plt.close(fig)
            return None
        wide = _panel(axes[1], f, at, n, u, v, half * CONTEXT_FACTOR, segs, ring_mm=half,
                      title=f"where it is ({_mm(2 * half * CONTEXT_FACTOR)} mm across)")
        fig.subplots_adjust(left=0.02, right=0.98, bottom=0.02, top=0.92, wspace=0.04)
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        return buf.getvalue(), {"faces_drawn": int(drawn), "faces_drawn_wide": int(wide), "window_mm": _r(2 * half),
                                "looking_along": [_r(x) for x in (-n).tolist()], "cad_edges_drawn": bool(len(segs))}
    except Exception as exc:  # noqa: BLE001 - no picture: the numbers stand alone
        logger.info("mesh close-up: no picture (%s: %s)", type(exc).__name__, str(exc)[:160])
        return None


def _r(x: float) -> float:
    return float(f"{float(x):.4g}")


def _mm(x: float) -> str:
    """A width as a person writes it: 1,870 and 46.6 and 0.12, never 1.87e+03."""
    return f"{x:,.0f}" if x >= 100 else f"{x:.3g}"


__all__ = ["CONTEXT_FACTOR", "MAX_FACES", "RULE", "faces_mm", "picture", "view_normal"]
