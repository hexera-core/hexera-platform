# Responsibility: Measure every cell of an OpenFOAM polyMesh the way checkMesh does - non-orthogonality, skewness, aspect ratio, determinant, volume, orthogonal quality - so a user's limit that allows a share of cells past it ("non-ortho under 65 for 99% of cells") is measured as a share, not only as the worst cell; in blocks of faces, with a working set held to a share of the machine's memory (RUN-17).
# Boundaries: pure numpy over the polyMesh files (points, faces, owner, neighbour; ascii or binary); it writes nothing and runs no OpenFOAM. A mesh it cannot read (missing, past the size it measures, past the memory it may use) gives None, and the caller says the share was not measured.
# Collaborates with: engines/cfd_requirements.py (the user's limits, asked against delivered), engines/cfd_picked.py (read, _faces on the walls), engines/snappy/polymesh_surface.py (the same ascii format).
"""HOW EACH FIGURE IS MEASURED (OpenFOAM's primitiveMeshTools definitions):

* face centres and areas by triangles fanned from the face's mean point; cell volumes and centres by pyramids from
  the mean of the cell's face centres.
* non-orthogonality (degrees): on each internal face, the angle between the face normal and the line joining the two
  cell centres; a cell's figure is the worst of its faces (checkMesh reports the worst face).
* skewness: the distance from the face centre to where the line between the cell centres crosses the face, over the
  face's own size in that direction (checkMesh's measure); boundary faces too. A cell's figure is its worst face.
* aspect ratio: the larger of the ratio of the cell's projected areas and (1/6) x its face area over volume^(2/3)
  (1 for a cube).
* determinant: det(sum over the faces of S S / |S|) over 8 x (sum |S| / 6)^3 (1 for a cube; near 0 for a flat cell).
* orthogonal quality (Fluent's): the smallest cosine, over a cell's faces, between the face normal and the lines
  from the cell centre to the face centre and to the next cell centre (1 is perfect).
* volume: the cell volume, m^3.

RUN-17, MEMORY HELD TO A SHARE OF THE MACHINE. The first version built every face-vertex temporary of the whole mesh at
once (P[V] three times, cross products, sums): 14.6 GB at its peak on a 4.36 M-cell cfMesh mesh in the lab, and the
16 GB worker of the aircraft run (4.88 M snappy cells, 13 M faces) was killed by it in the finalize step, the job left
hanging. Now the mesh is read in blocks of the file (labels as int32, no Python object per number), the face
geometry and every figure are computed FACE_BLOCK faces at a time in three passes (cell centres estimated, cell
volumes and centres, the figures), and only the per-cell sums and results live across blocks. Before reading, the
working set is estimated from the counts in the owner file's note; a mesh whose estimate passes MEMORY_SHARE of the
process's memory is not measured (the row says the worst figures are the measure), never measured into an OOM kill.
"""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

#: the most cells measured cell by cell (beyond it the worst figures checkMesh reports are the measure, and said)
MAX_CELLS = 8_000_000
RULE_MEMORY = "RUN-17"
#: the share of this process's memory the measure may hold (the 16 GB worker: 4 GB)
MEMORY_SHARE = 0.25
#: faces per block: the block's own temporaries are about 1.5 kB a face (~100 MB; measured, 1 M-cell grid)
FACE_BLOCK = 1 << 16
#: bytes read from a file at a time
READ_BLOCK = 1 << 26
#: face vertices per face assumed when a mesh's own count is not yet known (hex faces 4; cfMesh polyhedra 5-6)
FACE_VERTS_EST = 6
#: float64 arrays per cell held at once (centres, volumes, the figures, the aspect and determinant sums)
PER_CELL_FLOATS = 24
BLOCK_BYTES = 1500 * FACE_BLOCK
#: a mesh's cells read from its faces when its owner file has no note: hex meshes have 3 faces a cell, polyhedra more
FACES_PER_CELL_LOW = 2.5
_ASCII = re.compile(rb"format\s+ascii\s*;")
_LIST = re.compile(rb"\n\s*(\d+)\s*\n?\s*\(")
_TR = bytes.maketrans(b"()", b"  ")
_NOTE = re.compile(rb"nPoints:\s*(\d+)\s+nCells:\s*(\d+)\s+nFaces:\s*(\d+)\s+nInternalFaces:\s*(\d+)")


# #
# RUN-17: the working set, before anything is read
# #

def _limit_bytes() -> int:
    """The memory this process may use: its cgroup's limit (v2 memory.max, v1 limit_in_bytes), else the machine's
    total (/proc/meminfo), else 16 GiB."""
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            v = Path(p).read_text().strip()
            if v and v != "max" and 0 < int(v) < (1 << 62):
                return int(v)
        except (OSError, ValueError):
            continue
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 16 << 30


def _pm(case, region: str | None) -> Path:
    return Path(case) / "constant" / (f"{region}/polyMesh" if region else "polyMesh")


def counts(case, region: str | None = None) -> dict | None:
    """{"points", "cells", "faces", "internal"} from the owner file's note (OpenFOAM writes it), or None."""
    try:
        with open(_pm(case, region) / "owner", "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    m = _NOTE.search(head)
    if m is not None:
        return dict(zip(("points", "cells", "faces", "internal"), (int(x) for x in m.groups()), strict=True))
    # no note (cfMesh writes none): the lists' own counts, the cells taken as faces / FACES_PER_CELL_LOW (more cells
    # than any real mesh has for its faces, so the estimate errs high)
    try:
        nf = _list_count(_pm(case, region) / "owner")
        npts = _list_count(_pm(case, region) / "points")
    except OSError:
        return None
    if not nf or not npts:
        return None
    return {"points": npts, "cells": int(nf / FACES_PER_CELL_LOW), "faces": nf, "internal": None, "estimated": True}


def _list_count(path: Path) -> int | None:
    with open(path, "rb") as fh:
        head = fh.read(1 << 16)
    end = head.find(b"}", head.find(b"FoamFile")) + 1 if b"FoamFile" in head[:4096] else 0
    m = _LIST.search(head, end)
    return int(m.group(1)) if m else None


def working_set(*, points: int, cells: int, faces: int, face_verts: int | None = None) -> int:
    """RUN-17: the bytes measure() holds at its peak for a mesh of these counts - the mesh as read (points float64,
    labels int32), the larger of the read's token list and the per-cell sums and figures, and one block of faces."""
    fv = int(face_verts) if face_verts else FACE_VERTS_EST * int(faces)
    mesh = 24 * int(points) + 4 * fv + 16 * int(faces)          # points, verts, first+size, owner+neighbour
    read = 5 * (fv + int(faces))                                  # the faces' tokens (int32) and their mask
    per_cell = PER_CELL_FLOATS * 8 * int(cells)
    return int(mesh + max(read, per_cell) + BLOCK_BYTES)


def fits(case, region: str | None = None) -> tuple[bool, str]:
    """RUN-17: (whether measure() may run in this process, why not in words). A mesh whose working set would pass
    MEMORY_SHARE of the process's memory is not measured - said - never a worker killed for it."""
    c = counts(case, region)
    if c is None:
        return True, ""
    need, have = working_set(points=c["points"], cells=c["cells"], faces=c["faces"]), _limit_bytes()
    if need > MEMORY_SHARE * have:
        return False, (f"not measured cell by cell: a mesh of {c['cells']:,} cells needs about {need / 2**30:.1f} GB "
                       f"to measure, more than {MEMORY_SHARE:.0%} of the {have / 2**30:.0f} GB here ({RULE_MEMORY})")
    return True, ""


# #
# reading
# #

def _labels(a: np.ndarray) -> np.ndarray:
    return a.astype(np.int32) if len(a) and int(a.max()) < (1 << 31) - 1 else a


def _ascii_array(path: Path, dtype) -> np.ndarray | None:
    """The numbers of an ascii foam list, read in blocks of the file (never the whole file at once, never a Python
    object per number), or None when the file is not ascii."""
    with open(path, "rb") as fh:
        head = fh.read(1 << 16)
        if b"FoamFile" in head[:4096] and not _ASCII.search(head[:4096]):
            return None
        end = head.find(b"}", head.find(b"FoamFile")) + 1 if b"FoamFile" in head[:4096] else 0
        m = re.compile(rb"\n\s*(\d+)\s*\n\s*\(").search(head, end)
        if m is None:
            return None
        start = m.end()
        fh.seek(0, 2)
        size = fh.tell()
        at = max(start, size - 4096)
        fh.seek(at)
        tail = fh.read()
        close = tail.rfind(b")")
        stop = at + close if close >= 0 else size
        fh.seek(start)
        parts, rest, pos = [], b"", start
        while pos < stop:
            chunk = fh.read(min(READ_BLOCK, stop - pos))
            if not chunk:
                break
            pos += len(chunk)
            buf = rest + chunk
            if pos < stop:
                cut = max(buf.rfind(b" "), buf.rfind(b"\n"))
                buf, rest = (buf[:cut], buf[cut:]) if cut > 0 else (b"", buf)
            else:
                rest = b""
            if buf.strip():
                parts.append(np.fromstring(buf.translate(_TR), dtype=dtype, sep=" "))
        return np.concatenate(parts) if parts else np.zeros(0, dtype=dtype)


def _binary(path: Path):
    """(header, raw bytes, end of header) of a binary foam file, or None when it is ascii (or not a foam file)."""
    raw = path.read_bytes()
    head = raw[:4096]
    if b"FoamFile" not in head or _ASCII.search(head) or not re.search(rb"format\s+binary\s*;", head):
        return None
    return head, raw, raw.find(b"}", raw.find(b"FoamFile")) + 1


def _is_binary(path: Path) -> bool:
    with open(path, "rb") as fh:
        head = fh.read(4096)
    return b"FoamFile" in head and not _ASCII.search(head) and bool(re.search(rb"format\s+binary\s*;", head))


def _blist(raw: bytes, at: int, dtype, width: int = 1):
    """(the binary list starting after `at`, where it ends): its count, '(' and count x width items of dtype."""
    m = _LIST.search(raw, at)
    if m is None:
        raise ValueError("no list")
    n, s = int(m.group(1)), m.end()
    nbytes = n * width * np.dtype(dtype).itemsize
    a = np.frombuffer(raw[s:s + nbytes], dtype=dtype)
    a = a.astype(np.float64) if dtype == "<f8" else _labels(a.astype(np.int64))
    return (a.reshape(-1, width) if width > 1 else a), s + nbytes


def _trim(nei: np.ndarray) -> np.ndarray:
    """The internal faces' neighbours: some writers (cfMesh) list every face with -1 for the boundary ones - the
    first version's bincount then failed and the measure was silently skipped on every cfMesh mesh."""
    if len(nei) and int(nei.min()) < 0:
        return nei[: int(np.argmax(nei < 0))]
    return nei


def _read_binary(pm: Path) -> dict | None:
    """read() for a binary polyMesh (label size from the header's arch, faces as a compact list)."""
    files = {k: _binary(pm / k) for k in ("points", "faces", "owner", "neighbour")}
    if any(v is None for v in files.values()):
        return None
    head = files["faces"][0]
    lab = "<i8" if re.search(rb"label\s*=\s*64", head) else "<i4"
    _h, raw, at = files["points"]
    pts, _ = _blist(raw, at, "<f8", 3)
    _h, raw, at = files["faces"]
    if b"faceCompactList" not in head:
        return None
    offs, end = _blist(raw, at, lab)
    labels, _ = _blist(raw, end, lab)
    files = {k: files[k] for k in ("owner", "neighbour")}
    own = _blist(files["owner"][1], files["owner"][2], lab)[0]
    nei = _trim(_blist(files["neighbour"][1], files["neighbour"][2], lab)[0])
    size = np.diff(offs).astype(np.int32)
    return {"points": pts, "verts": labels, "start": offs[:-1].astype(np.int64), "size": size, "owner": own,
            "neighbour": nei, "n_cells": int(max(int(own.max()), int(nei.max()) if len(nei) else -1)) + 1}


def _faces_of_tokens(tok: np.ndarray, n_faces: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(verts, first, size) of a faceList's tokens [k, v1..vk, k, ...]: each face's count is walked once."""
    size = np.empty(n_faces, dtype=np.int32)
    pos = 0
    step = 1 << 16
    for f0 in range(0, n_faces, step):
        f1 = min(n_faces, f0 + step)
        # a run of faces of one count (a hex mesh: all 4) is taken whole when the tokens say so
        k = int(tok[pos])
        span = tok[pos: pos + (f1 - f0) * (k + 1): k + 1]
        if len(span) == f1 - f0 and bool(np.all(span == k)):
            size[f0:f1] = k
            pos += (f1 - f0) * (k + 1)
            continue
        for f in range(f0, f1):
            k = int(tok[pos])
            size[f] = k
            pos += k + 1
    heads = np.cumsum(size.astype(np.int64) + 1) - (size.astype(np.int64) + 1)
    keep = np.ones(len(tok), dtype=bool)
    keep[heads] = False
    verts = tok[keep]
    first = np.cumsum(size.astype(np.int64)) - size
    return verts, first, size


def read(case, region: str | None = None) -> dict | None:
    """{"points", "verts" (every face's vertices end to end), "start" (each face's first), "size", "owner",
    "neighbour", "n_cells"} of the case's constant/polyMesh (a region's: constant/<region>/polyMesh), ascii or
    binary, or None when it cannot be read."""
    pm = _pm(case, region)
    try:
        if _is_binary(pm / "faces"):
            return _read_binary(pm)
    except (OSError, ValueError):
        return None
    try:
        pts = _ascii_array(pm / "points", np.float64)
        own = _ascii_array(pm / "owner", np.int32)
        nei = _ascii_array(pm / "neighbour", np.int32)
        tok = _ascii_array(pm / "faces", np.int32)
    except (OSError, ValueError):
        return None
    if pts is None or tok is None or own is None or nei is None or not len(own):
        return None
    pts = pts.reshape(-1, 3)
    verts, first, size = _faces_of_tokens(tok, len(own))
    del tok
    nei = _trim(nei)
    return {"points": pts, "verts": verts, "start": first, "size": size, "owner": own, "neighbour": nei,
            "n_cells": int(max(int(own.max()), int(nei.max()) if len(nei) else -1)) + 1}


# #
# face geometry, a block of faces at a time
# #

def _face_block(P, V, first, size, f0: int, f1: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(face centres, face area vectors, the block's vertex points, each vertex's face in the block) of faces
    f0..f1 by triangles fanned from the mean point (OpenFOAM's makeFaceCentresAndAreas)."""
    s = size[f0:f1].astype(np.int64)
    v0 = int(first[f0])
    v1 = int(first[f1 - 1]) + int(size[f1 - 1])
    fb = (first[f0:f1] - v0).astype(np.int64)
    pts = P[V[v0:v1]]
    fid = np.repeat(np.arange(f1 - f0), s)
    est = np.add.reduceat(pts, fb, axis=0) / s[:, None]
    nxt = np.arange(len(pts)) + 1
    nxt[fb + s - 1] = fb
    b = pts[nxt]
    c = est[fid]
    n = np.cross(b - pts, c - pts)
    mag = np.linalg.norm(n, axis=1)
    sum_n = np.add.reduceat(n, fb, axis=0)
    sum_a = np.add.reduceat(mag, fb)
    sum_ac = np.add.reduceat(mag[:, None] * (pts + b + c), fb, axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        ctr = np.where(sum_a[:, None] > 0, sum_ac / (3.0 * sum_a[:, None]), est)
    return ctr, 0.5 * sum_n, pts, fid


def _blocks(nf: int):
    for f0 in range(0, nf, FACE_BLOCK):
        yield f0, min(nf, f0 + FACE_BLOCK)


def _faces(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(face centres, face area vectors) of every face of `m`, a block at a time."""
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    nf = len(size)
    ctr, area = np.empty((nf, 3)), np.empty((nf, 3))
    for f0, f1 in _blocks(nf):
        ctr[f0:f1], area[f0:f1], _p, _f = _face_block(P, V, first, size, f0, f1)
    return ctr, area


# #
# measuring
# #

def measure(case) -> dict | None:
    """Every cell's figures ({name: array over cells}, plus "n_cells"), or None when the mesh cannot be read, is
    past MAX_CELLS or past the memory this process may give it (RUN-17: the worst figures are then the measure). A
    multi-region case with no single polyMesh is measured region by region (constant/<region>/polyMesh) and the
    cells put together."""
    if not (Path(case) / "constant" / "polyMesh" / "owner").exists():
        regions = sorted(p.parent.parent.name for p in (Path(case) / "constant").glob("*/polyMesh/owner"))
        parts = [f for f in (_one(case, r) for r in regions) if f]
        if not parts or len(parts) < len(regions) or sum(f["n_cells"] for f in parts) > MAX_CELLS:
            return None
        return {"n_cells": sum(f["n_cells"] for f in parts),
                **{k: np.concatenate([f[k] for f in parts]) for k in parts[0] if k != "n_cells"}}
    return _one(case, None)


def _one(case, region: str | None) -> dict | None:
    c = counts(case, region)
    if c is not None and not c.get("estimated") and c["cells"] > MAX_CELLS:
        return None
    ok, why = fits(case, region)
    if not ok:
        logger.warning("cell measures: %s", why)
        return None
    try:
        m = read(case, region)
    except Exception:  # noqa: BLE001 - a mesh that cannot be read is unmeasured, never a failed run
        logger.warning("cell measures: the polyMesh could not be read", exc_info=True)
        return None
    if m is None or m["n_cells"] > MAX_CELLS:
        return None
    try:
        return _measure(m)
    except (MemoryError, ValueError, IndexError):
        logger.warning("cell measures: not measured", exc_info=True)
        return None


def _acc(out: np.ndarray, idx: np.ndarray, vals: np.ndarray) -> None:
    """out[idx] += vals over the block's own range of cells (a block of faces touches a narrow band of them: owners
    are sorted)."""
    if not len(idx):
        return
    lo, hi = int(idx.min()), int(idx.max())
    out[lo:hi + 1] += np.bincount(idx - lo, vals, hi - lo + 1)


def volumes_and_centres(m: dict) -> tuple[np.ndarray, np.ndarray]:
    """(every cell's volume, every cell's centre) of a mesh as read() reads it, a block of faces at a time - passes 1
    and 2 of measure(), shared with the measures that need only the volumes (engines/size_smoothness)."""
    nc, own, nei = m["n_cells"], m["owner"], m["neighbour"]
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    nf, ni = len(own), len(nei)
    acc = _acc

    # pass 1 - cells' estimated centres (the mean of their face centres)
    nfc = (np.bincount(own, minlength=nc) + np.bincount(nei, minlength=nc)).astype(np.float64)
    cEst = np.zeros((nc, 3))
    for f0, f1 in _blocks(nf):
        Cf, _S, _p, _f = _face_block(P, V, first, size, f0, f1)
        o, i1 = own[f0:f1], min(f1, ni)
        for k in range(3):
            acc(cEst[:, k], o, Cf[:, k])
            if i1 > f0:
                acc(cEst[:, k], nei[f0:i1], Cf[:i1 - f0, k])
    cEst /= np.maximum(nfc, 1.0)[:, None]
    del nfc

    # pass 2 - volumes and centres by pyramids (makeCellCentresAndVols)
    vol = np.zeros(nc)
    cc = np.zeros((nc, 3))
    for f0, f1 in _blocks(nf):
        Cf, Sf, _p, _f = _face_block(P, V, first, size, f0, f1)
        o, i1 = own[f0:f1], min(f1, ni)
        pv_o = np.einsum("ij,ij->i", Sf, Cf - cEst[o]) / 3.0
        pc_o = 0.75 * Cf + 0.25 * cEst[o]
        acc(vol, o, pv_o)
        for k in range(3):
            acc(cc[:, k], o, pv_o * pc_o[:, k])
        if i1 > f0:
            n_ = nei[f0:i1]
            pv_n = np.einsum("ij,ij->i", Sf[:i1 - f0], cEst[n_] - Cf[:i1 - f0]) / 3.0
            pc_n = 0.75 * Cf[:i1 - f0] + 0.25 * cEst[n_]
            acc(vol, n_, pv_n)
            for k in range(3):
                acc(cc[:, k], n_, pv_n * pc_n[:, k])
    with np.errstate(divide="ignore", invalid="ignore"):
        cc = np.where(np.abs(vol)[:, None] > 0, cc / vol[:, None], cEst)
    return vol, cc


#: LAD-cfd-tmp11 (placeholder id): THE CELL KINDS BY VOLUME beside their counts. A hex core's wall band is many small
#: cells and its cubes few large ones: by count alone the cubes read 16% of a mesh where they fill most of the air (lab,
#: 4 Dec). A cell's kind by its faces (checkMesh's shapes): 6 quadrilaterals a hexahedron, 2 triangles + 3
#: quadrilaterals a prism, 4 triangles + 1 quadrilateral a pyramid, 4 triangles a tetrahedron, anything else a polyhedron
RULE_KIND_VOLUME = "LAD-cfd-tmp11"


def kind_of_cells(m: dict) -> np.ndarray:
    """Each cell's kind (an index into cell_census.KINDS) of a mesh as read() reads it, by its faces' count and sizes."""
    nc, own, nei, size = m["n_cells"], m["owner"], m["neighbour"], m["size"].astype(np.int64)
    ni = len(nei)
    nfc = np.bincount(own, minlength=nc) + np.bincount(nei, minlength=nc)
    tri = np.bincount(own, weights=(size == 3), minlength=nc) + np.bincount(nei, weights=(size[:ni] == 3), minlength=nc)
    quad = (np.bincount(own, weights=(size == 4), minlength=nc)
            + np.bincount(nei, weights=(size[:ni] == 4), minlength=nc))
    kind = np.full(nc, 4, np.int64)                           # polyhedra
    kind[(nfc == 6) & (quad == 6)] = 0                        # hexahedra
    kind[(nfc == 5) & (tri == 2) & (quad == 3)] = 1           # prisms
    kind[(nfc == 4) & (tri == 4)] = 2                         # tetrahedra
    kind[(nfc == 5) & (tri == 4) & (quad == 1)] = 3           # pyramids
    return kind


def kind_volume_shares(case) -> dict:
    """LAD-cfd-tmp11: {kind: % of the mesh's volume} (cell_census.KINDS) of the case's polyMesh, {} when it cannot be
    read or is past MAX_CELLS."""
    from meshpipeline.engines.cell_census import KINDS
    c = counts(case)
    if c is not None and not c.get("estimated") and c["cells"] > MAX_CELLS:
        return {}
    ok, _why = fits(case)
    if not ok:
        return {}
    try:
        m = read(case)
        if m is None or m["n_cells"] > MAX_CELLS:
            return {}
        vol, _cc = volumes_and_centres(m)
        kind = kind_of_cells(m)
    except (MemoryError, ValueError, IndexError, OSError):
        logger.warning("cell kinds by volume: not measured", exc_info=True)
        return {}
    v = np.abs(vol)
    tot = float(v.sum())
    if tot <= 0:
        return {}
    by = np.bincount(kind, weights=v, minlength=len(KINDS))
    return {k: round(100.0 * float(by[i]) / tot, 1) for i, k in enumerate(KINDS) if by[i] > 0}


def _measure(m: dict) -> dict:
    nc, own, nei = m["n_cells"], m["owner"], m["neighbour"]
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    nf, ni = len(own), len(nei)
    acc = _acc
    vol, cc = volumes_and_centres(m)

    # pass 3 - the figures, face by face, kept as each cell's worst
    non_ortho = np.full(nc, -np.inf)
    skew = np.full(nc, -np.inf)
    oq = np.full(nc, np.inf)
    smc = np.zeros((nc, 3))
    T6 = np.zeros((nc, 6))
    sumA = np.zeros(nc)
    pairs = ((0, 0), (0, 1), (0, 2), (1, 1), (1, 2), (2, 2))
    for f0, f1 in _blocks(nf):
        Cf, Sf, pts, fid = _face_block(P, V, first, size, f0, f1)
        o, i1 = own[f0:f1], min(f1, ni)
        k_in = i1 - f0 if i1 > f0 else 0
        n_ = nei[f0:i1] if k_in else nei[:0]
        magS = np.linalg.norm(Sf, axis=1)
        # non-orthogonality, internal faces
        d = cc[n_] - cc[o[:k_in]]
        with np.errstate(divide="ignore", invalid="ignore"):
            cos = np.einsum("ij,ij->i", Sf[:k_in], d) / (magS[:k_in] * np.linalg.norm(d, axis=1))
        q_d = np.nan_to_num(cos, nan=1.0)
        ortho = np.degrees(np.arccos(np.clip(q_d, -1.0, 1.0)))
        np.maximum.at(non_ortho, o[:k_in], ortho)
        np.maximum.at(non_ortho, n_, ortho)
        # skewness, every face (faceSkewness / boundaryFaceSkewness)
        Cpf = Cf - cc[o]
        dd = np.empty_like(Cf)
        dd[:k_in] = d
        nb = Sf[k_in:] / np.maximum(magS[k_in:], 1e-300)[:, None]
        dd[k_in:] = nb * np.einsum("ij,ij->i", nb, Cpf[k_in:])[:, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            sv = Cpf - (np.einsum("ij,ij->i", Sf, Cpf) / (np.einsum("ij,ij->i", Sf, dd) + 1e-300))[:, None] * dd
        msv = np.linalg.norm(sv, axis=1)
        svHat = sv / (msv + 1e-300)[:, None]
        reach = np.abs(np.einsum("ij,ij->i", svHat[fid], pts - Cf[fid]))
        fb = (first[f0:f1] - int(first[f0])).astype(np.int64)
        fd = np.maximum(0.2 * np.linalg.norm(dd, axis=1), np.maximum.reduceat(reach, fb)) + 1e-300
        sk = msv / fd
        np.maximum.at(skew, o, sk)
        np.maximum.at(skew, n_, sk[:k_in])
        # aspect ratio and determinant sums (cellClosedness, cellDeterminant)
        absS = np.abs(Sf)
        w = 1.0 / np.maximum(magS, 1e-300)
        for k in range(3):
            acc(smc[:, k], o, absS[:, k])
            acc(smc[:, k], n_, absS[:k_in, k])
        for j, (a, b) in enumerate(pairs):
            v = Sf[:, a] * Sf[:, b] * w
            acc(T6[:, j], o, v)
            acc(T6[:, j], n_, v[:k_in])
        acc(sumA, o, magS)
        acc(sumA, n_, magS[:k_in])
        # orthogonal quality
        with np.errstate(divide="ignore", invalid="ignore"):
            q_own = np.einsum("ij,ij->i", Sf, Cpf) / (magS * np.linalg.norm(Cpf, axis=1))
            fn = Cf[:k_in] - cc[n_]
            q_nei = np.einsum("ij,ij->i", -Sf[:k_in], fn) / (magS[:k_in] * np.linalg.norm(fn, axis=1))
        np.minimum.at(oq, o, np.minimum(np.nan_to_num(q_own, nan=1.0), np.r_[q_d, np.ones(len(o) - k_in)]))
        np.minimum.at(oq, n_, np.minimum(np.nan_to_num(q_nei, nan=1.0), q_d))
    non_ortho[~np.isfinite(non_ortho)] = 0.0
    oq[~np.isfinite(oq)] = 1.0
    with np.errstate(divide="ignore", invalid="ignore"):
        ar = np.maximum(smc.max(1) / np.maximum(smc.min(1), 1e-300),
                        (smc.sum(1) / 6.0) / np.power(np.maximum(np.abs(vol), 1e-300), 2.0 / 3.0))
    del smc
    T = np.empty((nc, 3, 3))
    for j, (a, b) in enumerate(pairs):
        T[:, a, b] = T[:, b, a] = T6[:, j]
    del T6
    with np.errstate(divide="ignore", invalid="ignore"):
        det = np.abs(np.linalg.det(T)) / (8.0 * np.power(np.maximum(sumA / 6.0, 1e-300), 3))
    del T
    return {"n_cells": nc, "non_orthogonality": non_ortho, "skewness": skew, "aspect_ratio": ar,
            "determinant": np.nan_to_num(det, nan=0.0), "min_volume": vol, "orthogonal_quality": oq,
            "cell_size_m": np.cbrt(np.abs(vol))}


def measure_read(m: dict) -> dict | None:
    """measure() on a mesh already read (read()'s dict), for a caller that also needs the mesh itself; None past
    MAX_CELLS or when it cannot be measured."""
    if m is None or m["n_cells"] > MAX_CELLS:
        return None
    try:
        return _measure(m)
    except (MemoryError, ValueError, IndexError):
        logger.warning("cell measures: not measured", exc_info=True)
        return None


def worst_of(fig: dict | None) -> dict:
    """The worst of each figure (the checkMesh line it matches): max non-orthogonality, max skewness, max aspect
    ratio, min determinant, min volume, min orthogonal quality."""
    if not fig:
        return {}
    out = {}
    for k, low in (("non_orthogonality", False), ("skewness", False), ("aspect_ratio", False),
                   ("determinant", True), ("min_volume", True), ("orthogonal_quality", True)):
        v = fig.get(k)
        if v is not None and len(v):
            x = float(v.min() if low else v.max())
            out[k] = float(f"{x:.6g}") if math.isfinite(x) else None
    return out


__all__ = ["FACE_BLOCK", "MAX_CELLS", "MEMORY_SHARE", "RULE_MEMORY", "counts", "fits", "measure", "measure_read", "read",
           "volumes_and_centres", "worst_of", "working_set"]
