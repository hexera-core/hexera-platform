# Responsibility: The light viewer payload the Compare grid loads (contract workspace-v1, `/grid-surface`): the same
#   shape as a build's surface payload, thinned to at most GRID_MAX_FACES drawn faces so six builds load in seconds.
# Owns: the thinning (one vertex clustering over every patch at once, so neighbouring patches still meet) and carrying
#   every per-face measure onto the thinned faces (the worst of the faces each one stands for, so a bad face is never
#   thinned out of sight; a size by its mean).
# Boundaries: payload to payload, numpy only (it runs in the API as well as on the worker). It measures nothing new:
#   every number on a thinned face is one of the full payload's own. A payload already under the cap is returned as is.
# Collaborates with: api/v1/workspace/surface.py (serves and caches it), render/surface_extras.py (the measures'
#   families), engineer/ws_tools/checks_compare.py (makes it when a build ends).
from __future__ import annotations

import base64
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: the most faces the grid payload draws (spec F6: "about 300 k faces")
GRID_MAX_FACES = 300_000
#: clustering rounds before giving up on the cap (each one coarsens the grid by GROW)
ROUNDS = 12
GROW = 1.3
#: measures where a SMALLER value is the worse one when no `low` flag says so (fewer layers is worse)
_LOW_BY_KEY = {"layers"}
#: measures carried by their mean, not their worst (a size has no "bad" end)
_MEAN_BY_KEY = {"size", "first_layer_mm"}


def _faces_of_patch(p: Mapping) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """(points (n,3) float64, triangles (m,3) into those points, the drawn face each triangle comes from)."""
    if p.get("points_b64") and p.get("polys_b64"):
        pts = np.frombuffer(base64.b64decode(p["points_b64"]), dtype="<f4").astype(np.float64).reshape(-1, 3)
        recs = np.frombuffer(base64.b64decode(p["polys_b64"]), dtype="<u4").astype(np.int64)
        tris, owner, at, k = [], [], 0, 0
        # fan each polygon record [n, v0..vn-1]; vectorised by polygon size
        starts, sizes = [], []
        while at < len(recs):
            n = int(recs[at])
            starts.append(at + 1)
            sizes.append(n)
            at += n + 1
        starts_a, sizes_a = np.asarray(starts, dtype=np.int64), np.asarray(sizes, dtype=np.int64)
        for n in np.unique(sizes_a):
            if n < 3:
                continue
            rows = np.flatnonzero(sizes_a == n)
            V = recs[starts_a[rows][:, None] + np.arange(n)[None, :]]
            for j in range(1, n - 1):
                tris.append(np.stack([V[:, 0], V[:, j], V[:, j + 1]], axis=1))
                owner.append(rows)
            k += len(rows)
        if not tris:
            return None
        return pts, np.concatenate(tris), np.concatenate(owner)
    if p.get("positions_b64"):
        flat = np.frombuffer(base64.b64decode(p["positions_b64"]), dtype="<f4").astype(np.float64).reshape(-1, 3)
        m = len(flat) // 3
        return flat, np.arange(3 * m, dtype=np.int64).reshape(m, 3), np.arange(m, dtype=np.int64)
    return None


def _drawn_count(p: Mapping) -> int:
    for k in ("face_count", "tri_count"):
        v = p.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    return 0


def _cluster(P: np.ndarray, h: float, lo: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(cluster id per point, cluster centres): points snapped to a grid of spacing `h`, each cluster's centre the
    mean of its points."""
    key = np.floor((P - lo) / h).astype(np.int64)
    _u, cid = np.unique(key, axis=0, return_inverse=True)
    cid = cid.reshape(-1)
    n = int(cid.max()) + 1 if len(cid) else 0
    C = np.zeros((n, 3))
    for k in range(3):
        C[:, k] = np.bincount(cid, weights=P[:, k], minlength=n)
    C /= np.maximum(np.bincount(cid, minlength=n), 1)[:, None]
    return cid, C


def _thin(tris_g: np.ndarray, cid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(kept triangle rows, their cluster corners): triangles whose corners fall in three clusters, once each."""
    T = cid[tris_g]
    ok = (T[:, 0] != T[:, 1]) & (T[:, 1] != T[:, 2]) & (T[:, 0] != T[:, 2])
    rows = np.flatnonzero(ok)
    key = np.sort(T[rows], axis=1)
    _u, first = np.unique(key, axis=0, return_index=True)
    rows = rows[np.sort(first)]
    return rows, T[rows]


def grid_of(surface: Mapping, *, cap: int = GRID_MAX_FACES) -> dict:
    """The thinned payload: every patch keeps its name and type, its faces become the clusters' triangles, its
    per-face arrays are carried over (worst, or mean for a size). Under the cap the payload is returned as it is,
    with `grid: {"thinned": false}`."""
    t0 = time.monotonic()
    surf = dict(surface)
    patches = [p for p in surf.get("patches") or () if isinstance(p, Mapping)]
    total = sum(_drawn_count(p) for p in patches)
    if total <= cap:
        return {**surf, "grid": {"thinned": False, "faces": int(total)}}
    read = []
    for p in patches:
        got = _faces_of_patch(p)
        read.append(got)
    live = [(p, g) for p, g in zip(patches, read, strict=True) if g is not None]
    if not live:
        return {**surf, "grid": {"thinned": False, "faces": int(total)}}
    # one point list over every patch (offsets per patch), one clustering
    offs, P_all, T_all, own_all, pid = [], [], [], [], []
    base = 0
    for i, (_p, (pts, tris, owner)) in enumerate(live):
        offs.append(base)
        P_all.append(pts)
        T_all.append(tris + base)
        own_all.append(owner)
        pid.append(np.full(len(tris), i, dtype=np.int64))
        base += len(pts)
    P = np.concatenate(P_all)
    T = np.concatenate(T_all)
    owner = np.concatenate(own_all)
    patch_of = np.concatenate(pid)
    lo = P.min(axis=0)
    span = np.ptp(P, axis=0)
    # the first grid: about `cap` triangles over the surface's area (2 triangles per grid square on a surface)
    a = 0.5 * np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1)
    h = max(float(np.sqrt(2.0 * a.sum() / max(cap, 1))), float(span.max()) * 1e-6, 1e-12)
    rows = Tk = cid = C = None
    for _ in range(ROUNDS):
        cid, C = _cluster(P, h, lo)
        rows, Tk = _thin(T, cid)
        if len(rows) <= cap:
            break
        h *= GROW
    assert rows is not None and Tk is not None and C is not None
    qf = surf.get("quality_fields") if isinstance(surf.get("quality_fields"), Mapping) else None
    metrics = (qf or {}).get("metrics") or {}
    # every old triangle's new face: itself where it survived, else the nearest survivor of its own patch
    new_of_tri = np.full(len(T), -1, dtype=np.int64)
    new_of_tri[rows] = np.arange(len(rows))
    lost = np.flatnonzero(new_of_tri < 0)
    if len(lost):
        from scipy.spatial import cKDTree
        cen_new = C[Tk].mean(axis=1)
        cen_old = P[T[lost]].mean(axis=1)
        for i in range(len(live)):
            mine = np.flatnonzero(patch_of[rows] == i)
            want = lost[patch_of[lost] == i]
            if not len(want):
                continue
            if not len(mine):
                continue
            _d, j = cKDTree(cen_new[mine]).query(cen_old[np.searchsorted(lost, want)])
            new_of_tri[want] = mine[j]
    out_patches = []
    for i, (p, (_pts, _tris, _own)) in enumerate(live):
        mine = np.flatnonzero(patch_of[rows] == i)
        if not len(mine):
            continue
        used, local = np.unique(Tk[mine].ravel(), return_inverse=True)
        recs = np.empty((len(mine), 4), dtype="<u4")
        recs[:, 0] = 3
        recs[:, 1:] = local.reshape(-1, 3)
        q = {k: v for k, v in p.items() if k not in ("points_b64", "polys_b64", "positions_b64", "tri_count",
                                                       "face_count")}
        q.update(face_count=int(len(mine)),
                 points_b64=base64.b64encode(C[used].astype("<f4").tobytes()).decode("ascii"),
                 polys_b64=base64.b64encode(recs.tobytes()).decode("ascii"))
        out_patches.append((p, q, mine))
    # the per-face arrays, carried
    new_qf = None
    if qf is not None:
        src_rows = qf.get("patches") or {}
        new_rows: dict[str, dict] = {}
        pos_of_patch = {id(p): i for i, (p, _g) in enumerate(live)}
        for p, _q, mine in out_patches:
            name = str(p.get("name"))
            src = src_rows.get(name)
            if not isinstance(src, Mapping):
                continue
            i = pos_of_patch[id(p)]
            sel = np.flatnonzero(patch_of == i)                 # this patch's old triangles
            old_face = owner[sel]                                # their drawn face in the full payload
            to_new = new_of_tri[sel]
            local_new = np.full(len(rows), -1, dtype=np.int64)
            local_new[mine] = np.arange(len(mine))
            to_local = local_new[np.maximum(to_new, 0)]
            ok = (to_new >= 0) & (to_local >= 0)
            row: dict[str, Any] = {"count": int(len(mine))}
            for key, b64 in src.items():
                if not key.endswith("_b64") or key == "cell_faces_b64":
                    continue
                m = key[:-4]
                vals = np.frombuffer(base64.b64decode(b64), dtype="<f4").astype(np.float64)
                if len(vals) != int(src.get("count") or -1) or (len(old_face) and old_face.max() >= len(vals)):
                    continue
                v = vals[old_face[ok]]
                tgt = to_local[ok]
                got = np.full(len(mine), np.nan)
                md = metrics.get(m) if isinstance(metrics.get(m), Mapping) else {}
                if m in _MEAN_BY_KEY:
                    fin = np.isfinite(v)
                    tot, cnt = np.zeros(len(mine)), np.zeros(len(mine))
                    np.add.at(tot, tgt[fin], v[fin])
                    np.add.at(cnt, tgt[fin], 1.0)
                    got = np.where(cnt > 0, tot / np.maximum(cnt, 1.0), np.nan)
                else:
                    low = bool(md.get("low")) or m in _LOW_BY_KEY
                    (np.fmin if low else np.fmax).at(got, tgt, v)
                row[key] = base64.b64encode(got.astype("<f4").tobytes()).decode("ascii")
            new_rows[name] = row
        new_qf = {k: v for k, v in qf.items() if k not in ("patches", "layers")}
        new_qf["patches"] = new_rows
    out = {k: v for k, v in surf.items() if k not in ("patches", "quality_fields", "place_index")}
    out["patches"] = [q for _p, q, _m in out_patches]
    if new_qf is not None:
        out["quality_fields"] = new_qf
    if out.get("kind") == "stl":
        out["kind"] = "stl"      # the patches now carry points + polygons (polygon_response's own form)
    n = int(sum(len(m) for _p, _q, m in out_patches))
    out["grid"] = {"thinned": True, "faces": n, "from_faces": int(total), "spacing": float(h)}
    logger.info("grid payload: %d faces from %d in %.2fs", n, total, time.monotonic() - t0)
    return out


# ------------------------------------------------------------------------------- stored beside the viewer payload ----
# The grid is made once per build (when it ends, or the first time it is asked for) and kept in the object store next
# to the job's viewer payload: jobs/<job_id>/GRID_NAME. No database row - it lives and goes with the job's own objects.

GRID_NAME = "viewer_grid.json"


def grid_key(job_id: str) -> str:
    return f"jobs/{job_id}/{GRID_NAME}"


async def viewer_payload(job_id: str, db=None) -> dict | None:
    """The job's stored viewer payload (application/viewer_payload's artifact), or None when it has none. Raises
    only on a store that cannot be read (the caller says so)."""
    import asyncio
    import json
    import uuid

    from meshpipeline.application.viewer_payload import VIEWER_LOGICAL_KEY
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository

    async def _row(session):
        return await ArtifactRepository().get_by_logical_key(session, uuid.UUID(str(job_id)), VIEWER_LOGICAL_KEY)

    if db is not None:
        row = await _row(db)
    else:
        from meshpipeline.persistence.session import get_db
        async with get_db() as session:
            row = await _row(session)
    if row is None:
        return None
    raw = await asyncio.to_thread(lambda: get_object_store().get_bytes(object_key=row.storage_key))
    got = json.loads(raw)
    return got if isinstance(got, dict) else None


def _put_bytes(key: str, data: bytes, content_type: str) -> None:
    import os
    import tempfile
    from pathlib import Path

    from meshpipeline.contracts.object_storage import get_object_store
    fd, tmp = tempfile.mkstemp(suffix=Path(key).suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        get_object_store().upload_file(local_path=Path(tmp), object_key=key, content_type=content_type)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _put_json(key: str, body: dict) -> None:
    import json
    _put_bytes(key, json.dumps(body, separators=(",", ":")).encode("utf-8"), "application/json")


# A comparison's same-camera pictures (engineer/ws_tools/checks_compare), kept beside each build's job and served by
# GET /parts/{sid}/builds/{n}/compare/{name}.png, so a card carries a link, not the image.

PICTURE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")


def compare_picture_key(job_id: str, name: str) -> str:
    return compare_picture_key_at(f"jobs/{job_id}", name)


def compare_picture_key_at(prefix: str, name: str) -> str:
    """The picture's key in a build's folder (application/build_mesh.BuildMesh.prefix: a job's or a study build's)."""
    if not PICTURE_NAME.match(str(name)):
        raise ValueError("not a picture name")
    return f"{prefix}/compare/{name}.png"


def put_compare_picture(job_id: str, name: str, png: bytes) -> None:
    put_compare_picture_at(f"jobs/{job_id}", name, png)


def put_compare_picture_at(prefix: str, name: str, png: bytes) -> None:
    _put_bytes(compare_picture_key_at(prefix, name), png, "image/png")


def get_compare_picture(job_id: str, name: str) -> bytes | None:
    return get_compare_picture_at(f"jobs/{job_id}", name)


def get_compare_picture_at(prefix: str, name: str) -> bytes | None:
    """The stored picture, or None when there is none (a bad name is none)."""
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        key = compare_picture_key_at(prefix, name)
    except ValueError:
        return None
    store = get_object_store()
    if not store.exists(object_key=key):
        return None
    return store.get_bytes(object_key=key)


def put_json_at(key: str, body: dict) -> None:
    """A small JSON object put at `key` (a build's own marks and payloads)."""
    _put_json(key, body)


async def stored_grid(job_id: str, *, surface: Mapping | None = None, db=None) -> dict | None:
    """The job's grid payload: the cached one, else made now from its viewer payload's surface (or `surface`, when
    the caller has it already) and cached. None when the job has no surface."""
    async def load() -> Mapping | None:
        if surface is not None:
            return surface
        data = await viewer_payload(str(job_id), db=db)
        return (data or {}).get("surface") if data else None
    return await stored_grid_at(f"jobs/{job_id}", load, label=str(job_id))


async def stored_grid_at(prefix: str, load, *, label: str = "") -> dict | None:
    """A build's grid payload in its folder (`prefix`: a job's or a study build's, application/build_mesh): the cached
    one, else made now from the surface `load()` gives and cached. None when there is no surface."""
    import asyncio
    import json

    from meshpipeline.contracts.object_storage import get_object_store
    key = f"{prefix}/{GRID_NAME}"
    store = get_object_store()
    try:
        if await asyncio.to_thread(lambda: store.exists(object_key=key)):
            raw = await asyncio.to_thread(lambda: store.get_bytes(object_key=key))
            got = json.loads(raw)
            if isinstance(got, dict) and got.get("patches") is not None:
                return got
    except Exception:  # noqa: BLE001 - a cache that cannot be read is made again
        logger.info("grid payload cache unreadable for %s", label or prefix, exc_info=True)
    surface = await load()
    if not surface:
        return None
    from meshpipeline.render.surface_extras import for_workspace
    grid = await asyncio.to_thread(grid_of, for_workspace(surface))
    try:
        await asyncio.to_thread(_put_json, key, grid)
    except Exception:  # noqa: BLE001 - served uncached; the next ask makes it again
        logger.warning("grid payload not cached for %s", label or prefix, exc_info=True)
    return grid


__all__ = ["GRID_MAX_FACES", "GRID_NAME", "compare_picture_key", "compare_picture_key_at", "get_compare_picture",
           "get_compare_picture_at", "grid_key", "grid_of", "put_compare_picture", "put_compare_picture_at", "put_json_at",
           "stored_grid", "stored_grid_at", "viewer_payload"]
