# Responsibility: Write a solid FEA mesh as a flat Abaqus / CalculiX input deck - 3D elements only, every CAD face a named element-face surface and node set.
# Boundaries: write_inp is pure numpy over mesh data (nodes, tetrahedra - or hexahedra, prisms, pyramids beside them - and the boundary triangles and quadrilaterals of each CAD face) and knows no mesher; from_gmsh is the one gmsh-facing reader. Any other tet engine can hand write_inp the same arrays.
# Collaborates with: engines/gmsh/driver.py (calls write_inp after meshing), cad/face_names.py (the readable CAD face names), tests/unit/engines/test_gmsh_fea_deck.py.
"""THE FEA DECK, WRITTEN FROM MESH DATA.

gmsh's own Abaqus writer puts every named face in the deck as flat CPS6 plane-stress elements
beside the C3D10 volume. Those have no section: CalculiX stops on them ("*ERROR in gen3delem"),
meshio cannot read the file, and Abaqus warns about elements without a section. A solver wants
the faces as SURFACES made of element faces instead, so this module writes the deck itself:

- *NODE, then *ELEMENT, TYPE=C3D10 (or C3D4) - the only elements in the file;
- *ELSET, ELSET=solid - every element (and Volume_k per solid when there are several);
- for EVERY CAD face Face_k: an *ELSET per face label, a *SURFACE, NAME=Face_k, TYPE=ELEMENT
  built from those (element, S1..S4) pairs, and an *NSET, NSET=Face_k of all its nodes;
- a name the plan gave a set of faces ("fixed", "load"), and a readable name the CAD file gave a
  face ("Mounting face"), as an extra alias surface and node set over the same element faces -
  Face_k is never dropped.

Face labels follow Abaqus and CalculiX (CCX 2.21 manual): S1 = 1-2-3, S2 = 1-4-2, S3 = 2-4-3,
S4 = 3-4-1 on the corner nodes. A flat file (no *PART) so CalculiX reads the same deck.

HEXAHEDRA, PRISMS AND PYRAMIDS (the AI engineer's gmsh route builds them: hexahedra on block-shaped
solids, tetrahedra elsewhere, prisms and pyramids where they meet): the mesh carries each element's
node count (SolidMesh.element_nodes, KINDS names the kind) and the deck one *ELEMENT block per kind
and solid - C3D8I / C3D20, C3D6 / C3D15, C3D4 / C3D10 - all in ELSET=solid. A linear brick is C3D8I
(incompatible modes): the plain C3D8 locks in bending - a 100 x 10 x 10 mm cantilever, four bricks through
its depth, bent 3% less than beam theory in CalculiX and code_aster alike; C3D8I comes within 1% (18 Dec).
A collapsed brick (a pyramid, below) stays C3D8. Face labels S1..S6
per kind as Abaqus numbers them (FACES); a boundary face is matched on its corner nodes, triangle or
quadrilateral. CalculiX has no pyramid and Abaqus no 13-node one, so a pyramid is written the usual
way, as a brick collapsed onto its apex (C3D8 with nodes 5-8 the apex; C3D20 with 5-8 and 13-16 the
apex, 17-20 the midsides of the slanted edges): its faces then carry the brick's labels (base S1,
slanted faces S3-S6). The deck and its record say so.
A mesh of tetrahedra only is written exactly as before (element_nodes None).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import numpy as np

#: The corner nodes (0-based, solver order) of tet face labels S1..S4.
TET_FACE_CORNERS: tuple[tuple[int, int, int], ...] = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0))
#: Every node of the same faces on a 10-node tet: the corners, then the edge midpoints between
#: them (solver order: 5 = 1-2, 6 = 2-3, 7 = 3-1, 8 = 1-4, 9 = 2-4, 10 = 3-4).
TET10_FACE_NODES: tuple[tuple[int, ...], ...] = (
    (0, 1, 2, 4, 5, 6), (0, 3, 1, 7, 8, 4), (1, 3, 2, 8, 9, 5), (2, 3, 0, 9, 7, 6))
#: gmsh's 10-node tet differs from the solver order only by its last two nodes (gmsh node 8 is
#: edge 3-4, node 9 edge 2-4); gmsh's own INP, BDF and KEY writers use this same map.
GMSH_TET10_TO_SOLVER: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7, 9, 8)
ELEMENT_TYPE = {4: "C3D4", 10: "C3D10"}


@dataclass(frozen=True)
class Kind:
    """One solid element kind, in the SOLVER node order every file starts from: the corners, then (quadratic) one
    midside node per edge of EDGES[family], in that order (the Abaqus order; a pyramid, which Abaqus has only linear,
    in Nastran's CPYRAM order)."""

    name: str                            # "hex20"
    family: str                          # tet | hex | wedge | pyr
    nodes: int
    corners: int
    abaqus: str                          # the deck's element type
    gmsh: int                            # gmsh's element type
    gmsh_to_solver: tuple[int, ...]      # solver node i is gmsh node gmsh_to_solver[i]
    deck_nodes: tuple[int, ...]          # the deck's node j is solver node deck_nodes[j] (a pyramid: collapsed)

    @property
    def quadratic(self) -> bool:
        return self.nodes > self.corners


#: each family's edges between corners, in the solver's midside order
EDGES = {
    "tet": ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)),
    "hex": ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)),
    "wedge": ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)),
    "pyr": ((0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)),
}
#: gmsh's midside order for the same families (gmsh reference manual, "node ordering"; checked against
#: getElementProperties in tests/unit/engines/test_fea_mixed_writers.py)
_GMSH_EDGES = {
    "tet": ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1)),
    "hex": ((0, 1), (0, 3), (0, 4), (1, 2), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 7), (5, 6), (6, 7)),
    "wedge": ((0, 1), (0, 2), (0, 3), (1, 2), (1, 4), (2, 5), (3, 4), (3, 5), (4, 5)),
    "pyr": ((0, 1), (0, 3), (0, 4), (1, 2), (1, 4), (2, 3), (2, 4), (3, 4)),
}
#: the corner positions of each family's faces, labelled S1..Sn as Abaqus and CalculiX number them. A pyramid is
#: written as a brick collapsed onto its apex (PYRAMID_AS_BRICK), so its faces carry the brick's labels: S1 the base,
#: S2 (the brick's top, all apex) none, S3..S6 the slanted faces
FACES: dict[str, tuple[tuple[int, ...], ...]] = {
    "tet": TET_FACE_CORNERS,
    "hex": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "wedge": ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    "pyr": ((0, 1, 2, 3), (), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)),
}
_CORNERS = {"tet": 4, "hex": 8, "wedge": 6, "pyr": 5}
#: A PYRAMID IN THE DECK: CalculiX has no pyramid element and Abaqus no 13-node one, so it is written the usual way,
#: as a brick collapsed onto its apex - C3D8 with nodes 5-8 all the apex; C3D20 with 5-8 and 13-16 the apex and
#: 17-20 the midsides of the slanted edges (solver positions, by the pyramid's node count)
PYRAMID_AS_BRICK = {5: (0, 1, 2, 3, 4, 4, 4, 4),
                    13: (0, 1, 2, 3, 4, 4, 4, 4, 5, 6, 7, 8, 4, 4, 4, 4, 9, 10, 11, 12)}
PYRAMID_WORDS = ("pyramids are written as bricks collapsed onto the apex (C3D8 / C3D20 with the top nodes all the "
                 "apex): CalculiX has no pyramid element and Abaqus no 13-node one")


def _to_solver(family: str, quadratic: bool) -> tuple[int, ...]:
    n = _CORNERS[family]
    if not quadratic:
        return tuple(range(n))
    gm = [frozenset(e) for e in _GMSH_EDGES[family]]
    return (*range(n), *(n + gm.index(frozenset(e)) for e in EDGES[family]))


def _kind(name: str, family: str, quadratic: bool, abaqus: str, gmsh_type: int) -> Kind:
    m = _to_solver(family, quadratic)
    return Kind(name, family, len(m), _CORNERS[family], abaqus, gmsh_type, m,
                PYRAMID_AS_BRICK[len(m)] if family == "pyr" else tuple(range(len(m))))


#: THE KINDS, by node count (which names the kind), in the order the deck writes them within a solid
KINDS: dict[int, Kind] = {k.nodes: k for k in (
    _kind("hex8", "hex", False, "C3D8I", 5), _kind("hex20", "hex", True, "C3D20", 17),
    _kind("wedge6", "wedge", False, "C3D6", 6), _kind("wedge15", "wedge", True, "C3D15", 18),
    _kind("pyr5", "pyr", False, "C3D8", 7), _kind("pyr13", "pyr", True, "C3D20", 19),
    _kind("tet4", "tet", False, "C3D4", 4), _kind("tet10", "tet", True, "C3D10", 11))}
#: gmsh element type -> (the kind read, the gmsh nodes kept). A complete second-order element (27-node hexahedron,
#: 18-node prism, 14-node pyramid) is read as its serendipity kind: gmsh numbers those first 20 / 15 / 13 nodes the
#: same way, and the face and centre nodes no solver file here carries are left out.
GMSH_KINDS: dict[int, tuple[Kind, int]] = {
    **{k.gmsh: (k, k.nodes) for k in KINDS.values()},
    12: (KINDS[20], 27), 13: (KINDS[15], 18), 14: (KINDS[13], 14)}
_RANK = {n: i for i, n in enumerate(KINDS)}
#: gmsh surface element type -> (its nodes, its corners): 3- and 6-node triangles, 4-, 8- and 9-node quadrilaterals
_SURFACE_CORNERS = {2: (3, 3), 9: (6, 3), 3: (4, 4), 16: (8, 4), 10: (9, 4)}


def face_node_table(kind: Kind, label: int) -> tuple[int, ...]:
    """The node positions (solver order) of face ``label`` (1-based) of an element of ``kind``: its corners, then for
    a quadratic element the midside node of each side of the face, in turn."""
    c = FACES[kind.family][label - 1]
    if not kind.quadratic:
        return tuple(c)
    edges = [frozenset(e) for e in EDGES[kind.family]]
    sides = (frozenset((c[i], c[(i + 1) % len(c)])) for i in range(len(c)))
    return (*c, *(kind.corners + edges.index(s) for s in sides))


def non_tet(mesh) -> bool:
    """The mesh holds hexahedra, prisms or pyramids (SolidMesh.element_nodes is set)."""
    return getattr(mesh, "element_nodes", None) is not None


def node_counts(mesh) -> np.ndarray:
    """(E,) the node count of every element (KINDS names its kind)."""
    en = getattr(mesh, "element_nodes", None)
    if en is not None:
        return np.asarray(en, dtype=np.int64)
    el = np.asarray(mesh.elements)
    return np.full(len(el), el.shape[1], dtype=np.int64)


def deck_order(element_volume: np.ndarray, element_nodes: np.ndarray | None) -> np.ndarray:
    """THE ELEMENT NUMBERING every file shares: grouped by solid (stable), and within a solid by kind (KINDS order),
    so each solid, and each kind in it, is one run of numbers. Tetrahedra only: by solid alone, as always."""
    vol = np.asarray(element_volume)
    if element_nodes is None:
        return np.argsort(vol, kind="stable")
    rank = np.asarray([_RANK[int(n)] for n in np.asarray(element_nodes).tolist()], dtype=np.int64)
    return np.lexsort((rank, vol))


def kind_counts(element_nodes: np.ndarray) -> dict[str, int]:
    """{kind name: count} in KINDS order."""
    n, c = np.unique(np.asarray(element_nodes, dtype=np.int64), return_counts=True)
    got = dict(zip(n.tolist(), c.tolist(), strict=True))
    return {KINDS[k].name: int(got[k]) for k in KINDS if k in got}

#: Data lines stay well under the 256-character limit Abaqus sets (16 ids per set line).
_PER_LINE = 16
_LABEL = re.compile(r"[^A-Za-z0-9_\-]")
#: Names a CAD exporter gives a face when nobody named it ("Face", "Face 12", "face<3>"): no
#: better than Face_k, so they are not written as readable names.
_GENERIC_FACE_NAME = re.compile(r"^\s*(face|surface|surf|f)\s*[#<(\[_\-\s]*\d*\s*[>)\]]?\s*$",
                                re.IGNORECASE)


@dataclass
class SolidMesh:
    """A solid mesh as a solver deck needs it. Element connectivity is in SOLVER node order."""

    node_ids: np.ndarray                 # (N,) positive node numbers
    xyz: np.ndarray                      # (N, 3) coordinates, metres
    elements: np.ndarray                 # (E, 4|10) node numbers, solver order (padded: see element_nodes)
    element_volume: np.ndarray           # (E,) the solid each element belongs to
    #: CAD face tag -> (M, 3+) node numbers of the boundary triangles meshed on it (corners first); with
    #: element_nodes set, (M, 4) corners of its triangles and quadrilaterals, a triangle's 4th entry 0
    faces: dict[int, np.ndarray] = field(default_factory=dict)
    #: (E,) the mesher's own element numbers, in `elements` order (empty when not known)
    element_tags: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    #: a CAD solid's faces are named by their own tag (Face_k = CAD face k), so a face that holds no
    #: triangle (MESH-9: merged into its neighbour) never renames the faces after it; off, the k-th face
    by_tag: bool = False
    #: (E,) each element's node count when the mesh holds hexahedra, prisms or pyramids (KINDS names the kind):
    #: `elements` is then padded with 0 to the widest. None: tetrahedra only, every row full (non_tet)
    element_nodes: np.ndarray | None = None


@dataclass
class FaceSet:
    """One CAD face as written: its deck name, the element faces on it and its nodes."""

    name: str
    tag: int
    elements: np.ndarray                 # (M,) 1-based element numbers in the deck
    labels: np.ndarray                   # (M,) 1..4 = S1..S4 (1..6 by kind with hexahedra, prisms, pyramids)
    nodes: np.ndarray                    # sorted node numbers


_TRI = np.dtype([("a", np.int64), ("b", np.int64), ("c", np.int64)])


def _tri_keys(rows: np.ndarray) -> np.ndarray:
    """Each row's three node numbers, sorted, as one record (compared a, then b, then c)."""
    return np.ascontiguousarray(np.sort(np.asarray(rows, dtype=np.int64)[:, :3], axis=1)).view(_TRI).ravel()


class TetFaceIndex:
    """Every face of a set of tets, sorted once, so the element face under any triangle is a binary
    search - not a sort of all the faces again for every CAD face (ender3_idler, 25 Oct: 27 minutes in
    the assembly deck, one full sort of a part's element faces per named face)."""

    def __init__(self, elements: np.ndarray):
        tets = np.asarray(elements, dtype=np.int64)[:, :4]
        # face f of element e sits at row 4*e + f; a stable sort keeps the lowest element first in a run
        keys = _tri_keys(np.stack([tets[:, list(c)] for c in TET_FACE_CORNERS], axis=1).reshape(-1, 3))
        self.order = np.lexsort((keys["c"], keys["b"], keys["a"]))
        self.sorted = keys[self.order]

    def lookup(self, faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(element index, face label 1..4) under every triangle of `faces` (see element_faces)."""
        q = _tri_keys(faces)
        if not len(q):
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        pos = np.searchsorted(self.sorted, q, side="left")
        ok = pos < len(self.sorted)
        ok[ok] = self.sorted[pos[ok]] == q[ok]
        if not ok.all():
            bad = int((~ok).sum())
            raise ValueError(f"{bad} boundary triangle(s) are not the face of any element")
        hit = self.order[pos]
        return hit // 4, hit % 4 + 1


def element_faces(elements: np.ndarray, faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(element index, face label 1..4) of the tet face under every triangle of ``faces``.

    Matched on the three corner nodes, so the answer does not depend on how the triangle is
    oriented. A triangle that is no element's face raises ValueError - a face set with a hole in
    it would put a load on part of a face. Where two elements share the triangle (a face between
    two solids) the lower element index is taken, so the surface sits on one side, the same
    side every run."""
    return TetFaceIndex(elements).lookup(faces)


_QUAD = np.dtype([("a", np.int64), ("b", np.int64), ("c", np.int64), ("d", np.int64)])


def _quad_keys(rows: np.ndarray) -> np.ndarray:
    """Each face's corner nodes (3 or 4; a triangle's 4th entry 0), sorted, as one record."""
    r = np.asarray(rows, dtype=np.int64)
    r = r.reshape(len(r), -1)
    if r.shape[1] < 4:
        r = np.concatenate([np.zeros((len(r), 4 - r.shape[1]), dtype=np.int64), r], axis=1)
    return np.ascontiguousarray(np.sort(r[:, :4], axis=1)).view(_QUAD).ravel()


class FaceIndex:
    """TetFaceIndex for a mesh of any kinds: every face of every element (triangles and quadrilaterals, on their
    corner nodes), sorted once; the lowest element is taken where two share a face."""

    def __init__(self, elements: np.ndarray, element_nodes: np.ndarray):
        el = np.asarray(elements, dtype=np.int64)
        en = np.asarray(element_nodes, dtype=np.int64)
        rows, owner, labs = [], [], []
        for n, kind in KINDS.items():
            sel = np.flatnonzero(en == n)
            if not len(sel):
                continue
            for lab, c in enumerate(FACES[kind.family], start=1):
                if not c:                    # a pyramid's S2 (the collapsed brick's top): no face
                    continue
                f = el[sel][:, list(c)]
                rows.append(np.concatenate([np.zeros((len(f), 4 - len(c)), dtype=np.int64), f], axis=1))
                owner.append(sel)
                labs.append(np.full(len(sel), lab, dtype=np.int64))
        keys = _quad_keys(np.concatenate(rows)) if rows else np.zeros(0, dtype=_QUAD)
        self.owner = np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64)
        self.label = np.concatenate(labs) if labs else np.zeros(0, dtype=np.int64)
        self.order = np.lexsort((self.owner, keys["d"], keys["c"], keys["b"], keys["a"]))
        self.sorted = keys[self.order]

    def lookup(self, faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(element index, face label 1..6) under every face of `faces` ((M, 3|4) corners, a triangle's 4th 0)."""
        q = _quad_keys(faces)
        if not len(q):
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        pos = np.searchsorted(self.sorted, q, side="left")
        ok = pos < len(self.sorted)
        ok[ok] = self.sorted[pos[ok]] == q[ok]
        if not ok.all():
            raise ValueError(f"{int((~ok).sum())} boundary face(s) are not the face of any element")
        hit = self.order[pos]
        return self.owner[hit], self.label[hit]


def _face_set_nodes(elements: np.ndarray, element_nodes: np.ndarray, e: np.ndarray, lab: np.ndarray) -> np.ndarray:
    """The nodes of these element faces (midside nodes included), sorted, once each."""
    got = [np.zeros(0, dtype=np.int64)]
    en = np.asarray(element_nodes)[e]
    for n in np.unique(en).tolist():
        for la in np.unique(lab[en == n]).tolist():
            pick = e[(en == n) & (lab == la)]
            got.append(elements[pick][:, list(face_node_table(KINDS[n], la))].ravel())
    return np.unique(np.concatenate(got))


def face_nodes(element: np.ndarray, label: int) -> np.ndarray:
    """The node numbers of face ``label`` (1..4) of one element in solver order."""
    el = np.asarray(element)
    idx = TET10_FACE_NODES[label - 1] if len(el) == 10 else TET_FACE_CORNERS[label - 1]
    return el[list(idx)]


def deck_label(name: str) -> str:
    """A set name every solver accepts: letters, digits, _ and -, starting with a letter, at most
    80 characters (Abaqus rules; CalculiX and Abaqus compare them without case)."""
    s = _LABEL.sub("_", str(name).strip()) or "group"
    if not s[0].isalpha():
        s = f"G_{s}"
    return s[:80].rstrip("_") or "group"


def readable_face_name(name: str | None) -> str:
    """The CAD's own name for a face, or "" when it carries none worth writing (empty, or an
    exporter's generic "Face 12")."""
    n = " ".join(str(name or "").split())
    return "" if not n or _GENERIC_FACE_NAME.match(n) else n


def face_sets(mesh: SolidMesh) -> list[FaceSet]:
    """Face_1..Face_N for the CAD faces in tag order (Face_k = the k-th face; for a CAD solid
    that is its own tag)."""
    elements = np.asarray(mesh.elements, dtype=np.int64)
    tags = sorted(mesh.faces)
    if not tags:
        return []
    if non_tet(mesh):
        # hexahedra, prisms, pyramids: every face matched on its corners, triangle or quadrilateral, labels S1..S6
        en = np.asarray(mesh.element_nodes, dtype=np.int64)
        rows = [np.asarray(mesh.faces[t], dtype=np.int64) for t in tags]
        rows = [r.reshape(len(r), -1) for r in rows]
        width = max(4, *(r.shape[1] for r in rows))
        rows = [np.concatenate([np.zeros((len(r), width - r.shape[1]), dtype=np.int64), r], axis=1)
                if r.shape[1] < width else r for r in rows]
        e_all, lab_all = FaceIndex(elements, en).lookup(np.concatenate(rows)[:, :4])
        cuts = np.cumsum([len(r) for r in rows])[:-1]
        return [FaceSet(name=f"Face_{int(tag) if mesh.by_tag else k}", tag=int(tag), elements=e + 1, labels=lab,
                        nodes=_face_set_nodes(elements, en, e, lab))
                for k, (tag, e, lab) in enumerate(zip(tags, np.split(e_all, cuts), np.split(lab_all, cuts),
                                                      strict=True), start=1)]
    # a face's nodes are read off the element faces themselves (midside nodes included), so the
    # node set and the surface are the same face by construction
    table = np.asarray(TET10_FACE_NODES if elements.shape[1] == 10 else TET_FACE_CORNERS)
    # ONE MATCH FOR EVERY FACE: the element faces are sorted once and every CAD face's triangles
    # looked up together (each triangle's answer is its own, so the sets are the same as matching
    # face by face) - face by face it sorted the whole mesh once per CAD face, 62 of 170 s on a
    # 290k-element, 36-face part (fix pack, 22 Oct)
    tris = [np.asarray(mesh.faces[t], dtype=np.int64)[:, :3] for t in tags]
    e_all, lab_all = element_faces(elements, np.concatenate(tris))
    cuts = np.cumsum([len(t) for t in tris])[:-1]
    out = []
    for k, (tag, e, lab) in enumerate(zip(tags, np.split(e_all, cuts), np.split(lab_all, cuts), strict=True),
                                      start=1):
        nodes = np.unique(elements[e[:, None], table[lab - 1]])
        out.append(FaceSet(name=f"Face_{int(tag) if mesh.by_tag else k}", tag=int(tag), elements=e + 1, labels=lab,
                           nodes=nodes))
    return out


#: CalculiX reads every number of a data line as a Fortran f20.0 field: a value written in more than
#: 20 characters is cut, silently ("-5.76226301486252e-18" was read as -0.576, which turned a
#: groove's elements inside out - FEA build step 7's accuracy suite found it). 13 significant
#: figures fit any value in 20 characters, and still resolve a nanometre on a 10 km part.
COORD_DIGITS = 13


def _coord(v: float) -> str:
    s = f"{float(v):.{COORD_DIGITS}g}"
    return "0" if s in ("-0", "0") else s


#: THE MOST ENTRIES ON ONE DATA LINE: CalculiX stops on more ("*ERROR in splitline: there should not be more than
#: 16 entries in a line") and Abaqus reads 16 a line too. A 20-node brick (C3D20, and a pyramid written as one) is its
#: number and 20 nodes, so it goes on over a second line: the first ends with a comma.
MAX_ENTRIES = 16


def element_lines(e: int, conn) -> str:
    """One element's data lines: its number and nodes, at most MAX_ENTRIES a line, a line that goes on ending in a
    comma."""
    vals = [str(int(e)), *(str(int(n)) for n in conn)]
    return ",\n".join(", ".join(vals[i:i + MAX_ENTRIES]) for i in range(0, len(vals), MAX_ENTRIES)) + "\n"


def _write_ids(fh: IO[str], values, per: int = _PER_LINE) -> None:
    v = np.asarray(values, dtype=np.int64)
    for i in range(0, len(v), per):
        fh.write(", ".join(map(str, v[i:i + per].tolist())) + "\n")


def _alias_names(fsets: list[FaceSet], vols: list[int], aliases: dict[str, list[int]],
                 readable: dict[int, str]) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Deck names for the plan's groups, then for the CAD's readable face names. A name never
    takes a Face_k, a Face_k_S<n> element set, "solid" or a Volume_k; a readable name that would
    only repeat a plan group over the same faces is not written twice."""
    by_tag = {f.tag: f for f in fsets}
    reserved = {"solid"} | {f.name.lower() for f in fsets}
    if len(vols) > 1:
        reserved |= {f"volume_{i}" for i in range(1, len(vols) + 1)}

    def claim(raw: str, suffix: str) -> str:
        name = deck_label(raw)
        if name.lower() in reserved or any(name.lower().startswith(f"{f.name.lower()}_s")
                                           for f in fsets):
            name = deck_label(f"{name}_{suffix}")
        while name.lower() in reserved:
            name = deck_label(f"{name}_")
        reserved.add(name.lower())
        return name

    out: dict[str, list[str]] = {}
    for raw, tags in aliases.items():
        members = [by_tag[int(t)].name for t in tags if int(t) in by_tag]
        if members:
            out[claim(raw, "group")] = members
    by_name: dict[str, list[str]] = {}
    for tag, raw in sorted(readable.items()):
        if int(tag) in by_tag and readable_face_name(raw):
            by_name.setdefault(readable_face_name(raw), []).append(by_tag[int(tag)].name)
    cad_names: dict[str, str] = {}
    for raw, members in by_name.items():
        same = deck_label(raw).lower()
        if any(n.lower() == same and sorted(m) == sorted(members) for n, m in out.items()):
            name = next(n for n in out if n.lower() == same)
        else:
            name = claim(raw, "cad")
            out[name] = members
        for m in members:
            cad_names[m] = name
    return out, cad_names


def write_inp(path: Path | str, mesh: SolidMesh, aliases: dict[str, list[int]] | None = None,
              *, face_names: dict[int, str] | None = None, units: str = "m",
              source: str = "", notes: list[str] | None = None) -> dict:
    """Write the deck; return what it holds for the run's record: {"face_sets": {Face_k: CAD
    tag}, "face_aliases": {name: [Face_k, ...]}, "cad_face_names": {Face_k: name}, "elements",
    "element_type", "units"}. ``face_names`` maps a CAD face tag to the name the CAD file gave it."""
    elements = np.asarray(mesh.elements, dtype=np.int64)
    mixed = non_tet(mesh)
    en = np.asarray(mesh.element_nodes, dtype=np.int64) if mixed else None
    if mixed:
        counts = kind_counts(en)
        # the deck's word for each kind: a pyramid is a collapsed brick (PYRAMID_AS_BRICK)
        abq = {k.name: k.abaqus + (" collapsed to a pyramid" if k.family == "pyr" else "") for k in KINDS.values()}
        etype = "+".join(dict.fromkeys(abq[k].split()[0] for k in counts))
        what = f"elements ({', '.join(f'{c} {abq[k]}' for k, c in counts.items())})"
    else:
        per = elements.shape[1]
        if per not in ELEMENT_TYPE:
            raise ValueError(f"only 4- and 10-node tetrahedra are written, not {per}-node elements")
        etype = ELEMENT_TYPE[per]
        what = f"{etype} elements"
    # elements numbered 1..E, grouped by solid, so every solid is one run of numbers (and each kind in it)
    order = deck_order(mesh.element_volume, en)
    elements = elements[order]
    vol = np.asarray(mesh.element_volume)[order]
    en = en[order] if en is not None else None
    fsets = face_sets(SolidMesh(mesh.node_ids, mesh.xyz, elements, vol, mesh.faces, by_tag=mesh.by_tag,
                                element_nodes=en))
    vols = list(dict.fromkeys(int(v) for v in vol))
    alias_out, cad_names = _alias_names(fsets, vols, aliases or {}, face_names or {})

    head: list[str] = [
        "** Hexera FEA mesh deck - Abaqus / CalculiX input (flat file, no *PART).",
        *([f"** Source: {source}"] if source else []),
        f"** UNITS: lengths in {'metres (m)' if units == 'm' else units}. The deck carries no",
        "**   other unit: give the rest in one consistent set (SI: N, Pa, kg/m^3, s).",
        f"** Mesh only: {len(elements)} {what} in ELSET=solid. Add *MATERIAL,",
        "**   *SOLID SECTION, ELSET=solid, boundary conditions, loads and a *STEP.",
        "** Every CAD face is a named *SURFACE (element faces) and *NSET of the same name:",
    ]
    pairs = [f"{f.name} = CAD face {f.tag}"
             + (f" ({cad_names[f.name]})" if f.name in cad_names else "") for f in fsets]
    head.extend("**   " + ", ".join(pairs[i:i + 6]) for i in range(0, len(pairs), 6))
    pyramids = mixed and any(KINDS[n].family == "pyr" for n in np.unique(en).tolist())
    if pyramids:
        head.append("** Pyramids: written as bricks collapsed onto the apex - C3D8 with nodes 5-8 the apex, C3D20 with")
        head.append("**   nodes 5-8 and 13-16 the apex (CalculiX has no pyramid element, Abaqus no 13-node one);")
        head.append("**   their base is face S1, their slanted faces S3-S6.")
    head.extend(f"** {n}" for n in notes or [])
    if alias_out:
        head.append("** Named groups (a *SURFACE and *NSET over the same faces):")
    for name, members in alias_out.items():
        head.extend(f"**   {name}{' =' if i == 0 else ' +'} {', '.join(members[i:i + 10])}"
                    for i in range(0, len(members), 10))

    ids = np.asarray(mesh.node_ids, dtype=np.int64)
    xyz = np.asarray(mesh.xyz, dtype=float)
    used = np.zeros(int(ids.max()) + 1, dtype=bool)
    used[elements.ravel()] = True
    keep = used[ids]
    num = np.arange(1, len(elements) + 1)
    with open(path, "w", encoding="ascii", newline="\n") as fh:
        fh.write("\n".join(head) + "\n*NODE\n")
        fh.writelines(f"{int(i)}, {_coord(x)}, {_coord(y)}, {_coord(z)}\n"
                      for i, (x, y, z) in zip(ids[keep].tolist(), xyz[keep].tolist(), strict=True))
        vol_ranges = []
        for k, v in enumerate(vols, start=1):
            sel = vol == v
            elset = "solid" if len(vols) == 1 else f"Volume_{k}"
            vol_ranges.append((int(num[sel][0]), int(num[sel][-1])))
            # one block per kind in the solid (a mesh of tetrahedra: the one block, as always); every block in
            # the same element set - Abaqus and CalculiX add a block's elements to a set that already exists
            for n in ([None] if en is None else [n for n in KINDS if (sel & (en == n)).any()]):
                part = sel if n is None else sel & (en == n)
                rows = elements[part] if n is None else elements[part][:, list(KINDS[n].deck_nodes)]
                fh.write(f"*ELEMENT, TYPE={etype if n is None else KINDS[n].abaqus}, ELSET={elset}\n")
                fh.writelines(element_lines(e, conn)
                              for e, conn in zip(num[part].tolist(), rows.tolist(),
                                                 strict=True))
        if len(vols) > 1:
            fh.write("*ELSET, ELSET=solid, GENERATE\n")
            fh.writelines(f"{a}, {b}, 1\n" for a, b in vol_ranges)
        labels = range(1, 7) if mixed else range(1, 5)
        for f in fsets:
            for lab in labels:
                sel = np.sort(f.elements[f.labels == lab])
                if len(sel):
                    fh.write(f"*ELSET, ELSET={f.name}_S{lab}\n")
                    _write_ids(fh, sel)
            fh.write(f"*SURFACE, NAME={f.name}, TYPE=ELEMENT\n")
            fh.writelines(f"{f.name}_S{lab}, S{lab}\n" for lab in labels
                          if (f.labels == lab).any())
            fh.write(f"*NSET, NSET={f.name}\n")
            _write_ids(fh, f.nodes)
        by_name = {f.name: f for f in fsets}
        for name, members in alias_out.items():
            mem = [by_name[m] for m in members]
            fh.write(f"*SURFACE, NAME={name}, TYPE=ELEMENT\n")
            fh.writelines(f"{f.name}_S{lab}, S{lab}\n" for f in mem for lab in labels
                          if (f.labels == lab).any())
            fh.write(f"*NSET, NSET={name}\n")
            _write_ids(fh, np.unique(np.concatenate([f.nodes for f in mem])))
    return {"element_type": etype, "elements": int(len(elements)), "units": units,
            **({"element_types": {abq[k]: c for k, c in counts.items()}} if mixed else {}),
            **({"pyramids": PYRAMID_WORDS} if pyramids else {}),
            "face_sets": {f.name: f.tag for f in fsets},
            "face_aliases": alias_out,
            "cad_face_names": cad_names}


def retagged(mesh: SolidMesh, tags: dict[int, int] | None) -> SolidMesh:
    """The mesh with its CAD faces keyed by other tags (MESH-8: an opened solid's face k is the CAD's face
    tags[k]), so every name read off a tag is the CAD's. The mesh itself when there is no map."""
    if not tags:
        return mesh
    mesh.faces = {int(tags.get(int(t), int(t))): v for t, v in mesh.faces.items()}
    return mesh


def from_gmsh(gmsh, volumes: list[int], *, by_tag: bool = False) -> SolidMesh:
    """The current gmsh model's volume mesh over ``volumes`` and the triangles of every CAD
    face that bounds one of them (``by_tag``: a CAD solid, its faces named by their own tags)."""
    tags, coords, _ = gmsh.model.mesh.getNodes()
    xyz = np.asarray(coords, dtype=float).reshape(-1, 3)
    conn_blocks, vol_blocks, tag_blocks = [], [], []
    for v in volumes:
        etypes, etags_v, enodes = gmsh.model.mesh.getElements(3, int(v))
        for et, et_tags, en in zip(etypes, etags_v, enodes, strict=True):
            tag_blocks.append(np.asarray(et_tags, dtype=np.int64))
            nn = int(gmsh.model.mesh.getElementProperties(int(et))[3])
            if int(et) == 11:
                c = np.asarray(en, dtype=np.int64).reshape(-1, 10)[:, list(GMSH_TET10_TO_SOLVER)]
            elif int(et) == 4:
                c = np.asarray(en, dtype=np.int64).reshape(-1, 4)
            elif int(et) in GMSH_KINDS:
                # a hexahedron, prism or pyramid (the engineer's hex route): gmsh's node order to the solver's
                kind, gn = GMSH_KINDS[int(et)]
                c = np.asarray(en, dtype=np.int64).reshape(-1, gn)[:, list(kind.gmsh_to_solver)]
            else:
                raise ValueError(f"gmsh element type {int(et)} ({nn} nodes) is not a tetrahedron, hexahedron, "
                                 "prism or pyramid")
            conn_blocks.append(c)
            vol_blocks.append(np.full(len(c), int(v), dtype=np.int64))
    if not conn_blocks:
        raise ValueError("no volume elements to write")
    widths = [c.shape[1] for c in conn_blocks]
    mixed = any(w not in ELEMENT_TYPE for w in widths) or len(set(widths)) > 1
    if mixed:
        # padded with 0 to the widest; each element's node count says its kind
        wide = max(widths)
        elements = np.concatenate([np.pad(c, ((0, 0), (0, wide - c.shape[1]))) for c in conn_blocks])
        element_nodes = np.concatenate([np.full(len(c), c.shape[1], dtype=np.int64) for c in conn_blocks])
    else:
        elements, element_nodes = np.concatenate(conn_blocks), None
    faces: dict[int, np.ndarray] = {}
    bounding = {int(t) for v in volumes
                for _, t in gmsh.model.getBoundary([(3, int(v))], oriented=False, combined=False)}
    for s in sorted(bounding):
        etypes, _etags, enodes = gmsh.model.mesh.getElements(2, s)
        if mixed:
            # triangles and quadrilaterals (3-, 6-; 4-, 8-, 9-node), their corners, a triangle's 4th entry 0
            blocks = []
            for et, en in zip(etypes, enodes, strict=True):
                if int(et) in _SURFACE_CORNERS:
                    nn, nc = _SURFACE_CORNERS[int(et)]
                    r = np.asarray(en, dtype=np.int64).reshape(-1, nn)[:, :nc]
                    blocks.append(np.pad(r, ((0, 0), (0, 4 - nc))))
        else:
            # only the corner nodes are matched against the elements: 3- and 6-node triangles alike
            blocks = [np.asarray(en, dtype=np.int64).reshape(-1, 3 if int(et) == 2 else 6)[:, :3]
                      for et, en in zip(etypes, enodes, strict=True) if int(et) in (2, 9)]
        if blocks:
            faces[s] = np.concatenate(blocks)
    return SolidMesh(node_ids=np.asarray(tags, dtype=np.int64), xyz=xyz, elements=elements,
                     element_volume=np.concatenate(vol_blocks), faces=faces,
                     element_tags=np.concatenate(tag_blocks), by_tag=by_tag, element_nodes=element_nodes)
