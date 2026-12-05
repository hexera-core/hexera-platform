# Responsibility: WHAT THE FLOW REACHES - the parts of a wrapped wall out of the flow's reach (WALL-tmp12: closed pieces
# lying wholly inside another), and the one width that decides reach for the wrapped external wall.
# Owns: enclosed_pieces / nested_pieces, drop_enclosed and its words, sealed_width_mm.
# Boundaries: closed triangle surfaces in millimetres; reads the wrap stage's record; no meshing.
# Collaborates with: cad/alpha_wrap/gate.py (its checks count nested pieces), cad/alpha_wrap/stage.py (drops them
# after the gate), cad/alpha_wrap/direct.py; engines/bodyfit/bodyfit_mesh._ray_parity.
"""WHAT THE FLOW REACHES, FOR A WRAPPED EXTERNAL WALL.

WALL-tmp12: a closed piece of the wall lying wholly inside another (an enclosed void of the body, or a part sealed inside
it - a piece facing inward is such a void) is out of the flow's reach: left out of the wall, the outer wall kept, said.

THE SEAM FOR "INSIDE REACHED ONLY THROUGH OPENINGS UNDER N mm" (written beside this by the hex core fill's owner, to be
joined here): the wrap already decides reach - an opening narrower than its sealed width (2 x the wrap size, the stage's
record "sealed_gap_mm") is closed over, and the inside behind it is not part of the flow. Any rule that leaves an inside
unmeshed because it reaches the outside only through narrow openings takes N from sealed_width_mm(), so the wall and the
fill never disagree about what the flow reaches; its words go beside enclosed_words().
"""
from __future__ import annotations

from collections.abc import Mapping

import numpy as np

#: WALL-tmp12: for flow round a part, a closed piece of the wall lying wholly inside another is out of the flow's reach:
#: it is left out of the wall, the outer wall kept, and said. Before, two such pieces refused the whole wall (the owner's
#: hull, lab 4 Dec: hex core stepped aside after 14 minutes and the next mesher lost the ducted propellers and the
#: strake).
RULE_ENCLOSED = "WALL-tmp12"


def nested_pieces(V: np.ndarray, F: np.ndarray, lab: np.ndarray) -> int:
    """How many pieces lie inside another piece (one point of each tested by ray parity against each other piece)."""
    return len(enclosed_pieces(V, F, lab))


def enclosed_pieces(V: np.ndarray, F: np.ndarray, lab: np.ndarray) -> list[int]:
    """The pieces (labels of `lab`, one per triangle) that lie inside another piece."""
    from meshpipeline.engines.bodyfit.bodyfit_mesh import _ray_parity
    k = int(lab.max()) + 1 if len(lab) else 0
    if k < 2:
        return []
    tris = [np.asarray(V, float)[np.asarray(F)[lab == i]] for i in range(k)]
    lo = [t.reshape(-1, 3).min(axis=0) for t in tris]
    hi = [t.reshape(-1, 3).max(axis=0) for t in tris]
    out = []
    for i in range(k):
        p = tris[i][0].mean(axis=0)
        for j in range(k):
            if j != i and np.all(p >= lo[j]) and np.all(p <= hi[j]) and _ray_parity(p, tris[j]):
                out.append(i)
                break
    return out


def drop_enclosed(V: np.ndarray, F: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """(points, triangles, kept: bool per input triangle, record) with every piece that lies inside another left out
    (the points compacted)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import pieces, volumes
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    lab = pieces(F, len(V))
    vol = volumes(V, F, lab)
    inside = enclosed_pieces(V, F, lab)
    kept = ~np.isin(lab, np.asarray(inside, np.int64))
    a = 0.5 * np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1)
    rec = {"rule": RULE_ENCLOSED, "pieces_left_out": int(len(inside)),
           "facing_inward": int(sum(1 for i in inside if vol[i] <= 0)),
           "area_share": round(float(a[~kept].sum() / max(float(a.sum()), 1e-300)), 6),
           "volume_mm3": round(float(np.abs(vol[inside]).sum()) if inside else 0.0, 3)}
    if not inside:
        return V, F, kept, rec
    used = np.unique(F[kept].ravel())
    remap = np.full(len(V), -1, np.int64)
    remap[used] = np.arange(len(used))
    return V[used], remap[F[kept]], kept, rec


def enclosed_words(rec: dict) -> str:
    """WALL-tmp12 in plain words."""
    n = int((rec or {}).get("pieces_left_out") or 0)
    if not n:
        return ""
    return (f"{n} enclosed piece{'s' if n != 1 else ''} inside the body {'were' if n != 1 else 'was'} left out of the "
            f"wall; the flow cannot reach {'them' if n != 1 else 'it'}.")


def sealed_width_mm(wrap_rec: Mapping | None) -> float | None:
    """The width (mm) under which an opening does not let the flow in, for a wrapped wall: the wrap's sealed gap (the
    stage record's "sealed_gap_mm", 2 x the wrap size; the smallest-gap step's when it held finer). None when the wall
    was not wrapped. The one N for every 'reached only through openings under N mm' rule."""
    if not isinstance(wrap_rec, Mapping):
        return None
    g = wrap_rec.get("gap")
    gap: Mapping = g if isinstance(g, Mapping) else {}
    for v in (gap.get("sealed_gap_mm"), wrap_rec.get("sealed_gap_mm")):
        if v is not None and float(v) > 0:
            return float(v)
    return None


__all__ = ["RULE_ENCLOSED", "drop_enclosed", "enclosed_pieces", "enclosed_words", "nested_pieces", "sealed_width_mm"]
