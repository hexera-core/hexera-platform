# Responsibility: CHAT-llm13 stage 3b - the delivered CFD mesh (an OpenFOAM polyMesh) place by place: the wall cut into
# regions of nearby faces, each with its surface face size, the wall's first cell and first layer as built, the layers
# kept there, its quality and - only where the run holds a viscous length - y+.
# Owns: the regions (by patch and place) and their numbers, put on the viewer response as `place_index` (kind polymesh).
# Boundaries: it reads the polyMesh; the layer figures are engines/layer_census.census's own, run on each region's faces;
# quality is the viewer's own quality_fields (render/face_quality). It decides nothing and never costs a delivery.
# Collaborates with: application/viewer_payload (attaches it), application/mesh_lookup (reads it for the chat).
"""THE CFD MESH AT A PLACE.

A wall patch of a CFD mesh is one name over the whole part ("wall"), so a pick of one CAD face, or "the first layer at
the inlet lip", needs the wall cut into places. The wall's faces are grouped by patch and by a grid cell over the part
(at most MAX_REGIONS regions); each region carries:

* `face_width_mm` [smallest, median, largest]: the surface faces' width there (the square root of each face's area);
* `first_cell_mm` [p10, median, p90] and `first_layer_mm`: the wall's first cell, layer or not, and the first layer
  where there is one - the census's own figures on that region's faces (engines/layer_census.census);
* `layers`: what the census counts there - the share of the area with each count, the mean found, with the count asked;
* `quality`: the viewer's own per-face quality there (non-orthogonality, skewness, aspect ratio of the cell behind);
* `y_plus`: only when the run recorded a viscous length (bodyfit's wall_visc_m) - never invented.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "CHAT-llm13"
VERSION = 1
KIND = "polymesh"
#: the most regions one index holds (the grid is the coarsest that keeps the count under it)
MAX_REGIONS = 120
#: the roles a wall has in the manifest's patch types
WALL_ROLES = ("wall",)


def _r(v: float, n: int = 4) -> float:
    return float(f"{float(v):.{n}g}")


def _stats(v: np.ndarray) -> list[float]:
    if not len(v):
        return []
    return [_r(float(v.min())), _r(float(np.median(v))), _r(float(v.max()))]


def _cells_of(centres: np.ndarray, keys: np.ndarray) -> np.ndarray:
    """A grid cell id per face: the finest grid (cells of equal size over the box) whose occupied cells, counted per
    patch, stay within MAX_REGIONS."""
    lo, hi = centres.min(axis=0), centres.max(axis=0)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    best = np.zeros(len(centres), dtype=np.int64)
    for k in (24, 18, 14, 11, 9, 7, 5, 4, 3, 2, 1):
        h = diag / k
        g = np.floor((centres - lo) / max(h, 1e-30)).astype(np.int64)
        cid = (g[:, 0] * 1_000_003 + g[:, 1]) * 1_000_003 + g[:, 2]
        both = np.stack([keys, cid], axis=1)
        _u, inv = np.unique(both, axis=0, return_inverse=True)
        if inv.max() + 1 <= MAX_REGIONS:
            return inv.reshape(-1)
        best = inv.reshape(-1)
    return best


def _quality(fields: Mapping | None, patch: str, local: np.ndarray) -> dict:
    """The viewer's quality per measure over the faces `local` (indices within the patch)."""
    from meshpipeline.engines.place_index import _decode
    f = dict(fields or {})
    metrics = f.get("metrics") if isinstance(f.get("metrics"), Mapping) else {}
    arrays = (f.get("patches") or {}).get(patch) if isinstance(f.get("patches"), Mapping) else None
    if not isinstance(arrays, Mapping):
        return {}
    out = {}
    for key, m in metrics.items():
        if not isinstance(m, Mapping):
            continue
        v = _decode(arrays.get(f"{key}_b64"))
        if not len(v) or local.max(initial=-1) >= len(v):
            continue
        v = v[local]
        v = v[np.isfinite(v)]
        if not len(v):
            continue
        limit = float(m.get("limit") or 0.0)
        row = {"label": str(m.get("label") or key), "worst": _r(v.max()), "typical": _r(np.median(v)),
               "limit": _r(limit), "past_limit": int(np.count_nonzero(v > limit)) if limit else 0}
        if isinstance(m.get("boundary_limit"), (int, float)):     # skewness: checkMesh's own bar on the boundary
            row["boundary_limit"] = _r(float(m["boundary_limit"]))
        out[str(key)] = row
    return out


def build(polymesh: Any, *, roles: Mapping[str, str] | None, quality_fields: Mapping | None = None,
          layers_asked: int = 0, planned_first_m: float | None = None, visc_m: float | None = None) -> dict | None:
    """The index of a delivered polyMesh's walls (see the module), or None when there is no wall or the mesh cannot
    be read. Never raises."""
    try:
        from meshpipeline.engines import layer_census as LC
        mesh, why = LC._read_mesh(Path(polymesh))
        if mesh is None:
            logger.info("cfd place index: not built (%s)", why)
            return None
        _owner, _neigh, geo, bnd, _cs, _cf, _nI = mesh
        roles = dict(roles or {})
        walls = [n for n, (_s, nf) in bnd.items() if nf > 0 and (str(roles.get(n) or "") in WALL_ROLES
                                                                  or (not roles and "wall" in n.lower()))]
        if not walls:
            return None
        ids, keys = [], []
        for i, n in enumerate(walls):
            s0, nf = bnd[n]
            ids.append(np.arange(s0, s0 + nf, dtype=np.int64))
            keys.append(np.full(nf, i, dtype=np.int64))
        gid, pk = np.concatenate(ids), np.concatenate(keys)
        centres, avec = geo.of(gid)
        area = np.linalg.norm(avec, axis=1)
        region = _cells_of(centres, pk)
        names: list[str] = []
        sets: dict[str, list[int]] = {}
        rows: dict[str, dict] = {}
        for r in range(int(region.max()) + 1):
            sel = np.flatnonzero(region == r)
            if not len(sel):
                continue
            patch = walls[int(pk[sel[0]])]
            name = f"{patch}@{len(names) + 1}"
            names.append(name)
            sets[name] = gid[sel].tolist()
            A = area[sel]
            cen = (centres[sel] * A[:, None]).sum(axis=0) / max(float(A.sum()), 1e-30) * 1e3
            pts = centres[sel] * 1e3
            rows[name] = {"patch": patch, "wall_faces": int(len(sel)), "area_mm2": _r(float(A.sum()) * 1e6, 5),
                          "centre_mm": [_r(c, 5) for c in cen],
                          "box_mm": [[_r(c, 5) for c in pts.min(axis=0)], [_r(c, 5) for c in pts.max(axis=0)]],
                          "face_width_mm": _stats(np.sqrt(A) * 1e3)}
            q = _quality(quality_fields, patch, gid[sel] - bnd[patch][0])
            if q:
                rows[name]["quality"] = q
        # the census's own figures, on each region's faces (one walk for them all)
        pf: dict | None = {} if layers_asked else None
        per, why = LC.census(Path(polymesh), max(int(layers_asked or 0), 1), sets, planned_first_m=planned_first_m,
                             visc_m=visc_m if visc_m and visc_m > 0 else None, per_face=pf)
        for name, c in (per or {}).items():
            row = rows.get(name)
            if row is None:
                continue
            fc = [c.get("first_cell_p10_m"), c.get("first_cell_m"), c.get("first_cell_p90_m")]
            if all(isinstance(v, (int, float)) for v in fc):
                row["first_cell_mm"] = [_r(float(v) * 1e3) for v in fc]
            if layers_asked and isinstance(c.get("first_layer_m"), (int, float)):
                row["first_layer_mm"] = _r(float(c["first_layer_m"]) * 1e3)
            if layers_asked:
                row["layers"] = {"asked": int(layers_asked), "mean_found": c.get("mean_layers_found"),
                                 "area_with_all_asked": c.get("area_with_full_layers"),
                                 "area_with_any": c.get("area_with_any_layer"),
                                 "area_by_count": c.get("layers_by_area")}
            if c.get("y_plus_area"):
                row["y_plus"] = c["y_plus_area"]
        out: dict[str, Any] = {"version": VERSION, "rule": RULE, "kind": KIND, "unit": "mm", "faces": rows,
                               "wall_patches": walls, "layers_asked": int(layers_asked or 0)}
        if not per:
            out["layers_not_measured"] = why or "the census did not measure this mesh"
        elif pf:
            # RESULT-9: each wall face's layers, for the view (moved onto the browser's quality fields by attach)
            out["_wall_layers"] = wall_layer_state(pf, walls, bnd, int(layers_asked), area, gid)
        if visc_m and visc_m > 0:
            out["y_plus_from"] = "the run's own viscous length at the wall (wall_visc_m)"
        else:
            out["y_plus_not_held"] = "the run recorded no viscous length at the wall: no y+ is held for this mesh"
        logger.info("cfd place index: %d regions over %d wall faces (%s)", len(rows), len(gid), RULE)
        return out
    except Exception as exc:  # noqa: BLE001 - the delivery never waits on it
        logger.warning("cfd place index: not built (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


#: RESULT-9: a wall face's layers against the count asked (the view's three colours); NOT_MEASURED where no walk ran
LAYERS_NONE, LAYERS_FEWER, LAYERS_ALL, NOT_MEASURED = 0, 1, 2, 255


def wall_layer_state(per_face: Mapping, walls: list, bnd: Mapping, asked: int, area: np.ndarray,
                     gid: np.ndarray) -> dict:
    """RESULT-9: {asked, patches: {wall patch: {state_b64 (one byte per face in polyMesh order: 0 no layer, 1 fewer
    than asked, 2 every layer asked, 255 not measured), count}}, faces: {none, fewer, all}, area_pct: {none, fewer,
    all}} from census(per_face=...) on the wall's regions. The counts are faces, exact; the shares are of the wall's
    measured area."""
    import base64
    state = {p: np.full(int(bnd[p][1]), NOT_MEASURED, dtype=np.uint8) for p in walls}
    for name, v in per_face.items():
        patch = str(name).rsplit("@", 1)[0]
        arr = state.get(patch)
        if arr is None:
            continue
        local = np.asarray(v["ids"], dtype=np.int64) - int(bnd[patch][0])
        c = np.asarray(v["count"])
        ok = (local >= 0) & (local < len(arr))
        arr[local[ok]] = np.where(c[ok] <= 0, LAYERS_NONE, np.where(c[ok] < asked, LAYERS_FEWER, LAYERS_ALL))
    every = np.concatenate([state[p] for p in walls]) if walls else np.zeros(0, dtype=np.uint8)
    A = np.asarray(area, dtype=float)[: len(every)]
    seen = float(A[every != NOT_MEASURED].sum()) or 1.0
    words = (("none", LAYERS_NONE), ("fewer", LAYERS_FEWER), ("all", LAYERS_ALL))
    return {"asked": int(asked),
            "patches": {p: {"state_b64": base64.b64encode(state[p].tobytes()).decode("ascii"), "count": int(len(state[p]))}
                        for p in walls},
            "faces": {w: int(np.count_nonzero(every == k)) for w, k in words},
            "area_pct": {w: round(100.0 * float(A[every == k].sum()) / seen, 2) for w, k in words}}


def _layers_asked(manifest: Mapping | None, workspace: Path) -> tuple[int, float | None, float | None]:
    """(layers asked, first layer planned in m, the wall's viscous length in m), from what the run recorded: the
    delivered quality's layers_requested, else the mesher's own dictionary or plan; None where nothing is recorded."""
    from meshpipeline.engines import layer_census as LC
    q = (manifest or {}).get("quality") if isinstance((manifest or {}).get("quality"), Mapping) else {}
    try:
        n = int(q.get("layers_requested") or 0)
    except (TypeError, ValueError):
        n = 0
    spec: dict = {}
    try:
        got = json.loads((workspace / "bodyfit_spec.json").read_text())
        spec = got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        pass
    if not n:
        try:
            n = int(LC.requested_layers_for(workspace)[0] or 0)
        except Exception:  # noqa: BLE001 - not a cfMesh case
            n = 0
    if not n:
        try:
            n = int(spec.get("layers") or spec.get("n_layers") or 0)
        except (TypeError, ValueError):
            n = 0
    first = None
    try:
        first = LC.planned_first_of(workspace)
    except Exception:  # noqa: BLE001
        first = None
    if not first:
        try:
            v = float(spec.get("first_m") or 0.0)
            first = v if v > 0 else None
        except (TypeError, ValueError):
            first = None
    try:
        v = float(spec.get("wall_visc_m") or 0.0)
        visc = v if v > 0 else None
    except (TypeError, ValueError):
        visc = None
    return n, first, visc


def attach(resp: dict | None, workspace: Any, manifest: Mapping | None = None) -> None:
    """Put the index on a polyMesh viewer response (`place_index`). Never raises."""
    try:
        if not resp or resp.get("kind") != KIND:
            return
        ws = Path(workspace)
        pm = ws / "constant" / "polyMesh"
        if not (pm / "boundary").exists():
            return
        n, first, visc = _layers_asked(manifest, ws)
        got = build(pm, roles=(manifest or {}).get("patch_types") or {
            p.get("name"): p.get("type") for p in resp.get("patches") or () if isinstance(p, Mapping)},
                    quality_fields=resp.get("quality_fields"), layers_asked=n, planned_first_m=first, visc_m=visc)
        if got:
            lay = got.pop("_wall_layers", None)
            qf = resp.get("quality_fields")
            if lay and isinstance(qf, dict):
                # RESULT-9: only the wall patches the viewer draws face for face (the heatmap's own count)
                drawn = qf.get("patches") if isinstance(qf.get("patches"), Mapping) else {}
                lay["patches"] = {p: v for p, v in lay["patches"].items()
                                  if isinstance(drawn.get(p), Mapping) and drawn[p].get("count") == v["count"]}
                if lay["patches"]:
                    # the run box's own figure, in the run box's own words (contracts/narration.layer_cover_words:
                    # snappy's figure is the layer cells built of those asked, not a share of the walls)
                    from meshpipeline.contracts.narration import layer_cover_words
                    q = (manifest or {}).get("quality") if isinstance((manifest or {}).get("quality"), Mapping) else {}
                    cov = q.get("layer_coverage_pct")
                    if isinstance(cov, (int, float)) and not isinstance(cov, bool):
                        lay["coverage_pct"] = float(cov)
                        lay["coverage_words"] = layer_cover_words(q)
                    qf["layers"] = lay
            resp["place_index"] = got
        missed = openings_missed(ws, manifest, str(resp.get("mesh_units") or "m"))
        if missed:
            resp["openings_missed"] = missed
    except Exception as exc:  # noqa: BLE001
        logger.warning("cfd place index: not attached (%s)", type(exc).__name__)


_UNIT_PER_MM = {"m": 1e-3, "cm": 0.1, "mm": 1.0, "um": 1e3}
_AT_MM = re.compile(r"\(\s*(-?[\d.]+(?:e-?\d+)?)\s*,\s*(-?[\d.]+(?:e-?\d+)?)\s*,\s*(-?[\d.]+(?:e-?\d+)?)\s*\)\s*mm",
                    re.I)


def openings_missed(workspace: Any, manifest: Mapping | None, units: str = "m") -> list[dict]:
    """RESULT-9: the openings the user placed that the mesh does not have (INS-40, INT-tmp9), each with where it was
    placed when the run knows it: [{name, words, at (mesh units) | None, radius (mesh units) | None}]. The place is the
    user's own point (port_declaration's near_mm), else the one the sentence told names ("(x, y, z) mm"); never
    guessed. No leak PATH is recorded anywhere in a run, so none is drawn. [] when every opening was meshed."""
    try:
        from meshpipeline.cad.fluid_passages import openings_not_meshed
        from meshpipeline.engines.workspace_facts import port_declaration
        ws = Path(workspace)
        told = dict(openings_not_meshed(ws))
        q = (manifest or {}).get("quality") if isinstance((manifest or {}).get("quality"), Mapping) else {}
        for n in q.get("openings_not_meshed") or ():
            told.setdefault(str(n), "")
        if not told:
            return []
        k = _UNIT_PER_MM.get(units.lower(), 1e-3)
        decl = {str(p.get("name")): p for p in port_declaration(ws) if isinstance(p, Mapping) and p.get("name")}
        out = []
        for name in sorted(told):
            words, p = told[name], decl.get(name) or {}
            at = p.get("near_mm")
            if not (isinstance(at, (list, tuple)) and len(at) == 3 and all(isinstance(c, (int, float)) for c in at)):
                m = _AT_MM.search(words or "")
                at = [float(m.group(i)) for i in (1, 2, 3)] if m else None
            r = None
            if isinstance(p.get("diameter_mm"), (int, float)) and p["diameter_mm"] > 0:
                r = 0.5 * float(p["diameter_mm"])
            elif isinstance(p.get("area_mm2"), (int, float)) and p["area_mm2"] > 0:
                r = float(np.sqrt(float(p["area_mm2"]) / np.pi))
            elif all(isinstance(p.get(x), (int, float)) and p[x] > 0 for x in ("width_mm", "height_mm")):
                r = 0.5 * max(float(p["width_mm"]), float(p["height_mm"]))
            out.append({"name": name, "words": words,
                        "at": [float(c) * k for c in at] if at else None, "radius": r * k if r else None})
        return out
    except Exception as exc:  # noqa: BLE001 - never costs a delivery
        logger.warning("cfd openings missed: not attached (%s)", type(exc).__name__)
        return []


__all__ = ["KIND", "LAYERS_ALL", "LAYERS_FEWER", "LAYERS_NONE", "MAX_REGIONS", "NOT_MEASURED", "RULE", "VERSION",
           "attach", "build", "openings_missed", "wall_layer_state"]
