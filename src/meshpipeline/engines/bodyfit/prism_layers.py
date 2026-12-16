# Responsibility: Grow the prism layer stack on a closed wall triangulation ourselves (route P): a direction per wall node visible from every face around it, a height per node from the collision and gap rules, a real stair-step where a node has no such direction or no room, every prism checked as it is built; and hand the tet filler the closed triangle surface it must start from.
# Owns: the layer columns, the prisms, the layered/bare split of the wall, the filler surface (layer top + step sides as triangle pairs + bare wall), and the stitching of prisms and filler cells into one polyMesh.
# Boundaries: pure numpy (vtk only for the gap rays); no mesher runs here. Millimetres in, as the mesh script works; the polyMesh is written in metres.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (route P: build, fill with gmsh, stitch), the hex-core band (which starts from the same filler surface: `LayerStack.filler_surface`).
"""ROUTE P: OUR OWN PRISM LAYERS (LAD-cfd-19).

1. DIRECTION. Each wall node grows its stack along the area-weighted normal turned until it points out of every
   face around it by at least VISIBLE_COS (the visibility cone). A node with no such direction (a knife edge
   sharper than the cone allows) gets no layers. Away from sharp edges the direction is smoothed over a few rings.
2. HEIGHT. One stack (first height, growth, count) scaled per node: cut where two nodes' directions converge (a
   concave corner, at CONVERGE_SHARE of where the tops would meet), where a ray along the direction meets the wall
   again (a gap, a fin root: GAP_SHARE of the gap, and - LAD-cfd-26, THE SLOT - no more than leaves the filler a core
   of SLOT_CORE x the wall edge between the two tops, never under SLOT_FLOOR of the gap - a thin stack, not a bare
   wall; the floor of a grounded body counts as a wall with no stack), and where a layer-top triangle would fold; then no node more
   than NEIGHBOUR_RATIO times its layered neighbour's height. A node under MIN_SCALE gets no layers.
   Then two shape rules, each a lower height rather than a bare wall: the top layer no taller than FLAT_TOP of the
   width of the smallest wall face at the node (a taller cell is not a layer cell - the layer census reads it so -
   and it is the stretched cell the filler then has to meet), and every layer-top triangle within TOP_SHAPE_AREA of
   its wall triangle's area with its smallest angle at least TOP_SHAPE_ANGLE of the wall triangle's (on a sharp
   convex edge the tops fan out, in a concave corner they crowd: the stack there is lowered, TOP_SHAPE_CUT a pass).
3. TAPER AND COLLAPSE. A wall triangle carries layer cells when any of its nodes has a stack; a node with none is a
   collapsed column (every level is the wall node itself), so the triangle's cells are pyramids or tetrahedra that
   fan down to it, and the layer top comes down to the wall without a cliff (STEP_FOOT keeps that slope gentle).
   Such a triangle's levels are one cell, wall to top (COLLAPSED_ONE_CELL): a fan cell a level high is flat.
   A stair-step - a wall triangle with no layer cells beside one with them - is left only where a cell could not be
   made sound by lowering its column. Each prism is
   checked as it is built (positive volume on all six corner tetrahedra, its top facing as its base, its top's area
   in a sane band); a triangle with a failing prism becomes bare and the check runs again.
4. THE FILLER SURFACE (`LayerStack.filler_surface`): the layer top over the layered triangles, the step's side quads
   each split into two triangles on the same diagonal the prism uses, and the bare wall - one closed triangle
   surface, facing into the fluid, for a triangle-only filler (gmsh HXT) or the hex-core band.
5. THE STEP IN BANDS. On the step's side the thin low levels would hand the filler needle triangles (a level's
   height against a wall edge's length) and the filler's cells there would be slivers. So the levels are grouped into
   bands (`step_bands`: from the wall up, a band closes once it is STEP_BAND_SHARE of the step's typical edge long),
   the step's side is two triangles per band, and on a triangle at the step each band's prisms are one cell (a
   polyhedron: per-level faces towards its layered neighbours, two triangles towards the filler). The column's points
   inside a band sit on the band's edges as hanging points, in every face that uses that edge.
6. STITCH (`write_polymesh`): prisms (a stepped prism's side is its two triangles: a polyhedron to OpenFOAM), the
   banded step cells and the filler's cells matched face by face into one polyMesh.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-19"
RULE_SLOT = "LAD-cfd-26"
#: THE STACK MEETS ANOTHER BOUNDARY PLANE (build's `meets`; MEET_THROUGH_SHARE's note below)
RULE_MEET = "ENG-15"
VISIBLE_COS = 0.42          # about 65 degrees off a face's normal at most (a column leaning further makes the faces
                            # between its levels too far out of square: lab, 30 Nov, rocket)
SMOOTH_COS = 0.94           # a node whose faces are all within about 20 degrees of each other is smoothed
SMOOTH_PASSES = 3
CONVERGE_SHARE = 0.4
GAP_SHARE = 0.45
NEIGHBOUR_RATIO = 1.5
MIN_SCALE = 0.05
TOP_AREA_BAND = (0.2, 5.0)
TOP_FACING_COS = 0.3
MAX_REPAIRS = 12
UNTANGLE_PASSES = 12
UNTANGLE_CUT = 0.6
STEP_BAND_SHARE = 0.6       # a step band is at least this share of the step's median edge long
FLAT_TOP = 0.45             # the top layer's height against the width (square root of the area) of its wall face
TOP_SHAPE_AREA = (0.5, 2.0)
TOP_SHAPE_ANGLE = 0.6
TOP_SHAPE_CUT = 0.75
TOP_SHAPE_PASSES = 10
STEP_FOOT = 0.15           # a layered node beside a node with no layers: at most this share of the stack (a taper)
PRISM_CUT = 0.75            # a failing prism lowers its column by this before its triangle is made bare
CELL_ANGLE_MAX = 60.0       # degrees: a face between two layer cells this far out of square lowers its columns
CELL_ANGLE_PASSES = 10
CELL_SKEW_MAX = 3.0         # checkMesh calls a face past 4 highly skewed
CELL_ANGLE_OVER_FLAT = 5.0  # degrees the stack's height may add to a face's angle before its columns are lowered
#: the level faces (between two levels of one column) checked too: where a triangle's columns lean far and fan out (a
#: convex edge) its level faces tilt more the higher they stand, so a lower column does square them (00068032: 480
#: prism-prism faces past 70, mid-stack on triangles at a convex edge, columns 55-57 deg off the wall and 17-19 deg
#: apart; checked past 68 deg: 560 -> 35 faces past 70, full stack 81.3 -> 78.1%; past 60: 26 but 74.1%; lab 1 Dec)
LEVEL_FACE_CHECK = True
LEVEL_ANGLE_MAX = 68.0      # degrees: a level face past this (and past its flat angle + CELL_ANGLE_OVER_FLAT)
#: the layer top's slope against the wall at most between two nodes; None = no such limit. OFF: at 0.36 (about 20
#: degrees) the board's rotor went 421 -> 134 faces past 70, but the tail plane (0 -> 3) and the car (0 -> 3) lost
#: their clean meshes and the pick then took route B with far less layer cover (board bfP_3/bfQ_3, 30 Nov)
SLOPE_MAX: float | None = None
#: a triangle with a collapsed corner (a node with no layers) is ONE cell from the wall to its top, not a cell per
#: level: per level its cells are pyramids and tetrahedra a level high and a wall edge long whose faces towards the
#: levels above and below lie almost flat on each other - Fluent's orthogonal quality there is about the level's
#: height over the edge (0.006 at the knife edges of 00045950, the board's worst cell; 400 of its cells under 0.1).
#: One cell over the whole taper has the wall triangle and the top as its faces and stands as high as the taper.
COLLAPSED_ONE_CELL = True
#: LAD-cfd-tmp27, THE STACK ENDS IN A STEP: a wall triangle carries layers only when every corner has a stack; one with
#: a corner of none is bare and its neighbours' stack ends in a step (step_bands) - no cells collapsed onto that corner.
#: The fan cells were the polyhedral conversion's worst (85% of its bad faces touched them: wing, Windsor, 4 Dec).
#: Off: a triangle with any corner's stack carries layers, collapsed onto the bare corner (COLLAPSED_ONE_CELL).
#: OFF, MEASURED WORSE: the only collapsed cells left once the stack wraps round convex curves are at knife edges (the
#: wing's trailing edge, 1.0% of its wall), and a step there hands the filler a fan of slivers onto the edge - the wing
#: went from 0 to 6,433 faces past 70 degrees (worst 84.5; lab, 5 Dec)
STEPPED_ENDS = False
#: LAD-cfd-26, A SLOT (a ray from the node meets the wall again): the filler's core between the two layer tops at least
#: this share of the wall edge there - at GAP_SHARE alone a slot about a cell wide kept a tenth of itself for the
#: filler and its tets were flat (00052596: 14,664 of its 14,829 faces past 70; lab 30 Nov). None = GAP_SHARE only.
SLOT_CORE: float | None = 0.5
SLOT_FLOOR = 0.2            # the stack keeps at least this share of a slot too thin for the full core
#: a switch, OFF: a slot narrower than this share of the wall edge gets no layers, the stack tapering to it. Measured
#: worse than the thin stack: taking the stack off a spot puts crowded taper cells and fill tets on the raw wall beside
#: it (a 0.3 mm slot in 1 mm cells: 24-34 faces past 70 bare, 0 with a 0.1-of-the-gap stack; 00026497 any-layer cover
#: 98.9 -> 95.6%; lab 30 Nov). None = never bare: a thin stack is the rule.
SLOT_BARE: float | None = None
#: LAD-cfd-tmp84, A SHARP EDGE'S LAYERS END BEFORE THE EDGE: where the two walls of an edge meet at a sharp angle (a
#: knife edge the stack wraps round, or a narrow groove the two walls' stacks meet in) the side face between the two
#: walls' layer cells over the edge is skewed by the angle alone - squashed flat it is as skewed, so no lowering
#: squares it (checkMesh, clean bench 6 Dec: a 67-degree groove 12,757 faces up to 6.25; a knife edge about 55
#: degrees 427 faces up to 4.95; 90-degree corners stay under 4). Such an edge's nodes get no layers: the stack tapers
#: down to the edge (STEP_FOOT) and the filler meets the edge, as at a floor contact. Recorded and said with the mesh.
RULE_SHARP_EDGE = "LAD-cfd-tmp84"
SHARP_EDGE_BARE = [True]
SHARP_EDGE_SKEW = 4.0          # the builder's own skewness of a side face over the edge, real and squashed flat
SHARP_EDGE_FLAT_SLACK = 0.5    # ...squashed flat at least SHARP_EDGE_SKEW less this: the angle does it, not the height
SHARP_EDGE_PLACES = 5
SMOOTH_HEIGHT_PASSES = 8  # peaks lowered: no layered node over (1 + SMOOTH_HEIGHT_SLACK) of its neighbours' mean
SMOOTH_HEIGHT_SLACK = 0.15


@dataclass
class LayerStack:
    """The built stack on one closed wall (millimetres)."""
    V: np.ndarray                 # (nv, 3) wall nodes
    T: np.ndarray                 # (nt, 3) wall triangles, facing into the fluid
    D: np.ndarray                 # (nv, 3) unit growth direction per node
    s: np.ndarray                 # (nv,) height scale per node, 0 = no layers
    H: np.ndarray                 # (n + 1,) the stack's level heights, H[0] = 0
    layered: np.ndarray           # (nt,) bool: the triangle carries prisms
    record: dict = field(default_factory=dict)
    bands: np.ndarray | None = None   # level boundaries of the step's bands (0 ... n); None = every level
    #: THE STACK MEETS A PLANE (build's `meets`): per meet {"nodes", "normal", "origin", "loops" (wall-node loops
    #: along the wall's open rim on that plane)}; None = no meet
    meets: list | None = None
    #: CFDREQ-904: the kept-first level heights per scale (profile_table); None = every height scaled by s
    table: np.ndarray | None = None
    #: LAD-cfd-tmp25, LAYERS COUNTED PER SPOT: a column holds the whole asked layers that fit under its scale (each at
    #: its asked height), its levels above them at its top (stepped_heights); False: every height scaled by s
    stepped: bool = False
    #: LAD-cfd-tmp42: lowered columns re-spaced (each its own count and growth, TopProfile); None = as above
    profile: TopProfile | None = None
    #: VER-mark10 built: per node the share of its first layer asked there (a thinner first layer at a mark, graded
    #: back to 1 round it: first_scale_at) - the column re-spaced under the same top and count (respaced); None = none
    first_at: np.ndarray | None = None
    #: CFDREQ-64, LAYERS ON CHOSEN FACES: (nv, 2) per node its group's own first layer (mm) and growth - a column of
    #: count c holds the group's own first c layers (own_heights), so a column lowered by a count at a border keeps the
    #: same levels as its full neighbours (the step cells sit square on them); first 0 = the stack as above
    own: np.ndarray | None = None
    #: CFDREQ-64 amended: the wall edges the neighbour rules (_ratio_limit) run on when the stack tapers to bare faces
    #: by the angle (build's `taper_to`: those faces' edges left out, so STEP_FOOT never ramps the stack there); None =
    #: every wall edge
    ratio_edges: np.ndarray | None = None

    @property
    def varied(self) -> bool:
        """Whether a column may hold fewer levels than the stack (its levels over its count at its top)."""
        return self.stepped or self.profile is not None

    def heights(self, nodes) -> np.ndarray:
        """(len(nodes), n + 1) the level heights of these nodes' columns (mm)."""
        if self.profile is not None:
            out = self.profile.heights(self.s, nodes)
        else:
            s = self.s[np.asarray(nodes, dtype=np.int64)]
            out = stepped_heights(self.H, s) if self.stepped else scaled_heights(self.H, s, self.table)
        if self.own is not None and self.profile is None and self.table is None:
            out = own_heights(self.H, self.s[np.asarray(nodes, dtype=np.int64)], out,
                              self.own[np.asarray(nodes, dtype=np.int64)], self.stepped)
        if self.first_at is not None:
            a = self.first_at[np.asarray(nodes, dtype=np.int64)]
            at = np.flatnonzero(np.abs(a - 1.0) > 1e-9)
            if len(at):
                out = out.copy()
                out[at] = respaced(out[at], a[at])
        return out

    def counts(self) -> np.ndarray:
        """(nv,) the layers each node's column holds: 0 with no column; stepped, the whole asked layers under its scale
        (at least 1); re-spaced (LAD-cfd-tmp42), the column's own count; else the whole stack."""
        if self.profile is not None:
            return self.profile.counts(self.s)
        if not self.stepped:
            return np.where(self.s > 0, self.n, 0).astype(np.int64)
        return stepped_count(self.H, self.s)

    def prism_live(self) -> np.ndarray:
        """(n * m,) per prism of `prisms()`: whether it is a cell - a stepped column's levels above every corner's count
        are no prism (all three corners at their tops)."""
        m = int(self.layered.sum())
        if not self.varied:
            return np.ones(self.n * m, bool)
        k = self.counts()[self.T[self.layered]].max(axis=1)
        return (np.arange(self.n)[:, None] < k[None, :]).reshape(-1)

    def meet_rings(self) -> list[list[np.ndarray]]:
        """Per meet, its rim loops as the TOP points' ids (`points()`): the ring the stack's top leaves in the plane - a
        collapsed column's top is the wall node itself. What is inside the rings is the boundary's own to close."""
        if not self.meets:
            return []
        ids = self.column_ids()
        return [[ids[np.asarray(lp, np.int64), self.n] for lp in m["loops"]] for m in self.meets]

    def meet_points(self) -> list[np.ndarray]:
        """Per meet, every point id of its rim nodes' columns (wall node and levels): the corners of the prism sides
        that lie in the plane (their faces are the plane's boundary, not the wall's)."""
        if not self.meets:
            return []
        ids = self.column_ids()
        return [np.unique(ids[np.asarray(m["nodes"], np.int64)].ravel()) for m in self.meets]

    def band_levels(self) -> np.ndarray:
        return np.arange(self.n + 1) if self.bands is None else np.asarray(self.bands, dtype=np.int64)

    @property
    def n(self) -> int:
        return len(self.H) - 1

    def live_nodes(self) -> np.ndarray:
        """The nodes with a column of their own: in a layered triangle, with a stack."""
        nodes = np.unique(self.T[self.layered].ravel())
        return nodes[self.s[nodes] > 0]

    def column_ids(self) -> np.ndarray:
        """(nv, n + 1) point id of each node's level; level 0 is the wall node itself, and every level of a node with
        no column of its own (a collapsed column) is the wall node too."""
        nv, n = len(self.V), self.n
        ids = np.repeat(np.arange(nv, dtype=np.int64)[:, None], n + 1, axis=1)
        nodes = self.live_nodes()
        cnt = self.counts()[nodes] if self.varied else None
        k = nv
        for lev in range(1, n + 1):
            if cnt is None:
                ids[nodes, lev] = np.arange(k, k + len(nodes))
                k += len(nodes)
                continue
            # LAD-cfd-tmp25: a stepped column's levels above its count are its top point
            up = nodes[cnt >= lev]
            ids[up, lev] = np.arange(k, k + len(up))
            k += len(up)
            rest = nodes[cnt < lev]
            ids[rest, lev] = ids[rest, lev - 1]
        return ids

    def points(self) -> np.ndarray:
        """Every point of the stack: the wall nodes, then each layered node's levels 1..n."""
        ids = self.column_ids()
        P = np.zeros((int(ids.max()) + 1, 3))
        P[: len(self.V)] = self.V
        nodes = self.live_nodes() if self.n else np.zeros(0, dtype=np.int64)
        Hn = self.heights(nodes)
        for lev in range(1, self.n + 1):
            P[ids[nodes, lev]] = self.V[nodes] + self.D[nodes] * Hn[:, lev][:, None]
        return P

    def border_edges(self) -> np.ndarray:
        """(m, 2) directed edges (a, b) of layered triangles, in their winding, whose other triangle is bare."""
        E = np.vstack([self.T[:, [0, 1]], self.T[:, [1, 2]], self.T[:, [2, 0]]])
        tri = np.tile(np.arange(len(self.T)), 3)
        key = np.sort(E, axis=1)
        order = np.lexsort((key[:, 1], key[:, 0]))
        ks, ts, es = key[order], tri[order], E[order]
        i = np.where(np.all(ks[1:] == ks[:-1], axis=1))[0]
        L1, L2 = self.layered[ts[i]], self.layered[ts[i + 1]]
        first = L1 & ~L2
        pick = first | (L2 & ~L1)
        return np.where(first[:, None], es[i], es[i + 1])[pick].astype(np.int64).reshape(-1, 2)

    def _border_per_side(self, border: np.ndarray) -> np.ndarray:
        """(m, 3) bool per layered triangle: its edge (a,b), (b,c), (c,a), as wound, is one of the `border` edges."""
        t = self.T[self.layered]
        nv = np.int64(max(len(self.V), int(self.T.max()) + 1 if len(self.T) else 1))
        bk = np.unique(border[:, 0].astype(np.int64) * nv + border[:, 1])
        out = np.zeros((len(t), 3), bool)
        for j, (x, y) in enumerate(((0, 1), (1, 2), (2, 0))):
            out[:, j] = np.isin(t[:, x].astype(np.int64) * nv + t[:, y], bk)
        return out

    def _owner_of_directed(self, edges: np.ndarray) -> np.ndarray:
        """The layered triangle wound along each directed edge (a, b) (the last such triangle, where two are)."""
        tl = np.where(self.layered)[0]
        t = self.T[tl]
        nv = np.int64(max(len(self.V), int(self.T.max()) + 1 if len(self.T) else 1))
        key = np.concatenate([t[:, 0] * nv + t[:, 1], t[:, 1] * nv + t[:, 2], t[:, 2] * nv + t[:, 0]]).astype(np.int64)
        who = np.concatenate([tl, tl, tl])
        o = np.lexsort((who, key))
        key, who = key[o], who[o]
        last = np.ones(len(key), bool)
        last[:-1] = key[1:] != key[:-1]
        key, who = key[last], who[last]
        q = edges[:, 0].astype(np.int64) * nv + edges[:, 1]
        pos = np.searchsorted(key, q)
        if len(q) and (pos.max() >= len(key) or not np.array_equal(key[pos], q)):
            raise KeyError("a border edge with no layered triangle wound along it")
        return who[pos]

    def filler_surface(self) -> tuple[np.ndarray, np.ndarray]:
        """THE SEAM: (points, triangles) of the closed surface the volume filler starts from, facing into the fluid -
        the layer top over the layered triangles (down to the wall at collapsed columns), each step side quad as two
        triangles on the prism's own diagonal, and the bare wall. Points are the stack's own (`points()`), so a
        filler that keeps them stitches exactly."""
        P, tri, _own = self.filler_surface_owned()
        return P, tri

    def filler_surface_owned(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """`filler_surface` and, per triangle, the wall triangle it stands on."""
        ids = self.column_ids()
        P = self.points()
        n = self.n
        tl = np.where(self.layered)[0]
        tops = ids[self.T[tl]][:, :, n] if n else self.T[tl]
        bt = np.where(~self.layered)[0]
        lv = self.band_levels()
        be = self.border_edges()
        # per border edge, per band: (a0, b0, b1) and (a0, b1, a1); a collapsed column's side is no triangle
        sides = _band_sides(ids, be[:, 0], be[:, 1], lv)
        owners = np.repeat(self._owner_of_directed(be), 2 * (len(lv) - 1))
        ok = _three_distinct(sides)
        tri = np.vstack([tops, sides[ok], self.T[bt]])
        own = np.concatenate([tl, owners[ok], bt])
        return P, tri, own

    def split_sides(self) -> np.ndarray:
        """(m, 3) bool per prism of `prisms()`: its side on edge (a,b), (b,c), (c,a) faces a bare triangle - a step
        side, written as two triangles on the diagonal the filler surface uses."""
        return np.tile(self._border_per_side(self.border_edges()), (self.n, 1))

    def step_cells(self) -> dict:
        """The stack's cells for the stitch, with the step in bands: {prisms (m,6) per level as `prisms()`, cell_of (m,)
        the cell each prism belongs to (a band of a step triangle is one cell), skip (m,3) prism sides written by the
        band instead, extra (k,3) the band's step triangles, extra_cell (k,), hanging {(u, v): [points between]}}."""
        ids = self.column_ids()
        pr = self.prisms()
        t = self.T[self.layered]
        m = len(t)
        n = self.n
        lv = self.band_levels()
        be = self.border_edges()
        per = self._border_per_side(be)
        at_step = per.any(axis=1)
        cell = np.arange(n * m, dtype=np.int64)
        band_of = np.searchsorted(lv, np.arange(n), side="right") - 1
        for k in range(n):
            g = lv[band_of[k]]
            cell[k * m + np.where(at_step)[0]] = g * m + np.where(at_step)[0]
        if COLLAPSED_ONE_CELL:
            # a triangle with a collapsed corner: its column is one cell, wall to top (see COLLAPSED_ONE_CELL)
            fan = np.where((self.s[t] <= 0).any(axis=1))[0]
            for k in range(n):
                cell[k * m + fan] = fan
        live = self.prism_live()
        if not live.all():
            # LAD-cfd-tmp25: a stepped triangle's levels over its corners' counts are no prism - each is numbered as
            # its highest prism's cell (so no cell is left empty) and written by none (`live`)
            top = self.counts()[t].max(axis=1) - 1
            for k in range(1, n):
                over = np.where(top < k)[0]
                cell[k * m + over] = cell[np.maximum(top[over], 0) * m + over]
        _, cell_of = np.unique(cell, return_inverse=True)
        skip = np.tile(per, (n, 1))
        # per step side (triangle by triangle, its edges in turn), per band: the band's two triangles
        jj, ee = np.where(per)
        x = t[jj, ee]
        y = t[jj, (ee + 1) % 3]
        extra = _band_sides(ids, x, y, lv)
        cells = cell_of[lv[:-1][None, :] * m + jj[:, None]] if len(lv) > 1 else np.zeros((len(jj), 0), np.int64)
        extra_cell = np.repeat(cells.reshape(-1), 2)
        ok = _three_distinct(extra)
        hanging: dict = {}
        nodes = np.unique(be.ravel()) if len(be) else np.zeros(0, np.int64)
        nodes = nodes[self.s[nodes] > 0]
        for g, g1 in zip(lv[:-1], lv[1:], strict=True):
            if g1 - g < 2:
                continue
            col = ids[nodes]
            for a0, a1, mid in zip(col[:, g].tolist(), col[:, g1].tolist(), col[:, g + 1:g1].tolist(), strict=True):
                if self.varied:
                    # a stepped column's top repeats over its count: the points strictly between, once each
                    if a0 == a1:
                        continue
                    mid = list(dict.fromkeys(x for x in mid if x != a0 and x != a1))
                    if not mid:
                        continue
                hanging[(a0, a1)] = mid
                hanging[(a1, a0)] = mid[::-1]
        return {"prisms": pr, "cell_of": cell_of.astype(np.int64), "skip": skip,
                "extra": extra[ok], "extra_cell": extra_cell[ok].astype(np.int64), "hanging": hanging,
                "live": None if live.all() else live}

    def prisms(self) -> np.ndarray:
        """(m, 6) prisms (a, b, c bottom; a', b', c' top) of every layered triangle and level."""
        ids = self.column_ids()
        out = []
        for k in range(self.n):
            t = self.T[self.layered]
            out.append(np.hstack([ids[t, k], ids[t, k + 1]]))
        return np.vstack(out) if out else np.zeros((0, 6), dtype=np.int64)


def _band_sides(ids: np.ndarray, a: np.ndarray, b: np.ndarray, lv: np.ndarray) -> np.ndarray:
    """(len(a) * bands * 2, 3) the two triangles (a0, b0, b1), (a0, b1, a1) of each edge (a, b)'s side in each band
    (levels lv[i] .. lv[i + 1]), edge by edge, band by band."""
    a = np.asarray(a, dtype=np.int64)
    b = np.asarray(b, dtype=np.int64)
    g, g1 = lv[:-1], lv[1:]
    a0, b0 = ids[a][:, g], ids[b][:, g]
    a1, b1 = ids[a][:, g1], ids[b][:, g1]
    f = np.stack([np.stack([a0, b0, b1], axis=-1), np.stack([a0, b1, a1], axis=-1)], axis=2)
    return f.reshape(-1, 3).astype(np.int64)


def _three_distinct(f: np.ndarray) -> np.ndarray:
    return (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])


def stack_heights(first: float, growth: float, n: int) -> np.ndarray:
    return np.concatenate([[0.0], np.cumsum(float(first) * float(growth) ** np.arange(int(n)))])


#: CFDREQ-904 (placeholder id), THE FIRST LAYER IS KEPT WHERE THE STACK IS LOWERED. A node whose stack must stand lower
#: than the plan (a concave corner, a gap, a top layer too tall for its wall face) keeps the planned first layer and
#: every layer: the growth comes down until the stack fits, and only a stack lower than the layer count times the first
#: layer is thinned evenly. Scaling the whole column instead thinned the first cell with it: the Windsor body's first
#: cell came out at 0.57 of the one asked (0.52 for 0.90 mm, dev 2 Dec) because its top layer (4.95 mm) was a shade
#: over FLAT_TOP of its 16.5 mm wall cells - so every node was lowered, the first layer most of all.
KEEP_FIRST = True
#: Internal walls (engines/bodyfit/internal_mesh) build with keep_first=False for now: on the lab's 32 mm tee the
#: kept-first route iP missed a check and the run took route iA (full stack 92.6 -> 93.7% but worst non-orthogonality
#: 65.9 -> 66.9), and a rectangular bend's full stack read 97.7 -> 84.2% (lab, 3 Dec) - measured, not yet mended
#: CFDREQ-904 amended, KEPT NO MORE THAN THE WALL TREATMENT NEEDS. Keeping the whole first layer on every lowered column
#: cost the external walls their quality: worst skewness 5.14 -> 7.44 (Windsor on the ground), 5.45 -> 10.27 (kp505),
#: 4.79 -> 5.57 (car with wheels), the whole stack on 88.9 -> 83.5% (car) and 91.9 -> 84.8% (kp505) of the wall - and
#: with the old scaling alone each was as good as the old wall or better (lab, 3 Dec: 5.17, 5.10, 4.66; 96.4, 94.9,
#: 91.5%). A thinner first cell only matters where it leaves the wall treatment: a resolved wall's first cell under the
#: plan is still at y+ under 1, a wall-function one under y+ 30 is in the buffer layer. So a lowered column is scaled as
#: before down to `first_floor` of the plan's first layer (the wall functions' y+ 30 over the plan's y+), and keeps that
#: first layer below it, its growth lowered to fit; a resolved wall is scaled as before (build's first_floor None).
KEEP_FIRST_YPLUS_FLOOR = 30.0
#: CFDREQ-904's keep-first rule on wall-function walls (off: every lowered column scaled whole, as before). OFF: even
#: kept only down to y+ 30 it still cost quality against the old wall (lab, 4 Dec, with the shared-face merge on both):
#: kp505 whole stack 94.9% off vs 89.7% on (old wall 91.9%), saenotch worst skewness 2.34 off vs 2.59 on (old 2.40),
#: Windsor on the ground 2.60 / 96.4% off vs 2.93 / 92.3% on. A first cell built thinner than asked is said on the
#: y+ row with the y+ it gives (cfd_requirements CFDREQ-16/19), so the trade is told, not hidden.
KEEP_FIRST_ON = False
#: the scale grid the kept-first heights are tabled on (interpolated between)
_PROFILE_STEPS = 2048


def first_floor_of(spec: dict) -> float | None:
    """CFDREQ-904 amended: the share of the planned first layer a lowered column keeps - the wall functions' y+ floor
    over the plan's y+ (wall functions only; None: a resolved wall or a plan with no y+, scaled as before)."""
    if not KEEP_FIRST_ON or str(spec.get("layer_treatment") or "") != "functions":
        return None
    yp = float(spec.get("y_plus") or 50.0)
    return float(min(1.0, KEEP_FIRST_YPLUS_FLOOR / yp)) if yp > 0 else None


def profile_table(H: np.ndarray, keep_first: bool | None = None, first_floor: float = 1.0) -> np.ndarray | None:
    """CFDREQ-904: (steps + 1, n + 1) level heights per stack scale s on np.linspace(0, 1, steps + 1) - the stack s x
    the planned height tall; scaled whole (s x every height) while its first layer stays at least `first_floor` of the
    planned one, then that first layer kept and the growth lowered to fit; a stack under n such first layers is n even
    layers. None: the old rule (every height scaled by s), or a stack with no growth to give."""
    H = np.asarray(H, dtype=float)
    n = len(H) - 1
    if not (KEEP_FIRST if keep_first is None else keep_first) or n < 2:
        return None
    ff = float(min(1.0, max(float(first_floor), 1e-6)))
    first, total = ff * float(H[1]), float(H[-1])
    if total <= n * first * (1.0 + 1e-9):
        return None
    S = np.linspace(0.0, 1.0, _PROFILE_STEPS + 1)
    tab = np.zeros((len(S), n + 1))
    lev = np.arange(n + 1, dtype=float)
    g_hi = float((H[2] - H[1]) / max(float(H[1]), 1e-300))
    for i, sv in enumerate(S):
        want = sv * total
        if sv >= ff:
            tab[i] = sv * H
            continue
        if want <= n * first:
            tab[i] = lev * (want / n)
            continue
        lo, hi = 1.0, max(g_hi, 1.0 + 1e-12)
        for _ in range(60):                       # the growth whose n layers from `first` make `want`
            g = 0.5 * (lo + hi)
            tot = first * n if g - 1.0 < 1e-12 else first * (g ** n - 1.0) / (g - 1.0)
            lo, hi = (g, hi) if tot < want else (lo, g)
        g = 0.5 * (lo + hi)
        tab[i] = np.concatenate([[0.0], np.cumsum(first * g ** np.arange(n))])
        tab[i] *= want / max(tab[i][-1], 1e-300)  # exact total (the bisection's last digits)
    tab[-1] = H
    return tab


def scaled_heights(H: np.ndarray, s, table: np.ndarray | None = None) -> np.ndarray:
    """(len(s), n + 1) the level heights of columns at scales `s` (0..1): CFDREQ-904's kept-first table when given,
    else every planned height times s."""
    s = np.clip(np.atleast_1d(np.asarray(s, dtype=float)), 0.0, 1.0)
    H = np.asarray(H, dtype=float)
    if table is None:
        return s[:, None] * H[None, :]
    x = s * (len(table) - 1)
    i = np.minimum(np.floor(x).astype(np.int64), len(table) - 2)
    w = (x - i)[:, None]
    return table[i] * (1.0 - w) + table[i + 1] * w


#: LAD-cfd-tmp25, LAYERS COUNTED PER SPOT (a wrapped wall, `build(stepped=True)`): where a column's room is under the
#: asked stack it keeps the whole asked layers that fit, each at its asked height, and no more - one layer fewer at a
#: time across the wall (STEP_GRADE) - instead of one count for the whole wall (the most layers 90% of the wall held:
#: 1 of 7 on a wrapped hull, every spot) or every height scaled down. A spot whose room is under one asked layer keeps
#: one thinner layer, as before. The column's scale s is then its height over the asked stack's, so every rule that
#: reads s x the stack reads the built column.
RULE_STEPPED = "LAD-cfd-tmp25"
#: no node's count more than this over a neighbour's (a step one layer high at a time)
STEP_GRADE = 1


def stepped_count(H: np.ndarray, s) -> np.ndarray:
    """(len(s),) the layers a stepped column of scale s holds: the whole asked layers under s x the stack (H[k] <= s x
    H[n]), at least 1 where s > 0, 0 where s is 0."""
    H = np.asarray(H, dtype=float)
    s = np.clip(np.atleast_1d(np.asarray(s, dtype=float)), 0.0, 1.0)
    k = np.searchsorted(H, s * float(H[-1]) * (1.0 + 1e-9), side="right") - 1
    return np.where(s > 0, np.clip(k, 1, len(H) - 1), 0).astype(np.int64)


def stepped_heights(H: np.ndarray, s) -> np.ndarray:
    """(len(s), n + 1) the level heights of stepped columns at scales `s`: the whole asked layers under s x the stack
    at their asked heights, the levels above at the column's top; under one asked layer, one layer s x the stack tall."""
    H = np.asarray(H, dtype=float)
    s = np.clip(np.atleast_1d(np.asarray(s, dtype=float)), 0.0, 1.0)
    h = s * float(H[-1])
    k = np.searchsorted(H, h * (1.0 + 1e-9), side="right") - 1
    k = np.clip(k, 0, len(H) - 1)
    out = np.minimum(H[None, :], H[k][:, None])
    thin = (k == 0) & (h > 0)
    if thin.any():
        out[thin, 1:] = h[thin][:, None]
    return out


#: CFDREQ-64 amended, A GROUP'S COLUMN IS ITS OWN STACK CUT AT ITS COUNT (16 Dec): a column lowered by a count (the
#: steps down to a bare face or a group with fewer layers) holds its group's own first c layers. Before, every column
#: was its group's full stack squeezed to the share of the planned column (top_at) and re-spaced to the first layer, so
#: a count-4 column beside a count-5 one stood 0.418 mm against its neighbour's 4th level at 0.464 (F1, 0.1 mm at 1.1
#: under a 1.3 stack): the step's tetrahedra lay flat on tilted prisms, 395 faces past 70 degrees (worst 78.8) on F1's
#: border band, 2 on F3 whose growth is the stack's (local OpenFOAM 11, wing groups case)
RULE_OWN_STACK = "CFDREQ-64"


def own_heights(H: np.ndarray, s: np.ndarray, planned: np.ndarray, own: np.ndarray, stepped: bool) -> np.ndarray:
    """(len(s), n + 1) the level heights of group columns (RULE_OWN_STACK): `planned` the columns' heights from the
    planned stack H at scales `s` (stepped_heights / scaled_heights), `own` (len(s), 2) each column's group first layer
    (mm, 0 = none: kept as planned) and growth. A stepped column of count c holds the group's own levels 0..c, its
    levels above at its top; a scaled one (not stepped) the group's whole stack at its scale. Never above the planned
    column's top (a taller own stack is scaled under it); a stepped column thinner than one planned layer is kept."""
    out = np.asarray(planned, dtype=float).copy()
    own = np.asarray(own, dtype=float).reshape(-1, 2)
    s = np.clip(np.atleast_1d(np.asarray(s, dtype=float)), 0.0, 1.0)
    H = np.asarray(H, dtype=float)
    n = len(H) - 1
    if not len(out) or n < 1:
        return out
    tot = float(H[-1])
    live = (own[:, 0] > 0) & (s > 0)
    if stepped:
        live &= s * tot >= H[1] * (1.0 - 1e-9)         # a thin one-layer column stays as planned
        c = stepped_count(H, s)
    else:
        c = np.full(len(s), n, dtype=np.int64)
    rows = np.flatnonzero(live)
    if not len(rows):
        return out
    f, g = own[rows, 0], np.maximum(own[rows, 1], 1.0)
    j = np.minimum(np.arange(n + 1)[None, :], c[rows][:, None])
    gm = g - 1.0
    safe = np.where(np.abs(gm) > 1e-12, gm, 1.0)
    lev = np.where(np.abs(gm)[:, None] > 1e-12, f[:, None] * (g[:, None] ** j - 1.0) / safe[:, None],
                   f[:, None] * j)
    if not stepped:
        lev = lev * s[rows][:, None]
    cap = out[rows, -1]
    over = lev[:, -1] > cap * (1.0 + 1e-9)
    if over.any():
        lev[over] = lev[over] * (cap[over] / np.maximum(lev[over, -1], 1e-300))[:, None]
    out[rows] = lev
    return out


def wall_distance(V: np.ndarray, E: np.ndarray, sources: np.ndarray) -> np.ndarray:
    """(nv,) each wall node's distance along the wall's edges (mm) to the nearest of `sources` (bool per node); inf
    where none is reached, 0 at a source."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    src = np.flatnonzero(np.asarray(sources, dtype=bool))
    nv = len(V)
    if not len(src) or not len(E):
        return np.full(nv, np.inf)
    w = np.maximum(np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1), 1e-12)
    G = coo_matrix((np.r_[w, w], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nv, nv)).tocsr()
    return np.asarray(dijkstra(G, directed=False, indices=src, min_only=True), dtype=float)


def stepped_snap(H: np.ndarray, s: np.ndarray, E: np.ndarray | None = None) -> np.ndarray:
    """LAD-cfd-tmp25: scales lowered to their whole layers (s x the stack = the column built), then counts graded so no
    node holds more than STEP_GRADE layers over a neighbour's - lowering only."""
    H = np.asarray(H, dtype=float)
    s = np.asarray(s, dtype=float).copy()
    tot = max(float(H[-1]), 1e-300)
    k = stepped_count(H, s)
    whole = (s > 0) & (s * tot >= H[1] * (1.0 - 1e-9))
    s[whole] = H[k[whole]] / tot
    if E is None or not len(E):
        return s
    for _ in range(len(H) + 2):
        a, b = k[E[:, 0]], k[E[:, 1]]
        new = k.copy()
        both = (a > 0) & (b > 0)
        np.minimum.at(new, E[both, 0], b[both] + STEP_GRADE)
        np.minimum.at(new, E[both, 1], a[both] + STEP_GRADE)
        if np.array_equal(new, k):
            break
        down = new < k
        s[down] = np.minimum(s[down], H[new[down]] / tot)
        k = new
    return s


def scale_for_top(H: np.ndarray, top, table: np.ndarray | None = None, stepped: bool = False) -> np.ndarray:
    """The largest stack scale (0..1) per entry whose top layer is at most `top` (mm): FLAT_TOP's bound. `stepped`
    (LAD-cfd-tmp25): the whole asked layers whose top layer (first x growth^(k-1)) is at most `top`; under one, one
    layer `top` tall."""
    top = np.atleast_1d(np.asarray(top, dtype=float))
    H = np.asarray(H, dtype=float)
    if stepped:
        tot = max(float(H[-1]), 1e-300)
        dl = np.maximum.accumulate(np.diff(H))         # the tallest of the first k asked layers
        k = np.searchsorted(dl, top * (1.0 + 1e-9), side="right")     # layers whose own height fits
        return np.where(k >= 1, H[np.clip(k, 0, len(H) - 1)] / tot, np.maximum(top, 0.0) / tot).clip(0.0, 1.0)
    if table is None:
        return np.minimum(1.0, top / max(float(H[-1] - H[-2]), 1e-300))
    tops = table[:, -1] - table[:, -2]            # rises with the scale
    S = np.linspace(0.0, 1.0, len(table))
    return np.minimum(1.0, np.interp(top, tops, S, left=0.0, right=1.0))


#: LAD-cfd-tmp42, A LOWERED COLUMN IS RE-SPACED, NOT SQUASHED (a switch: bodyfit_mesh.TOP_PROFILE_ON). Where the room
#: rules lower a column, its layers were the planned ones scaled down whole (or, kept-first, the first kept and the
#: rest squashed): the top layer came out a small share of the face it stands on (a tenth of it and less on a
#: bluff body), and the band's first cells over it, sized by those faces, made a jump of 3-12. Now a
#: lowered column keeps the planned first height and its layers are re-spaced so the last one lands near TOP_REL of
#: its face's width (node_width), never taller than the room. A count the USER typed is kept: only the growth is
#: re-grown (down to an even stack; where even that leaves the top under TOP_THIN_SAID of the aim, the place is said).
#: A count the plan chose is free: each lowered column takes the count and growth (within TOP_GROWTH) whose top is
#: nearest the aim while the stack fills its room, never a first layer over the planned one; counts step one layer at
#: a time between neighbours (STEP_GRADE, lowering only), and the result says where and how many. A column the room
#: does not lower keeps the planned stack exactly
RULE_TOP_PROFILE = "LAD-cfd-tmp42"
TOP_REL = 0.4
TOP_GROWTH = (1.05, 1.3)
TOP_THIN_SAID = 0.5
_TOP_GRID = 4096


def geo_sums(k: int, g) -> np.ndarray:
    """sum of g^i for i < k: the height of k layers of growth g over a first layer of 1."""
    g = np.asarray(g, dtype=float)
    out = np.zeros_like(g)
    p = np.ones_like(g)
    for _ in range(int(k)):
        out = out + p
        p = p * g
    return out


class TopProfile:
    """LAD-cfd-tmp42: per column (count, first height, growth) from its scale, recomputed whenever the scales change
    (the stack's repairs lower them). `width` (nv,): the face width each column's top is aimed against (mm); `E`: the
    wall's edges, for the one-layer steps between neighbours; `typed`: the user typed the count (kept)."""

    def __init__(self, H: np.ndarray, width: np.ndarray, E: np.ndarray, typed: bool,
                 growth_band: tuple[float, float] = TOP_GROWTH, aim: float = TOP_REL):
        H = np.asarray(H, dtype=float)
        self.H = H
        self.n = len(H) - 1
        self.h1 = float(H[1]) if self.n else 0.0
        self.g0 = float((H[2] - H[1]) / H[1]) if self.n >= 2 and H[1] > 0 else 1.0
        self.g_lo = float(growth_band[0])
        self.g_hi = max(float(growth_band[1]), self.g0)
        w = np.asarray(width, dtype=float)
        self.aim = float(aim) * np.where(np.isfinite(w), w, 1e300)
        self.E = np.asarray(E, dtype=np.int64).reshape(-1, 2)
        self.typed = bool(typed)
        self.grid = np.linspace(1.0, self.g_hi, _TOP_GRID)
        self.sums = [np.zeros(0)] + [geo_sums(k, self.grid) for k in range(1, self.n + 1)]
        self._s: np.ndarray | None = None
        # each node's neighbours, grouped (a node's largest or smallest neighbouring count in one pass)
        dst = np.concatenate([self.E[:, 0], self.E[:, 1]])
        src = np.concatenate([self.E[:, 1], self.E[:, 0]])
        order = np.argsort(dst, kind="stable")
        self._dst, self._src = dst[order], src[order]
        self._nodes, self._starts = np.unique(self._dst, return_index=True)

    def _nb(self, k: np.ndarray, most: bool) -> np.ndarray:
        """(nv,) per node the largest (`most`) or smallest count of its layered neighbours, where the node is layered
        too; the node's own count elsewhere."""
        out = k.copy()
        if not len(self._dst):
            return out
        v = k[self._src]
        live = (v > 0) & (k[self._dst] > 0)
        fill = np.iinfo(np.int64).min if most else np.iinfo(np.int64).max
        v = np.where(live, v, fill)
        red = (np.maximum if most else np.minimum).reduceat(v, self._starts)
        got = red != fill
        out[self._nodes[got]] = red[got]
        return out

    def _fill(self, k: int, r: np.ndarray) -> np.ndarray:
        """The growth whose k layers from a first of 1 make r (1 under k, the top of the band over it)."""
        if k < 2:
            return np.ones_like(r)
        return np.interp(r, self.sums[k], self.grid, left=1.0, right=self.g_hi)

    def _choose(self, s: np.ndarray, nodes: np.ndarray) -> None:
        """Each of `nodes`' own column (count, first, growth, thin top) from its scale alone - before the steps
        between neighbours; kept per node, so a pass that changes a few scales chooses again only for those."""
        n, h1 = self.n, self.h1
        sn = s[nodes]
        live = sn > 0
        low = live & (sn < 1.0 - 1e-9)
        k = np.where(live, n, 0).astype(np.int64)
        f = np.full(len(nodes), h1)
        g = np.full(len(nodes), self.g0)
        thin = np.zeros(len(nodes), bool)
        idx = np.flatnonzero(low)
        if len(idx) and h1 > 0:
            r = sn[idx] * float(self.H[-1]) / h1         # the room in first layers
            a = np.maximum(self.aim[nodes[idx]] / h1, 1e-300)   # the aimed top in first layers
            if self.typed:
                # the user's count kept: the growth that fills the room, or the lower one whose top is the aim
                gf = self._fill(n, r)
                gt = np.maximum(a, 1.0) ** (1.0 / max(n - 1, 1))
                gg = np.maximum(np.minimum(gf, gt), 1.0)
                even = r < n * (1.0 + 1e-12)
                g[idx] = np.where(even, 1.0, gg)
                f[idx] = np.where(even, r * h1 / n, h1)
                top = np.where(even, r / n, gg ** (n - 1))
                thin[idx] = top < TOP_THIN_SAID * a
            else:
                best = np.full(len(idx), np.inf)
                kk_b = np.ones(len(idx), np.int64)
                g_b = np.ones(len(idx))
                f_b = np.minimum(r, 1.0) * h1
                lr = np.log(np.maximum(r, 1e-300))
                la = np.log(a)
                for kk in range(1, n + 1):
                    if kk == 1:
                        tot = np.minimum(r, 1.0)
                        gk = np.ones(len(idx))
                        ltop = np.log(np.maximum(tot, 1e-300))
                        ok = np.ones(len(idx), bool)
                    else:
                        gk = np.clip(self._fill(kk, r), self.g_lo, self.g_hi)
                        gm = gk - 1.0
                        tot = np.where(gm > 1e-9, (gk ** kk - 1.0) / np.where(gm > 1e-9, gm, 1.0), float(kk))
                        ltop = (kk - 1) * np.log(gk)
                        ok = tot <= r * (1.0 + 1e-9)
                    cost = np.abs(ltop - la) + np.abs(np.log(np.maximum(tot, 1e-300)) - lr)
                    take = ok & (cost <= best + 1e-12)            # a tie goes to more layers
                    best = np.where(take, cost, best)
                    kk_b = np.where(take, kk, kk_b)
                    g_b = np.where(take, gk, g_b)
                    f_b = np.where(take, np.where(kk == 1, tot * h1, h1), f_b)
                k[idx], g[idx], f[idx] = kk_b, g_b, f_b
        self._ck[nodes], self._cf[nodes], self._cg[nodes], self._cthin[nodes] = k, f, g, thin

    def _solve(self, s: np.ndarray) -> None:
        s = np.clip(np.asarray(s, dtype=float), 0.0, 1.0)
        if self._s is not None and self._s.shape == s.shape and np.array_equal(self._s, s):
            return
        n, h1 = self.n, self.h1
        nv = len(s)
        if self._s is None or self._s.shape != s.shape:
            self._ck = np.zeros(nv, np.int64)
            self._cf = np.zeros(nv)
            self._cg = np.ones(nv)
            self._cthin = np.zeros(nv, bool)
            self._choose(s, np.arange(nv))
        else:
            self._choose(s, np.flatnonzero(s != self._s))
        live = s > 0
        low = live & (s < 1.0 - 1e-9)
        k, f, g, thin = self._ck.copy(), self._cf.copy(), self._cg.copy(), self._cthin.copy()
        moved = low.copy()
        if not self.typed and len(self.E):
            # one layer a time between neighbours: first a lowered column takes more layers where its room holds them
            # at no less than the first height each (its top then under the aim), so a column the room does not lower
            # keeps the plan; then, where that is not enough, the larger count comes down (lowering only, as tmp25's
            # steps); a column whose count changed is re-grown to its room at its new count
            k0 = k.copy()
            r_all = s * float(self.H[-1]) / max(h1, 1e-300)
            kmax = np.where(low, np.clip(np.floor(r_all * (1.0 + 1e-9)).astype(np.int64), 1, n), k)
            for _ in range(n + 2):
                need = np.maximum(k, self._nb(k, True) - STEP_GRADE)
                new = np.maximum(np.minimum(need, kmax), k)
                if np.array_equal(new, k):
                    break
                k = new
            up = np.flatnonzero(k > k0)
            for kk in np.unique(k[up]):
                m = up[k[up] == kk]
                g[m], f[m] = np.clip(self._fill(int(kk), r_all[m]), 1.0, self.g_hi), h1
            k1 = k.copy()
            for _ in range(n + 2):
                new = np.minimum(k, self._nb(k, False) + STEP_GRADE)
                if np.array_equal(new, k):
                    break
                k = new
            down = np.flatnonzero(k < k1)
            if len(down) and h1 > 0:
                r = s[down] * float(self.H[-1]) / h1
                for kk in np.unique(k[down]):
                    m = down[k[down] == kk]
                    rm = r[k[down] == kk]
                    if kk == 1:
                        g[m], f[m] = 1.0, np.minimum(rm, 1.0) * h1
                    else:
                        g[m], f[m] = np.clip(self._fill(int(kk), rm), self.g_lo, self.g_hi), h1
                moved[down] = True
        self._s = s.copy()
        self.k, self.f, self.g = k, f, g
        self.moved = moved & live
        self.thin = thin

    def counts(self, s: np.ndarray) -> np.ndarray:
        self._solve(s)
        return self.k.copy()

    def heights(self, s: np.ndarray, nodes) -> np.ndarray:
        """(len(nodes), n + 1) the level heights of these nodes' columns (mm): k layers from the column's first at its
        growth, the levels over its count at its top; a column not re-spaced is the planned stack exactly."""
        self._solve(s)
        nodes = np.asarray(nodes, dtype=np.int64)
        k, f, g = self.k[nodes], self.f[nodes], self.g[nodes]
        out = np.zeros((len(nodes), self.n + 1))
        acc = np.zeros(len(nodes))
        p = f.copy()
        for i in range(1, self.n + 1):
            acc = acc + p
            p = p * g
            out[:, i] = np.where(i <= k, acc, out[:, i - 1])
        full = (k == self.n) & ~self.moved[nodes]
        out[full] = self.H[None, :]
        out[k == 0] = 0.0
        return out

    def summary(self, V: np.ndarray, T: np.ndarray, layered: np.ndarray, s: np.ndarray) -> dict:
        """What the rule did: the share of columns (and of the wall) re-spaced, the top against its aim on them, and -
        a plan's count - where the wall holds fewer layers and how many; a typed count - where its top stays thin."""
        self._solve(s)
        _nrm, area = _face_normals(V, T)
        tot = max(float(area.sum()), 1e-300)
        live = np.asarray(s) > 0
        out: dict = {"rule": RULE_TOP_PROFILE, "count_typed": self.typed, "aim_top_rel": TOP_REL,
                     "columns_respaced_share": round(float(self.moved.sum()) / max(int(live.sum()), 1), 4),
                     "wall_respaced_share": round(float(area[layered & self.moved[T].any(axis=1)].sum() / tot), 4)}
        mv = np.flatnonzero(self.moved)
        if len(mv) and self.n:
            h = self.heights(s, mv)
            kk = np.maximum(self.k[mv], 1)
            last = h[np.arange(len(mv)), kk] - h[np.arange(len(mv)), kk - 1]
            rel = last / np.maximum(self.aim[mv] / TOP_REL, 1e-300)
            out["top_rel_p50"] = round(float(np.median(rel)), 4)
            out["top_rel_p10"] = round(float(np.percentile(rel, 10)), 4)
        kt = np.where(layered, self.k[T].min(axis=1), 0)
        if not self.typed:
            fewer = layered & (kt > 0) & (kt < self.n)
            out["fewer_by_count"] = {int(c): round(float(area[kt == c].sum() / tot), 4) for c in range(1, self.n)
                                     if (layered & (kt == c)).any()}
            out["fewer"] = bare_spots(V, T, fewer, area)
        else:
            out["thin_top"] = bare_spots(V, T, layered & self.thin[T].any(axis=1), area)
        return out


def _face_normals(V, T):
    fn = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
    area = 0.5 * np.linalg.norm(fn, axis=1)
    return fn, area


def _edges(T):
    return np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)


def directions(V, T, rec: dict) -> tuple[np.ndarray, np.ndarray]:
    """(unit direction per node, visible per node): the area-weighted normal turned into the visibility cone, then
    smoothed over SMOOTH_PASSES rings where the wall is smooth (a smoothing that would leave the cone is undone)."""
    fn, _area = _face_normals(V, T)
    fh = fn / np.maximum(np.linalg.norm(fn, axis=1)[:, None], 1e-300)
    n = np.zeros_like(V)
    for k in range(3):
        np.add.at(n, T[:, k], fn)
    n /= np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)

    def worst(d):
        dots = np.einsum("tkj,tj->tk", d[T], fh)
        w = np.full(len(d), 2.0)
        for k in range(3):
            np.minimum.at(w, T[:, k], dots[:, k])
        return w
    rec["nodes_leaning"] = int((worst(n) < VISIBLE_COS).sum())
    for _ in range(100):
        dots = np.einsum("tkj,tj->tk", n[T], fh)
        bad = dots < VISIBLE_COS
        if not bad.any():
            break
        push = np.zeros_like(n)
        for k in range(3):
            m = bad[:, k]
            np.add.at(push, T[m, k], fh[m] * (VISIBLE_COS - dots[m, k] + 0.02)[:, None])
        n = n + push
        n /= np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)
    # smoothing over a few rings where every face around a node is within SMOOTH_COS of the node's direction
    E = _edges(T)
    smooth = worst(n) >= SMOOTH_COS
    for _ in range(SMOOTH_PASSES):
        acc = np.zeros_like(n)
        np.add.at(acc, E[:, 0], n[E[:, 1]])
        np.add.at(acc, E[:, 1], n[E[:, 0]])
        m = n + 0.5 * acc / np.maximum(np.linalg.norm(acc, axis=1)[:, None], 1e-300)
        m /= np.maximum(np.linalg.norm(m, axis=1)[:, None], 1e-300)
        cand = np.where(smooth[:, None], m, n)
        ok = worst(cand) >= VISIBLE_COS
        n = np.where(ok[:, None], cand, n)
    visible = worst(n) >= VISIBLE_COS
    rec["nodes_without_direction"] = int((~visible).sum())
    return n, visible


def _gap_limits(V, T, D, reach: float, extra=None) -> np.ndarray:
    """The free distance along each node's direction to the wall (inf when nothing is met within reach). The rays are
    cast by GAP_WORKERS processes, each over its own share of the nodes (the same locator, the same answers)."""
    Vw, Tw = (V, T) if extra is None else extra
    n = len(V)
    workers = max(1, min(int(GAP_WORKERS), n // GAP_PER_WORKER))
    if workers > 1:
        import multiprocessing
        _GAP_JOB.clear()
        _GAP_JOB.update(Vw=Vw, Tw=Tw, V=V, D=D, reach=reach)
        cuts = np.linspace(0, n, 4 * workers + 1).astype(np.int64)
        try:
            with multiprocessing.get_context("fork").Pool(workers) as pool:
                parts = pool.map(_gap_share, list(zip(cuts[:-1].tolist(), cuts[1:].tolist(), strict=True)))
            return np.concatenate(parts)
        except OSError:
            pass
        finally:
            _GAP_JOB.clear()
    return _gap_rays(_gap_locator(Vw, Tw), V, D, reach, 0, n)


#: processes casting the gap rays (bodyfit_mesh sets the stage's threads); a process takes at least GAP_PER_WORKER
GAP_WORKERS = 1
GAP_PER_WORKER = 20_000
_GAP_JOB: dict = {}


def _gap_share(span: tuple[int, int]) -> np.ndarray:
    """A worker's share of the gap rays (nodes span[0] .. span[1]); its locator built once."""
    job = _GAP_JOB
    if "loc" not in job:
        job["loc"] = _gap_locator(job["Vw"], job["Tw"])
    return _gap_rays(job["loc"], job["V"], job["D"], job["reach"], span[0], span[1])


def _gap_locator(Vw, Tw):
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    vp = vtk.vtkPoints()
    vp.SetData(numpy_to_vtk(np.ascontiguousarray(Vw, dtype=float), deep=True))
    ca = vtk.vtkCellArray()
    ca.SetCells(len(Tw), numpy_to_vtkIdTypeArray(np.hstack([np.full((len(Tw), 1), 3), Tw]).ravel().astype(np.int64),
                                                 deep=True))
    pd = vtk.vtkPolyData()
    pd.SetPoints(vp)
    pd.SetPolys(ca)
    loc = vtk.vtkStaticCellLocator()
    loc.SetDataSet(pd)
    loc.BuildLocator()
    return loc


def _gap_rays(loc, V, D, reach: float, lo: int, hi: int) -> np.ndarray:
    import vtk
    tt = vtk.reference(0.0)
    xx = [0.0] * 3
    pc = [0.0] * 3
    sid = vtk.reference(0)
    cid = vtk.reference(0)
    eps = 1e-6 * reach
    out = np.full(hi - lo, np.inf)
    for i in range(lo, hi):
        if loc.IntersectWithLine(V[i] + eps * D[i], V[i] + reach * D[i], 1e-12, tt, xx, pc, sid, cid):
            out[i - lo] = float(np.linalg.norm(np.asarray(xx) - V[i]))
    return out


def _prism_ok(P0, P1) -> np.ndarray:
    """(m,) whether each prism (bottom P0 (m,3,3), top P1) is sound: every corner tetrahedron positive, the top facing
    as the bottom, the top's area within TOP_AREA_BAND of the bottom's. A collapsed corner (top = bottom: a pyramid or
    a tetrahedron) is left out of the corner test; a prism with every corner collapsed is not sound."""
    live = np.linalg.norm(P1 - P0, axis=2) > 0
    nb = np.cross(P0[:, 1] - P0[:, 0], P0[:, 2] - P0[:, 0])
    nt = np.cross(P1[:, 1] - P1[:, 0], P1[:, 2] - P1[:, 0])
    ab, at = np.linalg.norm(nb, axis=1), np.linalg.norm(nt, axis=1)
    ok = (ab > 0) & (at > 0)
    ok &= np.einsum("ij,ij->i", nb, nt) > TOP_FACING_COS * ab * at
    r = at / np.maximum(ab, 1e-300)
    ok &= (r > TOP_AREA_BAND[0]) & (r < TOP_AREA_BAND[1])
    ok &= live.any(axis=1)
    for j in range(3):
        ok &= ~live[:, j] | (np.einsum("ij,ij->i", nb, P1[:, j] - P0[:, 0]) > 0)
        ok &= ~live[:, j] | (np.einsum("ij,ij->i", nt, P0[:, j] - P1[:, 0]) < 0)
    return ok


def _seg_hits_tri(A, B, P0, P1, P2) -> np.ndarray:
    """(k,) whether segment A-B crosses triangle (P0, P1, P2) strictly inside both (Moller-Trumbore, vectorised)."""
    d = B - A
    e1, e2 = P1 - P0, P2 - P0
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = A - P0
    u = inv * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = inv * np.einsum("ij,ij->i", d, q)
    w = inv * np.einsum("ij,ij->i", e2, q)
    eps = 1e-9
    return ok & (u > eps) & (v > eps) & (u + v < 1 - eps) & (w > eps) & (w < 1 - eps)


#: candidate pairs judged at once by crossing_triangles (its memory: about 0.4 KB a pair)
CROSS_BLOCK = 500_000
#: crossing_triangles also judges two triangles that share one corner (the far edge of each through the other): on
#: thin parts a step side reached through the bare wall triangle next to it at a knife edge, the check read 0 and
#: gmsh's HXT stopped ("Two facets intersect", glider wrap wall at (56.01, 16.66, 0.76) mm; lab 1 Dec)
SHARED_CORNER_CROSSING = True
#: rows (faces, cells, points) the stitch handles at once where it can go a block at a time
BLOCK_ROWS = 1_000_000


def _grid_cells(lo, hi, origin, s, dims, off) -> tuple[np.ndarray, np.ndarray]:
    """(cell key, row) of every cell of the grid (origin, cell size s, dims cells a side) that the boxes cover."""
    i0 = np.floor((lo - origin) / s).astype(np.int64)
    i1 = np.floor((hi - origin) / s).astype(np.int64)
    keys, who = [], []
    for d in off:
        c = i0 + d
        ok = (c <= i1).all(axis=1)
        keys.append(((c[ok, 0] * dims[1]) + c[ok, 1]) * dims[2] + c[ok, 2])
        who.append(np.where(ok)[0])
    return np.concatenate(keys), np.concatenate(who)


def _box_pairs(lo: np.ndarray, hi: np.ndarray, block: int = CROSS_BLOCK):
    """Every pair (a, b), a < b, of boxes (lo, hi per row) that meet - and some that only nearly meet - in blocks of
    about `block` pairs, each pair once. Boxes go into size classes (largest side within a power of two of the
    median's); a class's boxes and every smaller box go into a grid of that class's size, where a box covers at most
    three cells a side, and a pair is told in the one cell that holds the low corner of the two boxes' overlap."""
    n = len(lo)
    if n < 2:
        return
    span = float(np.max(hi.max(axis=0) - lo.min(axis=0))) or 1.0
    tol = 1e-9 * span
    lo = lo - tol
    hi = hi + tol
    origin = lo.min(axis=0)
    ext = (hi - lo).max(axis=1)
    s0 = max(float(np.median(ext)), span * 1e-6)
    level = np.ceil(np.log2(np.maximum(ext, s0) / s0)).astype(np.int64)
    off = np.array([(i, j, k) for i in range(3) for j in range(3) for k in range(3)], dtype=np.int64)
    pend_a: list = []
    pend_b: list = []
    pend_n = 0
    for lev in np.unique(level):
        s = s0 * 2.0 ** int(lev)
        while (span / s + 4) ** 3 > 2.0 ** 62:     # a cell's key fits an int64
            s *= 2.0
        dims = np.floor((hi.max(axis=0) - origin) / s).astype(np.int64) + 3
        cls = np.where(level == lev)[0]
        kc, wc = _grid_cells(lo[cls], hi[cls], origin, s, dims, off)
        rest = np.where(level < lev)[0]
        kr, wr = (_grid_cells(lo[rest], hi[rest], origin, s, dims, off) if len(rest)
                  else (np.zeros(0, np.int64), np.zeros(0, np.int64)))
        if len(kr):
            # only the cells the class's own boxes are in
            uk = np.unique(kc)
            pos = np.minimum(np.searchsorted(uk, kr), len(uk) - 1)
            m = uk[pos] == kr
            kr, wr = kr[m], wr[m]
        mem = np.concatenate([cls, rest])
        big = np.concatenate([np.ones(len(cls), bool), np.zeros(len(rest), bool)])
        key = np.concatenate([kc, kr])
        w = np.concatenate([wc, wr + len(cls)])
        del kc, wc, kr, wr
        # within a cell: the class's own boxes first, then the smaller ones; a box of the class pairs with every box
        # after it in its cell
        o = np.lexsort((mem[w], ~big[w], key))
        key, w = key[o], w[o]
        start = np.ones(len(key), bool)
        start[1:] = key[1:] != key[:-1]
        gstart = np.maximum.accumulate(np.where(start, np.arange(len(key)), 0))
        gend = np.empty(len(key), dtype=np.int64)
        st = np.where(start)[0]
        gend[st] = np.append(st[1:], len(key))
        gend = gend[gstart]
        cnt = np.where(big[w], gend - np.arange(len(key)) - 1, 0)
        cum = np.cumsum(cnt)
        p0 = 0
        while p0 < len(key):
            base = cum[p0 - 1] if p0 else 0
            p1 = int(np.searchsorted(cum, base + block, side="right"))
            p1 = max(p1, p0 + 1)
            c_ = cnt[p0:p1]
            tot = int(c_.sum())
            if tot:
                p = np.repeat(np.arange(p0, p1), c_)
                first = np.repeat(np.cumsum(c_) - c_, c_)
                q = p + 1 + (np.arange(tot) - first)
                a_, b_ = mem[w[p]], mem[w[q]]
                a, b = np.minimum(a_, b_), np.maximum(a_, b_)
                corner = np.floor((np.maximum(lo[a], lo[b]) - origin) / s).astype(np.int64)
                ck = ((corner[:, 0] * dims[1]) + corner[:, 1]) * dims[2] + corner[:, 2]
                keep = (ck == key[p]) & (a != b)
                keep &= np.all((lo[a] <= hi[b]) & (lo[b] <= hi[a]), axis=1)     # the boxes meet
                pend_a.append(a[keep])
                pend_b.append(b[keep])
                pend_n += int(keep.sum())
                if pend_n >= block:
                    yield np.concatenate(pend_a), np.concatenate(pend_b)
                    pend_a, pend_b, pend_n = [], [], 0
            p0 = p1
    if pend_n:
        yield np.concatenate(pend_a), np.concatenate(pend_b)


def crossing_triangles(P, F) -> np.ndarray:
    """Indices of the triangles of surface (P, F) that cross another triangle: one they share no corner with (an
    edge through the other's inside), or one they share a single corner with whose far edge - the edge away from
    that corner - goes through the other's inside (SHARED_CORNER_CROSSING: a step side over a knife edge through
    the bare wall triangle beside it, which gmsh's HXT stops on as "segment and facet intersect"). The candidate pairs
    (boxes that meet: `_box_pairs`) are judged a block at a time, so the memory stays bounded on a surface of millions
    of triangles."""
    F = np.asarray(F, dtype=np.int64)
    if len(F) < 2:
        return np.zeros(0, dtype=np.int64)
    lo = P[F].min(axis=1)
    hi = P[F].max(axis=1)
    out = []
    for a, b in _box_pairs(lo, hi):
        eq = F[a][:, :, None] == F[b][:, None, :]
        nshare = eq.sum(axis=(1, 2))
        if SHARED_CORNER_CROSSING:
            one = np.where(nshare == 1)[0]
            if len(one):
                a1, b1 = a[one], b[one]
                ka = eq[one].any(axis=2).argmax(axis=1)            # the shared corner's place in each row
                kb = eq[one].any(axis=1).argmax(axis=1)
                hit = np.zeros(len(one), bool)
                r = np.arange(len(one))
                for x, kx, y in ((a1, ka, b1), (b1, kb, a1)):
                    T0 = P[F[y]]
                    hit |= _seg_hits_tri(P[F[x][r, (kx + 1) % 3]], P[F[x][r, (kx + 2) % 3]], T0[:, 0], T0[:, 1],
                                         T0[:, 2])
                out += [a1[hit], b1[hit]]
        a, b = a[nshare == 0], b[nshare == 0]
        hit = np.zeros(len(a), bool)
        for x, y in ((a, b), (b, a)):
            T0 = P[F[y]]
            for e0, e1 in ((0, 1), (1, 2), (2, 0)):
                hit |= _seg_hits_tri(P[F[x][:, e0]], P[F[x][:, e1]], T0[:, 0], T0[:, 1], T0[:, 2])
        out += [a[hit], b[hit]]
    if not out:
        return np.zeros(0, dtype=np.int64)
    return np.unique(np.concatenate(out))


#: lower_at: the filler triangles nearest each point gmsh reported (their columns cut by UNTANGLE_CUT)
LOWER_AT_NEAREST = 12


#: VER-mark10 built: the steepest growth a column thinned at a mark is given (its first layer stays thicker rather)
MARK_GROWTH_MAX = 1.5


def respaced(levels: np.ndarray, a: np.ndarray, g_max: float = MARK_GROWTH_MAX) -> np.ndarray:
    """VER-mark10 built: columns' level heights (m, n + 1) with their first layer `a` times as thick and the same count -
    the growth refitted to keep the column's top (never steeper than g_max, nor below the column's own growth). Where
    that growth cannot reach the top, the first layer is still the one asked and the column ends lower (its layers at
    g_max): the asked first layer wins over the stack's height. A column's levels over its count stay at its top."""
    L = np.asarray(levels, dtype=float).copy()
    # B8 (16 Dec): a share over 1 is a thicker first layer (a group growing gentler than the stack under the same top);
    # never so thick that the column's layers could not reach its top at growth 1
    a = np.clip(np.asarray(a, dtype=float), 1e-6, None)
    if not len(L) or L.shape[1] < 2:
        return L
    dz = np.diff(L, axis=1)
    k = (dz > 1e-12 * np.maximum(L[:, -1:], 1e-300)).sum(axis=1)

    def total(g: np.ndarray, f: np.ndarray, kk: int) -> np.ndarray:
        gm = g - 1.0
        safe = np.where(np.abs(gm) > 1e-12, gm, 1.0)
        return np.where(np.abs(gm) > 1e-12, f * (g ** kk - 1.0) / safe, f * kk)
    for kk in (int(x) for x in np.unique(k)):
        if kk < 2:
            continue                       # one layer (or none): its top is its first layer - kept
        rows = np.flatnonzero(k == kk)
        top, f0 = L[rows, kk], L[rows, 1]
        g_own = np.maximum(dz[rows, 1] / np.maximum(dz[rows, 0], 1e-300), 1.0)
        hi = np.maximum(g_max, g_own)
        f = np.minimum(a[rows] * f0, top / kk)
        lo_g, hi_g = np.ones(len(rows)), hi.copy()
        for _ in range(80):
            mid = 0.5 * (lo_g + hi_g)
            over = total(mid, f, kk) > top
            hi_g = np.where(over, mid, hi_g)
            lo_g = np.where(over, lo_g, mid)
        g = 0.5 * (lo_g + hi_g)
        reach = total(hi, f, kk) >= top     # the top is reached under the steepest growth
        acc = np.zeros(len(rows))
        p = f.copy()
        for i in range(1, kk + 1):
            acc = acc + p
            p = p * g
            L[rows, i] = acc
        L[rows[reach], kk] = top[reach]     # the top exactly where it was
        L[rows, kk + 1:] = L[rows, kk][:, None]
    return L


def first_scale_at(V: np.ndarray, centre, radius: float, factor: float, band: float) -> np.ndarray:
    """VER-mark10 built: per wall node the share of the planned first height - `factor` within `radius` of `centre`,
    back to 1 linearly over `band` beyond it (the first layer graded back, never a step), 1 elsewhere."""
    d = np.linalg.norm(np.asarray(V, dtype=float) - np.asarray(centre, dtype=float)[None, :], axis=1)
    t = np.clip((d - float(radius)) / max(float(band), 1e-300), 0.0, 1.0)
    return float(factor) + (1.0 - float(factor)) * t


def lower_at(stack: LayerStack, points, rec: dict | None = None) -> int:
    """Where gmsh's HXT stopped on the filler surface ("segment and facet intersect" / "two facets intersect" at a
    point it names) - a crossing the builder's own check did not see: the columns of the layered triangles under the
    LOWER_AT_NEAREST filler triangles nearest each point are cut by UNTANGLE_CUT, as the untangle passes do (a node
    cut under MIN_SCALE has no layers; the neighbour ratio kept). How many columns were lowered (0: nothing layered
    there - lowering cannot mend it)."""
    from scipy.spatial import cKDTree
    pts = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(pts) or stack.n == 0 or not stack.layered.any():
        return 0
    Pf, F = stack.filler_surface()
    owners = _owners_of_filler(stack)
    _d, near = cKDTree(Pf[F].mean(axis=1)).query(pts, k=min(LOWER_AT_NEAREST, len(F)))
    tri = np.unique(owners[np.asarray(near).ravel()])
    tri = tri[stack.layered[tri]]
    nodes = np.unique(stack.T[tri].ravel())
    nodes = nodes[stack.s[nodes] > 0]
    if not len(nodes):
        return 0
    V, T = stack.V, stack.T
    E = stack.ratio_edges if stack.ratio_edges is not None else _edges(T)
    total = float(stack.H[-1])
    ds = (SLOPE_MAX * np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1) / total) if total > 0 and SLOPE_MAX else None
    ms = MIN_SCALE * float(stack.H[1]) / max(total, 1e-300) if stack.stepped else MIN_SCALE
    stack.s[nodes] *= UNTANGLE_CUT
    stack.s[stack.s < ms] = 0.0
    stack.s = _ratio_limit(stack.s, E, ds, stack.stepped)
    stack.s[stack.s < ms] = 0.0
    if stack.stepped:
        stack.s = stepped_snap(stack.H, stack.s, E)
    # a triangle made bare by the steps stays bare; one whose columns all went is bare now
    stack.layered = stack.layered & (stack.s[T] > 0).any(axis=1)
    used = np.zeros(len(V), bool)
    used[T[stack.layered].ravel()] = True
    stack.s = np.where(used, stack.s, 0.0)
    if rec is not None:
        rec["lowered_at_points_nodes"] = int(rec.get("lowered_at_points_nodes", 0)) + int(len(nodes))
    return int(len(nodes))


def _owners_of_filler(stack: LayerStack) -> np.ndarray:
    """The wall triangle each filler triangle stands on: a top its layered triangle, a step side the layered triangle
    of its border edge, a bare triangle itself."""
    return stack.filler_surface_owned()[2]


def step_bands(stack: LayerStack, rec: dict) -> np.ndarray:
    """Level boundaries of the step's bands: from the wall up, a band closes once it is STEP_BAND_SHARE of the step's
    median edge long; a thin rest on top joins the band under it."""
    n = stack.n
    be = stack.border_edges()
    if n == 0 or not len(be):
        return np.arange(n + 1)
    L = float(np.median(np.linalg.norm(stack.V[be[:, 1]] - stack.V[be[:, 0]], axis=1)))
    want = STEP_BAND_SHARE * L
    out = [0]
    for k in range(1, n + 1):
        if stack.H[k] - stack.H[out[-1]] >= want:
            out.append(k)
    if out[-1] != n:
        if len(out) > 1:
            out[-1] = n
        else:
            out.append(n)
    rec["step_bands"] = out
    rec["step_edge_median_mm"] = round(L, 6)
    return np.array(out, dtype=np.int64)


def _pairs(T) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(t1, t2, edge (a, b) as wound in t1) of every edge two triangles share."""
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    tri = np.tile(np.arange(len(T)), 3)
    key = np.sort(E, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    ks, ts, es = key[order], tri[order], E[order]
    same = np.where(np.all(ks[1:] == ks[:-1], axis=1))[0]
    return ts[same], ts[same + 1], es[same]


def _skew(corners, n, c1, c2) -> np.ndarray:
    """checkMesh's face skewness (OpenFOAM primitiveMeshTools::faceSkewness): how far the face centre is from where
    the line between the two cell centres crosses the face, against the face's own reach in that direction (at
    least 0.2 of the line). `corners` (m, k, 3): the face's points. A thin side face between two skinny wall
    triangles whose columns differ in height reads skewed though its angle is small (rotor, lab 30 Nov: 4.2 at 7
    degrees)."""
    fc = corners.mean(axis=1)
    d = c2 - c1
    cpf = fc - c1
    den = np.einsum("ij,ij->i", n, d)
    sv = cpf - (np.einsum("ij,ij->i", n, cpf) / np.where(np.abs(den) > 1e-300, den, 1e-300))[:, None] * d
    svh = sv / np.maximum(np.linalg.norm(sv, axis=1), 1e-300)[:, None]
    fd = 0.2 * np.linalg.norm(d, axis=1)
    for j in range(corners.shape[1]):
        fd = np.maximum(fd, np.abs(np.einsum("ij,ij->i", svh, corners[:, j] - fc)))
    return np.linalg.norm(sv, axis=1) / np.maximum(fd, 1e-300)


def _angle(n, d) -> np.ndarray:
    c = np.abs(np.einsum("ij,ij->i", n, d)) / np.maximum(np.linalg.norm(n, axis=1) * np.linalg.norm(d, axis=1),
                                                         1e-300)
    return np.degrees(np.arccos(np.clip(c, 0.0, 1.0)))


def cell_angles(stack: LayerStack) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The out-of-square angle (checkMesh's non-orthogonality, degrees) and the skewness of every face between two
    layer cells: (angles, the wall nodes of the two cells either side (k, 6), side face or not, skewness), side faces
    then level faces."""
    n = stack.n
    T = stack.T
    if n == 0 or not stack.layered.any():
        return np.zeros(0), np.zeros((0, 6), dtype=np.int64), np.zeros(0, bool), np.zeros(0)
    lay = stack.layered
    t1, t2, e = _pairs_cached(T)
    both = lay[t1] & lay[t2]
    t1, t2, e = t1[both], t2[both], e[both]
    tl = np.where(lay)[0]
    sa, ss, la, ls = _face_measures(stack.points(), stack.column_ids(), T, t1, t2, e, tl, n)
    ang, skw = sa + la, ss + ls
    who = [np.hstack([T[t1], T[t2]])] * n + [np.hstack([T[tl], T[tl]])] * (n - 1)
    side = np.concatenate([np.full(len(a), i < n) for i, a in enumerate(ang)])   # the first n blocks: side faces
    return np.concatenate(ang), np.vstack(who), side, np.concatenate(skw)


#: _pairs(T) of the last wall asked (build asks for it twice a pass, on one wall)
_PAIRS_LAST: list = [None, None]


def _pairs_cached(T) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if _PAIRS_LAST[0] is not T:
        _PAIRS_LAST[0], _PAIRS_LAST[1] = T, _pairs(T)
    return _PAIRS_LAST[1]


def _face_measures(P, ids, T, t1, t2, e, tl, n) -> tuple[list, list, list, list]:
    """cell_angles' numbers for the side faces between layered triangles t1 | t2 on edge e (a list over the levels
    k < n) and for the level faces of layered triangles tl (k < n - 1): (side angles, side skewness, level angles,
    level skewness). A face's numbers come from its two cells' columns alone."""
    rows = np.unique(np.concatenate([t1, t2, tl]))
    at = np.full(len(T), -1, dtype=np.int64)
    at[rows] = np.arange(len(rows))
    Tr = T[rows]
    m = [P[ids[Tr, k]].mean(axis=1) for k in range(n + 1)]
    cen = [m[k] * 0.5 + m[k + 1] * 0.5 for k in range(n)]
    del m
    i1, i2, il = at[t1], at[t2], at[tl]
    sa, ss, la, ls = [], [], [], []
    for k in range(n):
        a0, b0, a1, b1 = P[ids[e[:, 0], k]], P[ids[e[:, 1], k]], P[ids[e[:, 0], k + 1]], P[ids[e[:, 1], k + 1]]
        nq = np.cross(b1 - a0, a1 - b0)                    # the quad's normal (its diagonals)
        live = np.linalg.norm(nq, axis=1) > 0
        sa.append(np.where(live, _angle(nq, cen[k][i2] - cen[k][i1]), 0.0))
        ss.append(np.where(live, _skew(np.stack([a0, b0, b1, a1], axis=1), nq, cen[k][i1], cen[k][i2]), 0.0))
    Tl = T[tl]
    for k in range(n - 1):
        q = P[ids[Tl, k + 1]]
        nt = np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0])
        # LAD-cfd-tmp25: over every corner's column (a stepped stack) the level is the top - no face between cells
        face = (ids[Tl, k + 1] != ids[Tl, k + 2]).any(axis=1)
        la.append(np.where(face, _angle(nt, cen[k + 1][il] - cen[k][il]), 0.0))
        ls.append(np.where(face, _skew(q, nt, cen[k][il], cen[k + 1][il]), 0.0))
    return sa, ss, la, ls


def _levels(x: list, width: int) -> np.ndarray:
    """A list of per-level arrays as one (levels, width) array."""
    return np.array(x).reshape(len(x), width) if len(x) else np.zeros((0, width))


class _FaceCheck:
    """The faces between layer cells as build's pass reads them (`cell_angles`), of the stack and of the stack
    squashed flat, kept from pass to pass: a pass measures again only the faces next to a column that changed - a
    face's numbers come from its two cells' columns alone, so they are the numbers of measuring every face again."""

    def __init__(self) -> None:
        self.s: np.ndarray | None = None
        self.sig: np.ndarray | None = None
        self.layered: np.ndarray | None = None
        self.real: list[np.ndarray] = []
        self.flat: list[np.ndarray] = []

    def update(self, stack: LayerStack) -> None:
        T, n = stack.T, stack.n
        # (a stepped stack squashed keeps every level: the reference for the faces the real one has)
        flat = replace(stack, s=stack.s * 1e-3, stepped=False, profile=None)
        if self.s is None or self.layered is None or not np.array_equal(self.layered, stack.layered):
            lay = stack.layered
            t1, t2, e = _pairs_cached(T)
            both = lay[t1] & lay[t2]
            self.t1, self.t2, self.e = t1[both], t2[both], e[both]
            self.tl = np.where(lay)[0]
            for st, out in ((stack, self.real), (flat, self.flat)):
                got = _face_measures(st.points(), st.column_ids(), T, self.t1, self.t2, self.e, self.tl, n)
                out[:] = [_levels(x, w) for x, w in zip(got, (len(self.t1),) * 2 + (len(self.tl),) * 2, strict=True)]
        else:
            ch = stack.s != self.s
            sig = self._sig(stack)
            if sig is not None and self.sig is not None and sig.shape == self.sig.shape:
                # LAD-cfd-tmp42: a re-spaced column changes with its neighbours' counts too, not only its own scale
                ch = ch | (sig != self.sig).any(axis=1)
            ps = ch[T[self.t1]].any(axis=1) | ch[T[self.t2]].any(axis=1)
            pl = ch[T[self.tl]].any(axis=1)
            if ps.any() or pl.any():
                for st, out in ((stack, self.real), (flat, self.flat)):
                    got = _face_measures(st.points(), st.column_ids(), T, self.t1[ps], self.t2[ps], self.e[ps],
                                         self.tl[pl], n)
                    for j, sel in enumerate((ps, ps, pl, pl)):
                        if len(got[j]):
                            out[j][:, sel] = np.array(got[j])
        self.s = stack.s.copy()
        self.sig = self._sig(stack)
        self.layered = stack.layered.copy()

    @staticmethod
    def _sig(stack: LayerStack) -> np.ndarray | None:
        """LAD-cfd-tmp42: each re-spaced column's (count, first, growth); None on a stack the scales alone decide."""
        if stack.profile is None:
            return None
        p = stack.profile
        p._solve(stack.s)
        return np.column_stack([p.k.astype(float), p.f, p.g])

    def bad(self, T: np.ndarray) -> tuple[np.ndarray, int, int]:
        """(the wall nodes (k, 6) of the two cells of every face past the limits, how many such faces, level faces
        past CELL_ANGLE_MAX) - the faces `build` lowers the columns of."""
        sa, ss, la, ls = self.real
        fa, fs, _fla, fls = self.flat
        bs = (sa > CELL_ANGLE_MAX) & (sa > fa + CELL_ANGLE_OVER_FLAT)
        bs |= (ss > CELL_SKEW_MAX) & (ss > fs + 0.5)
        bl = (ls > CELL_SKEW_MAX) & (ls > fls + 0.5)
        _k, js = np.where(bs)
        _k, jl = np.where(bl)
        w = np.vstack([np.hstack([T[self.t1[js]], T[self.t2[js]]]), np.hstack([T[self.tl[jl]], T[self.tl[jl]]])])
        return w, int(bs.sum() + bl.sum()), int((la > CELL_ANGLE_MAX).sum())

    def sharp_edges(self) -> np.ndarray:
        """LAD-cfd-tmp84: the wall edges (k, 2) under a side face skewed past SHARP_EDGE_SKEW by the edge's angle
        alone (squashed flat it is past SHARP_EDGE_SKEW - SHARP_EDGE_FLAT_SLACK too, so lowering cannot square it)."""
        if not self.real or not self.real[1].size:
            return np.zeros((0, 2), dtype=np.int64)
        ss, fs = self.real[1], self.flat[1]
        hit = ((ss > SHARP_EDGE_SKEW) & (fs > SHARP_EDGE_SKEW - SHARP_EDGE_FLAT_SLACK)).any(axis=0)
        return self.e[hit]

    def level_bad(self, T: np.ndarray) -> tuple[np.ndarray, int]:
        """(the wall nodes of the triangles with a level face past LEVEL_ANGLE_MAX and past its squashed-flat angle +
        CELL_ANGLE_OVER_FLAT, how many such faces) - the columns `build` lowers by PRISM_CUT; none when
        LEVEL_FACE_CHECK is off."""
        la, fla = self.real[2], self.flat[2]
        if not LEVEL_FACE_CHECK or not la.size:
            return np.zeros(0, dtype=np.int64), 0
        bv = (la > LEVEL_ANGLE_MAX) & (la > fla + CELL_ANGLE_OVER_FLAT)
        _k, jv = np.where(bv)
        return np.unique(T[self.tl[jv]].ravel()), int(bv.sum())


def _sharp_edge_record(V, se: np.ndarray, nodes: np.ndarray, rec: dict) -> None:
    """LAD-cfd-tmp84's record and sentence: how many nodes, how long the edges (mm), a few places (largest runs
    first, by edges joined end to end)."""
    L = np.linalg.norm(V[se[:, 1]] - V[se[:, 0]], axis=1)
    # runs of edges sharing nodes (a small union-find over the edges' nodes)
    ids, inv = np.unique(se.ravel(), return_inverse=True)
    par = np.arange(len(ids))

    def root(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i
    for a, b in inv.reshape(-1, 2):
        ra, rb = root(a), root(b)
        if ra != rb:
            par[max(ra, rb)] = min(ra, rb)
    run = np.array([root(i) for i in inv.reshape(-1, 2)[:, 0]])
    runs = []
    for r in np.unique(run):
        sel = run == r
        mid = 0.5 * (V[se[sel, 0]] + V[se[sel, 1]])
        runs.append((float(L[sel].sum()), [round(float(v), 2) for v in mid.mean(axis=0)]))
    runs.sort(key=lambda x: (-x[0], x[1]))
    rec["sharp_edge_rule"] = RULE_SHARP_EDGE
    rec["sharp_edge_nodes"] = int(nodes.sum())
    rec["sharp_edge_mm"] = round(float(L.sum()), 3)
    rec["sharp_edge_runs"] = len(runs)
    rec["sharp_edge_places_mm"] = [p for _l, p in runs[:SHARP_EDGE_PLACES]]
    near = runs[0][1]
    rec["sharp_edge_words"] = (
        f"Along {float(L.sum()):.3g} mm of sharp edges ({len(runs)} place{'' if len(runs) == 1 else 's'}, the longest "
        f"near {', '.join(f'{v:g}' for v in near)} mm) the wall layers thin down and end just before the edge: the "
        "edge is too sharp for layer cells to meet across it cleanly, so ordinary cells fill the edge itself.")


def _ratio_limit(s: np.ndarray, E: np.ndarray, ds: np.ndarray | None = None, stepped: bool = False) -> np.ndarray:
    """No layered node more than NEIGHBOUR_RATIO times a layered neighbour's height, and none over STEP_FOOT beside a
    node with no layers: the stack tapers down to a step, it does not end in a cliff. `ds` (per edge): the most two
    neighbours' scales may differ (SLOPE_MAX of the edge's length against the stack) - the layer top never slopes
    more than that against the wall, so its faces stay parallel to the wall's. `stepped` (LAD-cfd-tmp25): two layered
    neighbours are graded by their counts instead (stepped_snap: one layer at a time) - a ratio would take a whole
    region down to the one layer of its thinnest node (one layer to two is a ratio of 1 + growth)."""
    for _ in range(2000):
        a, b = s[E[:, 0]], s[E[:, 1]]
        both = (a > 0) & (b > 0) & (not stepped)
        new = s.copy()
        np.minimum.at(new, E[(a > 0) & (b == 0), 0], STEP_FOOT)
        np.minimum.at(new, E[(b > 0) & (a == 0), 1], STEP_FOOT)
        np.minimum.at(new, E[both, 0], NEIGHBOUR_RATIO * b[both])
        np.minimum.at(new, E[both, 1], NEIGHBOUR_RATIO * a[both])
        if ds is not None:
            np.minimum.at(new, E[:, 0], b + ds)
            np.minimum.at(new, E[:, 1], a + ds)
        if np.allclose(new, s):
            break
        s = new
    return s


def _min_angle(P0, P1, P2) -> np.ndarray:
    out = np.full(len(P0), np.pi)
    for a, b, c in ((P0, P1, P2), (P1, P2, P0), (P2, P0, P1)):
        u, v = b - a, c - a
        cos = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
        out = np.minimum(out, np.arccos(np.clip(cos, -1.0, 1.0)))
    return out


#: LAD-cfd-tmp27, THE STACK WRAPS ROUND A CONVEX CURVE: a convex curve only fans the stack out - the top layer's own
#: face is wider than the wall's, so FLAT_TOP is held against that width (FAN_OUT_TOP), the top may grow up to
#: TOP_FAN_AREA times its wall triangle with its shape kept (the prism check holds 5), and the shape rules never take a
#: column to nothing: they stop at the least stack (SHAPE_NEVER_ZERO). A wing's nose (3.2 mm radius, 0.6 mm rows, an
#: 18 mm stack) had no layers - tetrahedra on the wall, 91.9% coverage - and Windsor's rounded edges the same
RULE_CONVEX = "LAD-cfd-tmp27"
FAN_OUT_TOP = True
TOP_FAN_AREA = 4.5
SHAPE_NEVER_ZERO = True


#: LAD-cfd-tmp32, A STEPPED STACK IS CAPPED BY ITS NEIGHBOURS, NOT BY ITS OWN HEIGHT: on a wrapped wall the top layer was
#: held to FLAT_TOP of the node's SMALLEST wall face, and the wrap's slivers (node minimum 0.33 mm against a 3.1 mm
#: median on the vehicle, its plan's wall cell 9.7 mm) left one layer on 99% of the wall. On, a column keeps every asked
#: layer its neighbours keep (counts graded one layer a step) and the face checks lower it where a face would be past
#: them. Lab, layer cells only (5 Dec): vehicle 7 layers on 0 -> 65% of the wall, layer faces past 70 75 -> 17; b001_045
#: 7 layers on 0 -> 17%, 3 or more 6 -> 56%, faces past 70 33 -> 58. OFF until the full runs say so
RULE_CAP_DIFFERENCE = "LAD-cfd-tmp32"
STEP_CAP_BY_DIFFERENCE = False


#: LAD-cfd-tmp31, THE CURVE RULE STEPS DOWN WHERE IT BREAKS THE LIMIT: where a face between two layer cells kept or
#: raised by tmp27 is past FAN_FACE_MAX once built, those columns go back to the height the shape rules gave before
#: tmp27 (at most), there alone - the stack still wraps round every curve where it stays inside the limit. The hull's
#: tiny triangles at sharp seams (0.14 mm wall cells, skewed already when squashed flat) kept a stack under tmp27 and
#: gave 991 side faces past 70 degrees, worst 86.2 (19 before tmp27; lab, 5 Dec)
RULE_FAN_LOCAL = "LAD-cfd-tmp31"
FAN_LOCAL_UNDO = True
FAN_FACE_MAX = 68.0         # degrees: under the 70 the verdict holds, with room for the polyMesh's own centres
FAN_UNDO_PASSES = 6


def _floor_shape(s: np.ndarray, live0: np.ndarray, ms: float, plain: bool = False) -> np.ndarray:
    """LAD-cfd-tmp27: a shape rule's lowering stops at the least stack `ms` on a column that had one (SHAPE_NEVER_ZERO);
    off (or `plain`: the rules as before tmp27), under `ms` is no column, as before."""
    s = np.asarray(s, dtype=float).copy()
    low = s < ms
    if SHAPE_NEVER_ZERO and not plain:
        s[low & live0] = ms
        s[low & ~live0] = 0.0
    else:
        s[low] = 0.0
    return s


def _shape_heights(V, T, D, s, H, E, rec, ds=None, table=None, stepped: bool = False,
                   ms: float = MIN_SCALE, plain: bool = False, mean_width: bool = False,
                   room_cap: bool = False) -> np.ndarray:
    """The two shape rules (FLAT_TOP, TOP_SHAPE_*): the stack lowered where its top cell would not be flat or its top
    triangle would be stretched, crowded or turned. `table`: CFDREQ-904's kept-first heights (the top layer of a
    lowered column is then its own, not the planned one scaled). `plain`: the rules as they were before LAD-cfd-tmp27
    (no fan, no floor) - the height tmp31 steps a column back down to."""
    n = len(H) - 1
    if n == 0:
        return s
    _, area = _face_normals(V, T)
    root = np.full(len(V), np.inf)
    np.minimum.at(root, T.ravel(), np.repeat(np.sqrt(area), 3))
    if (stepped or mean_width) and not plain:
        root = node_width(V, T)               # LAD-cfd-tmp35 / tmp36: the spot's own width (NODE_WIDTH)
    flat = scale_for_top(H, FLAT_TOP * np.where(np.isfinite(root), root, 1e300), table, stepped)
    if stepped and STEP_CAP_BY_DIFFERENCE and not plain:
        # LAD-cfd-tmp32: a stepped column is held by its neighbours (one layer a step, stepped_snap) and by the face
        # checks, not by its own height against its smallest wall face
        flat = np.ones(len(V))
        rec["cap_rule"] = RULE_CAP_DIFFERENCE
    if room_cap and not plain:
        # LAD-cfd-tmp40: no cap from the wall cell's width - the room rules and the checks hold the column
        flat = np.ones(len(V))
        rec["cap_rule"] = RULE_ROOM_CAP
    live0 = s > 0
    if FAN_OUT_TOP and not plain and table is None and not stepped and float(H[-1]) > 0:
        # LAD-cfd-tmp27: on a convex curve the top layer stands on a face wider than the wall's - FLAT_TOP is held
        # against that face (its width grows as the square root of the top's area over the wall's, about linearly in
        # the height: 1 + s q), so the stack wraps round a tight nose instead of being cut to nothing there
        Pt = V + D * float(H[-1])
        _, a_top = _face_normals(Pt, T)
        q_t = np.maximum(a_top / np.maximum(area, 1e-300) - 1.0, 0.0)
        q = np.full(len(V), np.inf)
        np.minimum.at(q, T.ravel(), np.repeat(q_t, 3))
        q = np.where(np.isfinite(q), q, 0.0)
        c = FLAT_TOP * np.where(np.isfinite(root), root, 1e300)
        dl = max(float(H[-1] - H[-2]), 1e-300)
        fan = (c * c * q + np.sqrt((c * c * q) ** 2 + 4.0 * dl * dl * c * c)) / (2.0 * dl * dl)
        grown = np.minimum(1.0, fan) > flat + 1e-12
        rec["nodes_flat_top_fanned"] = int(grown.sum())
        rec["convex_rule"] = RULE_CONVEX
        flat = np.maximum(flat, np.minimum(1.0, fan))
    rec["nodes_lowered_flat_top"] = int((flat < s - 1e-12).sum())
    s = _ratio_limit(np.minimum(s, flat), E, ds, stepped)
    s = _floor_shape(s, live0, ms, plain)
    if stepped:
        s = stepped_snap(H, s, E)
    base_ang = _min_angle(V[T[:, 0]], V[T[:, 1]], V[T[:, 2]])
    lowered = 0
    for it in range(TOP_SHAPE_PASSES):
        Ptop = V + D * (s * H[-1])[:, None]
        live = (s[T] > 0).any(axis=1)
        _, a_top = _face_normals(Ptop, T)
        r = a_top / np.maximum(area, 1e-300)
        ang = _min_angle(Ptop[T[:, 0]], Ptop[T[:, 1]], Ptop[T[:, 2]])
        # LAD-cfd-tmp27: a top grown wider than its wall triangle with its shape kept is a convex curve fanning the
        # stack out - held only to TOP_FAN_AREA (under the prism check's own band), never to TOP_SHAPE_AREA's 2
        hi = TOP_FAN_AREA if FAN_OUT_TOP and not plain else TOP_SHAPE_AREA[1]
        bad = live & ((r < TOP_SHAPE_AREA[0]) | (r > hi) | (ang < TOP_SHAPE_ANGLE * base_ang))
        rec[f"top_shape_bad_pass_{it}"] = int(bad.sum())
        if not bad.any():
            break
        nodes = np.unique(T[bad].ravel())
        lowered += len(nodes)
        s[nodes] *= TOP_SHAPE_CUT
        s = _floor_shape(s, live0, ms, plain)
        s = _ratio_limit(s, E, ds, stepped)
        if stepped:
            s = stepped_snap(H, s, E)
    rec["nodes_lowered_top_shape"] = int(lowered)
    # a wrinkled layer top hands the filler a wrinkled surface: the peaks are lowered (never a node raised)
    before = s.copy()
    # a stepped stack's steps are graded one layer at a time already (stepped_snap): no peaks to lower
    for _ in range(0 if stepped else SMOOTH_HEIGHT_PASSES):
        both = (s[E[:, 0]] > 0) & (s[E[:, 1]] > 0)
        tot = np.zeros(len(s))
        cnt = np.zeros(len(s))
        np.add.at(tot, E[both, 0], s[E[both, 1]])
        np.add.at(tot, E[both, 1], s[E[both, 0]])
        np.add.at(cnt, E[both, 0], 1.0)
        np.add.at(cnt, E[both, 1], 1.0)
        cap = (1.0 + SMOOTH_HEIGHT_SLACK) * tot / np.maximum(cnt, 1.0)
        s = np.where(cnt > 0, np.minimum(s, cap), s)
    s = _floor_shape(s, live0, ms, plain)
    if stepped:
        s = stepped_snap(H, s, E)
    rec["nodes_lowered_smooth"] = int((s < before - 1e-12).sum())
    rec["top_wrinkle_p99_deg"] = _wrinkle(V, T, D, s, H)
    return s


def _fan_local_undo(stack: LayerStack, s_plain: np.ndarray, E, ds, ms: float, carries, rec: dict) -> None:
    """LAD-cfd-tmp31: the faces between layer cells measured as built; where one is past FAN_FACE_MAX and a column of
    its two cells stands higher than the pre-tmp27 rules let it (s_plain), those columns step back down to that height
    - there alone, a pass at a time. Recorded: the nodes stepped down, the faces past before and after, and where."""
    undone = np.zeros(len(stack.s), bool)
    ang, who, _side, _skw = cell_angles(stack) if stack.layered.any() else (np.zeros(0), None, None, None)
    bad = ang > FAN_FACE_MAX
    first = left = int(bad.sum())
    for _ in range(FAN_UNDO_PASSES):
        if not left:
            break
        nodes = np.unique(who[bad].ravel())
        nodes = nodes[stack.s[nodes] > s_plain[nodes] + 1e-12]
        if not len(nodes):
            break
        keep_s, keep_lay = stack.s.copy(), stack.layered.copy()
        stack.s[nodes] = s_plain[nodes]
        stack.s[stack.s < ms] = 0.0
        stack.s = _ratio_limit(stack.s, E, ds, stack.stepped)
        stack.s[stack.s < ms] = 0.0
        if stack.stepped:
            stack.s = stepped_snap(stack.H, stack.s, E)
        stack.layered = carries(stack.s)
        ang2, who2, _side, _skw = cell_angles(stack) if stack.layered.any() else (np.zeros(0), None, None, None)
        bad2 = ang2 > FAN_FACE_MAX
        if int(bad2.sum()) >= left:
            # a face skewed already on the wall itself: stepping down does not square it - the pass is taken back
            stack.s, stack.layered = keep_s, keep_lay
            break
        undone[nodes] = True
        ang, who, bad, left = ang2, who2, bad2, int(bad2.sum())
    rec["fan_rule"] = RULE_FAN_LOCAL
    rec["fan_undo_nodes"] = int(undone.sum())
    rec["fan_faces_past_before"] = int(first or 0)
    rec["fan_faces_past_after"] = left
    if undone.any():
        # where: the stepped-down nodes grouped on a coarse grid (a twentieth of the wall's size), the biggest groups
        P = stack.V[undone]
        cell = max(float(np.ptp(stack.V, axis=0).max()) / 20.0, 1e-9)
        key, inv, cnt = np.unique(np.floor(P / cell).astype(np.int64), axis=0, return_inverse=True, return_counts=True)
        top = np.argsort(-cnt)[:8]
        rec["fan_undo_at_mm"] = [{"at": P[inv.ravel() == g].mean(axis=0).round(2).tolist(), "nodes": int(cnt[g])}
                                 for g in top]


def _wrinkle(V, T, D, s, H) -> float:
    """How much more the layer top folds than the wall across an edge (99th percentile, degrees)."""
    Ptop = V + D * (s * H[-1])[:, None]
    live = (s[T] > 0).any(axis=1)

    def normals(P):
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        return n / np.maximum(np.linalg.norm(n, axis=1)[:, None], 1e-300)
    nw, nt = normals(V), normals(Ptop)
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    tri = np.tile(np.arange(len(T)), 3)
    key = np.sort(E, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    ks, ts = key[order], tri[order]
    same = np.where(np.all(ks[1:] == ks[:-1], axis=1))[0]
    a, b = ts[same], ts[same + 1]
    ok = live[a] & live[b]
    if not ok.any():
        return 0.0
    aw = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", nw[a[ok]], nw[b[ok]]), -1, 1)))
    at = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", nt[a[ok]], nt[b[ok]]), -1, 1)))
    return round(float(np.percentile(at - aw, 99)), 2)


def _node_edge(V, E) -> np.ndarray:
    """The mean length of the wall edges at each node (the size the filler's first cells take there)."""
    L = np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1)
    tot = np.zeros(len(V))
    cnt = np.zeros(len(V))
    for k in range(2):
        np.add.at(tot, E[:, k], L)
        np.add.at(cnt, E[:, k], 1.0)
    return tot / np.maximum(cnt, 1.0)


def _slot_height(gap, edge, sides: float) -> np.ndarray:
    """LAD-cfd-26: the most a stack may stand in a slot `gap` wide whose other side carries a stack too (`sides` 2)
    or none (1, the floor): GAP_SHARE of the gap, and no more than leaves the filler a core of SLOT_CORE x the wall
    edge there - down to SLOT_FLOOR of the gap (a thin stack); SLOT_BARE, off, would leave a thinner slot bare."""
    h = GAP_SHARE * gap
    if SLOT_CORE is None:
        return h
    fin = np.isfinite(gap)
    g = np.where(fin, gap, 0.0)
    core = (g - SLOT_CORE * edge) / sides
    out = np.where(fin, np.minimum(h, np.maximum(core, SLOT_FLOOR * g)), np.inf)
    if SLOT_BARE is not None:
        out = np.where(fin & (g < SLOT_BARE * edge), 0.0, out)
    return out


def _on_floor(V, floor) -> np.ndarray:
    """The wall nodes on the floor (a body on the ground: where its wall meets the floor), to the STL's precision."""
    tol = 1e-6 * max(float(np.ptp(V, axis=0).max()), float(np.abs(V).max()), 1e-30)
    return np.abs(V[:, int(floor[0])] - float(floor[1])) <= tol


def _floor_gap(V, D, floor) -> np.ndarray:
    """The distance along each node's direction to the floor plane (inf for a direction away from it)."""
    ax, at, side = int(floor[0]), float(floor[1]), int(floor[2])
    above = np.maximum(side * (V[:, ax] - at), 0.0)
    down = -side * D[:, ax]
    return np.where(down > 1e-12, above / np.where(down > 1e-12, down, 1.0), np.inf)


#: THE STACK MEETS ANOTHER BOUNDARY PLANE (build's `meets`: an internal wall's opening caps; the ground under a body):
#: the wall's layers run straight into it, as every production layer mesher does - a node on the wall's rim in that
#: plane keeps its stack, grown along its direction turned INTO the plane, so the prisms' sides on the rim lie on the
#: plane (that boundary's own faces: a ring of quads per layer) and what is inside the ring of their tops is the
#: boundary's to close. No taper to the rim, no flat cells where the wall meets it. A rim node whose turned direction
#: leaves the visibility cone (the wall meets the plane at a shallow angle: about 25 degrees and under) has no layers
#: (the taper, as before); the stack in the plane is held to the room across the rim (the slot rule, LAD-cfd-26, on the
#: rim's own polygon); and a column whose top passes through the plane inside the rim is cut like a crossing.
#: a point this share of the first layer past the plane is through it
MEET_THROUGH_SHARE = 0.01


def _plane_frame(normal) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    nn = np.asarray(normal, float)
    nn = nn / max(float(np.linalg.norm(nn)), 1e-300)
    a = np.eye(3)[int(np.argmin(np.abs(nn)))]
    u = np.cross(nn, a)
    u /= max(float(np.linalg.norm(u)), 1e-300)
    return nn, u, np.cross(nn, u)


def _open_loops(T: np.ndarray, nodes: np.ndarray) -> list[np.ndarray]:
    """The loops of the wall's open edges (on one triangle only) with both ends among `nodes`; raises ValueError where
    they do not chain into simple loops (a rim that touches itself)."""
    E = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    k = np.sort(E, axis=1)
    _u, inv, cnt = np.unique(k, axis=0, return_inverse=True, return_counts=True)
    e = E[cnt[inv.ravel()] == 1]
    on = np.zeros(int(max(int(T.max()) + 1, int(np.max(nodes)) + 1 if len(nodes) else 1)), bool)
    on[np.asarray(nodes, np.int64)] = True
    e = e[on[e[:, 0]] & on[e[:, 1]]]
    nxt: dict[int, list[int]] = {}
    for a, b in e.tolist():
        nxt.setdefault(a, []).append(b)
        nxt.setdefault(b, []).append(a)
    if any(len(v) != 2 for v in nxt.values()):
        raise ValueError("the rim is not a set of simple loops")
    seen: set[int] = set()
    loops = []
    for s0 in sorted(nxt):
        if s0 in seen:
            continue
        loop, prev, cur = [s0], -1, s0
        seen.add(s0)
        while True:
            a, b = nxt[cur]
            nx = b if a == prev else a
            if nx == s0:
                break
            if nx in seen:
                raise ValueError("the rim is not a set of simple loops")
            loop.append(nx)
            seen.add(nx)
            prev, cur = cur, nx
        loops.append(np.array(loop, np.int64))
    return loops


def _inside_2d(q: np.ndarray, polys: list[np.ndarray]) -> np.ndarray:
    """Even-odd: which points q (k, 2) lie inside the loops (each (m, 2))."""
    q = np.asarray(q, float).reshape(-1, 2)
    odd = np.zeros(len(q), bool)
    for p in polys:
        a, b = p, np.roll(p, -1, axis=0)
        for (x1, y1), (x2, y2) in zip(a.tolist(), b.tolist(), strict=True):
            c = (y1 > q[:, 1]) != (y2 > q[:, 1])
            with np.errstate(divide="ignore", invalid="ignore"):
                xs = x1 + (q[:, 1] - y1) * (x2 - x1) / (y2 - y1)
            odd ^= c & (q[:, 0] < xs)
    return odd


def _meet_room(V: np.ndarray, D: np.ndarray, m: dict) -> np.ndarray:
    """The free distance in the plane from each of the meet's nodes along its (turned) direction to its own rim's
    other edges (inf where nothing is met): the room the stack has across the rim."""
    nn, u, v = _plane_frame(m["normal"])
    nodes = np.asarray(m["nodes"], np.int64)
    out = np.full(len(nodes), np.inf)
    segs = [(lp, np.roll(lp, -1)) for lp in m["loops"]]
    if not segs:
        return out
    A = np.concatenate([s[0] for s in segs])
    B = np.concatenate([s[1] for s in segs])
    a2 = np.c_[V[A] @ u, V[A] @ v]
    b2 = np.c_[V[B] @ u, V[B] @ v]
    p2 = np.c_[V[nodes] @ u, V[nodes] @ v]
    d2 = np.c_[D[nodes] @ u, D[nodes] @ v]
    for i in range(len(nodes)):
        e = b2 - a2
        den = d2[i, 0] * e[:, 1] - d2[i, 1] * e[:, 0]
        w = a2 - p2[i]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (w[:, 0] * e[:, 1] - w[:, 1] * e[:, 0]) / den
            r = (w[:, 0] * d2[i, 1] - w[:, 1] * d2[i, 0]) / den
        hit = (np.abs(den) > 1e-14) & (t > 1e-12) & (r >= 0) & (r <= 1) & (A != nodes[i]) & (B != nodes[i])
        if hit.any():
            out[i] = float(t[hit].min())
    return out


def _through_meets(stack: LayerStack) -> np.ndarray:
    """The live nodes whose top stands past a meet's plane (MEET_THROUGH_SHARE of the first layer) over the inside of
    that meet's rim or within the stack's height of the rim (a wall meeting the plane at a shallow angle: the columns
    next to the rim lean through the plane just beside it, 157702): their stack would lift the layer top through the
    boundary the plane is."""
    if not stack.meets or stack.n == 0:
        return np.zeros(0, np.int64)
    live = stack.live_nodes()
    top = stack.V[live] + stack.D[live] * (stack.s[live] * stack.H[-1])[:, None]
    tol = MEET_THROUGH_SHARE * float(stack.H[1])
    reach = float(stack.H[-1])
    out = []
    for m in stack.meets:
        nn, u, v = _plane_frame(m["normal"])
        sd = (top - m["origin"]) @ nn
        cand = np.where(sd > tol)[0]
        if not len(cand):
            continue
        polys = [np.c_[stack.V[lp] @ u, stack.V[lp] @ v] for lp in m["loops"]]
        q = np.c_[top[cand] @ u, top[cand] @ v]
        near = _inside_2d(q, polys)
        for p in polys:
            a, b = p, np.roll(p, -1, axis=0)
            ab = b - a
            for i in np.where(~near)[0]:
                t = np.clip(np.einsum("ij,ij->i", q[i] - a, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-300),
                            0.0, 1.0)
                if float(np.min(np.linalg.norm(a + t[:, None] * ab - q[i], axis=1))) <= reach:
                    near[i] = True
        out.append(live[cand[near]])
    return np.unique(np.concatenate(out)) if out else np.zeros(0, np.int64)


#: CFDREQ-56: the local plan's top layer sits this far under FLAT_TOP of the node's smallest wall face, and no node's
#: plan is more than LOCAL_PLAN_GRADE times its neighbour's (under NEIGHBOUR_RATIO, so the taper never fights it)
RULE_LOCAL_PLAN = "CFDREQ-56"
LOCAL_PLAN_MARGIN = 0.9
LOCAL_PLAN_GRADE = 1.3


#: LAD-cfd-tmp35, THE COUNT FROM THE SPOT'S OWN WIDTH, AND THE GROWTH BEFORE THE COUNT: on a wrapped wall a node's room was
#: FLAT_TOP of its SMALLEST face, so one sliver beside it decided its count (vehicle: node minimum 0.33 mm against a 3.1
#: mm median face). NODE_WIDTH "mean": the area-weighted mean width of the node's own faces. And where the asked count
#: does not fit under the cap at the asked growth, the growth is lowered toward GROWTH_FLOOR (first height kept: it
#: carries the y+) as far as that fits more layers over the wall (fit_growth), before layers are dropped
RULE_LOCAL_COUNT = "LAD-cfd-tmp35"
NODE_WIDTH = "mean"
GROWTH_FIT = True
GROWTH_FLOOR = 1.1

#: LAD-cfd-tmp36, THE ASKED COUNT IS KEPT SPOT BY SPOT; THE STACK IS MADE THINNER TO FIT: on a wrapped wall every column
#: keeps every asked layer, each height scaled down by the same share where the spot's cells are smaller than the plan's
#: (the first layer thinner there: its y+ is measured and said, with the all-y+ advice), so the top layer stays
#: FLAT_TOP of the spot's own width (node_width) and the stack about two of its cells deep. A column holds no layer only
#: where even that stack does not fit (a gap, a sharp inside corner, a column the checks took down) or its first layer
#: would be under KEEP_COUNT_MIN_SCALE of the planned one - there alone, said with where and how much (first_cells).
#: Before (tmp25) each spot kept the asked HEIGHTS and dropped layers: the plan's first layer was taller than the room
#: on most of a wrapped wall (a vehicle: planned 2.88 mm on 9.7 mm cells, wrapped cells 0.3-0.6 mm), so 72-99% of it
#: held one thin layer of the 3-7 asked (joined rerun, 5 Dec: 8 external parts)
RULE_KEEP_COUNT = "LAD-cfd-tmp36"
KEEP_COUNT_MIN_SCALE = 0.01
#: LAD-cfd-tmp40, THE STACK'S HEIGHT IS THE FLOW'S, HELD BY THE ROOM ROUND IT: on a count-kept wall (tmp36) the columns
#: get no cap from the width of the wall cell they stand on (no plan scale, no FLAT_TOP) - the stack is the planned
#: one (first height, growth, count) wherever it has room, and is held only by the rules that measure room and
#: smoothness: the gap to a facing wall (GAP_SHARE, the slot rule), inside corners (CONVERGE_SHARE), the neighbours
#: (NEIGHBOUR_RATIO, SLOPE_MAX), the top's own shape and the prism and face checks. Where a face between layer cells is
#: still past FAN_FACE_MAX once built, those columns step down to the width rule's height there alone
#: (_fan_local_undo). tmp36's width-scaled stack on a wrapped vehicle wall of 0.33 mm cells was about 0.13 mm tall
RULE_ROOM_CAP = "LAD-cfd-tmp40"
#: ...and the bare spots first_cells names (largest first)
BARE_SPOTS_SAID = 5
#: LAY-tmp1: the full-stack share is said against the count ASKED (build's `asked`), the count built apart
RULE_FULL_ASKED = "LAY-tmp1"


def node_width(V, T) -> np.ndarray:
    """(nv,) a node's wall width: NODE_WIDTH "mean" the area-weighted mean of its faces' widths (square root of the
    area), else the smallest of them; inf on a node in no face."""
    _nrm, area = _face_normals(np.asarray(V, float), np.asarray(T, np.int64))
    w = np.sqrt(np.maximum(area, 0.0))
    T = np.asarray(T, np.int64)
    if NODE_WIDTH != "mean":
        root = np.full(len(V), np.inf)
        np.minimum.at(root, T.ravel(), np.repeat(w, 3))
        return root
    num = np.zeros(len(V))
    den = np.zeros(len(V))
    np.add.at(num, T.ravel(), np.repeat(w * area, 3))
    np.add.at(den, T.ravel(), np.repeat(area, 3))
    return np.where(den > 0, num / np.maximum(den, 1e-300), np.inf)


def fit_growth(V, T, *, first: float, growth: float, n: int) -> tuple[float, dict]:
    """LAD-cfd-tmp35: the growth (asked down to GROWTH_FLOOR, in steps of 0.01) that holds the most layers over the
    wall's area under each node's room (LOCAL_PLAN_MARGIN x FLAT_TOP x node_width), the highest such growth on a tie;
    the asked growth when lowering gains nothing. Returns (growth, record)."""
    g0 = float(growth)
    if not GROWTH_FIT or n < 2 or first <= 0 or g0 <= GROWTH_FLOOR:
        return g0, {}
    V = np.asarray(V, float)
    T = np.asarray(T, np.int64)
    room = LOCAL_PLAN_MARGIN * FLAT_TOP * node_width(V, T)
    _nrm, area = _face_normals(V, T)
    na = np.zeros(len(V))
    np.add.at(na, T.ravel(), np.repeat(area / 3.0, 3))
    ok = np.isfinite(room) & (na > 0)
    room, na = room[ok], na[ok]

    def held(g):
        k = np.arange(n)
        tops = first * g ** k                                  # each layer's own height
        return np.clip(np.searchsorted(tops, room * (1 + 1e-9), side="right"), 1, n)
    best_g, best = g0, float((held(g0) * na).sum())
    g = g0
    while g - 0.01 >= GROWTH_FLOOR - 1e-9:
        g = round(g - 0.01, 4)
        v = float((held(g) * na).sum())
        if v > best * (1 + 1e-9):
            best_g, best = g, v
    tot = float(na.sum()) or 1.0
    k0, k1 = held(g0), held(best_g)
    return best_g, {"rule": RULE_LOCAL_COUNT, "asked": g0, "used": best_g,
                    "mean_layers_asked_growth": round(float((k0 * na).sum()) / tot, 3),
                    "mean_layers_used_growth": round(float((k1 * na).sum()) / tot, 3),
                    "full_share_used_growth": round(float(na[k1 >= n].sum()) / tot, 4)}


def local_plan_scale(V, T, *, first: float, growth: float, n: int, stepped: bool = False,
                     mean_width: bool = False) -> np.ndarray:
    """CFDREQ-56, THE PLAN THAT FOLLOWS THE LOCAL WALL SIZE (a wrapped wall: its triangles are far smaller on thin parts
    and edges than the body plan's, and a body-sized stack is cut nearly everywhere there - lab 30 Nov: the glider's
    full stack on 0% of its wall). Per node the share of the asked stack whose top layer is LOCAL_PLAN_MARGIN x
    FLAT_TOP of the node's smallest wall face's width (the square root of its area) - the same count and growth, every
    height scaled - graded so no node's share is over LOCAL_PLAN_GRADE x a neighbour's. 1 where the asked stack fits.
    `stepped` (LAD-cfd-tmp25): the whole asked layers whose top layer is within that bound, at their asked heights
    (one thinner layer where not even one is), counts graded one layer at a time. `mean_width` (LAD-cfd-tmp36): the
    node's room from its own faces' mean width (node_width), every asked layer kept and scaled."""
    V = np.asarray(V, dtype=float)
    T = np.asarray(T, dtype=np.int64)
    H = stack_heights(first, growth, n)
    if n <= 0 or len(H) < 2:
        return np.ones(len(V))
    top = float(H[-1] - H[-2])
    _nrm, area = _face_normals(V, T)
    root = np.full(len(V), np.inf)
    np.minimum.at(root, T.ravel(), np.repeat(np.sqrt(np.maximum(area, 0.0)), 3))
    if mean_width and not stepped:
        root = node_width(V, T)
    E = _edges(T)
    if stepped:
        root = node_width(V, T)               # LAD-cfd-tmp35: the spot's own width (NODE_WIDTH)
        room = LOCAL_PLAN_MARGIN * FLAT_TOP * np.where(np.isfinite(root), root, 1e300)
        if STEP_CAP_BY_DIFFERENCE:
            # LAD-cfd-tmp32: no cap on the column's own height - only on how it differs from its neighbours
            room = np.full(len(V), 1e300)
        return stepped_snap(H, scale_for_top(H, room, stepped=True), E)
    sp = np.minimum(1.0, LOCAL_PLAN_MARGIN * FLAT_TOP * root / max(top, 1e-300))
    for _ in range(2000):
        new = sp.copy()
        np.minimum.at(new, E[:, 0], LOCAL_PLAN_GRADE * sp[E[:, 1]])
        np.minimum.at(new, E[:, 1], LOCAL_PLAN_GRADE * sp[E[:, 0]])
        if np.allclose(new, sp):
            break
        sp = new
    return sp


def first_cells(stack: LayerStack, first: float) -> dict:
    """CFDREQ-56, WHAT THE WALL GOT: the first-cell height on the layered wall (by wall area, mm) against the one asked
    (`first`), and the share of the wall at the asked height (within 1%) and at half of it or more."""
    V, T = stack.V, stack.T
    _nrm, area = _face_normals(V, T)
    # CFDREQ-904: each node's own first layer (kept at the plan on a lowered column), over the one asked
    f_node = stack.heights(np.arange(len(V)))[:, 1] if stack.n else np.zeros(len(V))
    tri_s = (f_node[T].mean(axis=1) / max(float(stack.H[1]), 1e-300)) if len(T) and stack.n else np.zeros(len(T))
    h = tri_s * float(first)
    tot = max(float(area.sum()), 1e-300)
    lay = tri_s > 0
    out = {"rule": RULE_LOCAL_PLAN, "asked_mm": float(first),
           "area_at_ask_share": round(float(area[tri_s >= 0.99].sum() / tot), 4),
           "area_half_ask_share": round(float(area[tri_s >= 0.5].sum() / tot), 4),
           "area_layered_share": round(float(area[lay].sum() / tot), 4)}
    if lay.any():
        o = np.argsort(h[lay])
        c = np.cumsum(area[lay][o]) / float(area[lay].sum())
        for q in (10, 50, 90):
            out[f"first_p{q}_mm"] = round(float(h[lay][o][min(int(np.searchsorted(c, q / 100.0)), len(o) - 1)]), 6)
    if stack.n and len(T):
        # LAD-cfd-tmp40: the stack's whole height as built against the planned one - over the whole wall (a bare
        # triangle stands 0 tall): the middle value by area and the share with at least half the planned height
        top = stack.heights(np.arange(len(V)))[:, -1] * (stack.s > 0)
        tt = np.where(stack.layered, top[T].mean(axis=1), 0.0)
        planned = float(stack.H[-1])
        o = np.argsort(tt)
        c = np.cumsum(area[o]) / tot
        out["stack_planned_mm"] = round(planned, 6)
        out["stack_built_p50_mm"] = round(float(tt[o][min(int(np.searchsorted(c, 0.5)), len(o) - 1)]), 6)
        out["stack_half_height_share"] = round(float(area[tt >= 0.5 * planned * (1 - 1e-9)].sum() / tot), 4)
    if stack.n and (stack.varied or stack.record.get("keep_count_rule")):
        # LAD-cfd-tmp25: the wall by the layers built on it, spot by spot (a triangle by its fewest-layer corner);
        # LAD-cfd-tmp36: on a count-kept stack every layered spot holds them all - the rest is where none fits
        kt = np.where(stack.layered, stack.counts()[T].min(axis=1), 0)
        out["layers_asked"] = int(stack.n)
        out["by_count"] = {int(k): round(float(area[kt == k].sum() / tot), 4) for k in range(stack.n + 1)
                           if (kt == k).any()}
        if stack.record.get("keep_count_rule"):
            out["keep_count_rule"] = RULE_KEEP_COUNT
            out["bare_spots"] = bare_spots(V, T, kt == 0, area)
    if isinstance(stack.record.get("top_profile"), dict):
        # LAD-cfd-tmp42: where the lowered columns were re-spaced, and where they hold fewer layers or a thin top
        out["top_profile"] = stack.record["top_profile"]
    return out


def bare_spots(V, T, bare: np.ndarray, area: np.ndarray | None = None, most: int = BARE_SPOTS_SAID) -> dict:
    """LAD-cfd-tmp36: where the wall holds no layer - its triangles `bare` grouped by shared edges: {count, share of the
    wall's area, the largest `most` spots (centre in mm, share of the wall)}."""
    V = np.asarray(V, float)
    T = np.asarray(T, np.int64)
    bare = np.asarray(bare, bool)
    if area is None:
        _nrm, area = _face_normals(V, T)
    tot = max(float(np.sum(area)), 1e-300)
    idx = np.flatnonzero(bare)
    out = {"count": 0, "area_share": round(float(area[idx].sum() / tot), 4), "largest": []}
    if not len(idx):
        return out
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    t1, t2, _e = _pairs(T)
    both = bare[t1] & bare[t2]
    pos = np.full(len(T), -1, np.int64)
    pos[idx] = np.arange(len(idx))
    a, b = pos[t1[both]], pos[t2[both]]
    g = coo_matrix((np.ones(len(a)), (a, b)), shape=(len(idx), len(idx)))
    ncomp, lab = connected_components(g, directed=False)
    ar = np.bincount(lab, weights=area[idx], minlength=ncomp)
    cen = np.zeros((ncomp, 3))
    c_t = V[T[idx]].mean(axis=1)
    for k in range(3):
        cen[:, k] = np.bincount(lab, weights=c_t[:, k] * area[idx], minlength=ncomp) / np.maximum(ar, 1e-300)
    order = np.lexsort((cen[:, 2], cen[:, 1], cen[:, 0], -ar))[:int(most)]
    out["count"] = int(ncomp)
    out["largest"] = [{"at_mm": [round(float(x), 1) for x in cen[i]], "area_share": round(float(ar[i] / tot), 5)}
                      for i in order]
    return out


def _gap_cached(V, T, D, reach: float, gap_wall, gap_cache) -> np.ndarray:
    """_gap_limits, kept in `gap_cache` (a file path, or None) for a second ask on the same wall, directions and
    reach (LAD-cfd-tmp43: the cubes' cut asks before the layers do); a file for any other wall is ignored."""
    if gap_cache is None or gap_wall is not None:
        return _gap_limits(V, T, D, reach, gap_wall)
    import hashlib
    h = hashlib.sha256()
    for a in (np.ascontiguousarray(V, dtype=float), np.ascontiguousarray(T, dtype=np.int64),
              np.ascontiguousarray(D, dtype=float)):
        h.update(a.tobytes())
    h.update(repr(float(reach)).encode())
    key = h.hexdigest()
    p = Path(gap_cache)
    try:
        if p.is_file():
            with np.load(p) as z:
                if str(z["key"]) == key and len(z["gap"]) == len(V):
                    return np.asarray(z["gap"], dtype=float)
    except (OSError, ValueError, KeyError):
        pass
    gap = _gap_limits(V, T, D, reach, gap_wall)
    try:
        with open(p, "wb") as fh:
            np.savez(fh, key=np.array(key), gap=gap)
    except OSError:
        pass
    return gap


def _room_limits(V, T, D, E, total: float, rec: dict, *, gap_wall=None, floor=None, kept_meets=(),
                 gap_cache=None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(scale per node, slot-cut nodes, the gap that cut them): the stack held by its room alone - where two nodes'
    directions converge (CONVERGE_SHARE), where a ray meets the wall again or the floor (GAP_SHARE, the slot rule)
    and across a meet's rim. Every later rule only lowers these."""
    s = np.ones(len(V))
    slot_cut = np.zeros(len(V), bool)               # LAD-cfd-26 bound tighter than GAP_SHARE here
    slot_gap = np.full(len(V), np.inf)
    if total <= 0:
        return s, slot_cut, slot_gap
    d = V[E[:, 1]] - V[E[:, 0]]
    dn = D[E[:, 1]] - D[E[:, 0]]
    dd = np.einsum("ij,ij->i", d, dn)
    l2 = np.einsum("ij,ij->i", d, d)
    tstar = np.where(dd < 0, -l2 / np.where(dd < 0, dd, -1.0), np.inf)
    lim = np.minimum(1.0, CONVERGE_SHARE * tstar / total)
    np.minimum.at(s, E[:, 0], lim)
    np.minimum.at(s, E[:, 1], lim)
    edge = _node_edge(V, E)
    # the rays reach as far as a slot can bind: two stacks and the core
    reach = 3.0 * total if SLOT_CORE is None else max(3.0 * total, 2.0 * total + SLOT_CORE * float(edge.max()))
    gap = _gap_cached(V, T, D, reach, gap_wall, gap_cache)
    gaps = [(gap, 2.0)]
    if floor is not None:
        # the floor has no layers of its own: the core is what this stack leaves
        gaps.append((_floor_gap(V, D, floor), 1.0))
    for g_, sides in gaps:
        hs = _slot_height(g_, edge, sides)
        cut = hs < np.minimum(GAP_SHARE * g_, total) - 1e-12
        slot_cut |= cut
        slot_gap = np.where(cut, np.minimum(slot_gap, g_), slot_gap)
        s = np.minimum(s, hs / total)
    for m in kept_meets or ():
        # the room across the rim, in the plane: the slot rule on the rim's own polygon (stacks on both sides)
        room = _meet_room(V, D, m)
        hs = _slot_height(room, edge[m["nodes"]], 2.0)
        s[m["nodes"]] = np.minimum(s[m["nodes"]], hs / total)
        rec["meet_nodes_room_cut"] = rec.get("meet_nodes_room_cut", 0) + int((hs < total).sum())
    rec["nodes_cut_slot_core"] = int(slot_cut.sum())
    return s, slot_cut, slot_gap


#: LAD-cfd-tmp43, THE CUBES ARE CUT ON THE ROOM'S STACK, NOT THE PLAN'S (a switch: bodyfit_mesh.BAND_COUNTED_ON).
#: room_tops: per wall node the tallest column the builder can give it after its room rules (converging directions,
#: gaps, the floor, no direction) - every later rule only lowers a column, so the cut stood on it never reaches into
#: the layers, and the band no longer fills the difference between the plan's stack and the one the room allows
RULE_ROOM_TOPS = "LAD-cfd-tmp43"


def room_tops(V, T, *, first: float, growth: float, n: int, floor: tuple[int, float, int] | None = None,
              gap_cache=None, rec: dict | None = None) -> np.ndarray:
    """LAD-cfd-tmp43: (nv,) the tallest stack (mm) the builder's room rules leave each wall node (0 where it gets
    none: on the floor, no direction). Never under what build() makes there."""
    rec = {} if rec is None else rec
    V = np.asarray(V, dtype=float)
    T = np.asarray(T, dtype=np.int64)
    H = stack_heights(first, growth, n)
    total = float(H[-1])
    if n <= 0 or total <= 0 or not len(T):
        return np.zeros(len(V))
    D, visible = directions(V, T, rec)
    E = _edges(T)
    s, _cut, _gap = _room_limits(V, T, D, E, total, rec, floor=floor, gap_cache=gap_cache)
    if floor is not None:
        s[_on_floor(V, floor)] = 0.0
    s[~visible] = 0.0
    return np.clip(s, 0.0, 1.0) * total


#: CFDREQ-64 amended, THE TAPER TO A BARE FACE IS AS SHORT AS THE CELLS LET IT BE (16 Dec): where layers on chosen
#: faces meet a face asked bare, the column on the border stands at STEP_FOOT of its stack (as beside any bare node)
#: and the columns behind it rise from there by at most TAPER_RISE x their distance along the wall to the border - the
#: layer top slopes up at atan(TAPER_RISE) - so the taper is (1 - STEP_FOOT) x stack height / TAPER_RISE long, in as
#: many wall cells as that takes, and the stack stands full, its first layer the asked one, beyond it. The rise is the
#: flatness every top cell is held to (FLAT_TOP: a cell's height at most that share of its width), here for the cells
#: of the slope over one wall cell. Measured on the wing groups case (local OpenFOAM 11; worst non-orthogonality /
#: worst skewness / faces skewed past 3): no foot, the slope alone at a rise of 2.5 (68 deg) 67.7 / 3.88 / 1,331 -
#: the full stack leaning over the 90-degree end faces; 0.58 67.4 / 3.70 / 1,406; FLAT_TOP 68.1 / 3.55 / 293; 0.27
#: 67.0 / 2.93 / 0 over a 3.4 mm band. Before, STEP_FOOT then NEIGHBOUR_RATIO (1.5 a node) made a fixed ramp of about
#: 5 wall cells - 7.5 mm on the wing's F1/F4 border, its first layer thinner than asked all along it (66.8 / 2.93 / 0)
RULE_TAPER = "CFDREQ-64"
TAPER_RISE = FLAT_TOP


def taper_caps(V: np.ndarray, E: np.ndarray, s: np.ndarray, tops: np.ndarray, free: np.ndarray,
               rec: dict | None = None, rise: float | None = None) -> tuple[np.ndarray, np.ndarray]:
    """RULE_TAPER: (the scales `s` capped, the columns capped). A column beside a `free` (bare) node stands at most
    STEP_FOOT of its full top (`tops` is its top at scale s, mm); one behind it at most that plus `rise` (TAPER_RISE)
    x its distance along the wall to the nearest such border column; s is lowered in proportion (the column's own
    levels at a lower scale). Recorded: the rise, its angle and the columns capped."""
    s = np.asarray(s, dtype=float).copy()
    r = TAPER_RISE if rise is None else float(rise)
    free = np.asarray(free, dtype=bool)
    live = s > 0
    line = np.zeros(len(s), bool)
    if len(E):
        f0, f1 = free[E[:, 0]], free[E[:, 1]]
        line[E[f0 & live[E[:, 1]], 1]] = True
        line[E[f1 & live[E[:, 0]], 0]] = True
    d = wall_distance(V, E, line)
    full = np.where(live, np.asarray(tops, dtype=float) / np.maximum(s, 1e-300), 0.0)
    allow = STEP_FOOT * full + r * d
    over = live & np.isfinite(d) & (s * full > allow * (1.0 + 1e-9))
    s[over] = allow[over] / np.maximum(full[over], 1e-300)
    if rec is not None:
        rec.update(taper_rule=RULE_TAPER, taper_rise=float(r), taper_slope_deg=round(float(np.degrees(np.arctan(r))), 2),
                   taper_foot=float(STEP_FOOT), taper_columns_capped=int(over.sum()),
                   taper_border_columns=int(line.sum()))
    return s, over


def build(V, T, *, first: float, growth: float, n: int, rec: dict | None = None,
          gap_wall=None, floor: tuple[int, float, int] | None = None, bare_nodes=None,
          plan_scale=None, closing=None, meets=None, keep_first: bool | None = None,
          first_floor: float = 1.0, stepped: bool = False, keep_count: bool = False,
          room_cap: bool = False, top_profile: dict | None = None, gap_cache=None,
          asked: int | None = None, first_at=None, own=None, taper_to=None) -> LayerStack:
    """The stack on a closed wall (V, T facing into the fluid; millimetres). `gap_wall` (V, T): the surface the gap rays
    meet, when it is not the wall itself. `floor` (axis, place, +1 or -1 as the fluid is on the floor's + or - side):
    a body on the ground, its wall open where it meets the floor - the nodes on the floor get no layers (the stack
    tapers down to them as to a sharp edge) and the gap rays meet the floor as they meet the wall. `bare_nodes` (bool
    per wall node): any other nodes with no layers, the stack tapering to them the same way (an internal wall's rims,
    where staged caps close the filler surface; a wrapped wall's spots under checkMesh's bad cells, LAD-cfd-30). None:
    unchanged. `plan_scale` (float per wall node, 0..1): the stack's plan at each node as a share of the asked one
    (CFDREQ-56, a wrapped wall: local_plan_scale) - a cap on the node's scale before every other rule; None: the asked
    stack everywhere. `closing` (points, triangles): the triangles that close the filler surface beyond the stack (an
    internal wall's opening caps), a corner under len(V) the wall node, one at or past it `points[i - len(V)]`; the
    filler surface may not cross them either (LAD-cfd-25: 157383, 157702 - a wall meeting its opening almost along it
    lifts the layer top through the cap and no filler could fill). `meets` [{"nodes": wall node ids on the wall's
    open rim in a plane, "normal": the plane's normal out of the fluid, "origin": a point of it}]: THE STACK MEETS THAT
    PLANE (MEET_THROUGH_SHARE's rule above) - those nodes keep their stack, turned into the plane; the stack's
    `meet_rings()` are the loops the caller closes inside. A meet whose rim is not simple loops is dropped (its nodes
    bare, as `bare_nodes`). None: unchanged. `stepped` (LAD-cfd-tmp25, a wrapped wall): each column holds the whole
    asked layers that fit it, at their asked heights (RULE_STEPPED) - not every height scaled. `keep_count`
    (LAD-cfd-tmp36, a wrapped wall): every column keeps every asked layer, all its heights scaled to fit the spot (its
    room from its faces' mean width), none only under KEEP_COUNT_MIN_SCALE of the stack. `room_cap` (LAD-cfd-tmp40,
    with keep_count): no cap from the wall cell's width - the room rules alone hold the column. `top_profile`
    (LAD-cfd-tmp42, {"typed": whether the user typed the count}; not with `stepped`): a lowered column keeps the
    first height and is re-spaced so its last layer is near TOP_REL of its face's width (TopProfile). `gap_cache`: a
    file the gap rays are kept in for the same wall (LAD-cfd-tmp43). `asked` (LAY-tmp1): the count asked when the
    caller builds fewer (`n`, e.g. after a memory fit) - the full-stack share is said against it (RULE_FULL_ASKED);
    None: `n` is the count asked. `first_at` (per node): a thinner first layer's share at the marks (respaced). `own`
    ((nv, 2), CFDREQ-64): each node's group first layer (mm) and growth, its column that stack cut at its count
    (own_heights); None: the planned stack everywhere. `taper_to` (bool per node, CFDREQ-64): bare nodes the stack
    comes down to by its slope alone (taper_caps), as short as TAPER_RISE lets it, not by STEP_FOOT's ramp; None:
    every bare node as above."""
    rec = {} if rec is None else rec
    V = np.asarray(V, dtype=float)
    T = np.asarray(T, dtype=np.int64)
    H = stack_heights(first, growth, n)
    total = float(H[-1])
    stepped = bool(stepped) and n >= 2
    keep_count = bool(keep_count) and not stepped
    room_cap = bool(room_cap) and keep_count
    use_profile = top_profile is not None and not stepped and n >= 2
    if use_profile:
        # LAD-cfd-tmp42: the re-spaced column keeps its first layer itself; no kept-first table
        keep_first = False
        rec["top_profile_rule"] = RULE_TOP_PROFILE
    # a stepped stack's one thin layer may come down to ms of ONE asked layer, as a one-layer stack's does
    ms = MIN_SCALE * float(H[1]) / max(total, 1e-300) if stepped else MIN_SCALE
    if stepped:
        rec["stepped_rule"] = RULE_STEPPED
        keep_first = False
    if keep_count:
        # LAD-cfd-tmp36: the count kept, the heights scaled - down to KEEP_COUNT_MIN_SCALE of the stack before none
        ms = KEEP_COUNT_MIN_SCALE
        rec["keep_count_rule"] = RULE_KEEP_COUNT
        keep_first = False
    # CFDREQ-904: a lowered column keeps its first layer (`keep_first`: None = KEEP_FIRST)
    table = profile_table(H, keep_first, first_floor)
    rec["keep_first"] = table is not None
    if table is not None:
        rec["keep_first_share"] = round(float(first_floor), 4)
    D, visible = directions(V, T, rec)
    E = _edges(T)
    kept_meets: list[dict] = []
    meet_bare = np.zeros(len(V), bool)
    if meets:
        # the rim nodes' directions turned into their plane; judged by the cone on the turned direction
        fn_, _a = _face_normals(V, T)
        fh = fn_ / np.maximum(np.linalg.norm(fn_, axis=1)[:, None], 1e-300)
        on = np.zeros(len(V), bool)
        for m in meets:
            nodes = np.unique(np.asarray(m["nodes"], np.int64))
            try:
                loops = _open_loops(T, nodes)
            except ValueError:
                meet_bare[nodes] = True
                continue
            nn = _plane_frame(m["normal"])[0]
            d = D[nodes] - (D[nodes] @ nn)[:, None] * nn
            L = np.linalg.norm(d, axis=1)
            good = L > 1e-6
            D[nodes[good]] = d[good] / L[good, None]
            meet_bare[nodes[~good]] = True
            on[nodes] = True
            kept_meets.append({"nodes": nodes, "normal": nn, "origin": np.asarray(m["origin"], float),
                               "loops": loops})
        dots = np.einsum("tkj,tj->tk", D[T], fh)
        w = np.full(len(V), 2.0)
        for k in range(3):
            np.minimum.at(w, T[:, k], dots[:, k])
        visible = np.where(on, w >= VISIBLE_COS, visible)
        rec["meet_rule"] = RULE_MEET
        rec["meet_nodes"] = int(on.sum())
        rec["meet_nodes_out_of_cone"] = int((on & ~visible).sum())
        rec["meets_dropped"] = len(meets) - len(kept_meets)
    s, slot_cut, slot_gap = _room_limits(V, T, D, E, total, rec, gap_wall=gap_wall, floor=floor,
                                         kept_meets=kept_meets, gap_cache=gap_cache)
    if plan_scale is not None:
        # CFDREQ-56: the plan that follows the local wall size - a cap before every rule below
        sp = np.clip(np.asarray(plan_scale, dtype=float).reshape(-1), 0.0, 1.0)
        s = np.minimum(s, sp)
        rec["plan_scale_min"] = float(sp.min()) if len(sp) else 1.0
        rec["plan_scale_p50"] = float(np.median(sp)) if len(sp) else 1.0
    if floor is not None:
        on = _on_floor(V, floor)
        rec["nodes_on_ground"] = int(on.sum())
        for m in kept_meets:
            # a floor contact passed as a meet too (the ground's plane): its nodes keep their stack, in the plane
            on[m["nodes"]] = False
        s[on] = 0.0
    if bare_nodes is not None:
        # the caller's own nodes with no layers (an internal wall's rims where its staged caps close it): the stack
        # tapers down to them as to a sharp edge
        bare = np.asarray(bare_nodes, dtype=bool)
        s[bare] = 0.0
        rec["nodes_bare_asked"] = int(bare.sum())
    s[meet_bare] = 0.0
    s[~visible] = 0.0
    s[s < ms] = 0.0
    ratio_edges = None
    if taper_to is not None and n > 0:
        # CFDREQ-64 amended: the stack comes down to these bare faces over its own slope (taper_caps), its foot on the
        # border; the taper's edges are left out of the neighbour rules, so NEIGHBOUR_RATIO never stretches it
        free = np.asarray(taper_to, dtype=bool) & (s <= 0)
        planned = stepped_heights(H, s) if stepped else scaled_heights(H, s, table)
        tops = (own_heights(H, s, planned, own, stepped) if own is not None else planned)[:, -1]
        s, band = taper_caps(V, E, s, tops, free, rec)
        out = free | band
        E = E[~(out[E[:, 0]] | out[E[:, 1]])]
        ratio_edges = E
        s[s < ms] = 0.0
    ds =(SLOPE_MAX * np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1) / total) if total > 0 and SLOPE_MAX else None
    s = _ratio_limit(s, E, ds, stepped)
    s[s < ms] = 0.0
    s_in = s.copy()
    s = _shape_heights(V, T, D, s, H, E, rec, ds, table, stepped=stepped, ms=ms, mean_width=keep_count,
                       room_cap=room_cap)
    # LAD-cfd-tmp31: the heights the shape rules gave before tmp27 - what a column steps back down to where tmp27's
    # stack breaks the limit
    s_plain = None
    if FAN_LOCAL_UNDO and n > 0 and (SHAPE_NEVER_ZERO or (FAN_OUT_TOP and table is None and not stepped)):
        s_plain = _shape_heights(V, T, D, s_in, H, E, {}, ds, table, stepped=stepped, ms=ms, plain=True)
    del s_in
    forced = np.zeros(len(T), bool)                  # triangles made bare: a stair-step is left there

    def carries(s_):
        if STEPPED_ENDS:
            # LAD-cfd-tmp27: a triangle with a corner of no stack is bare - the stack ends in a step (two triangles a
            # band towards the filler), not in cells collapsed onto that corner
            return (s_[T] > 0).all(axis=1) & ~forced
        return (s_[T] > 0).any(axis=1) & ~forced
    profile = (TopProfile(H, node_width(V, T), E, bool((top_profile or {}).get("typed")))
               if use_profile else None)
    stack = LayerStack(V=V, T=T, D=D, s=s, H=H, layered=carries(s), record=rec, meets=kept_meets or None,
                       table=table, stepped=stepped, profile=profile,
                       # VER-mark10 built: a thinner first layer at a mark (every prism checked with it, as any)
                       first_at=None if first_at is None else np.asarray(first_at, dtype=float),
                       # CFDREQ-64: each group's column its own stack, cut at its count (own_heights)
                       own=None if own is None else np.asarray(own, dtype=float).reshape(-1, 2),
                       ratio_edges=ratio_edges)
    # every prism checked as it is built; a failing prism's column is lowered (PRISM_CUT), and on the last pass a
    # triangle with a failing prism is bare
    for it in range(MAX_REPAIRS):
        if not stack.layered.any() or n == 0:
            break
        P = stack.points()
        ids = stack.column_ids()
        tl = np.where(stack.layered)[0]
        bad = np.zeros(len(tl), bool)
        for k in range(n):
            P0 = P[ids[T[tl], k]]
            P1 = P[ids[T[tl], k + 1]]
            # a level over every corner's column (a stepped stack) is no prism
            bad |= (ids[T[tl], k] != ids[T[tl], k + 1]).any(axis=1) & ~_prism_ok(P0, P1)
        rec[f"prisms_failed_pass_{it}"] = int(bad.sum())
        if not bad.any():
            break
        if it == MAX_REPAIRS - 1:
            forced[tl[bad]] = True
            stack.layered = carries(stack.s)
            break
        nodes = np.unique(T[tl[bad]].ravel())
        stack.s[nodes] *= PRISM_CUT
        stack.s[stack.s < ms] = 0.0
        stack.s = _ratio_limit(stack.s, E, ds, stepped)
        stack.s[stack.s < ms] = 0.0
        if stepped:
            stack.s = stepped_snap(H, stack.s, E)
        stack.layered = carries(stack.s)
    # the faces between layer cells checked as checkMesh will: a face out of square past CELL_ANGLE_MAX lowers the
    # columns of its two cells (down to a collapsed column, whose cells are pyramids and tetrahedra)
    lowered = 0
    faces_now = _FaceCheck()
    sharp_nodes = np.zeros(len(V), bool)
    sharp_edges: list[np.ndarray] = []
    for it in range(CELL_ANGLE_PASSES):
        if n == 0 or not stack.layered.any():
            break
        # cell_angles' faces of the stack and of the stack squashed flat - what the wall's own triangles give (a
        # skewed wall triangle pair is out of square at any height, and no lowering mends it); measured again only
        # next to the columns the last pass changed (_FaceCheck)
        faces_now.update(stack)
        if SHARP_EDGE_BARE[0]:
            # LAD-cfd-tmp84: an edge too sharp for any stack height - its nodes get no layers, the stack tapers to it
            se = faces_now.sharp_edges()
            fresh = np.unique(se.ravel()) if len(se) else np.zeros(0, dtype=np.int64)
            fresh = fresh[stack.s[fresh] > 0]
            if len(fresh):
                sharp_nodes[fresh] = True
                sharp_edges.append(se)
                stack.s[fresh] = 0.0
                stack.s = _ratio_limit(stack.s, E, ds, stepped)
                stack.s[stack.s < ms] = 0.0
                if stepped:
                    stack.s = stepped_snap(H, stack.s, E)
                stack.layered = carries(stack.s)
                faces_now.update(stack)
        # side faces (angle and skewness) and level faces (skewness): brought to an even height across the face
        w, nbad, level_over = faces_now.bad(T)
        # a level face (between two levels of one column) whose columns fan out (a convex edge) tilts more the higher
        # it stands: past LEVEL_ANGLE_MAX and more than the squashed stack's angle, its triangle's columns are lowered
        # alike (LEVEL_FACE_CHECK); measured, kept and re-measured like the other faces (_FaceCheck)
        cols, nlvl = faces_now.level_bad(T)
        if it == 0:
            rec["cell_angle_level_faces_over"] = level_over
        rec[f"cell_angle_bad_pass_{it}"] = nbad
        rec[f"cell_angle_level_bad_pass_{it}"] = nlvl
        if not nbad and not nlvl:
            break
        before = stack.s.copy()
        if nlvl:
            stack.s[cols] *= PRISM_CUT
        # the two cells' columns brought towards the lowest of them (an even height across the face is what squares
        # it; lowering every column alike keeps the same shape, only smaller)
        sw = stack.s[w]
        live = sw > 0
        low = np.where(live, sw, np.inf).min(axis=1, keepdims=True)
        target = np.where(live & (sw > low), np.maximum(low, PRISM_CUT * sw), sw)
        np.minimum.at(stack.s, w.ravel(), target.ravel())
        lowered += int((stack.s < before).sum())
        stack.s[stack.s < ms] = 0.0
        stack.s = _ratio_limit(stack.s, E, ds, stepped)
        stack.s[stack.s < ms] = 0.0
        if stepped:
            stack.s = stepped_snap(H, stack.s, E)
        stack.layered = carries(stack.s)
    rec["nodes_lowered_cell_angle"] = int(lowered)
    del faces_now
    if sharp_nodes.any():
        _sharp_edge_record(V, np.unique(np.sort(np.vstack(sharp_edges), axis=1), axis=0), sharp_nodes, rec)
    if s_plain is not None:
        _fan_local_undo(stack, s_plain, E, ds, ms, carries, rec)
    _PAIRS_LAST[:] = [None, None]
    stack.bands = step_bands(stack, rec)
    # the filler surface may not cross itself: where it does (two layer tops meeting across a slot, a top through a
    # step), the stack is cut on the triangles involved, and a node cut under ms has no layers
    prev_at: np.ndarray | None = None
    for it in range(UNTANGLE_PASSES):
        if not stack.layered.any() or n == 0:
            break
        Pf, F = stack.filler_surface()
        if closing is not None:
            cT = np.asarray(closing[1], dtype=np.int64)
            cT = np.where(cT < len(V), cT, cT - len(V) + len(Pf))
            bad = crossing_triangles(np.vstack([Pf, np.asarray(closing[0], float).reshape(-1, 3)]), np.vstack([F, cT]))
            bad = bad[bad < len(F)]                 # a cap is not the stack's: the triangles crossing it are cut
        else:
            bad = crossing_triangles(Pf, F)
        rec[f"filler_crossings_pass_{it}"] = int(len(bad))
        through = _through_meets(stack) if kept_meets else np.zeros(0, np.int64)
        if kept_meets:
            rec[f"meet_through_pass_{it}"] = int(len(through))
        if not len(bad) and not len(through):
            break
        # the crossing triangles' corners: when the last cut moved none of them, the crossing is not the stack's (the
        # wall itself, LAD-cfd-tmp8) - cutting the same columns again would only thin the layers round it
        at = np.sort(Pf[F[bad]].reshape(-1, 3).round(9), axis=0)
        if not len(through) and prev_at is not None and at.shape == prev_at.shape and np.array_equal(at, prev_at):
            rec["filler_crossings_not_the_stack"] = int(len(bad))
            break
        prev_at = at
        owners = _owners_of_filler(stack)[bad]
        nodes = np.unique(np.concatenate([stack.T[owners].ravel(), through]))
        stack.s[nodes] *= UNTANGLE_CUT
        stack.s[stack.s < ms] = 0.0
        stack.s = _ratio_limit(stack.s, E, ds, stepped)
        stack.s[stack.s < ms] = 0.0
        if stepped:
            stack.s = stepped_snap(H, stack.s, E)
        stack.layered = carries(stack.s)
        P = stack.points()
        ids = stack.column_ids()
        tl = np.where(stack.layered)[0]
        bad_p = np.zeros(len(tl), bool)
        for k in range(n):
            bad_p |= (ids[T[tl], k] != ids[T[tl], k + 1]).any(axis=1) & ~_prism_ok(P[ids[T[tl], k]], P[ids[T[tl], k + 1]])
        forced[tl[bad_p]] = True
        stack.layered = carries(stack.s)
    # a node left in no layered triangle has no column
    used = np.zeros(len(V), bool)
    used[T[stack.layered].ravel()] = True
    stack.s = np.where(used, stack.s, 0.0)
    _, area = _face_normals(V, T)
    tot = float(area.sum()) or 1.0
    smin = stack.s[T].min(axis=1)
    smax = stack.s[T].max(axis=1)
    rec["wall_bare_share"] = float(area[~stack.layered].sum() / tot)
    rec["wall_collapsed_share"] = float(area[stack.layered & (smin == 0) & (smax > 0)].sum() / tot)
    rec["wall_stepped_share"] = float(area[forced].sum() / tot)
    # LAY-tmp1: ONE "FULL STACK" - against the count asked, everywhere it is said. The share with every BUILT layer is
    # kept apart (wall_full_built_share) beside the count built: a stack built short of the asked count has no full
    # stack (a hull of 5 Dec: "58.6% full" at the 12 built of 15 asked, 0.14% by the census at 15)
    full_built = float(area[stack.layered & (smin >= 0.999)].sum() / tot)
    n_asked = max(int(asked or n), int(n))
    rec["full_stack_rule"] = RULE_FULL_ASKED
    rec["stack_layers_asked"] = n_asked
    rec["stack_layers_built"] = int(n)
    rec["wall_full_built_share"] = full_built
    rec["wall_full_stack_share"] = full_built if int(n) >= n_asked else 0.0
    rec["wall_reduced_share"] = float(area[stack.layered & (smin < 0.999)].sum() / tot)
    rec["layers_said"] = layers_said(stack, area, n_asked)
    rec["prisms"] = int(stack.prism_live().sum())
    # LAD-cfd-26 for the user and the first-cell judgement: where a slot thinned the layers or left them out, how
    # thin, and the widest gap that did it ("in gaps narrower than about N mm the layers are thinner")
    in_slot = slot_cut[T].any(axis=1)
    live = slot_cut & (stack.s > 0)
    rec["slot_rule"] = RULE_SLOT
    rec["wall_slot_thinned_share"] = float(area[in_slot & stack.layered & (smin < 0.999)].sum() / tot)
    rec["wall_slot_bare_share"] = float(area[in_slot & (smax == 0)].sum() / tot)
    rec["slot_scale_min"] = float(stack.s[live].min()) if live.any() else None
    rec["slot_first_layer_min_mm"] = (float(stack.heights(np.flatnonzero(live))[:, 1].min())
                                      if live.any() and n else None)
    if n:
        # CFDREQ-904: the wall whose first layer is the planned one (within 1%), every layer there
        f_node = stack.heights(np.arange(len(V)))[:, 1]
        kept = stack.layered & (f_node[T].min(axis=1) >= 0.99 * float(H[1]))
        rec["wall_first_kept_share"] = float(area[kept].sum() / tot)
    rec["slot_gap_max_mm"] = float(slot_gap[slot_cut].max()) if slot_cut.any() else None
    if stack.profile is not None:
        rec["top_profile"] = stack.profile.summary(V, T, stack.layered, stack.s)
    return stack


#: LAY-tmp2, THE STACK SAID ONE WAY, BY COUNT AGAINST THE COUNT ASKED (the census's built_layers definition,
#: LAY-tmp1): per wall triangle, the layers its prisms hold - the fewest of its corners' columns, 0 where it carries
#: none; the share of the wall with at least half the asked count (half rounded up) and with every asked layer.
RULE_LAYERS_SAID = "LAY-tmp2"


def layers_said(stack: LayerStack, area: np.ndarray, asked: int) -> dict:
    """LAY-tmp2: {asked, built (the count the builder was given), median_built (by wall area), half_of_asked,
    covered_share (at least one layer), half_share, full_share, words} - shares of the wall's area, 0..1."""
    n = int(stack.n)
    want = max(int(asked or 0), n)
    area = np.asarray(area, float)
    tot = float(area.sum()) or 1.0
    if n <= 0 or not len(stack.T):
        cnt = np.zeros(len(stack.T), np.int64)
    else:
        cnt = np.where(stack.layered, stack.counts()[stack.T].min(axis=1), 0)
    half = (want + 1) // 2 if want > 0 else 0
    order = np.argsort(cnt, kind="stable")
    acc = np.cumsum(area[order])
    med = int(cnt[order][int(np.searchsorted(acc, 0.5 * acc[-1]))]) if len(acc) and acc[-1] > 0 else 0
    covered = float(area[cnt >= 1].sum() / tot)
    half_share = float(area[cnt >= half].sum() / tot) if want > 0 else 0.0
    full_share = float(area[cnt >= want].sum() / tot) if want > 0 else 0.0
    words = (f"{want} layers asked, {n} built; {100 * half_share:.0f}% of the wall has at least {half}, "
             f"{100 * full_share:.0f}% has all {want}" if want > 0 else "no layers asked")
    if want > 0 and covered < 0.999:
        words += f"; {100 * (1 - covered):.0f}% of the wall has none"
    return {"rule": RULE_LAYERS_SAID, "asked": want, "built": n, "median_built": med, "half_of_asked": half,
            "covered_share": round(covered, 4), "half_share": round(half_share, 4),
            "full_share": round(full_share, 4), "words": words}


def fill_angles(Pall: np.ndarray, tets: np.ndarray, stack: LayerStack | None = None) -> np.ndarray:
    """The out-of-square angle (degrees) of the filler's own faces: every face two of its tetrahedra share (the line
    between their centroids against the face's normal) and, with `stack`, every face a tetrahedron stands on the
    layer top with (against the centre of the top prism under it). `tets` (m, 4) index `Pall`, whose first points are
    the stack's own (`points()`)."""
    tets = np.asarray(tets, dtype=np.int64).reshape(-1, 4)
    if not len(tets):
        return np.zeros(0)
    cen = Pall[tets].mean(axis=1)
    fv = np.concatenate([tets[:, [1, 2, 3]], tets[:, [0, 2, 3]], tets[:, [0, 1, 3]], tets[:, [0, 1, 2]]])
    owner = np.tile(np.arange(len(tets)), 4)
    key = np.sort(fv, axis=1)
    order = np.lexsort(key.T[::-1])
    key, fv, owner = key[order], fv[order], owner[order]
    same = np.zeros(len(key), bool)
    same[:-1] = (key[1:] == key[:-1]).all(axis=1)
    i = np.nonzero(same)[0]
    f = fv[i]
    nrm = np.cross(Pall[f[:, 1]] - Pall[f[:, 0]], Pall[f[:, 2]] - Pall[f[:, 0]])
    out = [_angle(nrm, cen[owner[i + 1]] - cen[owner[i]])]
    if stack is not None and stack.n and stack.layered.any():
        single = np.ones(len(key), bool)
        single[i] = False
        single[i + 1] = False
        ids = stack.column_ids()
        tl = np.where(stack.layered)[0]
        tops = ids[stack.T[tl]][:, :, stack.n]
        P = stack.points()
        pc = 0.5 * (P[tops].mean(axis=1) + P[ids[stack.T[tl]][:, :, stack.n - 1]].mean(axis=1))
        tk = np.sort(tops, axis=1)
        to = np.lexsort(tk.T[::-1])
        tk, pc = tk[to], pc[to]
        sk = key[single]
        # each single face found among the layer tops (sorted rows: a search on the packed key)
        big = np.int64(max(int(Pall.shape[0]), 1))
        pk = (tk[:, 0] * big + tk[:, 1]) * big + tk[:, 2]
        qk = (sk[:, 0] * big + sk[:, 1]) * big + sk[:, 2]
        pos = np.minimum(np.searchsorted(pk, qk), max(len(pk) - 1, 0))
        hit = (pk[pos] == qk) if len(pk) else np.zeros(len(qk), bool)
        fs = fv[single][hit]
        nrm = np.cross(Pall[fs[:, 1]] - Pall[fs[:, 0]], Pall[fs[:, 2]] - Pall[fs[:, 0]])
        out.append(_angle(nrm, cen[owner[single][hit]] - pc[pos[hit]]))
    return np.concatenate(out)


# #
# the stitch: prisms + filler cells -> one polyMesh
# #

def _rows_of(tets, prisms, split: np.ndarray, cells: dict | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(faces (F, 4) padded with -1, owning cell (F,)) of every cell: tets first (cells 0..), then prisms. `split`
    (m, 3) bool: the prism's side on edge (a,b), (b,c), (c,a) is two triangles (a0, b0, b1), (a0, b1, a1). `cells`
    (`LayerStack.step_cells`): prisms grouped into cells, sides skipped and the bands' step triangles instead."""
    nt = len(tets)
    if cells is not None and cells.get("live") is not None and len(prisms):
        # LAD-cfd-tmp25: a stepped stack's levels over its corners' counts are no prism
        lv_ = np.asarray(cells["live"], bool)
        prisms, split = prisms[lv_], split[lv_]
        cells = {**cells, "cell_of": cells["cell_of"][lv_], "skip": cells["skip"][lv_]}
    if cells is not None:
        split = split & ~cells["skip"]
    extra = cells["extra"] if cells is not None else np.zeros((0, 3), dtype=np.int64)
    extra_cell = cells["extra_cell"] if cells is not None else np.zeros(0, dtype=np.int64)
    pc = nt + (np.arange(len(prisms)) if cells is None else cells["cell_of"]) if len(prisms) else np.zeros(0, np.int64)
    it = _index_dtype(tets, prisms, extra, pc)
    sides = []
    if len(prisms):
        for j in range(3):
            sp = split[:, j]
            q = ~sp if cells is None else ~(split[:, j] | cells["skip"][:, j])
            sides.append((sp, q))
    size = 4 * nt + (2 * len(prisms) if len(prisms) else 0) + len(extra)
    size += sum(2 * int(sp.sum()) + int(q.sum()) for sp, q in sides)
    R: np.ndarray = np.full((size, 4), -1, dtype=it)
    O: np.ndarray = np.empty(size, dtype=it)
    at = [0]

    def add(cols, o, sel=None):
        k = len(cols[0]) if sel is None else int(sel.sum())
        if not k:
            return
        s = slice(at[0], at[0] + k)
        for j, col in enumerate(cols):
            R[s, j] = col if sel is None else col[sel]
        O[s] = o if sel is None else o[sel]
        at[0] += k
    for f in ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)):
        if nt:
            add([tets[:, j] for j in f], np.arange(nt))
    if len(prisms):
        a, b, c, a1, b1, c1 = (prisms[:, j] for j in range(6))
        add([a, c, b], pc)
        add([a1, b1, c1], pc)
        for (sp, q), (x0, y0, y1, x1) in zip(sides, ((a, b, b1, a1), (b, c, c1, b1), (c, a, a1, c1)), strict=True):
            if sp.any():
                add([x0, y0, y1], pc, sp)
                add([x0, y1, x1], pc, sp)
            if q.any():
                add([x0, y0, y1, x1], pc, q)
    if len(extra):
        add([extra[:, j] for j in range(3)], nt + extra_cell)
    return _without_collapsed(R, O)


def _index_dtype(*arrays) -> type:
    """int32 when every point and cell number fits (half the memory of the stitch's tables), else int64."""
    top = max([int(np.max(a)) for a in arrays if np.size(a)] + [0])
    return np.int32 if top < np.iinfo(np.int32).max - 1 else np.int64


def _without_collapsed(R: np.ndarray, O: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Face rows with a repeated point (a collapsed column's corner) made plain: a quad with one repeat is a
    triangle, a face with fewer than three points is dropped. The rows made plain go after the others, in order."""
    pad = R < 0
    rep_ = np.zeros(len(R), bool)
    for i in range(4):
        for j in range(i + 1, 4):
            rep_ |= (R[:, i] == R[:, j]) & ~pad[:, i] & ~pad[:, j]
    if not rep_.any():
        return R, O
    keep = ~rep_
    Rr, Or = R[rep_], O[rep_]
    # a point is dropped where it is padding or repeats a point before it in the row; the rest keep their order
    drop = Rr < 0
    for j in range(1, 4):
        for i in range(j):
            drop[:, j] |= Rr[:, j] == Rr[:, i]
    place = np.argsort(drop, axis=1, kind="stable")
    fixed = np.take_along_axis(Rr, place, axis=1)
    cnt = (~drop).sum(axis=1)
    fixed[np.arange(4)[None, :] >= cnt[:, None]] = -1
    ok = cnt >= 3
    fixed, Or = fixed[ok], Or[ok]
    # the kept rows moved up in place, a block at a time (a row only ever moves to a lower place), then the plain ones
    w = 0
    for s in range(0, len(R), BLOCK_ROWS):
        kb = np.where(keep[s:s + BLOCK_ROWS])[0] + s
        R[w:w + len(kb)] = R[kb]
        O[w:w + len(kb)] = O[kb]
        w += len(kb)
    R[w:w + len(fixed)] = fixed
    O[w:w + len(fixed)] = Or
    return R[:w + len(fixed)], O[:w + len(fixed)]


def stitch(P, tets, prisms, split: np.ndarray, patch_of, cells: dict | None = None) -> dict:
    """Match every cell face (prisms and the filler's tets over the same points P) into one polyMesh topology:
    {faces (F,4) -1 padded, owner, neighbour (-1 boundary), patch (-1 internal), problems}. `patch_of(rows)` ->
    patch index per boundary face row ((k,4) padded), -1 when a boundary face lies where no patch is."""
    R, O = _rows_of(tets, prisms, split, cells)
    key = R.copy()
    key[key < 0] = np.iinfo(key.dtype).max
    key.sort(axis=1)
    order = np.lexsort(key.T[::-1])
    start = np.ones(len(order), bool)
    for s in range(1, len(order), BLOCK_ROWS):
        e = min(s + BLOCK_ROWS, len(order))
        start[s:e] = np.any(key[order[s:e]] != key[order[s - 1:e - 1]], axis=1)
    del key
    gid = np.cumsum(start) - 1
    size = np.bincount(gid)
    first = order[start]
    gs = size[gid[start]]
    del gid, size
    second = np.where(gs >= 2, order[np.minimum(np.where(start)[0] + 1, len(order) - 1)], -1)
    del order, start
    pair = gs == 2
    a, b = first[pair], second[pair]
    del second
    inside = O[a] == O[b]           # between two levels of one band cell: not a face
    a, b = a[~inside], b[~inside]
    oa, ob = O[a], O[b]
    single = first[gs == 1]
    del first
    # the faces: a shared face as its lower cell has it, then the boundary faces (filled in place, no copies)
    na = len(a)
    faces = np.empty((na + len(single), R.shape[1]), dtype=R.dtype)
    faces[:na] = R[a]
    swap = np.where(oa > ob)[0]
    faces[swap] = R[b[swap]]
    faces[na:] = R[single]
    del R, a, b, swap
    owner = np.concatenate([np.minimum(oa, ob), O[single]])
    neighbour = np.concatenate([np.maximum(oa, ob), np.full(len(single), -1, dtype=O.dtype)])
    del oa, ob
    bpatch = np.asarray(patch_of(faces[na:]), dtype=np.int64)
    patch = np.concatenate([np.full(na, -1), bpatch])
    return {"faces": faces, "owner": owner, "neighbour": neighbour, "patch": patch,
            "problems": {"faces_shared_by_3_or_more": int((gs > 2).sum()),
                         "boundary_faces_off_every_patch": int((bpatch < 0).sum())}}


def _orient(P, faces, owner, cc, inplace: bool = False) -> np.ndarray:
    """faces turned so each normal points out of its owner cell (Newell normal against the owner's centre), a block
    of BLOCK_ROWS faces at a time (`inplace`: in `faces` itself)."""
    W = faces.shape[1]
    out = faces if inplace else faces.copy()
    for s in range(0, len(faces), BLOCK_ROWS):
        fb = faces[s:s + BLOCK_ROWS].copy() if inplace else faces[s:s + BLOCK_ROWS]
        n = np.zeros((len(fb), 3))
        ln = (fb >= 0).sum(axis=1)
        F = np.where(fb < 0, fb[:, :1], fb)
        for k in range(W):
            p = P[F[:, k]]
            nxt = np.where(((k + 1) < ln)[:, None], P[F[:, (k + 1) % W]], P[F[:, 0]])
            n += np.where((k < ln)[:, None], np.cross(p, nxt), 0.0)
        fc = np.where((fb >= 0)[:, :, None], P[F], 0.0).sum(axis=1) / ln[:, None]
        flip = np.einsum("ij,ij->i", n, fc - cc[owner[s:s + BLOCK_ROWS]]) < 0
        ob = out[s:s + BLOCK_ROWS]
        for L in np.unique(ln[flip]):
            sel = flip & (ln == L)
            ob[sel, :L] = fb[sel][:, L - 1::-1]
    return out


def _with_hanging(faces: np.ndarray, hanging: dict) -> np.ndarray:
    """faces with the hanging points put on the edges they sit on (u -> v consecutive in a face: the points between)."""
    if not hanging:
        return faces
    ends = np.array(sorted({u for u, _v in hanging}), dtype=np.int64)
    cand = np.where(np.isin(faces, ends).sum(axis=1) >= 2)[0]
    grown: dict = {}
    for i in cand.tolist():
        r = [int(x) for x in faces[i] if x >= 0]
        new = []
        for k, u in enumerate(r):
            new.append(u)
            new += hanging.get((u, r[(k + 1) % len(r)]), [])
        if len(new) > len(r):
            grown[i] = new
    if not grown:
        return faces
    W = max(faces.shape[1], max(len(v) for v in grown.values()))
    out = np.full((len(faces), W), -1, dtype=faces.dtype)
    out[:, :faces.shape[1]] = faces
    for i, r in grown.items():
        out[i, :len(r)] = r
    return out


#: LAD-cfd-906 (placeholder id), ONE FACE BETWEEN TWO MERGED LAYER CELLS. A fan cell (COLLAPSED_ONE_CELL: one cell wall
#: to top) or a band cell of the step meets its neighbour through one level face per level - n thin faces stacked up the
#: column. checkMesh reads each by itself: the line between the two cells' centres crosses the column at about half its
#: height, far from the top level's face centre, against that face's own height (a tenth of the column): the Windsor
#: body's fan cells read 7.44 (every one of its 312 faces past 4 was such a face, 1.2 mm columns in ten 0.12 mm levels;
#: kp505 10.27; lab, 3 Dec). Written as the one face they are (the column's points round it, the levels' points on its
#: sides) the face centre is the column's middle. Only where the levels' faces lie within MERGE_PLANE_DEG of one plane.
MERGE_SHARED_FACES = True
MERGE_PLANE_DEG = 10.0


def _loop_of(members: list[list[int]]) -> list[int] | None:
    """The one boundary loop of faces (each a point loop, all wound the same way) that tile a strip: their edges with
    the shared ones taken out, chained. None when they do not make one simple loop."""
    out: dict[int, int] = {}
    seen: set[tuple[int, int]] = set()
    for f in members:
        for k, u in enumerate(f):
            v = f[(k + 1) % len(f)]
            if u == v:
                continue
            seen.add((u, v))
    for u, v in seen:
        if (v, u) in seen:
            continue
        if u in out:
            return None
        out[u] = v
    if not out:
        return None
    start = next(iter(out))
    loop = [start]
    while True:
        nxt = out.get(loop[-1])
        if nxt is None:
            return None
        if nxt == start:
            break
        if len(loop) > len(out):
            return None
        loop.append(nxt)
    return loop if len(loop) == len(out) else None


def merge_shared_faces(P, faces: np.ndarray, own: np.ndarray, nei: np.ndarray, first_layer_cell: int,
                       rec: dict | None = None) -> np.ndarray:
    """LAD-cfd-906: per pair of layer cells (both numbered from `first_layer_cell`) that share more than one face, those
    faces as one (written in the first's row; the others' rows emptied to -1, for the caller to drop) when they tile
    one simple loop within MERGE_PLANE_DEG of one plane. `faces` oriented out of their owner. Returns the faces (wider
    when a merged face needs it)."""
    if not MERGE_SHARED_FACES or not len(faces):
        return faces
    inner = np.where((nei >= first_layer_cell) & (own >= first_layer_cell))[0]
    if not len(inner):
        return faces
    key = own[inner].astype(np.int64) * (int(nei.max()) + 1) + nei[inner]
    order = np.argsort(key, kind="stable")
    ks = key[order]
    cut = np.flatnonzero(np.diff(ks)) + 1
    groups = [g for g in np.split(inner[order], cut) if len(g) > 1]
    merged: dict[int, list[int]] = {}
    drop: list[int] = []
    cos_min = np.cos(np.radians(MERGE_PLANE_DEG))
    for g in groups:
        members = [[int(x) for x in faces[i] if x >= 0] for i in g]
        nrm = np.asarray([0.5 * np.cross(P[f], np.roll(P[f], -1, axis=0)).sum(axis=0) for f in members])
        tot = nrm.sum(axis=0)
        lt = float(np.linalg.norm(tot))
        ln = np.linalg.norm(nrm, axis=1)
        live = ln > 1e-12 * max(lt, 1e-300)
        if lt <= 0 or (nrm[live] @ tot < cos_min * ln[live] * lt).any():
            continue
        loop = _loop_of(members)
        if loop is None or len(set(loop)) != len(loop):
            continue
        merged[int(g[0])] = loop
        drop += [int(i) for i in g[1:]]
    if rec is not None:
        rec["merged_shared_faces"] = {"rule": "LAD-cfd-906", "groups": len(merged), "faces_merged": len(merged) + len(drop)}
    if not merged:
        return faces
    W = max(faces.shape[1], max(len(v) for v in merged.values()))
    out = faces if W == faces.shape[1] else np.full((len(faces), W), -1, dtype=faces.dtype)
    if out is not faces:
        out[:, :faces.shape[1]] = faces
    for i, r in merged.items():
        out[i, :] = -1
        out[i, :len(r)] = r
    out[np.asarray(drop, dtype=np.int64)] = -1
    return out


def write_layer_cells(polymesh_dir, *, first: int, count: int, samples: dict) -> None:
    """LAD-cfd-tmp38: the extrusion's own record of its layer cells beside the polyMesh (layer_census.LAYER_CELLS_FILE):
    cells first .. first + count - 1, and a few of them by the mean of their corners (metres), so a census on a mesh
    renumbered or rebuilt since can tell the record no longer fits it."""
    import json

    from meshpipeline.engines.layer_census import LAYER_CELLS_FILE
    Path(polymesh_dir, LAYER_CELLS_FILE).write_text(json.dumps(
        {"rule": "LAD-cfd-tmp38", "first": int(first), "count": int(count),
         "samples": {str(k): [float(x) for x in v] for k, v in samples.items()}}))


def write_polymesh(out_dir, P, tets, prisms, split: np.ndarray, patch_of, patch_names: list[str],
                   patch_types: list[str], scale: float = 1e-3, cells: dict | None = None) -> dict:
    """Stitch tets (k,4) and prisms (m,6) over points P (millimetres) into an ascii OpenFOAM polyMesh in `out_dir`,
    in metres (`scale`). `cells` (`LayerStack.step_cells`) bands the step. Returns the counts and the stitch's
    problems."""
    tets = np.asarray(tets, dtype=np.int64).reshape(-1, 4)
    prisms = np.asarray(prisms, dtype=np.int64).reshape(-1, 6)
    split = np.asarray(split, dtype=bool).reshape(-1, 3)
    if cells is not None and cells.get("live") is not None and len(prisms):
        # LAD-cfd-tmp25: a stepped stack's levels over its corners' counts are no prism
        lv_ = np.asarray(cells["live"], bool)
        prisms, split = prisms[lv_], split[lv_]
        cells = {**cells, "cell_of": cells["cell_of"][lv_], "skip": cells["skip"][lv_], "live": None}
    S = stitch(P, tets, prisms, split, patch_of, cells)
    cell_of = np.arange(len(prisms)) if cells is None else cells["cell_of"]
    npc = int(cell_of.max()) + 1 if len(prisms) else 0
    ncell = len(tets) + npc
    cc = np.zeros((ncell, 3))
    for s in range(0, len(tets), BLOCK_ROWS):
        e = min(s + BLOCK_ROWS, len(tets))
        cc[s:e] = P[tets[s:e]].mean(axis=1)
    if len(prisms):
        acc = np.zeros((npc, 3))
        for s in range(0, len(prisms), BLOCK_ROWS):
            np.add.at(acc, cell_of[s:s + BLOCK_ROWS], P[prisms[s:s + BLOCK_ROWS]].mean(axis=1))
        cc[len(tets):] = acc / np.bincount(cell_of, minlength=npc)[:, None]
        del acc
    faces = _orient(P, S.pop("faces"), S["owner"], cc, inplace=True)
    del cc
    faces = _with_hanging(faces, {} if cells is None else cells["hanging"])
    own, nei, patch = S["owner"], S["neighbour"], S["patch"]
    merge_rec: dict = {}
    if cells is not None:
        # LAD-cfd-906: the level faces between two merged layer cells (fans, the step's bands) as one face
        faces = merge_shared_faces(P, faces, own, nei, len(tets), merge_rec)
        gone = faces[:, 0] < 0
        if gone.any():
            faces, own, nei, patch = faces[~gone], own[~gone], nei[~gone], patch[~gone]
    internal = np.where(nei >= 0)[0]
    internal = internal[np.lexsort((nei[internal], own[internal]))]
    bnd = [np.where((nei < 0) & (patch == p))[0] for p in range(len(patch_names))]
    order = np.concatenate([internal, *bnd])
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    note = f"nPoints:{len(P)}  nCells:{ncell}  nFaces:{len(order)}  nInternalFaces:{len(internal)}"

    def hdr(cls, obj, with_note=False):
        extra = f"    note        \"{note}\";\n" if with_note else ""
        return (f"FoamFile\n{{\n    version     2.0;\n    format      ascii;\n    class       {cls};\n"
                f"    location    \"constant/polyMesh\";\n{extra}    object      {obj};\n}}\n\n")
    # written a block at a time (the same text as one "%.12g" / "%d" per number; no whole-file string in memory)
    with open(out / "points", "w") as fh:
        fh.write(hdr("vectorField", "points") + f"{len(P)}\n(\n")
        for s in range(0, len(P), BLOCK_ROWS):
            pb = P[s:s + BLOCK_ROWS] * scale
            fh.write("(%.12g %.12g %.12g)\n" * len(pb) % tuple(pb.ravel().tolist()))
        fh.write(")\n")
    with open(out / "faces", "w") as fh:
        fh.write(hdr("faceList", "faces") + f"{len(order)}\n(\n")
        fmt = ["%d(" + " ".join(["%d"] * L) + ")\n" if L else "" for L in range(faces.shape[1] + 1)]
        for s in range(0, len(order), BLOCK_ROWS):
            fs = faces[order[s:s + BLOCK_ROWS]]
            ln = (fs >= 0).sum(axis=1)
            vals = np.concatenate([ln[:, None], fs], axis=1)
            vals = vals[np.concatenate([np.ones((len(fs), 1), bool), fs >= 0], axis=1)]
            fh.write("".join([fmt[L] for L in ln.tolist()]) % tuple(vals.tolist()))
        fh.write(")\n")
    for name, idx, n_ in (("owner", order, len(order)), ("neighbour", internal, len(internal))):
        col = own if name == "owner" else nei
        with open(out / name, "w") as fh:
            fh.write(hdr("labelList", name, True) + f"{n_}\n(\n")
            for s in range(0, len(idx), BLOCK_ROWS):
                vb = col[idx[s:s + BLOCK_ROWS]]
                fh.write("%d\n" * len(vb) % tuple(vb.tolist()))
            fh.write(")\n")
    start = len(internal)
    rows = []
    for name, typ, idx in zip(patch_names, patch_types, bnd, strict=True):
        rows.append(f"    {name}\n    {{\n        type            {typ};\n        nFaces          {len(idx)};\n"
                    f"        startFace       {start};\n    }}\n")
        start += len(idx)
    with open(out / "boundary", "w") as fh:
        fh.write(hdr("polyBoundaryMesh", "boundary") + f"{len(rows)}\n(\n" + "".join(rows) + ")\n")
    if npc:
        # LAD-cfd-tmp38: the layer cells as this extrusion numbered them, for the census to count by (layer_census)
        write_layer_cells(out, first=len(tets), count=npc, samples={
            int(len(tets) + c): (P[np.unique(prisms[cell_of == c].ravel())].mean(axis=0) * scale).tolist()
            for c in sorted({0, npc // 2, npc - 1})})
    return {"cells": int(ncell), "tets": int(len(tets)), "prisms": int(len(prisms)), "layer_cells": int(npc),
            "faces": int(len(order)),
            "internal_faces": int(len(internal)), "points": int(len(P)), **S["problems"],
            **({"merged_shared_faces": merge_rec["merged_shared_faces"]} if merge_rec else {})}


__all__ = ["LayerStack", "RULE", "RULE_LOCAL_PLAN", "RULE_MEET", "build", "cell_angles", "crossing_triangles",
           "fill_angles", "first_cells", "local_plan_scale", "stack_heights", "step_bands", "stitch", "taper_caps",
           "own_heights", "wall_distance",
           "write_polymesh"]
