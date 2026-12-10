# Responsibility: THE MID-MESH (MIDMESH-1..7): a shell mesh of a thin-walled part made WITHOUT a CAD mid-surface. One
# side of every wall is chosen (the master skin: the part's own CAD faces, already sewn edge to edge), that skin is
# meshed as a surface, and every node is then moved half the locally measured wall inward, onto the wall's middle.
# This module is the geometry: the wall pairs (cad/two_skins' rays, which read a solid's faces and an IGES file's loose
# skins alike), the choice of the master side, the skin itself, the node move with its nodal thickness, and the checks
# on the moved mesh (every node equidistant from the wall's two faces, one piece, free edges only at true rims, holes
# kept, nothing outside the metal).
# Boundaries: geometry only, deterministic, no model call, no store, never meshes (engines/midmesh_run drives the
# product's surface mesher on the skin). Never raises from move_nodes/checks for one bad node: it is mended where it
# is (left on the skin, or moved along its face normal) and counted.
# Collaborates with: cad/two_skins.py (pairs, edges), cad/shell_pairs.py (projectors, foot_on_face),
# engines/midmesh_run.py, engines/shell_mesh.py (ShellMesh), docs/design/shell/README.md (section 14, MIDMESH).
"""MID-MESH: MESH ONE SIDE OF EACH WALL, MOVE IT HALF A WALL IN (MIDMESH-1..7).

MIDMESH-1  the master side: faces of one wall pair are on opposite sides (hard); faces that share an edge, or meet
           through one narrow unpaired face (a fillet at a T), are on the same side (soft, longest shared edge first);
           a parity union-find keeps every rule it can. Each connected group takes the side with more area.
MIDMESH-2  the skin: the master faces only. Rims (a plate's edge faces, hole bores) are not meshed: their edges are
           the skin's free edges and hole loops, so every CAD hole is kept as a loop of the mesh.
MIDMESH-3  a node on one face moves along that face's inward normal to the point as far from the far side of its wall
           as from its own face (three fixed-point steps; exact for even and tapered walls); its wall is the sum.
MIDMESH-4  a node on several faces that turn from each other (a sharp bend or corner) moves to where the faces'
           mid-planes cross: the least-norm move that puts it half a wall in from every face (the bisector for an L).
MIDMESH-5  a junction rim (a master face's edge where the wall goes on as another wall: a T's foot) is carried to
           the other wall's middle and zipped onto its nodes (engines/midmesh_run).
MIDMESH-6  the checks: R-error (each node's distances to the two faces of its wall equal within 1% of the wall), one
           piece, free edges only at true rims, holes kept, no element outside the metal.
MIDMESH-7  thick regions (faces with no partner across an even wall that are wider than a rim) are left out, said.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

RULE = "MIDMESH"
#: MIDMESH-1: a soft link through one narrow unpaired face counts this share of its shorter shared edge
BRIDGE_WEIGHT = 0.5
#: boundary samples every SAMPLE_WALLS of the sheet's wall (each face's edges), at most SAMPLE_MAX per face
SAMPLE_WALLS = 0.1
SAMPLE_MAX = 4000
#: two faces meet when their boundary samples come within ADJ_WALLS of the wall of each other (an IGES skin's faces
#: are not sewn: their edges lie a stitch apart)
ADJ_WALLS = 0.12
#: ... along at least ADJ_MIN_SAMPLES samples (a corner touch is no shared edge)
ADJ_MIN_SAMPLES = 3
#: MIDMESH-3: a node lies on a face when within ON_WALLS of the wall of it (and within ON_SLACK walls of its nearest)
ON_WALLS = 0.1
ON_SLACK = 0.01
#: MIDMESH-4: faces at a node whose normals turn less than SAME_DEG are one direction (a tangent fillet seam)
SAME_DEG = 10.0
#: ... and no node moves farther than MOVE_CAP of its largest half-wall (a knife edge's normals nearly opposite)
MOVE_CAP = 3.0
#: MIDMESH-3: fixed-point steps to the equidistant point
EQ_STEPS = 3
#: MIDMESH-6: the R-error limit (share of the wall)
R_LIMIT = 0.01
#: MIDMESH-1: the two sides' shared-edge lengths are a tie within this share (then the bigger side is the master)
JOIN_TIE = 0.05
#: MIDMESH-5: an unpaired narrow face is a BAND (a fillet or a corner between walls, collapsed onto the junction) when
#: at least two walls each hold BAND_SHARE of its shared boundary; else it is a RIM of one wall (an edge, a bore)
BAND_SHARE = 0.25
#: MIDMESH-5: a slave face's junction edge is bridged to its partner's edge when they lie within BRIDGE_WALLS walls
BRIDGE_WALLS = 1.75
#: MIDMESH-5: junction nodes closer than MERGE_SIZE of the element size after the move are one node
MERGE_SIZE = 0.2
#: MIDMESH-5: a face whose partners lie in directions turned more than TURN_DEG from each other is a junction fillet
TURN_DEG = 45.0
#: MIDMESH-7: a wall pair is too thick for a shell when its wall is more than THICK_WIDTH of its faces' width (a block,
#: a boss, a lug: the shell would stand for no plate)
THICK_WIDTH = 1.0


# ------------------------------------------------------------------------------------------------ the judgement calls
# Every choice the route makes is one small function below: measured facts in, one choice out, no geometry inside, so
# a model can make the same call later (the facts are what it would be shown). The rest of the module only measures
# and carries out.

@dataclass(frozen=True)
class SideFacts:
    """MIDMESH-1: one group of joined walls, its two sides: the shared-edge length kept among each side's faces (a
    rib's foot opens toward the side its faces meet) and each side's area."""
    join: tuple[float, float]
    area: tuple[float, float]


def choose_master_side(f: SideFacts) -> int:
    """MIDMESH-1: which side (0 or 1) is meshed: the side with the longer shared edges; on a tie within JOIN_TIE the
    bigger side; on a tie of that side 0."""
    j0, j1 = f.join
    if j0 > j1 * (1 + JOIN_TIE) or j1 > j0 * (1 + JOIN_TIE):
        return 0 if j0 > j1 else 1
    a0, a1 = f.area
    return 0 if a0 > a1 * (1 + 1e-6) else 1 if a1 > a0 * (1 + 1e-6) else 0


@dataclass(frozen=True)
class EndFacts:
    """MIDMESH-5: an unpaired narrow face (a fillet, an end face, a bore): the share (0..1) of its shared boundary held
    by each wall it touches, and whether it touches both sides of one wall."""
    wall_shares: tuple[float, ...]
    meets_both_sides: bool


def wall_end_kind(f: EndFacts) -> str:
    """MIDMESH-5, where a wall ends: "rim" (the wall stops there: an edge face, a bore; its edges are free edges) or
    "junction" (the wall runs on into another wall through it: collapsed onto where their middles cross)."""
    if f.meets_both_sides:
        return "rim"
    return "junction" if sum(1 for s in f.wall_shares if s >= BAND_SHARE) >= 2 else "rim"


@dataclass(frozen=True)
class TurnFacts:
    """MIDMESH-5: a paired face, read from its middle: the largest angle (deg) between the directions to its partners,
    and whether one partner lies an even wall away wherever it is read (a true other side)."""
    partner_turn_deg: float
    even_partner: bool


def face_is_junction_fillet(f: TurnFacts) -> bool:
    """MIDMESH-5: True when the face reads walls both ways (a fillet at a T: across the rib at one end, down through
    the plate at the other) and has no even other side: it is the junction's corner, no side of one wall."""
    return f.partner_turn_deg > TURN_DEG and not f.even_partner


def bridge_choice(gaps_walls: list[float]) -> int | None:
    """MIDMESH-5, a T's foot: given the mean gaps (in walls) from a slave face's junction edge to each candidate edge of
    its master partner, the candidate to bridge to (the nearest within BRIDGE_WALLS), or None (no bridge)."""
    best = None
    for i, g in enumerate(gaps_walls):
        if g <= BRIDGE_WALLS and (best is None or g < gaps_walls[best]):
            best = i
    return best


def same_direction(turn_deg: float) -> bool:
    """MIDMESH-4, an L corner or not: two faces at a node whose normals turn by turn_deg are one direction (a tangent
    seam: the node moves along their normal) or two (a bend: the node goes where the mid-planes cross)."""
    return turn_deg < SAME_DEG


def corner_move_ok(move_walls: float) -> bool:
    """MIDMESH-4: a corner node's crossing point move_walls half-walls away is taken; farther (a knife edge, normals
    nearly opposite) the node moves along the mean normal instead."""
    return move_walls <= MOVE_CAP


@dataclass(frozen=True)
class ThickFacts:
    """MIDMESH-7: one wall pair: its wall, the part's median wall, the narrower face's width (2 x area / perimeter, all
    mm), and whether it stands alone (no face of another pair beside either face)."""
    thickness_mm: float
    median_mm: float
    width_mm: float
    alone: bool = True


@dataclass(frozen=True)
class SwapFacts:
    """MIDMESH-8: a master face the mesher could not mesh alone: whether its partners mesh, and whether they pair with
    nothing else on the skin."""
    master_meshes: bool
    partner_meshes: bool
    partner_alone: bool


def swap_to_partner(f: SwapFacts) -> bool:
    """MIDMESH-8: True when the wall is meshed from its other side (its nodes then move the other way: the same
    mid-surface) - the face does not mesh, its partners do, and taking them puts no wall's two sides on the skin."""
    return (not f.master_meshes) and f.partner_meshes and f.partner_alone


def too_thick(f: ThickFacts) -> bool:
    """MIDMESH-7: True when the pair stands alone and is no plate (its wall more than THICK_WIDTH of its width): its
    faces are left out, and the run says so. A narrow pair joined to other walls is a strip of a bigger wall (a bend's
    fillet), never too thick. (cad/two_skins already drops pairs outside its THICK_BAND of the median.)"""
    return f.alone and f.width_mm > 0 and f.thickness_mm > THICK_WIDTH * f.width_mm


# ------------------------------------------------------------------------------------------------ parity union-find
class Parity:
    """Union-find with a parity bit: same(a, b) or opposite(a, b) links; a link that contradicts the ones kept is
    refused (False)."""

    def __init__(self, n: int) -> None:
        self.parent = list(range(n))
        self.par = [0] * n          # parity to parent

    def find(self, x: int) -> tuple[int, int]:
        p = 0
        path = []
        while self.parent[x] != x:
            path.append(x)
            p ^= self.par[x]
            x = self.parent[x]
        root = x
        # path compression: each node's parity straight to the root
        acc = p
        for y in path:
            nxt = self.par[y]
            self.parent[y], self.par[y] = root, acc
            acc ^= nxt
        return root, p

    def link(self, a: int, b: int, rel: int) -> bool:
        """rel 0: same side; 1: opposite. True when kept (or already so), False when it contradicts."""
        ra, pa = self.find(a)
        rb, pb = self.find(b)
        if ra == rb:
            return (pa ^ pb) == rel
        if ra > rb:
            ra, rb, pa, pb = rb, ra, pb, pa
        self.parent[rb] = ra
        self.par[rb] = pa ^ pb ^ rel
        return True


def choose_sides(n: int, pairs: list[tuple[int, int]], links: list[tuple[int, int, float]],
                 areas: list[float]) -> tuple[set[int], dict]:
    """MIDMESH-1: the master faces (indices) of n faces. `pairs`: (a, b) faces across one wall (opposite sides, hard);
    `links`: (a, b, weight) faces that should be on one side, kept heaviest first while they agree; `areas`: each face's
    area. Only faces in a pair can be master. Returns (master, counts)."""
    uf = Parity(n)
    refused_pairs = 0
    for a, b in pairs:
        if not uf.link(a, b, 1):
            refused_pairs += 1
    kept = refused = 0
    for a, b, _w in sorted(links, key=lambda x: (-x[2], min(x[0], x[1]), max(x[0], x[1]))):
        if uf.link(a, b, 0):
            kept += 1
        else:
            refused += 1
    paired = sorted({k for p in pairs for k in p})
    side_area: dict[tuple[int, int], float] = {}
    for k in paired:
        r, p = uf.find(k)
        side_area[(r, p)] = side_area.get((r, p), 0.0) + float(areas[k])
    # the side whose faces hold the longer shared edges among themselves: a rib's junction opens toward it (its foot meets
    # that side's faces), so every junction can be bridged on the skin (MIDMESH-5)
    side_join: dict[tuple[int, int], float] = {}
    paired_set = set(paired)
    for a, b, w in links:
        ra, pa = uf.find(a)
        rb, pb = uf.find(b)
        if ra == rb and pa == pb and a in paired_set and b in paired_set:
            side_join[(ra, pa)] = side_join.get((ra, pa), 0.0) + float(w)
    master: set[int] = set()
    for k in paired:
        r, p = uf.find(k)
        pick = choose_master_side(SideFacts(join=(side_join.get((r, 0), 0.0), side_join.get((r, 1), 0.0)),
                                            area=(side_area.get((r, 0), 0.0), side_area.get((r, 1), 0.0))))
        if p == pick:
            master.add(k)
    groups = len({uf.find(k)[0] for k in paired})
    return master, {"links_kept": kept, "links_refused": refused, "pairs_refused": refused_pairs, "groups": groups}


def _turn_deg(a: np.ndarray, b: np.ndarray) -> float:
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(a, b))))))


def least_norm_move(normals: np.ndarray, halves: np.ndarray) -> tuple[np.ndarray, str]:
    """MIDMESH-3/4: the move of a node lying on k faces with unit inward normals `normals` (k, 3) and half-walls
    `halves` (k,): normals of one direction (same_direction) are averaged; one direction moves along it, several by the
    least-norm move putting the node half a wall in from each (the crossing of the mid-planes). Returns (move, how)."""
    normals = np.asarray(normals, dtype=float).reshape(-1, 3)
    halves = np.asarray(halves, dtype=float).reshape(-1)
    groups: list[list[int]] = []
    for i, nv in enumerate(normals):
        for g in groups:
            if same_direction(_turn_deg(normals[g[0]], nv)):
                g.append(i)
                break
        else:
            groups.append([i])
    N = []
    h = []
    for g in groups:
        v = normals[g].sum(axis=0)
        ln = float(np.linalg.norm(v))
        if ln <= 1e-12:
            continue
        N.append(v / ln)
        h.append(float(np.mean(halves[g])))
    if not N:
        return np.zeros(3), "none"
    N_ = np.asarray(N)
    h_ = np.asarray(h)
    if len(N_) == 1:
        return N_[0] * h_[0], "normal"
    G = N_ @ N_.T + 1e-9 * np.eye(len(N_))
    try:
        d = N_.T @ np.linalg.solve(G, h_)
    except np.linalg.LinAlgError:
        d = None
    if d is None or not np.all(np.isfinite(d)) or not corner_move_ok(float(np.linalg.norm(d)) / float(h_.max())):
        v = N_.sum(axis=0)
        ln = float(np.linalg.norm(v))
        if ln <= 1e-12:
            return np.zeros(3), "capped"
        return v / ln * float(h_.mean()), "capped"
    return d, "corner"


# ------------------------------------------------------------------------------------------------ geometry helpers
def _faces(shape) -> list:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return [TopoDS.Face_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def _area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return float(g.Mass())


def _box(face, grow: float) -> tuple[np.ndarray, np.ndarray]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    BRepBndLib.Add_s(face, b, False)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]) - grow, np.array([x1, y1, z1]) + grow


def boundary_points(face, step: float, cap: int = SAMPLE_MAX) -> np.ndarray:
    """Points along a face's edges about `step` apart (its own units), at most `cap`."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    curves = []
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    total = 0.0
    while ex.More():
        try:
            c = BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current()))
            ln = float(GCPnts_AbscissaPoint.Length_s(c))
            curves.append((c, ln))
            total += ln
        except Exception:  # noqa: BLE001 - an edge without a curve adds no points
            pass
        ex.Next()
    if not curves:
        return np.zeros((0, 3))
    step = max(step, total / cap)
    pts = []
    for c, ln in curves:
        k = max(2, int(math.ceil(ln / step)) + 1)
        a, b = c.FirstParameter(), c.LastParameter()
        for i in range(k):
            q = c.Value(a + (b - a) * i / (k - 1))
            pts.append((q.X(), q.Y(), q.Z()))
    return np.asarray(pts, dtype=float)


class FaceProbe:
    """One CAD face: exact projection (its surface, the foot on the face itself), its normal, its boundary samples."""

    def __init__(self, face, step: float, grow: float) -> None:
        from OCP.BRep import BRep_Tool
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.TopAbs import TopAbs_REVERSED
        from scipy.spatial import cKDTree

        from meshpipeline.cad import shell_pairs as sp

        self.face = face
        self.proj = sp._new_projector(face)
        self.ad = BRepAdaptor_Surface(face, True)
        self.sign = -1.0 if face.Orientation() == TopAbs_REVERSED else 1.0
        self.tol = max(float(BRep_Tool.Tolerance_s(face)), 1e-7)
        self.lo, self.hi = _box(face, grow)
        self.rim = boundary_points(face, step)
        self.tree = cKDTree(self.rim) if len(self.rim) else None

    def near(self, x: np.ndarray) -> tuple[float, np.ndarray, tuple | None]:
        """(distance, nearest point, (u, v) when the foot lies on the face itself) of point x (own units)."""
        from OCP.gp import gp_Pnt

        from meshpipeline.cad import shell_pairs as sp

        best_d, best_p, uv = math.inf, x, None
        try:
            self.proj.Perform(gp_Pnt(float(x[0]), float(x[1]), float(x[2])))
            if self.proj.NbPoints() > 0:
                u, v = self.proj.LowerDistanceParameters()
                if sp.foot_on_face(self.face, u, v, self.tol):
                    q = self.proj.NearestPoint()
                    best_d, best_p, uv = float(self.proj.LowerDistance()), np.array([q.X(), q.Y(), q.Z()]), (u, v)
        except Exception:  # noqa: BLE001 - the boundary reading below stands
            pass
        if self.tree is not None:
            d, i = self.tree.query(x)
            if float(d) < best_d - 1e-12:
                return float(d), self.rim[int(i)], None
        return best_d, best_p, uv

    def surf(self, x: np.ndarray) -> tuple[float, np.ndarray | None, tuple | None]:
        """(distance, foot, (u, v)) of x to the face's SURFACE, the face's bounds ignored (a corner node reads the wall
        across as the plane it lies in, not the face's nearest edge). inf when it does not project."""
        from OCP.gp import gp_Pnt

        try:
            self.proj.Perform(gp_Pnt(float(x[0]), float(x[1]), float(x[2])))
            if self.proj.NbPoints() > 0:
                q = self.proj.NearestPoint()
                return float(self.proj.LowerDistance()), np.array([q.X(), q.Y(), q.Z()]), self.proj.LowerDistanceParameters()
        except Exception:  # noqa: BLE001 - not projected
            pass
        return math.inf, None, None

    def normal(self, uv: tuple | None, x: np.ndarray) -> np.ndarray | None:
        """The face's unit normal (as oriented) at (u, v), or at the foot of x when uv is None."""
        from OCP.BRepLProp import BRepLProp_SLProps
        from OCP.gp import gp_Pnt

        try:
            if uv is None:
                self.proj.Perform(gp_Pnt(float(x[0]), float(x[1]), float(x[2])))
                if self.proj.NbPoints() < 1:
                    return None
                uv = self.proj.LowerDistanceParameters()
            pr = BRepLProp_SLProps(self.ad, uv[0], uv[1], 1, 1e-9)
            if not pr.IsNormalDefined():
                return None
            n = pr.Normal()
            v = self.sign * np.array([n.X(), n.Y(), n.Z()])
            ln = float(np.linalg.norm(v))
            return v / ln if ln > 0 else None
        except Exception:  # noqa: BLE001 - no normal there
            return None

    def boxed(self, x: np.ndarray) -> bool:
        return bool(np.all(x >= self.lo) and np.all(x <= self.hi))


# ------------------------------------------------------------------------------------------------ the plan
@dataclass
class Plan:
    """What MIDMESH-1/2/7 decided for a part (face indices are cad/two_skins' / MapShapes order)."""
    faces: list
    mm: float
    t_med: float
    pairs: list[tuple[int, int, float]]
    partners: dict[int, set[int]]
    master: set[int]
    rims: set[int]
    left: set[int]
    adjacency: dict[tuple[int, int], float]
    areas: list[float]
    counts: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    solid: object | None = None
    #: MIDMESH-5: the band and bridge faces (index into faces; bridges are appended to faces) and the master faces
    #: each one joins: its nodes go to where those walls' middles cross
    bands: dict[int, set[int]] = field(default_factory=dict)
    bridges: int = 0
    walls: dict[int, int] = field(default_factory=dict)
    #: (MIDMESH-9: what _junctions needs to be run again after a swap: the neighbours, the sample step, the part's own
    #: face count - faces past it are bridges; and the faces that hung the mesher, never put on the skin again)
    nb: dict[int, dict[int, float]] = field(default_factory=dict)
    step: float = 0.0
    n0: int = 0
    hung: set[int] = field(default_factory=set)

    def summary(self) -> dict:
        n_slave = len({k for p in self.pairs for k in p[:2]} - self.master)
        return {"rule": RULE, "faces": len(self.faces), "pairs": len(self.pairs), "master_faces": len(self.master),
                "band_faces": len(self.bands) - self.bridges, "bridges": self.bridges,
                "slave_faces": n_slave, "rim_faces": len(self.rims), "left_faces": len(self.left),
                "left_area_mm2": round(sum(self.areas[k] for k in self.left) * self.mm ** 2, 1),
                "master_area_mm2": round(sum(self.areas[k] for k in self.master) * self.mm ** 2, 1),
                "thickness_mm": round(self.t_med, 4), **self.counts, "notes": list(self.notes)}


def adjacency(faces: list, step: float, reach: float) -> dict[tuple[int, int], float]:
    """{(i, j) with i < j: shared boundary length (own units)}: faces whose boundary samples lie within `reach` of each
    other along ADJ_MIN_SAMPLES samples or more. Works for a solid (shared edges) and loose skins (a stitch apart)."""
    from scipy.spatial import cKDTree

    pts, lab = [], []
    for k, f in enumerate(faces):
        p = boundary_points(f, step)
        pts.append(p)
        lab.append(np.full(len(p), k))
    allp = np.concatenate([p for p in pts if len(p)]) if any(len(p) for p in pts) else np.zeros((0, 3))
    alll = np.concatenate([x for x in lab if len(x)]) if len(allp) else np.zeros(0, dtype=int)
    if not len(allp):
        return {}
    tree = cKDTree(allp)
    hits: dict[tuple[int, int], int] = {}
    for k, p in enumerate(pts):
        if not len(p):
            continue
        near = tree.query_ball_point(p, reach)
        for row in near:
            others = {int(alll[j]) for j in row} - {k}
            for o in others:
                key = (min(k, o), max(k, o))
                hits[key] = hits.get(key, 0) + 1
    return {k: v * step / 2.0 for k, v in sorted(hits.items()) if v >= 2 * ADJ_MIN_SAMPLES}


#: MIDMESH-5: a partner is an even other side when its distance, read at the face's sample points, spreads by at most
#: this share (cad/two_skins' EVEN_SPREAD)
EVEN_SHARE = 0.15


def _turning_faces(faces: list, pairs: list[tuple[int, int, float]]) -> set[int]:
    """The faces face_is_junction_fillet() calls a junction's corner: read from the face's middle, the directions to its
    partners' surfaces, and whether one partner lies an even wall away at five points across the face."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import shell_pairs as sp

    by: dict[int, list[int]] = {}
    for a, b, _t in pairs:
        by.setdefault(a, []).append(b)
        by.setdefault(b, []).append(a)
    out: set[int] = set()
    for k, others in by.items():
        if len(others) < 2:
            continue
        try:
            ad = BRepAdaptor_Surface(faces[k], True)
            u0, u1 = ad.FirstUParameter(), ad.LastUParameter()
            v0, v1 = ad.FirstVParameter(), ad.LastVParameter()
            xs = [ad.Value(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b)
                  for a, b in ((0.5, 0.5), (0.25, 0.5), (0.75, 0.5), (0.5, 0.25), (0.5, 0.75))]
        except Exception:  # noqa: BLE001, S112 - unread: kept as paired
            continue
        dirs = []
        even = False
        for o in others:
            try:
                pj = sp._projector(faces[o])
                ds = []
                for i, x in enumerate(xs):
                    pj.Perform(gp_Pnt(x.X(), x.Y(), x.Z()))
                    if pj.NbPoints() < 1:
                        continue
                    q = pj.NearestPoint()
                    d = np.array([q.X() - x.X(), q.Y() - x.Y(), q.Z() - x.Z()])
                    ln = float(np.linalg.norm(d))
                    ds.append(ln)
                    if i == 0 and ln > 0:
                        dirs.append(d / ln)
            except Exception:  # noqa: BLE001, S112 - that partner is not read
                continue
            if len(ds) >= 3 and min(ds) > 0 and (max(ds) - min(ds)) <= EVEN_SHARE * float(np.mean(ds)):
                even = True
        turn = max((_turn_deg(dirs[i], dirs[j]) for i in range(len(dirs)) for j in range(i + 1, len(dirs))),
                   default=0.0)
        if face_is_junction_fillet(TurnFacts(partner_turn_deg=turn, even_partner=even)):
            out.add(k)
    return out


def _width(face, mm: float) -> float:
    """A face's width in mm: 2 x area / perimeter (a strip's width; a disc's radius)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    g = GProp_GProps()
    BRepGProp.LinearProperties_s(face, g)
    per = float(g.Mass())
    return 2.0 * _area(face) / per * mm if per > 0 else 0.0


def _thick_pairs(faces: list, pairs: list[tuple[int, int, float]], mm: float, t_med: float,
                 adj: dict[tuple[int, int], float]) -> list[tuple[int, int, float]]:
    """The wall pairs too_thick() calls no plate: each pair's wall, the median, its narrower face's width, and whether
    it stands alone (neither face shares an edge with a face of another pair: a fillet strip of a bent sheet does)."""
    paired = {k for q in pairs for k in q[:2]}
    nbrs: dict[int, set[int]] = {}
    for i, j in adj:
        nbrs.setdefault(i, set()).add(j)
        nbrs.setdefault(j, set()).add(i)
    widths: dict[int, float] = {}
    out = []
    for a, b, t in pairs:
        alone = not any((nbrs.get(k, set()) - {a, b}) & paired for k in (a, b))
        if not alone:
            continue
        for k in (a, b):
            if k not in widths:
                try:
                    widths[k] = _width(faces[k], mm)
                except Exception:  # noqa: BLE001 - unread: no width, never too thick
                    widths[k] = 0.0
        if too_thick(ThickFacts(thickness_mm=t, median_mm=t_med, width_mm=min(widths[a], widths[b]), alone=alone)):
            out.append((a, b, t))
    return out


def _swap_unmeshable(faces: list, master: set[int], partners: dict[int, set[int]], meshes, notes: list[str],
                     counts: dict) -> None:
    """MIDMESH-8: master faces the mesher cannot mesh (`meshes(faces, ids)` -> the ids that mesh) give their place on
    the skin to their partners when swap_to_partner() says so; the run says how many."""
    bad = set(master) - set(meshes(faces, sorted(master)))
    if not bad:
        return
    cand = sorted({o for k in bad for o in partners.get(k, set())} - master)
    good = set(meshes(faces, cand)) if cand else set()
    swapped = []
    for k in sorted(bad):
        ps = partners.get(k, set())
        # a partner that also pairs with another master face would put both sides of that wall on the skin
        clean = all(partners.get(o, set()) <= (bad | (set(partners) - master)) for o in ps)
        if swap_to_partner(SwapFacts(master_meshes=False, partner_meshes=bool(ps) and ps <= good,
                                     partner_alone=clean)):
            master.discard(k)
            master |= ps
            swapped.append(k)
    counts["unmeshable_master"] = len(bad)
    counts["swapped_to_partner"] = len(swapped)
    notes.append(f"{len(bad)} master face(s) could not be meshed alone; {len(swapped)} gave their place to the wall's "
                 "other side (MIDMESH-8)")


#: MIDMESH-9: a face the mesher hung on is found again by its centre within MATCH_WALLS walls (the sewn surface's face
#: is the skin's own, its centre moved by the sewing at most a stitch) and its area within MATCH_AREA of the face's
MATCH_WALLS = 2.0
MATCH_AREA = 0.25


def face_at(p: Plan, centre, area: float) -> int | None:
    """MIDMESH-9: the skin face (a master face, a band or a bridge) the mesher named by its centre and area (the
    file's own units, as the shell mesher reads them), or None when none matches."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    c = np.asarray(centre, dtype=float)
    best, best_d = None, math.inf
    for k in sorted(p.master | set(p.bands)):
        a_k = float(p.areas[k])
        if a_k <= 0 or abs(a_k - float(area)) > MATCH_AREA * max(a_k, float(area)):
            continue
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(p.faces[k], g)
        q = g.CentreOfMass()
        d = float(np.linalg.norm(np.array([q.X(), q.Y(), q.Z()]) - c))
        if d < best_d:
            best, best_d = k, d
    tol = MATCH_WALLS * p.t_med / p.mm
    if best is not None and best_d <= tol:
        return best
    # (a face the sewing split: the skin face its centre lies on, or nearest it)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, c))).Vertex()
    best, best_d = None, math.inf
    for k in sorted(p.master | set(p.bands)):
        ds = BRepExtrema_DistShapeShape(v, p.faces[k])
        if ds.IsDone() and ds.NbSolution() > 0 and float(ds.Value()) < best_d:
            best, best_d = k, float(ds.Value())
    return best if best is not None and best_d <= tol else None


def set_aside(p: Plan, hung: set[int]) -> list[int]:
    """MIDMESH-9: master faces the mesher hung on (beside their neighbours: each meshes alone) give their place on the
    skin to their partners, once and for all (a hung face is never put back), when swap_to_partner() says so; the
    junctions are bridged again (the swap is a step of one wall across: MIDMESH-5's bridges join it). Returns the
    faces swapped; the others stay (the mesher leaves them out, said)."""
    p.hung |= set(hung)
    swapped = []
    for k in sorted(hung):
        if k not in p.master or k >= p.n0:
            continue
        ps = p.partners.get(k, set())
        clean = not (ps & p.hung) and all(
            p.partners.get(o, set()) <= (p.hung | (set(p.partners) - p.master)) for o in ps)
        if swap_to_partner(SwapFacts(master_meshes=False, partner_meshes=bool(ps), partner_alone=clean)):
            p.master.discard(k)
            p.master |= ps
            swapped.append(k)
    if swapped:
        del p.faces[p.n0:]
        del p.areas[p.n0:]
        p.bands, p.bridges = {}, 0
        p.counts.pop("bridges", None)
        _junctions(p, p.nb, p.step)
        p.counts["hung_swapped"] = p.counts.get("hung_swapped", 0) + len(swapped)
        p.notes.append(f"{len(swapped)} master face(s) hung the mesher beside their neighbours: meshed from the wall's "
                       "other side (MIDMESH-9)")
    return swapped


def plan(shape, *, mm_per_unit: float, meshes=None) -> Plan:
    """MIDMESH-1/2/7 for a part (a solid or loose skins): pairs, the master side, rims and faces left out."""
    from meshpipeline.cad import two_skins as ts

    mm = float(mm_per_unit)
    faces = _faces(shape)
    got = ts.detect(faces, mm_per_unit=mm)
    t = float(got.thickness_mm or 0.0)
    areas = [_area(f) for f in faces]
    pairs = [(p.a, p.b, float(p.thickness_mm)) for p in got.pairs]
    notes: list[str] = []
    turned = _turning_faces(faces, pairs)
    if turned:
        # MIDMESH-5: a fillet at a junction reads a wall across it both ways (down to the plate's far side near one
        # end, across the rib near the other): it is no side of one wall but the junction's corner
        before = {k for q in pairs for k in q[:2]}
        pairs = [q for q in pairs if q[0] not in turned and q[1] not in turned]
        got.edges = sorted(set(got.edges) | (before - {k for q in pairs for k in q[:2]}))
        notes.append(f"{len(turned)} face(s) read a wall both ways (fillets at junctions): junction corners (MIDMESH-5)")
    if not pairs or t <= 0:
        return Plan(faces=faces, mm=mm, t_med=t, pairs=[], partners={}, master=set(), rims=set(got.edges),
                    left=set(range(len(faces))), adjacency={}, areas=areas,
                    notes=[f"no wall pairs: {got.why}"])
    step = SAMPLE_WALLS * t / mm
    adj = adjacency(faces, step, ADJ_WALLS * t / mm)
    thick = _thick_pairs(faces, pairs, mm, t, adj)
    if thick:
        before = {k for q in pairs for k in q[:2]}
        pairs = [q for q in pairs if q not in thick]
        lost = before - {k for q in pairs for k in q[:2]}
        got.left = sorted(set(got.left) | lost)
        notes.append(f"{len(thick)} wall pair(s) are thicker than they are wide and joined to no other wall (blocks, "
                     f"bosses): {len(lost)} face(s) left out of the shell (MIDMESH-7)")
    if not pairs:
        return Plan(faces=faces, mm=mm, t_med=t, pairs=[], partners={}, master=set(), rims=set(got.edges),
                    left=set(range(len(faces))), adjacency={}, areas=areas, notes=notes)
    partners: dict[int, set[int]] = {}
    for a, b, _t in pairs:
        partners.setdefault(a, set()).add(b)
        partners.setdefault(b, set()).add(a)
    paired = set(partners)
    unpaired_narrow = set(got.edges) | set(got.slivers)
    links: list[tuple[int, int, float]] = []
    nb: dict[int, dict[int, float]] = {}
    for (i, j), ln in adj.items():
        nb.setdefault(i, {})[j] = ln
        nb.setdefault(j, {})[i] = ln
        if i in paired and j in paired and j not in partners.get(i, set()):
            links.append((i, j, ln))
    # MIDMESH-1: through one narrow unpaired face (a fillet at a T, a chamfer)
    for u in sorted(unpaired_narrow):
        around = sorted(k for k in nb.get(u, {}) if k in paired)
        for x, i in enumerate(around):
            for j in around[x + 1:]:
                if j in partners.get(i, set()) or (min(i, j), max(i, j)) in adj:
                    continue
                links.append((i, j, BRIDGE_WEIGHT * min(nb[u][i], nb[u][j])))
    master, counts = choose_sides(len(faces), [(a, b) for a, b, _ in pairs], links, areas)
    if meshes is not None:
        _swap_unmeshable(faces, master, partners, lambda fs, ids: meshes(fs, ids, t), notes, counts)
    p_ = Plan(faces=faces, mm=mm, t_med=t, pairs=pairs, partners=partners, master=master, rims=unpaired_narrow,
              left=set(got.left), adjacency=adj, areas=areas, counts=counts, notes=notes, nb=nb, step=step,
              n0=len(faces))
    _junctions(p_, nb, step)
    p_.solid = shape if _solids(shape) else None
    if got.left:
        notes.append(f"{len(got.left)} face(s) are no side of a thin wall (thick regions or faces with no other side): "
                     "left out of the shell (MIDMESH-7)")
    if counts.get("pairs_refused"):
        notes.append(f"{counts['pairs_refused']} wall pair(s) contradicted the others (three faces paired round): "
                     "read as the sides allow")
    return p_


def _walls(p: Plan) -> dict[int, int]:
    """Each paired face's wall: the faces joined by pairs (a plate's bottom and the top pieces either side of a rib)."""
    uf = Parity(len(p.faces))
    for a, b, _t in p.pairs:
        uf.link(a, b, 1)
    return {k: uf.find(k)[0] for k in p.partners}


def _edges_of(face) -> list:
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out = []
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        out.append(TopoDS.Edge_s(ex.Current()))
        ex.Next()
    return out


def _edge_samples(edge, k: int = 9) -> np.ndarray:
    """k points along an edge in its own (oriented) direction."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_REVERSED

    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    us = [a + (b - a) * i / (k - 1) for i in range(k)]
    if edge.Orientation() == TopAbs_REVERSED:
        us = us[::-1]
    return np.array([[c.Value(u).X(), c.Value(u).Y(), c.Value(u).Z()] for u in us])


def _normal_at(face, x: np.ndarray) -> np.ndarray | None:
    """A face's unit surface normal at the foot of point x (sign not read), or None."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt

    try:
        pj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, x)), BRep_Tool.Surface_s(face))
        if pj.NbPoints() < 1:
            return None
        u, v = pj.LowerDistanceParameters()
        pr = BRepLProp_SLProps(BRepAdaptor_Surface(face, False), u, v, 1, 1e-9)
        if not pr.IsNormalDefined():
            return None
        n = np.array(pr.Normal().Coord())
        ln = float(np.linalg.norm(n))
        return n / ln if ln > 0 else None
    except Exception:  # noqa: BLE001 - no normal there
        return None


def bridge_face(e, e2):
    """MIDMESH-5: the ruled face between two edges across a wall (the wall's section where it runs into a junction),
    its rulings joining like ends; None when it cannot be made or comes out twisted."""
    from OCP.BRepFill import BRepFill
    from OCP.TopoDS import TopoDS

    pa, pb = _edge_samples(e), _edge_samples(e2)
    same = float(np.linalg.norm(pa - pb, axis=1).mean())
    flip = float(np.linalg.norm(pa - pb[::-1], axis=1).mean())
    expect = float(np.linalg.norm(pa[1:] - pa[:-1], axis=1).sum()) * min(same, flip)
    best = None
    for cand in ((e2, e2.Reversed()) if same <= flip else (e2.Reversed(), e2)):
        try:
            f = BRepFill.Face_s(e, TopoDS.Edge_s(cand))
        except Exception:  # noqa: BLE001, S112 - the other way round is tried
            continue
        a = _area(f)
        if a > 0 and (expect <= 0 or a <= 1.6 * expect):
            return f
        if best is None:
            best = f
    return None


def _junctions(p: Plan, nb: dict[int, dict[int, float]], step: float) -> None:
    """MIDMESH-5: the bands (unpaired narrow faces between walls) and the bridges (a wall's section where its slave face
    runs into a junction, ruled across to its master partner's edge) that make the skin one surface wherever the walls
    are one; each with the master faces it joins (its anchors)."""
    from scipy.spatial import cKDTree

    p.walls = _walls(p)
    wall = p.walls
    n0 = len(p.faces)
    slave = set(p.partners) - p.master

    def master_of(k: int) -> set[int]:
        if k in p.master:
            return {k}
        if k in slave:
            return {m for m in p.partners.get(k, set()) if m in p.master}
        return set()

    bands: dict[int, set[int]] = {}
    for u in sorted(p.rims):
        share: dict[int, float] = {}
        total = 0.0
        for k, ln in nb.get(u, {}).items():
            total += ln
            if k in wall:
                share[wall[k]] = share.get(wall[k], 0.0) + ln
        if total <= 0:
            continue
        touched = set(nb.get(u, {}))
        facts = EndFacts(wall_shares=tuple(sorted((ln / total for ln in share.values()), reverse=True)),
                         meets_both_sides=any(p.partners.get(k, set()) & touched for k in touched))
        if wall_end_kind(facts) == "junction":
            anchors = set().union(*(master_of(k) for k in nb.get(u, {}) if k in wall))
            if anchors:
                bands[u] = anchors
    # bands joined only to slave faces and other bands with no master face are not on the skin
    keep = {u for u, a in bands.items() if any(k in p.master for k in nb.get(u, {}))}
    grew = True
    while grew:
        grew = False
        for u in bands:
            if u not in keep and any(k in keep for k in nb.get(u, {})):
                keep.add(u)
                grew = True
    bands = {u: bands[u] for u in sorted(keep)}
    # the bridges: a slave face's edge that runs along a skin face of another wall (a master face or a band)
    skin_pts, skin_lab = [], []
    for k in sorted(p.master | set(bands)):
        pts = boundary_points(p.faces[k], step)
        skin_pts.append(pts)
        skin_lab.append(np.full(len(pts), k))
    if not skin_pts:
        p.bands = bands
        return
    allp = np.concatenate(skin_pts)
    alll = np.concatenate(skin_lab)
    tree = cKDTree(allp)
    reach = ADJ_WALLS * p.t_med / p.mm
    made = 0
    made_at: list[np.ndarray] = []
    for g in sorted(slave):
        own = wall[g]
        for e in _edges_of(p.faces[g]):
            try:
                pe = _edge_samples(e)
            except Exception:  # noqa: BLE001, S112 - an edge without a curve is no junction
                continue
            d, i = tree.query(pe)
            if float(np.max(d)) > reach:
                continue
            labs = {int(alll[j]) for j in i}
            # (MIDMESH-9: a master face of the same wall beside a slave face - the wall's sides swap there, as after a
            # face the mesher hung on gave its place to its partner - is a step of one wall across: bridged too)
            mine = p.partners.get(g, set())
            if not any((k in bands) or (k in p.master and (wall.get(k) != own or k not in mine)) for k in labs):
                continue
            # the partner master's edge across the wall
            cands: list[tuple[int, object]] = []
            gaps: list[float] = []
            for h in sorted(p.partners.get(g, set()) & p.master):
                t_gh = next((t for a, b, t in p.pairs if {a, b} == {g, h}), p.t_med) / p.mm
                for e2 in _edges_of(p.faces[h]):
                    try:
                        q = _edge_samples(e2)
                    except Exception:  # noqa: BLE001, S112
                        continue
                    dd = min(float(np.linalg.norm(pe - q, axis=1).mean()), float(np.linalg.norm(pe - q[::-1], axis=1).mean()))
                    cands.append((h, e2))
                    gaps.append(dd / t_gh if t_gh > 0 else math.inf)
            pick = bridge_choice(gaps)
            if pick is None:
                continue
            best = (gaps[pick], cands[pick][0], cands[pick][1])
            f = bridge_face(e, best[2])
            if f is None:
                p.notes.append(f"a junction of Face_{g + 1} could not be bridged (MIDMESH-5)")
                continue
            beside = set().union(*(master_of(k) for k in labs)) - {best[1]}
            mid_e = pe[len(pe) // 2]
            n_g = _normal_at(p.faces[best[1]], mid_e)
            ns = [_normal_at(p.faces[m], mid_e) for m in beside]
            if (not (labs & set(bands)) and n_g is not None and all(v is not None for v in ns)
                    and all(same_direction(_turn_deg(n_g, v)) or same_direction(_turn_deg(n_g, -v)) for v in ns)):
                # (MIDMESH-9: a step of one wall across - its sides swap there: the bridge goes onto the partner's
                # mid-surface, where the wall's middle runs on; the faces beside it read no crossing)
                anchors = {best[1]}
            else:
                anchors = {best[1]} | beside
            # (one step of a wall across is met from both its slave faces: it is bridged once)
            mid = _edge_samples(e).mean(axis=0) * 0.5 + _edge_samples(best[2]).mean(axis=0) * 0.5
            if any(float(np.linalg.norm(mid - m_)) <= reach for m_ in made_at):
                continue
            made_at.append(mid)
            p.faces.append(f)
            p.areas.append(_area(f))
            bands[len(p.faces) - 1] = anchors
            made += 1
    p.bands = bands
    p.bridges = made
    if n0 != len(p.faces):
        p.counts["bridges"] = made


def skin(p: Plan):
    """MIDMESH-2/5: the master faces (the part's own faces and edges), the bands and the bridges as one compound."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    b = BRep_Builder()
    c = TopoDS_Compound()
    b.MakeCompound(c)
    for k in sorted(p.master | set(p.bands)):
        b.Add(c, p.faces[k])
    return c


def mid_faces(p: Plan) -> tuple[object, dict]:
    """The mid-surface as CAD faces, for tools that put new nodes on it: each master face offset half its wall toward
    its partner (OCC's simple offset: the face's own surface and edges moved along its normal; exact for an even wall,
    the mean for a tapered one). Bands and bridges (whose middle is a line where walls cross) are not offset; where an
    offset face stops short of the crossing (a T's foot, a fillet band, an L meshed on its inside) MIDMESH-10's strips
    carry it there (junction_strips); where it runs past (an L meshed on its outside) it is left so. Returns (compound,
    {"faces", "skipped": [face ids], "strips"})."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.BRepOffset import BRepOffset_MakeSimpleOffset
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopoDS import TopoDS_Compound

    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    pr = Probes(p)
    made, skipped = 0, []
    side: dict[int, tuple[float, float]] = {}
    for k in sorted(p.master):
        try:
            ts = [t for a_, b_, t in p.pairs if k in (a_, b_)]
            half = 0.5 * float(np.mean(ts)) / p.mm
            ad = BRepAdaptor_Surface(p.faces[k], True)
            u = 0.5 * (ad.FirstUParameter() + ad.LastUParameter())
            v = 0.5 * (ad.FirstVParameter() + ad.LastVParameter())
            props = BRepLProp_SLProps(ad, u, v, 1, 1e-9)
            if not props.IsNormalDefined():
                raise ValueError("no normal")
            n = np.array(props.Normal().Coord())
            if p.faces[k].Orientation() == TopAbs_REVERSED:
                n = -n
            x = np.array(ad.Value(u, v).Coord())
            _d, foot = pr.dist_set(x, p.partners.get(k, set()), surface=True)
            if foot is None:
                raise ValueError("partner not read")
            sign = 1.0 if float(np.dot(np.asarray(foot) - x, n)) > 0 else -1.0
            mk = BRepOffset_MakeSimpleOffset(p.faces[k], sign * half)
            mk.Perform()
            if not mk.IsDone():
                raise ValueError("offset not made")
            b.Add(comp, mk.GetResultShape())
            side[k] = (sign, half)
            made += 1
        except Exception:  # noqa: BLE001, S112 - that face is told, the rest are written
            skipped.append(k)
    strips = junction_strips(p, pr, side) if JUNCTION_STRIPS else []
    for f in strips:
        b.Add(comp, f)
    return comp, {"faces": made, "skipped": skipped, "strips": len(strips)}


#: MIDMESH-10: THE SHEETS MEET AT THE JUNCTION. A master face's offset edge that stops short of where its wall's middle
#: crosses the next wall's (a T's foot, a fillet band, a bridge, an L meshed on its inside) is carried there by a ruled
#: strip from the offset edge to the crossing line (the points the junction nodes move to, _junction_point). A strip
#: narrower than STRIP_MIN of the wall is not made; nor one whose crossing lies over the face itself (an L meshed on its
#: outside: the offset runs past)
JUNCTION_STRIPS = True
STRIP_MIN = 0.05
#: ... each edge read at points STRIP_STEP walls apart (STRIP_PTS_MIN..STRIP_PTS_MAX of them)
STRIP_STEP = 0.5
STRIP_PTS_MIN = 9
STRIP_PTS_MAX = 80


def _points_edge(pts: np.ndarray):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array1OfPnt

    arr = TColgp_Array1OfPnt(1, len(pts))
    for i, q in enumerate(pts, start=1):
        arr.SetValue(i, gp_Pnt(*map(float, q)))
    return BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(arr, 3, 8).Curve()).Edge()


def junction_strips(p: Plan, pr: Probes, side: dict[int, tuple[float, float]]) -> list:
    """MIDMESH-10: the ruled strips carrying offset master faces (`side`: face -> (sign, half-wall) of its offset) to
    the junction crossings: along each band or bridge a master face borders, and along each edge two master faces
    share at a turn (an L's corner)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepFill import BRepFill
    from OCP.GCPnts import GCPnts_AbscissaPoint

    t = p.t_med / p.mm
    reach = ADJ_WALLS * t
    # what each master face meets: (the face beyond, the anchors whose middles cross there)
    meets: dict[int, list[tuple[int, set[int]]]] = {}
    for u, anchors in p.bands.items():
        for a in anchors:
            if a in side:
                meets.setdefault(a, []).append((u, set(anchors)))
    for (i, j) in p.adjacency:
        if i in side and j in side and j not in p.partners.get(i, set()):
            meets.setdefault(i, []).append((j, {i, j}))
            meets.setdefault(j, []).append((i, {i, j}))
    out = []
    for a, beyond in sorted(meets.items()):
        sign, half = side[a]
        for e in _edges_of(p.faces[a]):
            try:
                ln = float(GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(e)))
                k = int(min(STRIP_PTS_MAX, max(STRIP_PTS_MIN, math.ceil(ln / (STRIP_STEP * t)) + 1)))
                s = _edge_samples(e, k)
            except Exception:  # noqa: BLE001, S112 - an edge without a curve
                continue
            for u, anchors in beyond:
                if any(pr[u].near(x)[0] > reach for x in s[:: max(1, k // 5)]):
                    continue
                o, c = [], []
                for x in s:
                    nv = pr[a].normal(None, x)
                    got = _junction_point(pr, x, anchors)
                    if nv is None or got is None:
                        break
                    o.append(x + sign * half * nv)
                    c.append(got[0])
                if len(o) < len(s):
                    continue
                o_, c_ = np.asarray(o), np.asarray(c)
                gap = np.linalg.norm(c_ - o_, axis=1)
                if float(gap.mean()) < STRIP_MIN * t:
                    continue
                if u in side:
                    # (an L's corner: the faces must turn there, and each face carried only toward the crossing)
                    na, nb = pr[a].normal(None, s[k // 2]), pr[u].normal(None, s[k // 2])
                    if na is None or nb is None or same_direction(_turn_deg(na, nb)) or same_direction(
                            _turn_deg(na, -nb)):
                        continue
                # (the crossing lies over the face itself: the offset already runs past it)
                q = c_[k // 2] - sign * half * (pr[a].normal(None, s[k // 2]))
                d_on, _f, uv = pr[a].near(q)
                if uv is not None and d_on <= STRIP_MIN * t:
                    continue
                try:
                    f = BRepFill.Face_s(_points_edge(o_), _points_edge(c_))
                except Exception:  # noqa: BLE001, S112 - that strip is not made
                    continue
                out.append(f)
    return out


# ------------------------------------------------------------------------------------------------ the node move
@dataclass
class Moved:
    xyz: np.ndarray                     # (n, 3) mm, moved
    wall: np.ndarray                    # (n,) mm, the wall at each node (nan where not read)
    r_err: np.ndarray                   # (n,) share of the wall (nan where not read)
    how: list[str]                      # per node: normal / corner / capped / none (on no master face)
    faces_of: list[list[int]]           # per node: the master faces it lies on
    counts: dict = field(default_factory=dict)


class Probes:
    """FaceProbe per face, made when first asked."""

    def __init__(self, p: Plan) -> None:
        self.p = p
        self.step = SAMPLE_WALLS * p.t_med / p.mm
        self.grow = 2.0 * p.t_med / p.mm
        self._got: dict[int, FaceProbe] = {}
        self.lo = np.array([_box(f, self.grow)[0] for f in p.faces])
        self.hi = np.array([_box(f, self.grow)[1] for f in p.faces])

    def __getitem__(self, k: int) -> FaceProbe:
        if k not in self._got:
            self._got[k] = FaceProbe(self.p.faces[k], self.step, self.grow)
        return self._got[k]

    def boxed(self, x: np.ndarray, among: list[int] | set[int]) -> list[int]:
        ks = np.asarray(sorted(among), dtype=int)
        if not len(ks):
            return []
        ok = np.all((x >= self.lo[ks]) & (x <= self.hi[ks]), axis=1)
        return [int(k) for k in ks[ok]]

    def dist_set(self, x: np.ndarray, among: set[int], *, surface: bool = False) -> tuple[float, np.ndarray | None]:
        """The nearest of faces `among` to x: (distance, foot). `surface`: faces within SURF_REACH walls of x are read
        as their surfaces (the wall across a corner is its plane, not the face's nearest edge)."""
        best, foot = math.inf, None
        reach = SURF_REACH * self.p.t_med / self.p.mm
        for k in self.boxed(x, among):
            d, q, _uv = self[k].near(x)
            if surface and d <= reach:
                ds, qs, _uvs = self[k].surf(x)
                if qs is not None and ds <= d:
                    d, q = ds, qs
            if d < best:
                best, foot = d, q
        return best, foot


#: MIDMESH-3: the faces across a wall within SURF_REACH walls of a node are read as surfaces (unbounded)
SURF_REACH = 3.0


def _half(pr: Probes, k: int, x: np.ndarray, uv, n: np.ndarray) -> tuple[np.ndarray, float, float] | None:
    """MIDMESH-3: (inward normal, half-wall, R-error) at x on face k: the normal turned toward the wall's far side and
    the step along it to the point as far from the far side as from x's face (own units; surfaces, not bounded faces)."""
    far = pr.p.partners.get(k, set())
    d0, q = pr.dist_set(x, far, surface=True)
    if q is None or not math.isfinite(d0):
        return None
    if float(np.dot(n, q - x)) < 0:
        n = -n
    s = 0.5 * d0
    for _ in range(EQ_STEPS):
        m = x + n * s
        dB, _q = pr.dist_set(m, far, surface=True)
        dA = pr[k].surf(m)[0]
        if not (math.isfinite(dB) and math.isfinite(dA)):
            break
        s = s + 0.5 * (dB - dA)
    m = x + n * s
    dB, _q = pr.dist_set(m, far, surface=True)
    dA = pr[k].surf(m)[0]
    r = abs(dA - dB) / max(dA + dB, 1e-12) if math.isfinite(dB) and math.isfinite(dA) else math.nan
    return n, s, r


#: MIDMESH-11: the node move in up to MOVE_PROCS forked workers (Linux), MOVE_CHUNK nodes or more each - every node is
#: read alone, so the result is the same; on the air spring the move took 85 s in one process
MOVE_PROCS = 8
MOVE_CHUNK = 1500
#: ... the workers stopped after MOVE_WAIT_S (then the move is made in one process)
MOVE_WAIT_S = 300.0
_MOVE_CTX: list = [None]


def _move_part(span: tuple[int, int]):
    xyz_mm, p, pr = _MOVE_CTX[0]
    return _move_range(xyz_mm, p, pr, span[0], span[1])


def move_nodes(xyz_mm: np.ndarray, p: Plan, pr: Probes | None = None) -> Moved:
    """MIDMESH-3/4: every node of a mesh of the skin moved onto its wall's middle; its wall and R-error. A node on no
    master face (none within ON_WALLS of the wall) stays where it is, counted."""
    import multiprocessing as mp
    import os

    pr = pr or Probes(p)
    n = len(xyz_mm)
    procs = min(MOVE_PROCS, os.cpu_count() or 1, max(1, n // MOVE_CHUNK))
    parts = None
    if procs > 1 and "fork" in mp.get_all_start_methods():
        bounds = np.linspace(0, n, procs * 4 + 1).astype(int)
        spans = [(int(a), int(b)) for a, b in zip(bounds[:-1], bounds[1:], strict=True) if b > a]
        _MOVE_CTX[0] = (xyz_mm, p, pr)
        try:
            with mp.get_context("fork").Pool(procs) as pool:
                parts = pool.map_async(_move_part, spans).get(timeout=MOVE_WAIT_S)
        except Exception:  # noqa: BLE001 - moved here, in one process
            parts = None
        finally:
            _MOVE_CTX[0] = None
    if parts is None:
        parts = [_move_range(xyz_mm, p, pr, 0, n)]
    out = np.concatenate([q[0] for q in parts]) if parts else np.zeros((0, 3))
    wall = np.concatenate([q[1] for q in parts]) if parts else np.zeros(0)
    rerr = np.concatenate([q[2] for q in parts]) if parts else np.zeros(0)
    how = [h for q in parts for h in q[3]]
    faces_of = [f for q in parts for f in q[4]]
    counts = {k: how.count(k) for k in ("normal", "corner", "capped", "junction", "none")}
    return Moved(xyz=out, wall=wall, r_err=rerr, how=how, faces_of=faces_of, counts=counts)


def _move_range(xyz_mm: np.ndarray, p: Plan, pr: Probes, lo: int, hi: int):
    """move_nodes for nodes lo..hi: (xyz, wall, r_err, how, faces_of) of them."""
    mm = p.mm
    on_tol = ON_WALLS * p.t_med / mm
    slack = ON_SLACK * p.t_med / mm
    n = hi - lo
    out = np.array(xyz_mm[lo:hi], dtype=float)
    wall = np.full(n, np.nan)
    rerr = np.full(n, np.nan)
    how: list[str] = []
    faces_of: list[list[int]] = []
    masters = sorted(p.master | set(p.bands))
    xyz_mm = xyz_mm[lo:hi]
    for i in range(n):
        x = xyz_mm[i] / mm
        near = []
        for k in pr.boxed(x, masters):
            d, _q, uv = pr[k].near(x)
            if d <= on_tol:
                near.append((d, k, uv))
        if not near:
            how.append("none")
            faces_of.append([])
            continue
        dmin = min(d for d, _k, _uv in near)
        on_all = [(k, uv) for d, k, uv in near if d <= dmin + slack]
        band = [k for k, _uv in on_all if k in p.bands]
        if band:
            # MIDMESH-5: a node of a band or bridge goes to where the walls it joins cross (their mid-surfaces)
            anchors = set().union(*(p.bands[k] for k in band))
            got = _junction_point(pr, x, anchors)
            faces_of.append(sorted(anchors))
            if got is None:
                how.append("none")
                continue
            out[i] = got[0] * mm
            wall[i] = got[1] * mm
            how.append("junction")
            continue
        on = [(k, uv) for k, uv in on_all]
        normals, halves, rs = [], [], []
        for k, uv in on:
            nv = pr[k].normal(uv, x)
            if nv is None:
                continue
            got = _half(pr, k, x, uv, nv)
            if got is None:
                continue
            normals.append(got[0])
            halves.append(got[1])
            rs.append(got[2])
        faces_of.append([k for k, _uv in on])
        if not normals:
            how.append("none")
            continue
        d, kind = least_norm_move(np.asarray(normals), np.asarray(halves))
        out[i] = (x + d) * mm
        wall[i] = 2.0 * float(np.mean(halves)) * mm
        how.append(kind)
        if kind == "normal":
            rerr[i] = float(np.nanmax(rs)) if rs else math.nan
        else:
            # a corner node: read again at the moved point against each face's own wall
            m = x + d
            worst = 0.0
            for k, _uv in on:
                dA = pr[k].surf(m)[0]
                dB, _qb = pr.dist_set(m, p.partners.get(k, set()), surface=True)
                if math.isfinite(dB):
                    worst = max(worst, abs(dA - dB) / max(dA + dB, 1e-12))
            rerr[i] = worst
    return out, wall, rerr, how, faces_of


def _junction_point(pr: Probes, x: np.ndarray, anchors: set[int]) -> tuple[np.ndarray, float] | None:
    """MIDMESH-5: (point, mean wall) where the mid-surfaces of the anchor faces' walls cross nearest x (own units):
    each anchor's surface read at x's foot (unbounded), its mid-plane half a wall in; the least-norm move onto all of
    them (one plane per wall direction)."""
    p = pr.p
    rows: list[tuple[np.ndarray, float, float]] = []      # (unit normal, offset along it, half-wall)
    for k in sorted(anchors):
        _d, foot, uv = pr[k].surf(x)
        if foot is None:
            continue
        nv = pr[k].normal(uv, foot)
        if nv is None:
            continue
        got = _half(pr, k, foot, uv, nv)
        if got is None:
            continue
        n_in, s, _r = got
        rows.append((n_in, float(np.dot(n_in, foot + n_in * s - x)), s))
    if not rows:
        return None
    # one row per direction (two pieces of one plate either side of a rib are one plane)
    keep: list[tuple[np.ndarray, float, float]] = []
    for r in rows:
        if not any(same_direction(_turn_deg(r[0], q[0])) for q in keep):
            keep.append(r)
    N = np.array([r[0] for r in keep])
    h = np.array([r[1] for r in keep])
    G = N @ N.T + 1e-9 * np.eye(len(N))
    try:
        d = N.T @ np.linalg.solve(G, h)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(d)) or float(np.linalg.norm(d)) > 4.0 * max(r[2] for r in rows) + 2.0 * p.t_med / p.mm:
        return None
    return x + d, 2.0 * float(np.mean([r[2] for r in keep]))


def merge_close(xyz: np.ndarray, elements: list[np.ndarray], among: np.ndarray, tol: float
                ) -> tuple[np.ndarray, list[np.ndarray], np.ndarray, list[int]]:
    """MIDMESH-5: nodes `among` (bool per node) within `tol` of each other made one (the lowest index kept, at their
    mean); elements left with repeated corners lose them (a quad with three distinct corners is a triangle, fewer is
    dropped). Returns (xyz, elements, old -> new node index, the kept elements' old indices)."""
    from scipy.spatial import cKDTree

    n = len(xyz)
    rep = np.arange(n)
    idx = np.flatnonzero(among)
    if len(idx) > 1:
        tree = cKDTree(xyz[idx])
        for a, b in sorted(tree.query_pairs(tol)):
            ia, ib = int(idx[a]), int(idx[b])
            ra, rb = ia, ib
            while rep[ra] != ra:
                ra = int(rep[ra])
            while rep[rb] != rb:
                rb = int(rep[rb])
            if ra != rb:
                rep[max(ra, rb)] = min(ra, rb)
        for i in range(n):
            r = i
            while rep[r] != r:
                r = int(rep[r])
            rep[i] = r
    pos = np.array(xyz, dtype=float)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        if rep[i] != i:
            groups.setdefault(int(rep[i]), [int(rep[i])]).append(i)
    for r, g in groups.items():
        pos[r] = xyz[g].mean(axis=0)
    used = sorted({int(rep[v]) for e in elements for v in e})
    new_of = -np.ones(n, dtype=int)
    new_of[used] = np.arange(len(used))
    out, kept = [], []
    for k, e in enumerate(elements):
        ids = [int(rep[int(v)]) for v in e]
        uniq = []
        for v in ids:
            if v not in uniq:
                uniq.append(v)
        if len(uniq) < 3:
            continue
        out.append(np.array([new_of[v] for v in uniq]))
        kept.append(k)
    old_to_new = new_of[rep]
    return pos[used], out, old_to_new, kept


# ------------------------------------------------------------------------------------------------ checks
def pieces(n_nodes: int, elements: list[np.ndarray]) -> int:
    """How many connected pieces (elements joined through shared nodes)."""
    parent = list(range(n_nodes))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    used = set()
    for e in elements:
        e = [int(v) for v in e]
        used.update(e)
        for v in e[1:]:
            ra, rb = root(e[0]), root(v)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return len({root(v) for v in used})


def free_edges(elements: list[np.ndarray]) -> list[tuple[int, int]]:
    count: dict[tuple[int, int], int] = {}
    for e in elements:
        k = len(e)
        for j in range(k):
            a, b = int(e[j]), int(e[(j + 1) % k])
            key = (min(a, b), max(a, b))
            count[key] = count.get(key, 0) + 1
    return sorted(k for k, c in count.items() if c == 1)


def rim_kind(p: Plan, pr: Probes, x_skin: np.ndarray) -> str:
    """For a free edge's midpoint on the skin (own units): "rim" when the face beyond it is a rim of the same wall
    (it meets the master face's own far side: a plate edge, a hole bore), "junction" when the wall goes on there (a
    slave face of another wall, or a fillet into one), "open" when no face is there (a gap of the skin)."""
    tol = ON_WALLS * p.t_med / p.mm
    others = (set(range(len(p.faces))) - p.master)
    best_k, best_d = None, math.inf
    for k in pr.boxed(x_skin, others):
        d, _q, _ = pr[k].near(x_skin)
        if d < best_d:
            best_k, best_d = k, d
    if best_k is None or best_d > tol:
        return "open"
    if best_k in p.bands:
        return "junction"
    near_master = [m for m in pr.boxed(x_skin, p.master) if pr[m].near(x_skin)[0] <= tol]
    far = set().union(*(p.partners.get(m, set()) for m in near_master)) if near_master else set()
    if best_k in p.rims or best_k in p.left:
        beyond = {j for (i, j) in p.adjacency if i == best_k} | {i for (i, j) in p.adjacency if j == best_k}
        return "rim" if beyond & far else "junction"
    return "junction"


def _solids(shape) -> list:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out = []
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        out.append(TopoDS.Solid_s(ex.Current()))
        ex.Next()
    return out


def _in_solids(solids: list, x: np.ndarray, tol: float) -> bool:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON

    for s in solids:
        c = BRepClass3d_SolidClassifier(s, gp_Pnt(float(x[0]), float(x[1]), float(x[2])), tol)
        if c.State() in (TopAbs_IN, TopAbs_ON):
            return True
    return False


def hole_loops(p: Plan) -> list[np.ndarray]:
    """The master faces' inner loops whose faces beyond are rims of their own wall (true holes), each as points
    (own units)."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out = []
    step = SAMPLE_WALLS * p.t_med / p.mm
    for k in sorted(p.master):
        f = p.faces[k]
        outer = BRepTools.OuterWire_s(f)
        ex = TopExp_Explorer(f, TopAbs_WIRE)
        while ex.More():
            w = TopoDS.Wire_s(ex.Current())
            if not w.IsSame(outer):
                pts = boundary_points(w, step)
                if len(pts):
                    out.append(pts)
            ex.Next()
    return out


def checks(skin_xyz_mm: np.ndarray, moved: Moved, elements: list[np.ndarray], p: Plan,
           pr: Probes | None = None, *, size_mm: float) -> dict:
    """MIDMESH-6 on the moved mesh: R-error, pieces, free edges by kind, holes kept, elements outside the metal."""
    pr = pr or Probes(p)
    mm = p.mm
    r = moved.r_err[np.isfinite(moved.r_err)]
    fe = free_edges(elements)
    kinds: dict[str, int] = {"rim": 0, "junction": 0, "open": 0}
    seen: dict[int, str] = {}
    for a, b in fe:
        ka = seen.setdefault(a, rim_kind(p, pr, skin_xyz_mm[a] / mm))
        kb = seen.setdefault(b, rim_kind(p, pr, skin_xyz_mm[b] / mm))
        kinds["rim" if ka == kb == "rim" else "junction" if "junction" in (ka, kb) else "open"] += 1
    # holes: every CAD hole loop met by free-edge nodes of the skin mesh all round
    free_nodes = sorted({v for e in fe for v in e})
    holes = [h for h in hole_loops(p) if rim_kind(p, pr, h[len(h) // 2]) == "rim"]
    kept = 0
    if holes and free_nodes:
        from scipy.spatial import cKDTree

        tree = cKDTree(skin_xyz_mm[free_nodes] / mm)
        for h in holes:
            d, _i = tree.query(h)
            if float(np.max(d)) <= max(size_mm, p.t_med) / mm:
                kept += 1
    # outside the metal: an element whose centre lies farther from the faces of its wall than the wall
    outside = 0
    solids = _solids(p.solid) if p.solid is not None else []
    for e in elements:
        c = moved.xyz[np.asarray(e)].mean(axis=0) / mm
        if solids:
            # a solid part: the element's centre must lie in the metal
            if not _in_solids(solids, c, 1e-3 * p.t_med / mm):
                outside += 1
            continue
        fs = set().union(*(set(moved.faces_of[int(v)]) for v in e)) & p.master
        if not fs:
            continue
        dA, _q = pr.dist_set(c, fs, surface=True)
        far = set().union(*(p.partners.get(k, set()) for k in fs))
        dB, _q = pr.dist_set(c, far, surface=True)
        w = np.nanmean(moved.wall[np.asarray(e)]) / mm if np.any(np.isfinite(moved.wall[np.asarray(e)])) else p.t_med / mm
        if math.isfinite(dA) and math.isfinite(dB) and dA + dB > 1.25 * w:
            outside += 1
    return {"r_error_max": round(float(r.max()), 5) if len(r) else None,
            "r_error_p99": round(float(np.percentile(r, 99)), 5) if len(r) else None,
            "r_error_over_1pct": int((r > R_LIMIT).sum()), "nodes_read": int(len(r)), "nodes": int(len(moved.xyz)),
            "nodes_on_no_face": int(moved.counts.get("none", 0)), "corner_nodes": int(moved.counts.get("corner", 0)),
            "pieces": pieces(len(moved.xyz), elements), "free_edges": len(fe), "free_edges_by_kind": kinds,
            "holes": len(holes), "holes_kept": kept, "elements_outside": outside}


__all__ = ["Moved", "Parity", "Plan", "Probes", "RULE", "checks", "choose_sides", "least_norm_move", "move_nodes",
           "plan", "skin"]
