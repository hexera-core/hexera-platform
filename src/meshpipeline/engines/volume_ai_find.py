# Responsibility: AIVOL-2 - THE FINDER for finished solid FEA meshes and CFD meshes: measure where the mesh is wrong, and gather the measured spots into SECTIONS a person would box (one place, every finding there, plain facts with numbers).
# Owns: the per-kind measures (FEA: elements through a wall, turn per element on curved faces, stress raisers no finer than round them, size jumps, poor elements, joint edges; CFD: poor cells, walls with no layer, size jumps, wall off the CAD, sharp CAD edges rounded off, narrow gaps with few cells across), their thresholds and where each comes from, the clustering, the facts' words.
# Boundaries: reads a VolumeMesh (engines/volume_ai_mesh) and, for CFD, the CAD surface (STL triangles in mm); changes nothing; decides nothing (the model does, engines/volume_ai_decide). Reuses the product's own measures: fea_quality.element_measures and limits_for, fea_grading.node_sizes and NOTE_AT, cfd_cell_measures.measure_read.
# Collaborates with: engines/volume_ai_pictures (draws each section), engines/volume_ai_decide (the facts go to the model), the lab sheets.
"""AIVOL-2: WHERE A FINISHED VOLUME MESH IS WRONG, AS SECTIONS.

Each measure flags spots (a point, a local size, a severity, the cells and faces there). Spots of one kind that lie
within a few local sizes of each other are one cluster; clusters of different kinds whose boxes overlap are one
SECTION. Sections are ranked by how bad and how big, and only the worst few go to the model (cost).

THRESHOLDS (the aims; the model judges, the finder only points):
FEA
  through-wall    at least 2 quadratic or 3 linear elements through a wall carrying bending (the product's fea_plan
                  rule is 2; NAFEMS "How to" guidance and common practice: 2 quadratic / 3-4 linear)
  curved faces    at most 15 degrees of turn per element on holes, fillets and notches (6 per quarter-turn: the
                  product's fea_plan hot-spot rule; the usual 10-15 degree guide for stress at holes)
  stress raisers  a concave fillet, notch, hole or inside corner meshed finer than the faces round it (ratio < 0.8)
  size jumps      neighbouring sizes within the plan's growth (fea_grading.NOTE_AT = 1.3 x the measure's noise)
  poor elements   past the delivered limits (fea_quality.limits_for), or poor: aspect > 10, a face angle < 10 or
                  > 165 degrees (common FEA pre-processor checks: Ansys, HyperMesh tet collapse / dihedral)
CFD
  poor cells      non-orthogonality > 65, skewness > 4, determinant < 0.001 (snappyHexMesh meshQualityControls
                  defaults), orthogonal quality < 0.05 (Ansys Fluent: under 0.1 is poor, under 0.01 fails)
  layers          a wall face whose first cell is not flat (height > 0.5 x its width) where most walls have layers
  size jumps      neighbouring cells more than 2.6x apart in size (octree meshers step 2x per level)
  wall off CAD    a wall face further from the CAD than 0.3 x its own width
  edge rounded    a sharp CAD edge (> 40 degrees) further from the mesh wall than 0.25 x the wall cells there
  narrow gaps     fewer than 5 cells across a gap between two walls (3 is the floor a gap stays open; 5-10 to carry
                  a flow profile)
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field

import numpy as np

from meshpipeline.engines.volume_ai_mesh import VolumeMesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-2"

# ---------------------------------------------------------------------------------------------- thresholds
FEA_THROUGH_QUAD = 2.0
FEA_THROUGH_LIN = 3.0
FEA_TURN_DEG = 15.0
FEA_RAISER_RATIO = 0.8
FEA_POOR_ASPECT = 10.0
FEA_POOR_MIN_DIHEDRAL = 10.0
FEA_POOR_MAX_DIHEDRAL = 165.0
CFD_NON_ORTHO = 65.0
CFD_SKEW = 4.0
CFD_DET = 1e-3
CFD_OQ = 0.05
CFD_LAYER_FLAT = 0.5
CFD_LAYER_COVER_MIN = 0.15
CFD_JUMP = 2.6
CFD_OFF_CAD = 0.3
CFD_EDGE_ROUND = 0.25
CFD_EDGE_ANGLE = 40.0
CFD_GAP_CELLS = 5.0
#: rays cast per mesh at most (through-wall / gap); every k-th wall face
MAX_RAYS = 6000
#: spots of one kind within this many local sizes are one cluster
LINK = 2.5
#: sections sent on per mesh
MAX_SECTIONS = 6
#: findings of different kinds merge into one section only while their joint box is at most this share of the part
MERGE_SHARE = 0.25

#: kinds, their plain names and their weight in the ranking
KINDS = {
    "thin_wall": ("too few elements through a wall", 3.0),
    "curvature": ("a curved face with too few elements round it", 2.0),
    "raiser": ("a stress raiser meshed no finer than round it", 3.0),
    "size_jump": ("an abrupt size jump", 1.5),
    "quality": ("poor elements or cells", 2.0),
    "joint": ("a joint edge between bodies", 1.0),
    "no_layers": ("walls with no boundary layer", 3.0),
    "off_cad": ("the wall off the CAD", 2.5),
    "edge_rounded": ("a sharp edge rounded off", 2.5),
    "gap": ("a narrow gap with few cells across", 3.0),
    "wake": ("the wake coarser than the plan asked", 2.0),
    "changed_elsewhere": ("a rework changed the mesh outside the asked region", 4.0),
}


@dataclass
class Spots:
    """Flagged spots of one kind."""
    kind: str
    at: np.ndarray                 # (k, 3) mm
    h: np.ndarray                  # (k,) local size, mm
    sev: np.ndarray                # (k,) severity >= 0
    cells: list[np.ndarray]        # cells at each spot
    faces: list[np.ndarray]        # wall faces at each spot
    vals: dict[str, np.ndarray] = field(default_factory=dict)     # per-spot figures for the facts

    def take(self, idx: np.ndarray) -> Spots:
        return Spots(self.kind, self.at[idx], self.h[idx], self.sev[idx], [self.cells[i] for i in idx],
                     [self.faces[i] for i in idx], {k: v[idx] for k, v in self.vals.items()})


@dataclass
class Section:
    label: str
    kinds: list[str]
    centre: tuple[float, float, float]
    normal: tuple[float, float, float]
    u_dir: tuple[float, float, float]
    half_u_mm: float
    half_v_mm: float
    half_w_mm: float
    facts: list[str]
    cells: np.ndarray
    faces: np.ndarray
    score: float
    h_mm: float
    where: str = ""
    signature: str = ""
    kind_cells: dict[str, np.ndarray] = field(default_factory=dict)
    kind_faces: dict[str, np.ndarray] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return self.kinds[0] if self.kinds else ""

    @property
    def v_dir(self) -> tuple[float, float, float]:
        return tuple(np.cross(np.asarray(self.normal), np.asarray(self.u_dir)).tolist())

    def as_dict(self) -> dict:
        return {"label": self.label, "kinds": self.kinds, "centre": [round(x, 2) for x in self.centre],
                "normal": [round(x, 4) for x in self.normal], "u_dir": [round(x, 4) for x in self.u_dir],
                "half_mm": [round(self.half_u_mm, 2), round(self.half_v_mm, 2), round(self.half_w_mm, 2)],
                "facts": self.facts, "cells": int(len(self.cells)), "faces": int(len(self.faces)),
                "score": round(self.score, 2), "h_mm": round(self.h_mm, 3), "where": self.where,
                "signature": self.signature}


@dataclass
class Findings:
    kind: str
    sections: list[Section]
    summary: list[str]
    spots: dict[str, int]
    #: every spot found, with its per-kind figures (Spots.vals), so a change can be judged on the measure flagged
    found: list[Spots] = field(default_factory=list, repr=False)


def _g(x: float) -> str:
    return f"{x:.3g}"


# ---------------------------------------------------------------------------------------------- shared geometry
def wall_surface(v: VolumeMesh, faces: np.ndarray | None = None):
    """The wall faces as a pyvista PolyData (cell k = faces[k])."""
    import pyvista as pv
    faces = v.wall_faces if faces is None else faces
    st, sz, V = v.m["start"], v.m["size"], v.m["verts"]
    s = sz[faces].astype(np.int64)
    idx = np.concatenate([np.arange(st[f], st[f] + k) for f, k in zip(faces.tolist(), s.tolist(), strict=True)]) \
        if len(faces) else np.zeros(0, dtype=np.int64)
    used, inv = np.unique(V[idx], return_inverse=True)
    cells = np.empty(len(s) + len(idx), dtype=np.int64)
    pos = np.r_[0, np.cumsum(s + 1)[:-1]]
    cells[pos] = s
    mask = np.ones(len(cells), bool)
    mask[pos] = False
    cells[mask] = inv
    return pv.PolyData(v.points[used], cells)


def _rays(surf, origins: np.ndarray, dirs: np.ndarray, reach: float) -> tuple[np.ndarray, np.ndarray]:
    """(distance to the first wall hit along each ray beyond a small offset, the hit's cell in `surf`; inf / -1 for
    no hit)."""
    import vtk
    obb = vtk.vtkOBBTree()
    obb.SetDataSet(surf)
    obb.BuildLocator()
    pts, ids = vtk.vtkPoints(), vtk.vtkIdList()
    dist = np.full(len(origins), np.inf)
    hit = np.full(len(origins), -1, dtype=np.int64)
    for i, (o, d) in enumerate(zip(origins, dirs, strict=True)):
        p1 = o + d * reach
        if obb.IntersectWithLine(o.tolist(), p1.tolist(), pts, ids) == 0:
            continue
        best, bid = np.inf, -1
        for j in range(pts.GetNumberOfPoints()):
            q = np.asarray(pts.GetPoint(j))
            t = float(np.dot(q - o, d))
            if 1e-9 < t < best:
                best, bid = t, ids.GetId(j)
        dist[i], hit[i] = best, bid
    return dist, hit


def _sample(n: int, k: int) -> np.ndarray:
    return np.arange(n) if n <= k else np.unique(np.linspace(0, n - 1, k).astype(np.int64))


def _unit(a: np.ndarray) -> np.ndarray:
    return a / np.maximum(np.linalg.norm(a, axis=-1, keepdims=True), 1e-300)


def _cell_extents(v: VolumeMesh) -> np.ndarray:
    """Each cell's box size along x, y, z (mm), from the points of its faces."""
    P, V, st, sz = v.points, v.m["verts"], v.m["start"], v.m["size"].astype(np.int64)
    fid = np.repeat(np.arange(len(sz)), sz)
    lo = np.full((v.n_cells, 3), np.inf)
    hi = np.full((v.n_cells, 3), -np.inf)
    for cells in (v.m["owner"][fid], None):
        if cells is None:
            m = fid < v.n_internal
            cells, pts = v.m["neighbour"][fid[m]], P[V[m]]
        else:
            pts = P[V]
        for k in range(3):
            np.minimum.at(lo[:, k], cells, pts[:, k])
            np.maximum.at(hi[:, k], cells, pts[:, k])
    del st
    return np.maximum(hi - lo, 0.0)




def _wall_pct() -> float:
    """VER-mark29: the percentile a wall's thin end is read at - the region tool's, so both say the same figure."""
    from meshpipeline.engines.gmsh.fea_region_tools import WALL_PCT
    return float(WALL_PCT)


def _through_count(v: VolumeMesh, starts: np.ndarray, o: np.ndarray, d: np.ndarray,
                   t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The elements a ray really crosses through a wall: from each origin `o` (on a wall face of element starts[i])
    along unit `d` for length `t`, every element met is counted by the share of its own depth along the ray that the
    ray passes through it (an element crossed from face to face counts 1, one clipped at a corner a fraction), so a
    wall one element layer thick reads 1 however many tetrahedra that layer is cut into. VER-mark29: one measure with
    the region tool's n_through_wall and the AI loop's verdict (fea_region_tools.through_layers, walked element to
    element exactly; it agreed with clipping the line by hand to 0.01 on the blade's flagged spots). Returns (layers,
    elements met) per ray."""
    from meshpipeline.engines.gmsh.fea_region_tools import through_layers
    met: list[int] = []
    _th, layers, _across = through_layers(v.points, v.tets, starts, o, d, length=t, met=met)
    return np.where(np.isfinite(layers), layers, 0.0), np.asarray(met, int)


def _boundary_edges(v: VolumeMesh, faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For triangle faces: the edges shared by exactly two of `faces`: (edge node pairs (e, 2), the two faces (e, 2))."""
    T = v.m["verts"].reshape(-1, 3)[faces] if np.all(v.m["size"][faces] == 3) else None
    if T is None:
        return np.zeros((0, 2), dtype=np.int64), np.zeros((0, 2), dtype=np.int64)
    E = np.sort(T[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
    owner = np.repeat(faces, 3)
    n = int(v.points.shape[0]) + 1
    key = E[:, 0] * n + E[:, 1]
    o = np.argsort(key, kind="stable")
    ks = key[o]
    same = np.flatnonzero(ks[1:] == ks[:-1])
    return E[o[same]], np.stack([owner[o[same]], owner[o[same + 1]]], axis=1)


# ---------------------------------------------------------------------------------------------- FEA measures
def fea_spots(v: VolumeMesh) -> tuple[list[Spots], list[str]]:
    from meshpipeline.engines.fea_grading import NOTE_AT, node_sizes
    from meshpipeline.engines.fea_quality import element_measures, limits_for
    out: list[Spots] = []
    summary: list[str] = []
    X = v.points
    T = v.tets
    hn, edges = node_sizes(X, T)
    corner = np.unique(T)
    vol, cc = v.cell_geometry
    C, S = v.face_geometry
    A = np.linalg.norm(S, axis=1)
    N = S / np.maximum(A, 1e-300)[:, None]
    walls = v.wall_faces
    FT = v.m["verts"].reshape(-1, 3)
    hf = hn[FT].mean(axis=1)                           # each face's size: its nodes' sizes
    need = FEA_THROUGH_QUAD if v.order >= 2 else FEA_THROUGH_LIN
    lo, hi = v.bbox
    diag = float(np.linalg.norm(hi - lo))
    summary.append(f"A solid mesh of {v.n_cells} {'quadratic (10-node)' if v.order >= 2 else 'linear'} tetrahedra, "
                   f"{int(len(np.unique(v.cell_part))) if v.cell_part is not None else 1} bodies, part "
                   + " x ".join(_g(x) for x in (hi - lo)) + f" mm; element size {_g(float(np.min(hn[corner])))}-"
                   f"{_g(float(np.max(hn[corner])))} mm (median {_g(float(np.median(hn[corner])))} mm).")

    # --- poor elements (fea_quality.element_measures, the delivered limits and the poor marks); gmsh keeps the
    # 10-node element's last two midside nodes in the other order from the deck's (edges 2-3 and 1-3)
    Xe = X[v.tets_full[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]]] if v.tets_full is not None else X[T]
    em = element_measures(Xe / 1000.0)
    past = np.zeros(len(T), bool)
    for key, _lab, op, lim, _src in limits_for(v.order):
        name = {"fea_min_scaled_jacobian": "scaled_jacobian", "fea_max_jacobian_ratio": "jac_ratio",
                "fea_max_aspect_ratio": "aspect", "fea_min_dihedral_deg": "min_dihedral",
                "fea_max_dihedral_deg": "max_dihedral"}[key]
        a = em[name]
        past |= (a < lim) if op == ">=" else (a > lim)
    poor = (em["aspect"] > FEA_POOR_ASPECT) | (em["min_dihedral"] < FEA_POOR_MIN_DIHEDRAL) | (
        em["max_dihedral"] > FEA_POOR_MAX_DIHEDRAL) | past
    idx = np.flatnonzero(poor)
    if len(idx):
        sev = 1.0 + 2.0 * past[idx] + np.clip(em["aspect"][idx] / FEA_POOR_ASPECT - 1, 0, 3)
        out.append(Spots("quality", cc[idx], v.cell_edge[idx], sev, [np.array([i]) for i in idx],
                         [np.zeros(0, np.int64)] * len(idx),
                         {"aspect": em["aspect"][idx], "min_dihedral": em["min_dihedral"][idx],
                          "max_dihedral": em["max_dihedral"][idx], "past": past[idx].astype(float)}))
    summary.append(f"Elements past the delivered limits: {int(past.sum())}; poor (aspect > {FEA_POOR_ASPECT:g} or a "
                   f"face angle under {FEA_POOR_MIN_DIHEDRAL:g} / over {FEA_POOR_MAX_DIHEDRAL:g} degrees): "
                   f"{int(poor.sum())}; worst aspect {_g(float(em['aspect'].max()))}, smallest face angle "
                   f"{_g(float(em['min_dihedral'].min()))} degrees.")

    # --- elements through a wall: a ray from each sampled wall face inward to the wall opposite
    surf = wall_surface(v, walls)
    smp = _sample(len(walls), MAX_RAYS)
    f0 = walls[smp]
    o = C[f0] - N[f0] * 1e-6 * diag
    t, hit = _rays(surf, o, -N[f0], diag)
    ok = np.isfinite(t) & (hit >= 0)
    if ok.any():
        hf_hit = np.where(hit >= 0, walls[np.maximum(hit, 0)], 0)
        opposed = np.einsum("ij,ij->i", N[f0], N[hf_hit]) < -0.5        # a wall, not a corner
        ok &= opposed
        # elements counted on the ray itself (_through_count), only where the wall is thin enough to matter
        count = np.full(len(f0), np.inf)
        met = np.zeros(len(f0), int)
        thin = np.flatnonzero(ok & (t < 4.0 * need * np.maximum(hf[f0], hf[hf_hit])))
        if len(thin):
            count[thin], met[thin] = _through_count(v, v.m["owner"][f0[thin]], o[thin], -N[f0[thin]], t[thin])
        bad = np.flatnonzero(ok & (count < 0.95 * need))
        if len(bad):
            fb = f0[bad]
            out.append(Spots("thin_wall", C[fb] - N[fb] * t[bad, None] / 2, hf[fb], (need - count[bad]) / need * 3,
                             [np.array([v.m["owner"][f]]) for f in fb], [np.array([f]) for f in fb],
                             {"thick": t[bad], "count": count[bad], "met": met[bad].astype(float), "h": hf[fb]}))
        fin = ok & np.isfinite(count)
        if fin.any():
            summary.append(f"Elements through the thinner walls (counted on {int(fin.sum())} rays through the wall, "
                           f"each element by the share of its depth the ray crosses): median "
                           f"{_g(float(np.median(count[fin])))}, at the thin end (the lowest {_g(_wall_pct())}%) "
                           f"{_g(float(np.percentile(count[fin], _wall_pct())))}, lowest {_g(float(count[fin].min()))} (aim at least "
                           f"{need:g} for {'quadratic' if v.order >= 2 else 'linear'} elements).")
        elif ok.any():
            summary.append(f"Elements through the walls: every wall measured ({int(ok.sum())} rays) is more than "
                           f"{4 * need:g} elements thick.")

    # --- turn per element on curved faces, and the stress raisers
    E2, F2 = _boundary_edges(v, walls)
    cad = v.face_cad
    if len(E2):
        n1, n2 = N[F2[:, 0]], N[F2[:, 1]]
        turn = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", n1, n2), -1, 1)))
        same = cad[F2[:, 0]] == cad[F2[:, 1]]
        L = np.linalg.norm(X[E2[:, 0]] - X[E2[:, 1]], axis=1)
        concave = np.einsum("ij,ij->i", C[F2[:, 1]] - C[F2[:, 0]], n1) > 0
        # curved faces: the largest turn at each face, within one CAD face. The aim is the plan's own
        # (engines/fea_plan): a concave round (hole, fillet, notch: a hot spot) HOT_SPOT_PER_QUARTER elements per
        # quarter-turn; a plain convex round on quadratic elements, whose midside nodes sit on the arc,
        # ROUND_PER_QUARTER (its shape only); linear elements FEA_TURN_DEG everywhere
        from meshpipeline.engines.fea_plan import HOT_SPOT_PER_QUARTER, ROUND_PER_QUARTER
        ft = np.zeros(len(C))
        np.maximum.at(ft, F2[same, 0], turn[same])
        np.maximum.at(ft, F2[same, 1], turn[same])
        concave_tag: dict[int, float] = {}
        for tag in np.unique(cad[walls]).tolist():
            sel = same & (cad[F2[:, 0]] == tag) & (turn > 2.0)
            concave_tag[int(tag)] = float(np.mean(concave[sel])) if sel.any() else 0.0
        convex_f = np.array([concave_tag.get(int(c), 0.0) < 0.5 for c in cad[walls]])
        aim_q = np.where(convex_f & (v.order >= 2), ROUND_PER_QUARTER, HOT_SPOT_PER_QUARTER if v.order >= 2 else
                         90.0 / FEA_TURN_DEG)
        limit = 90.0 / (0.95 * aim_q)
        sel_b = ft[walls] > limit
        bad = walls[sel_b]
        if len(bad):
            th = np.radians(ft[bad])
            r = hf[bad] / np.maximum(2 * np.sin(th / 2), 1e-9)
            chord = r * (1 - np.cos(th / 2))
            out.append(Spots("curvature", C[bad], hf[bad], ft[bad] / limit[sel_b],
                             [np.array([v.m["owner"][f]]) for f in bad], [np.array([f]) for f in bad],
                             {"turn": ft[bad], "per_quarter": 90.0 / ft[bad], "radius": r, "chord": chord,
                              "aim": aim_q[sel_b].astype(float), "convex": convex_f[sel_b].astype(float)}))
        # stress raisers: concave curved CAD faces (holes, fillets, notches) and concave sharp lines (inside
        # corners), each compared with the faces round it
        rs_at, rs_h, rs_sev, rs_f, rs_vals = [], [], [], [], {"ratio": [], "h_here": [], "h_round": [], "radius": [],
                                                              "sharp": []}
        face_nodes = {}
        for p in v.patches:
            fs = np.arange(p["start"], p["start"] + p["n"])
            face_nodes[p.get("tag", -1)] = (fs, np.unique(FT[fs]))
        cand = []
        for tag, (fs, nodes) in face_nodes.items():
            sel = same & (cad[F2[:, 0]] == tag) & (turn > 2.0)
            if sel.sum() >= 3 and np.mean(concave[sel]) > 0.6:
                rad = float(np.median(L[sel] / np.maximum(2 * np.sin(np.radians(turn[sel]) / 2), 1e-9)))
                if rad < 0.08 * diag:
                    cand.append((fs, nodes, rad, False))
        sharp = (~same) & concave & (turn > 30.0)
        if sharp.any():
            lines: dict[tuple[int, int], list[int]] = {}
            for k in np.flatnonzero(sharp).tolist():
                a, b = sorted((int(cad[F2[k, 0]]), int(cad[F2[k, 1]])))
                lines.setdefault((a, b), []).append(k)
            for ks in lines.values():
                if len(ks) >= 2:
                    nodes = np.unique(E2[ks])
                    cand.append((np.unique(F2[ks]), nodes, 0.0, True))
        for fs, nodes, rad, is_sharp in cand:
            h_here = float(np.median(hn[nodes]))
            P = X[nodes]
            ctr = P.mean(axis=0)
            reach = float(np.max(np.linalg.norm(P - ctr, axis=1))) + 4 * h_here
            wn = np.unique(FT[walls])
            near = wn[np.linalg.norm(X[wn] - ctr, axis=1) < reach]
            near = np.setdiff1d(near, nodes)
            if len(near) < 4:
                continue
            h_round = float(np.median(hn[near]))
            ratio = h_here / max(h_round, 1e-300)
            if ratio > FEA_RAISER_RATIO:
                for f in fs[: 200]:
                    rs_at.append(C[f])
                    rs_h.append(hf[f])
                    rs_sev.append(ratio / FEA_RAISER_RATIO)
                    rs_f.append(f)
                    for k2, val in (("ratio", ratio), ("h_here", h_here), ("h_round", h_round), ("radius", rad),
                                    ("sharp", float(is_sharp))):
                        rs_vals[k2].append(val)
        if rs_at:
            fb = np.asarray(rs_f)
            out.append(Spots("raiser", np.asarray(rs_at), np.asarray(rs_h), np.asarray(rs_sev),
                             [np.array([v.m["owner"][f]]) for f in fb], [np.array([f]) for f in fb],
                             {k: np.asarray(x) for k, x in rs_vals.items()}))
        summary.append(f"Curved faces: the largest turn per element is {_g(float(turn[same].max() if same.any() else 0))} "
                       f"degrees (aim at most {FEA_TURN_DEG:g}); {len(cand)} concave features (holes, fillets, "
                       "notches, inside corners) measured against the faces round them.")

    # --- size jumps (fea_grading's node sizes, one element layer apart)
    a, b = hn[edges[:, 0]], hn[edges[:, 1]]
    jump = np.maximum(a, b) / np.maximum(np.minimum(a, b), 1e-300)
    bad = np.flatnonzero(jump > NOTE_AT)
    if len(bad):
        mid = 0.5 * (X[edges[bad, 0]] + X[edges[bad, 1]])
        from scipy.spatial import cKDTree
        cell = cKDTree(cc).query(mid)[1]
        out.append(Spots("size_jump", mid, np.maximum(a[bad], b[bad]), (jump[bad] - NOTE_AT) / NOTE_AT * 4,
                         [np.array([c]) for c in cell], [np.zeros(0, np.int64)] * len(bad),
                         {"jump": jump[bad], "small": np.minimum(a[bad], b[bad]), "big": np.maximum(a[bad], b[bad])}))
    summary.append(f"Size change between neighbours: 99.9% within {_g(float(np.percentile(jump, 99.9)))}x, largest "
                   f"{_g(float(jump.max()))}x (the plan's limit {NOTE_AT:g}x with the measure's noise).")

    # --- joint edges between bodies (bonded assemblies): sizes where two bodies meet at the outside
    if v.cell_part is not None and len(np.unique(v.cell_part)) > 1:
        own, nei = v.m["owner"], v.m["neighbour"]
        jf = np.flatnonzero(v.cell_part[own[: len(nei)]] != v.cell_part[nei])
        free = walls
        if not len(jf):
            # bodies meshed apart that touch (contact pairs, tied faces): wall faces of one body lying on a wall face
            # of another, facing it
            import pyvista as pv
            part_w = v.cell_part[own[walls]]
            touch = np.zeros(len(walls), bool)
            parts = np.unique(part_w)
            if len(parts) <= 12:
                for p in parts.tolist():
                    mine = part_w == p
                    if mine.all():
                        continue
                    others = wall_surface(v, walls[~mine])
                    dd = np.abs(np.asarray(pv.PolyData(C[walls[mine]]).compute_implicit_distance(others)[
                        "implicit_distance"]))
                    touch[np.flatnonzero(mine)[dd < 0.05 * hf[walls[mine]]]] = True
            jf = walls[touch]
            free = walls[~touch]
        if len(jf):
            jn = np.unique(FT[jf])
            edge_nodes = np.intersect1d(jn, np.unique(FT[free]))
            if len(edge_nodes):
                h_j = float(np.median(hn[edge_nodes]))
                h_all = float(np.median(hn[corner]))
                summary.append(f"Bodies meet on {len(jf)} faces; at the joint's outside edge the elements are "
                               f"{_g(h_j)} mm (median over the part {_g(h_all)} mm).")
                if h_j >= FEA_RAISER_RATIO * h_all:
                    from scipy.spatial import cKDTree
                    cell = cKDTree(cc).query(X[edge_nodes])[1]
                    out.append(Spots("joint", X[edge_nodes], hn[edge_nodes], np.full(len(edge_nodes), 0.5),
                                     [np.array([c]) for c in cell], [np.zeros(0, np.int64)] * len(edge_nodes),
                                     {"h_joint": np.full(len(edge_nodes), h_j), "h_all": np.full(len(edge_nodes), h_all)}))
    return out, summary


# ---------------------------------------------------------------------------------------------- CFD measures
def cfd_spots(v: VolumeMesh, cad_tris: np.ndarray | None = None) -> tuple[list[Spots], list[str]]:
    """`cad_tris`: the CAD surface the walls were made on, (k, 3, 3) mm (None: no CAD comparison)."""
    from meshpipeline.engines.cfd_cell_measures import measure_read
    out: list[Spots] = []
    summary: list[str] = []
    vol, cc = v.cell_geometry
    C, S = v.face_geometry
    A = np.linalg.norm(S, axis=1)
    N = S / np.maximum(A, 1e-300)[:, None]
    walls = v.wall_faces
    own, nei = v.m["owner"], v.m["neighbour"]
    w = np.sqrt(A)                                   # a wall face's width
    hc = np.cbrt(vol)
    lo, hi = v.wall_bbox()
    diag = float(np.linalg.norm(hi - lo))
    fig = measure_read(v.m) or {}
    kinds = {}
    for p in v.patches:
        kinds[p["type"]] = kinds.get(p["type"], 0) + p["n"]
    summary.append(f"A {v.flow or 'flow'} CFD mesh of {v.n_cells} cells; walls {len(walls)} faces over a body "
                   + " x ".join(_g(x) for x in (hi - lo)) + f" mm; cell size {_g(float(np.percentile(hc, 1)))}-"
                   f"{_g(float(np.percentile(hc, 99)))} mm (1st-99th percentile).")

    # --- poor cells (cfd_cell_measures, the snappyHexMesh / Fluent marks)
    if fig:
        no, sk, dt, oq = fig["non_orthogonality"], fig["skewness"], fig["determinant"], fig["orthogonal_quality"]
        # a boundary-layer cell is flat on purpose: its determinant and orthogonal quality read low by shape alone,
        # so those two marks are read on core cells only (aspect under 5)
        core_c = fig["aspect_ratio"] < 5
        bad = (no > CFD_NON_ORTHO) | (sk > CFD_SKEW) | (core_c & ((dt < CFD_DET) | (oq < CFD_OQ)))
        idx = np.flatnonzero(bad)
        if len(idx):
            sev = np.clip(no[idx] / CFD_NON_ORTHO, 0, 2) + np.clip(sk[idx] / CFD_SKEW, 0, 2) + (oq[idx] < CFD_OQ)
            out.append(Spots("quality", cc[idx], v.cell_edge[idx], sev, [np.array([i]) for i in idx],
                             [np.zeros(0, np.int64)] * len(idx),
                             {"non_ortho": no[idx], "skew": sk[idx], "oq": oq[idx], "det": dt[idx]}))
        summary.append(f"Cells: worst non-orthogonality {_g(float(no.max()))} degrees, skewness {_g(float(sk.max()))},"
                       f" orthogonal quality {_g(float(oq.min()))}; {int(bad.sum())} cells past the marks.")

    # --- boundary layers: the first cell's height over its width, at every wall face
    if len(walls):
        hgt = vol[own[walls]] / np.maximum(A[walls], 1e-300)
        flat = hgt / np.maximum(w[walls], 1e-300)
        layered = flat < CFD_LAYER_FLAT
        cover = float(A[walls][layered].sum() / max(A[walls].sum(), 1e-300))
        first = float(np.median(hgt[layered])) if layered.any() else float("nan")
        summary.append(f"Boundary layers: {cover * 100:.0f}% of the wall area has a flat first cell (a layer); "
                       + (f"median first cell {_g(first)} mm." if layered.any() else "no layers anywhere."))
        idx = np.flatnonzero(~layered)
        if len(idx):
            # where most walls have layers, a wall without them is a hole in the stack; where none have, the whole
            # wall is one low-weight finding (the run may not have asked for layers: the model reads the request)
            low = 1.0 if cover >= CFD_LAYER_COVER_MIN else 0.3
            fb = walls[idx]
            out.append(Spots("no_layers", C[fb], w[fb],
                             low * A[fb] / np.median(A[walls]) * np.clip(flat[idx], 0.5, 2),
                             [np.array([own[f]]) for f in fb], [np.array([f]) for f in fb],
                             {"height": hgt[idx], "flat": flat[idx], "first_layered": np.full(len(idx), first),
                              "cover": np.full(len(idx), cover)}))

    # --- size jumps between neighbouring core cells (layer cells left out: they are flat on purpose), each cell's
    # size read ACROSS the face between them (its box's extent along the face normal), so a cell stretched 4x along
    # the flow beside a cube reads 4x, and an octree's 2:1 step reads 2
    ar = fig.get("aspect_ratio") if fig else None
    ext = _cell_extents(v)
    nrm_i = np.abs(N[: len(nei)])
    hN = np.einsum("ij,ij->i", ext[nei], nrm_i)
    hO = np.einsum("ij,ij->i", ext[own[: len(nei)]], nrm_i)
    r = np.maximum(hN, hO) / np.maximum(np.minimum(hN, hO), 1e-300)
    core = np.ones(len(nei), bool) if ar is None else (ar[nei] < 5) & (ar[own[: len(nei)]] < 5)
    bad = np.flatnonzero(core & (r > CFD_JUMP))
    # the near-wall zone handing over to the core all round the body (a layer stack or a fine near-body band meeting
    # the core cells) is one whole-mesh matter - the near-wall growth or the core size - not a spot to box: it goes
    # in the summary as one fact, and only jumps elsewhere, or near-wall ones confined to a part of the body, stay spots
    if len(bad) and len(walls):
        from scipy.spatial import cKDTree
        dw = cKDTree(C[walls]).query(C[bad])[0]
        big = np.maximum(hN, hO)[bad]
        nearw = dw < 3.0 * big
        if nearw.sum() >= 0.5 * len(bad):
            P = C[bad[nearw]]
            spread = float(np.linalg.norm(P.max(axis=0) - P.min(axis=0))) / max(diag, 1e-300)
            if spread >= 0.5:
                summary.append(
                    f"Where the near-wall cells hand over to the core: neighbouring sizes up to "
                    f"{_g(float(r[bad[nearw]].max()))}x apart (median {_g(float(np.median(np.minimum(hN, hO)[bad[nearw]])))}"
                    f" mm beside {_g(float(np.median(big[nearw])))} mm) at {int(nearw.sum())} faces all round the "
                    "body: one whole-mesh setting (the near-wall growth or the core size), not a local spot.")
                bad = bad[~nearw]
    if len(bad):
        out.append(Spots("size_jump", C[bad], np.maximum(hN, hO)[bad], (r[bad] - CFD_JUMP) / CFD_JUMP * 4 + 0.5,
                         [np.array([own[f], nei[f]]) for f in bad], [np.zeros(0, np.int64)] * len(bad),
                         {"jump": r[bad], "small": np.minimum(hN, hO)[bad], "big": np.maximum(hN, hO)[bad]}))
    summary.append(f"Size change across faces (core cells): 99.9% within {_g(float(np.percentile(r[core], 99.9)) if core.any() else 0)}x,"
                   f" {len(bad)} faces past {CFD_JUMP:g}x.")

    # --- the wall against the CAD, both ways
    if cad_tris is not None and len(cad_tris) and len(walls):
        import pyvista as pv
        k = len(cad_tris)
        cad = pv.PolyData(cad_tris.reshape(-1, 3), np.c_[np.full(k, 3), np.arange(3 * k).reshape(-1, 3)].ravel())
        cad = cad.clean()
        d = np.abs(np.asarray(pv.PolyData(C[walls]).compute_implicit_distance(cad)["implicit_distance"]))
        off = d / np.maximum(w[walls], 1e-300)
        idx = np.flatnonzero((off > CFD_OFF_CAD) & (d > 1e-4 * diag))
        if len(idx):
            fb = walls[idx]
            out.append(Spots("off_cad", C[fb], w[fb], np.clip(off[idx], 0, 5), [np.array([own[f]]) for f in fb],
                             [np.array([f]) for f in fb], {"dist": d[idx], "rel": off[idx]}))
        summary.append(f"Wall to CAD: median {_g(float(np.median(d)))} mm, largest {_g(float(d.max()))} mm "
                       f"({_g(float(off.max()))} of the wall cell there).")
        # sharp CAD edges, sampled, against the mesh wall - only edges the fluid touches: both CAD faces at the edge
        # reach the mesh wall (a CAD triangle with a corner within a wall cell of it). An internal flow's CAD is the
        # solid round the fluid: its outside edges are no wall of the fluid's and are left out
        from scipy.spatial import cKDTree
        tree = cKDTree(C[walls])
        wall = wall_surface(v, walls)
        fe = cad.extract_feature_edges(feature_angle=CFD_EDGE_ANGLE, boundary_edges=False, non_manifold_edges=False,
                                       manifold_edges=False, feature_edges=True)
        n_dry = 0
        P0 = P1 = np.zeros((0, 3))
        if fe.n_cells:
            TF = cad.faces.reshape(-1, 4)[:, 1:]
            vd = np.abs(np.asarray(pv.PolyData(cad.points).compute_implicit_distance(wall)["implicit_distance"]))
            vh = w[walls][tree.query(cad.points)[1]]
            wet_t = (vd[TF] < np.maximum(vh[TF], 1e-4 * diag)).any(axis=1)
            # each feature edge's triangles: by its two CAD points
            ed = np.sort(np.stack([TF[:, [0, 1]], TF[:, [1, 2]], TF[:, [2, 0]]], axis=1).reshape(-1, 2), axis=1)
            npnt = len(cad.points) + 1
            key = ed[:, 0].astype(np.int64) * npnt + ed[:, 1]
            o_ = np.argsort(key, kind="stable")
            ks, ts = key[o_], np.repeat(np.arange(len(TF)), 3)[o_]
            seg = fe.lines.reshape(-1, 3)[:, 1:]
            pid = cKDTree(cad.points).query(fe.points)[1]
            sk = np.sort(pid[seg], axis=1)
            q = sk[:, 0].astype(np.int64) * npnt + sk[:, 1]
            left = np.searchsorted(ks, q, "left")
            right = np.searchsorted(ks, q, "right")
            keep = np.zeros(len(seg), bool)
            for i in range(len(seg)):
                tt = ts[left[i]:right[i]]
                keep[i] = len(tt) > 0 and bool(wet_t[tt].all())
            n_dry = int((~keep).sum())
            P0, P1 = fe.points[seg[keep, 0]], fe.points[seg[keep, 1]]
        if len(P0):
            step = float(np.percentile(w[walls], 10)) / 2
            pts = []
            for a, b in zip(P0, P1, strict=True):
                n_ = max(1, int(np.linalg.norm(b - a) / max(step, 1e-9)))
                pts.append(a + (b - a) * (np.arange(n_) / n_)[:, None])
            pts = np.vstack(pts)
            if len(pts) > 20000:
                pts = pts[_sample(len(pts), 20000)]
            dd = np.abs(np.asarray(pv.PolyData(pts).compute_implicit_distance(wall)["implicit_distance"]))
            near = tree.query(pts)[1]
            hw = w[walls][near]
            rel = dd / np.maximum(hw, 1e-300)
            idx = np.flatnonzero(rel > CFD_EDGE_ROUND)
            if len(idx):
                fb = walls[near[idx]]
                out.append(Spots("edge_rounded", pts[idx], hw[idx], np.clip(rel[idx] * 2, 0, 5),
                                 [np.array([own[f]]) for f in fb], [np.array([f]) for f in fb],
                                 {"dist": dd[idx], "rel": rel[idx]}))
            summary.append(f"Sharp CAD edges (over {CFD_EDGE_ANGLE:g} degrees): {len(pts)} points sampled; "
                           f"{len(idx)} lie further than {CFD_EDGE_ROUND:g} of a wall cell from the mesh wall "
                           f"(largest {_g(float(dd.max()))} mm)"
                           + (f"; {n_dry} sharp CAD edges away from the fluid left out." if n_dry else "."))
        elif n_dry:
            summary.append(f"Sharp CAD edges: none the fluid touches ({n_dry} away from the fluid left out).")
    else:
        summary.append("Wall to CAD: not measured (no CAD surface given).")

    # --- narrow gaps: rays from wall faces into the fluid to the wall opposite
    if len(walls):
        surf = wall_surface(v, walls)
        smp = _sample(len(walls), MAX_RAYS)
        f0 = walls[smp]
        dirn = -N[f0]
        t, hit = _rays(surf, C[f0] + dirn * 1e-6 * diag, dirn, diag)
        ok = np.isfinite(t) & (hit >= 0)
        fh = walls[np.maximum(hit, 0)]
        ok &= np.einsum("ij,ij->i", N[fh], dirn) > 0.5               # the wall opposite faces back
        # cells across: the distinct cells met along the line (the nearest cell centre at steps of a quarter of
        # the smallest cell there), so thin cells across a gap count as cells
        across = np.full(len(f0), np.inf)
        from scipy.spatial import cKDTree
        tree = cKDTree(cc)
        for i in np.flatnonzero(ok & (t < 12.0 * w[f0])):
            step = max(0.25 * float(min(hc[own[f0[i]]], hc[own[fh[i]]], vol[own[f0[i]]] / A[f0[i]])), t[i] / 400)
            pts = C[f0[i]] + dirn[i] * np.arange(0.5 * step, t[i], step)[:, None]
            across[i] = len(np.unique(tree.query(pts)[1]))
        idx = np.flatnonzero(ok & (across < CFD_GAP_CELLS))
        if len(idx):
            fb = f0[idx]
            out.append(Spots("gap", C[fb] + dirn[idx] * t[idx, None] / 2, w[fb], (CFD_GAP_CELLS - across[idx]),
                             [np.array([own[f]]) for f in fb], [np.array([f]) for f in fb],
                             {"gap": t[idx], "across": across[idx]}))
        fin = ok & np.isfinite(across)
        if fin.any():
            summary.append(f"Gaps between walls (rays from {int(ok.sum())} wall spots; cells counted across the "
                           f"{int(fin.sum())} gaps under 12 wall cells wide): median "
                           f"{_g(float(np.median(across[fin])))}, lowest {_g(float(across[fin].min()))} (aim at least "
                           f"{CFD_GAP_CELLS:g}).")
    sp_w, lines = wake_spots(v, hc, cc, fig.get("aspect_ratio") if fig else None)
    out.extend(sp_w)
    summary.extend(lines)
    return out, summary


#: a cell in the authored wake box larger than this many times the size the plan asked there is too coarse (a 2:1
#: octree step lands on the asked size exactly; this leaves room for cell shapes that are not cubes)
WAKE_OVER = 1.3


def wake_plan(v: VolumeMesh) -> dict | None:
    """The wake the run's plan authored, in mm: {axis, sign, size, lo, hi} from the hex core route's spec
    (bodyfit_spec.json: wake_m, wake_min / wake_max, flow_axis / flow_sign) in the case folder or above it; None when
    the run kept none."""
    import json
    from pathlib import Path
    try:
        p = Path(v.source)
    except TypeError:
        return None
    for d in (p, *list(p.parents)[:3]):
        f = d / "bodyfit_spec.json"
        if f.is_file():
            try:
                s = json.loads(f.read_text())
            except (OSError, ValueError):
                return None
            if not s.get("wake_m") or s.get("wake_min") is None or s.get("wake_max") is None:
                return None
            return {"axis": int(s.get("flow_axis", 0)), "sign": 1 if float(s.get("flow_sign", 1)) >= 0 else -1,
                    "size": float(s["wake_m"]) * 1000.0, "lo": np.asarray(s["wake_min"], float) * 1000.0,
                    "hi": np.asarray(s["wake_max"], float) * 1000.0}
    return None


def wake_spots(v: VolumeMesh, hc: np.ndarray, cc: np.ndarray, ar: np.ndarray | None) -> tuple[list[Spots], list[str]]:
    """Cell size against distance behind the body, compared with the wake the plan authored: core cells in the
    authored box larger than WAKE_OVER x the asked size are spots of kind "wake"; one line with the size per body
    length behind the body."""
    plan = wake_plan(v)
    if plan is None:
        return [], ["Wake: the run's files keep no authored wake (no wake box and size), so it is not measured."]
    ax, sg = plan["axis"], plan["sign"]
    lo_w, hi_w = v.wall_bbox()
    back = hi_w[ax] if sg > 0 else lo_w[ax]
    L = max(float(hi_w[ax] - lo_w[ax]), 1e-9)
    inbox = np.all((cc >= plan["lo"]) & (cc <= plan["hi"]), axis=1)
    behind = (cc[:, ax] - back) * sg
    core = np.ones(len(hc), bool) if ar is None else ar < 5
    sel = inbox & (behind > 0) & core
    if not sel.any():
        return [], [f"Wake: the plan asked {_g(plan['size'])} mm cells in a box behind the body, but no cell centre "
                    "lies in it."]
    ratio = hc[sel] / plan["size"]
    coarse = ratio > WAKE_OVER
    span = float(plan["hi"][ax] - plan["lo"][ax])
    bins = []
    for k in range(int(np.ceil(span / L))):
        b = sel & (behind >= k * L) & (behind < (k + 1) * L)
        if b.any():
            bins.append(f"{k}-{k + 1} body lengths behind: {_g(float(np.median(hc[b])))} mm")
    lines = [f"Wake: the plan asked {_g(plan['size'])} mm cells in a box {_g(span)} mm long behind the body "
             f"({_g(span / L)} body lengths); there the cells are median {_g(float(np.median(hc[sel])))} mm, "
             f"{100 * float(coarse.mean()):.0f}% larger than {WAKE_OVER:g}x asked. " + "; ".join(bins) + "."]
    out: list[Spots] = []
    if coarse.any():
        idx = np.flatnonzero(sel)[coarse]
        out.append(Spots("wake", cc[idx], hc[idx], np.clip(ratio[coarse] / WAKE_OVER, 0, 4),
                         [np.array([i]) for i in idx], [np.zeros(0, np.int64)] * len(idx),
                         {"size": hc[idx], "asked": np.full(len(idx), plan["size"]),
                          "behind_L": behind[idx] / L}))
    return out, lines


# ---------------------------------------------------------------------------------------------- clustering
def clusters(sp: Spots, min_n: int = 2) -> list[np.ndarray]:
    """Spot indices in clusters: spots within LINK x their local size of each other."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    n = len(sp.at)
    if n == 0:
        return []
    if n == 1:
        return [np.array([0])] if min_n <= 1 else []
    r = LINK * float(np.percentile(sp.h, 95))
    pairs = cKDTree(sp.at).query_pairs(r, output_type="ndarray")
    if len(pairs):
        d = np.linalg.norm(sp.at[pairs[:, 0]] - sp.at[pairs[:, 1]], axis=1)
        pairs = pairs[d <= LINK * np.maximum(sp.h[pairs[:, 0]], sp.h[pairs[:, 1]])]
    g = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])) if len(pairs) else ([], ([], [])), shape=(n, n))
    _k, lab = connected_components(g, directed=False)
    out = [np.flatnonzero(lab == k) for k in np.unique(lab)]
    return [c for c in out if len(c) >= min_n or sp.sev[c].max() >= 2.5]


def _frame(v: VolumeMesh, pts: np.ndarray, h: float, faces: np.ndarray):
    ctr = 0.5 * (pts.min(axis=0) + pts.max(axis=0))
    Q = pts - ctr
    if len(pts) >= 3:
        _u, _s, vt = np.linalg.svd(Q, full_matrices=False)
        axes = vt
    else:
        axes = np.eye(3)
    n = axes[2]
    if len(faces):
        # the walls' mean normal when they face one way; a wall that wraps round (a shank, a pipe) is looked at
        # across its length instead
        S = v.view_sign * v.face_geometry[1][faces]
        tot = S.sum(axis=0)
        if np.linalg.norm(tot) > 0.3 * np.linalg.norm(S, axis=1).sum():
            n = _unit(tot)
    u = axes[0] - (axes[0] @ n) * n
    if np.linalg.norm(u) < 1e-6:
        u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    u = _unit(u)
    vv = np.cross(n, u)
    pad = 1.5 * h
    hu = float(np.abs(Q @ u).max()) + pad
    hv = float(np.abs(Q @ vv).max()) + pad
    hw = float(np.abs(Q @ n).max()) + pad
    return ctr, n, u, hu, hv, hw


def _facts(kind: str, sp: Spots, v: VolumeMesh) -> list[str]:
    name = KINDS[kind][0]
    k = len(sp.at)
    vals = sp.vals

    def med(key):
        return float(np.median(vals[key]))

    if kind == "thin_wall":
        need = FEA_THROUGH_QUAD if v.order >= 2 else FEA_THROUGH_LIN
        return [f"{name}: wall {_g(med('thick'))} mm thick (thinnest {_g(float(vals['thick'].min()))} mm), elements "
                f"here {_g(med('h'))} mm; a line through the wall crosses {_g(med('count'))} element layers (lowest "
                f"{_g(float(vals['count'].min()))}; {_g(med('met'))} tetrahedra met on the way); aim at least "
                f"{need:g}. {k} wall spots."]
    if kind == "curvature":
        shape = "a convex round (its shape only)" if vals["convex"].mean() > 0.5 else "a concave round (a hot spot)"
        return [f"{name}: {shape}, up to {_g(float(vals['turn'].max()))} degrees of turn per element "
                f"({_g(float(vals['per_quarter'].min()))} elements per quarter-turn; the plan's aim here "
                f"{_g(float(vals['aim'].max()))}), radius about "
                f"{_g(med('radius'))} mm, the flat facets stand up to {_g(float(vals['chord'].max()))} mm off the "
                f"round between corner nodes{' (the midside nodes sit on it)' if v.order >= 2 else ''}. {k} faces."]
    if kind == "raiser":
        what = "a sharp inside corner (no fillet)" if vals["sharp"].max() > 0.5 else (
            f"a concave curved face (hole, fillet or notch) of radius about {_g(med('radius'))} mm")
        return [f"{name}: {what}; elements here {_g(med('h_here'))} mm, on the faces round it {_g(med('h_round'))} mm "
                f"(ratio {_g(med('ratio'))}; aim under {FEA_RAISER_RATIO:g})."]
    if kind == "size_jump":
        return [f"{name}: neighbouring sizes up to {_g(float(vals['jump'].max()))}x apart ({_g(med('small'))} mm "
                f"beside {_g(med('big'))} mm) at {k} {'edges' if v.kind == 'fea' else 'faces'}."]
    if kind == "quality" and v.kind == "fea":
        return [f"{name}: {k} elements, {int(vals['past'].sum())} past the delivered limits; worst aspect "
                f"{_g(float(vals['aspect'].max()))}, smallest face angle {_g(float(vals['min_dihedral'].min()))} "
                f"degrees, largest {_g(float(vals['max_dihedral'].max()))} degrees."]
    if kind == "quality":
        return [f"{name}: {k} cells; worst non-orthogonality {_g(float(vals['non_ortho'].max()))} degrees, skewness "
                f"{_g(float(vals['skew'].max()))}, orthogonal quality {_g(float(vals['oq'].min()))}, determinant "
                f"{_g(float(vals['det'].min()))}."]
    if kind == "joint":
        return [f"{name}: elements at the joint's outside edge {_g(med('h_joint'))} mm, the part's median "
                f"{_g(med('h_all'))} mm."]
    if kind == "no_layers":
        return [f"{name}: {k} wall faces whose first cell is {_g(med('height'))} mm high, {_g(med('flat'))} of its "
                f"width (a layer cell is under {CFD_LAYER_FLAT:g}); where walls have layers the first cell is "
                f"{_g(float(vals['first_layered'][0]))} mm; layers cover {float(vals['cover'][0]) * 100:.0f}% of "
                "the wall area."]
    if kind == "off_cad":
        return [f"{name}: {k} wall faces up to {_g(float(vals['dist'].max()))} mm from the CAD "
                f"({_g(float(vals['rel'].max()))} of the wall cell; aim under {CFD_OFF_CAD:g})."]
    if kind == "edge_rounded":
        return [f"{name}: {k} points on a sharp CAD edge lie up to {_g(float(vals['dist'].max()))} mm from the mesh "
                f"wall ({_g(float(vals['rel'].max()))} of a wall cell; aim under {CFD_EDGE_ROUND:g})."]
    if kind == "wake":
        return [f"{name}: {k} cells in the wake box behind the body are {_g(med('size'))} mm (largest "
                f"{_g(float(vals['size'].max()))} mm) where the plan asked {_g(float(vals['asked'][0]))} mm; they sit "
                f"{_g(float(vals['behind_L'].min()))}-{_g(float(vals['behind_L'].max()))} body lengths behind it."]
    if kind == "changed_elsewhere":
        return [f"{name}: {k} wall spots outside it changed size (after/before {_g(float(vals['ratio'].min()))}-"
                f"{_g(float(vals['ratio'].max()))}x, median {_g(med('ratio'))}x); a local change must leave them as "
                "they were."]
    if kind == "gap":
        return [f"{name}: walls {_g(med('gap'))} mm apart (narrowest {_g(float(vals['gap'].min()))} mm) with "
                f"{_g(med('across'))} cells across (lowest {_g(float(vals['across'].min()))}); aim at least "
                f"{CFD_GAP_CELLS:g}. {k} spots."]
    return [name]


def sections(v: VolumeMesh, spots: list[Spots], *, max_sections: int = MAX_SECTIONS) -> list[Section]:
    """Clusters of every kind, merged where their boxes overlap, ranked, labelled S1, S2, ..."""
    groups = []
    for sp in spots:
        for c in clusters(sp):
            sub = sp.take(c)
            weight = KINDS[sp.kind][1]
            groups.append({"kinds": [sp.kind], "parts": [sub],
                           "score": weight * float(np.sum(np.sort(sub.sev)[::-1][:50]) ** 0.5 * np.max(sub.sev)),
                           "lo": sub.at.min(axis=0) - sub.h.max(), "hi": sub.at.max(axis=0) + sub.h.max()})
    groups.sort(key=lambda g: -g["score"])
    groups = groups[: 4 * max_sections]
    lo_w, hi_w = v.wall_bbox()
    #: two findings are one section only while the box round both stays a close-up (a quarter of the part)
    reach = MERGE_SHARE * float(np.linalg.norm(hi_w - lo_w))
    merged: list[dict] = []
    for g in groups:
        for m in merged:
            union = np.linalg.norm(np.maximum(m["hi"], g["hi"]) - np.minimum(m["lo"], g["lo"]))
            if np.all(g["lo"] <= m["hi"]) and np.all(m["lo"] <= g["hi"]) and union <= reach:
                m["parts"].extend(g["parts"])
                m["kinds"].extend(k for k in g["kinds"] if k not in m["kinds"])
                m["score"] += g["score"]
                m["lo"], m["hi"] = np.minimum(m["lo"], g["lo"]), np.maximum(m["hi"], g["hi"])
                break
        else:
            merged.append(dict(g))
    merged.sort(key=lambda g: -g["score"])
    out = []
    for i, g in enumerate(merged[:max_sections]):
        pts = np.vstack([p.at for p in g["parts"]])
        h = float(np.median(np.concatenate([p.h for p in g["parts"]])))
        cells = np.unique(np.concatenate([np.concatenate(p.cells) for p in g["parts"]]))
        faces = np.unique(np.concatenate([np.concatenate(p.faces) for p in g["parts"]])).astype(np.int64)
        ctr, n, u, hu, hv, hw = _frame(v, pts, h, faces)
        facts = []
        kc, kf = {}, {}
        by_kind: dict[str, list[Spots]] = {}
        for p in g["parts"]:
            by_kind.setdefault(p.kind, []).append(p)
        for kind, ps in by_kind.items():
            one = ps[0] if len(ps) == 1 else Spots(
                kind, np.vstack([p.at for p in ps]), np.concatenate([p.h for p in ps]),
                np.concatenate([p.sev for p in ps]), [c for p in ps for c in p.cells], [f for p in ps for f in p.faces],
                {k: np.concatenate([p.vals[k] for p in ps]) for k in ps[0].vals})
            facts.extend(_facts(kind, one, v))
        for p in g["parts"]:
            kc[p.kind] = np.unique(np.r_[kc.get(p.kind, np.zeros(0, np.int64)), np.concatenate(p.cells)])
            kf[p.kind] = np.unique(np.r_[kf.get(p.kind, np.zeros(0, np.int64)), np.concatenate(p.faces)])
        where = ""
        if len(faces):
            names = v.patch_of(faces)
            top = max(set(names), key=names.count) if names else ""
            where = f"on {top}" if top else ""
        sig = hashlib.sha256((v.source + "|" + ",".join(g["kinds"]) + "|" + ",".join(f"{x:.2f}" for x in ctr)
                              ).encode()).hexdigest()[:16]
        out.append(Section(label=f"S{i + 1}", kinds=g["kinds"], centre=tuple(map(float, ctr)),
                           normal=tuple(map(float, n)), u_dir=tuple(map(float, u)), half_u_mm=hu, half_v_mm=hv,
                           half_w_mm=hw, facts=facts, cells=cells, faces=faces, score=float(g["score"]), h_mm=h,
                           where=where, signature=sig, kind_cells=kc, kind_faces=kf))
    return out


#: a rework's wall size outside its asked region that moved by more than this share is "changed elsewhere" (the
#: share engines/mark_measure.CHANGED_SHARE reads as changed)
CHANGED_SHARE = 0.15


def changed_elsewhere(base: VolumeMesh, rework: VolumeMesh, centre, radius_mm: float) -> tuple[Spots | None, str]:
    """A local change must leave the rest of the mesh as it was. Compares the wall element size of `rework` with
    `base` at every base wall face further than `radius_mm` (plus two local sizes) from `centre`: the spots whose
    size moved by more than CHANGED_SHARE, as one Spots of kind "changed_elsewhere", and a plain line. A rework whose
    outside is frozen reads no spots."""
    from scipy.spatial import cKDTree
    Cb = base.face_geometry[0][base.wall_faces]
    hb = base.face_edge[base.wall_faces]
    Cr = rework.face_geometry[0][rework.wall_faces]
    hr = rework.face_edge[rework.wall_faces]
    d = np.linalg.norm(Cb - np.asarray(centre, float), axis=1)
    out = d > float(radius_mm) + 2.0 * hb
    if not out.any():
        return None, "No wall lies outside the asked region."
    k = cKDTree(Cr).query(Cb[out], k=4)[1]
    h_new = np.median(hr[k], axis=1)
    ratio = h_new / np.maximum(hb[out], 1e-300)
    moved = np.abs(ratio - 1.0) > CHANGED_SHARE
    share = float(moved.mean())
    line = (f"Outside the asked region the wall elements kept their size at {100 * (1 - share):.0f}% of spots; "
            f"median size ratio after/before {_g(float(np.median(ratio)))}.")
    if share < 0.02:
        return None, line
    idx = np.flatnonzero(out)[moved]
    fb = base.wall_faces[idx]
    # the spots are places only: their faces and cells are the base mesh's, not the rework's the sections index
    sp = Spots("changed_elsewhere", Cb[idx], hb[idx], np.abs(np.log(ratio[moved])) * 4,
               [np.zeros(0, np.int64)] * len(fb), [np.zeros(0, np.int64)] * len(fb),
               {"ratio": ratio[moved], "before": hb[idx], "after": h_new[moved]})
    return sp, line + f" {share * 100:.0f}% of the wall outside it changed by more than {CHANGED_SHARE * 100:.0f}%."


def find(v: VolumeMesh, *, cad_tris: np.ndarray | None = None, max_sections: int = MAX_SECTIONS,
         base: VolumeMesh | None = None, asked: tuple | None = None) -> Findings:
    """The finder: every measure, the sections, and the whole-mesh summary lines. `base` + `asked` ((centre,
    radius_mm) of the region a change was asked at): `v` is a rework of `base`, and a change outside the region is
    flagged too."""
    if v.kind == "fea":
        spots, summary = fea_spots(v)
    else:
        spots, summary = cfd_spots(v, cad_tris)
    if base is not None and asked is not None:
        sp, line = changed_elsewhere(base, v, asked[0], float(asked[1]))
        summary.append(line)
        if sp is not None:
            spots.append(sp)
    secs = sections(v, spots, max_sections=max_sections)
    return Findings(kind=v.kind, sections=secs, summary=summary, spots={s.kind: int(len(s.at)) for s in spots},
                    found=spots)


__all__ = ["KINDS", "RULE", "Findings", "Section", "Spots", "cfd_spots", "clusters", "fea_spots", "find", "sections",
           "wall_surface"]
