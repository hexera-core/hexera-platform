# Responsibility: A SHELL RUN DELIVERS THE SHELL (SHSTAGE-7). When the user asked for a shell and engines/shell_run made
# it, the shell IS the result: no solid tet mesh is made beside it. This writes the records the delivery path reads
# (the deck marker mesh.inp, the viewer's mesh.msh, quality.json, fea_plan.json, gmsh_spec.json, fea_passes.json) from
# the shell run's own record, and builds what the result screen and the verdict say of it: the shell's element count,
# its quality against the shell limits (engines/shell_quality), the user's count, and one plain line.
# Boundaries: deterministic, reads and writes only the workspace; never meshes. A shell run that made no shell is
# not delivered here (engines/fea_driver meshes the solid instead, said).
# Collaborates with: engines/shell_run.py (the shell, its record and shell.msh), engines/fea_driver.py (calls
# deliver), engines/fea_results.py and engines/verdict_limits.py (the result block and the rows), engines/gmsh/
# gmsh_runner.py and gates.py (validity), application/artifact_uploader.py (the downloads).
from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: the shell deck that stands as the delivery's marker (mesh.inp): CalculiX S4 / S3, the file solved in our tests
MARKER_SOURCE = "shell.inp"
#: (figure key in shell_quality.LIMITS, the row's plain label)
LABELS = {
    "jacobian": "Worst element, Jacobian (smallest over largest, at the 2 x 2 points; 1 is perfect)",
    "aspect": "Longest side over shortest side",
    "warp_deg": "Warp out of plane (degrees)",
    # the skew ANGLE (90 for a square): higher is better, so "at least 45" reads the right way round (3 Dec, S05-14)
    "skew_deg": "Skew angle (degrees, 90 is a square)",
    "taper": "Taper",
    "min_angle_quad": "Smallest corner angle, quads (degrees)",
    "max_angle_quad": "Largest corner angle, quads (degrees)",
    "min_angle_tria": "Smallest corner angle, triangles (degrees)",
    "max_angle_tria": "Largest corner angle, triangles (degrees)",
}
#: the key the result screen reads as "Worst quality": the Jacobian row's (shell_quality.JACOBIAN; the console's
#: result panel looks this key up, so it keeps its name)
WORST_KEY = "shell_jacobian_ratio"


def row_key(figure: str) -> str:
    """The verdict row's key of a shell_quality.LIMITS figure."""
    from meshpipeline.engines.shell_quality import JACOBIAN

    return WORST_KEY if figure == JACOBIAN else f"shell_{figure}"
#: the one plain line every shell result says
SUMMARY = ("A mid-surface shell: {n:,} plate elements ({q:,} quads, {t:,} triangles); each element carries its wall "
           "thickness in the file.")
#: MIXED-14: the line for a shell that kept its thick regions as solid elements in the same mesh
KEPT_SUMMARY = ("A mid-surface shell with its thick regions solid: {n:,} elements - {s:,} plate elements ({q:,} quads, "
                "{t:,} triangles) and {k:,} 10-node tetrahedra, joined in the file.")
#: SURF-6: the same line for a shell made on a surface file (engines/surface_run): what it lies on, and its thickness
SURFACE_SUMMARY = "A shell on your surface: {n:,} plate elements ({q:,} quads, {t:,} triangles), {thick}."
#: STD-4: the same lines for an all-triangle shell (Triangles picked on the stage, or asked in the notes or settings)
TRIA_SUMMARY = ("A mid-surface shell: {n:,} triangular plate elements (3-node triangles); each element carries its wall "
                "thickness in the file.")
TRIA_SURFACE_SUMMARY = "A shell on your surface: {n:,} triangular plate elements (3-node triangles), {thick}."
CONTAINS = (
    ("shell.bdf", "Nastran bulk data: CQUAD4 / CTRIA3, a PSHELL per wall thickness"),
    ("shell.inp", "CalculiX input deck: S4 / S3, a *SHELL SECTION per wall thickness"),
    ("shell_abaqus.inp", "Abaqus input deck: S4R / S3, a *SHELL SECTION per wall thickness"),
    ("shell.cdb", "Ansys MAPDL archive: SHELL181, a section per wall thickness"),
    ("shell_run.json", "how the shell was made: the mid-surface, the walls and the sizes"),
)
#: NOTE-spec13: what the analysis model's download holds (engines/model_route): its decks, in N, mm, t, MPa. It writes
#: no Ansys file - said, never a shell.cdb that lacks the bolts, supports and loads.
MODEL_CONTAINS = (
    ("shell.bdf", "Nastran deck of the first analysis you asked: shells, solids, bolts, supports and loads"),
    ("model_sol103_modal.bdf", "Nastran modal deck (SOL 103, EIGRL), with the bolts and supports"),
    ("model_sol101_static.bdf", "Nastran static deck (SOL 101): one gravity case per direction (GRAV with LOAD)"),
    ("shell.inp", "CalculiX deck of the first analysis you asked"),
    ("model_modal.inp", "CalculiX modal deck"),
    ("model_static.inp", "CalculiX static deck: one gravity step per direction"),
    ("shell_abaqus.inp", "Abaqus deck of the first analysis you asked"),
    ("model_abaqus_modal.inp", "Abaqus modal deck"),
    ("model_abaqus_static.inp", "Abaqus static deck"),
    ("shell_run.json", "how the model was built: the bodies, the bolts found, the supports and the loads"),
)
MODEL_NO_ANSYS = ("No Ansys file is made for this model: the bolts, supports and loads are in the Nastran, CalculiX "
                  "and Abaqus decks.")
MODEL_LATER = ("Every deck has the same node and element numbers, with lengths in millimetres (N, mm, t, MPa). "
               + MODEL_NO_ANSYS)


#: MESH-1c: a delivered shell that covers less than this share of the part is never a pass: it reads with a concern
#: naming how much of the part has no elements. Set under every good run of board-36, the 26 stamped lab parts and the
#: website set (23 Nov): a surface is measured exactly (good runs 0.993 to 1.007; the two stamped domes whose main
#: face has no elements read 0.40 and 0.54); a solid's mid-surface is an estimate (half its face area: good runs down to
#: 0.43 on a mixed casting, 0.65 on a thick plate with holes, whose rims count in the half)
COVER_SHARE = {"surface": 0.9, "mid-surface": 0.3}
#: MESH-1c: the record of a staged file the FEA driver wrote again with less than the upload's face area
#: (fea_driver.solids_from_shells): {"file", "bytes", "area_share"} - the share of the upload it still holds
KEPT_FILE = "staged_kept.json"


def mesh_area_mm2(mesh) -> float:
    """MESH-1c: the area the shell's elements cover, mm2 (a quad as its two triangles)."""
    import numpy as np

    xyz = np.asarray(mesh.xyz, dtype=float)
    tris = [np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)]
    quads = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    if len(quads):
        tris += [quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]]
    p = xyz[np.concatenate(tris)] if len(xyz) else np.zeros((0, 3, 3))
    if not len(p):
        return 0.0
    return float(0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum())


def write_kept(ws, staged: Path, share: float) -> None:
    """MESH-1c: say that the staged file `staged` was written again holding `share` of the upload's face area."""
    (Path(ws) / KEPT_FILE).write_text(json.dumps({"file": staged.name, "bytes": staged.stat().st_size,
                                                  "area_share": round(float(share), 5)}))


def kept_share(ws, source: str) -> float:
    """MESH-1c: the share of the upload's face area the staged file `source` (a name in `ws`) holds: KEPT_FILE's when
    it was written for that very file, else 1.0 (the file is the upload as staged, or a lab run's own part)."""
    rec = _read(Path(ws) / KEPT_FILE)
    f = Path(ws) / str(source or "")
    if not rec or not source or rec.get("file") != f.name or not f.is_file() \
            or f.stat().st_size != int(rec.get("bytes") or -1):
        return 1.0
    share = float(rec.get("area_share") or 0.0)
    return share if 0.0 < share <= 1.0 else 1.0


def coverage(mesh, *, part_mm2: float, mid: bool, kept: float = 1.0, told_share: float = 0.0) -> dict | None:
    """MESH-1c: HOW MUCH OF THE PART THE SHELL COVERS - the elements' own area against the area the shell should
    have: a surface file's face area as uploaded (`mid` False), or for a solid its mid-surface's, taken as half its
    face area (`mid`: two skins a wall apart; a plate's rim makes it a little more), less the regions already told
    as left out (`told_share` of its face area, SHSTAGE-9). `part_mm2`: the face area of the file the run read;
    `kept`: the share of the upload that file holds (kept_share). None when there is no area to measure against."""
    expected = float(part_mm2) * max(0.0, 1.0 - float(told_share or 0.0)) * (0.5 if mid else 1.0) / max(kept, 1e-9)
    if expected <= 0.0:
        return None
    area = mesh_area_mm2(mesh)
    return {"share": round(area / expected, 4), "mesh_mm2": round(area, 1), "expected_mm2": round(expected, 1),
            "of": "mid-surface" if mid else "surface", "kept_share": round(float(kept), 5),
            "told_share": round(float(told_share or 0.0), 5), "limit": COVER_SHARE["mid-surface" if mid else "surface"],
            "rule": "MESH-1c"}


def _pct(share: float) -> str:
    v = 100.0 * float(share)
    return f"{v:.1f}" if v < 10.0 else f"{v:.0f}"


def cover_short(cov: Mapping | None) -> bool:
    """MESH-1c: the shell covers less of the part than COVER_SHARE."""
    c = _map(cov)
    share = c.get("share")
    limit = c.get("limit") or COVER_SHARE.get(str(c.get("of") or "surface"), COVER_SHARE["surface"])
    return share is not None and float(share) < float(limit)


def cover_words(cov: Mapping | None) -> str:
    """MESH-1c: the coverage in plain words: one line for the result; a short one says how much has no elements."""
    c = _map(cov)
    if c.get("share") is None:
        return ""
    share = min(1.0, float(c["share"]))
    if cover_short(c):
        return (f"This shell covers only {_pct(share)}% of your part: {_pct(1.0 - share)}% of it has no elements. "
                "Check the mesh before you use it; this is ours to fix.")
    return f"The elements cover {_pct(share)}% of your part."


def _read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _map(v) -> Mapping:
    return v if isinstance(v, Mapping) else {}


def is_shell(quality: Mapping | None) -> bool:
    """Whether a quality record is a delivered shell's."""
    fea = (quality or {}).get("fea")
    return isinstance(fea, Mapping) and bool(fea.get("shell"))


def is_shell_workspace(workspace) -> bool:
    return is_shell(_read(Path(workspace) / "quality.json"))


def _worst(sq: Mapping, key: str):
    v = ((sq.get("figures") or {}).get(key) or {}).get("worst")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def user_limits(quality: Mapping) -> list[Mapping]:
    """SHMESH-26: the quality limits the user's notes set that were measured on this shell (the requirement rows of
    a limit, applied); [] when the notes set none."""
    rows = _map(quality.get("requirements")).get("rows") or []
    return [r for r in rows if isinstance(r, Mapping) and str(r.get("field") or "").startswith("limit:")
            and r.get("applied") is not False]


def limits(quality: Mapping) -> list[dict]:
    """The shell's verdict rows (VER-2 for a shell): every figure of engines/shell_quality.LIMITS at its worst against
    its limit, and the elements past Nastran's own GEOMCHECK limits. Notes, never blockers: validity blocks.
    SHMESH-26: WHILE THE USER'S OWN LIMITS ARE IN FORCE the shell is judged by them alone - our usual targets are no
    rows at all (they are a quiet "also measured" line, `also_measured`); Nastran's own limits still are."""
    from meshpipeline.engines.shell_quality import LIMITS

    sq = _map(quality.get("shell_quality"))
    rows = []
    for key, op, limit, source in (() if user_limits(quality) else LIMITS):
        measured = _worst(sq, key)
        if measured is None:
            continue
        rows.append({"key": row_key(key), "label": LABELS.get(key, key), "op": op, "limit": limit,
                     "measured": measured, "source": f"engines/shell_quality.py ({source})"})
    past = _map(sq.get("nastran_past"))
    if not plates_unmeasured(quality):
        # RESULT-7: the elements past any check, each once (a record from before it adds the checks' counts)
        n = sq.get("nastran_elements")
        rows.append({"key": "shell_nastran_past", "label": "Elements past Nastran's own GEOMCHECK limits", "op": "==",
                     "limit": 0, "measured": int(n) if isinstance(n, int) else sum([int(v) for v in past.values()]),
                     "source": "engines/shell_quality.py (MSC Nastran GEOMCHECK defaults)"})
    # NOTE-spec19: a model's solid elements against the solid limits (engines/solid_shape)
    from meshpipeline.engines import solid_shape as _SS

    rows.extend(_SS.rows(_map(quality.get("solid_quality"))))
    rows.extend(asked_rows(quality))
    return rows


#: NOTE-spec19: an analysis model's solver rows - its own decks and its own elements, never a shell's "plates"
MODEL_SOLVERS = (("calculix", "CalculiX", "shell.inp"), ("abaqus", "Abaqus", "shell_abaqus.inp"),
                 ("nastran", "Nastran (FEMAP)", "shell.bdf"))
#: what each solver's deck writes a model's elements as (engines/model_deck)
MODEL_ELEMENTS = {
    "calculix": (("bricks", "C3D8I"), ("wedges", "C3D6"), ("tetrahedra", "C3D4"),
                 ("pyramids", "C3D4, two for each pyramid"), ("plates", "S4 / S3")),
    "abaqus": (("bricks", "C3D8I"), ("wedges", "C3D6"), ("tetrahedra", "C3D4"), ("pyramids", "C3D5"),
               ("plates", "S4 / S3")),
    "nastran": (("bricks", "CHEXA"), ("wedges", "CPENTA"), ("tetrahedra", "CTETRA"), ("pyramids", "CPYRAM"),
                ("plates", "CQUAD4 / CTRIA3")),
}


def model_solvers(workspace, rec: Mapping, model: Mapping, within: bool, fatal: bool) -> list[dict]:
    """NOTE-spec19: the solver rows of an analysis model: each deck with the elements it really holds (a model of
    bricks read "CalculiX: S4 / S3 plates", and listed an Ansys file the model route never writes), and CalculiX
    marked as solved only when it solved THIS model (the record's checks)."""
    from meshpipeline.engines.bucket_files import present

    checks = _map(rec.get("checks"))
    solved = bool(checks.get("modal_hz") or _map(checks.get("free_free")).get("ran")
                  or _map(checks.get("static")).get("reactions_n"))
    out = []
    for key, label, file in MODEL_SOLVERS:
        element = " / ".join(name for kind, name in MODEL_ELEMENTS[key] if int(model.get(kind) or 0))
        ok = within if key == "nastran" else not fatal
        tested = key == "calculix" and solved
        out.append({"solver": key, "label": label, "file": file, "element": element, "tested": tested,
                    "tested_words": "solved in CalculiX on this model" if tested else "not solved in this solver here",
                    "outcome": "pass" if ok else "warnings",
                    "words": f"{label}: {element}" + ("" if ok else " (some elements past its own checks)") + ".",
                    "rows": [], "file_ready": present(workspace, file)})
    return out


def plates_unmeasured(quality: Mapping) -> bool:
    """NOTE-spec19: an analysis model whose plate elements' shape nobody measured (the model route measures its
    solids only) - or that has no plate at all. No row may then say "0 elements past Nastran's limits" of them."""
    model = _map(_map(quality.get("fea")).get("model"))
    return bool(model) and not _map(quality.get("shell_quality")).get("figures")


def model_check_words(quality: Mapping) -> str:
    """NOTE-spec19: a passing analysis model's check in words, saying exactly what was measured."""
    from meshpipeline.engines import solid_shape as _SS

    model = _map(_map(quality.get("fea")).get("model"))
    solid = bool(_SS.rows(_map(quality.get("solid_quality"))))
    plates = int(model.get("plates") or 0)
    solids = sum(int(model.get(k) or 0) for k in ("bricks", "wedges", "tetrahedra", "pyramids"))
    said = []
    if solids:
        said.append((SOLID_MODEL_MET if not plates else MIXED_MODEL_MET) if solid else SOLID_MODEL_CHECK)
    if plates and plates_unmeasured(quality):
        said.append(PLATES_UNMEASURED)
    return " ".join(said)


def also_measured(quality: Mapping) -> str:
    """While the user's limits are in force: our usual shell targets a figure is past, in one quiet line - never a
    failure, never "past a limit" ("" when none is, or when the user set no limit)."""
    from meshpipeline.engines.shell_quality import LIMITS

    if not user_limits(quality):
        return ""
    sq = _map(quality.get("shell_quality"))
    said = []
    for key, op, limit, _source in LIMITS:
        v = _worst(sq, key)
        if v is None or (v >= limit if op == ">=" else v <= limit):
            continue
        lab = LABELS.get(key, key).split(' (')[0]
        said.append(f"{lab[:1].lower() + lab[1:]} {v:.4g} (our target {'at least' if op == '>=' else 'at most'} "
                    f"{limit:g})")
    return ("Also measured against our usual shell targets, not judged while your own limits are in force: "
            + "; ".join(said) + ".") if said else ""


def header_row(quality: Mapping) -> dict | None:
    """The result header's worst-quality figure while the user set a Jacobian limit: the worst element by their
    Jacobian against their outer limit (their target when they gave none), marked as their own line is - met or
    not - so the header never says "needs 0.6+" in amber over an element their 1% band allows. None otherwise."""
    for r in user_limits(quality):
        if r.get("field") != "limit:jacobian" or r.get("worst") is None:
            continue
        bound = r.get("limit_outer") if r.get("limit_outer") is not None else r.get("limit_target")
        return {"key": WORST_KEY, "label": f"Worst element (Jacobian, as you asked: {r.get('asked')})", "op": ">=",
                "limit": bound, "measured": r.get("worst"), "ok": r.get("met"), "gating": False, "asked": True,
                "words": user_line(r), "row_id": r.get("id")}
    return None


def asked_rows(quality: Mapping) -> list[dict]:
    """SHMESH-26: THE USER'S OWN REQUIREMENTS (read from their notes) as rows of the same list
    (engines/mesh_requirements.asked_rows): measured as the elements outside what was asked, never a blocker."""
    from meshpipeline.engines.mesh_requirements import asked_rows as rows

    # EVERY ASK READ HAS ITS ROW (round 4 G, m485w round 15): one with no measure to judge it by - the nearest there is
    # (SHMESH-52), an edge-length target past its share, a setting, not applied - is listed too, told with its status
    # (the L plate's "1.5 mm on the vertical leg" had no row at all, m483 round 9; a 1.5-3 mm range none, m485w R8)
    return rows(quality, source="your notes (engines/shell_requirements.py)", told=True)


def user_line(row: Mapping) -> str:
    """One requirement of the user's as the result says it: asked, then delivered."""
    from meshpipeline.engines.mesh_requirements import line

    return line(row)


def part_names(workspace) -> dict[str, str]:
    """Each body's name as the user knows it: the CAD's own (the STEP product names, read when the assembly was
    staged: cad/fea_assembly's assembly.json), else Part_k. Empty when the workspace says nothing of its bodies."""
    from meshpipeline.cad.fea_assembly import SIDECAR

    parts = _read(Path(workspace) / SIDECAR).get("parts") or []
    return {str(p["id"]): str(p.get("name") or "").strip() or str(p["id"])
            for p in parts if isinstance(p, Mapping) and p.get("id")}


def part_tags(workspace, rec: Mapping) -> dict[str, list[int]]:
    """THE SHELL'S PARTS FOR THE VIEWER: each body by its name (part_names), holding the shell.msh surfaces of its
    mid-faces (cad/midsurface's record, shell.json: each mid-face's body). Empty when a mid-face cannot be traced
    to its body - the viewer then lists the mid-faces themselves, as before."""
    mids = _read(Path(workspace) / "shell.json").get("mids") or []
    body_of = {str(m.get("id")): str(m.get("body") or "") for m in mids if isinstance(m, Mapping)}
    names = part_names(workspace)
    out: dict[str, list[int]] = {}
    body_of_part: dict[str, str] = {}
    for f in rec.get("faces") or []:
        body = body_of.get(str(f.get("name")))
        if body:
            body_of_part.setdefault(str(f.get("part")), body)
        elif f.get("solid"):
            body = body_of_part.get(str(f.get("part")))    # MIXED-14: the solid regions drawn with their body
        if not body or not f.get("tag"):
            return {}
        out.setdefault(names.get(body, body), []).append(int(f["tag"]))
    return out


def kept_counts(rec: Mapping) -> dict:
    """MIXED-14: a shell that kept its thick regions solid, its elements named apart: {"shell": plate elements (the
    join's overlap quads with them), "solid": 10-node tetrahedra}; {} for a shell alone."""
    c = _map(_map(rec.get("kept_solid")).get("counts"))
    if not c:
        return {}
    return {"shell": int(c.get("shell_elements") or 0) + int(c.get("overlap_elements") or 0),
            "solid": int(c.get("solid_elements") or 0)}


def quality_of(rec: Mapping, parts: Mapping | None = None) -> dict:
    """quality.json for a delivered shell, from the shell run's record. `parts`: part_tags."""
    sq = dict(rec.get("quality") or {})
    solid_q = dict(rec.get("solid_quality") or {})      # NOTE-spec19: a model's solid elements, measured
    folded = int(solid_q.get("invalid") or 0)
    invalid = int(sq.get("invalid") or 0)
    faces = list(rec.get("faces") or [])
    return {
        "cells": int(rec.get("elements") or 0), "nodes": int(rec.get("nodes") or 0), "element_order": 1,
        "fatal": ([f"{invalid} elements are folded, flat or written twice"] if invalid else [])  # SHMESH-81
        + ([f"{folded} solid elements are folded or flat"] if folded else []),
        "bounds": rec.get("bounds_m") or [0, 0, 0, 1, 1, 1],
        # NO "free" GROUP: every element of a shell is in its mid-face's group, so a default group would be an
        # empty row in the viewer's parts list; the parts are the drawn surfaces themselves (part_tags)
        "groups": {}, "default_group": "free", "default_group_used": False,
        "quality_bar": "fea", "min_sicn": None, "fea_inverted": invalid + folded,
        "shell_quality": sq,
        **({"solid_quality": solid_q} if solid_q else {}),
        **({"requirements": rec["requirements"]} if rec.get("requirements") else {}),
        **({"element_counts": kept_counts(rec)} if kept_counts(rec) else {}),
        "fea": {"plan": True, "shell": True, "walls_mm": list(rec.get("walls_mm") or []),
                # NOTE-spec18: an analysis model's own make-up (bricks, plates, both): its noun and engine words
                **({"model": _model_made(rec)} if _model_made(rec) else {}),
                # SURF-3: a shell made on a surface file, and whether the user gave its thickness
                **({"surface": True, "thickness_set": bool(_map(rec.get("surface")).get("thickness_set"))}
                   if _map(rec.get("surface")).get("kind") == "surface" else {}),
                "face_tags": {str(f["name"]): [int(f["tag"])] for f in faces if f.get("tag")},
                **({"part_tags": {str(k): [int(t) for t in v] for k, v in parts.items()}} if parts else {})},
    }


def _model_made(rec: Mapping) -> dict:
    from meshpipeline.engines.model_route import made_of

    return made_of(rec)


def is_model_workspace(workspace) -> bool:
    """Whether the workspace's delivered run is the analysis model's (engines/model_route)."""
    return bool(_read(Path(workspace) / "shell_run.json").get("model_route"))


#: NOTE-spec18: a model with no plate element is said as the solid it is
SOLID_MODEL_SUMMARY = "A solid mesh: {n:,} elements ({words})."
SOLID_MODEL_CHECK = "No solid element has a volume of zero or less. The shape of the solid elements was not measured."
#: NOTE-spec19: the check's words when the solids were measured
SOLID_MODEL_MET = "Every element meets the solid shape limits and Nastran's own checks."
MIXED_MODEL_MET = "Every solid element meets the solid shape limits and Nastran's own checks."
PLATES_UNMEASURED = "The shape of the plate elements was not measured."
SOLID_LIMITS_WORDS = ("Limits: the solid shape targets (Verdict's scaled Jacobian, the industry edge and face-angle "
                      "targets), and Nastran's own GEOMCHECK defaults.")


def deliver(workspace, rec: Mapping, *, target: Mapping | None = None) -> bool:
    """Write the delivery's records for the shell the run made. False (nothing written) when it made none."""
    from meshpipeline.engines import shell_run

    ws = Path(workspace)
    if not rec.get("made") or not (ws / MARKER_SOURCE).exists() or not (ws / shell_run.MSH).exists():
        return False
    shutil.copyfile(ws / MARKER_SOURCE, ws / "mesh.inp")
    shutil.copyfile(ws / shell_run.MSH, ws / "mesh.msh")
    for stale in ("mesh.bdf", "mesh.cdb"):
        (ws / stale).unlink(missing_ok=True)
    (ws / "quality.json").write_text(json.dumps(quality_of(rec, part_tags(ws, rec)), indent=1, sort_keys=True,
                                                default=float))
    tgt = dict(rec.get("target") or {})
    from meshpipeline.engines.shell_plan import count_words

    plan: dict[str, Any] = {"shell": True, "words": [w for w in (rec.get("words"), count_words(tgt)) if w],
            "target": tgt or None, "faces": [], "hot_spots": [], "asked": dict(target or {}) or None}
    # STD-4 / SHSTAGE-8: which elements were made and why ("Triangles, as chosen on the stage."), said first
    from meshpipeline.engines import mesh_requirements as _MR
    from meshpipeline.engines.meshing_standard import elements_of

    solid_model = _model_made(rec).get("kind") == "solid"
    if solid_model:
        # NOTE-spec18: a model of bricks has no plate element to choose: never "Quads, the default."
        plan["elements"] = {"from": "model", "kind": "solid", "words": ""}
    else:
        plan["elements"] = elements_of(_MR.read(ws))
        plan["words"] = [*plan["words"][:1], plan["elements"]["words"], *plan["words"][1:]]
    if rec.get("requirements"):
        # SHMESH-26: what the user's notes asked for, against what this mesh delivers
        from meshpipeline.engines.shell_requirements import words as asked_words

        plan["requirements"] = rec["requirements"]
        plan["words"] = [*list(plan["words"] or []), *asked_words(rec["requirements"])]
    from meshpipeline.engines import mesh_requirements as MR

    # NOTE-14: how strict the user said the limits are, in the plan's words as a solid's plan says it (A3, round 12:
    # Val4's three "guidelines" were read flexible and held so, and no line said it)
    strict = MR.strictness_words(MR.read(ws).get("requirements") or {})
    if strict:
        plan["words"] = [*list(plan["words"] or []), *strict]
    told = MR.told_words(MR.read(ws))
    if rec.get("model_route"):
        # NOTE-spec18: an ask the model applied (a hex body, say) is never also told "not applied"
        from meshpipeline.contracts import model_spec as _SPEC
        from meshpipeline.engines.model_route import not_taken

        told = not_taken(list(told), _SPEC.read(ws))
    if told:
        # NOTE-8 / NOTE-12: what the notes asked that was not applied, or is no mesh setting, stays with the result
        plan["not_applied"] = told
        plan["words"] = [*list(plan["words"] or []), *told]
    (ws / "fea_plan.json").write_text(json.dumps(plan, indent=1, sort_keys=True, default=float))
    (ws / "gmsh_spec.json").write_text(json.dumps({"element_order": 1, "shell": True,
                                                   "made_by": "engines/shell_run.py"}, indent=1))
    (ws / "fea_passes.json").write_text(json.dumps({"passes": [], "delivered": "shell", "levers": []}, indent=1))
    return True


def _element_words(element: str, tria: bool, calculix_tria: str = "") -> str:
    """A solver's shell element as the result names it: "CQUAD4 / CTRIA3", or for an all-triangle shell its triangle
    only ("CTRIA3", "S3", "SHELL181 triangle"; CalculiX's S6, SHWRITE-2, or the S3 the deck carries, SHWRITE-new1)."""
    if not tria:
        return element
    return {"S4 / S3": calculix_tria or "S6", "S4R / S3": "S3", "CQUAD4 / CTRIA3": "CTRIA3",
            "SHELL181": "SHELL181 triangle"}.get(element, element)


#: SHWRITE-new1: said when an all-triangle CalculiX deck carries S3 because the user typed 3-node (or linear) elements
TRIA_S3_WARNING = ("CalculiX turns a 3-node triangle (S3) into wedges that are too stiff in bending: on test plates "
                   "they bent about half as far as they should. Ask for quadratic triangles to get 6-node S6.")


def calculix_s6(requirements: Mapping | None) -> bool | None:
    """SHWRITE-new1: whether an all-triangle CalculiX deck is S6 - False when the user typed triangles or linear
    elements (3-node, as typed), True when they typed quadratic, None (SHWRITE-2's default) when they said neither."""
    k = _map(_map(requirements).get("kind"))
    if k.get("order") == "quadratic":
        return True
    if k.get("order") == "linear" or k.get("shell") == "triangles":
        return False
    return None


def element_words(quads: int, trias: int) -> str:
    """NOTE-new5: a shell's elements in plain words: "4-node quads", "4-node quads, 98% quads", "3-node triangles" (a
    mesh with any triangle is never "100% quads"); "" for none."""
    n = int(quads) + int(trias)
    if not n:
        return ""
    if not trias:
        return "4-node quads"
    if not quads:
        return "3-node triangles"
    return f"4-node quads, {min(99, round(100 * int(quads) / n))}% quads"


def _g(v: float) -> str:
    return f"{float(v):.3g}"


def design(mesh, applied: Mapping, requirements: Mapping | None, *, tria: str = "") -> list[dict]:
    """SHMESH-new1: THE SHELL'S DESIGN AS BUILT, for the design receipt and the result: the element size on the flat
    areas (and in the bends and round the holes), elements across a face, the rings round holes, the element each file
    carries, and the wall thickness - each {"decided", "value", "words", "rule"}. Measured on the mesh made."""
    import numpy as np

    from meshpipeline.engines import shell_plan as SPL
    from meshpipeline.engines import shell_requirements as SR

    req = _map(requirements)
    out: list[dict] = []
    n = int(getattr(mesh, "n_elements", 0) or 0)
    if not n:
        return out
    flat, rest, on_flats = SR.flat_size(mesh)
    asked = _map(req.get("sizes")).get("global_mm")
    words = f"Elements about {_g(flat)} mm" + (" on the flat areas" if on_flats else "")
    if on_flats and 0.0 < rest < flat / 1.2:
        words += f", finer in the bends and round the holes (about {_g(rest)} mm)"
    words += f", for the {_g(asked)} mm you asked." if asked else (
        f": a tenth of each sheet, at least {SPL.MIN_ACROSS} across every face and {SPL.PANEL_ACROSS} across a wide "
        "panel.")
    out.append({"decided": "element size", "value": float(f"{flat:.4g}"), "words": words, "rule": "SHMESH-1"})
    st = _map(_map(_map(applied).get("quality")).get("structure"))
    holes, rings = int(st.get("holes") or 0), int(st.get("washers") or 0)
    if SR.structure_of(req) in ("free", "no_washers"):
        out.append({"decided": "holes", "value": 0, "rule": "SHMESH-43",
                    "words": "No rings round the holes, as you asked."})
    elif holes:
        around = sorted(int(k) for k in _map(st.get("around")))
        many = (f"{around[0]} elements round each" if len(around) == 1 else
                f"{around[0]} to {around[-1]} elements round each") if around else ""
        said = (f"Rings round {rings} of the {holes} holes" if rings < holes else
                f"Rings round {'the hole' if holes == 1 else f'all {holes} holes'}")
        out.append({"decided": "holes", "value": rings, "rule": "SHMESH-45",
                    "words": f"{said}{': ' + many if many else ''}."})
    q, t = int(len(mesh.quads)), int(len(mesh.trias))
    if q and t:
        kind = f"{q:,} 4-node quads and {t:,} 3-node triangles (S4 and S3, CQUAD4 and CTRIA3, SHELL181)"
    elif q:
        kind = f"{q:,} 4-node quads (S4, CQUAD4, SHELL181)"
    elif tria == "S6":
        kind = (f"{t:,} triangles: 3-node (CTRIA3, SHELL181) in Nastran and Ansys; 6-node S6 in the CalculiX file, "
                "because its 3-node S3 is too stiff in bending")
    else:
        kind = f"{t:,} 3-node triangles (S3, CTRIA3, SHELL181). {TRIA_S3_WARNING}"
    out.append({"decided": "elements", "value": n, "words": f"{kind[:1].upper()}{kind[1:]}"
                + ("" if kind.endswith(".") else "."), "rule": "SHWRITE-new1"})
    walls = sorted({round(float(w), 3) for w in np.asarray(getattr(mesh, "wall", ()), dtype=float).reshape(-1)})
    if walls:
        w = f"{_g(walls[0])} mm" if len(walls) == 1 else f"{_g(walls[0])} to {_g(walls[-1])} mm"
        out.append({"decided": "wall thickness", "value": walls[0], "rule": "SHMESH-2",
                    "words": f"Wall thickness {w}, carried by each element."})
    return out


def results(workspace, q: Mapping, plan: Mapping) -> dict:
    """The result block for a delivered shell, in the shape engines/fea_results.results gives a solid."""
    from meshpipeline.contracts.decision_record import limit_met
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT, export_units_words, files_unit
    from meshpipeline.engines.bucket_files import present
    from meshpipeline.engines.shell_plan import count_words
    from meshpipeline.engines.shell_writers import SHELL_SOLVERS
    from meshpipeline.engines.verdict_limits import words

    ws = Path(workspace)
    rec = _read(ws / "shell_run.json")
    sq = _map(q.get("shell_quality"))
    cells = int(q.get("cells") or 0)
    gating = [{"key": "fea_inverted", "label": "Folded or flat elements (a corner Jacobian not above zero)",
               "op": "==", "limit": 0, "measured": q.get("fea_inverted")}]
    rows = []
    for r in gating + limits(q):
        met = limit_met(r.get("measured"), str(r.get("op")), r.get("limit"))
        rows.append({**{k: r.get(k) for k in ("key", "label", "op", "limit", "measured")},
                     # (a row told, not judged - the nearest there is - is never shown as met)
                     "ok": None if r.get("told") else met,
                     **({k: r[k] for k in ("told", "status", "shown") if k in r} if r.get("told") else {}),
                     # RESULT-4: a model's solid row says how many elements are past it, of how many (all of them)
                     **{k: r[k] for k in ("past", "past_of") if isinstance(r.get(k), int) and not isinstance(r[k], bool)},
                     "gating": r in gating, "words": words(r)})
    # SHMESH-26: the header's worst-quality figure is the user's Jacobian line when they set one (in place of its row,
    # so it is listed once)
    head = header_row(q)
    if head is not None:
        rows = [r for r in rows if r["key"] != f"asked_{head['row_id']}"]
        rows.insert(len(gating), {k: v for k, v in head.items() if k != "row_id"})
    mine = bool(user_limits(q))
    asked = [r for r in _map(q.get("requirements")).get("rows") or [] if isinstance(r, Mapping)]
    missed = sum(1 for r in asked if r.get("met") is False)
    fw = _map(sq.get("face_watch"))
    gone = int(fw.get("left_out") or 0)
    if gone:
        # SHMESH-74: faces left out are an opening in the mesh: a row of their own, never inside a quiet pass
        rows.insert(len(gating), {"key": "faces_left_out", "label": "Faces left out (an opening in the mesh)",
                                  "op": "==", "limit": 0, "measured": gone, "ok": False, "gating": False,
                                  "words": f"{gone} face(s) left out, {sum(fw.get('left_out_mm2') or []):.0f} mm2"})
    if any(r["ok"] is False and r["gating"] for r in rows) or q.get("fatal"):
        outcome, said = "fail", "The mesh fails a check no solver can work around."
    elif any(r["ok"] is False for r in rows):
        # VER-new3: the headline names what was missed - never "Passed" over it; delivered and told plainly, never a
        # failure (SHMESH-26)
        from meshpipeline.engines.verdict_limits import missed_headline
        outcome = "concerns"
        said = f"{missed_headline([r for r in rows if r['ok'] is False])}. The shell is valid; each is listed below."
        crit_c = str(_map(q.get("requirements")).get("criteria") or "")
        if crit_c:
            said = f"{crit_c} {said}"
    else:
        outcome, said = "pass", "Every element meets the shell limits and Nastran's own checks."
        # SHELL-new1: an ask of the elements missed is an aim not reached - told here, never the verdict's "concerns"
        short = [r for r in asked if r.get("aim_not_reached")]
        if mine:
            # judged by the user's own limits alone: said so, and the edge-length targets with their share
            said = ("Every element is valid and inside Nastran's own checks." if short else
                    "Passed: every limit your notes set is met, and every element is inside Nastran's own checks.")
            crit = str(_map(q.get("requirements")).get("criteria") or "")
            if crit:
                # NOTE-14 (amended): the user's quality limits are aims - how the mesh stands against them, first
                said = f"{crit} Every element is valid and inside Nastran's own checks."
            shares = [f"{r.get('outside_pct'):g}% of elements have an edge "
                      f"{'shorter' if r.get('field') == 'min_edge' else 'longer'} than you asked"
                      for r in asked if r.get("target") and r.get("met") is None and r.get("outside")
                      and r.get("field") in ("min_edge", "max_edge") and not r.get("aim_not_reached")]
            if shares:
                said += " Edge-length targets: " + "; ".join(shares) + "."
        elif asked and all(r.get("met") is True for r in asked):
            said += " Everything your notes asked for is met."
        edges_short = [r for r in short if "excess_aim" not in r]     # (a quality aim is in the criteria line)
        if edges_short:
            from meshpipeline.engines.mesh_requirements import ask_said
            said += " " + " ".join(ask_said(r) for r in edges_short)
    if gone:
        from meshpipeline.engines.gmsh import shell_adapter as _sa

        share = float(fw.get("left_out_share") or 0.0)
        area = sum(fw.get("left_out_mm2") or [])
        if share > _sa.FACE_OUT_SHARE or gone > _sa.FACE_OUT_MANY:
            outcome = "fail" if outcome == "fail" else "concerns"
            said = (f"Meshed with faces missing: {gone} face(s), {area:.0f} mm2 ({100 * share:.1f}% of the part), could "
                    "not be meshed and were left out; the mesh has an opening there. This is ours to fix. " + said)
        else:
            outcome = "fail" if outcome == "fail" else "concerns"
            said = (f"Delivered with {gone} small face(s) left out ({area:.0f} mm2, {100 * share:.1f}% of the part): "
                    "the mesh has an opening there. " + said)
    cov = _map(rec.get("coverage"))
    if cover_short(cov):
        # MESH-1c: a shell that covers a fraction of the part is never a pass, whatever path dropped the rest
        rows.insert(len(gating), {"key": "part_covered", "label": "Share of the part the elements cover",
                                  "op": ">=", "limit": float(cov.get("limit") or COVER_SHARE["surface"]),
                                  "measured": float(cov["share"]), "ok": False, "gating": False,
                                  "words": cover_words(cov)})
        outcome = "fail" if outcome == "fail" else "concerns"
        said = f"{cover_words(cov)} {said}"
    extra: dict[str, Any] = {}
    if asked:
        extra["requirements"] = {"rows": asked, "missed": missed,
                                 "definitions": _map(q.get("requirements")).get("definitions")}
    tgt = plan.get("target") or {}
    if tgt.get("asked"):
        line = count_words(tgt)
        extra["target"] = {"asked": int(tgt["asked"]), "mode": tgt.get("mode") or "about",
                           "planned": int(tgt.get("planned") or 0), "built": cells, "words": line}
    q_n, t_n = int(sq.get("quads") or rec.get("quads") or 0), int(sq.get("trias") or rec.get("trias") or 0)
    # STD-4: an all-triangle shell says so (no "0 quads")
    tria = bool(cells) and q_n == 0 and t_n > 0
    within = bool(sq.get("within_nastran"))
    model = _map(_map(q.get("fea")).get("model"))
    solid_q = _map(q.get("solid_quality"))
    if model:
        # NOTE-spec19: a model is inside Nastran's checks by what was measured of it (its solids; its plates when
        # they were) - an unmeasured part is told in the check's words, never as "past its own checks"
        within = ((within or plates_unmeasured(q)) and bool(solid_q.get("within_nastran", True)))
    solvers = []
    for key, label, file, element, tested in SHELL_SOLVERS:
        ok = within if key == "nastran" else not q.get("fatal")
        solvers.append({"solver": key, "label": label, "file": file, "element": element, "tested": bool(tested),
                        "tested_words": "solved in CalculiX in our tests" if tested else "not yet tested in the real solver",
                        "outcome": "pass" if ok else "warnings",
                        "words": f"{label}: {_element_words(element, tria, str(rec.get('calculix_triangle') or ''))} plates"
                                 + ("" if ok else " (some elements past its own checks)") + ".",
                        "rows": [], "file_ready": present(ws, file)})
    if model:
        solvers = model_solvers(ws, rec, model, within, bool(q.get("fatal")))
    walls = list((q.get("fea") or {}).get("walls_mm") or [])
    elements = _map(plan.get("elements"))
    # SHWRITE-new1: an all-triangle CalculiX deck carrying S3 (typed) says what that costs
    s3_said = [TRIA_S3_WARNING] if tria and rec.get("calculix_triangle") == "S3" else []
    plan_words = ([w for w in [rec.get("words"), elements.get("words")] if w] + s3_said + [user_line(r) for r in asked]
                  + [str(w) for w in plan.get("not_applied") or []] + [w for w in [also_measured(q)] if w]
                  + [w for w in [cover_words(cov)] if w])
    summary = (TRIA_SUMMARY if tria else SUMMARY).format(n=cells, q=q_n, t=t_n)
    apart = kept_counts(rec)
    if apart:
        # MIXED-14: the plates and the tetrahedra named apart (the cells hold both)
        summary = KEPT_SUMMARY.format(n=cells, s=apart["shell"], q=q_n, t=t_n, k=apart["solid"])
    if _map(rec.get("surface")).get("kind") == "surface":
        # SURF-6: said as what it is - on the user's surface, at their thickness (or none set)
        from meshpipeline.contracts.shell_thickness import words as mm_words

        t_mm = _map(rec.get("surface")).get("thickness_mm")
        summary = (TRIA_SURFACE_SUMMARY if tria else SURFACE_SUMMARY).format(
            n=cells, q=q_n, t=t_n, thick=f"{mm_words(t_mm)} thick" if t_mm else "thickness not set")
    from meshpipeline.cad.shell_words import left_out_short, left_out_words

    lo = _map(rec.get("left_out"))
    if lo.get("regions"):
        # SHSTAGE-9: the result's first line says what this mesh has no elements for; its words say the rest
        summary = f"{summary} {left_out_short(lo)}"
        extra = {**extra, "left_out": {"words": left_out_words(lo), "regions": len(lo["regions"]),
                                       "volume_share": lo.get("volume_share"), "area_share": lo.get("area_share")}}
    # NOTE-new5: what the shell is made of and its size, for the result panel's one line (the panel adds the thickness
    # from shell.walls_mm); the size is the one the global-size row is judged on (shell_requirements.flat_size)
    extra["element_words"] = element_words(q_n, t_n)
    title = "FEA shell mesh"
    if model.get("kind") == "solid":
        # NOTE-spec18: bricks are said as bricks - the title, the first line, the elements, and what was measured
        title = "FEA solid mesh"
        summary = SOLID_MODEL_SUMMARY.format(n=cells, words=str(model.get("words") or "solid elements"))
        extra["element_words"] = str(model.get("words") or "solid elements")
    if model:
        # NOTE-spec19: the check says what was measured, and of what
        from meshpipeline.engines import solid_shape as _SS

        if outcome == "pass":
            said = model_check_words(q)
        else:
            said = said.replace("The shell is valid;", "The mesh is valid;")
            if plates_unmeasured(q) and int(model.get("plates") or 0):
                said = f"{said} {PLATES_UNMEASURED}"
        worst = _SS.worst_words(solid_q)
        if worst:
            said = f"{said} {worst}"
    if float(rec.get("size_mm") or 0) > 0:
        extra["typical_size_mm"] = float(rec["size_mm"])
    return {**extra,
            # NOTE-spec28: what the count counts, for the viewer's line (an analysis model's own word: "bricks",
            # "elements"; a shell that kept parts solid: "elements") - absent, the viewer says "shell elements"
            **({"noun": str(model.get("count_noun") or model["noun"])} if model.get("noun") else
               {"noun": "elements"} if apart and int(apart.get("solid") or 0) > 0 else {}),
            "title": title,
            "shell": {"walls_mm": walls, "quads": q_n, "trias": t_n,
                      **({"elements": dict(elements)} if elements else {}),
                      **({"plate_elements": apart["shell"], "solid_elements": apart["solid"]} if apart else {})},
            "summary": summary,
            "level": "Shell",
            # NOTE-spec13: the analysis model's decks are in mm (N, mm, t, MPa): said so, never "metres"
            "units": {"mesh": COMPLETED_MESH_UNIT.value, "files": files_unit(rec),
                      "words": export_units_words(files=files_unit(rec))},
            "check": {"outcome": outcome, "words": said, "rows": rows,
                      "solvers": ("Limits: your own, from your notes, and Nastran's own GEOMCHECK defaults." if mine
                                  else SOLID_LIMITS_WORDS if model.get("kind") == "solid" and solid_q
                                  else "Limits: the shell industry targets, and Nastran's own GEOMCHECK defaults.")},
            "elements": cells,
            "through_wall": {},
            "plan_words": plan_words,
            "hot_spots": [],
            "faces": [],
            "download": {"words": "The full download holds:",
                         "contains": [{"file": f, "words": w}
                                      for f, w in (MODEL_CONTAINS if rec.get("model_route") else CONTAINS)
                                      if present(ws, f)],
                         "later": MODEL_LATER if rec.get("model_route") else
                         "Every shell file has the same node and element numbers, and its lengths in metres."},
            "solvers": solvers}


__all__ = ["TRIA_S3_WARNING", "calculix_s6", "design", "element_words", "CONTAINS", "COVER_SHARE", "KEPT_FILE", "LABELS", "MARKER_SOURCE", "SUMMARY", "SURFACE_SUMMARY", "WORST_KEY",
           "also_measured", "asked_rows", "cover_short", "cover_words", "coverage", "header_row", "kept_share",
           "mesh_area_mm2", "user_limits", "deliver", "is_shell", "part_names", "part_tags", "write_kept",
           "is_shell_workspace", "is_model_workspace", "SOLID_MODEL_SUMMARY", "SOLID_MODEL_CHECK",
           "SOLID_MODEL_MET", "MIXED_MODEL_MET", "PLATES_UNMEASURED", "model_check_words", "plates_unmeasured",
           "MODEL_ELEMENTS", "MODEL_SOLVERS", "model_solvers",
           "limits", "quality_of", "results"]
