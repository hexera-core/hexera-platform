# Responsibility: Count the warnings cfMesh prints while it builds a mesh and say them in plain words with the result.
# Owns: which warning lines are read, how each is counted, and the sentences they are told in.
# Boundaries: reads the mesher's log only; judges nothing (the finished mesh's own check does that).
"""cfMESH'S OWN WARNINGS ARE COUNTED AND TOLD (LAD-cfd-34).

cartesianMesh prints FOAM warnings as it builds: a wall-layer request it will not split ("The specified number of
boundary layers for patch body_0 is less than 2... boundary layers disabled for this patch!"), surface points it found
facing the wrong way and reworked, and - at each round of its untangling - the faces pointing the wrong way, collapsed
cell pieces, warped and skewed faces it still had. None of it reached the user. Now each kind is counted and said:

- a layer request it did not split: which walls, and that they keep the one layer the mesher always builds;
- what it found and worked on while building: the LAST count of each kind it printed (the nearest to the mesh it
  finished), said as found while building - the finished mesh's own check (checkMesh) is what judges the mesh.
"""
from __future__ import annotations

import re
from pathlib import Path

#: LAD-cfd-34: cfMesh's own warnings are counted and told in plain words with the result.
WARNINGS_RULE = "LAD-cfd-34"
#: The quality record's key for the counts.
WARNINGS_KEY = "cfmesh_warnings"

_NOT_SPLIT = re.compile(r"number of boundary layers for patch (\S+) is less than 2")
_INVERTED_POINTS = re.compile(r"Found (\d+) points with inverted surface normals")
#: the in-build checks, by kind: (pattern, singular words, plural words)
_IN_BUILD = {
    "wrong_way_faces": (re.compile(r"Error in face pyramids: (\d+) faces pointing the wrong way"),
                        "face pointing the wrong way", "faces pointing the wrong way"),
    "collapsed_cell_parts": (re.compile(r"(\d+) zero or negative part tetrahedra detected"),
                             "collapsed cell piece", "collapsed cell pieces"),
    "warped_faces": (re.compile(r"(\d+) faces with severe warpage"), "badly warped face", "badly warped faces"),
    "skewed_faces": (re.compile(r"^(\d+) highly skew faces detected", re.M), "badly skewed face",
                     "badly skewed faces"),
}


def count(log_text: str) -> dict:
    """{kind: count} from a cartesianMesh log: 'layers_not_split' (the walls, a list), 'inverted_surface_points' (all
    it reworked), and each in-build check's LAST count. {} when it printed none."""
    text = str(log_text or "")
    out: dict = {}
    walls = list(dict.fromkeys(m.group(1) for m in _NOT_SPLIT.finditer(text)))
    if walls:
        out["layers_not_split"] = walls
    inv = sum(int(m.group(1)) for m in _INVERTED_POINTS.finditer(text))
    if inv:
        out["inverted_surface_points"] = inv
    for kind, (rx, _one, _many) in _IN_BUILD.items():
        got = [int(m.group(1)) for m in rx.finditer(text)]
        if got and got[-1] > 0:
            out[kind] = got[-1]
    return out


def read(workspace) -> dict:
    """count() of the case's mesher log (the protective re-mesh's when that is the mesh kept is not told apart)."""
    try:
        return count((Path(workspace) / "cartesianMesh.log").read_text(errors="replace"))
    except OSError:
        return {}


def told(counts: dict) -> list[str]:
    """The plain lines for `counts` (count()): never a tool name, never a verdict on the finished mesh."""
    lines: list[str] = []
    walls = counts.get("layers_not_split") or []
    if walls:
        n = len(walls)
        lines.append(f"One wall layer was asked, so the mesher kept its single wall layer on {n} wall "
                     f"surface{'s' if n != 1 else ''} as built: it splits that layer only when 2 or more are asked.")
    parts = []
    inv = int(counts.get("inverted_surface_points") or 0)
    if inv:
        parts.append(f"{inv:,} surface point{'s' if inv != 1 else ''} facing the wrong way")
    for kind, (_rx, one, many) in _IN_BUILD.items():
        n = int(counts.get(kind) or 0)
        if n:
            parts.append(f"{n:,} {one if n == 1 else many}")
    if parts:
        said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        lines.append(f"While building, the mesher found and worked on {said}; the finished mesh was checked "
                     "after that.")
    return lines


__all__ = ["WARNINGS_KEY", "WARNINGS_RULE", "count", "read", "told"]
