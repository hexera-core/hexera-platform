"""CHAT-llm13: THE DELIVERED MESH, PLACE BY PLACE - a compact index the chat looks places up in.

Built ONCE where the mesh is, when its view is built (engines/gmsh/spec.py's FEA viewer hook, the mesh read whole), and
carried home inside the viewer payload (`place_index`), the artifact the chat already reads (application/run_context) -
so it travels with nothing new. Per CAD face (Face_k as the deck names it; Part_k_Face_j in an assembly):

- `tris`: the surface elements on it; `edge_mm`: [smallest, median, largest] surface edge (the median is the size the
  FEA checks measure a face by - engines/fea_checks.face_sizes); `behind_mm`: the same for the elements right behind
  the face (their corner edges); `area_mm2`, `centre_mm`, `box_mm`;
- `quality`: per measure the view reports (engines/fea_view_quality: aspect ratio, scaled Jacobian, angle between
  faces), the worst and typical (median) of the elements at the face, the limit and how many are past it;
- `planned`: what the plan put on the face and by which rule (fea_plan.json zones: kind, size, rule, why) - the base
  size elsewhere; `wall_mm` / `through_wall`: the wall the plan measured under it and the elements through it at the
  face's median size (the FEA checks' own count, engines/fea_checks.measure);
- `next_to`: the faces sharing an edge with it and their median sizes.

Numbers only, rounded; nothing here is words for the user. Never fatal: a delivery never waits on it.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "CHAT-llm13"
VERSION = 1
#: faces indexed at most (the rest are said as not indexed) and neighbours kept per face
MAX_FACES = 6000
MAX_NEXT = 12
MAX_SPOTS = 12
#: the zones whose face is round: elements per quarter turn are counted on them (engines/fea_checks.measure)
ROUND_KINDS = ("hole", "fillet", "notch")
#: the file a mesh kept in the bucket carries its index home in (engines/bucket_files.write_stand_ins)
FILE = "place_index.json"
_TO_MM = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "in": 25.4}


def _r(v: float, n: int = 4) -> float:
    return float(round(float(v), n))


def _stats(v: np.ndarray) -> list[float]:
    v = v[np.isfinite(v)]
    if not len(v):
        return []
    return [_r(v.min()), _r(np.median(v)), _r(v.max())]


def edge_lengths(P: np.ndarray, t: np.ndarray) -> np.ndarray:
    """CHAT-N3: the lengths of the distinct edges of triangles `t` (rows of node indices into `P`) - their median is THE
    size of a face as built, said alike by the size-here answer (this index) and a change's before / after
    (engines/mark_measure.size_at). Pure."""
    t = np.asarray(t, dtype=np.int64).reshape(-1, 3)
    ee = np.unique(np.sort(np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1), axis=0)
    return np.linalg.norm(P[ee[:, 1]] - P[ee[:, 0]], axis=1)


def _decode(b64: Any) -> np.ndarray:
    import base64
    try:
        return np.frombuffer(base64.b64decode(str(b64)), dtype="<f4").astype(np.float64)
    except Exception:  # noqa: BLE001 - no values
        return np.zeros(0)


def _quality(fields: Mapping | None) -> dict[str, dict]:
    """face -> measure -> {worst, typical, limit, low, past_limit, label} from the view's quality fields."""
    f = dict(fields or {})
    metrics: Mapping = f["metrics"] if isinstance(f.get("metrics"), Mapping) else {}
    patches: Mapping = f["patches"] if isinstance(f.get("patches"), Mapping) else {}
    out: dict[str, dict] = {}
    for face, arrays in patches.items():
        if not isinstance(arrays, Mapping):
            continue
        row = {}
        for key, m in metrics.items():
            if not isinstance(m, Mapping):
                continue
            v = _decode(arrays.get(f"{key}_b64"))
            v = v[np.isfinite(v)]
            if not len(v):
                continue
            low, limit = bool(m.get("low")), float(m.get("limit") or 0.0)
            row[str(key)] = {"label": str(m.get("label") or key), "worst": _r(v.min() if low else v.max()),
                             "typical": _r(np.median(v)), "limit": _r(limit), "low": low,
                             "past_limit": int(np.count_nonzero(v < limit if low else v > limit))}
        if row:
            out[str(face)] = row
    return out


def _planned(plan: Mapping | None) -> tuple[dict[str, list[dict]], dict[str, float], dict[str, float],
                                             dict[str, list[tuple]]]:
    """face -> the plan's zones on it (kind, size, rule, why), face -> the wall thickness under it (mm), face -> the
    radius of the hole, fillet or notch it is (mm), and face -> its thin spots [(at mm, radius mm, thickness mm)]."""
    zones: dict[str, list[dict]] = {}
    walls: dict[str, float] = {}
    radii: dict[str, float] = {}
    spots: dict[str, list[tuple]] = {}
    for z in (plan or {}).get("zones") or ():
        if not isinstance(z, Mapping):
            continue
        row: dict[str, Any] = {"kind": str(z.get("kind") or "")}
        if z.get("size_m"):
            row["planned_size_mm"] = _r(float(z["size_m"]) * 1e3)   # the plan's target before the run, not measured
        for k in ("rule", "why", "source"):
            if z.get(k):
                row[k] = str(z[k])[:200]
        if z.get("thickness_m"):
            row["wall_mm"] = _r(float(z["thickness_m"]) * 1e3)
        if z.get("radius_m") and z.get("kind") in ROUND_KINDS:
            row["radius_mm"] = _r(float(z["radius_m"]) * 1e3)
        for face in z.get("faces") or ():
            zones.setdefault(str(face), []).append(row)
            if z.get("kind") == "wall" and z.get("thickness_m"):
                t = float(z["thickness_m"]) * 1e3
                walls[str(face)] = min(walls.get(str(face), t), t)
            if "radius_mm" in row:
                radii.setdefault(str(face), float(row["radius_mm"]))
        if z.get("kind") == "wall_spot" and z.get("at_m") and z.get("radius_m") and z.get("thickness_m")                 and z.get("faces"):
            spots.setdefault(str(z["faces"][0]), []).append(
                (np.asarray(z["at_m"], dtype=np.float64) * 1e3, float(z["radius_m"]) * 1e3,
                 float(z["thickness_m"]) * 1e3))
    return zones, walls, radii, spots


def _engine_walls(rules: Mapping | None) -> tuple[dict[str, list[dict]], dict]:
    """The FEA checks' own through-the-wall rows (quality.json fea.rules.through_wall: the walls short of their count,
    with the face, thickness and count) by face, and the whole mesh's figure (min, needed, walls judged)."""
    tw = (rules or {}).get("through_wall") if isinstance((rules or {}).get("through_wall"), Mapping) else {}
    by_face: dict[str, list[dict]] = {}
    for w in (tw or {}).get("short") or ():
        if isinstance(w, Mapping) and w.get("face"):
            by_face.setdefault(str(w["face"]), []).append(
                {k: w[k] for k in ("thickness_mm", "elements", "needed", "ok", "spot", "band", "from_edge_mm")
                 if k in w})
    whole = {k: tw[k] for k in ("min", "needed", "walls") if tw and tw.get(k) is not None}
    return by_face, whole


def _bands(plan: Mapping | None, named: list[tuple[str, np.ndarray]], P: np.ndarray) -> dict[str, list[dict]]:
    """PLAN-fea-42's taper bands as the FEA checks measure them (engines/fea_checks.measure / band_size): for each band
    of a wall thinning towards an edge, the median edge of the thin face's triangles whose middle lies between the band
    before it and its own reach from that edge's nodes (inside the stretch's ball when it has one), and the elements
    through it. thin face -> rows. Coordinates in mm."""
    from scipy.spatial import cKDTree

    tris = dict(named)
    out: dict[str, list[dict]] = {}
    inner: dict[tuple[str, str, str], float] = {}
    for z in (plan or {}).get("zones") or ():
        if not isinstance(z, Mapping) or z.get("kind") != "taper" or len(z.get("faces") or ()) < 2:
            continue
        a_name, b_name = str(z["faces"][0]), str(z["faces"][1])
        run = (a_name, b_name, str(z.get("id", "")).rsplit("_", 1)[0])
        lo, hi = inner.get(run, 0.0), float(z.get("reach_m") or 0.0) * 1e3
        inner[run] = hi
        a, b = tris.get(a_name), tris.get(b_name)
        if a is None or b is None or not z.get("thickness_m"):
            continue
        shared = np.intersect1d(np.unique(a), np.unique(b))
        w = z.get("within_m")
        if w is not None and len(w) == 4 and len(shared):
            ball = np.asarray(w, dtype=np.float64) * 1e3
            shared = shared[np.linalg.norm(P[shared] - ball[:3], axis=1) <= ball[3]]
        if not len(shared):
            continue
        mid = P[a].mean(axis=1)
        d = cKDTree(P[shared]).query(mid)[0]
        pick = (d > lo) & (d <= hi)
        row = a[pick]
        if not len(row):
            continue
        e = np.unique(np.sort(np.vstack([row[:, [0, 1]], row[:, [1, 2]], row[:, [2, 0]]]), axis=1), axis=0)
        h = float(np.median(np.linalg.norm(P[e[:, 1]] - P[e[:, 0]], axis=1)))
        if h <= 0:
            continue
        t = float(z["thickness_m"]) * 1e3
        out.setdefault(a_name, []).append({
            "edge_with": b_name, "from_edge_mm": [_r(lo, 3), _r(hi, 3)], "thickness_mm": _r(t), "size_mm": _r(h),
            "through_wall": _r(t / h, 2), "at_mm": [_r(c, 3) for c in mid[pick].mean(axis=0)]})
    return out


def _rims(tris: np.ndarray) -> list[int]:
    """The element edges round each rim of a round place (its faces' triangles together): the edges used by one of
    its triangles only, in connected loops - the count of element edges on each rim, as one counts them by eye."""
    e = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    u, c = np.unique(e, axis=0, return_counts=True)
    rim = u[c == 1]
    if not len(rim):
        return []
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    nodes, inv = np.unique(rim.ravel(), return_inverse=True)
    inv = inv.reshape(-1, 2)
    g = coo_matrix((np.ones(len(inv)), (inv[:, 0], inv[:, 1])), shape=(len(nodes), len(nodes)))
    _k, lab = connected_components(g, directed=False)
    counts = np.bincount(lab[inv[:, 0]])
    return sorted(int(n) for n in counts if n >= 3)


def _zone_counts(plan: Mapping | None, named: list[tuple[str, np.ndarray]], med: Mapping[str, float], P: np.ndarray,
                 faces: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """THE CHECKS' OWN COUNTS, place by place (engines/fea_checks.measure): a wall zone's elements through it are its
    thickness over the median of its faces' median sizes, and a hole, fillet or notch's elements per quarter turn its
    radius over the same - so the index says the result's figure and WHERE it is (the wall's faces together, never one
    face's own size). A round place also carries the element edges counted round each rim. Each face carries its
    places' figures. ([walls], [round places])"""
    from meshpipeline.engines import fea_checks
    from meshpipeline.engines import fea_plan as FR
    tris = dict(named)
    walls: list[dict] = []
    rounds: list[dict] = []
    for z in (plan or {}).get("zones") or ():
        if not isinstance(z, Mapping):
            continue
        kind = str(z.get("kind") or "")
        names = [str(f) for f in z.get("faces") or ()]
        got = [med[f] for f in names if med.get(f)]
        if not got:
            continue
        h = float(np.median(got))
        if kind == "wall" and z.get("thickness_m"):
            t = float(z["thickness_m"]) * 1e3
            row = {"zone": str(z.get("id") or ""), "faces": names[:4], "thickness_mm": _r(t), "measured_size_mm": _r(h),
                   "through_wall": _r(t / h, 2), "needed": fea_checks._wall_need(z)}
            if names[0] in faces:
                row["at_mm"] = faces[names[0]].get("centre_mm")
            walls.append(row)
            for f in names:
                if f in faces and t / h < float(faces[f].get("through_wall", math.inf)):
                    faces[f].update(wall_mm=_r(t), through_wall=_r(t / h, 2), wall_faces=names[:4])
        elif kind in ROUND_KINDS and z.get("radius_m"):
            r = float(z["radius_m"]) * 1e3
            q = FR.QUARTER * r / h
            row = {"zone": str(z.get("id") or ""), "kind": kind, "faces": names[:4], "radius_mm": _r(r),
                   "measured_size_mm": _r(h), "per_quarter_turn": _r(q, 2), "elements_around": _r(4.0 * q, 1),
                   "needed_per_quarter": float(z.get("per_quarter") or FR.HOT_SPOT_PER_QUARTER)}
            if z.get("size_m"):
                row["planned_size_mm"] = _r(float(z["size_m"]) * 1e3)
            mine = [tris[f] for f in names if f in tris]
            if mine:
                rims = _rims(np.concatenate(mine))
                if rims:
                    row["rim_edges"] = rims
            if names[0] in faces:
                row["at_mm"] = faces[names[0]].get("centre_mm")
            rounds.append(row)
            for f in names:
                if f in faces and "per_quarter_turn" not in faces[f]:
                    faces[f].update({k: row[k] for k in ("radius_mm", "per_quarter_turn", "elements_around")
                                     if k in row}, **({"rim_edges": row["rim_edges"]} if "rim_edges" in row else {}))
    return walls, rounds


def build(mesh: Mapping | None, *, units: str, quality_fields: Mapping | None = None,
          plan: Mapping | None = None, rules: Mapping | None = None) -> dict | None:
    """The index of a solid FEA mesh in read_msh's by-face form (`points`, `tets`, `patches` [(name, triangles)]).
    None when there is no surface. Never raises."""
    try:
        if not mesh or not mesh.get("patches"):
            return None
        k = _TO_MM.get(str(units or "m").lower(), 1000.0)
        P = np.asarray(mesh["points"], dtype=np.float64) * k
        named = [(str(n), np.asarray(p, dtype=np.int64).reshape(-1, 3)) for n, p in mesh["patches"]
                 if p is not None and len(p) and all(len(t) == 3 for t in p)][:MAX_FACES]
        if not named:
            return None
        quality = _quality(quality_fields)
        zones, walls, radii, spots = _planned(plan)
        checked, whole_wall = _engine_walls(rules)
        # the elements behind each surface triangle (engines/fea_view_quality.behind: one boolean pass)
        T = None
        blocks = [np.asarray(b, dtype=np.int64) for b in (mesh.get("tets") or []) if len(b)]
        if blocks:
            T = np.concatenate([b[:, :4] for b in blocks])
        tris = np.concatenate([t for _n, t in named])
        first = np.full(len(tris), -1, dtype=np.int64)
        if T is not None:
            from meshpipeline.engines.fea_view_quality import behind
            first, _second = behind(T, tris)
        # the faces sharing each edge: neighbours
        owner = np.concatenate([np.full(len(t), i, dtype=np.int64) for i, (_n, t) in enumerate(named)])
        e = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
        e_owner = np.concatenate([owner, owner, owner])
        key = e[:, 0] * (int(P.shape[0]) + 1) + e[:, 1]
        pairs = np.unique(np.stack([key, e_owner], axis=1), axis=0)
        order = np.argsort(pairs[:, 0], kind="stable")
        pairs = pairs[order]
        shared = np.nonzero(pairs[1:, 0] == pairs[:-1, 0])[0]
        nxt: dict[int, set[int]] = {}
        for i in shared:
            a, b = int(pairs[i, 1]), int(pairs[i + 1, 1])
            if a != b:
                nxt.setdefault(a, set()).add(b)
                nxt.setdefault(b, set()).add(a)
        faces: dict[str, dict] = {}
        at = 0
        medians: dict[int, float] = {}
        for i, (name, t) in enumerate(named):
            n = len(t)
            lengths = edge_lengths(P, t)
            x = P[t]
            areas = 0.5 * np.linalg.norm(np.cross(x[:, 1] - x[:, 0], x[:, 2] - x[:, 0]), axis=1)
            cen = (x.mean(axis=1) * areas[:, None]).sum(axis=0) / max(float(areas.sum()), 1e-30)
            row: dict[str, Any] = {"tris": int(n), "edge_mm": _stats(lengths), "area_mm2": _r(areas.sum(), 3),
                                   "centre_mm": [_r(c, 3) for c in cen],
                                   "box_mm": [[_r(c, 3) for c in x.reshape(-1, 3).min(axis=0)],
                                              [_r(c, 3) for c in x.reshape(-1, 3).max(axis=0)]]}
            medians[i] = float(np.median(lengths)) if len(lengths) else 0.0
            if T is not None:
                b = np.unique(first[at:at + n][first[at:at + n] >= 0])
                if len(b):
                    c = P[T[b]]
                    ce = np.concatenate([np.linalg.norm(c[:, p] - c[:, q], axis=1)
                                         for p, q in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))])
                    row["behind"] = int(len(b))
                    row["behind_mm"] = _stats(ce)
            at += n
            if name in quality:
                row["quality"] = quality[name]
            if name in zones:
                row["planned"] = zones[name][:6]
            if medians[i] > 0:
                row["measured_size_mm"] = _r(medians[i])   # the size there as built: the median surface edge
            if name in spots:
                # a thin spot: the size of the face's elements within its ball (engines/fea_checks.spot_size), and the
                # count through it - the checks' own figure, so "where is the thinnest wall" has a place
                mid = x.mean(axis=1)
                got = []
                for at_mm, rad, thick in spots[name][:MAX_SPOTS]:
                    near = t[np.linalg.norm(mid - at_mm, axis=1) <= rad]
                    if not len(near):
                        continue
                    se = np.unique(np.sort(np.vstack([near[:, [0, 1]], near[:, [1, 2]], near[:, [2, 0]]]), axis=1),
                                   axis=0)
                    h = float(np.median(np.linalg.norm(P[se[:, 1]] - P[se[:, 0]], axis=1)))
                    if h > 0:
                        got.append({"at_mm": [_r(c, 3) for c in at_mm], "thickness_mm": _r(thick),
                                    "size_mm": _r(h), "through_wall": _r(thick / h, 2)})
                if got:
                    row["thin_spots"] = sorted(got, key=lambda g: g["through_wall"])
            if name in checked:
                row["walls_short"] = checked[name][:4]       # the checks' own rows: spots / bands short of count
            faces[name] = row
        try:
            for name, rows in _bands(plan, named, P).items():
                if name in faces:
                    faces[name]["bands"] = sorted(rows, key=lambda g: g["through_wall"])[:MAX_SPOTS]
        except Exception as exc:  # noqa: BLE001 - the faces stand without their bands
            logger.warning("place index: taper bands not measured (%s)", type(exc).__name__)
        walls_rows, rounds = _zone_counts(plan, named, {named[i][0]: medians[i] for i in medians}, P, faces)
        for i, (name, _t) in enumerate(named):
            near = sorted(nxt.get(i, ()), key=lambda j: medians.get(j, 0.0))[:MAX_NEXT]
            if near:
                faces[name]["next_to"] = {named[j][0]: _r(medians[j]) for j in near}
        out = {"version": VERSION, "rule": RULE, "unit": "mm", "faces": faces,
               "elements": int(len(T)) if T is not None else None,
               "base_mm": _r(float(plan["base_size_m"]) * 1e3) if plan and plan.get("base_size_m") else None}
        if walls_rows:
            out["walls"] = sorted(walls_rows, key=lambda w: w["through_wall"])[:200]
        if rounds:
            out["round_places"] = sorted(rounds, key=lambda w: w["per_quarter_turn"])[:200]
        if whole_wall:
            out["through_wall"] = whole_wall                 # the result's own figure for the whole mesh
        if len(mesh["patches"]) > MAX_FACES:
            out["faces_not_indexed"] = len(mesh["patches"]) - MAX_FACES
        logger.info("place index: %d faces indexed (%s)", len(faces), RULE)
        return out
    except Exception as exc:  # noqa: BLE001 - the delivery never waits on it
        logger.warning("place index: not built (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def for_workspace(mesh: Mapping | None, workspace: Any, *, units: str = "m",
                  quality_fields: Mapping | None = None) -> dict | None:
    """The index of the workspace's mesh, against its FEA plan and the checks' rows. A mesh read from its stand-in
    (kept in the bucket: no volume here) brings the index written beside it while the volume was there (FILE).
    Never raises."""
    import json
    from pathlib import Path
    try:
        from meshpipeline.engines.shell_delivery import is_shell_workspace
        if is_shell_workspace(workspace):
            # STAGE 3: a shell, a shell with thick regions kept solid, or swept bricks - drawn as its elements and
            # indexed by smooth region (engines/place_index_polys); a stand-in (no volume here) brings the index
            # written beside it while the volume was there
            stand_in = mesh is not None and not mesh.get("cells") and not mesh.get("tets")
            if stand_in and (Path(workspace) / FILE).is_file():
                try:
                    got = json.loads((Path(workspace) / FILE).read_text())
                    return got if isinstance(got, dict) and got.get("rule") == RULE else None
                except (OSError, ValueError):
                    return None
            from meshpipeline.engines import place_index_polys
            return place_index_polys.build(mesh, units=units, quality_fields=quality_fields, workspace=workspace,
                                           kind=place_index_polys.kind_of(workspace))
        if mesh is not None and not mesh.get("tets"):
            try:
                got = json.loads((Path(workspace) / FILE).read_text())
                return got if isinstance(got, dict) and got.get("rule") == RULE else None
            except (OSError, ValueError):
                return None
        try:
            plan = json.loads((Path(workspace) / "fea_plan.json").read_text())
        except (OSError, ValueError):
            plan = None
        try:
            rules = ((json.loads((Path(workspace) / "quality.json").read_text()).get("fea") or {}).get("rules"))
        except (OSError, ValueError, AttributeError):
            rules = None
        return build(mesh, units=units, quality_fields=quality_fields, plan=plan,
                     rules=rules if isinstance(rules, Mapping) else None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("place index: not read (%s)", type(exc).__name__)
        return None


def write(workspace: Any, mesh: Mapping | None, quality_fields: Mapping | None = None) -> bool:
    """Write the index beside a mesh about to stay in the bucket (FILE, a stand-in that travels home). The delivered
    mesh is in metres (engines/fea_results units). Never raises."""
    import json
    from pathlib import Path
    try:
        got = for_workspace(mesh, workspace, units="m", quality_fields=quality_fields)
        if not got:
            return False
        (Path(workspace) / FILE).write_text(json.dumps(got, separators=(",", ":")))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("place index: not written (%s)", type(exc).__name__)
        return False


def attach(resp: dict | None, mesh: Mapping | None, workspace: Any, *, units: str,
           quality_fields: Mapping | None = None) -> None:
    """Put the index on a viewer response (`place_index`). Never raises."""
    if not resp:
        return
    got = for_workspace(mesh, workspace, units=units, quality_fields=quality_fields or resp.get("quality_fields"))
    if got:
        resp["place_index"] = got


__all__ = ["FILE", "MAX_FACES", "ROUND_KINDS", "RULE", "VERSION", "attach", "build", "for_workspace", "write"]
