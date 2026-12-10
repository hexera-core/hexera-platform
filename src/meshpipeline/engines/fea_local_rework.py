# Responsibility: VER-mark24 behind FEA_LOCAL_REWORK - a change asked at marks on a delivered solid FEA mesh made THERE, on that mesh (engines/gmsh/fea_region_tools), instead of a new mesh of the whole part.
# Boundaries: reads the run's notes (the marks, application/change_request), the previous job's delivered mesh (engines/mark_measure.previous_mesh) and the run's staged CAD; writes the run's mesh files and quality.json as the route's adapter does; plans nothing. Off unless FEA_LOCAL_REWORK=on; any ask it cannot make locally leaves the run to rebuild as before.
# Collaborates with: engines/fea_driver.drive (calls it after the plan is written, delivers what it wrote), engines/gmsh/fea_region_tools (the tools), engines/mark_measure (VER-mark21: the change lines are measured on the files written here), engines/mark_rework.add_results (the marks' rows).
"""A MARKED CHANGE ON A SOLID FEA MESH IS MADE THERE (docs/RULES.md VER-mark24).

Before: "make it finer here" re-meshed the whole part - the mark went 8.0 -> 2.1 mm, and both holes 1.12 -> 1.86 mm,
117,669 -> 45,787 elements, unsaid (dev, 10 Dec). With FEA_LOCAL_REWORK=on a change run whose every change note is a
mark asking finer, coarser, a size or better quality takes the previous job's delivered mesh and changes it at each
mark only; every element elsewhere is the delivered one, bit for bit. A note that speaks of the whole part ("finer
overall"), a mark asking anything else, an assembly, no previous mesh, or no ask made: the run re-meshes as before.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

RULE = "VER-mark24"
SETTING = "FEA_LOCAL_REWORK"
#: the asks made locally (application/mark_asks.KINDS); any other keeps the rebuild
LOCAL_KINDS = ("finer", "coarser", "size", "quality")
#: a mark's area grown by this many element layers for "better quality" (the worst element and the ones round it)
QUALITY_LAYERS = 1
_FACE = re.compile(r"^Face_(\d+)$")


def enabled() -> bool:
    return str(os.environ.get(SETTING, "off")).strip().lower() == "on"


def local_asks(state: Mapping | None) -> list[dict] | None:
    """The marks of this change run, each {ordinal, kind, factor, size_mm, center_m, radius_m, faces, picked, words},
    when every note of the change is a mark asking one of LOCAL_KINDS; None otherwise (not a change, a whole-part note,
    another ask, a combined ask)."""
    from meshpipeline.engines import mark_measure as MM
    job = MM.change_job_of(state)
    if not job:
        return None
    out: list[dict] = []
    for n in (state or {}).get("user_notes") or []:
        if not isinstance(n, Mapping) or str(n.get("change_of") or "") != job:
            continue
        m = n.get("mark")
        if not isinstance(m, Mapping):
            return None                                   # words of the whole part: the whole part is re-meshed
        a = m.get("ask") if isinstance(m.get("ask"), Mapping) else {}
        if a.get("kind") not in LOCAL_KINDS or a.get("also"):
            return None
        faces = []
        for f in n.get("faces") or []:
            hit = _FACE.match(str((f or {}).get("id") or ""))
            if hit:
                faces.append(int(hit.group(1)))
        out.append({"ordinal": int(m.get("ordinal") or len(out) + 1), "kind": str(a["kind"]),
                    "factor": a.get("factor"), "size_mm": a.get("size_mm"), "center_m": m.get("center_m"),
                    "radius_m": m.get("radius_m"), "faces": faces, "picked": bool(m.get("picked")),
                    "words": str(n.get("text") or a.get("words") or "")})
    return out or None


def _area(RT, mesh, ask: Mapping):
    """(the core, where the ask is met) of one mark: its picked faces (and a spot's faces for "coarser", made on the
    whole face as VER-mark13 makes it), else the spot's ball."""
    import numpy as np
    on_faces = ask["faces"] and (ask["picked"] or ask["kind"] == "coarser")
    if on_faces:
        core = RT.region_from_faces(mesh, ask["faces"], layers=0)
        if core.elements:
            return core
    c, r = ask.get("center_m"), ask.get("radius_m")
    if c is None or not r:
        return None
    core = RT.region_from_ball(mesh, np.asarray(c, float), float(r))
    return core if core.elements else None


def _one(RT, mesh, cad, ask: Mapping):
    """The tool's result for one mark, or None when the mark is on no element."""
    import numpy as np
    core = _area(RT, mesh, ask)
    if core is None:
        return None
    if ask["kind"] == "quality":
        return RT.apply_tool(mesh, cad, "improve_quality", {"region": RT.grow(mesh, core, QUALITY_LAYERS)})
    ix = RT._Ix(mesh)
    h0 = float(np.median(RT._edge_len(ix.X, ix.C[sorted(core.elements)])))
    if ask["kind"] == "size" and ask.get("size_mm"):
        target = float(ask["size_mm"]) * 1e-3
    else:
        f = float(ask.get("factor") or (0.5 if ask["kind"] == "finer" else 2.0))
        target = h0 * f
    reg = RT.with_room(mesh, core, target)
    return RT.apply_tool(mesh, cad, "remesh_size", {"region": reg, "core": core, "size_mm": target * 1e3})


def rework(ws: Path, state: Mapping | None, plan: Mapping | None = None) -> dict | None:
    """Each mark's ask made on the previous job's delivered mesh, and the result written to the workspace as the route
    writes it (mesh.msh, mesh.inp, mesh.bdf, mesh.cdb, quality.json). {"rows": [...], "elements": n} when at least one
    ask was made; None when the run must re-mesh as before (said in the log). Never raises."""
    ws = Path(ws)
    try:
        asks = local_asks(state)
        if not asks:
            return None
        from meshpipeline.engines import mark_measure as MM
        from meshpipeline.engines.gmsh import fea_region_tools as RT
        prev = MM.previous_mesh(ws, MM.change_job_of(state))
        if prev is None or not (ws / "geometry.step").is_file():
            logger.info("fea local rework: no previous mesh or CAD - the part is re-meshed")
            return None
        with tempfile.TemporaryDirectory(prefix="fea_local_") as tmp:
            shutil.copy(prev / MM.MESH, Path(tmp) / "mesh.msh")
            shutil.copy(ws / "geometry.step", Path(tmp) / "geometry.step")
            if (ws / "geometry.brep").is_file():          # read when gmsh cannot read the STEP (VER-mark26)
                shutil.copy(ws / "geometry.brep", Path(tmp) / "geometry.brep")
            mesh, cad = RT.load_run(tmp)
        why = RT.load_run_note(mesh)
        if why:
            logger.info("fea local rework: %s", why)
        try:
            return _made(ws, RT, mesh, cad, asks, plan)
        finally:
            if cad is not None:
                cad.close()                               # no gmsh state left in the worker
    except Exception:  # noqa: BLE001 - the run re-meshes as before
        logger.warning("fea local rework: not made - the part is re-meshed", exc_info=True)
        return None


def _made(ws: Path, RT, mesh, cad, asks: list[dict], plan: Mapping | None) -> dict | None:
    import numpy as np
    if len(np.unique(np.asarray(mesh.element_volume))) > 1:
        logger.info("fea local rework: an assembly (its joints are the full route's) - the part is re-meshed")
        return None
    rows, made = [], 0
    for ask in asks:
        res = _one(RT, mesh, cad, ask)
        if res is None:
            rows.append({"ordinal": ask["ordinal"], "kind": ask["kind"], "status": "not_done", "rule": RULE,
                         "said": "the mark is on no element of the mesh", "measured": []})
            continue
        if res.ok:
            mesh, made = res.mesh, made + 1
        rows.append({"ordinal": ask["ordinal"], "kind": ask["kind"], "status": res.status if res.ok else
                     "not_done", "said": res.note, "rule": RULE, "local": True,
                     "measured": [{"what": k, "before": v[0], "after": v[1]}
                                  for k, v in (res.measured or {}).items()
                                  if isinstance(v, list | tuple) and len(v) == 2 and k != "elements"],
                     "frozen_ok": bool(res.frozen_ok), "on_cad_gap_mm": res.on_cad_gap_mm})
    if not made:
        logger.info("fea local rework: no ask could be made locally - the part is re-meshed: %s",
                    "; ".join(r["said"] for r in rows)[:500])
        return None
    _write(ws, mesh, cad, plan or {}, rows)
    return {"rows": rows, "elements": int(len(mesh.elements))}


def _write(ws: Path, mesh, cad, plan: Mapping, rows: list[dict]) -> None:
    """The route's files for `mesh`: mesh.msh and the decks from one gmsh model on the CAD's face tags, and quality.json
    with the figures the route's gates and result read."""
    import gmsh
    import numpy as np

    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.engines import fea_checks, fea_quality, fea_writers
    from meshpipeline.engines import fea_grading as FG
    from meshpipeline.engines.fea_quality import QUADRATIC_SCALED_JACOBIAN
    from meshpipeline.engines.gmsh import driver as D
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    source = "Hexera gmsh engine (local change, VER-mark24)"
    RT.write_msh(mesh, cad, ws / "mesh.msh", keep_model=True)
    try:
        deck = D._write_deck(gmsh, ws, discrete=False, source=source, by_tag=True)
        etype = 11 if np.asarray(mesh.elements).shape[1] == 10 else 4
        tags, _n = gmsh.model.mesh.getElementsByType(etype)
        q = np.asarray(gmsh.model.mesh.getElementQualities(list(tags), "minSICN"), float) if len(tags) else np.zeros(0)
        bounds = D._final_node_bounds(gmsh)
    finally:
        gmsh.model.remove()
    order = 2 if np.asarray(mesh.elements).shape[1] == 10 else 1
    floor = QUADRATIC_SCALED_JACOBIAN if order > 1 else D.SICN_FLOOR
    exports = fea_writers.write_all(ws, mesh, cad_names=deck.get("cad_face_names") or {},
                                    units=str(COMPLETED_MESH_UNIT.value), source=source)
    shape = fea_quality.measure(mesh)
    try:
        rules = fea_checks.measure(mesh, plan)
    except Exception:  # noqa: BLE001 - unmeasured, said as unmeasured
        rules = {}
    ix = RT._Ix(mesh)
    jump = FG.size_jumps(ix.X, ix.C)
    asked = None
    try:
        from meshpipeline.engines import fea_requirements, shell_run
        wanted = shell_run.requirements_in(ws)
        if wanted:
            asked = fea_requirements.report(mesh, wanted, order=order, applied=plan.get("controls"),
                                            through_wall=(rules.get("through_wall") or {}).get("min"),
                                            places=plan.get("part_sizes") if isinstance(plan.get("part_sizes"),
                                                                                        dict) else None,
                                            finer=plan.get("finer") if isinstance(plan.get("finer"), list) else None,
                                            plan=plan)
    except Exception:  # noqa: BLE001 - told as not measured
        logger.info("fea local rework: the notes' requirements were not measured", exc_info=True)
    n_el, low = int(len(mesh.elements)), int((q < floor).sum())
    fatal = [f"{shape['fea_inverted']} inverted element(s) (Jacobian not above zero)"] if shape.get("fea_inverted") \
        else []
    (ws / "quality.json").write_text(json.dumps({
        "cells": n_el, "nodes": int(len(mesh.node_ids)), "element_order": order,
        "min_sicn": round(float(q.min()), 4) if len(q) else 0.0,
        "sicn_low_fraction": round(low / n_el, 6) if n_el else 1.0,
        "fatal": fatal, "quality_bar": "fea", "sicn_floor": floor, "elements_under_floor": low,
        "bounds": bounds, "groups": {"free": "free"}, "default_group": "free", "default_group_used": True,
        "deck": deck, **({"fea_size_jump": jump} if jump else {}),
        **({"requirements": asked} if asked else {}),
        **{k: shape.get(k) for k in ("fea_min_scaled_jacobian", "fea_max_jacobian_ratio", "fea_max_aspect_ratio",
                                     "fea_min_dihedral_deg", "fea_max_dihedral_deg", "fea_inverted") if k in shape},
        "fea": {"plan": True, "limit": (plan.get("limit") or {}).get("elements"),
                "through_wall_min": (rules.get("through_wall") or {}).get("min"), "rules": rules, "quality": shape,
                "exports": exports},
        # VER-mark24: what each mark's local change did, measured
        "fea_local_rework": {"rule": RULE, "marks": rows},
    }, indent=1, default=float))


def rows_for_result(done: Mapping) -> list[dict]:
    """The marks' rows the result shows (engines/mark_rework.RESULTS), one per mark, said from what the tool measured
    on the mesh written (the route's size measure, VER-mark21's): plain words first, the tool's full note kept."""
    out = []
    for r in done.get("rows") or []:
        m = {x.get("what"): x for x in r.get("measured") or []}
        st = str(r.get("status") or "not_done")
        said = str(r.get("said") or "")
        if st != "not_done":
            w, s = m.get("worst_shape"), m.get("size_mm")
            if r.get("kind") == "quality" and w and w.get("before") is not None and w.get("after") is not None:
                lead = (f"re-meshed there with better shapes: the worst element there went from {w['before']:.2f} "
                        f"to {w['after']:.2f} (1 is a perfect shape)")
            elif s and s.get("before") and s.get("after"):
                lead = f"re-meshed there: the elements there went from about {s['before']:.3g} mm to {s['after']:.3g} mm"
            else:
                lead = "re-meshed there"
            said = lead + "; every other element is as it was" + (
                "" if st == "done" else " - " + said.split(" - ", 1)[-1])
        out.append({"ordinal": r.get("ordinal"), "kind": r.get("kind"), "status": st, "said": said,
                    "measured": r.get("measured") or [], "rule": RULE, "detail": r.get("said")})
    return out


def replace_rows(ws: Path, done: Mapping) -> None:
    """Each locally changed mark's row is this rule's (the plan's own row for that mark, said before the change was
    made, is replaced). Never raises."""
    try:
        from meshpipeline.engines.mark_rework import RESULTS, read_results
        mine = rows_for_result(done)
        ords = {r["ordinal"] for r in mine}
        keep = [r for r in read_results(ws) if r.get("ordinal") not in ords]
        (Path(ws) / RESULTS).write_text(json.dumps([*keep, *mine], indent=1, default=float))
    except Exception:  # noqa: BLE001 - the rows as they were
        logger.warning("fea local rework: the marks' rows were not replaced", exc_info=True)


__all__ = ["LOCAL_KINDS", "RULE", "SETTING", "enabled", "local_asks", "replace_rows", "rework", "rows_for_result"]
