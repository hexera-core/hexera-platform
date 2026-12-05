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
    """LAD-cfd-tmp74: with no complete mesh, the plain reason first, in one sentence, then what was tried next - never
    the mesh folder's name, a tool's name or raw error text (why_no_mesh)."""
    problems = polymesh_problems(workspace)
    if not problems:
        return ""
    return "No mesh was made: " + why_no_mesh(workspace)


RULE_NO_MESH_WHY = "LAD-cfd-tmp70"
#: LAD-cfd-tmp74, A NO-MESH REASON IN THE USER'S WORDS (the sweep: 105 runs / 37 cases ended on "constant/polyMesh is
#: incomplete"; with tmp70's why 40 still named the tetrahedra program, 40 carried raw "Exception:" text, 7 a negative
#: number of seconds, and 28 gave the wrong reason): the reason leads, every tool name and raw error is put in plain
#: words, and the step-aside, the triangle file on the ground and the fill test give their own reasons.
RULE_PLAIN = "LAD-cfd-tmp74"

#: the ways a hex core run tries, as the user is told them (internal flow's "i" ways the same)
WAY_WORDS = {"A": "layers grown with the fill", "A2": "layers grown with the fill, thinned where it broke",
             "P": "our own wall layers", "P1": "our own wall layers with the second filler",
             "B": "layers added after the fill", "T": "plain tetrahedra with no layers",
             "T1": "plain tetrahedra with no layers, second filler"}

#: raw phrases -> plain words, in order (the first that matches a whole why wins where it says `whole`)
_PLAIN_WHOLE = (
    (re.compile(r"segment and a facet intersect|two facets intersect|facets intersect", re.I),
     "the surface the fill starts from crosses itself"),
    (re.compile(r"overlapping facets|duplicated facets", re.I), "the surface the fill starts from overlaps itself"),
    (re.compile(r"HXT 3D mesh failed|3D mesh failed", re.I), "the tetrahedra fill failed on this wall"),
    (re.compile(r"\bexit -\d+|signal \d+|Segmentation fault|Killed\b", re.I), "the step crashed"),
)
_PLAIN_PARTS = (
    (re.compile(r"not started: about [\d.,]+ s expected, -?[\d.,]+ s left", re.I),
     "not started: the run's time was used up"),
    (re.compile(r"\(?\s*-[\d.,]+\s*s(?:econds)?\b( left)?\)?", re.I), ""),
    (re.compile(r"(?<![\w.])-\d[\d.,]*\s*"), ""),
    (re.compile(r"gmsh'?s HXT filler", re.I), "the fast tetrahedra filler"),
    (re.compile(r"gmsh'?s Delaunay filler", re.I), "the second tetrahedra filler"),
    (re.compile(r"gmsh'?s (own )?layers", re.I), "layers grown with the fill"),
    (re.compile(r"\b(gmsh|HXT|TetGen|Netgen|CGAL|mmgs?|MMG|VTK|OpenCascade|OCC)\b('s)?", re.I), "the mesher"),
    (re.compile(r"\b(snappyHexMesh|snappy|cfMesh|cartesianMesh|OpenFOAM|checkMesh|blockMesh|subsetMesh|foamToVTK|"
                r"gmshToFoam|stitchMesh)\b('s)?", re.I), "the mesh tool"),
    (re.compile(r"\bBOPAlgo_\w+|\bStd\w*_\w+|\b[A-Z]\w*(Exception|Error|Failure)\b:?\s*"), ""),
    (re.compile(r"\bException:?\s*|\bTraceback\b", re.I), ""),
    (re.compile(r"\bexit -?\d+\b|\(exit code only\)|exit code only", re.I), "it stopped"),
    (re.compile(r"constant/polyMesh|polyMesh", re.I), "mesh"),
    (re.compile(r"\broute (i?)([A-Z]\d?)\b"), lambda m: WAY_WORDS.get(m.group(2), "another way")),
)


def plain(why) -> str:
    """LAD-cfd-tmp74: one step's raw why in the user's words (no tool name, no raw error, no negative number)."""
    text = " ".join(str(why or "").split())
    for pat, words in _PLAIN_WHOLE:
        if pat.search(text):
            return words
    for pat, words in _PLAIN_PARTS:
        text = pat.sub(words, text)
    text = re.sub(r"\s+([,;:.)])", r"\1", re.sub(r"\(\s*\)", "", text))
    text = re.sub(r"\s{2,}", " ", text).strip(" :;,-")
    text = re.sub(r"(the mesher )+", "the mesher ", text)
    return text or "it stopped without saying why"


def _way(route) -> str:
    r = str(route or "")
    return WAY_WORDS.get(r[1:] if r[:1] == "i" and r[1:] in WAY_WORDS else r, "another way")


def no_mesh_why(record: dict) -> str:
    """LAD-cfd-tmp70 + tmp74: why no mesh was written, in plain words: the reason first (the run's own memory stop, the
    wall, the wrap, the triangle file on the ground, the fill test, else the first way's why), then what was tried
    next. Never empty, never a wrong reason when nothing was tried."""
    if record.get("out_of_memory") and record.get("no_mesh_why"):
        return str(record["no_mesh_why"])
    lead = ""
    surf = record.get("surface") or {}
    if isinstance(surf, dict) and surf.get("why") and surf.get("ok") is False:
        lead = f"the wall could not be made ({plain(surf['why'])})"
    wrap = record.get("wrap") or {}
    if not lead and isinstance(wrap, dict) and wrap.get("refused"):
        lead = f"the wall could not be wrapped ({plain(wrap['refused'])})"
    if not lead and record.get("wrap_not_run"):
        lead = f"the file's own surface could not be used and it was not wrapped ({plain(record['wrap_not_run'])})"
    nc = record.get("not_closed") or {}
    if not lead and isinstance(nc, dict) and (nc.get("loose_faces") or nc.get("open_edges")):
        lead = (f"the part's surface is not closed ({int(nc.get('loose_faces') or 0)} loose faces, "
                f"{int(nc.get('open_edges') or 0)} open edges)")
    probe = record.get("fill_probe") or {}
    tried = []
    for r in record.get("routes") or []:
        if isinstance(r, dict) and r.get("route"):
            why = r.get("why") or ("its mesh had broken cells" if r.get("fatal") else "it stopped without saying why")
            tried.append(f"{_way(r['route'])} ({plain(why)})")
    rung = record.get("last_rung") or {}
    if isinstance(rung, dict) and rung.get("tries") and not rung.get("delivered") and not any(
            str((r or {}).get("route", "")).lstrip("i").startswith("T") for r in record.get("routes") or []):
        tried.append("plain tetrahedra with no layers (no sound fill either)")
    if isinstance(probe, dict) and probe.get("ok") is not True and probe.get("why"):
        tried.insert(0, f"a quick fill test of the bare wall ({plain(probe['why'])})")
    if not lead and tried:
        lead, tried = f"every way was tried and none gave sound cells; first, {tried[0]}", tried[1:]
    if not lead:
        lead = "the run stopped before any way of meshing was started"
    out = lead[0].upper() + lead[1:] + "."
    if tried:
        out += " Then tried: " + "; ".join(tried) + "."
    return out[:1500]


def _outcome_words(ws: Path) -> str:
    """The words a step aside or a stop before the routes wrote into bodyfit_outcome.json (internal step aside, a file
    that is not closed, a wrap refused) - LAD-cfd-tmp74: those runs have no report, or a report with no route."""
    import json
    try:
        o = json.loads((ws / "bodyfit_outcome.json").read_text(errors="replace"))
    except (OSError, ValueError):
        return ""
    if not isinstance(o, dict):
        return ""
    prob = o.get("problem") if isinstance(o.get("problem"), dict) else {}
    words = str(prob.get("words") or o.get("words") or "").strip()
    if o.get("stepped_aside") and words:
        return f"hex core stepped aside for this part: {plain(words)}"
    return plain(words) if words and (o.get("not_closed") or o.get("wrap_refused") or o.get("ground_unusable")) else ""


def why_no_mesh(workspace) -> str:
    """LAD-cfd-tmp70 + tmp74: the builder's own reason (its report, or the step aside's or the early stop's words), in
    plain words; with neither, that it was stopped before it could say."""
    import json
    ws = Path(workspace)
    early = _outcome_words(ws)
    rep = ws / "bodyfit_report.json"
    record: dict = {}
    if rep.is_file():
        try:
            got = json.loads(rep.read_text(errors="replace"))
            record = got if isinstance(got, dict) else {}
        except ValueError:
            record = {}
    if early and not record.get("routes"):
        return early[0].upper() + early[1:] + ("" if early.endswith(".") else ".")
    if record:
        return no_mesh_why(record)
    if early:
        return early[0].upper() + early[1:] + ("" if early.endswith(".") else ".")
    return "The mesh builder was stopped before it could say why (ended from outside, or it crashed)."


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
