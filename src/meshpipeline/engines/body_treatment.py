# Responsibility: A SHELL RUN THAT KEEPS SOME BODIES 3D (NOTE-spec4): the model spec says, body by body, shell, solid,
# solid (hex) or left out ("shell everything except the bottom plate, keep it solid"). The shell bodies are mid-surfaced
# and meshed by the shell run's own path; the solid bodies are meshed by the FEA solid path in the same model, with one
# numbering; a solid body bonded to a shell body is tied to it by the mixed route's join (SHLINK-4); bodies that are
# bolted or in contact are not tied - only joins written into the solver file join them (NOTE-spec11: never said
# joined when the file does not join them). Left-out bodies are not meshed. Every file the
# shell run writes is written, under the shell's names, and what was asked against what was made is kept for the result.
# Boundaries: runs inside the shell run's own process (engines/shell_run.run hands over when the workspace's spec keeps a
# body solid or leaves one out). Deterministic, no model, no store. One body that cannot be meshed as asked is mended
# there - made the next best way, or left out - and said; it never ends the run (the run's own fallbacks stand).
# Collaborates with: contracts/model_spec.py (the spec), cad/midsurface.py (the mid-surface), engines/gmsh/shell_adapter
# (the shell mesh), engines/mixed_run._solid_mesh (the solid bodies, by the FEA path), engines/mixed_mesh.py (the join
# and every solver's file), engines/shell_run.py (the record, the viewer's mesh).
"""SHELL BODIES AND SOLID BODIES IN ONE MODEL (NOTE-spec4)."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from meshpipeline.contracts import body_names as BN
from meshpipeline.contracts import model_spec as MS

logger = logging.getLogger(__name__)

RULE = "NOTE-spec4"
FOLDER = "_bodies"
#: what the result says, plainly
KEPT_WORDS = "{names} kept as a 3D solid ({tets:,} 10-node tetrahedra) in the same model as the shells."
HEX_NEXT_BEST = ("Hex was asked for {names}: it is meshed with 10-node tetrahedra instead - an all-hex mesh of a "
                 "milled body is not built yet.")
ORDER_NEXT_BEST = ("First-order elements were asked for {names}: the solid is meshed with 10-node (second-order) "
                   "tetrahedra, as 4-node tetrahedra are too stiff to trust.")
SHELL_ORDER_NEXT_BEST = ("Second-order shells were asked for {names}: they are first-order (CQUAD4 / CTRIA3), the only "
                         "shell elements written today.")
LEFT_OUT_WORDS = "{names} left out of the mesh, as asked."
#: NOTE-spec11: a bolted or contact body is not tied, and the file does not join it until its joins are written
NOT_TIED_WORDS = ("{names} not tied to the shells, as {they} bolted or in contact. Those joins are not in the solver "
                  "file yet, so the file does not join {them}: add them before you solve.")
TIED_WORDS = "{names} tied to the shells where they meet ({ties:,} ties)."
#: NOTE-39: a body kept solid that meets no shell it can be tied to is said - never a floating body delivered unsaid
NOT_JOINED_WORDS = ("{names} {does} not meet a shell edge or sit on a shell's face, so {it} {is_} in the model but "
                    "not tied to the shells: tie {obj} to {its} neighbours in your solver.")
SOLID_FAILED = ("{names} could not be meshed as a solid ({why}); {it} is meshed as a shell with the rest instead.")


def said_names(ids, spec: Mapping | None, names: Mapping[str, str] | None = None) -> dict[str, str]:
    """NOTE-52: each body as the Parts list names it - the spec's name, else the file's, else "part k" - never its
    id ("Part_6 tied to the shells" on a body named Block). Pure."""
    known = {**{str(k): str(v) for k, v in (names or {}).items() if v}, **BN.of_spec(spec)}
    return {str(pid): BN.said(str(pid), known) for pid in ids}


def _names(ids, names: Mapping[str, str]) -> str:
    ids = list(ids)
    got = [str(names.get(i) or i) for i in ids]
    return got[0] if len(got) == 1 else ", ".join(got[:-1]) + " and " + got[-1]


def solids_of(step: Path | str, mm_per_unit: float):
    """The file's solid bodies, Part_1..Part_N in OpenCASCADE's order - the order the check and the spec name them by -
    each with loose faces sewn first as the extraction sews them (SHELL-15)."""
    from meshpipeline.cad import fea_assembly as FA
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.cad.scout import read_cad

    shape = ms.solidify(read_cad(step), float(mm_per_unit))[0]
    return FA.solids(shape)


def _write(shapes: list, path: Path) -> Path:
    from OCP.BRepTools import BRepTools

    from meshpipeline.cad import midsurface as ms

    BRepTools.Write_s(ms._compound(shapes), str(path))
    return path


def _scaled(shapes: list, factor: float) -> list:
    if abs(factor - 1.0) < 1e-12:
        return list(shapes)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf

    tr = gp_Trsf()
    tr.SetScale(gp_Pnt(0, 0, 0), float(factor))
    return [BRepBuilderAPI_Transform(s, tr, True).Shape() for s in shapes]


def plan(spec: Mapping | None, ids: list[str]) -> dict[str, list[str]]:
    """Each body to its treatment: "shell", "solid" (solid and solid_hex), "out" - a body the spec says nothing of is a
    shell (the user asked for a shell run)."""
    t = MS.treatments(spec)
    out: dict[str, list[str]] = {"shell": [], "solid": [], "out": []}
    for pid in ids:
        v = t.get(pid, "shell")
        out["out" if v == "leave_out" else "solid" if v in ("solid", "solid_hex") else "shell"].append(pid)
    return out


def apply_thickness(mesh, spec: Mapping | None) -> dict[str, float]:
    """NOTE-spec1: a thickness the spec gives a shell body is that body's wall in every file (the measured wall stands
    elsewhere). Returns what was set, by body."""
    said = {k: float(v) for k, v in MS.per_body(spec, "thickness_mm").items()}
    if not said or not len(getattr(mesh, "part", []) or []):
        return {}
    parts = np.asarray(mesh.part, dtype=object)
    done = {}
    for pid, t in said.items():
        sel = parts == pid
        if sel.any():
            mesh.wall = np.asarray(mesh.wall, dtype=float).copy()
            mesh.wall[sel] = t
            if getattr(mesh, "varies", None) is not None:
                v = np.asarray(mesh.varies).copy()
                v[sel] = False
                mesh.varies = v
            done[pid] = t
    return done


def _ties_allowed(spec: Mapping | None, solid_ids: list[str], shell_ids: list[str]) -> list[str]:
    """The solid bodies the shells may be tied to: those with no bolted or contact join said to a shell body."""
    loose = set()
    for c in (spec or {}).get("connections") or []:
        if c.get("kind") in ("bolt", "contact"):
            a, b = (list(c.get("between") or []) + ["", ""])[:2]
            if a in solid_ids and b in shell_ids:
                loose.add(a)
            if b in solid_ids and a in shell_ids:
                loose.add(b)
    return [s for s in solid_ids if s not in loose]


def run(ws: Path, step: Path | str, *, mm_per_unit: float, source: str = "", target: dict | None = None,
        requirements: dict | None = None, spec: Mapping | None = None, names: Mapping[str, str] | None = None,
        told_first: list[str] | None = None) -> dict:
    """The shell run of a spec that keeps some bodies solid or leaves some out (module docstring). Writes the shell
    run's record (engines/shell_run.RECORD) and its files; returns the record. Never raises. `told_first`: lines said
    before the spec's own (NOTE-spec8: why bodies with no plate are kept solid)."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import mixed_mesh as mm
    from meshpipeline.engines import shell_progress as PROG
    from meshpipeline.engines import shell_run as SR
    from meshpipeline.engines.gmsh import shell_adapter as sa
    from meshpipeline.engines.mixed_run import _solid_mesh

    ws = Path(ws)
    started = time.time()
    PROG.start(ws)
    rec: dict = {"made": False, "mm_per_unit": float(mm_per_unit), "bodies_route": RULE}
    told: list[str] = [str(t) for t in told_first or [] if str(t or "").strip()]
    out = ws / SR.FOLDER
    out.mkdir(parents=True, exist_ok=True)
    try:
        solids = solids_of(step, mm_per_unit)
        ids = [f"Part_{k + 1}" for k in range(len(solids))]
        nm = said_names(ids, spec, names)
        p = plan(spec, ids)
        rec["treatments"] = p
        if p["out"]:
            told.append(LEFT_OUT_WORDS.format(names=_names(p["out"], nm)))
        if not p["shell"]:
            raise ValueError("no body is left to shell")
        # THE SHELL BODIES: mid-surfaced and meshed by the shell run's own path
        PROG.step("midsurface")
        shell_step = _write([solids[ids.index(i)] for i in p["shell"]], out / "shell_bodies.brep")
        record = ms.extract_file(shell_step, out, mm_per_unit=mm_per_unit)
        back = {f"Part_{k + 1}": pid for k, pid in enumerate(p["shell"])}
        for b in record.get("bodies") or []:
            b["body"] = back.get(str(b.get("body")), b.get("body"))
        rec.update(extract_s=round(time.time() - started, 1), advice=str(record.get("advice") or ""))
        if not record.get("surface_faces"):
            raise ValueError(SR.no_shell_why(record))
        t1 = time.time()
        shell, applied = sa.mesh_run(out, mm_per_unit=mm_per_unit, target=target, requirements=requirements)
        shell.part = [back.get(str(x), str(x)) for x in shell.part]
        rec["thickness_set"] = apply_thickness(shell, spec)
        orders = MS.per_body(spec, "element_order")
        second = [pid for pid in p["shell"] if orders.get(pid) == 2]
        if second:
            told.append(SHELL_ORDER_NEXT_BEST.format(names=_names(second, nm)))
        # THE SOLID BODIES: meshed by the FEA solid path, in millimetres, in the same model
        solid = None
        if p["solid"]:
            PROG.step("shell_thick")
            try:
                shapes = _scaled([solids[ids.index(i)] for i in p["solid"]], mm_per_unit)
                solid, sq = _solid_mesh(ms._compound(shapes), out / "solid", requirements)
                if sq.get("valid") is False or sq.get("fatal"):
                    raise ValueError("its solid mesh is not valid")
                solid.faces = _renamed_faces(solid.faces, p["solid"])
                rec["solid_quality"] = {k: sq.get(k) for k in ("elements", "valid", "fatal") if k in sq}
            except Exception as exc:  # noqa: BLE001 - local fix: those bodies become shells with the rest, said
                logger.warning("bodies run: the solid bodies were not meshed (%s: %s)", type(exc).__name__,
                               str(exc)[:200])
                told.append(SOLID_FAILED.format(names=_names(p["solid"], nm), why=_plain(exc),
                                                it="it" if len(p["solid"]) == 1 else "they"))
                return _again_as_shell(ws, step, mm_per_unit=mm_per_unit, source=source, target=target,
                                       requirements=requirements, spec=spec, solid=p["solid"], told=told,
                                       started=started)
            hexed = [pid for pid in p["solid"] if MS.treatments(spec).get(pid) == "solid_hex"]
            if hexed:
                told.append(HEX_NEXT_BEST.format(names=_names(hexed, nm)))
            first = [pid for pid in p["solid"] if orders.get(pid) == 1]
            if first:
                told.append(ORDER_NEXT_BEST.format(names=_names(first, nm)))
        rec["mesh_s"] = round(time.time() - t1, 1)
        SR.name_parts(shell, ws)
        PROG.step("writing")
        joined = _joined(shell, solid, p, spec, solids, ids, mm_per_unit, rec, told, nm)
        if solid is not None:
            exports = mm.write_all(ws, joined, units="m", source=source, stem="shell")
            faces = SR.write_msh(ws / SR.MSH, joined.shell, solid=solid, solid_part=joined.part)
        else:
            # (bodies only left out: the shell run's own files, exactly as a shell run writes them)
            from meshpipeline.engines import shell_writers as sw
            exports = sw.write_all(ws, shell, units="m", source=source)
            faces = SR.write_msh(ws / SR.MSH, shell)
        xyz_m = joined.shell.xyz / 1000.0
        c = joined.counts
        q = applied.get("quality") if isinstance(applied, dict) else None
        (ws / "shell_quality.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))
        rec.update(nodes=int(c["shell_nodes"] + c["solid_nodes"]), faces=faces, parts=SR.parts_of(joined.shell, faces),
                   bounds_m=[float(v) for v in (*xyz_m.min(axis=0), *xyz_m.max(axis=0))] if len(xyz_m) else None,
                   elements=int(joined.shell.n_elements + c["solid_elements"]), quads=int(len(joined.shell.quads)),
                   trias=int(len(joined.shell.trias)), walls_mm=sorted({round(float(w), 3) for w in joined.shell.wall}),
                   quality=q if isinstance(q, dict) else None,
                   exports={k: v for k, v in exports.items() if isinstance(v, dict)}, left_out={}, solid_bodies=0,
                   made=all((ws / f).exists() and (ws / f).stat().st_size > 0 for f in SR.FILES))
        if solid is not None:
            rec["kept_solid"] = {"regions": len(p["solid"]), "bodies": p["solid"], "counts": c,
                                 "words": KEPT_WORDS.format(names=_names(p["solid"], nm), tets=int(c["solid_elements"]))}
        if isinstance(applied, dict) and requirements:
            for key in ("requirements", "sizing", "count_set_aside", "places"):
                if applied.get(key):
                    rec[key] = applied[key]
        if isinstance(applied, dict) and isinstance(applied.get("target"), dict):
            rec["target"] = applied["target"]
        if not rec["made"]:
            rec["why"] = "the solver files could not all be written"
        for name in (ms.RECORD_FILE, ms.SURFACE_FILE):
            if (out / name).exists():
                (ws / (name if name != ms.RECORD_FILE else "shell.json")).write_bytes((out / name).read_bytes())
    except Exception as exc:  # noqa: BLE001 - the solid mesh is still delivered; the reason is kept
        logger.warning("bodies run: no shell mesh (%s: %s)", type(exc).__name__, str(exc)[:300])
        from meshpipeline.engines.gmsh.shell_adapter import said_words

        rec.update(made=False, why=said_words(exc) or f"the shell mesh could not be made ({type(exc).__name__}: "
                                                     f"{str(exc)[:160]})")
    rec["spec_told"] = told
    rec["seconds"] = round(time.time() - started, 1)
    rec["words"] = " ".join([SR.words(rec), *told]).strip()
    (ws / SR.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    _keep_outcome(ws, rec, told)
    return rec


def _plain(exc: BaseException) -> str:
    text = str(exc).strip()
    return text[:160] if text else type(exc).__name__


def _renamed_faces(faces: Mapping[str, np.ndarray], solid_ids: list[str]) -> dict[str, np.ndarray]:
    """The solid mesh's named faces by the bodies' own ids: the FEA path names one body's faces Face_k and several
    bodies' Part_j_Face_k in its own order (j-th solid body meshed)."""
    out = {}
    for name, v in faces.items():
        head, sep, tail = str(name).rpartition("_Face_")
        if sep and head.startswith("Part_") and head[5:].isdigit() and int(head[5:]) <= len(solid_ids):
            out[f"{solid_ids[int(head[5:]) - 1]}_Face_{tail}"] = v
        elif str(name).startswith("Face_") and len(solid_ids) == 1:
            out[f"{solid_ids[0]}_{name}"] = v
        else:
            out[str(name)] = v
    return out


def _joined(shell, solid, p: dict, spec, solids: list, ids: list[str], mm_per_unit: float, rec: dict,
            told: list[str], nm: Mapping[str, str]):
    """One model: the shells and the solid bodies, one numbering; the shells tied (SHLINK-4) to the solid bodies they
    are bonded to, where they meet - never to a body they are bolted to or in contact with."""
    from meshpipeline.engines import mixed_mesh as mm

    if solid is None:
        return mm.MixedMesh(shell=shell, solid=mm.SolidPart(xyz=np.zeros((0, 3)), tets=np.zeros((0, 10), dtype=np.int64)),
                            part="", ties=[], links=[], n_overlap=0)
    part = p["solid"][0]
    tie_to = _ties_allowed(spec, p["solid"], p["shell"])
    loose = [s for s in p["solid"] if s not in tie_to]
    if loose:
        told.append(NOT_TIED_WORDS.format(names=_names(loose, nm), they="it is" if len(loose) == 1 else "they are",
                                          them="it" if len(loose) == 1 else "them"))
    joined = None
    if tie_to:
        from meshpipeline.cad import fea_assembly as FA
        cut = [f for s in tie_to for f in FA._faces(_scaled([solids[ids.index(s)]], mm_per_unit)[0])]
        try:
            joined = mm.join(shell, solid, cut, part=part)
            if joined.notes:
                rec["join_notes"] = list(joined.notes)
            rec["overlap_split"] = mm.split_past_overlap(joined)
        except ValueError as exc:
            # no shell edge on a solid body's face: SHLINK-4 has nothing to tie (the face join below may)
            rec["join_why"] = str(exc)[:200]
    if joined is None:
        joined = mm.MixedMesh(shell=shell, solid=solid, part=part, ties=[], links=[], n_overlap=0)
    if tie_to:
        # NOTE-39: a solid body standing on a shell's face (a block on a base plate) is tied there (SHLINK-2)
        body_of = _body_of(solid, p["solid"])
        try:
            faced = mm.face_join(joined, body_of, allowed=tie_to)
        except Exception as exc:  # noqa: BLE001 - local fix: the edge ties stand, the body is said unjoined below
            logger.warning("bodies run: the face join was not made (%s: %s)", type(exc).__name__, str(exc)[:200])
            faced = {}
        if faced:
            rec["face_ties"] = faced
        per = mm.ties_by_body(joined, body_of)
        rec["ties_by_body"] = {s: int(per.get(s, 0)) for s in tie_to}
        held = [s for s in tie_to if per.get(s)]
        alone = [s for s in tie_to if not per.get(s)]
        if held:
            told.append(TIED_WORDS.format(names=_names(held, nm), ties=sum(per.get(s, 0) for s in held)))
        if alone:
            one = len(alone) == 1
            rec["not_joined"] = alone
            told.append(NOT_JOINED_WORDS.format(names=_names(alone, nm), does="does" if one else "do",
                                                it="it" if one else "they", is_="is" if one else "are",
                                                obj="it" if one else "them", its="its" if one else "their"))
    return joined


def _body_of(solid, solid_ids: list[str]) -> dict[int, str]:
    """NOTE-39: each solid node's body (1-based solid ids), from its named faces (_renamed_faces); {} for one body
    (every node is that body's)."""
    if len(solid_ids) < 2:
        return {}
    out: dict[int, str] = {}
    for name, nodes in (solid.faces or {}).items():
        head = str(name).rpartition("_Face_")[0]
        if head in solid_ids:
            for n in np.asarray(nodes).tolist():
                out.setdefault(int(n), head)
    return out


def _again_as_shell(ws: Path, step, *, mm_per_unit: float, source: str, target, requirements, spec, solid: list[str],
                    told: list[str], started: float) -> dict:
    """A solid body that could not be meshed: the run made again with it a shell (the next best, said)."""
    import copy
    again = copy.deepcopy(dict(spec or {}))
    for pid in solid:
        (again.setdefault("bodies", {}).setdefault(pid, {}))["treatment"] = "shell"
    rec = run(ws, step, mm_per_unit=mm_per_unit, source=source, target=target, requirements=requirements, spec=again)
    rec["spec_told"] = [*told, *rec.get("spec_told", [])]
    rec["words"] = " ".join([rec.get("words") or "", *told]).strip()
    from meshpipeline.engines import shell_run as SR
    (Path(ws) / SR.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    _keep_outcome(ws, rec, rec["spec_told"])
    return rec


#: what each ask in the spec became, for the result and the deck writer (beside model_spec.json)
OUTCOME_FILE = "model_spec_outcome.json"


def _keep_outcome(ws: Path, rec: Mapping, told: list[str]) -> None:
    """The lines the result says about the spec ("From your model: ..."), kept in the workspace and as the run's
    remarks; nothing when there is nothing to say."""
    if not told:
        return
    try:
        Path(ws, OUTCOME_FILE).write_text(json.dumps({"told": told, "made": bool(rec.get("made")),
                                                      "treatments": rec.get("treatments")}, indent=1))
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, "From your model: " + " ".join(told), by="model_spec", whole=True)
    except Exception as exc:  # noqa: BLE001 - the mesh is the result; the lines are a courtesy
        logger.info("bodies run: the outcome lines were not kept (%s)", type(exc).__name__)


__all__ = ["FOLDER", "OUTCOME_FILE", "RULE", "apply_thickness", "plan", "run", "solids_of"]
