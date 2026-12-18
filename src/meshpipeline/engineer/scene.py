# Responsibility: The part as the engineer sees it: numbered parts (P), faces (F) and edges (E) with what each is and how big, where each sits on the USER'S screen, and what a pick points at.
# Boundaries: facts only, read from what a route's child wrote (scene.json + scene.npz). It never reads the user's
#             words: "left", "top" and "that block" are the model's to resolve from these numbers.
# Collaborates with: engineer/gmsh_facts.py (writes the facts), engineer/tools.py (LOOK), engineer/pictures.py.
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def view_basis(camera: dict[str, Any] | None, box: list[float]) -> dict[str, Any]:
    """The camera as right / up / forward directions. A user camera is {"eye", "target", "up"} in mm; without one,
    an isometric view from the front-right-top (z up) of the part."""
    lo, hi = np.asarray(box[:3], float), np.asarray(box[3:], float)
    centre = (lo + hi) / 2
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    if camera and camera.get("eye") is not None and camera.get("target") is not None:
        eye, target = np.asarray(camera["eye"], float), np.asarray(camera["target"], float)
        up = np.asarray(camera.get("up") or [0, 0, 1], float)
        source = "the user's camera"
    else:
        target = centre
        eye = centre + np.array([1.0, -1.0, 0.8]) * diag
        up = np.array([0.0, 0.0, 1.0])
        source = "a default view from the front right, z up"
    fwd = _unit(target - eye)
    right = _unit(np.cross(fwd, up))
    if float(np.linalg.norm(right)) == 0:
        right = _unit(np.cross(fwd, np.array([0.0, 1.0, 0.0])))
    true_up = np.cross(right, fwd)
    return {"eye": eye, "target": target, "forward": fwd, "right": right, "up": true_up, "source": source,
            "diag": diag}


#: the named views a picture may ask for besides the user's own camera
NAMED_VIEWS = {
    "front": ([0, -1, 0], [0, 0, 1]), "back": ([0, 1, 0], [0, 0, 1]), "left": ([-1, 0, 0], [0, 0, 1]),
    "right": ([1, 0, 0], [0, 0, 1]), "top": ([0, 0, 1], [0, 1, 0]), "bottom": ([0, 0, -1], [0, 1, 0]),
    "iso": ([1, -1, 0.8], [0, 0, 1]), "iso_back": ([-1, 1, 0.8], [0, 0, 1]),
}


def named_camera(name: str, box: list[float]) -> dict[str, Any]:
    lo, hi = np.asarray(box[:3], float), np.asarray(box[3:], float)
    centre = (lo + hi) / 2
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    d, up = NAMED_VIEWS.get(name, NAMED_VIEWS["iso"])
    return {"eye": list(centre + _unit(np.asarray(d, float)) * diag * 2), "target": list(centre), "up": up}


class Scene:
    def __init__(self, scene_json: Path):
        self.path = Path(scene_json)
        self.facts: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        arrays = np.load(self.path.with_suffix(".npz"))
        self.X, self.T, self.F = arrays["X"], arrays["T"], arrays["F"]
        self.L, self.Lc = arrays["L"], arrays["Lc"]
        self.by_id: dict[str, dict[str, Any]] = {}
        for key in ("parts", "faces", "edges"):
            for row in self.facts[key]:
                self.by_id[row["id"]] = row

    @property
    def box(self) -> list[float]:
        return list(self.facts["box_mm"])

    @property
    def diag(self) -> float:
        return float(self.facts["diag_mm"])

    def exists(self, ref: str) -> bool:
        return ref == "all" or ref in self.by_id

    # -- where things are on the user's screen --------------------------------------------------------------------
    def on_screen(self, point: list[float], basis: dict[str, Any]) -> dict[str, float]:
        """Where a point sits in the picture the camera makes: x -1 left edge .. +1 right edge, y -1 bottom .. +1
        top, depth 0 nearest .. 1 farthest point of the part."""
        p = np.asarray(point, float)
        half = basis["diag"] / 2
        rel = p - basis["target"]
        lo, hi = np.asarray(self.box[:3]), np.asarray(self.box[3:])
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        depths = (corners - basis["eye"]) @ basis["forward"]
        d = float((p - basis["eye"]) @ basis["forward"])
        span = float(depths.max() - depths.min()) or 1.0
        return {"x": round(float(rel @ basis["right"]) / half, 3), "y": round(float(rel @ basis["up"]) / half, 3),
                "depth": round((d - float(depths.min())) / span, 3)}

    def _where(self, row: dict[str, Any]) -> list[float]:
        return row.get("centre_mm") or row.get("middle_mm") or [0, 0, 0]

    def with_screen(self, row: dict[str, Any], basis: dict[str, Any] | None) -> dict[str, Any]:
        out = {k: v for k, v in row.items() if k != "tag"}
        if basis is not None:
            out["on_screen"] = self.on_screen(self._where(row), basis)
            n = row.get("outward_normal")
            if n:
                out["faces_the_camera"] = bool(float(np.dot(n, -basis["forward"])) > 0.05)
        return out

    def parts(self, basis: dict[str, Any] | None) -> list[dict[str, Any]]:
        rows = []
        for p in self.facts["parts"]:
            b = p["box_mm"]
            row = self.with_screen(p, basis)
            row["size_mm"] = [round(b[3] - b[0], 4), round(b[4] - b[1], 4), round(b[5] - b[2], 4)]
            row["face_count"] = len(p["faces"])
            row.pop("faces", None)
            rows.append(row)
        return rows

    def faces_edges(self, refs: list[str] | None, near: dict[str, Any] | None, basis: dict[str, Any] | None,
                    want: str = "both", limit: int = 80) -> dict[str, Any]:
        """Faces and edges of the named parts/faces (a part's own; a face and its edges), or those nearest a point;
        largest first, at most `limit` of each."""
        faces, edges = [], []
        if near is not None:
            p = np.asarray(near.get("point") or [0, 0, 0], float)
            r = float(near.get("radius_mm") or self.diag / 10)
            for f in self.facts["faces"]:
                if self._dist_box(p, f["box_mm"]) <= r:
                    faces.append(f)
            for e in self.facts["edges"]:
                if self._dist_box(p, e["box_mm"]) <= r:
                    edges.append(e)
        else:
            chosen = set(refs or ["all"])
            for f in self.facts["faces"]:
                if "all" in chosen or f["id"] in chosen or chosen & set(f["parts"]):
                    faces.append(f)
            face_ids = {f["id"] for f in faces}
            for e in self.facts["edges"]:
                if "all" in chosen or e["id"] in chosen or chosen & set(e["parts"]) or face_ids & set(e["faces"]):
                    edges.append(e)
        faces.sort(key=lambda f: -float(f.get("area_mm2") or 0))
        edges.sort(key=lambda e: -float(e.get("length_mm") or 0))
        out: dict[str, Any] = {}
        if want in ("both", "faces"):
            out["faces"] = [self.with_screen(f, basis) for f in faces[:limit]]
            if len(faces) > limit:
                out["more_faces"] = len(faces) - limit
        if want in ("both", "edges"):
            out["edges"] = [self.with_screen(e, basis) for e in edges[:limit]]
            if len(edges) > limit:
                out["more_edges"] = len(edges) - limit
        return out

    @staticmethod
    def _dist_box(p: np.ndarray, b: list[float]) -> float:
        lo, hi = np.asarray(b[:3]), np.asarray(b[3:])
        return float(np.linalg.norm(np.maximum(0, np.maximum(lo - p, p - hi))))

    # -- what a pick points at -----------------------------------------------------------------------------------
    def nearest(self, point: list[float]) -> dict[str, Any]:
        """The face and the edge nearest a picked point (geometry, not words)."""
        p = np.asarray(point, float)
        out: dict[str, Any] = {"point_mm": [round(float(v), 4) for v in p]}
        if len(self.T):
            c = self.X[self.T].mean(axis=1)
            i = int(np.argmin(np.linalg.norm(c - p, axis=1)))
            out["face"] = f"F{int(self.F[i])}"
        if len(self.L):
            j = int(np.argmin(np.linalg.norm(self.L - p, axis=1)))
            out["edge"] = f"E{int(self.Lc[j])}"
            out["edge_gap_mm"] = round(float(np.linalg.norm(self.L[j] - p)), 4)
        return out

    def match_face(self, sig: dict[str, Any]) -> str | None:
        """The face of this part a picked face is (geometry, not words): the console's face map gives its area and
        centre; the face with the same area (5%) nearest that centre (2% of the part's size) is it. The map's unit is
        tried as metres first, then as the part's own unit. None when no face fits."""
        try:
            area = float(sig["area_m2"])
            cen = np.asarray(sig["centroid_m"], float).reshape(3)
        except (KeyError, TypeError, ValueError):
            return None
        best: tuple[float, str] | None = None
        for k in (1000.0, 1.0, 25.4):
            for f in self.facts["faces"]:
                a = float(f.get("area_mm2") or 0.0)
                if a <= 0 or abs(a - area * k * k) > 0.05 * a:
                    continue
                d = float(np.linalg.norm(np.asarray(f.get("centre_mm") or [0, 0, 0], float) - cen * k))
                if d <= 0.02 * self.diag and (best is None or d < best[0]):
                    best = (d, str(f["id"]))
            if best is not None:
                return best[1]
        return None

    def what(self, refs: list[str]) -> list[dict[str, Any]]:
        """What each named face or edge IS, from the part's facts: its kind and its own size (a 1.5 mm radius cylinder,
        a 40 mm long line), and how thin the wall behind a face is (17 Dec, Areen: "why doesn't Opus see the squashed
        elements and fix them?" - slivers in a 1.4 mm wall beside 3 mm holes, the wall never said). The place a worst
        element is said at comes from here, never a guess (live run 1)."""
        rows = {r["id"]: r for r in [*self.facts["faces"], *self.facts["edges"]]}
        keep = ("id", "kind", "radius_mm", "area_mm2", "length_mm", "thickness_mm", "centre_mm", "middle_mm", "parts",
                "neighbours")
        return [{k: rows[r][k] for k in keep if rows[r].get(k) not in (None, [])} for r in refs or () if r in rows]

    def describe_pick(self, pick: dict[str, Any]) -> dict[str, Any]:
        if pick.get("point") is not None:
            got = self.nearest(pick["point"])
            got.update({k: v for k, v in pick.items() if k != "point"})
            return got
        if isinstance(pick.get("sig"), dict):
            got = {k: v for k, v in pick.items() if k != "sig"}
            found = self.match_face(pick["sig"])
            got["face"] = found or got.get("face")
            if not got.get("face"):
                got["not_found"] = "no face of this part has that face's area and centre: LOOK and ask if unsure"
            return got
        return dict(pick)

    def summary(self) -> dict[str, Any]:
        f = self.facts
        out = {"parts": len(f["parts"]), "faces": len(f["faces"]), "edges": len(f["edges"]),
               "box_mm": f["box_mm"], "diag_mm": f["diag_mm"], "bonded": f.get("loaded", {}).get("bonded")}
        # HOW THE PART WAS READ (17 Dec): any reading but the exact CAD one says so in one plain line, a size that
        # differs from the geometry check's is said, and a part read from the check's facts alone carries them
        loaded = f.get("loaded") or {}
        if loaded.get("size_known") is False:
            del out["box_mm"], out["diag_mm"]       # nobody has measured it yet
        if loaded.get("read_as") == "facts":
            for k in ("parts", "faces", "edges", "bonded"):
                out.pop(k, None)                    # not counted: never said as none
        if loaded.get("file"):
            out["file"] = loaded["file"]
        if loaded.get("reading"):
            out["reading"] = loaded["reading"]
        if (loaded.get("check") or {}).get("says"):
            out["size_against_check"] = loaded["check"]["says"]
        if loaded.get("check_facts"):
            out["check_measured"] = loaded["check_facts"]
        if loaded.get("faces_open"):
            out["faces_open"] = loaded["faces_open"]
        if loaded.get("unit"):
            # A FILE THAT STATES NO UNIT (17 Dec): the check's guess, how sure it is and the other reading
            out["unit"] = loaded["unit"]
        if loaded.get("solid_from_faces"):
            out["solid_from_faces"] = (f"the file holds faces only (no solid); {loaded['solid_from_faces']} solid(s) "
                                       "made from the faces that close, as the run reads it")
        return out


def angle_deg(a: list[float], b: list[float]) -> float:
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(_unit(np.asarray(a, float)),
                                                                     _unit(np.asarray(b, float))))))))
