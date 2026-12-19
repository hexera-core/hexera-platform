# Responsibility: The live FEA solid job on gmsh, meshed by the AI mesh engineer (engineer/session.py): the user's words and picks in, the engineer's plan line and report out, the best mesh delivered in the route's own files.
# Owns: the engineer's folder in the attempt workspace (and bringing it back for a change), writing the delivered mesh as the gmsh route's files (metres), and saying plainly why when no mesh could be made.
# Boundaries: no meshing decision of its own - the engineer decides, its route builds. There is no other FEA solid mesher behind it: a part it cannot mesh ends with the reason said. Only a shell the engineer reads in the user's words goes on, to the shell route, with the words unchanged.
# Collaborates with: engines/fea_driver.py (the chooser, and the shell route), engineer/session.py, engineer/routes/gmsh_fea.py, engineer/ports.py, contracts/narration.py, contracts/user_notes.py.
from __future__ import annotations

import asyncio
import json
import logging
import math
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from meshpipeline.engineer import record as REC

if TYPE_CHECKING:
    from meshpipeline.engineer.session import TurnOutcome

logger = logging.getLogger(__name__)

#: the engineer's folder in the attempt workspace: its thread (session.json), the part's scene, every build
ENGINEER_DIR = "engineer"
#: the engineer's lines in the live chat
OP_PLAN = "fea:engineer:plan"
OP_REPORT = "fea:engineer:report"
OP_STOPPED = "fea:engineer:stopped"
#: the line saying how a triangle file was made to close (cad/triangle_solid)
OP_TRIANGLES = "fea:engineer:triangles"
#: the engineer's thread restored for a change is looked for under the parent job's workspace on this machine
_ATTEMPT_GLOB = "generation_*/attempt_*"


# ------------------------------------------------------------------------------------------------ the user's turn
def _notes(state: Mapping | None) -> list[Mapping]:
    return [n for n in (state or {}).get("user_notes") or [] if isinstance(n, Mapping)]


def turn_input(state: Mapping | None, already_said: list[str]) -> tuple[str, list[dict[str, Any]]]:
    """(the words of this turn, the picks) from the run's notes: every note's words the engineer has not been given
    yet, in order, and the faces / marks they carry (marks in millimetres, the engineer's frame)."""
    from meshpipeline.contracts.user_notes import said

    given = set(already_said)
    words: list[str] = []
    picks: list[dict[str, Any]] = []
    for n in _notes(state):
        text = said(n).strip()
        if not text or text in given:
            continue
        given.add(text)
        words.append(text)
        for f in n.get("faces") or []:
            if isinstance(f, Mapping) and str(f.get("id") or ""):
                picks.append({"face": _face_id(f.get("id")), "label": str(f.get("label") or ""),
                              "said_with": text})
        m = n.get("mark")
        if isinstance(m, Mapping) and isinstance(m.get("center_m"), list | tuple):
            picks.append({"point": [float(v) * 1000.0 for v in m["center_m"]],
                          "radius_mm": float(m.get("radius_m") or 0.0) * 1000.0,
                          "ask": str(m.get("ask") or ""), "said_with": text})
    return "\n".join(words), picks


def _face_id(raw: Any) -> str:
    """The scene's face id (F<gmsh tag>) of a picked face (the console's Face_k / k)."""
    s = str(raw).strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    return f"F{int(digits)}" if digits else s


# ------------------------------------------------------------------------------------------- the engineer's folder
def _parent_folder(parent_job: str) -> Path | None:
    """The engineer's folder of the job a change was asked on, from that job's workspace on this machine or from its
    review seed (which carries the attempt's small files). None when it cannot be had."""
    if not parent_job:
        return None
    try:
        import meshpipeline.settings.runtime as rtcfg
        root = Path(rtcfg.WORKSPACE_BASE) / str(parent_job)
        found = sorted(root.glob(f"{_ATTEMPT_GLOB}/{ENGINEER_DIR}/session.json"))
        if found:
            return found[-1].parent
    except Exception:  # noqa: BLE001 - none found here: the seed below
        logger.info("fea engineer: no local workspace for %s", parent_job, exc_info=True)
    try:
        from dataclasses import replace

        import meshpipeline.settings.runtime as rtcfg
        from meshpipeline.artifact_keys import review_seed_key
        from meshpipeline.contracts.object_storage import get_object_store
        from meshpipeline.sandbox.safe_extract import default_limits, safe_extract_tar

        dest = Path(rtcfg.WORKSPACE_BASE) / ".engineer_seed" / str(parent_job)[:64]
        got = dest / "out" / "attempt" / ENGINEER_DIR
        if (got / "session.json").is_file():
            return got
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        tgz = dest / "seed.tar.gz"
        get_object_store().download_file(object_key=review_seed_key(str(parent_job)), destination=tgz)
        # the seed's own limits (application/review_seed.restore): it is at most a few GB of small files
        limits = replace(default_limits(), max_archive_bytes=max(tgz.stat().st_size + 1, 1),
                         max_total_uncompressed_bytes=3 * 1024 ** 3, max_file_bytes=1024 ** 3)
        safe_extract_tar(path=tgz, dest=dest / "out", limits=limits)
        tgz.unlink(missing_ok=True)
        return got if (got / "session.json").is_file() else None
    except Exception as exc:  # noqa: BLE001 - no thread to carry on: the change starts a fresh one, said so
        logger.info("fea engineer: the thread of %s was not restored (%s)", parent_job, type(exc).__name__)
        return None


def carry_over(parent: Path, here: Path) -> bool:
    """Copy the parent's engineer folder into this run's, with every path in its thread pointed at the copy."""
    try:
        shutil.copytree(parent, here, dirs_exist_ok=True)
        path = here / "session.json"
        s = json.loads(path.read_text(encoding="utf-8"))
        for b in (s.get("builds") or {}).values():
            for k in ("mesh_path", "facts_path", "arrays_path"):
                v = str(b.get(k) or "").replace("\\", "/")
                at = v.rfind("/builds/")
                if at < 0:
                    continue
                # the thread was written on another worker (or restored from the seed): the part from builds/ on
                moved = here / v[at + 1:]
                b[k] = str(moved) if moved.exists() else ""   # a file the seed left out (too big): not measured again
        path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001 - a fresh thread then
        logger.warning("fea engineer: the parent thread could not be carried over", exc_info=True)
        return False


def _sha256(path: str | Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _record_field(folder: Path, key: str):
    try:
        return json.loads((folder / "session.json").read_text(encoding="utf-8")).get(key)
    except Exception:  # noqa: BLE001 - no record yet
        return None


def _rename_commands(folder: Path, ids: dict[str, str]) -> None:
    """The record's commands with the part's ids renamed (the part was read again from the staged solid)."""
    path = folder / "session.json"
    s = json.loads(path.read_text(encoding="utf-8"))
    s["controls"] = REC.rename(s.get("controls") or [], ids)
    s.setdefault("renamed", []).append(ids)
    path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")


# ------------------------------------------------------------------------------------------------------- units
def staged_box(step: Path) -> tuple[list[float], float]:
    """The staged part's box and diagonal in its own unit (metres for FEA): a CAD solid's as gmsh reads it
    (engines/fea_driver._metre_box), a triangle surface's from its corners."""
    from meshpipeline.engines import fea_driver as FD
    if Path(step).suffix.lower() != ".stl":
        return FD._metre_box(step)
    from meshpipeline.cad.triangle_solid import read_triangles
    pts = read_triangles(Path(step)).reshape(-1, 3)
    box = [*map(float, pts.min(axis=0)), *map(float, pts.max(axis=0))]
    return box, math.dist(box[:3], box[3:])


def triangle_part(rec: Mapping) -> dict[str, Any]:
    """What the scene says of a part read from a triangle file (engineer/part_input.READINGS[SURFACE]) and what was
    done to close it, for Opus to read and say."""
    from meshpipeline.engineer.part_input import READINGS, SURFACE
    out: dict[str, Any] = {"read_as": SURFACE, "reading": READINGS[SURFACE],
                           "triangles": int(rec.get("triangles") or 0), "bodies": int(rec.get("bodies") or 0)}
    if rec.get("cavities"):
        out["sealed_cavities"] = int(rec["cavities"])
    words = [str(w) for w in rec.get("words") or [] if w]
    if words:
        out["closed_here"] = " ".join(words)
    return out


def _triangle_words(ws: Path, rec: Mapping) -> str:
    """The line a triangle file made to close (holes filled, or wrapped) is said once in the chat with, kept here as a
    remark on the result; "" for a file that closed as it was (it says nothing). drive_with says it."""
    words = " ".join(str(w) for w in rec.get("words") or [] if w)
    if not words:
        return ""
    try:
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, words, by="triangle_solid", whole=True)
    except Exception:  # noqa: BLE001
        logger.info("fea engineer: the triangle file's line was not kept as a remark", exc_info=True)
    return words


def mm_factor(scene_diag_mm: float, metre_diag: float) -> float:
    """Millimetres per unit of the engineer's reading so its frame is the product's metres x 1000 (snapped to a power
    of ten, as engines/fea_driver.staged_mm_per_unit does)."""
    if scene_diag_mm <= 0 or metre_diag <= 0:
        return 1.0
    ratio = 1000.0 * metre_diag / scene_diag_mm
    return 10.0 ** round(math.log10(ratio))


def surface_route(here: Path, step: Path, metre_diag: float, make_route) -> Any:
    """THE NEXT BEST READING OF A STAGED SOLID (17 Dec, "local fix, never fatal"): gmsh could not read its exact faces,
    so its own triangle surface (engineer/part_input.skin_of: the product's CAD reader) is read instead, in the run's
    millimetres, and the scene says so in a line. Raises when that cannot be read either."""
    import numpy as np

    from meshpipeline.engineer import part_input as PI
    from meshpipeline.engineer.gmsh_facts import surface_triangles

    skin = PI.skin_of(PI.PartInput(str(step)), here / "part_in")
    pts = surface_triangles(skin.path).reshape(-1, 3)
    k = mm_factor(float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))), metre_diag)
    route = make_route(Path(skin.path), k)
    route.part = PI.PartInput(skin.path, PI.SKIN, k).job()
    shutil.rmtree(here / "scene", ignore_errors=True)
    route.scene(here)
    return route


# ----------------------------------------------------------------------------------------------------- delivery
def final_check(rec: Mapping, facts: Mapping) -> list[dict]:
    """The product's final code check on a built mesh, run inside the engineer's loop (#1130, 16 Dec), on the build's
    shape figure (gmsh_facts, `fea`: the corner scaled Jacobian). An invalid element - the figure not above 0, or an
    inverted element - fails a mesh, as at the delivery gate (gmsh_runner.quality_shortfalls). Elements past the shape
    limit (under FEA_SCALED_JACOBIAN_LIMIT) are a catch too: the engineer tries a fix for them first, then delivers
    with them counted and said - never a refusal of the mesh. [] when it passes."""
    from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT

    q = dict(facts.get("quality") or {})
    misses = []
    try:
        worst = None if q.get("min") is None else float(q["min"])
    except (TypeError, ValueError):
        worst = None
    if worst is not None and worst <= 0.0:
        misses.append({"what": "invalid elements (scaled Jacobian not above 0)", "measured": worst, "floor": 0.0,
                       "op": ">"})
    elif worst is not None and worst < FEA_SCALED_JACOBIAN_LIMIT:
        misses.append({"what": f"elements past the shape limit (scaled Jacobian {FEA_SCALED_JACOBIAN_LIMIT:g})",
                       "measured": worst, "floor": FEA_SCALED_JACOBIAN_LIMIT, "op": ">="})
    if int(q.get("inverted") or 0):
        misses.append({"what": "inverted elements", "measured": int(q["inverted"]), "floor": 0, "op": "=="})
    return misses


def panel_numbers(build: Mapping) -> dict:
    """The right panel's numbers for the delivered mesh, read from the record (the same numbers the chat quotes):
    count, kind and order, the worst element's scaled Jacobian (its corner shape, #1130) and how many are past the
    shape limit, the size range, the growth."""
    n = dict(build.get("numbers") or {})
    size = dict(n.get("size_mm") or {})
    q = dict(n.get("quality") or {})
    worst = (n.get("worst_elements") or [None])[0] or {}
    return {"build": build.get("build_id"), "elements": n.get("elements") or build.get("elements"), "nodes": n.get("nodes"),
            "kinds": n.get("kinds"), "order": n.get("order"),
            "worst_shape": q.get("min"), "under_floor": n.get("under_floor"), "floor": n.get("floor"),
            "worst_where": {k: worst.get(k) for k in ("at_mm", "touches", "part") if worst.get(k)},
            "size_min_mm": size.get("min"), "size_median_mm": size.get("median"), "size_max_mm": size.get("max"),
            "growth_max": (n.get("growth") or {}).get("max"),
            # how far the boundary sits from the CAD, mm (engineer/cad_gap): largest, 95th percentile, where
            "gap_to_cad": {k: v for k, v in (n.get("gap_to_cad") or {}).items()
                           if k in ("max_mm", "p95_mm", "max_at_mm", "max_face", "over_bar_pct", "bar", "against")},
            # the engineer's own reading of the volume against the CAD's: the CAD check holds its own to it
            "volume": {k: v for k, v in (n.get("volume") or {}).items() if k in ("mesh_mm3", "cad_mm3", "off_pct")}}


def write_delivery(ws: Path, mesh_mm: Path, *, controls: list[dict], report: str, floor_check: Mapping | None = None,
                   panel: Mapping | None = None, named: list[Mapping] | None = None) -> dict:
    """The delivered engineer mesh (millimetres) as the gmsh route's files in the workspace, in metres: mesh.msh on
    the CAD's face tags, the decks (mesh.inp, .bdf, .cdb), quality.json with the figures the gates and the result read,
    and gmsh_spec.json. `named`: the faces the user named with a role (named_roles) - each group of that name carries
    its role in quality.json's groups, every other group is "free". Returns quality.json's figures."""
    import gmsh
    import numpy as np

    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT
    from meshpipeline.engines import fea_grading as FG
    from meshpipeline.engines import fea_quality, fea_writers
    from meshpipeline.engines.gmsh import driver as D
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    from meshpipeline.engines.gmsh.abaqus_deck import KINDS, non_tet

    source = "Hexera gmsh engine (Opus)"
    started = not gmsh.isInitialized()
    if started:
        gmsh.initialize(["-noenv"], interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("engineer_delivery")
        gmsh.merge(str(mesh_mm))
        gmsh.model.mesh.affineTransform([1e-3, 0, 0, 0, 0, 1e-3, 0, 0, 0, 0, 1e-3, 0])
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(ws / "mesh.msh"))
        gmsh.model.remove()
    finally:
        if started and gmsh.isInitialized():
            gmsh.finalize()
    mesh, cad = RT.load_run(ws)
    # hexahedra, prisms or pyramids beside (or instead of) tetrahedra: the engineer's hex route (abaqus_deck.KINDS)
    mixed = non_tet(mesh)
    groups, part_sets = named_groups(controls, mesh)
    try:
        RT.write_msh(mesh, cad, ws / "mesh.msh", keep_model=True)
        for name, g in groups.items():
            if g.get("faces"):
                # a named face group is a physical group: the deck writes it as a *SURFACE and *NSET alias
                gmsh.model.addPhysicalGroup(2, [int(f[5:]) for f in g["faces"]], name=name)
        try:
            deck = D._write_deck(gmsh, ws, discrete=False, source=source, by_tag=True)
        except Exception as exc:  # noqa: BLE001 - a mixed mesh's deck that cannot be written is said; the other files go
            if not mixed:
                raise
            (ws / "mesh.inp").unlink(missing_ok=True)
            deck = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        unv = _unv(gmsh, ws, controls, groups)
        if mixed:
            # gmsh's minSICN over every element kind (an extra figure in quality.json; the shape limit reads the
            # scaled Jacobian below)
            _types, tag_blocks, _n = gmsh.model.mesh.getElements(3)
            tags = np.concatenate([np.asarray(t, dtype=np.int64) for t in tag_blocks]) if len(tag_blocks) \
                else np.zeros(0, dtype=np.int64)
        else:
            etype = 11 if np.asarray(mesh.elements).shape[1] == 10 else 4
            tags, _n = gmsh.model.mesh.getElementsByType(etype)
        q = np.asarray(gmsh.model.mesh.getElementQualities(list(tags), "minSICN"), float) if len(tags) \
            else np.zeros(0)
        bounds = D._final_node_bounds(gmsh)
    finally:
        if gmsh.isInitialized() and gmsh.model.list():
            gmsh.model.remove()
        if cad is not None:
            cad.close()
        elif gmsh.isInitialized():
            gmsh.finalize()
    if mixed:
        order = 2 if any(KINDS[n].quadratic for n in np.unique(mesh.element_nodes).tolist()) else 1
    else:
        order = 2 if np.asarray(mesh.elements).shape[1] == 10 else 1
    # THE SHAPE LIMIT (#1130, 16 Dec): the corner scaled Jacobian, one limit for 4- and 10-node tets
    floor = FEA_SCALED_JACOBIAN_LIMIT
    if part_sets and (ws / "mesh.inp").is_file():
        # a named group of parts: an element set of the parts' element sets (Abaqus and CalculiX take a set by name)
        with open(ws / "mesh.inp", "a", encoding="ascii", newline="\n") as fh:
            for name, sets in part_sets.items():
                fh.write(f"*ELSET, ELSET={name}\n" + ", ".join(sets) + "\n")
    exports = fea_writers.write_all(ws, mesh, cad_names=deck.get("cad_face_names") or {},
                                    units=str(COMPLETED_MESH_UNIT.value), source=source, groups=groups)
    if unv:
        exports["unv"] = unv
    assembly = None
    if len(np.unique(np.asarray(mesh.element_volume))) > 1:
        # AN ASSEMBLY: every part its own set and property, every face Part_k_Face_j, the joints as set_joints says
        # (fea_assembly_deck); the one-mesh files above stand when that cannot be written, and say why
        assembly, deck, exports = _assembly_files(ws, mesh, controls, groups, deck, exports, source=source,
                                                  mixed=mixed, units=str(COMPLETED_MESH_UNIT.value))
    try:
        shape = fea_quality.measure(mesh)
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: gmsh minSICN stands in for the count, said
        logger.warning("engineer: the solver shape measures were not taken (%s)", type(exc).__name__)
        shape = {"error": f"the solver shape measures could not be taken ({type(exc).__name__}: {exc}); the "
                          f"counts read gmsh minSICN instead"[:300]}
    if mixed:
        jump, edges = _mixed_sizes(mesh, FG)
    else:
        ix = RT._Ix(mesh)
        jump = FG.size_jumps(ix.X, ix.C)
        edges = RT._edge_len(ix.X, ix.C)
    # elements past the shape limit: the corner scaled Jacobian under it (fea_quality.measure's count)
    over = (shape.get("over_limit") or {}).get("fea_min_scaled_jacobian")
    n_el, low = int(len(mesh.elements)), int(over) if over is not None else int((q < floor).sum())
    fatal = [f"{shape['fea_inverted']} inverted element(s) (Jacobian not above zero)"] if shape.get("fea_inverted") \
        else []
    if not fatal and shape.get("error") and len(q) and float(q.min()) <= 0.0:
        fatal = [f"{int((q <= 0.0).sum())} inverted element(s) (gmsh minSICN not above zero)"]
    figures = {
        "cells": n_el, "nodes": int(len(mesh.node_ids)), "element_order": order,
        "min_sicn": round(float(q.min()), 4) if len(q) else 0.0,
        "sicn_low_fraction": round(low / n_el, 6) if n_el else 1.0,
        # the shape limit and the elements past it (`sicn_floor`: the same value, for old readers)
        "fatal": fatal, "quality_bar": "fea", "shape_limit": floor, "sicn_floor": floor, "elements_under_floor": low,
        "bounds": bounds, "groups": {"free": "free", **_group_roles(groups, named)}, "default_group": "free",
        "default_group_used": True,
        "deck": deck, **({"fea_size_jump": jump} if jump else {}),
        **{k: shape.get(k) for k in ("fea_min_scaled_jacobian", "fea_max_jacobian_ratio", "fea_max_aspect_ratio",
                                     "fea_min_dihedral_deg", "fea_max_dihedral_deg", "fea_inverted") if k in shape},
        # only an invalid element fails an engineer mesh (gmsh_runner.quality_shortfalls, #1130). The engineer ran
        # its final check inside its loop; `floor` says what it found - elements past the shape limit it tried to
        # fix and could not, told to the user in the report ("one bad spot never ends a run")
        "fea": {"made_by": "engineer", "quality": shape, "exports": exports, "floor": dict(floor_check or {}),
                # the parts, how each pair is joined, every joint as written and the open-joint check
                **({"assembly": assembly} if assembly is not None else {})},
        "engineer": {"controls": controls, "report": report, "panel": dict(panel or {})},
        **({"gap_to_cad": dict((panel or {}).get("gap_to_cad") or {})} if (panel or {}).get("gap_to_cad") else {}),
    }
    (ws / "quality.json").write_text(json.dumps(figures, indent=1, default=float))
    median = float(np.median(edges)) if len(edges) else 0.0
    (ws / "gmsh_spec.json").write_text(json.dumps({
        "element_order": order, "size": {"mode": "absolute", "value": round(median, 9)}, "optimize": True,
        "made_by": "Opus", "controls": controls}, indent=1, default=str))
    return figures


#: millimetres per unit of the delivered mesh, by its unit
_MM_PER = {"m": 1000.0, "mm": 1.0}
#: what the files are when an assembly's own files cannot be written
_ONE_MESH = ("mesh.inp, .bdf and .cdb are the one-mesh files: the parts share their nodes where they touch, each "
             "part an element set (Volume_k), no contact or tie")


def _assembly_files(ws: Path, mesh, controls: list[dict], groups: dict, deck: dict, exports: dict, *, source: str,
                    mixed: bool, units: str) -> tuple[dict, dict, dict]:
    """An assembly's mesh.inp, .bdf and .cdb through fea_assembly_deck (engines/fea_engineer_joints.write), written
    aside and moved over the one-mesh files only once written. Returns (quality.json's fea.assembly, the deck's
    record, the exports). LOCAL FIX, NEVER FATAL: a writer that fails leaves the one-mesh file it would have
    replaced, and the reason is said."""
    import os
    import tempfile

    from meshpipeline.engines import fea_engineer_joints as J

    if mixed:
        return ({"written": "one mesh", "words": "the parts hold hexahedra, prisms or pyramids and the assembly files "
                                                 "(per-part sets, contact, ties) take tetrahedra only, so " + _ONE_MESH},
                deck, exports)
    tmp = Path(tempfile.mkdtemp(prefix=".assembly_", dir=ws))
    try:
        got = J.write(tmp, mesh, controls, groups=groups, units=units, source=source,
                      mm_per_unit=_MM_PER.get(units, 1000.0))
        out = dict(exports)
        said = []
        for solver, name in (("nastran", "mesh.bdf"), ("ansys", "mesh.cdb")):
            rec = got["exports"].get(solver) or {}
            if "error" in rec or not (tmp / name).is_file():
                # this solver's assembly file failed: its one-mesh file stays, said
                out[solver] = {**dict(exports.get(solver) or {}), "assembly_error": rec.get("error") or "not written"}
                said.append(f"the assembly's {name} could not be written ({rec.get('error') or 'not written'}); "
                            f"{name} is the one-mesh file")
                continue
            os.replace(tmp / name, ws / name)
            out[solver] = rec
        os.replace(tmp / "mesh.inp", ws / "mesh.inp")
        asm = {**got["assembly"], "written": "assembly", **({"notes": got["assembly"]["notes"] + said} if said else {})}
        return asm, got["deck"], out
    except Exception as exc:  # noqa: BLE001 - the one-mesh files written above stand; the reason is said
        logger.warning("engineer: the assembly files were not written (%s)", type(exc).__name__)
        return ({"written": "one mesh", "error": f"{type(exc).__name__}: {exc}"[:300],
                 "words": f"the assembly files could not be written ({type(exc).__name__}: {str(exc)[:160]}), so "
                          + _ONE_MESH}, deck, exports)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _unv(gmsh, ws: Path, controls: list[dict], groups: dict[str, dict] | None = None) -> dict:
    """mesh.unv (I-DEAS universal: Salome, Code_Aster, FEMAP, NX read it) from the model as delivered, its named
    groups as groups - faces and parts both (a part group is added as a volume group here, after the decks are
    written, so they are unchanged) - when an exports command asks for it; {} otherwise. A file gmsh cannot write is
    said, never fatal."""
    asked = {str(f).lower() for c in controls if c.get("op") == "exports" for f in c.get("formats") or []}
    if "unv" not in asked:
        return {}
    try:
        for name, g in (groups or {}).items():
            if g.get("volumes"):
                gmsh.model.addPhysicalGroup(3, [int(v) for v in g["volumes"]], name=name)
        gmsh.option.setNumber("Mesh.SaveGroupsOfNodes", 1)
        gmsh.option.setNumber("Mesh.SaveAll", 0)
        gmsh.write(str(ws / "mesh.unv"))
        return {"file": "mesh.unv", "units": "m", **_unv_names(groups or {})}
    except Exception as exc:  # noqa: BLE001 - the other files stand
        (ws / "mesh.unv").unlink(missing_ok=True)
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


#: code_aster reads a .unv group name to its first 8 characters ("fixed_end" is "fixed_en" there, with an alarm);
#: Salome, FEMAP and NX read the whole name. Seen 18 Dec running the delivered mesh.unv in code_aster 17.4.
ASTER_NAME_CHARS = 8


def _unv_names(groups: dict[str, dict]) -> dict:
    """The .unv record's words on group names code_aster cuts: {} when every name fits, else
    {"code_aster_names": {name: cut}, "note": words} - and the names that would read as one there."""
    cut = {n: n[:ASTER_NAME_CHARS] for n in groups if len(n) > ASTER_NAME_CHARS}
    if not cut:
        return {}
    seen: dict[str, list[str]] = {}
    for n in groups:
        seen.setdefault(n[:ASTER_NAME_CHARS], []).append(n)
    clash = [v for v in seen.values() if len(v) > 1]
    note = ("code_aster reads group names in mesh.unv to 8 characters: "
            + ", ".join(f"{n} is {c}" for n, c in cut.items()) + " there (Salome, FEMAP and NX read the whole name)")
    if clash:
        note += "; " + "; ".join(" and ".join(v) + f" read as one group ({v[0][:ASTER_NAME_CHARS]})" for v in clash) \
            + " - give them names that differ in the first 8 characters for code_aster"
    return {"code_aster_names": cut, "note": note}


def _group_roles(groups: Mapping[str, Any], named: list[Mapping] | None) -> dict[str, str]:
    """{group: role} of the delivered face groups: the role the user gave that name, else "free" (a group of Opus's own)."""
    roles = {deck_name(n.get("name")): str(n.get("role") or "free") for n in named or [] if isinstance(n, Mapping)}
    return {name: roles.get(name, "free") for name, g in groups.items() if g.get("faces")}


def deck_name(raw: Any) -> str:
    """A group's name as the solver files carry it (letters, digits, _; starting with a letter)."""
    name = "".join(ch if (ch.isascii() and (ch.isalnum() or ch == "_")) else "_" for ch in str(raw or "").strip())[:60]
    name = name or "group"
    return name if name[0].isalpha() else "G_" + name


# ------------------------------------------------------------------------------- the faces the user named with a role
#: THE FACES THE USER NAMED WITH A ROLE (19 Dec, Areen: every mesh goes through Opus): a support, load or contact the
#: user named in the chat before the plan (the intake's patches: their own name and its role, no faces) is Opus's to
#: place - it reads their words, picks and the part, and keeps each as a named group in the solver files (set_group).
#: The roles in the user's words
ROLE_WORDS = {"fixed": "a support (held fixed)", "load": "a load", "contact": "a contact face", "free": "a free face"}


def named_roles(state: Mapping | None) -> list[dict[str, str]]:
    """The faces the user named with a role, [{"name", "role"}] in the order said, each name once (the run's state or
    the session's intake_patches)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for p in (state or {}).get("intake_patches") or []:
        if not isinstance(p, Mapping):
            continue
        name = str(p.get("name") or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append({"name": name, "role": str(p.get("type") or p.get("role") or "").strip()})
    return out


def named_said(named: list[Mapping]) -> str:
    """The line that tells Opus the user's named faces ("" for none): it places them and keeps each as a group."""
    if not named:
        return ""
    rows = []
    for n in named:
        role = str(n.get("role") or "")
        row = f'"{n["name"]}" - {ROLE_WORDS.get(role, role or "named")}'
        if deck_name(n["name"]) != n["name"]:
            row += f" (in the files as {deck_name(n['name'])})"
        rows.append(row)
    return ("\n[The user named these places with a role (their own names): " + "; ".join(rows) + ". Keep each as a "
            "named group in the solver files with set_group under exactly that name, on the faces they mean: their "
            "words and picks say which - look at the part to find them, and ask in your reply only when you cannot "
            "tell. Loads and supports are applied by the user in their own solver: never make up a value for one.]")


#: the places a group can sit on (faces, parts; on the shell route also CAD edges and hole rims)
GROUP_PLACES = ("faces", "parts", "edges", "holes")


def with_named_check(check: Any, named: list[Mapping]) -> Any:
    """The build's final check with the named groups' rows added (named_misses on its commands and what it made): the
    check itself when nothing was named. One wrapper for every run that names faces - a single run, a study or family
    worker (application/study_workers)."""
    if not named:
        return check

    def checked(rec: Mapping, facts: Mapping) -> list[dict]:
        return [*(check(rec, facts) if check is not None else []),
                *named_misses(named, list(rec.get("controls") or []), list(rec.get("applied") or []))]
    return checked


def named_misses(named: list[Mapping], controls: list[Mapping], applied: list[Mapping] | None = None) -> list[dict]:
    """The final check's rows for a build that lacks a group the user named: one per name with no set_group on a place
    (faces, parts, edges, holes) under it - and, when the build says which groups it made (its applied rows), none of
    them made. [] when every one is there."""
    have = {deck_name(c.get("name")) for c in controls or []
            if isinstance(c, Mapping) and c.get("op") == "group" and any(c.get(k) for k in GROUP_PLACES)}
    rows = [r for r in applied or [] if isinstance(r, Mapping) and r.get("op") == "group" and r.get("name")]
    if rows:
        have &= {deck_name(r.get("name")) for r in rows if r.get("done")}
    return [{"what": f'the group the user named "{n["name"]}" is not in the solver files (set_group)',
             "measured": 0, "floor": 1, "op": ">="}
            for n in named if deck_name(n["name"]) not in have]


def named_groups(controls: list[dict], mesh) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """The engineer's group commands (set_group) as the writers take them: ({name: {"faces": [Face_k...]} or
    {"volumes": [tag...]}}, {name: the deck's element sets of its parts}). A later group of the same name wins; a
    name is made a deck name (letters, digits, _)."""
    import numpy as np

    vols = sorted({int(v) for v in np.asarray(mesh.element_volume).tolist()})
    groups: dict[str, dict] = {}
    part_sets: dict[str, list[str]] = {}
    for c in controls:
        if c.get("op") != "group":
            continue
        name = deck_name(c.get("name"))
        if c.get("faces"):
            groups[name] = {"faces": [f"Face_{int(str(f)[1:])}" for f in c["faces"]]}
            part_sets.pop(name, None)
        elif c.get("parts"):
            tags = [int(str(p)[1:]) for p in c["parts"] if int(str(p)[1:]) in vols]
            if tags:
                groups[name] = {"volumes": tags}
                part_sets[name] = (["solid"] if len(vols) == 1
                                   else [f"Volume_{vols.index(t) + 1}" for t in tags])
    return groups, part_sets


def _mixed_sizes(mesh, FG) -> tuple[dict, Any]:
    """(the size-jump figures over the tetrahedra, the corner edge lengths of every element) of a mesh holding
    hexahedra, prisms or pyramids (the region tools' rows are for tetrahedra only)."""
    import numpy as np

    from meshpipeline.engines.gmsh.abaqus_deck import EDGES, KINDS

    ids = np.asarray(mesh.node_ids, np.int64)
    row = np.full(int(ids.max()) + 1, -1, np.int64)
    row[ids] = np.arange(len(ids))
    X = np.asarray(mesh.xyz, float)
    el = np.asarray(mesh.elements, np.int64)
    en = np.asarray(mesh.element_nodes, np.int64)
    lengths = [np.zeros(0)]
    tets = [np.zeros((0, 4), np.int64)]
    for n, kind in KINDS.items():
        c = row[el[en == n][:, :kind.corners]]
        if not len(c):
            continue
        lengths.extend(np.linalg.norm(X[c[:, a]] - X[c[:, b]], axis=1) for a, b in EDGES[kind.family])
        if kind.family == "tet":
            tets.append(c)
    t = np.concatenate(tets)
    return (FG.size_jumps(X, t) if len(t) else {}), np.concatenate(lengths)


#: what the engineer's build makes, by the element kind it set (op "elements"), for the run box's engine row
_MAKES = {"hexahedra": "Hex mesh (hexahedra where the part is made of blocks)",
          "hexahedra_by_splitting": "Hex mesh (all hexahedra)"}
OP_ENGINE = "engineer:engine"


def engine_chosen(session: Any) -> tuple[str, str]:
    """The engine the engineer settled on and why, for the run box's "Choosing the engine": what it makes, and the
    engineer's own reason when it gave one (set_engine's `meaning`, through the words guard), else what the engine is
    good at. Read when its first build starts - before that there is none, and nothing is said."""
    from meshpipeline.contracts import narration as N
    from meshpipeline.contracts.display_names import MESH_ENGINE_WHY, engine_builds

    engine = str(session.s.get("engine") or "")
    kinds = [str(c.get("kind") or "") for c in session.s.get("controls") or [] if c.get("op") == "elements"]
    name = engine_builds("gmsh") if engine == "shell" else _MAKES.get(kinds[-1] if kinds else "", "Tetrahedral mesh")
    why = N.plain(N.model_note(str(session.t.get("engine_meaning") or ""))) or MESH_ENGINE_WHY["gmsh"]
    return name, why.rstrip(".")


def is_engineer_workspace(ws: str | Path) -> bool:
    """A run the engineer delivered (its quality.json says so)."""
    try:
        q = json.loads((Path(ws) / "quality.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return (q.get("fea") or {}).get("made_by") == "engineer"


def engineer_results(ws: str | Path) -> dict | None:
    """The result block of a mesh the engineer delivered (the viewer's `fea`): the panel's numbers from the record
    (count, kind and order, worst element and how many under the floor, size range, growth), the check's rows and
    the solver files. None when this is not the engineer's run."""
    try:
        q = json.loads((Path(ws) / "quality.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    fea = q.get("fea") or {}
    if fea.get("made_by") != "engineer":
        return None
    from meshpipeline.contracts.decision_record import limit_met
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT, export_units_words
    from meshpipeline.engines.verdict_limits import words

    panel = dict((q.get("engineer") or {}).get("panel") or {})
    cells = int(panel.get("elements") or q.get("cells") or 0)
    order = int(panel.get("order") or q.get("element_order") or 1)
    kinds = dict(panel.get("kinds") or {})
    noun = "tets" if not kinds or set(kinds) == {"tetrahedra"} else "elements"
    element_words = f"{'quadratic' if order > 1 else 'linear'} {noun}"
    from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT

    # THE SHAPE LIMIT (#1130, 16 Dec): the corner scaled Jacobian, the same figure the chat's quality line, the build's
    # facts and the checklist read. Only an inverted element gates; elements past the limit are counted and said
    floor = FEA_SCALED_JACOBIAN_LIMIT
    worst = panel.get("worst_shape") if panel.get("worst_shape") is not None else q.get("fea_min_scaled_jacobian")
    rows = []
    for r in ({"key": "fea_inverted", "label": "Inverted elements", "op": "==", "limit": 0,
               "measured": q.get("fea_inverted")},
              {"key": "fea_min_scaled_jacobian", "label": "Worst scaled Jacobian (its corner shape, 1 is perfect)",
               "op": ">=", "limit": FEA_SCALED_JACOBIAN_LIMIT, "measured": q.get("fea_min_scaled_jacobian")}):
        ok = limit_met(r.get("measured"), str(r["op"]), r.get("limit")) if r.get("limit") is not None else None
        rows.append({**r, "ok": ok, "gating": r["key"] == "fea_inverted", "words": words(r)})
    met = (fea.get("floor") or {}).get("met", True)
    return {
        "title": "FEA mesh", "made_by": "engineer", "elements": cells, "element_words": element_words,
        "summary": f"{cells:,} {element_words}, a solid mesh.",
        "typical_size_mm": panel.get("size_median_mm"),
        "panel": {"elements": cells, "nodes": panel.get("nodes"), "element_words": element_words, "worst_shape": worst,
                  "floor": floor,
                  "under_floor": panel.get("under_floor"), "worst_where": panel.get("worst_where") or {},
                  "size_min_mm": panel.get("size_min_mm"), "size_median_mm": panel.get("size_median_mm"),
                  "size_max_mm": panel.get("size_max_mm"), "growth_max": panel.get("growth_max")},
        "check": {"outcome": "pass" if met and not q.get("fatal") else "note", "rows": rows,
                  "words": "" if met else (fea.get("floor") or {}).get("note") or ""},
        "exports": fea.get("exports") or {},
        "units": {"mesh": COMPLETED_MESH_UNIT.value, "words": export_units_words()},
    }


# ---------------------------------------------------------------------------------------------------------- run
async def _say(publish: Any, text: str, op_id: str, quoted: list[str]) -> None:
    from meshpipeline.contracts import narration as N
    try:
        await N.asay(publish, text, op_id=op_id, quoted=quoted)
    except Exception:  # noqa: BLE001 - a line not shown never costs the run
        logger.info("fea engineer: a chat line was not published", exc_info=True)


class EngineerJob:
    """What one kind of job gives the engineer's run (engines/fea_engineer.drive_with): its purpose, the staged part
    it reads, the route that builds it, the final code check, the first words when nothing was said, how the chosen
    mesh is delivered, and the plain sentences when no mesh can be made. FEA's below; CFD's in engines/cfd_engineer."""

    purpose = "fea"
    route_name = "gmsh"
    first_words = "Mesh this part for FEA."
    failure_marker = "fea_build_failed"
    hands_off = True        # a shell read in the user's words goes to the shell route (FEA only)
    picks_engine = True     # the engine is chosen as it designs (FEA); a CFD run's is settled before it starts
    #: the faces the user named with a role (named_roles; drive_with sets them for the run)
    named: list[dict[str, str]] = []
    no_part = ("The part's solid did not reach the mesher, so no mesh was made. Please upload the file again.")
    unreadable = ("gmsh could not read this part, so no mesh was made. Re-exporting it from your CAD tool as STEP "
                  "usually fixes this.")
    no_mesh = ("gmsh could not mesh this part, not even with one plain size everywhere. That usually means the CAD has "
               "a defect, such as faces that overlap or do not close. Repairing or re-exporting it should fix it.")
    #: a triangle file that could be neither closed nor wrapped (cad/triangle_solid): the reason follows
    triangles_open = ("Your triangle file does not close into a solid, and I could not close it here: {why}. Export it "
                      "again as a closed (watertight) STL, or as a STEP, and upload it in this chat.")

    def stage(self, ws: Path) -> dict | None:
        """FEA FROM A TRIANGLE FILE (cad/triangle_solid, 18 Dec): with no CAD solid staged, the staged triangle surface
        is checked for closing, made to close (holes filled, else wrapped) and built into its solid. Its record, or
        None for a CAD part (nothing done)."""
        if self.purpose != "fea":
            return None
        from meshpipeline.cad import triangle_solid as TS
        return TS.stage(ws)

    async def find(self, ws: Path, state: Any, *, publish: Any, job_id: str, source_path: str = "") -> str:
        """What the job must find before the engineer reads the part (CFD inside a part: the fluid): "" when found
        or nothing to find, else the plain words the run stops with (a fact about the part the user settles)."""
        return ""

    def turn_facts(self, ws: Path) -> str:
        """A line of what this run found (find), put after the run's first words for the engineer; "" for none."""
        return ""

    def staged(self, ws: Path) -> Path | None:
        """The staged part: a CAD solid, or - for a closed triangle file - the triangle surface itself, which the
        engineer reads as the chat read it (its faces split at the surface's folds, the same F numbers the talk used);
        the faceted solid built from it serves the run's other readers."""
        from meshpipeline.cad import triangle_solid as TS
        from meshpipeline.engines import fea_driver as FD
        if TS.reads_triangles(ws):
            return Path(ws) / TS.SURFACE_FILE
        return FD.staged_solid(ws)

    def prepare(self, ws: Path) -> dict[str, Any]:
        """MESH-1 on the staged solid before the engineer reads it, as engines/fea_driver.drive does (17 Dec: a
        SolidWorks IGES is loose faces - the engineer's run read them with no solid and could fill nothing): the
        scene's facts say what it found (engineer/part_input.faces_to_solid). A triangle file has no loose faces."""
        from meshpipeline.cad import triangle_solid as TS
        from meshpipeline.engineer.part_input import faces_to_solid
        if TS.reads_triangles(ws):
            return {}
        return faces_to_solid(ws)

    def to_metres(self, ws: Path) -> float:
        """The staged file's unit in metres (the FEA solid is staged in metres)."""
        return 1.0

    def route(self, cad: Path, k: float, *, ws: Path, state: Any, job_id: str) -> Any:
        from meshpipeline.engineer.routes.gmsh_fea import GmshFea
        return GmshFea(cad, k)

    def final_check(self, rec: Mapping, facts: Mapping) -> list[dict]:
        return final_check(rec, facts)

    def deliver(self, ws: Path, mesh_path: Path, *, build: Mapping, report: str, floor: Mapping,
                delivered: str) -> None:
        write_delivery(ws, mesh_path, controls=list(build.get("controls") or []), report=report, floor_check=floor,
                       panel={**panel_numbers(build), "build": delivered}, named=self.named)
        (ws / "fea_passes.json").write_text(json.dumps({"passes": [], "delivered": "engineer",
                                                        "build": delivered}, indent=1))


async def drive(workspace, state, *, job_id: str, publish, run, source_path: str = ""):
    """engines/fea_driver.drive's contract, the engineer meshing. When no mesh can be made the run ends with the
    reason said in plain words and what would fix it; a shell read in the user's words goes to the shell route."""
    return await drive_with(workspace, state, job_id=job_id, publish=publish, run=run, source_path=source_path,
                            kind=EngineerJob())


def asked_words(session) -> str:
    """What a run says when Opus asked the user instead of building: its question, the readings it offered, whether
    the last mesh is kept, and that an answer here builds it."""
    t = getattr(session, "t", None) or {}
    q = str(t.get("question") or "").strip() or "Could you say a little more about what you want from the mesh?"
    readings = [str(r).strip() for r in t.get("readings") or [] if str(r).strip()]
    lines = [q, *(f"- {r}" for r in readings)]
    kept = (session.s.get("builds") or {}).get(str(session.s.get("delivered") or ""))
    lines.append(("Your last mesh is unchanged. " if kept else "") + "Answer here and I will build it.")
    return "\n".join(lines)


def salvage_turn(session) -> TurnOutcome | None:
    """THE BEST VALID BUILD OF A TURN THAT FAILED (NODE-2): when the engineer's turn raised after a build came out
    valid, that build is delivered as the turn's outcome, with the fault said - never "nothing was delivered" over a
    mesh on disk. None when the turn built nothing valid."""
    from meshpipeline.engineer.session import TurnOutcome
    best = (getattr(session, "t", None) or {}).get("best")
    b = (session.s.get("builds") or {}).get(str(best)) if best else None
    if not b or not b.get("ok") or not b.get("mesh_path") or not Path(str(b["mesh_path"])).exists():
        return None
    out = TurnOutcome()
    session._mark_delivered(out)
    try:
        session.save()  # the turn saved before this delivery was marked
    except Exception:  # noqa: BLE001 - the delivery stands; the record catches up on the next turn
        logger.warning("fea engineer: the salvaged delivery was not saved to the record", exc_info=True)
    out.messages = [f"Opus stopped partway because of a fault on our side. The best mesh it had built (build {best}) "
                    "is delivered as it stands. Ask for a change and Opus carries on from it."]
    return out


async def drive_with(workspace, state, *, job_id: str, publish, run, source_path: str = "", kind: EngineerJob):
    """One engineer run of any kind of job (`kind`): the talk's record restored, the part read, the turn, the
    mesh delivered - or the run ends with the reason said in plain words."""
    from meshpipeline.engineer.ports import router_checker, router_engineer
    from meshpipeline.engineer.session import EngineerSession
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines.mark_measure import change_job_of

    async def _tell(words: str, op_id: str) -> None:
        await _say(publish, words, op_id, [])

    async def _stop(words: str, why: str):
        logger.warning("%s engineer: no mesh (%s) - job_id=%s", kind.purpose, why, job_id)
        await _say(publish, words, OP_STOPPED, [])
        try:
            from meshpipeline.contracts.user_notes import record_remark
            record_remark(workspace, words, by="mesh_engineer", whole=True, lines=True)
        except Exception:  # noqa: BLE001
            logger.info("fea engineer: the reason was not kept as a remark", exc_info=True)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, exhausted=True, failure_marker=kind.failure_marker)
        return False, (outcome.terminal_value or kind.failure_marker), outcome

    ws = Path(workspace)
    # FEA FROM A TRIANGLE FILE (18 Dec): an STL, OBJ, GLB or mesh 3DM is closed and made a solid here, never refused
    triangles = await asyncio.to_thread(kind.stage, ws)
    if triangles is not None and not triangles.get("closed"):
        why = str(triangles.get("error") or triangles.get("solid_note") or "its surface has open edges")
        why = why.split(": ", 1)[-1] if why.startswith(("ValueError", "RuntimeError")) else why
        return await _stop(kind.triangles_open.format(why=why), "the triangle file does not close")
    if triangles and (said := _triangle_words(ws, triangles)):
        await _tell(said, OP_TRIANGLES)
    # (CFD inside a part: the fluid is found once, before the part is read; a part with none stops here, said)
    if missing := await kind.find(ws, state, publish=publish, job_id=str(job_id or ""), source_path=source_path):
        return await _stop(missing, "what the job needs was not found in the part")
    solid = await asyncio.to_thread(kind.prepare, ws) if kind.staged(ws) is not None else {}
    step = kind.staged(ws)
    if step is None:
        return await _stop(kind.no_part, "no staged part")
    read_triangles = triangles is not None and step.suffix.lower() == ".stl"

    def make_route(cad: Path, k: float) -> Any:
        route = kind.route(cad, k, ws=ws, state=state, job_id=str(job_id or ""))
        if solid and hasattr(route, "part"):
            route.part = {**(route.part or {}), **solid}
        if read_triangles and triangles and hasattr(route, "part"):
            route.part = {**(route.part or {}), **triangle_part(triangles)}
        return route
    here = ws / ENGINEER_DIR
    parent = change_job_of(state)
    sid = str((state or {}).get("session_id") or "")
    if sid and not (here / "session.json").exists():
        # THE CONVERSATION'S RECORD: the talk before Proceed and every run and change before this one
        await asyncio.to_thread(REC.restore, sid, here)
    if parent and not (here / "session.json").exists():
        got = await asyncio.to_thread(_parent_folder, parent)
        if got is not None:
            await asyncio.to_thread(carry_over, got, here)
    try:
        _box, metre_diag = await asyncio.to_thread(staged_box, step)
        # (the staged file's own unit: FEA stages in metres; the hex core keeps the file's unit and records it)
        metre_diag *= kind.to_metres(ws)
    except Exception:  # noqa: BLE001
        return await _stop(kind.unreadable, "the part's size could not be read")
    s = state or {}
    user = str(s.get("user_id") or "")
    carried = (here / "scene" / "scene.json").exists()
    sha = await asyncio.to_thread(_sha256, step)
    read_again: dict | None = None
    renamed: dict[str, str] = {}
    try:
        sfrom = (_record_field(here, "scene_from") or {}) if carried else {}
        if carried and (not sfrom.get("sha256") or sfrom.get("sha256") == sha):
            # the record already has this solid's scene (and its millimetres): its ids stay the same
            loaded = json.loads((here / "scene" / "scene.json").read_text()).get("loaded") or {}
            route = make_route(step, float(loaded.get("unit_to_mm") or 1.0))
        else:
            # read here: a new part, or the record's scene was read from another copy of it (the upload, before
            # Proceed) - then every id the record's commands use is matched to the same face or edge of this one
            old = json.loads((here / "scene" / "scene.json").read_text()) if carried else None
            if carried:
                shutil.rmtree(here / "scene_before", ignore_errors=True)
                shutil.move(str(here / "scene"), str(here / "scene_before"))
            route = make_route(step, 1.0)
            scene = json.loads((await asyncio.to_thread(route.scene, here)).read_text())
            k = mm_factor(float(scene.get("diag_mm") or 0.0), metre_diag)
            if abs(k - 1.0) > 1e-9:
                route = make_route(step, k)
                shutil.rmtree(here / "scene", ignore_errors=True)
                scene = json.loads((await asyncio.to_thread(route.scene, here)).read_text())
            if old is not None:
                renamed = {a: b for a, b in REC.match_ids(old, scene).items() if a != b}
                if renamed:
                    _rename_commands(here, renamed)
            read_again = {"file": "staged", "sha256": sha}
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: the staged solid's own surface, said
        logger.warning("%s engineer: the staged solid was not read (%s) - reading its surface - job_id=%s",
                       kind.purpose, str(exc)[-300:], job_id)
        try:
            route = await asyncio.to_thread(surface_route, here, step, metre_diag, make_route)
            read_again = {"file": "staged", "sha256": sha}
        except Exception as again:  # noqa: BLE001
            return await _stop(kind.unreadable, f"the part was not read: {exc}; nor its surface: {again}")

    # THE FACES THE USER NAMED WITH A ROLE (19 Dec): Opus is told them and places them; a build that lacks one of their
    # groups is caught by the final check, so Opus adds it before it delivers
    named = named_roles(state) if str(kind.purpose).startswith("fea") else []
    kind.named = named
    session = EngineerSession(here, purpose=kind.purpose, routes={kind.route_name: route},
                              engineer=router_engineer(job_id, user), checker=router_checker(job_id, user),
                              final_check=with_named_check(kind.final_check, named), session_id=sid)
    # (the job this run's builds belong to: the workspace's after_build hook reads it)
    session.job_id = str(job_id or "")
    if read_again:
        session.s["scene_from"] = read_again
    words, picks = turn_input(state, list(session.s.get("said") or []))
    if not words:
        words = ("[The user pressed Proceed: build the plan you told them.]" if session.s.get("chat")
                 else kind.first_words)
    if named and session.s.get("named_told") != named:
        words += named_said(named)
        session.s["named_told"] = named
    if found := kind.turn_facts(ws):
        words += "\n" + found
    if renamed:
        words += ("\n[The part was read again for the run; these face / edge numbers changed and your commands "
                  "were renamed to match: " + ", ".join(f"{a} -> {b}" for a, b in renamed.items()) + "]")
    quoted = [w for w in words.splitlines() if w]
    first = [True]

    async def on_say(text: str) -> None:
        await _say(publish, text, OP_PLAN if first[0] else OP_REPORT, quoted)
        first[0] = False

    session.on_say = on_say
    # THE RUN BOX SAYS WHAT THE ENGINEER IS DOING (live run 2, 15 Dec: a propeller showed "Still designing the mesh ·
    # N min" for 26 of its 29 minutes): each tool it runs, in the chat's status words - building, measuring, looking,
    # rebuilding and why
    steps = [0]

    async def on_tool(words: str) -> None:
        from meshpipeline.contracts import narration as N
        line = str(words or "").strip().rstrip("…. ")
        if line:
            steps[0] += 1
            await N.astep(publish, "plan", line, op_id=f"fea:engineer:step:{steps[0]}")

    session.on_tool = on_tool
    # MESSAGES SENT WHILE THIS RUN GOES ("like any LLM chat: nothing is thrown away"): before the first build, one that
    # fits the plan the user approved goes into this mesh (session._take_inbox); any other goes on the part's card when
    # the job ends, and only its Proceed builds it (application/engineer_followup). THIS RUN IS THAT CHANGE RUN only when the messages were claimed
    # by the run it changes: they are then this turn's input, and the turn starts from that run's mesh - or, when it
    # delivered none, from the last mesh delivered before it, or from scratch, and says which. Any other message no
    # build took up (a run picked up by a new worker, a stopped run's, one whose change run could not start) goes into
    # this mesh before its first build, as one sent now would.
    seen: set[str] = set()

    def inbox() -> list[dict]:
        # (one the talk is still reading has no `about` yet: read again at the next step)
        notes = [n for n in REC.read_midrun(sid, here, skip=seen | set(session.s.get("midrun_merged") or []))
                 if n.get("about")]
        seen.update(str(n.get("id")) for n in notes)
        return notes
    session.inbox = inbox if sid else None
    if sid and job_id:
        # (just before the first build: said, then the messages read once more - each claimed for this mesh)
        session.on_lock = lambda: REC.mark_building(sid, str(job_id))
        session.claim_this = lambda nid: REC.decide_midrun(sid, nid, "this", str(job_id)) == "this"
    said_engine: list[tuple[str, str]] = []

    async def say_engine() -> None:
        # THE ENGINE AND WHY, once there is one: the run box's engine row says nothing before this (dev, 18 Dec)
        from meshpipeline.pipeline.engine_select import say_chosen
        now = engine_chosen(session)
        # (no publisher: a run nobody watches, as for every other line of it)
        if job_id and publish is not None and now not in said_engine:
            said_engine.append(now)
            await say_chosen(str(job_id), *now, op_id=f"{OP_ENGINE}:{len(said_engine)}")
    if kind.picks_engine:
        mark, loop = session.on_lock, asyncio.get_running_loop()

        def on_first_build() -> None:
            # (session calls this from a thread, just before the first build)
            if mark is not None:
                mark()
            asyncio.run_coroutine_threadsafe(say_engine(), loop).result(timeout=30)
        session.on_lock = on_first_build
        if session.s.get("chat"):
            # the plan the user pressed Proceed on has its engine already: the choice is over before the design starts
            # (said again at the first build only when the engineer changed it)
            await say_engine()
    pending = [n for n in session.s.get("midrun") or [] if not n.get("taken")]
    followup: list[dict] = []
    parent = change_job_of(state)
    if pending and parent and sid:
        claims = {str(n.get("id")): await asyncio.to_thread(REC.claimer, sid, str(n.get("id"))) for n in pending}
        followup = [n for n in pending if str((claims.get(str(n.get("id"))) or {}).get("by") or "") == parent]
        if followup:
            delivered = any((claims.get(str(n.get("id"))) or {}).get("delivered") for n in followup)
            session.followup_from = ("delivered" if delivered else
                                     "earlier" if session.s.get("delivered") else "scratch")
            picks = picks + [p for n in followup for p in n.get("picks") or [] if isinstance(p, dict)]
            words = "[The change run for the messages sent during the last run: build them now.]"
    try:
        out = await session.turn(words, picks=picks, notes=followup or None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s engineer: the turn failed", kind.purpose, exc_info=True)
        # NODE-2 (no dead end): a valid build this turn already made is delivered, with what happened said; only a
        # turn that built nothing stops, and then its plan and commands are kept for the next message to build from
        out = salvage_turn(session)
        if out is None:
            return await _stop("Opus stopped because of a fault on our side before any mesh was built. Your plan and "
                               "settings are kept: say \"build it\" and it builds from them, or tell me what to "
                               "change first.", f"the engineer stopped: {type(exc).__name__}")
    keep_for_ledger(workspace, session, out, flow=kind.purpose == "cfd")
    # (a part the shell route already handed here as a solid, NODE-2, is never handed back: no ping-pong)
    if out.handoff and kind.hands_off and not s.get("fea_solid_instead"):
        # the shell route (out of the engineer's scope) takes the job, with the user's words unchanged
        logger.info("fea engineer: the user's words ask for a shell - the shell route meshes it - job_id=%s",
                    job_id)
        await say_engine()
        return await FD.drive(workspace, {**s, "fea_mesh_as": "shell"}, job_id=job_id, publish=publish, run=run,
                              source_path=source_path)
    if not out.mesh_path or not Path(out.mesh_path).exists():
        if out.asked:
            # OPUS ASKED BEFORE IT BUILT (a mark it could not place, words it could not read): its question is what
            # the run says - never "the CAD has a defect" over a part nobody tried to mesh - and the last mesh stays
            return await _stop(asked_words(session), "the engineer asked the user")
        return await _stop(kind.no_mesh, "the engineer delivered no mesh")
    build = session.s["builds"].get(str(out.delivered), {})
    report = "\n".join(out.messages[1:]) if len(out.messages) > 1 else (out.messages[0] if out.messages else "")
    misses = list(build.get("final_check") or [])
    floor = {"checked_in_loop": True, "met": not misses, "misses": misses,
             # a floor the engineer could not reach is let out only with its tries spent and the note said
             "note": report if misses else "",
             # why it may go out under the floor ("" = it may not): a fix tried, a cap or the stop rule hit
             "spent": session.floor_spent() if misses else "",
             "tries": len(session.t.get("builds") or []), "review_sendbacks": session.t.get("sendbacks", 0)}
    # NODE-2: a valid mesh is never dropped for a failed write - the write is tried twice (a full disk or a lost
    # mount can clear), and a write that still fails keeps the build, so the next message delivers it unbuilt
    for attempt in (1, 2):
        try:
            await asyncio.to_thread(kind.deliver, ws, Path(out.mesh_path), build=build, report=report, floor=floor,
                                    delivered=str(out.delivered))
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning("fea engineer: the delivered mesh could not be written (try %d)", attempt, exc_info=True)
            if attempt == 2:
                return await _stop(f"The mesh was built (build {out.delivered}) but writing its files failed on our "
                                   "side. The build is kept: say \"deliver it\" and its files are written again "
                                   "without rebuilding.", f"the mesh could not be written: {type(exc).__name__}")
    from meshpipeline.contracts.user_notes import record_remark
    record_remark(ws, report, by="mesh_engineer", whole=True, lines=True)
    if parent:
        try:
            tell_change(ws, state, session.t, build)
        except Exception:  # noqa: BLE001 - the delivered mesh stands; the change's rows are a courtesy
            logger.warning("fea engineer: the change's rows were not written", exc_info=True)
    if sid:
        # the record goes back under the conversation: the chat after the run, and the next run, read it
        await asyncio.to_thread(REC.save, here, sid)
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=True, exhausted=False, failure_marker="")
    return outcome.produced_deliverable, (outcome.terminal_value or kind.failure_marker), outcome


def keep_for_ledger(workspace, session: Any, out: Any, *, flow: bool = False) -> None:
    """WHAT THE BUILD LEDGER READS AT THE JOB'S END (workspace A1, contracts/workspace.ENGINEER_FILE): the
    delivered build's settings, its measured numbers and its mesh's summary, and every try of this turn - which one was
    kept, and why one was not when the record says. Best effort: a file not written is a ledger row with the run's own
    record only."""
    from meshpipeline.contracts.workspace import ENGINEER_FILE
    try:
        builds = session.s.get("builds") or {}
        delivered = str(getattr(out, "delivered", "") or "")
        b = builds.get(delivered) or {}
        summary: dict = {}
        if delivered:
            try:
                _bid, mesh = session._mesh(delivered)
                summary = dict(mesh.summary()) if mesh is not None else {}
            except Exception:  # noqa: BLE001 - the numbers kept in the record still stand
                summary = {}
        tries = []
        for tid in session.t.get("builds") or []:
            t = builds.get(tid) or {}
            why = ""
            if t.get("not_kept"):
                why = ("worse than " + str(t["not_kept"].get("kept") or "") + " on "
                       + "; ".join(str(x) for x in t["not_kept"].get("worse_on") or []))
            elif not t.get("ok"):
                why = str(t.get("error") or "did not build")[:200]
            tries.append({"id": str(tid), "ok": bool(t.get("ok")), "elements": t.get("elements"), "why": why})
        rec = {"engine": str(b.get("engine") or session.s.get("engine") or ""), "flow": bool(flow),
               "delivered": delivered, "controls": list(b.get("controls") or []),
               "numbers": {k: v for k, v in (b.get("numbers") or {}).items() if k != "worst_elements"},
               "summary": {k: summary[k] for k in ("elements", "nodes", "quality", "size_everywhere_mm", "layers",
                                                   "cfd", "through_wall") if k in summary},
               "seconds": b.get("seconds"), "tries": tries}
        (Path(workspace) / ENGINEER_FILE).write_text(json.dumps(rec, default=str), encoding="utf-8")
    except Exception:  # noqa: BLE001 - the ledger never costs a run its mesh
        logger.info("engineer: the build's ledger file was not written", exc_info=True)


#: the unit each measure's number is in, for the change's rows (engineer/acceptance.MEASURES)
_UNITS = {"element_size": "mm", "size_at": "mm", "size_ratio": "x", "element_count": "elements",
          "layer_count": "layers"}
#: where a change's reading keeps its words' rows (application/change_spec.FILE - named here, since engines/ never
#: imports application/); application/mark_results reads them
WORDS_FILE = "change_spec.json"


def _num(v: Any) -> str:
    return f"{v:.3g}" if isinstance(v, int | float) else str(v)


def _change_rows(state: Mapping | None, turn: Mapping, build: Mapping) -> tuple[list[dict], list[dict]]:
    """(the rows of the change's words, the rows of its marks): one per line the engineer locked for what the user
    asked, done when the checker passed it on the delivered mesh, with its number before and after. A line is a
    mark's when it measures the face or edge that mark picked (with one mark, every asked line is that mark's)."""
    from meshpipeline.contracts.user_notes import mark_of
    from meshpipeline.engineer import acceptance as ACC
    from meshpipeline.engines.mark_measure import change_job_of

    job = str(change_job_of(state) or "")
    notes = [n for n in _notes(state) if str(n.get("change_of") or "") == job]
    words = "; ".join(" ".join(str(n.get("text") or "").split()) for n in notes if str(n.get("text") or "").strip())
    marks = [(int(m.get("ordinal") or 0), " ".join(str(n.get("text") or "").split()))
             for n in notes if (m := mark_of(n))]
    picked: dict[int, set[str]] = {}
    for p in turn.get("picks") or []:
        k = next((o for o, text in marks if text and text == " ".join(str(p.get("said_with") or "").split())), None)
        if k is not None:
            picked.setdefault(k, set()).update(str(p[x]) for x in ("face", "edge") if p.get(x))
    verdicts = build.get("verdicts") or {}
    measured, before = build.get("measured") or {}, build.get("before") or {}
    by_words: list[dict] = []
    by_mark: list[dict] = []
    for ln in turn.get("lines") or []:
        if str(ln.get("kind") or "") != "asked":
            continue
        lid, m = str(ln.get("id")), ln.get("measure") or {}
        ok = verdicts.get(lid)
        if ok is None:
            ok = ACC.within(ln, measured.get(lid))
        after, was = measured.get(lid), before.get(lid)
        unit = _UNITS.get(str(m.get("what") or ""), "")
        said = f"You asked for {str(ln.get('says') or '').strip().rstrip('.')}: " + (
            f"{_num(was)} -> {_num(after)} {unit}".strip() if was is not None and after is not None else
            f"measured {_num(after)} {unit}".strip() if after is not None else "not measured") + "."
        why = "" if ok else "The delivered mesh does not meet it; the report says the closest thing done."
        places = {str(x) for key in ("where", "to") for x in m.get(key) or [] if isinstance(x, str)}
        mine = [k for k, ids in picked.items() if ids & places]
        if not mine and len(marks) == 1:
            mine = [marks[0][0]]
        if mine:
            by_mark += [{"ordinal": k, "status": "done" if ok else "not_done", "said": said, "why": why,
                         "measured": [{"what": str(m.get("what") or ""), "before": was, "after": after,
                                       "unit": unit}] if after is not None else []} for k in mine]
        else:
            by_words.append({"quote": words, "status": "done" if ok else "not_done", "said": said, "why": why,
                             "rule": "VER-any4"})
    return by_words, by_mark


def tell_change(ws: Path, state: Mapping | None, turn: Mapping, build: Mapping) -> None:
    """A change's rows for the result (application/mark_results): its words' rows where the change's reading keeps
    them (WORDS_FILE), its marks' rows where a mark's rework keeps them (engines/mark_rework.RESULTS)."""
    from meshpipeline.engines.mark_measure import change_job_of
    from meshpipeline.engines.mark_rework import RESULTS as MARKS_FILE

    by_words, by_mark = _change_rows(state, turn, build)
    if by_words:
        (ws / WORDS_FILE).write_text(json.dumps({"rule": "VER-any4", "of_job": str(change_job_of(state) or ""),
                                                 "rows": by_words}, indent=1, default=str))
    if by_mark:
        (ws / MARKS_FILE).write_text(json.dumps(by_mark, indent=1, default=str))


__all__ = ["ENGINEER_DIR", "ROLE_WORDS", "WORDS_FILE", "carry_over", "deck_name", "drive", "engineer_results",
           "final_check", "is_engineer_workspace", "mm_factor", "named_misses", "named_roles", "named_said", "with_named_check",
           "panel_numbers", "tell_change", "turn_input", "write_delivery"]
