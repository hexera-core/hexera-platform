# Responsibility: Mesh the bodies of an assembly's mid-surface apart - each body's sewn faces in a file of its own,
# meshed by the shell mesh's own path in a forked child of its own, several at once - and put the meshes back together
# as one shell mesh, with the same answer on one core or many.
# Boundaries: no meshing decision of its own: each body is meshed exactly as a one-body part is (shell_adapter.mesh_shell);
# a mid-surface whose bodies share an edge or a corner is meshed whole, as before. What a body's mesh measures of itself
# (counts, notes, faces) is put together; what is measured on the whole mesh (its figures, the limits past, validity,
# the user's requirements asked against delivered) is measured again on the mesh put together.
# Collaborates with: engines/gmsh/shell_adapter.py (mesh_shell), engines/gmsh/shell_by_part.py (fork_map, workers),
# engines/shell_quality.py (measure), engines/shell_requirements.py (report), cad/midsurface.py (the record, its faces).
"""SHMESH-21k: AN ASSEMBLY'S BODIES ARE MESHED APART, SIDE BY SIDE.

A shell mesh joins nothing between bodies (bolts and bonds are made later), yet every step of the shell mesh works on
the whole model: on a 10-body, 2,330-face satellite look-alike gmsh's model-wide cuts and syncs (the washers' imprints,
the hole blocks: every one of them re-reads the whole model) and the size fields read at every point took 22 minutes
for faces gmsh alone meshes in 24 s. Meshed body by body each model is a tenth of the size, and the bodies run at once.
"""
from __future__ import annotations

import copy
import logging
import time
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: SHMESH-21k: on (False: the whole mid-surface meshed as one model, as before)
BY_BODY = True
#: the memory a body's child is planned to need, MB (its forked shell mesh and gmsh's model of one body)
BODY_WORKER_MB = 1200.0
#: SHMESH-21k: set in a body's own child (its mesh_shell meshes that body whole)
_IN_BODY = [False]
#: SHMESH-21k: THE BODIES SHARE THE MESH'S TIME - the shell mesh's own limit (shell_adapter._deadline_s: 900 s, or
#: less where the run must stop sooner) is the whole assembly's, not each body's: a body's limit is its share of the
#: faces times the cores, never over the whole's nor under BODY_FLOOR_S. Its meshing is priced as any mesh's is
#: (SHMESH-21e: a body whose work is priced past its share is given the price); what scales with the limit - the
#: trials (SHMESH-51o's GUARD_START/GUARD_TIME), the extra quality passes (SHMESH-100) - fits in its share. On a
#: 10-body, 2,330-face satellite look-alike each body took its own 900 s, so 10 bodies on 4 cores ran 27 minutes
BODY_FLOOR_S = 120.0


def groups(brep: Path | str, record: dict) -> list[tuple[str, list[int]]] | None:
    """The bodies of the mid-surface and their faces (indices in the file's face order), in order of each body's first
    face - or None when it is one body, a face's body is not known, or two bodies share an edge or a corner."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS_Shape
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    from meshpipeline.cad import midsurface as ms

    owners = list(record.get("surface_faces") or [])
    body_of_mid = {str(m.get("id")): str(m.get("body") or "") for m in record.get("mids") or []}
    bodies = [body_of_mid.get(str(o), "") for o in owners]
    if len(set(bodies)) < 2 or "" in bodies:
        return None
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(brep), BRep_Builder()):
        return None
    faces = ms._faces(shape)
    if len(faces) != len(owners):
        return None
    index = TopTools_IndexedMapOfShape()
    for f in faces:
        index.Add(f)

    def face_k(f) -> int | None:
        k = int(index.FindIndex(f)) - 1
        return k if 0 <= k < len(faces) else None

    for kind in (TopAbs_EDGE, TopAbs_VERTEX):
        m = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape, kind, TopAbs_FACE, m)
        for i in range(1, m.Extent() + 1):
            seen = set()
            for f in m.FindFromIndex(i):
                k = face_k(f)
                if k is None:
                    return None
                seen.add(bodies[k])
                if len(seen) > 1:
                    return None         # (two bodies share an edge or a corner: meshed whole)
    out: dict[str, list[int]] = {}
    for k, b in enumerate(bodies):
        out.setdefault(b, []).append(k)
    return list(out.items())


def write_bodies(brep: Path | str, record: dict, parts: list[tuple[str, list[int]]], folder: Path
                 ) -> list[tuple[Path, dict]]:
    """Each body's faces as a mid-surface file of its own (in `folder`/body_<n>/, one level below the run's surface,
    where the runner reads each body's clock) with its own record."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Compound, TopoDS_Shape

    from meshpipeline.cad import midsurface as ms

    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, str(brep), BRep_Builder())
    faces = ms._faces(shape)
    out = []
    for n, (body, ks) in enumerate(parts):
        d = Path(folder) / f"body_{n + 1}"
        d.mkdir(parents=True, exist_ok=True)
        comp = TopoDS_Compound()
        b = BRep_Builder()
        b.MakeCompound(comp)
        for k in ks:
            b.Add(comp, faces[k])
        path = d / ms.SURFACE_FILE
        BRepTools.Write_s(comp, str(path))
        rec = copy.deepcopy({k: v for k, v in record.items() if k not in ("mids", "bodies", "surface_faces", "sewn")})
        rec["surface_faces"] = [record["surface_faces"][k] for k in ks]
        rec["mids"] = [m for m in record.get("mids") or [] if str(m.get("body")) == body]
        rec["bodies"] = [x for x in record.get("bodies") or [] if str(x.get("body")) == body]
        rec["sewn"] = [x for x in record.get("sewn") or [] if str(x.get("body")) == body]
        out.append((path, rec))
    return out


def _area(rec: dict) -> float:
    return float(sum(float(m.get("area_mm2") or 0.0) for m in rec.get("mids") or []) or 1.0)


def _targets(target: dict | None, recs: list[dict]) -> list[dict | None]:
    """The user's element count shared out by the bodies' mid-surface areas (each body's own count, about)."""
    if not target or not int(target.get("elements") or 0):
        return [target] * len(recs)
    areas = [_area(r) for r in recs]
    tot = sum(areas)
    return [{**target, "elements": max(1, round(int(target["elements"]) * a / tot))} for a in areas]


def time_shares(faces: list[int], n_workers: int) -> list[float | None]:
    """SHMESH-21k: each body's limit, seconds (None: the shell mesh's own, when it has none): the whole's limit
    (shell_adapter._deadline_s) times the cores times the body's share of the faces, between BODY_FLOOR_S and the
    whole's."""
    from meshpipeline.engines.gmsh import shell_adapter as SA

    if SA.MESH_DEADLINE_S <= 0:
        return [None] * len(faces)
    whole = float(SA._deadline_s())
    tot = max(sum(faces), 1)
    return [round(min(whole, max(min(BODY_FLOOR_S, whole), whole * max(int(n_workers), 1) * f / tot)), 1)
            for f in faces]


def merge_values(vals: list) -> Any:
    """The bodies' values of one key together: dicts key by key, numbers added, lists joined, else the first."""
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    if all(isinstance(v, dict) for v in vals):
        keys: list = []
        for v in vals:
            keys += [k for k in v if k not in keys]
        return {k: merge_values([v.get(k) for v in vals]) for k in keys}
    if all(isinstance(v, bool) for v in vals):
        return all(vals)
    if all(isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool) for v in vals):
        return sum(vals)
    if all(isinstance(v, list) for v in vals):
        out: list = []
        for v in vals:
            out += v
        return out
    return vals[0]


def merge_meshes(meshes: list):
    """One ShellMesh of the bodies' meshes (their nodes and elements renumbered in body order; quads first)."""
    from meshpipeline.engines.shell_mesh import ShellMesh

    xyz, quads, trias, qw, tw, qm, tm, qp, tp = [], [], [], [], [], [], [], [], []
    node_wall, varies_q, varies_t, z_q, z_t = [], [], [], [], []
    notes: list[str] = []
    names: dict[str, str] = {}
    off = 0
    groups: dict[str, list] = {}
    nq_tot = sum(len(m.quads) for m in meshes)
    q_off = t_off = 0
    for m in meshes:
        nq = len(m.quads)
        xyz.append(np.asarray(m.xyz, dtype=float))
        quads.append(np.asarray(m.quads, dtype=np.int64).reshape(-1, 4) + off)
        trias.append(np.asarray(m.trias, dtype=np.int64).reshape(-1, 3) + off)
        w = np.asarray(m.wall, dtype=float)
        qw.append(w[:nq])
        tw.append(w[nq:])
        qm += list(m.mid[:nq])
        tm += list(m.mid[nq:])
        qp += list(m.part[:nq])
        tp += list(m.part[nq:])
        if m.node_wall is not None:
            node_wall.append(np.asarray(m.node_wall, dtype=float))
        else:
            nw = np.zeros(len(m.xyz))
            for els, ws in ((m.quads, w[:nq]), (m.trias, w[nq:])):
                for j in range(np.asarray(els).reshape(len(ws), -1).shape[1] if len(ws) else 0):
                    np.maximum.at(nw, np.asarray(els)[:, j], ws)
            node_wall.append(nw)
        v = np.zeros(m.n_elements, dtype=bool) if m.varies is None else np.asarray(m.varies, dtype=bool)
        varies_q.append(v[:nq])
        varies_t.append(v[nq:])
        z = np.zeros(m.n_elements) if m.zoffs is None else np.asarray(m.zoffs, dtype=float)
        z_q.append(z[:nq])
        z_t.append(z[nq:])
        for name, idx in (m.groups or {}).items():
            idx = np.asarray(idx, dtype=np.int64)
            groups.setdefault(name, []).append(np.where(idx < nq, idx + q_off, idx - nq + nq_tot + t_off))
        notes += [x for x in m.notes if x not in notes]
        names.update(m.part_names or {})
        off += len(m.xyz)
        q_off += nq
        t_off += len(m.trias)
    any_varies = any(m.varies is not None for m in meshes)
    any_z = any(m.zoffs is not None for m in meshes)
    any_nw = any(m.node_wall is not None for m in meshes)
    return ShellMesh(
        xyz=np.vstack(xyz), quads=np.vstack(quads), trias=np.vstack(trias),
        wall=np.concatenate(qw + tw), mid=qm + tm, part=qp + tp,
        groups={k: np.concatenate(v) for k, v in groups.items()},
        node_wall=np.concatenate(node_wall) if any_nw else None,
        varies=np.concatenate(varies_q + varies_t) if any_varies else None,
        zoffs=np.concatenate(z_q + z_t) if any_z else None,
        notes=notes, part_names=names)


def merge_applied(mesh, applied: list[dict], target: dict | None, requirements: dict | None) -> dict:
    """The plan as applied, for the mesh put together: the bodies' own records joined (merge_values), what is measured
    on a whole mesh measured again on it."""
    from meshpipeline.engines import shell_quality
    from meshpipeline.engines import shell_requirements as SR

    out = merge_values([{k: v for k, v in a.items() if k not in ("sizing", "places", "per_turn", "growth")}
                        for a in applied]) or {}
    for k in ("sizing", "places", "per_turn", "growth"):
        got = next((a[k] for a in applied if a.get(k) is not None), None)
        if got is not None:
            out[k] = got
    q = out.setdefault("quality", {})
    aims = bool(requirements and (requirements.get("limits") or requirements.get("rows")))
    q.update(shell_quality.measure(mesh, aims=aims))
    with_steps = [a.get("quality", {}).get("step_s") or {} for a in applied]
    if any(with_steps):
        # (the bodies ran side by side: each step's longest, not their sum)
        q["step_s"] = {k: max(float(s.get(k) or 0.0) for s in with_steps)
                       for k in dict.fromkeys(k for s in with_steps for k in s)}
    left = q.get("unfinished")
    if isinstance(left, dict) and isinstance(left.get("steps"), list):
        left["steps"] = list(dict.fromkeys(left["steps"]))
        rules = [a.get("quality", {}).get("unfinished", {}).get("rule") for a in applied]
        left["rule"] = "SHMESH-21i" if "SHMESH-21i" in rules else next((r for r in rules if r), "SHMESH-21j")
    for k in ("clock", "time_limit"):
        firsts = [a.get("quality", {}).get(k) for a in applied if a.get("quality", {}).get(k) is not None]
        if firsts:
            q[k] = firsts[0] if k == "clock" else max(firsts, key=lambda x: float((x or {}).get("limit_s") or 0)
                                                     if isinstance(x, dict) else 0)
    t = out.get("target")
    if isinstance(t, dict) and target:
        t["asked"] = target.get("elements", t.get("asked"))
        corr = [float((a.get("target") or {}).get("correction") or 1.0) for a in applied]
        t["correction"] = float(np.mean(corr)) if corr else 1.0
        t["built"] = int(mesh.n_elements)
    if requirements:
        asked = SR.report(mesh, requirements, out.get("sizing"), places=out.get("places"))
        if asked is not None:
            out["requirements"] = asked
    return out


def mesh_by_body(mesh_shell, brep: Path | str, record: dict, *, mm_per_unit: float, log: list | None,
                 target: dict | None, correction: float, requirements: dict | None):
    """SHMESH-21k: the mid-surface's bodies meshed apart and side by side (`mesh_shell(brep, record, **kw)` on each, in
    a forked child of its own), put back together: (mesh, applied) - or None when it is meshed whole (one body,
    bodies that touch, BY_BODY off, inside a body's own child). A body that fails fails the mesh, in its words."""
    from meshpipeline.engines import shell_progress as PROG
    from meshpipeline.engines.gmsh import shell_by_part as BP

    if not BY_BODY or _IN_BODY[0]:
        return None
    try:
        parts = groups(brep, record)
    except Exception as exc:  # noqa: BLE001 - not split: meshed whole, as before
        logger.info("shell mesh: the bodies were not split (%s); meshed whole", exc)
        parts = None
    if not parts:
        return None
    t0 = time.monotonic()
    folder = Path(brep).parent
    bodies = write_bodies(brep, record, parts, folder)
    aims = _targets(target, [r for _p, r in bodies])
    n_w = BP.workers(len(bodies), BP.MIN_ELEMENTS, worker_mb=BODY_WORKER_MB)
    shares = time_shares([len(ks) for _b, ks in parts], n_w)
    jobs = [(p, r, a, s_) for (p, r), a, s_ in zip(bodies, aims, shares, strict=True)]
    if PROG.active():
        PROG.step("shell_faces", f"Meshing the {len(jobs)} bodies side by side")
    logger.info("shell mesh: %d bodies meshed apart on %d core(s) (SHMESH-21k)", len(jobs), n_w)

    def one(job):
        from meshpipeline.engines.gmsh import shell_adapter as SA

        path, rec, aim, share = job
        _IN_BODY[0] = True
        if share is not None:
            SA.MESH_DEADLINE_S = share      # (this child's own: the body's share of the whole's limit)
        if n_w > 1:
            PROG.quiet()
        got_log: list = []
        try:
            mesh, applied = mesh_shell(path, rec, mm_per_unit=mm_per_unit, log=got_log, target=aim,
                                       correction=correction, requirements=requirements)
            return ("ok", mesh, applied, got_log)
        except (ValueError, EOFError) as exc:
            return ("error", f"{type(exc).__name__}: {exc}", None, got_log)
        finally:
            _IN_BODY[0] = False

    got = BP.fork_map(one, jobs, n_w)
    for (status, words, _a, _l), (body, _ks) in zip(got, parts, strict=True):
        if status != "ok":
            raise ValueError(f"{words} (body {body})")
    meshes = [g[1] for g in got]
    if log is not None:
        for g in got:
            log.extend(g[3])
    mesh = merge_meshes(meshes)
    applied = merge_applied(mesh, [g[2] for g in got], target, requirements)
    applied.setdefault("quality", {})["bodies"] = {
        "rule": "SHMESH-21k", "bodies": len(jobs), "cores": n_w, "limits_s": shares,
        "seconds": round(time.monotonic() - t0, 1), "elements": [int(m.n_elements) for m in meshes]}
    return mesh, applied


__all__ = ["BY_BODY", "BODY_WORKER_MB", "BODY_FLOOR_S", "time_shares", "groups", "write_bodies", "merge_values",
           "merge_meshes", "merge_applied", "mesh_by_body"]
