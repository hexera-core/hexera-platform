# Responsibility: The measured element size of a built mesh anywhere the engineer or the checker asks: on a part, face or edge, inside a region, or at points; with the mesh's counts, kinds and quality.
# Boundaries: reads what a route's build wrote (mesh_facts.json + .npz); measures, never judges.
# Collaborates with: engineer/gmsh_facts.py (writes them), engineer/tools.py, engineer/acceptance.py.
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np


def _stats(v: np.ndarray) -> dict[str, Any]:
    if not len(v):
        return {"count": 0}
    r = lambda x: float(f"{float(x):.4g}")      # noqa: E731
    return {"count": int(len(v)), "median": r(np.median(v)), "mean": r(v.mean()), "min": r(v.min()),
            "max": r(v.max()), "p10": r(np.percentile(v, 10)), "p90": r(np.percentile(v, 90))}


class MeshFacts:
    def __init__(self, facts_json: str | Path, arrays: str | Path | None = None):
        self.path = Path(facts_json)
        self.facts: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        a = np.load(Path(arrays) if arrays else self.path.with_suffix(".npz"))
        self.C, self.H, self.O = a["C"], a["H"], a["O"]
        self.MX = a["MX"] if "MX" in a else np.zeros((0, 3))
        self.MT = a["MT"] if "MT" in a else np.zeros((0, 3), dtype=np.int64)
        self.MF = a["MF"] if "MF" in a else np.zeros(0, dtype=np.int64)
        # a CFD mesh's cells in the air: centres and cube-equivalent sizes (mm), when the route measured them
        self.VC = a["VC"] if "VC" in a else None
        self.VH = a["VH"] if "VH" in a else None

    def summary(self) -> dict[str, Any]:
        f = self.facts
        out = {"elements": f.get("elements"), "nodes": f.get("nodes"), "kinds": f.get("kinds"),
               "quality": f.get("quality"), "order": f.get("order"), "size_everywhere_mm": _stats(self.H)}
        for key in ("layers", "engine", "cfd", "air", "layer_groups", "limits", "downloads", "shape", "through_wall",
                    "joints"):
            if key in f:
                out[key] = f[key]
        return out

    def size_of(self, ref: Any) -> dict[str, Any]:
        """The measured element size (mean edge length per element, mm) on one place."""
        if isinstance(ref, dict):
            return self._region(ref)
        s = str(ref)
        if s == "all":
            return _stats(self.H)
        for key in ("parts", "faces", "edges"):
            got = self.facts.get(key, {}).get(s)
            if got is not None:
                return dict(got)
        return {"count": 0, "note": f"{s} is not in this mesh"}

    def _region(self, ref: dict[str, Any]) -> dict[str, Any]:
        # a CFD mesh's cells in the air (cube-equivalent sizes) when the route measured them, else the wall's
        C, H = (self.VC, self.VH) if getattr(self, "VC", None) is not None and len(self.VC) else (self.C, self.H)
        return _stats(H[self._inside(ref, C)]) if len(C) else {"count": 0}

    def _inside(self, ref: dict[str, Any], C: np.ndarray) -> np.ndarray:
        return inside_region(ref, C)

    def at_points(self, points: list[list[float]], k: int = 8) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in points:
            if not len(self.C):
                out.append({"point_mm": p, "size_mm": None})
                continue
            d = np.linalg.norm(self.C - np.asarray(p, float), axis=1)
            idx = np.argsort(d)[:k]
            out.append({"point_mm": [round(float(v), 4) for v in p],
                        "size_mm": float(f"{float(np.median(self.H[idx])):.4g}"),
                        "nearest_element_mm": float(f"{float(d[idx[0]]):.4g}")})
        return out


def inside_region(ref: dict[str, Any], C: np.ndarray, nearest: bool = True) -> np.ndarray:
    """Which centres C (mm) lie inside a region: a box, a sphere, a point with radius_mm, a cylinder or a cone.
    A region holding none takes its 8 nearest when `nearest` (a measure is never empty), else stays empty."""
    if "cone" in ref:
        c = np.asarray([float(v) for v in ref["cone"]])
        a, b, r1, r2 = c[:3], c[3:6], c[6], c[7]
        ax = b - a
        t = ((C - a) @ ax) / max(float(ax @ ax), 1e-30)
        r = r1 + (r2 - r1) * np.clip(t, 0.0, 1.0)
        inside = (t >= 0) & (t <= 1) & (np.linalg.norm(C - a - np.outer(t, ax), axis=1) <= r)
        if nearest and not inside.any():
            inside[np.argsort(np.linalg.norm(C - (a + b) / 2, axis=1))[:8]] = True
        return inside
    if "cylinder" in ref:
        c = np.asarray([float(v) for v in ref["cylinder"]])
        a, b, r = c[:3], c[3:6], c[6]
        ax = b - a
        t = np.clip(((C - a) @ ax) / max(float(ax @ ax), 1e-30), -1.0, 2.0)
        inside = (t >= 0) & (t <= 1) & (np.linalg.norm(C - a - np.outer(t, ax), axis=1) <= r)
        if nearest and not inside.any():
            inside[np.argsort(np.linalg.norm(C - (a + b) / 2, axis=1))[:8]] = True
        return inside
    if "box" in ref:
        x0, y0, z0, x1, y1, z1 = (float(v) for v in ref["box"])
        lo = np.array([min(x0, x1), min(y0, y1), min(z0, z1)])
        hi = np.array([max(x0, x1), max(y0, y1), max(z0, z1)])
        inside = np.all((C >= lo) & (C <= hi), axis=1)
    else:
        if "sphere" in ref:
            x, y, z, r = (float(v) for v in ref["sphere"])
        else:
            (x, y, z), r = (float(v) for v in ref["point"]), float(ref.get("radius_mm") or 0.0)
        inside = np.linalg.norm(C - np.array([x, y, z]), axis=1) <= r
        if nearest and not inside.any() and len(C):
            inside = np.zeros(len(C), dtype=bool)
            inside[np.argsort(np.linalg.norm(C - np.array([x, y, z]), axis=1))[:8]] = True
    return inside
