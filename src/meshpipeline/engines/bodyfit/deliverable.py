# Responsibility: Define what a complete body-fitted delivery contains, and detect an incomplete one.
# Boundaries: membership and boundary reconciliation; an owner file alone is not a delivered polyMesh.
# ENGINE-LOCAL copy of engines/netgen/deliverable.py (each OpenFOAM-family bundle owns its stack; divergence allowed).
# The body-fitted route hands over a finished polyMesh (gmshToFoam), so the delivery, quality and solvability
# machinery is the OpenFOAM family's; comments that tell another engine's history are kept as they were.
from __future__ import annotations

import re
from pathlib import Path

#: Every file `checkMesh` and a solver need before the mesh is readable at all.
POLYMESH_COMPONENTS: tuple[str, ...] = ("boundary", "faces", "neighbour", "owner", "points")

#: Declared roles whose OpenFOAM patch TYPE is semantically load-bearing: a 2D case with a
#: front/back patch of type `patch` (a failed empty-retype) or a symmetry patch of type `patch`
#: SOLVES WRONG, yet has the right name and nonzero faces - name/face reconciliation alone cannot
#: catch it. Case-keyed (which roles the user declared), never engine-keyed.
ROLE_REQUIRED_FOAM_TYPE: dict[str, str] = {"empty": "empty", "symmetry": "symmetryPlane",
                                           "wall": "wall"}

#: OpenFOAM boundary entries are `<name>` on its own line, then `{` on the next. `\s*` not `\s+`:
#: cfMesh writes patch names at column 0 where snappy indents them.
_ENTRY = re.compile(r"^\s*([A-Za-z_]\w*)\s*\n\s*\{", re.M)
_ENTRY_BODY = re.compile(r"^\s*([A-Za-z_]\w*)\s*\n\s*\{([^}]*)\}", re.M)
_TYPE = re.compile(r"\btype\s+(\w+)\s*;")


def polymesh_dir(workspace) -> Path:
    return Path(workspace) / "constant" / "polyMesh"


def polymesh_problems(workspace) -> tuple[str, ...]:
    poly = polymesh_dir(workspace)
    if not poly.is_dir():
        return ("no constant/polyMesh directory",)
    problems: list[str] = []
    for component in POLYMESH_COMPONENTS:
        path = poly / component
        if not path.is_file():
            problems.append(f"missing {component}")
        elif path.stat().st_size == 0:
            problems.append(f"empty {component}")
    return tuple(problems)


def is_delivered(workspace) -> bool:
    return not polymesh_problems(workspace)


def delivery_problem(workspace) -> str:
    problems = polymesh_problems(workspace)
    if not problems:
        return ""
    return ("[BODYFIT] constant/polyMesh is incomplete - " + ", ".join(problems)
            + ". The mesh build did not finish (a killed, timed-out or cancelled run leaves a "
              "partial polyMesh); re-run the mesh. Why: " + why_no_mesh(workspace))


RULE_NO_MESH_WHY = "LAD-cfd-tmp70"


def no_mesh_why(record: dict) -> str:
    """LAD-cfd-tmp70: why no mesh was written, from every route's own record (and the wall's and the last rung's):
    never empty."""
    bits = []
    surf = record.get("surface") or {}
    if isinstance(surf, dict) and surf.get("why") and not surf.get("ok", True):
        bits.append(f"wall: {surf['why']}")
    for r in record.get("routes") or []:
        if isinstance(r, dict) and r.get("route"):
            why = r.get("why") or ("its mesh failed the checks" if r.get("fatal") else
                                   "it ended without a mesh and said nothing (exit code only)")
            bits.append(f"route {r['route']}: {why}")
    rung = record.get("last_rung") or {}
    if isinstance(rung, dict) and rung.get("tries") and not rung.get("delivered"):
        bits.append("last rung: no sound plain-tetrahedra fill either")
    return "; ".join(str(b) for b in bits)[:1500] or "no step was started (no route record at all)"


def why_no_mesh(workspace) -> str:
    """LAD-cfd-tmp70: the builder's own why from its report, or - with no report - that it ended before writing one."""
    import json
    rep = Path(workspace) / "bodyfit_report.json"
    if not rep.is_file():
        return ("the mesh builder ended before it wrote its report (stopped from outside or crashed), "
                "so no step could say why")
    try:
        record = json.loads(rep.read_text(errors="replace"))
    except ValueError:
        return "the mesh builder's report could not be read"
    return str(record.get("no_mesh_why") or no_mesh_why(record))


def boundary_patch_names(workspace) -> list[str]:
    b = polymesh_dir(workspace) / "boundary"
    if not b.exists():
        return []
    return [n for n in _ENTRY.findall(b.read_text(errors="replace")) if n != "FoamFile"]


def boundary_foam_types(workspace) -> dict[str, str]:
    b = polymesh_dir(workspace) / "boundary"
    if not b.exists():
        return {}
    out: dict[str, str] = {}
    for m in _ENTRY_BODY.finditer(b.read_text(errors="replace")):
        name, body = m.group(1), m.group(2)
        if name == "FoamFile":
            continue
        t = _TYPE.search(body)
        if t:
            out[name] = t.group(1)
    return out


def reconcile_boundary_types(workspace, intake_patches: list) -> str:
    actual = boundary_foam_types(workspace)
    if not actual:
        return ""
    bad: list[str] = []
    mistyped: list[dict] = []
    for p in intake_patches or []:
        role = str(p.get("type", "")).strip()
        name = str(p.get("name", "")).strip()
        want = ROLE_REQUIRED_FOAM_TYPE.get(role)
        if want and name in actual and actual[name] != want:
            bad.append(f"{name}: declared role {role!r} requires OpenFOAM type {want!r}, "
                       f"actual boundary has {actual[name]!r}")
            mistyped.append({"name": name, "declared": role, "want": want, "got": actual[name]})
    if bad:
        from meshpipeline.contracts.failure_cause import FailureCause
        from meshpipeline.engines.gates import refuse
        return refuse("[BOUNDARY_TYPE_MISMATCH] the generated polyMesh boundary contradicts the "
                      "declared contract - " + "; ".join(bad) + ". The mesh would solve wrong; "
                      "re-run the mesh (the type retype/emission step failed).",
                      FailureCause.BOUNDARY_TYPE, mistyped=mistyped)
    return ""


__all__ = ["POLYMESH_COMPONENTS", "ROLE_REQUIRED_FOAM_TYPE", "boundary_foam_types",
           "boundary_patch_names", "delivery_problem", "no_mesh_why", "why_no_mesh", "is_delivered", "polymesh_dir",
           "polymesh_problems", "reconcile_boundary_types"]
