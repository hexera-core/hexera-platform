# Responsibility: NOTE-54 - where a bolt goes on a part: the holes a bolt would use (a bolt circle, a lug's or a flange's through holes, the small repeated ones - never a counterbore's step or a bore) and the flanges (a plate-like region of a part pierced by two or more of those holes, with its thickness), so words that name "the bolt holes" or "the flanges" are placed by the part's own geometry when the part does not say which.
# Boundaries: geometry only, deterministic, no model, never raises out of `find`. Reads the FEA measurement's hole spots (cad/fea_measure: centre, axis, depth, radius, shape) and its labelled surface (mm); plans nothing.
# Collaborates with: cad/part_features.py (the flanges become areas, the hole rows carry `bolt`), cad/part_words.py (the words bound to them), application/model_spec.py (the facts the model reads).
"""WHERE A BOLT GOES (NOTE-54).

A hole a bolt would use is a round through hole (no slot, no blind cap) that is not the wider step of a counterbore
(a coaxial hole beside a narrower one), no wider than BOLT_SHARE of the part's middle size, and either one of two or
more alike such holes, or one that pierces a flange. A flange is the slab between two parallel flat faces that two or
more such holes pierce end to end, thinner than its faces are wide, that is NOT the whole part along the holes' axis
(a plain plate with holes is the part, not a flange of it); its area is those two faces and every face that lies
wholly inside the slab beside them (the rim)."""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence

import numpy as np

logger = logging.getLogger(__name__)

RULE = "NOTE-54"
#: a bolt hole is no wider than this share of its part's middle size (a 30 mm hole in a 100 mm plate is a bore or a
#: lightening hole, not a bolt's)
BOLT_SHARE = 0.25
#: two axes are one when their directions agree this well (|cos|)
AXIS_COS = 0.98
#: a flange is thinner than this share of its faces' width
PLATE_SHARE = 0.5
#: a flange's slab is not the whole part: the part reaches past it along the axis by more than this share of its
#: thickness (and 0.5 mm)
BEYOND_SHARE = 0.5
#: centres on one circle: each within this share of the mean radius
RING_SHARE = 0.03
#: words that name holes, the holes a bolt uses, and flanges
HOLE_WORDS = re.compile(r"\b(?:holes?|bores?|bolt ?holes?|through ?holes?)\b", re.I)
BOLT_WORDS = re.compile(r"\b(?:bolt|bolting|mounting|fixing|fastener|fastening|screw|attachment|clearance)[\s-]*"
                        r"holes?\b|\bbolt[\s-]*(?:circle|pattern|ring)s?\b|\bholes?\s+(?:for|of)\s+the\s+bolts?\b",
                        re.I)
FLANGE_WORDS = re.compile(r"\bflanges?\b", re.I)


def _v(x) -> np.ndarray | None:
    try:
        a = np.asarray(x, dtype=float).reshape(3)
    except (TypeError, ValueError):
        return None
    return a if np.all(np.isfinite(a)) else None


def _unit(x) -> np.ndarray | None:
    a = _v(x)
    if a is None:
        return None
    n = float(np.linalg.norm(a))
    return a / n if n > 0 else None


def _part_of(name: str) -> str:
    head, sep, _tail = str(name).rpartition("_Face_")
    return head if sep else "Part_1"


def ring_diameter(centres: Sequence, axis=None) -> float | None:
    """The diameter of the circle three or more centres stand on (each within RING_SHARE of the mean radius), None
    when they stand on none. Pure."""
    if len(centres) < 3:
        return None
    c = np.asarray(centres, dtype=float).reshape(-1, 3)
    mid = c.mean(axis=0)
    d = c - mid
    ax = _unit(axis) if axis is not None else None
    if ax is not None:
        d = d - np.outer(d @ ax, ax)
    r = np.linalg.norm(d, axis=1)
    if r.mean() <= 1e-9 or r.std() > RING_SHARE * r.mean():
        return None
    # evenly round it (a bolt circle): a rectangle's four corners stand on a circle too, and are no bolt circle
    if ax is None:
        ax = np.linalg.svd(d, full_matrices=False)[2][-1]          # the normal of the centres' plane
    ref = d[int(np.argmax(r))] / float(r.max())
    side = np.cross(ax, ref)
    ang = np.sort(np.mod(np.arctan2(d @ side, d @ ref), 2 * math.pi))
    gaps = np.diff(np.r_[ang, ang[0] + 2 * math.pi])
    even = 2 * math.pi / len(gaps)
    if float(np.max(np.abs(gaps - even))) > 0.1 * even:
        return None
    return float(2 * r.mean())


class _Surface:
    """The labelled surface, face by face: its points (mm) and a flat face's unit normal."""

    def __init__(self, surface) -> None:
        self.names = list(getattr(surface, "names", []) or [])
        self.index = {n: k for k, n in enumerate(self.names)}
        self.label = np.asarray(getattr(surface, "label", []), dtype=np.int64)
        self.tris = np.asarray(getattr(surface, "tris", []), dtype=np.int64).reshape(-1, 3)
        self.xyz = np.asarray(getattr(surface, "xyz", []), dtype=float).reshape(-1, 3)
        self._pts: dict[str, np.ndarray] = {}
        self._n: dict[str, np.ndarray | None] = {}

    def points(self, name: str) -> np.ndarray:
        if name not in self._pts:
            k = self.index.get(name)
            sel = self.tris[self.label == k] if k is not None and len(self.tris) else np.zeros((0, 3), np.int64)
            self._pts[name] = self.xyz[np.unique(sel)] if len(sel) else np.zeros((0, 3))
        return self._pts[name]

    def flat(self, name: str, tol: float) -> bool:
        """Whether the face is flat by its own points (an IGES file writes its flat faces as B-spline patches, so the
        record's kind cannot say): every point within `tol` (or 0.2% of its size) of its middle plane."""
        p = self.points(name)
        if len(p) < 3:
            return False
        q = p - p.mean(axis=0)
        n = np.linalg.svd(q, full_matrices=False)[2][-1]
        size = float(np.linalg.norm(p.max(axis=0) - p.min(axis=0)))
        return float(np.max(np.abs(q @ n))) <= max(tol, 2e-3 * size)

    def normal(self, name: str) -> np.ndarray | None:
        if name not in self._n:
            k = self.index.get(name)
            t = self.xyz[self.tris[self.label == k]] if k is not None and len(self.tris) else np.zeros((0, 3, 3))
            n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]) if len(t) else np.zeros((0, 3))
            if not len(n):
                self._n[name] = None
            else:
                ref = n[int(np.argmax(np.linalg.norm(n, axis=1)))]
                tot = (n * np.sign(n @ ref)[:, None]).sum(axis=0)
                s = float(np.linalg.norm(tot))
                self._n[name] = tot / s if s > 0 else None
        return self._n[name]


def _holes(spots: Sequence[Mapping]) -> list[dict]:
    out = []
    for h in spots:
        if not isinstance(h, Mapping) or h.get("type") != "hole":
            continue
        c, ax = _v(h.get("at_mm")), _unit(h.get("axis"))
        r, depth = float(h.get("radius_mm") or 0.0), float(h.get("depth_mm") or 0.0)
        if c is None or ax is None or r <= 0 or not h.get("faces"):
            continue
        out.append({"id": str(h.get("id") or f"H{len(out)}"), "c": c, "ax": ax, "r": r, "depth": depth,
                    "round": str(h.get("shape") or "hole") == "hole" and not h.get("capped")
                    and float(h.get("span_deg") or 360.0) >= 300.0,
                    "faces": [str(f) for f in h.get("faces") or []], "part": _part_of(str(h["faces"][0]))})
    return out


def steps(holes: Sequence[Mapping]) -> set[str]:
    """The holes that are the wider step of a counterbore or a stepped hole: coaxial with a narrower hole and end to
    end with it (their spans along the axis meet or overlap)."""
    out: set[str] = set()
    for a in holes:
        for b in holes:
            if a is b or b["r"] >= a["r"] * (1 - 0.02) or abs(float(a["ax"] @ b["ax"])) < AXIS_COS:
                continue
            d = b["c"] - a["c"]
            along = float(d @ a["ax"])
            off = float(np.linalg.norm(d - along * a["ax"]))
            if off <= 0.1 * b["r"] + 0.05 and abs(along) <= 0.5 * (a["depth"] + b["depth"]) + 0.05 + 0.02 * a["r"]:
                out.add(a["id"])
    return out


def _pierced(h: Mapping, S: _Surface, flats: Sequence[str], tol: float) -> list[str]:
    """The flat faces the hole opens through at its two ends: a face square to its axis, in the plane of an end (or a
    chamfer's depth past it: a quarter of the radius), with the hole's rim on it."""
    ends = [_end_face(h, S, flats, tol, sgn) for sgn in (-1.0, 1.0)]
    return ends if all(ends) and ends[0] != ends[1] else []


def _end_face(h: Mapping, S: _Surface, flats: Sequence[str], tol: float, sgn: float) -> str:
    end = h["c"] + sgn * 0.5 * h["depth"] * h["ax"]
    best, best_key = "", (math.inf, math.inf)
    for f in flats:
        n = S.normal(f)
        if n is None or abs(float(n @ h["ax"])) < AXIS_COS or h["part"] != _part_of(f):
            continue
        p = S.points(f)
        if not len(p):
            continue
        off = abs(float((p[0] - end) @ n))
        if off > tol + 0.25 * h["r"]:
            continue
        near = float(np.min(np.linalg.norm(p - end, axis=1)))
        if near <= 1.3 * h["r"] + off + tol and (off, near) < best_key:
            best, best_key = f, (off, near)
    return best


def find(record: Mapping, surface) -> dict:
    """{"bolt": the hole spot ids a bolt would use, "flanges": [{"faces", "holes", "thickness_mm", "count",
    "ring_diameter_mm" (or None), "part"}]}. Never raises: {"bolt": set(), "flanges": []} when it cannot tell."""
    try:
        return _find(record, surface)
    except Exception as exc:  # noqa: BLE001 - no bolt places told, the areas as before
        logger.warning("bolt places: not read (%s: %s)", type(exc).__name__, str(exc)[:160])
        return {"bolt": set(), "flanges": []}


def _find(record: Mapping, surface) -> dict:
    faces = dict(record.get("faces") or {})
    holes = _holes(record.get("hot_spots") or [])
    if not holes:
        return {"bolt": set(), "flanges": []}
    S = _Surface(surface)
    stepped = steps(holes)
    # each part's middle size (its box, middle side)
    mids: dict[str, float] = {}
    boxes: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for part in {h["part"] for h in holes}:
        pts = [S.points(n) for n in S.names if _part_of(n) == part]
        pts = [p for p in pts if len(p)]
        if pts:
            allp = np.vstack(pts)
            lo, hi = allp.min(axis=0), allp.max(axis=0)
            boxes[part] = (lo, hi)
            mids[part] = float(sorted((hi - lo).tolist())[1])
    usable = [h for h in holes if h["round"] and h["id"] not in stepped and h["depth"] > 0
              and (h["part"] not in mids or 2 * h["r"] <= BOLT_SHARE * mids[h["part"]])]
    # FLANGES: the flat faces two or more usable holes pierce end to end
    tol = max(0.05, 1e-4 * max((float(np.linalg.norm(b[1] - b[0])) for b in boxes.values()), default=0.0))
    flats = [n for n, r in faces.items() if n in S.index and ((r or {}).get("kind") == "plane"
                                                               or ((r or {}).get("kind") not in ("cylinder", "cone",
                                                                                                 "sphere", "torus")
                                                                   and S.flat(n, tol)))]
    by_pair: dict[tuple[str, str], list[dict]] = {}
    for h in usable:
        pair = _pierced(h, S, flats, tol)
        if pair:
            by_pair.setdefault(tuple(sorted(pair)), []).append(h)
    flanges: list[dict] = []
    owned: set[str] = set()
    for pair, hs in sorted(by_pair.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(hs) < 2 or set(pair) & owned:
            continue
        ax = hs[0]["ax"]
        a, b = (S.points(f) for f in pair)
        za, zb = float(np.mean(a @ ax)), float(np.mean(b @ ax))
        lo_z, hi_z = min(za, zb), max(za, zb)
        t = hi_z - lo_z
        both = np.vstack([a, b])
        flat = both - np.outer(both @ ax, ax)
        width = float(np.linalg.norm(flat.max(axis=0) - flat.min(axis=0)))
        if t <= 0 or t > PLATE_SHARE * width:
            continue                                    # no plate: a block the holes run through
        part = hs[0]["part"]
        pts = np.vstack([S.points(n) for n in S.names if _part_of(n) == part and len(S.points(n))])
        reach = pts @ ax
        beyond = BEYOND_SHARE * t + 0.5
        if float(reach.min()) >= lo_z - beyond and float(reach.max()) <= hi_z + beyond:
            continue                                    # the plate IS the part: a plain plate with holes
        # the rim: every other face wholly inside the slab and inside the faces' outline
        fl_lo, fl_hi = flat.min(axis=0) - tol, flat.max(axis=0) + tol
        hole_faces = {f for h in holes for f in h["faces"]}
        area = list(pair)
        for n in S.names:
            if n in pair or n in owned or n in hole_faces or _part_of(n) != part:
                continue
            p = S.points(n)
            if not len(p):
                continue
            z = p @ ax
            if float(z.min()) < lo_z - tol or float(z.max()) > hi_z + tol:
                continue
            q = p - np.outer(z, ax)
            if np.all(q >= fl_lo) and np.all(q <= fl_hi):
                area.append(n)
        owned.update(area)
        # its holes: every usable hole that opens on one of its sides (one that runs on through a boss beside it too)
        hs = [*hs, *(h for h in usable if h not in hs and abs(float(h["ax"] @ ax)) >= AXIS_COS
                     and any(_end_face(h, S, list(pair), tol, sgn) for sgn in (-1.0, 1.0)))]
        flanges.append({"faces": area, "holes": [h["id"] for h in hs], "thickness_mm": float(f"{t:.4g}"),
                        "count": len(hs), "part": part,
                        "ring_diameter_mm": (lambda d: float(f"{d:.4g}") if d else None)(
                            ring_diameter([h["c"] for h in hs], ax))})
    # BOLT HOLES: on a part with a flange, the flange's holes (a bore of the tube it carries is no bolt's, though it
    # be as wide); on a part with none, the alike usable ones that come two or more
    bolt = {i for f in flanges for i in f["holes"]}
    flanged = {f["part"] for f in flanges}
    for h in usable:
        if h["part"] in flanged:
            continue
        alike = [o for o in usable if o["part"] == h["part"] and abs(o["r"] - h["r"]) <= 0.03 * max(h["r"], 1e-9)]
        if len(alike) >= 2:
            bolt.add(h["id"])
    return {"bolt": bolt, "flanges": flanges}


def holes_words(rows: Sequence[Mapping]) -> str:
    """The hole areas bound, as the reply names them: "the two 4.5 mm holes and the five 11 mm holes". Pure."""
    said = []
    for r in rows:
        n = int(r.get("count") or 1)
        name = str(r.get("name") or "")
        size = name.split(",", 1)[1].strip().replace(" across", "") if "," in name else ""
        word = {1: "", 2: "two ", 3: "three ", 4: "four ", 5: "five ", 6: "six ", 7: "seven ", 8: "eight "}.get(n, f"{n} ")
        noun = "hole" if n == 1 else "holes"
        said.append(f"the {word}{size + ' ' if size else ''}{noun}".replace("  ", " "))
    if len(said) < 2:
        return "".join(said)
    return ", ".join(said[:-1]) + f" and {said[-1]}"


__all__ = ["BOLT_SHARE", "BOLT_WORDS", "FLANGE_WORDS", "HOLE_WORDS", "RULE", "find", "holes_words", "ring_diameter",
           "steps"]
