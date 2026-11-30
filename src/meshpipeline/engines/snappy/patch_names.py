# Responsibility: A patch named like an OpenFOAM patch GROUP gets a private name while snappyHexMesh runs, and its own name back before anything else reads the mesh (docs/RULES.md RUN-15): OpenFOAM erases a group that shares a patch's name, and snappyHexMesh's leak-path step then stops on every rank ("wall not found in table").
# Owns: the group names, the private name, the rename of the case's dicts and boundary files before the run and the exact undo after it.
# Boundaries: text on disk in the case folder only (system dicts, polyMesh/boundary files, logs); it knows no patch contract and changes no type, no group and no file name.
# Collaborates with: engines/snappy/native._run_snappy_local (hides at the start, shows back before the result is read), engines/snappy/parallel_stages (RUN-14, the fallback when a run still stops in the leak-path step).
"""PATCH NAMES THAT ARE GROUP NAMES, HIDDEN WHILE snappyHexMesh RUNS.

OpenFOAM puts every patch in the group of its type (a wall patch in the group `wall`, a symmetry plane
in `symmetryPlane`, a processor boundary in `processor`) and then REMOVES any group that has the same
name as a patch (polyBoundaryMesh::calcGroupIDs: "Removed group 'wall' which clashes with patch 1 of
the same name"). snappyHexMesh v2412 looks the group `wall` up when it traces a leak into a sealed
space (meshRefinement::writeLeakPath), so a body patch the user named `wall` stopped every rank, serial
too (job 531a257b; reproduced on testlab-4). The leak closure needs that step, so the patch gets a
private name for the run and its own name back after it: the sealed space stays closed and empty, and
the delivered mesh carries exactly the names it always did.

The rename touches names only: never a `type`, never a group (`inGroups`), never a file (`wall.stl`,
`wall.eMesh`), never a surface's own region key (the solid name in the STL). The undo replaces the
private name everywhere it was written - it occurs nowhere else.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

RULE = "RUN-15"
#: the groups OpenFOAM makes from patch types (a wall's own group, the constraint types', the processor boundaries')
GROUP_NAMES = frozenset({"wall", "processor", "processorCyclic", "cyclic", "cyclicAMI", "cyclicACMI", "cyclicSlip",
                         "symmetry", "symmetryPlane", "wedge", "empty", "nonuniformTransformCyclic"})
#: the private name's ending; the name it gets is <name><SUFFIX>
SUFFIX = "_hxown"
#: the record of the names hidden for the run, beside the case
FILE = "hidden_patch_names.json"
DICTS = ("system/blockMeshDict", "system/snappyHexMeshDict", "system/createPatchDict")


def private(name: str) -> str:
    return f"{name}{SUFFIX}"


def _token(name: str) -> re.Pattern:
    # a whole word: not part of a longer name, not a file (wall.stl), not inside a quoted file path
    return re.compile(rf'(?<![\w./"-]){re.escape(name)}(?![\w.-])')


def _named(text: str, name: str) -> bool:
    """`name` is a patch name in this dict text: `name <n>;`, a dictionary key `<n> {`, or a word in a patch list."""
    return bool(re.search(rf"\bname\s+{re.escape(name)}\s*;", text)
                or re.search(rf'(?<![\w."-]){re.escape(name)}\s*\{{', text))


def _rename_dict(text: str, name: str, new: str) -> str:
    """Every name-position `name` in a dict becomes `new` - never after `type`, never a file, and on the
    snappyHexMeshDict's geometry line only the `name <n>;` entries (its region keys are the STL's solid names)."""
    out = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("geometry"):
            out.append(re.sub(rf"\bname\s+{re.escape(name)}\s*;", f"name {new};", line))
            continue
        tok = _token(name)
        pieces, last = [], 0
        for m in tok.finditer(line):
            if re.search(r"\btype\s+$", line[:m.start()]):
                continue
            pieces.append(line[last:m.start()] + new)
            last = m.end()
        out.append("".join(pieces) + line[last:])
    return "".join(out)


def _boundary_files(ws: Path) -> list[Path]:
    return [p for p in ws.rglob("boundary") if p.parent.name == "polyMesh" and p.is_file()]


def hide(workspace) -> dict[str, str]:
    """Before the run: every patch of this case named like an OpenFOAM group gets its private name in the case's dicts
    and in any mesh already on disk (a kept snapped mesh); {name: private name}, recorded beside the case ({} when
    no name clashes - nothing is touched then)."""
    ws = Path(workspace)
    texts = {}
    for rel in DICTS:
        try:
            texts[rel] = (ws / rel).read_text()
        except OSError:
            continue
    whole = "\n".join(texts.values())
    names = sorted(n for n in GROUP_NAMES if any(_named(t, n) for t in texts.values()) and private(n) not in whole)
    if not names:
        return {}
    mapping = {n: private(n) for n in names}
    for rel, t in texts.items():
        new = t
        for n, p in mapping.items():
            new = _rename_dict(new, n, p)
        if new != t:
            (ws / rel).write_text(new)
    for f in _boundary_files(ws):
        t = f.read_text(errors="replace")
        new = t
        for n, p in mapping.items():
            new = re.sub(rf"(?m)^(\s*){re.escape(n)}(\s*)$", rf"\g<1>{p}\g<2>", new)   # a patch entry's key line only
        if new != t:
            f.write_text(new)
    (ws / FILE).write_text(json.dumps({"rule": RULE, "names": mapping}))
    logger.warning("snappy: patch name(s) %s are OpenFOAM group names - meshed as %s and named back after (%s)",
                   names, [mapping[n] for n in names], RULE)
    return mapping


def hide_meshes(workspace) -> None:
    """A mesh put on disk after hide() (a kept snapped mesh unpacked for a layers-only run) takes the same private
    names, so the dict's layers find their patches."""
    ws = Path(workspace)
    try:
        mapping = dict(json.loads((ws / FILE).read_text()).get("names") or {})
    except (OSError, ValueError, AttributeError):
        return
    for f in _boundary_files(ws):
        t = f.read_text(errors="replace")
        new = t
        for n, p in mapping.items():
            new = re.sub(rf"(?m)^(\s*){re.escape(n)}(\s*)$", rf"\g<1>{p}\g<2>", new)
        if new != t:
            f.write_text(new)


def show(workspace) -> dict[str, str]:
    """After the run, before anything reads the mesh: every private name back to the patch's own name - the dicts,
    every polyMesh/boundary file (processor, kept, phase) and the logs; the record removed. {name: private name}."""
    ws = Path(workspace)
    try:
        mapping = dict(json.loads((ws / FILE).read_text()).get("names") or {})
    except (OSError, ValueError, AttributeError):
        return {}
    files = [ws / rel for rel in DICTS] + _boundary_files(ws) + sorted(ws.glob("*.log"))
    for f in files:
        try:
            t = f.read_text(errors="replace")
        except OSError:
            continue
        new = t
        for n, p in mapping.items():
            new = new.replace(p, n)
        if new != t:
            f.write_text(new)
    (ws / FILE).unlink(missing_ok=True)
    return mapping


__all__ = ["DICTS", "FILE", "GROUP_NAMES", "RULE", "SUFFIX", "hide", "hide_meshes", "private", "show"]
