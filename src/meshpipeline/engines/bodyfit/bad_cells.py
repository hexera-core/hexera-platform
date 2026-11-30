# Responsibility: Say where a checked polyMesh is broken or badly shaped: the centres of the faces and cells checkMesh put in its sets (wrong-oriented, negative or zero volume, open, skew, past 70 degrees, ...).
# Owns: the reading of constant/polyMesh/sets and of just enough of the mesh to place them.
# Boundaries: reads files only; it judges nothing (checkMesh did) and changes no mesh. Route A2 (LAD-cfd-18) uses the places to give up the layers there only.
# Collaborates with: engines/bodyfit/runner.py (after checkMesh, before the next pass).
from __future__ import annotations

import gzip
import re
from pathlib import Path

import numpy as np

#: the checkMesh sets that name a place the layers broke or folded (faces or cells; any not written is skipped)
SETS = ("wrongOrientedFaces", "zeroVolumeCells", "nonClosedCells", "concaveCells", "underdeterminedCells",
        "skewFaces", "nonOrthoFaces", "lowWeightFaces", "zeroAreaFaces", "lowVolRatioFaces", "concaveFaces",
        "warpedFaces", "lowQualityTetFaces", "negativeVolumeCells")
#: at most this many places are kept (evenly sampled): enough to mark every bad spot, never a huge list
MAX_PLACES = 20000


def _raw(p: Path) -> bytes:
    if p.exists():
        return p.read_bytes()
    gz = p.with_name(p.name + ".gz")
    if gz.exists():
        return gzip.open(gz, "rb").read()
    raise FileNotFoundError(p)


def _body(raw: bytes) -> tuple[str, str, bytes]:
    m = re.search(rb"FoamFile\s*\{(.*?)\}", raw, re.S)
    head = m.group(1) if m else b""
    fmt = re.search(rb"format\s+(\w+)", head)
    cls = re.search(rb"class\s+(\w+)", head)
    return ((fmt.group(1).decode() if fmt else "ascii"), (cls.group(1).decode() if cls else ""),
            re.sub(rb"//[^\n]*", b"", raw[m.end() if m else 0:]))


def _list(body: bytes) -> np.ndarray:
    """The first ascii label list of a file's body: `N ( a b c ... )`."""
    m = re.search(rb"(\d+)\s*\(", body)
    if not m:
        return np.zeros(0, dtype=np.int64)
    n = int(m.group(1))
    j = body.index(b")", m.end())
    return np.array(body[m.end():j].split()[:n], dtype=np.int64)


def _labels(p: Path) -> tuple[np.ndarray, str]:
    fmt, cls, body = _body(_raw(p))
    if fmt != "ascii":
        raise ValueError(f"{p.name} is {fmt}: only ascii sets are read")
    return _list(body), cls


def _points(pm: Path) -> np.ndarray:
    fmt, _cls, body = _body(_raw(pm / "points"))
    if fmt != "ascii":
        raise ValueError("points are not ascii")
    m = re.search(rb"(\d+)\s*\(", body)
    n = int(m.group(1)) if m else 0
    txt = body[m.end():].replace(b"(", b" ").replace(b")", b" ") if m else b""
    return np.array(txt.split()[:3 * n], dtype=float).reshape(-1, 3)


def _face_centres(pm: Path, faces: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """The centres of the given faces (ascii faceList `3(a b c)` one per line, or a faceCompactList)."""
    if not len(faces):
        return np.zeros((0, 3))
    fmt, cls, body = _body(_raw(pm / "faces"))
    if fmt != "ascii":
        raise ValueError("faces are not ascii")
    if "Compact" in cls:
        m = re.search(rb"(\d+)\s*\(", body)
        if m is None:
            raise ValueError("faces: no list")
        j = body.index(b")", m.end())
        off = np.array(body[m.end():j].split(), dtype=np.int64)
        rest = body[j + 1:]
        m2 = re.search(rb"(\d+)\s*\(", rest)
        if m2 is None:
            raise ValueError("faces: no second list")
        k = rest.index(b")", m2.end())
        flat = np.array(rest[m2.end():k].split(), dtype=np.int64)
        return np.array([pts[flat[off[f]:off[f + 1]]].mean(axis=0) for f in faces])
    m = re.search(rb"(\d+)\s*\(\s*\n", body)
    if m is None:
        raise ValueError("faces: no list")
    lines = body[m.end():].split(b"\n")
    out = []
    for f in faces:
        ln = lines[int(f)].strip()
        ids = np.array(ln[ln.index(b"(") + 1:ln.rindex(b")")].split(), dtype=np.int64)
        out.append(pts[ids].mean(axis=0))
    return np.array(out)


def bad_places(workspace) -> tuple[np.ndarray, dict]:
    """(places in metres (k, 3), {set name: count}) of everything checkMesh put in its sets beside the mesh.
    Empty when it wrote none."""
    pm = Path(workspace) / "constant" / "polyMesh"
    sets = pm / "sets"
    counts: dict = {}
    faces: list[np.ndarray] = []
    cells: list[np.ndarray] = []
    if not sets.is_dir():
        return np.zeros((0, 3)), counts
    for name in SETS:
        p = sets / name
        if not (p.exists() or p.with_name(name + ".gz").exists()):
            continue
        try:
            labels, cls = _labels(p)
        except (OSError, ValueError):
            continue
        counts[name] = int(len(labels))
        (cells if "cell" in cls.lower() else faces).append(labels)
    if not counts:
        return np.zeros((0, 3)), counts
    pts = _points(pm)
    f = np.unique(np.concatenate(faces)) if faces else np.zeros(0, dtype=np.int64)
    c = np.unique(np.concatenate(cells)) if cells else np.zeros(0, dtype=np.int64)
    if len(c):
        # a cell is placed at the centre of a face it owns
        _fmt, _cls, ob = _body(_raw(pm / "owner"))
        own = _list(ob)
        first: dict[int, int] = {}
        for i in np.where(np.isin(own, c))[0]:
            first.setdefault(int(own[i]), int(i))
        f = np.unique(np.concatenate([f, np.array(list(first.values()), dtype=np.int64)]))
    if len(f) > MAX_PLACES:
        f = f[np.linspace(0, len(f) - 1, MAX_PLACES).astype(np.int64)]
    return _face_centres(pm, f, pts), counts


__all__ = ["MAX_PLACES", "SETS", "bad_places"]
