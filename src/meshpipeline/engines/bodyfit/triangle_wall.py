# Responsibility: INT-tmp1 / INT-tmp2 - the hex core's internal fluid wall when it is made of TRIANGLES (a triangle
# file's staged surface, or the inside wrap's wall): the staged fluid record of a triangle file, and the wall's
# separate passages read by the shared passage reading, each meshed passage written as a case of its own.
# Owns: which passages of a triangle wall are meshed (INS-40's rule, read by cad/fluid_passages), the files each
# meshed passage is written to (SPACE_WALLS_DIR, the CAD check's _passages/p0) and a point inside each.
# Boundaries: metres; reads the staging record's per-patch STLs; meshes nothing (engines/bodyfit/internal_run meshes
# each space; engines/bodyfit/internal_mesh.surface_from_wrap meshes a triangle wall).
# Collaborates with: engines/bodyfit/internal.py (the internal attempt), cad/fluid_passages.py (plan_staged, the
# reading every internal engine plans its passages by), cad/internal_surface.py (the staging record).
"""INT-tmp1: INTERNAL FLOW FROM A TRIANGLE FILE. The shared internal staging (cad/internal_surface) closes a triangle
file's fluid at the confirmed openings - a lid on each open end, the fluid's own side of a thick wall - and the hex core
meshes that staged wall: the triangles re-meshed to the plan's sizes with every edge over PLAN-cfd-10's 30 degrees kept
as an edge (as a clean external triangle file is, LAD-cfd-tmp15), then the layers and the core. When the staged wall
cannot be meshed the inside wrap builds the wall from the same file and openings (INS-54), as for a CAD part.

INT-tmp2: A TRIANGLE WALL OF SEVERAL SEPARATE PASSAGES. The inside wrap keeps every separate space it reaches as its own
closed piece (WRAP-7), and a triangle file can hold several closed passages; the hex core's wall step takes one closed
piece. The wall is read by the shared passage reading every internal engine plans by (cad/fluid_passages.plan_staged):
a passage no inlet opens into is not meshed and is told (INS-40) while the inlet's passage has an outlet; every other
passage with an opening is meshed in its own case and the meshes put side by side (LAD-cfd-25's spaces, INS-53), so
no opening the user confirmed is lost and no separate space stops the run.

INT-tmp3: AN OPENING INTO A POCKET OF A TRIANGLE WALL. The inside wrap can seal a mouth off from its passage into a
cup of its own (a 1.3 m housing: three outlets each in a closed pocket 0.0015% the passage's size). While a meshed
passage still holds an inlet and an outlet, such an opening is told and left out (as INS-40's), and the flow is meshed;
the shared refusal stands when no meshed passage carries the flow."""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

#: INT-tmp1: a triangle file's staged fluid wall is meshed by the hex core (internal flow)
RULE_TRIANGLE_FILE = "INT-tmp1"
#: INT-tmp2: a triangle wall of several separate passages is meshed passage by passage
RULE_PASSAGES = "INT-tmp2"
#: INT-tmp3: an opening into a closed pocket of a triangle wall is told and left out while the flow is meshed
RULE_POCKETS = "INT-tmp3"
#: INT-tmp4: a mouth the inside wrap sealed off into a thin pocket nested in the passage is told and left out with it
RULE_SEALED = "INT-tmp4"
#: INT-tmp3: what the user can do about an opening told for opening into a pocket
POCKET_WAY_OUT = "mark it as not an opening on the picture, or move it onto the passage, then run again"
#: the angle past which the re-mesh keeps an edge of a drawn surface as an edge (PLAN-cfd-10, as LAD-cfd-tmp15)
RIDGE_DEG = 30.0
#: where each meshed passage's own wall is written (one folder per passage, fluid_boundary.stl in each)
SPACE_WALLS_DIR = "_space_walls"
#: the CAD check's reading of the passages meshed when one was told and left out (engines/cad_fidelity.cad_reference)
CHECKED_PASSAGES_DIR = "_passages/p0"


def staged_fluid(ws: Path) -> dict:
    """INT-tmp1: the fluid record of a triangle file's staged wall (no CAD fluid solid): its volume from the closed
    staged boundary the case holds (fluid_boundary.stl, metres)."""
    vol = 0.0
    try:
        from meshpipeline.cad.stl_io import read_stl_solids
        solids = read_stl_solids(Path(ws) / "fluid_boundary.stl")
        T = np.concatenate([np.asarray(v, float).reshape(-1, 3, 3) for v in solids.values() if len(v)])
        vol = abs(float(np.einsum("ij,ij->i", T[:, 0], np.cross(T[:, 1], T[:, 2])).sum()) / 6.0)
    except (OSError, ValueError):
        logger.debug("hex core internal: the staged boundary's volume was not read", exc_info=True)
    return {"ok": True, "volume_m3": vol or None, "triangle_wall": True, "rule": RULE_TRIANGLE_FILE}


def _ray_hits(T: np.ndarray, o: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Distances along the ray o + t d (t > 0) at which it crosses the triangles T (Moller-Trumbore)."""
    e1, e2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
    p = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-30
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = o - T[:, 0]
    u = np.einsum("ij,ij->i", s, p) * inv
    q = np.cross(s, e1)
    v = (q @ d) * inv
    t = np.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)
    return t[hit]


def point_inside(T: np.ndarray, *, tries: int = 24) -> list[float] | None:
    """A point inside the closed triangle surface T (n, 3, 3): from the largest triangles, halfway to the next wall
    along the normal, kept when the surface winds once round it. None when none is found."""
    from meshpipeline.cad.fluid_passages import _winding
    T = np.asarray(T, float).reshape(-1, 3, 3)
    if len(T) < 4:
        return None
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    a = np.linalg.norm(n, axis=1)
    for k in np.argsort(-a)[:tries]:
        if a[k] <= 0:
            break
        c = T[k].mean(axis=0)
        nk = n[k] / a[k]
        for s in (-1.0, 1.0):
            d = s * nk
            t = _ray_hits(T, c, d)
            t = t[t > 1e-9 * max(1.0, float(np.abs(c).max()))]
            if not len(t):
                continue
            p = c + 0.5 * float(t.min()) * d
            if abs(_winding(T, p)) > 0.5:
                return [float(x) for x in p]
    return None


def _abs(ws: Path, p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ws / q


def _write_boundary(path: Path, group: dict[str, list], wall_name: str) -> None:
    """One passage as ONE ASCII STL, every patch a named solid (the wall first, then each opening)."""
    from meshpipeline.cad.stl_io import _write_solid
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for name in [wall_name, *sorted(n for n in group if n != wall_name)]:
            if group.get(name):
                _write_solid(fh, name, group[name])


def stranded_told(plan, intake_patches: list) -> dict[str, str]:
    """INT-tmp3: {opening: the sentence told} for the confirmed openings that open into a closed pocket (or a lid on
    nothing) of a triangle wall, when a passage meshed still holds an inlet and an outlet - the flow is meshed and
    those openings are told and left out, not the run refused. {} when the plan is refused for another reason (too
    many passages) or no meshed passage carries the flow, so the shared words stand."""
    from meshpipeline.cad.fluid_passages import MAX_PASSAGES
    if not plan.stranded or len(plan.meshed) > MAX_PASSAGES:
        return {}
    kind = {str(p.get("name")): str(p.get("type") or "") for p in intake_patches or [] if isinstance(p, dict)}
    flows = any({"inlet", "outlet"} <= {kind.get(n, "") for n in p.ports} for p in plan.meshed)
    if not flows:
        return {}
    return {str(n): f"{n}: {why}, so it was not meshed: {POCKET_WAY_OUT}" for n, why in sorted(plan.stranded.items())}


def _record_told(ws: Path, told: dict[str, str]) -> None:
    """INT-tmp3: the told pockets join the staging's passage record (PASSAGES_READ_FILE's not_meshed: the one list the
    gates, the manifest and the verdict hold the mesh to) and its refusal is lifted."""
    from meshpipeline.cad.fluid_passages import PASSAGES_READ_FILE
    p = Path(ws) / PASSAGES_READ_FILE
    try:
        d = json.loads(p.read_text())
        d["not_meshed"] = {**(d.get("not_meshed") or {}), **told}
        d["refusal"] = ""
        d["pockets_told"] = {"rule": RULE_POCKETS, "openings": sorted(told)}
        p.write_text(json.dumps(d, indent=1))
    except (OSError, ValueError):
        logger.warning("hex core internal (%s): the passage record was not updated", RULE_POCKETS, exc_info=True)


def nested_pockets(group: dict[str, list], wall: str, kinds: dict[str, str]) -> tuple[dict[str, list], dict[str, str]]:
    """INT-tmp4: (the passage without its nested pockets, {opening: the sentence told}). A pocket is a closed piece of
    the passage's wall, wound the same way as the passage (a second fluid, not a solid island), under POCKET_SHARE of
    its volume: the inside wrap sealed a mouth off from the passage and kept the thin slab behind the lid as a skin of
    its own (a 1.3 m housing: a 120 mm outlet behind a 0.6 mm slab). The pocket and the openings wholly on it are left
    out and told, while the passage left still holds an inlet and an outlet; otherwise the passage is returned as it
    was ({} told) and the wall gate says what is wrong."""
    from meshpipeline.cad.fluid_passages import POCKET_SHARE, _piece_labels, _signed_volume
    names = [n for n in group if len(group[n])]
    if not names:
        return group, {}
    T = np.concatenate([np.asarray(group[n], float).reshape(-1, 3, 3) for n in names])
    patch = np.concatenate([np.full(len(np.asarray(group[n]).reshape(-1, 9)), k) for k, n in enumerate(names)])
    _u, inv = np.unique(T.reshape(-1, 3).astype(np.float32), axis=0, return_inverse=True)
    piece = _piece_labels(np.asarray(inv).reshape(-1, 3), len(_u))
    if not len(piece) or int(piece.max()) == 0:
        return group, {}
    vol = np.array([_signed_volume(T[piece == k]) for k in range(int(piece.max()) + 1)])
    main = int(np.argmax(np.abs(vol)))
    pockets = [k for k in range(len(vol)) if k != main and vol[k] * vol[main] > 0
               and abs(vol[k]) < POCKET_SHARE * abs(vol[main])]
    if not pockets:
        return group, {}
    drop = np.isin(piece, pockets)
    told: dict[str, str] = {}
    for k, n in enumerate(names):
        on = patch == k
        if n != wall and on.any() and drop[on].all():
            share = 100.0 * sum(abs(vol[p]) for p in set(piece[on].tolist())) / abs(vol[main])
            told[n] = (f"{n}: its mouth is closed off from the passage behind it (it opens into a thin closed pocket "
                       f"{share:.2g}% the size of the passage), so it was not meshed: {POCKET_WAY_OUT}")
    left = {kinds.get(n, "") for k, n in enumerate(names) if n != wall and n not in told and (~drop[patch == k]).any()}
    if not {"inlet", "outlet"} <= left:
        return group, {}
    out = {n: [t for t, d in zip(np.asarray(group[n], float).reshape(-1, 3, 3).tolist(), drop[patch == k],
                                 strict=True) if not d]
           for k, n in enumerate(names) if n not in told}
    return out, told


def split_passages(ws: Path, rec: dict, intake_patches: list) -> dict:
    """INT-tmp2: the triangle wall's passages (cad/fluid_passages.plan_staged, which records PASSAGES_READ_FILE for the
    gates). Returns {"rec": the record the plan reads (openings only of the passages meshed), "spaces": [one dict per
    meshed passage, as internal_run.run_spaces reads them] when more than one is meshed, "told": [INS-40's sentences],
    "refusal": the shared staging's words when an opening opens into nothing a mesh can fill}. One passage and none
    told: the record unchanged."""
    from meshpipeline.cad.fluid_passages import passage_surfaces, plan_staged, write_passage
    ws = Path(ws)
    wall = str(rec.get("wall_name") or "wall")
    srcs = {k: str(_abs(ws, v)) for k, v in (rec.get("stls") or {}).items()}
    if "wall" not in srcs:
        return {"rec": rec}
    # the staged STLs carry the wall under "wall"; the reading names it by the record's wall name
    named = {(wall if k == "wall" else k): v for k, v in srcs.items()}
    plan = plan_staged(ws, named, wall, list(intake_patches or []))
    if plan is None or not plan.reading.read or not plan.meshed:
        return {"rec": rec}
    words = plan.refusal()
    stranded = stranded_told(plan, intake_patches) if words else {}
    if words and not stranded:
        return {"rec": rec, "refusal": words}
    told = [str(n) for n in plan.notes()] + list(stranded.values())
    groups = passage_surfaces(plan)
    # INT-tmp4: a mouth the wrap sealed off into a thin pocket of its own is told and left out with its pocket
    kinds = {str(p.get("name")): str(p.get("type") or "") for p in intake_patches or [] if isinstance(p, dict)}
    pocketed: dict[str, str] = {}
    for k, g in enumerate(groups):
        groups[k], got = nested_pockets(g, wall, kinds)
        pocketed.update(got)
    stranded = {**stranded, **pocketed}
    told += list(pocketed.values())
    if stranded:
        _record_told(ws, stranded)
    if len(plan.meshed) == 1 and not plan.no_inlet and not plan.left_out and not stranded:
        return {"rec": rec, "told": told}
    kept = {n for p in plan.meshed for n in p.ports} - set(pocketed)
    # the CAD check holds the mesh to the passages meshed (engines/cad_fidelity reads _passages/p0 when one is told)
    chk = ws / CHECKED_PASSAGES_DIR
    shutil.rmtree(chk, ignore_errors=True)
    for k, g in enumerate(groups, start=1):
        write_passage(g, chk, prefix=f"s{k}_")
    shutil.rmtree(ws / SPACE_WALLS_DIR, ignore_errors=True)
    # the plan reads the meshed passages' own patches only (a told passage's wall would swell its estimate)
    joined: dict[str, list] = {}
    for g in groups:
        for name, tris in g.items():
            joined.setdefault("wall" if name == wall else name, []).extend(tris)
    files = write_passage(joined, ws / SPACE_WALLS_DIR / "staged")
    out = {**rec, "openings": {k: v for k, v in (rec.get("openings") or {}).items() if k in kept},
           "roles": {k: v for k, v in (rec.get("roles") or {}).items() if k in kept},
           "stls": {k: Path(v).relative_to(ws).as_posix() for k, v in files.items()},
           "passages": {"rule": RULE_PASSAGES,
                        "meshed": [[n for n in p.ports if n not in pocketed] for p in plan.meshed],
                        "not_meshed": sorted({*plan.not_meshed(), *stranded}), "left_out": len(plan.left_out),
                        **({"pockets_told": {"rule": RULE_POCKETS, "openings": sorted(stranded)}}
                           if stranded else {}),
                        **({"sealed_mouths": {"rule": RULE_SEALED, "openings": sorted(pocketed)}}
                           if pocketed else {})}}
    vol = float(sum(p.volume for p in plan.meshed))
    if len(plan.meshed) == 1:
        # one passage meshed, the others told: the case's own wall is that passage's
        _write_boundary(ws / "fluid_boundary.stl", groups[0], wall)
        logger.info("hex core internal (%s): %s", RULE_PASSAGES, " ".join(told))
        return {"rec": out, "told": told, "volume_m3": vol}
    spaces = []
    for k, (p, g) in enumerate(zip(plan.meshed, groups, strict=True), start=1):
        rel = f"{SPACE_WALLS_DIR}/s{k}/fluid_boundary.stl"
        _write_boundary(ws / rel, g, wall)
        T = np.concatenate([np.asarray(v, float).reshape(-1, 3, 3) for v in g.values() if len(v)])
        spaces.append({"stl": rel, "openings": [n for n in p.ports if n not in pocketed], "point": point_inside(T),
                       "volume_m3": float(p.volume), "rule": RULE_PASSAGES})
    logger.info("hex core internal (%s): %d separate passages meshed one by one: %s", RULE_PASSAGES, len(spaces),
                json.dumps([s["openings"] for s in spaces]))
    return {"rec": out, "spaces": spaces, "told": told, "volume_m3": vol}


__all__ = ["CHECKED_PASSAGES_DIR", "POCKET_WAY_OUT", "RIDGE_DEG", "RULE_PASSAGES", "RULE_POCKETS", "RULE_SEALED",
           "RULE_TRIANGLE_FILE", "SPACE_WALLS_DIR", "nested_pockets", "point_inside", "split_passages", "stranded_told",
           "staged_fluid"]
