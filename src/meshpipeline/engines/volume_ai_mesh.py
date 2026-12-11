# Responsibility: AIVOL-1 - a finished volume mesh (a solid FEA tetrahedral mesh from gmsh .msh, or an OpenFOAM polyMesh) in ONE face-based form, in millimetres, so the AI fix loop's finder and pictures read solids and flow meshes alike.
# Owns: reading the two formats into VolumeMesh, the derived figures every finder needs (face centres and area vectors, cell centres and volumes, each face's and cell's edge size, the wall faces).
# Boundaries: reads files, never writes; no meshing. The face layout is engines/cfd_cell_measures.read's ({points, verts, start, size, owner, neighbour, n_cells}), so its per-cell measures run on either kind.
# Collaborates with: engines/volume_ai_find (the finder), engines/volume_ai_pictures (the pictures), engines/cfd_cell_measures (reading + per-cell figures), engines/cfd_picked._boundary (the patches).
"""AIVOL-1: ONE FORM FOR A FINISHED VOLUME MESH.

A solid's tetrahedra become faces the way OpenFOAM keeps cells: every face once, owned by one cell (its area vector
pointing out of the owner), internal faces carrying a neighbour, boundary faces after them, grouped by the CAD face
they lie on. A flow mesh is read as it is. Everything is in millimetres (OpenFOAM and the FEA route both keep
metres; `unit_mm` says otherwise).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "AIVOL-1"
#: a tetrahedron's four faces, each ordered so its area vector points out of a positively oriented element
_TET_FACES = np.array([[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]])


@dataclass
class VolumeMesh:
    kind: str                                  # "fea" | "cfd"
    m: dict                                    # cfd_cell_measures.read's layout, points in mm
    patches: list[dict]                        # {"name", "start", "n", "type"} over the boundary faces
    tets: np.ndarray | None = None             # FEA: (E, 4) corner nodes
    tets_full: np.ndarray | None = None        # FEA: (E, 10) for quadratic elements
    order: int = 1
    cell_part: np.ndarray | None = None        # FEA: each element's volume (body) tag
    face_cad: np.ndarray | None = None         # per face: the CAD face tag of a boundary face (-1 inside / unknown)
    source: str = ""
    flow: str = ""                             # CFD: "internal" | "external" (the run's flow_topology), "" unknown
    notes: list[str] = field(default_factory=list)

    @property
    def view_sign(self) -> float:
        """+1 when a wall is looked at from the side its face area vectors point to (a solid's outside, an internal
        flow's walls from outside the fluid); -1 for an external flow (the body's walls seen from the air)."""
        return -1.0 if self.kind == "cfd" and self.flow == "external" else 1.0

    # ------------------------------------------------------------------ sizes and counts
    @property
    def n_cells(self) -> int:
        return int(self.m["n_cells"])

    @property
    def n_faces(self) -> int:
        return len(self.m["owner"])

    @property
    def n_internal(self) -> int:
        return len(self.m["neighbour"])

    @property
    def points(self) -> np.ndarray:
        return self.m["points"]

    # ------------------------------------------------------------------ derived geometry
    @cached_property
    def face_geometry(self) -> tuple[np.ndarray, np.ndarray]:
        """(face centres (F, 3), face area vectors (F, 3), out of the owner)."""
        from meshpipeline.engines.cfd_cell_measures import _faces
        return _faces(self.m)

    @cached_property
    def cell_geometry(self) -> tuple[np.ndarray, np.ndarray]:
        """(cell volumes (mm^3), cell centres (C, 3))."""
        from meshpipeline.engines.cfd_cell_measures import volumes_and_centres
        vol, cc = volumes_and_centres(self.m)
        return np.abs(vol), cc

    @cached_property
    def face_edge(self) -> np.ndarray:
        """Each face's mean edge length (mm)."""
        P, V, first, size = self.m["points"], self.m["verts"], self.m["start"], self.m["size"]
        s = size.astype(np.int64)
        idx = np.arange(len(V))
        fid = np.repeat(np.arange(len(s)), s)
        nxt = idx + 1
        last = first.astype(np.int64) + s - 1
        nxt[last] = first
        L = np.linalg.norm(P[V[nxt]] - P[V], axis=1)
        return np.bincount(fid, L, minlength=len(s)) / np.maximum(s, 1)

    @cached_property
    def cell_edge(self) -> np.ndarray:
        """Each cell's size (mm): the mean edge of its faces."""
        own, nei, nc = self.m["owner"], self.m["neighbour"], self.n_cells
        e = self.face_edge
        tot = np.bincount(own, e, minlength=nc) + np.bincount(nei, e[: len(nei)], minlength=nc)
        cnt = np.bincount(own, minlength=nc) + np.bincount(nei, minlength=nc)
        return tot / np.maximum(cnt, 1)

    @cached_property
    def wall_faces(self) -> np.ndarray:
        """The boundary faces that are walls: every boundary face of a solid; a flow mesh's wall-type patches."""
        out = []
        for p in self.patches:
            if self.kind == "fea" or str(p.get("type", "")).lower() == "wall":
                out.append(np.arange(p["start"], p["start"] + p["n"]))
        return np.concatenate(out) if out else np.zeros(0, dtype=np.int64)

    def face_points(self, f: int) -> np.ndarray:
        s0, k = int(self.m["start"][f]), int(self.m["size"][f])
        return self.m["points"][self.m["verts"][s0:s0 + k]]

    def patch_of(self, faces: np.ndarray) -> list[str]:
        names = []
        for f in np.asarray(faces).tolist():
            for p in self.patches:
                if p["start"] <= f < p["start"] + p["n"]:
                    names.append(p["name"])
                    break
            else:
                names.append("")
        return names

    @cached_property
    def bbox(self) -> tuple[np.ndarray, np.ndarray]:
        P = self.points
        return P.min(axis=0), P.max(axis=0)

    def wall_bbox(self) -> tuple[np.ndarray, np.ndarray]:
        """The walls' box (a flow mesh's body, not its far field)."""
        w = self.wall_faces
        if not len(w):
            return self.bbox
        C = self.face_geometry[0][w]
        return C.min(axis=0), C.max(axis=0)


# ---------------------------------------------------------------------------------------------- the two readers
def from_polymesh(case, *, unit_mm: float = 1000.0) -> VolumeMesh | None:
    """An OpenFOAM case's constant/polyMesh (ascii or binary), points scaled to mm."""
    from meshpipeline.engines.cfd_cell_measures import read
    from meshpipeline.engines.cfd_picked import _boundary
    case = Path(case)
    m = read(case)
    if m is None:
        return None
    m["points"] = np.asarray(m["points"], dtype=float) * float(unit_mm)
    patches = [{"name": n, "start": int(v[0]), "n": int(v[1]), "type": str(v[2])} for n, v in _boundary(case).items()]
    patches.sort(key=lambda p: p["start"])
    face_cad = np.full(len(m["owner"]), -1, dtype=np.int64)
    for k, p in enumerate(patches):
        face_cad[p["start"]:p["start"] + p["n"]] = k
    flow = ""
    for d in (case, case.parent):
        try:
            flow = "external" if "external" in (d / "flow_topology").read_text() else "internal"
            break
        except OSError:
            continue
    return VolumeMesh(kind="cfd", m=m, patches=patches, face_cad=face_cad, source=str(case), flow=flow)


def tets_to_faces(X: np.ndarray, tets: np.ndarray, tri_keys: dict[int, np.ndarray] | None = None
                  ) -> tuple[dict, list[dict], np.ndarray]:
    """(cfd_cell_measures.read-style dict, patches, face_cad) for corner tetrahedra `tets` over points X. Negative
    elements are turned over first. `tri_keys`: {CAD face tag: (k, 3) boundary triangles} names the boundary faces;
    unnamed boundary faces get tag -1."""
    T = np.asarray(tets, dtype=np.int64).copy()
    a, b, c, d = (X[T[:, i]] for i in range(4))
    neg = np.einsum("ij,ij->i", b - a, np.cross(c - a, d - a)) < 0
    T[neg, 1], T[neg, 2] = T[neg, 2], T[neg, 1].copy()
    F = T[:, _TET_FACES].reshape(-1, 3)
    cell = np.repeat(np.arange(len(T)), 4)
    n = int(X.shape[0]) + 1
    key = _key(np.sort(F, axis=1), n)
    order = np.argsort(key, kind="stable")
    ks = key[order]
    starts = np.flatnonzero(np.r_[True, ks[1:] != ks[:-1]])
    counts = np.diff(np.r_[starts, len(ks)])
    first = order[starts]
    internal = counts == 2
    second = np.where(internal, order[np.minimum(starts + 1, len(order) - 1)], -1)
    fi, si = first[internal], second[internal]
    fb = first[~internal]
    tags = np.full(len(fb), -1, dtype=np.int64)
    if tri_keys:
        bkey = key[fb]
        for tag, tri in tri_keys.items():
            if not len(tri):
                continue
            tk = _key(np.sort(np.asarray(tri, dtype=np.int64), axis=1), n)
            hit = np.isin(bkey, tk)
            tags[hit] = int(tag)
    bo = np.argsort(tags, kind="stable")
    fb, tags = fb[bo], tags[bo]
    faces = np.vstack([F[fi], F[fb]])
    owner = np.r_[cell[fi], cell[fb]].astype(np.int64)
    neighbour = cell[si].astype(np.int64)
    nf = len(faces)
    m = {"points": X, "verts": faces.reshape(-1), "start": np.arange(nf, dtype=np.int64) * 3,
         "size": np.full(nf, 3, dtype=np.int64), "owner": owner, "neighbour": neighbour, "n_cells": int(len(T))}
    patches, face_cad = [], np.full(nf, -1, dtype=np.int64)
    nb0 = len(fi)
    for tag in np.unique(tags).tolist():
        idx = np.flatnonzero(tags == tag)
        patches.append({"name": f"Face_{tag}" if tag >= 0 else "unnamed", "start": nb0 + int(idx[0]),
                        "n": int(len(idx)), "type": "wall", "tag": int(tag)})
        face_cad[nb0 + idx] = tag
    return m, patches, face_cad


def _key(S: np.ndarray, n: int) -> np.ndarray:
    S = S.astype(np.int64)
    return (S[:, 0] * n + S[:, 1]) * n + S[:, 2]


def from_gmsh(path, *, unit_mm: float = 1000.0) -> VolumeMesh | None:
    """A gmsh .msh volume mesh (linear or quadratic tetrahedra), each boundary triangle named by its CAD face."""
    import gmsh
    own = not gmsh.isInitialized()
    if own:
        gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    prev = gmsh.model.getCurrent() if gmsh.model.list() else None
    name = f"aivol_{abs(hash(str(path))) % 10 ** 8}"
    try:
        gmsh.model.add(name)
        gmsh.merge(str(path))
        tags, coords, _ = gmsh.model.mesh.getNodes()
        tags = np.asarray(tags, dtype=np.int64)
        X = np.asarray(coords, dtype=float).reshape(-1, 3) * float(unit_mm)
        loc = np.zeros(int(tags.max()) + 1, dtype=np.int64)
        loc[tags] = np.arange(len(tags))
        full, part, order = [], [], 1
        for dim, vt in gmsh.model.getEntities(3):
            types, _et, nodes = gmsh.model.mesh.getElements(dim, vt)
            for t, nn in zip(types, nodes, strict=True):
                if int(t) in (4, 11):
                    k = 4 if int(t) == 4 else 10
                    order = max(order, 1 if k == 4 else 2)
                    E = loc[np.asarray(nn, dtype=np.int64).reshape(-1, k)]
                    full.append(E)
                    part.append(np.full(len(E), vt, dtype=np.int64))
        if not full:
            return None
        k = max(e.shape[1] for e in full)
        full = [e if e.shape[1] == k else np.pad(e, ((0, 0), (0, k - e.shape[1])), mode="edge") for e in full]
        TF = np.vstack(full)
        cell_part = np.concatenate(part)
        tri: dict[int, list[np.ndarray]] = {}
        for dim, st in gmsh.model.getEntities(2):
            types, _et, nodes = gmsh.model.mesh.getElements(dim, st)
            for t, nn in zip(types, nodes, strict=True):
                if int(t) in (2, 9):
                    kk = 3 if int(t) == 2 else 6
                    tri.setdefault(int(st), []).append(loc[np.asarray(nn, dtype=np.int64).reshape(-1, kk)[:, :3]])
    finally:
        try:
            gmsh.model.remove()
        except Exception:  # noqa: BLE001
            pass
        if prev:
            try:
                gmsh.model.setCurrent(prev)
            except Exception:  # noqa: BLE001
                pass
        if own:
            gmsh.finalize()
    T = TF[:, :4]
    used = np.unique(TF)
    keep = np.zeros(len(X), dtype=np.int64)
    keep[used] = np.arange(len(used))
    X = X[used]
    T, TF = keep[T], keep[TF]
    tri_keys = {t: keep[np.vstack(v)] for t, v in tri.items()}
    m, patches, face_cad = tets_to_faces(X, T, tri_keys)
    return VolumeMesh(kind="fea", m=m, patches=patches, tets=T, tets_full=TF if order == 2 else None, order=order,
                      cell_part=cell_part, face_cad=face_cad, source=str(path))


def from_tets(X: np.ndarray, tets: np.ndarray, *, tri_keys=None, cell_part=None, source: str = "") -> VolumeMesh:
    """A linear tetrahedral mesh already in memory (mm) - the reference set's synthetic shapes."""
    m, patches, face_cad = tets_to_faces(np.asarray(X, float), tets, tri_keys)
    T = np.asarray(tets, dtype=np.int64)
    return VolumeMesh(kind="fea", m=m, patches=patches, tets=T, order=1,
                      cell_part=np.zeros(len(T), dtype=np.int64) if cell_part is None else cell_part,
                      face_cad=face_cad, source=source)


__all__ = ["RULE", "VolumeMesh", "from_gmsh", "from_polymesh", "from_tets", "tets_to_faces"]
