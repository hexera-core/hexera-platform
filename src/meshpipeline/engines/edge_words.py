# Responsibility: ENG-tmp2 - "fine at the leading and trailing edges", "finer at the edges", "refine the nose", "fine at
# the tips": which words of a place in the notes name the body's EDGES, and whether such edges are on this part,
# measured on its wall triangles (sharp edges and tight-curvature strips, which side of the flow they face).
# Owns: the words (EDGE_PLACE), the factor an edge ask makes the automatic edge cell (EDGE_ASK_SCALE) and the
# resolution record.
# Boundaries: words and triangles only - no engine, no file, no model call. The hex core plan applies it
# (engines/bodyfit/driver.py -> edge_sizing's `scale`); the engine pick reads `is_edge_place` (cfd_requirements.steer).
"""ENG-tmp2: THE EDGES THE USER NAMES ARE THE PART'S SHARP EDGES AND TIGHT CURVES.

Words: a place is an edge place when it names edges ("edge(s)", "leading edge", "trailing edge", "sharp edges"), the
nose, or the tips - and nothing else (no face, no part name around it).

On the part (the staged wall triangles, metres):
  - edges / tips       = every sharp edge (the two faces turn by more than edge_sizing.SHARP_DEG) and every tight-
                         curvature strip (a curvature cell under TIGHT_SHARE of the body's size);
  - leading edge, nose = the tight-curvature strip facing the flow (its normal against the flow by over FACING);
  - trailing edge      = the sharp edges, or the tight strip, facing downstream.
An edge place is RESOLVED when what it names measures some length (sharp edges) or area (strips) on the part.

The setting: the automatic edge cell (edge_sizing.edge_size) and the curvature cell are made EDGE_ASK_SCALE of what
they were (half), or the size the user typed, never under the plan's floor. A place not resolved on the part changes
nothing and is said not applied, with the next best.
"""
from __future__ import annotations

import math
import re

import numpy as np

RULE = "ENG-tmp2"
#: the edge and curvature cells an edge ask makes, against the automatic ones (FEA's "finer at the edges": half)
EDGE_ASK_SCALE = 0.5
#: a curvature strip is tight when its curvature cell is under this share of the body's size
TIGHT_SHARE = 0.01
#: a strip or edge faces the flow (or away from it) when its normal's component along the flow is over this
FACING = 0.3

_EDGE_PLACE = re.compile(
    r"^(?:(?:at|on|along|around|near|for|of)\s+)?(?:the\s+|all\s+(?:the\s+)?|its\s+|every\s+)?"
    r"(?P<what>(?:(?:leading|trailing|sharp|front|rear|back|outer)\s+)?edges?"
    r"(?:\s+(?:and|&|,)\s+(?:the\s+)?(?:(?:leading|trailing|sharp|front|rear|back|outer)\s+)?edges?)*"
    r"|(?:leading|trailing)\s+(?:and|&)\s+(?:leading|trailing)\s+edges?"
    r"|nose|tips?|wing\s*tips?|corners?)$", re.I)


def edge_kinds(where: str) -> set[str]:
    """The edges a place's words name - a subset of {"leading", "trailing", "edges", "tips"} - or an empty set when
    the words name something else."""
    w = " ".join(re.sub(r"[_\-]+", " ", str(where or "")).casefold().split())
    m = _EDGE_PLACE.match(w)
    if not m:
        return set()
    what = m.group("what")
    kinds = set()
    if "leading" in what or "front" in what or what == "nose":
        kinds.add("leading")
    if "trailing" in what or "rear" in what or "back" in what:
        kinds.add("trailing")
    if "tip" in what:
        kinds.add("tips")
    if not kinds:
        kinds.add("edges")
    return kinds


def is_edge_place(where: str) -> bool:
    return bool(edge_kinds(where))


def resolve(where: str, tris, *, flow_axis: int = 0, flow_sign: int = 1) -> dict:
    """ENG-tmp2 on the part's wall triangles (k, 3, 3): {"kinds", "resolved", "sharp_m" (the sharp edges named),
    "strip_m2" (the tight strips named), "words" (what was found, plain)}."""
    kinds = edge_kinds(where)
    out = {"rule": RULE, "kinds": sorted(kinds), "resolved": False, "sharp_m": 0.0, "strip_m2": 0.0, "words": ""}
    if not kinds:
        return out
    t = np.asarray(tris, float).reshape(-1, 3, 3)
    if not len(t):
        return out
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    from meshpipeline.engines.bodyfit.edge_sizing import SHARP_DEG, _consistent_normals, curve_sizes
    diag = float(np.linalg.norm(np.ptp(t.reshape(-1, 3), axis=0)))
    V, F = weld(t, tol=1e-9 * max(diag, 1e-300))
    if not len(F):
        return out
    flow = np.zeros(3)
    flow[int(flow_axis)] = 1.0 if int(flow_sign) >= 0 else -1.0
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n = n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    # outward normals: the skin's own orientation is unknown, so each normal is turned to point away from the centre
    c = t.reshape(-1, 3).mean(axis=0)
    away = np.einsum("ij,ij->i", V[F].mean(axis=1) - c, n)
    n = np.where(away[:, None] < 0, -n, n)
    E, pairs, ang = _consistent_normals(V, F)
    sharp = ang > SHARP_DEG
    elen = np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1)
    # which way an edge faces: the direction of its two faces' normals summed (a thin trailing edge's two normals
    # nearly cancel, so the sum is made a unit before it is read)
    nsum = n[pairs[:, 0]] + n[pairs[:, 1]]
    edir = (nsum / np.maximum(np.linalg.norm(nsum, axis=1), 1e-300)[:, None]) @ flow
    cs = curve_sizes(t)
    area = cs["area"]
    tight = cs["size"] < TIGHT_SHARE * diag
    face = n @ flow
    sharp_m = 0.0
    strip = 0.0
    found = []
    if kinds & {"edges", "tips"}:
        sharp_m += float(elen[sharp].sum())
        strip += float(area[tight].sum()) if len(area) == len(tight) else 0.0
    if "leading" in kinds:
        lead = tight & (face < -FACING) if len(face) == len(tight) else np.zeros(0, bool)
        a = float(area[lead].sum()) if lead.size else 0.0
        strip += a
        found.append(f"the leading edge ({a * 1e6:.4g} mm2 of tight curve facing the flow)" if a > 0 else "")
    if "trailing" in kinds:
        tr = sharp & (edir > FACING)
        L = float(elen[tr].sum())
        sharp_m += L
        a = 0.0
        if L == 0.0 and len(face) == len(tight):
            a = float(area[tight & (face > FACING)].sum())
            strip += a
        found.append(f"the trailing edge ({L * 1e3:.4g} mm of sharp edge facing downstream)" if L > 0 else
                     (f"the trailing edge ({a * 1e6:.4g} mm2 of tight curve facing downstream)" if a > 0 else ""))
    if kinds & {"edges", "tips"}:
        found.append(f"the sharp edges ({float(elen[sharp].sum()) * 1e3:.4g} mm) and tight curves")
    out.update(sharp_m=round(sharp_m, 6), strip_m2=round(strip, 9), resolved=bool(sharp_m > 0 or strip > 0),
               words="; ".join(f for f in found if f))
    if "leading" in kinds and "trailing" in kinds:
        # both named: resolved only when both are found
        lead_found = any(f.startswith("the leading") for f in found if f)
        trail_found = any(f.startswith("the trailing") for f in found if f)
        out["resolved"] = bool(lead_found and trail_found)
        out["partly"] = bool(lead_found or trail_found) and not out["resolved"]
    return out


def edge_cell_scale(typed_m: float | None, auto_edge_m: float) -> float:
    """The factor on the automatic edge cell: the size typed over the automatic one (held to (0, 1]), else
    EDGE_ASK_SCALE."""
    if typed_m is not None and auto_edge_m > 0 and math.isfinite(float(typed_m)) and float(typed_m) > 0:
        return float(min(1.0, float(typed_m) / float(auto_edge_m)))
    return EDGE_ASK_SCALE


__all__ = ["EDGE_ASK_SCALE", "RULE", "edge_cell_scale", "edge_kinds", "is_edge_place", "resolve"]
