# Responsibility: Write one solid FEA mesh for each version-1 solver - Nastran (.bdf) and Ansys MAPDL (.cdb) beside the Abaqus / CalculiX deck (engines/gmsh/abaqus_deck.py) - with every CAD face a named set, the units stated, the solver's own element type and node order, and the same node and element numbers in every file; and read them back.
# Boundaries: pure over the internal mesh (abaqus_deck.SolidMesh: nodes, 4- or 10-node tetrahedra - or hexahedra, prisms, pyramids beside them - in solver order, the boundary faces of each CAD face). It knows no mesher. No solver was run on the Nastran or Ansys files: they are checked by reading them back and by each format's own rules, and are labelled "not yet tested in the real solver" wherever they are offered.
# Collaborates with: engines/gmsh/fea_adapter.py (writes all three after meshing - mesh once, export many), engines/gmsh/abaqus_deck.py (face sets, numbering), engines/fea_results.py (offers each file, per solver), api/v1/simulation.py (serves the one picked at download).
"""THE SOLVER FILES, FROM ONE MESH.

Node numbers, element numbers and Face_k are the same in every file (Face_k is the k-th CAD face,
as in the Abaqus deck). A 10-node tetrahedron's node order is the same in all three solvers:
corners 1-4, then the edge midpoints 1-2, 2-3, 3-1, 1-4, 2-4, 3-4 (Abaqus C3D10, Nastran CTETRA,
Ansys SOLID187).

NASTRAN (.bdf, MSC/NX bulk data):
  GRID* (large field, 16-character coordinates), CTETRA (property 1), PSOLID 1 -> material 1
  (the user adds MAT1 1). Each Face_k: a SET3 of its grids (DES=GRID) and a BSURFS of its element
  faces (element, then three corner grids), both numbered k; the names are in comments.
ANSYS (.cdb, MAPDL archive):
  ET,1,187 (SOLID187; SOLID285-type 4-node files use ET,1,285), NBLOCK, EBLOCK (solid format),
  and one node component per face (CMBLOCK, FACE_k), plus a component per readable CAD name.

4-NODE (LINEAR) TETRAHEDRA, when the user asked for them (FEAW-new1): the corners only, in the same
order - CalculiX / Abaqus C3D4, Nastran CTETRA with 4 grids, Ansys SOLID285.

HEXAHEDRA, PRISMS AND PYRAMIDS (abaqus_deck.KINDS; a mesh of tetrahedra only is written exactly as before):
  Nastran CHEXA (8 / 20), CPENTA (6 / 15), CPYRAM (5 / 13), CTETRA (4 / 10), all in PSOLID 1. Nastran puts the
  midside nodes of a hexahedron or prism as bottom edges, then the edges between bottom and top, then top edges
  (NASTRAN_ORDER); the CPYRAM order is the solver order. A BSURFS face is its element and three of its corner grids,
  for a four-sided face too.
  Ansys: linear - every element a SOLID185 (ET 1) in its documented degenerate forms (prism K=L, O=P; pyramid
  M=N=O=P; tetrahedron K=L, M=N=O=P: SOLID285 would add a pressure degree of freedom the bricks do not share);
  quadratic - SOLID186 (ET 1, degenerate prism and pyramid as Ansys documents them) and the tetrahedra SOLID187 (ET 2).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines.gmsh.abaqus_deck import (
    FACES,
    KINDS,
    TET_FACE_CORNERS,
    SolidMesh,
    deck_order,
    face_sets,
    non_tet,
    readable_face_name,
)

#: The solvers the download offers, in order: (key, label, file, element type, real-solver tested)
SOLVERS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("calculix", "CalculiX", "mesh.inp", "C3D10", True),
    ("abaqus", "Abaqus", "mesh.inp", "C3D10", False),
    ("nastran", "Nastran", "mesh.bdf", "CTETRA (10-node)", False),
    ("ansys", "Ansys MAPDL", "mesh.cdb", "SOLID187", False),
)
NOT_TESTED = "not yet tested in the real solver"
#: FEAW-new1: the element each solver file carries when the mesh is 4-node (linear) tetrahedra - the user asked for
#: linear elements. Ansys: SOLID285, the element Ansys documents as its 4-node tetrahedral structural solid (linear
#: displacement, nodal pressure: mixed u-P, so it does not lock on nearly incompressible materials). SOLID185 would
#: need its degenerate 8-node form (K = L, M = N = O = P), which Ansys does not recommend for tetrahedra.
LINEAR_ELEMENTS = {"calculix": "C3D4", "abaqus": "C3D4", "nastran": "CTETRA (4-node)", "ansys": "SOLID285"}
#: the same, in the words the report names them by
LINEAR_WORDS = "4-node tets (C3D4, CTETRA, SOLID285)"


def solvers(order: int | None = 2) -> tuple[tuple[str, str, str, str, bool], ...]:
    """SOLVERS for a mesh of this element order: 1 names the 4-node elements (LINEAR_ELEMENTS), none of them yet
    solved in a real solver by us (CalculiX has run our C3D10 decks, not a C3D4 one); anything else is SOLVERS."""
    if order != 1:
        return SOLVERS
    return tuple((k, label, f, LINEAR_ELEMENTS[k], False) for k, label, f, _e, _t in SOLVERS)


#: The downloads an FEA mesh offers, one per solver file: (logical key, file, label). The labels say
#: which solver has really run the file (design 13: no Abaqus, Nastran or Ansys licence).
EXPORT_ARTIFACTS: tuple[tuple[str, str, str], ...] = (
    # SHSTAGE-6/7: a part the user asked to mesh as a SHELL gets its shell files, Nastran first (FEMAP) - offered only
    # when the run wrote them (engines/shell_run); the solid files below are then not offered (engines/shell_delivery)
    ("export_shell_nastran", "shell.bdf",
     "Shell mesh: Nastran bulk data (.bdf), CQUAD4 / CTRIA3 with a PSHELL per wall - not yet tested in the real solver"),
    ("export_shell_calculix", "shell.inp", "Shell mesh: CalculiX deck (.inp), S4 / S3 - solved in CalculiX"),
    ("export_shell_abaqus", "shell_abaqus.inp",
     "Shell mesh: Abaqus deck (.inp), S4R / S3 - not yet tested in the real solver"),
    ("export_shell_ansys", "shell.cdb", "Shell mesh: Ansys MAPDL archive (.cdb), SHELL181 - not yet tested in the real solver"),
    # NOTE-spec4: the analysis model the user's spec asked for (engines/model_route) - each analysis its own deck, in
    # mm-t-s, bolts as CBUSH, supports and gravity cases written; offered only when that route wrote them
    ("export_model_nastran_modal", "model_sol103_modal.bdf",
     "Analysis model: Nastran SOL 103 modes (.bdf), shells, hex, CBUSH bolts, supports - not yet tested in the real "
     "solver"),
    ("export_model_nastran_static", "model_sol101_static.bdf",
     "Analysis model: Nastran SOL 101, 1 g gravity per axis (.bdf) - not yet tested in the real solver"),
    ("export_model_calculix_modal", "model_modal.inp", "Analysis model: CalculiX modes (.inp) - solved in CalculiX"),
    ("export_model_calculix_static", "model_static.inp",
     "Analysis model: CalculiX gravity cases (.inp) - solved in CalculiX"),
    ("export_model_abaqus_modal", "model_abaqus_modal.inp",
     "Analysis model: Abaqus modes (.inp) - not yet tested in the real solver"),
    ("export_model_abaqus_static", "model_abaqus_static.inp",
     "Analysis model: Abaqus gravity cases (.inp) - not yet tested in the real solver"),
    # MIXED-5: a part Auto settled as shell + solid also gets its mixed files (engines/mixed_run), Nastran first
    ("export_mixed_nastran", "mixed.bdf",
     "Shell + solid mesh: Nastran bulk data (.bdf), CQUAD4 / CTRIA3 and CTETRA joined by MPC set 1 - not yet tested in "
     "the real solver"),
    ("export_mixed_calculix", "mixed.inp", "Shell + solid mesh: CalculiX deck (.inp), S4 / S3 and C3D10 - solved in CalculiX"),
    ("export_mixed_abaqus", "mixed_abaqus.inp",
     "Shell + solid mesh: Abaqus deck (.inp), S4R / S3 and C3D10 - not yet tested in the real solver"),
    ("export_mixed_ansys", "mixed.cdb",
     "Shell + solid mesh: Ansys MAPDL archive (.cdb), SHELL181 and SOLID187 - not yet tested in the real solver"),
    ("export_calculix_abaqus", "mesh.inp",
     "CalculiX / Abaqus deck (.inp) - solved in CalculiX; Abaqus not yet tested in the real solver"),
    ("export_nastran", "mesh.bdf", "Nastran bulk data (.bdf) - not yet tested in the real solver"),
    ("export_ansys", "mesh.cdb", "Ansys MAPDL archive (.cdb) - not yet tested in the real solver"),
)
_ANSYS_NAME = re.compile(r"[^A-Za-z0-9_]")


@dataclass
class Prepared:
    """The mesh numbered once for every file."""
    node_ids: np.ndarray            # used nodes, in id order
    xyz: np.ndarray
    elements: np.ndarray            # (E, 4|10) node ids, solver order, numbered 1..E (padded: see element_nodes)
    faces: list = field(default_factory=list)   # abaqus_deck.FaceSet, Face_1..Face_N
    #: (E,) each element's node count when the mesh holds hexahedra, prisms or pyramids (abaqus_deck.SolidMesh)
    element_nodes: np.ndarray | None = None
    #: (E,) each element's solid (volume tag), in the numbering above
    element_volume: np.ndarray | None = None


def group_members(prep: Prepared, groups: dict | None) -> tuple[dict[str, list], dict[str, np.ndarray]]:
    """The engineer's named groups ({name: {"faces": [Face_k...]} or {"volumes": [tag...]}}) on the numbered mesh:
    (face groups {name: [FaceSet...]}, element groups {name: element numbers}). A group with nothing in it is left
    out."""
    by = {f.name: f for f in prep.faces}
    faces: dict[str, list] = {}
    elements: dict[str, np.ndarray] = {}
    for name, g in (groups or {}).items():
        if g.get("faces"):
            m = [by[f] for f in g["faces"] if f in by]
            if m:
                faces[str(name)] = m
        elif g.get("volumes") and prep.element_volume is not None:
            e = np.flatnonzero(np.isin(prep.element_volume, [int(v) for v in g["volumes"]])) + 1
            if len(e):
                elements[str(name)] = e
    return faces, elements


def prepare(mesh: SolidMesh) -> Prepared:
    """The numbering the Abaqus deck uses: elements grouped by solid (stable), numbered 1..E (abaqus_deck.deck_order:
    and by kind within a solid when the mesh holds hexahedra, prisms or pyramids)."""
    elements = np.asarray(mesh.elements, dtype=np.int64)
    en = np.asarray(mesh.element_nodes, dtype=np.int64) if non_tet(mesh) else None
    order = deck_order(mesh.element_volume, en)
    elements = elements[order]
    vol = np.asarray(mesh.element_volume)[order]
    en = en[order] if en is not None else None
    fsets = face_sets(SolidMesh(mesh.node_ids, mesh.xyz, elements, vol, mesh.faces, by_tag=mesh.by_tag,
                                element_nodes=en))
    ids = np.asarray(mesh.node_ids, dtype=np.int64)
    used = np.zeros(int(ids.max()) + 1, dtype=bool)
    used[elements.ravel()] = True
    keep = used[ids]
    o = np.argsort(ids[keep])
    return Prepared(node_ids=ids[keep][o], xyz=np.asarray(mesh.xyz, dtype=float)[keep][o],
                    elements=elements, faces=fsets, element_nodes=en, element_volume=vol)


#: Nastran's node order from the solver order (abaqus_deck.KINDS), by node count: a quadratic hexahedron or prism
#: lists its bottom edges, then the edges between bottom and top, then its top edges (MSC / NX QRG, CHEXA, CPENTA)
NASTRAN_ORDER: dict[int, tuple[int, ...]] = {
    **{n: tuple(range(n)) for n in KINDS},
    20: (*range(8), 8, 9, 10, 11, 16, 17, 18, 19, 12, 13, 14, 15),
    15: (*range(6), 6, 7, 8, 12, 13, 14, 9, 10, 11),
}
NASTRAN_CARD = {"hex": "CHEXA", "wedge": "CPENTA", "pyr": "CPYRAM", "tet": "CTETRA"}
#: Ansys's 8- (SOLID185) and 20-node (SOLID186) brick forms from the solver order, by node count: the degenerate
#: prism (K=L, O=P; S=K, W=O, A=B), pyramid (M=N=O=P, U=V=W=X=M) and linear tetrahedron (K=L, M=N=O=P) the element
#: manuals document. A 10-node tetrahedron is no brick: it stays SOLID187 (ANSYS_TYPE).
ANSYS_ORDER: dict[int, tuple[int, ...]] = {
    8: tuple(range(8)), 6: (0, 1, 2, 2, 3, 4, 5, 5), 5: (0, 1, 2, 3, 4, 4, 4, 4), 4: (0, 1, 2, 2, 3, 3, 3, 3),
    20: tuple(range(20)),
    15: (0, 1, 2, 2, 3, 4, 5, 5, 6, 7, 2, 8, 9, 10, 5, 11, 12, 13, 14, 14),
    13: (0, 1, 2, 3, 4, 4, 4, 4, 5, 6, 7, 8, 4, 4, 4, 4, 9, 10, 11, 12),
    10: tuple(range(10)),
}


def _by_count(en: np.ndarray) -> dict[int, int]:
    """{node count: elements} in abaqus_deck.KINDS order."""
    n, c = np.unique(np.asarray(en, dtype=np.int64), return_counts=True)
    got = dict(zip(n.tolist(), c.tolist(), strict=True))
    return {k: got[k] for k in KINDS if k in got}


def _ansys_types(en: np.ndarray) -> tuple[dict[int, int], dict[int, int]]:
    """({node count: ET number}, {ET number: Ansys element}) for a mesh holding hexahedra, prisms or pyramids."""
    quadratic = bool(np.isin(en, [10, 13, 15, 20]).any())
    if not quadratic:
        return dict.fromkeys((4, 5, 6, 8), 1), {1: 185}
    et = dict.fromkeys((13, 15, 20), 1)
    ets = {1: 186} if np.isin(en, [13, 15, 20]).any() else {}
    if (en == 10).any():
        et[10] = 2 if ets else 1
        ets[et[10]] = 187
    return et, ets


# #
# Nastran
# #

def _f8(v) -> str:
    return f"{v:<8}"[:8] if isinstance(v, str) else f"{int(v):>8d}"


def _f16(x: float) -> str:
    """A real in 16 characters, never losing its exponent."""
    s = f"{x:.9E}"
    if len(s) > 16:
        s = f"{x:.8E}"
    return f"{s:>16}"


def _cards(name: str, fields: list) -> list[str]:
    """A small-field card: 8 fields per line, continuations marked '+'."""
    out, line = [], _f8(name)
    for i, v in enumerate(fields):
        if i and i % 8 == 0:
            out.append(line)
            line = _f8("+")
        line += _f8(v)
    out.append(line)
    return out


def write_bdf(path: Path | str, prep: Prepared, *, cad_names: dict[str, str] | None = None,
              units: str = "m", source: str = "", groups: dict | None = None) -> dict:
    cad_names = cad_names or {}
    per = prep.elements.shape[1]
    en = prep.element_nodes
    if en is None:
        what = f"{per}-node CTETRA"
    else:
        got = _by_count(en)
        what = "solid elements (" + ", ".join(f"{c} {NASTRAN_CARD[KINDS[n].family]} {n}-node"
                                              for n, c in got.items()) + ")"
    lines = [
        "$ Hexera FEA mesh - Nastran bulk data (MSC / NX).",
        "$ " + NOT_TESTED.capitalize() + ".",
        *([f"$ Source: {source}"] if source else []),
        f"$ UNITS: lengths in {'metres (m)' if units == 'm' else units}; give the rest in one consistent set",
        "$   (SI: N, Pa, kg/m^3, s).",
        f"$ Mesh only: {len(prep.elements)} {what} in PSOLID 1, which names MAT1 1 - add MAT1 1,",
        "$   the SPCs, loads and the case control.",
        "$ Bulk data only: INCLUDE this file after BEGIN BULK in your run deck",
        "$   (it has no BEGIN BULK or ENDDATA of its own, so it drops into any deck).",
        "$ Every CAD face is a SET3 of its grids and a BSURFS of its element faces,",
        "$   both numbered k:",
    ]
    for k, f in enumerate(prep.faces, start=1):
        lines.append(f"$   {k:>6} = {f.name}" + (f" ({cad_names[f.name]})" if f.name in cad_names else ""))
    for i, (x, y, z) in zip(prep.node_ids.tolist(), prep.xyz.tolist(), strict=True):
        lines.append(f"{'GRID*':<8}{int(i):>16d}{'':>16}{_f16(x)}{_f16(y)}*")
        lines.append(f"{'*':<8}{_f16(z)}")
    if en is None:
        for e, conn in enumerate(prep.elements.tolist(), start=1):
            lines.extend(_cards("CTETRA", [e, 1, *conn]))
    else:
        for e, (conn, n) in enumerate(zip(prep.elements.tolist(), en.tolist(), strict=True), start=1):
            lines.extend(_cards(NASTRAN_CARD[KINDS[n].family], [e, 1, *(conn[i] for i in NASTRAN_ORDER[n])]))
    lines.extend(_cards("PSOLID", [1, 1]))
    def bsurfs(f) -> list:
        tri = []
        for el, lab in zip(f.elements.tolist(), f.labels.tolist(), strict=True):
            conn = prep.elements[el - 1]
            # three corner grids name the face, a four-sided one too (BSURFS)
            corners = TET_FACE_CORNERS[lab - 1] if en is None else FACES[KINDS[int(en[el - 1])].family][lab - 1][:3]
            tri.extend([el, *conn[list(corners)].tolist()])
        return tri

    for k, f in enumerate(prep.faces, start=1):
        lines.append(f"$ {f.name}" + (f" ({cad_names[f.name]})" if f.name in cad_names else ""))
        lines.extend(_cards("SET3", [k, "GRID", *f.nodes.tolist()]))
        # BSURFS: ID, then (EID, G1, G2, G3) groups starting in field 6 (fields 3-5 blank)
        lines.extend(_cards("BSURFS", [k, "", "", "", *bsurfs(f)]))
    # the engineer's named groups: faces as one SET3 + BSURFS, parts as a SET1 of their element numbers
    face_groups, element_groups = group_members(prep, groups)
    k = len(prep.faces)
    for name, members in face_groups.items():
        k += 1
        lines.append(f"$ group {name} = " + ", ".join(f.name for f in members))
        lines.extend(_cards("SET3", [k, "GRID", *np.unique(np.concatenate([f.nodes for f in members])).tolist()]))
        lines.extend(_cards("BSURFS", [k, "", "", "", *[v for f in members for v in bsurfs(f)]]))
    for name, els in element_groups.items():
        k += 1
        lines.append(f"$ group {name}: its elements (SET1 {k})")
        lines.extend(_cards("SET1", [k, *els.tolist()]))
    Path(path).write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    return {"file": Path(path).name, "faces": len(prep.faces), "elements": int(len(prep.elements))}


# #
# Ansys MAPDL
# #

def ansys_name(raw: str) -> str:
    """A component name MAPDL accepts: letters, digits and _, a letter first, 32 characters."""
    s = _ANSYS_NAME.sub("_", str(raw).strip()).upper() or "COMP"
    if not s[0].isalpha():
        s = "C_" + s
    return s[:32]


def unique_ansys_name(raw: str, taken: set[str]) -> str:
    """ansys_name, made distinct from `taken` by a numbered suffix inside the 32 characters (two
    long CAD names can share their first 32)."""
    base = ansys_name(raw)
    if base not in taken:
        return base
    k = 2
    while True:
        tail = f"_{k}"
        nm = base[:32 - len(tail)] + tail
        if nm not in taken:
            return nm
        k += 1


def _cmblock(name: str, ids: np.ndarray, kind: str = "NODE") -> list[str]:
    ids = np.unique(np.asarray(ids, dtype=np.int64))
    out = [f"CMBLOCK,{name},{kind},{len(ids):>8d}", "(8i10)"]
    for i in range(0, len(ids), 8):
        out.append("".join(f"{v:>10d}" for v in ids[i:i + 8].tolist()))
    return out


def write_cdb(path: Path | str, prep: Prepared, *, cad_names: dict[str, str] | None = None,
              units: str = "m", source: str = "", groups: dict | None = None) -> dict:
    cad_names = cad_names or {}
    per = prep.elements.shape[1]
    en = prep.element_nodes
    # 10-node: SOLID187. 4-node: SOLID285, Ansys's documented 4-node tetrahedron (LINEAR_ELEMENTS says why not SOLID185)
    et = 187 if per == 10 else 285
    if en is None:
        what, ets, et_of = f"SOLID{et} elements", {1: et}, None
    else:
        # hexahedra, prisms, pyramids: SOLID185 / SOLID186 bricks in their degenerate forms (ANSYS_ORDER), a
        # 10-node tetrahedron SOLID187
        et_of, ets = _ansys_types(en)
        got = _by_count(en)
        words = {4: "tetrahedra", 5: "pyramids", 6: "prisms", 8: "hexahedra", 10: "tetrahedra", 13: "pyramids",
                 15: "prisms", 20: "hexahedra"}
        what = "elements (" + ", ".join(f"{c} {words[n]} as SOLID{ets[et_of[n]]}" for n, c in got.items()) + ")"
    lines = [
        "! Hexera FEA mesh - Ansys MAPDL archive (CDB). " + NOT_TESTED.capitalize() + ".",
        *([f"! Source: {source}"] if source else []),
        f"! UNITS: lengths in {'metres (m)' if units == 'm' else units}; give the rest in one consistent set",
        "!   (SI: N, Pa, kg/m^3, s).",
        f"! Mesh only: {len(prep.elements)} {what}, material 1. Add MP,EX/PRXY/DENS for MAT 1,",
        "!   the supports, loads and the solution.",
        *(["! Prisms, pyramids (and linear tetrahedra beside bricks) are the bricks' documented degenerate forms."]
          if en is not None else []),
        "! Every CAD face is a node component FACE_k (and one per readable CAD name).",
        "/PREP7",
        *(f"ET,{k},{v}" for k, v in ets.items()),
        f"NBLOCK,6,SOLID,{int(prep.node_ids.max()):>10d},{len(prep.node_ids):>10d}",
        "(3i9,6e21.13e3)",
    ]
    for i, (x, y, z) in zip(prep.node_ids.tolist(), prep.xyz.tolist(), strict=True):
        lines.append(f"{int(i):>9d}{0:>9d}{0:>9d}{x:21.13E}{y:21.13E}{z:21.13E}")
    lines.append("N,R5.3,LOC,       -1,")
    lines.append(f"EBLOCK,19,SOLID,{len(prep.elements):>10d},{len(prep.elements):>10d}")
    lines.append("(19i9)")
    for e, conn in enumerate(prep.elements.tolist(), start=1):
        typ = 1
        if en is not None:
            n = int(en[e - 1])
            typ, conn = et_of[n], [conn[i] for i in ANSYS_ORDER[n]]
        k = len(conn) if en is not None else per
        # material, type, real, section, esys, birth/death, solid-model ref, shape flag,
        # number of nodes, (unused), element number, then up to 8 nodes; the rest on the next line
        head = [1, typ, 1, 1, 0, 0, 0, 0, k, 0, e]
        lines.append("".join(f"{v:>9d}" for v in head + conn[:8]))
        if k > 8:
            lines.append("".join(f"{v:>9d}" for v in conn[8:k]))
    lines.append(f"{-1:>9d}")
    names_used = set()
    for f in prep.faces:
        nm = ansys_name(f.name)
        names_used.add(nm)
        lines.extend(_cmblock(nm, f.nodes))
    by_cad: dict[str, list] = {}
    for f in prep.faces:
        raw = readable_face_name(cad_names.get(f.name))
        if raw:
            by_cad.setdefault(raw, []).append(f.nodes)
    for raw, members in by_cad.items():
        nm = unique_ansys_name(raw, names_used)
        names_used.add(nm)
        lines.extend(_cmblock(nm, np.concatenate(members)))
    # the engineer's named groups: faces as a node component, parts as an element component
    face_groups, element_groups = group_members(prep, groups)
    for name, fs in face_groups.items():
        nm = unique_ansys_name(name, names_used)
        names_used.add(nm)
        lines.extend(_cmblock(nm, np.concatenate([f.nodes for f in fs])))
    for name, els in element_groups.items():
        nm = unique_ansys_name(name, names_used)
        names_used.add(nm)
        lines.extend(_cmblock(nm, els, "ELEM"))
    lines.append("FINISH")
    Path(path).write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    return {"file": Path(path).name, "faces": len(prep.faces), "elements": int(len(prep.elements))}


def write_all(workspace, mesh: SolidMesh, *, cad_names: dict[str, str] | None = None, units: str = "m",
              source: str = "", groups: dict | None = None) -> dict:
    """mesh.bdf and mesh.cdb beside the deck (the deck is written by abaqus_deck.write_inp). EACH ON
    ITS OWN: a writer that fails leaves its file out and says why ({"error": ...}); the deck and the
    other file are delivered, and the result screen says that solver's file is not available."""
    ws = Path(workspace)
    prep = prepare(mesh)
    out: dict = {}
    for solver, name, write in _WRITERS:
        out[solver] = _write_one(ws, name, write, prep, cad_names=cad_names, units=units, source=source,
                                 **({"groups": groups} if groups else {}))
    return out


def _write_one(ws: Path, name: str, write, prep: Prepared, **kw) -> dict:
    try:
        return write(ws / name, prep, **kw)
    except Exception as exc:  # noqa: BLE001 - a missing solver file is a note, never a lost mesh
        (ws / name).unlink(missing_ok=True)
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


#: the solver files beside the deck: (solver, file, writer)
_WRITERS = (("nastran", "mesh.bdf", write_bdf), ("ansys", "mesh.cdb", write_cdb))


class Started:
    """write_all's files being written in forked processes (start_all); result() waits and returns write_all's dict."""

    def __init__(self, ws: Path, procs: list, kw: dict, mesh: SolidMesh | None = None):
        self._ws, self._procs, self._kw, self._mesh = ws, procs, kw, mesh

    def result(self) -> dict:
        if self._mesh is not None:                 # no fork here: written now, in this process, as write_all does
            return write_all(self._ws, self._mesh, **self._kw)
        out: dict = {}
        for solver, name, proc, conn in self._procs:
            got = None
            try:
                if conn.poll(None):
                    got = conn.recv()
            except (EOFError, OSError):
                got = None
            proc.join()
            if not isinstance(got, dict):
                (self._ws / name).unlink(missing_ok=True)
                got = {"error": f"the {solver} writer stopped (exit {proc.exitcode})"}
            out[solver] = got
        return out


def _child(conn, ws: Path, name: str, write, mesh: SolidMesh, kw: dict) -> None:
    try:
        conn.send(_write_one(ws, name, write, prepare(mesh), **kw))
    finally:
        conn.close()


def start_all(workspace, mesh: SolidMesh, *, cad_names: dict[str, str] | None = None, units: str = "m",
              source: str = "") -> Started:
    """write_all, IN THE BACKGROUND: each solver file written by its own forked process (the same writer, the same
    bytes), while the caller measures the mesh; Started.result() waits for them. Measured 26 Nov on the knuckle
    (775,829 second-order tetrahedra): the two files took 14.6 s one after the other (numbering 1.3, .bdf 7.1, .cdb 6.1)
    on top of the plan rules and element checks (12.8 s); side by side the stage waits only for the longest. Where a
    process cannot be forked, they are written at result(), one after the other, as before."""
    import multiprocessing as mp

    ws = Path(workspace)
    kw = {"cad_names": cad_names, "units": units, "source": source}
    try:
        ctx = mp.get_context("fork")
    except ValueError:
        return Started(ws, [], kw, mesh)
    procs: list = []
    try:
        for solver, name, write in _WRITERS:
            recv, send = ctx.Pipe(duplex=False)
            proc = ctx.Process(target=_child, args=(send, ws, name, write, mesh, kw), daemon=True)
            proc.start()
            send.close()
            procs.append((solver, name, proc, recv))
    except OSError:                                 # no process to fork into: written at result(), as before
        for _s, _n, proc, _c in procs:
            proc.kill()
            proc.join()
        return Started(ws, [], kw, mesh)
    return Started(ws, procs, kw)


# #
# reading them back (the round trip every file is held to)
# #

@dataclass
class ReadBack:
    nodes: dict[int, tuple[float, float, float]]
    elements: dict[int, tuple[int, ...]]
    face_nodes: dict[str, set[int]]                 # Face_k -> its node ids
    face_elements: dict[str, set[tuple[int, int]]]  # Face_k -> (element, face label 1..4; 1..6 by kind) [inp, bdf]
    #: element -> its card or element type as written ("CHEXA", "SOLID186", ...)
    element_kinds: dict[int, str] = field(default_factory=dict)


#: a Nastran solid card -> the element family (abaqus_deck.FACES)
_CARD_FAMILY = {v: k for k, v in NASTRAN_CARD.items()}


def _face_label(conn: tuple[int, ...], corners: tuple[int, int, int], family: str = "tet") -> int:
    """The face label (abaqus_deck.FACES) of the face of `conn` (corners first) holding these three corners."""
    c = set(corners)
    for lab, idx in enumerate(FACES[family], start=1):
        if idx and c <= {conn[i] for i in idx}:
            return lab
    return 0


def read_bdf(path: Path | str) -> ReadBack:
    nodes: dict[int, tuple[float, float, float]] = {}
    elements: dict[int, tuple[int, ...]] = {}
    sets: dict[str, set[int]] = {}
    surfs: dict[str, set[tuple[int, int]]] = {}
    lines = Path(path).read_text(encoding="ascii").splitlines()
    cards: list[tuple[str, list[str]]] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if not ln or ln.startswith("$") or ln.startswith(("BEGIN", "ENDDATA")):
            i += 1
            continue
        if ln.startswith("GRID*"):
            nid = int(ln[8:24])
            x, y = float(ln[40:56]), float(ln[56:72])
            z = float(lines[i + 1][8:24])
            nodes[nid] = (x, y, z)
            i += 2
            continue
        name = ln[:8].strip()
        fields = [ln[k:k + 8].strip() for k in range(8, len(ln), 8)]
        i += 1
        while i < len(lines) and lines[i].startswith("+"):
            fields += [lines[i][k:k + 8].strip() for k in range(8, len(lines[i]), 8)]
            i += 1
        cards.append((name, fields))
    kinds: dict[int, str] = {}
    for name, f in cards:
        if name in _CARD_FAMILY:
            elements[int(f[0])] = tuple(int(v) for v in f[2:] if v)
            kinds[int(f[0])] = name
    for name, f in cards:
        if name == "SET3":
            sets[f"Face_{int(f[0])}"] = {int(v) for v in f[2:] if v}
        elif name == "BSURFS":
            vals = [int(v) for v in f[4:] if v]
            got = set()
            for j in range(0, len(vals), 4):
                e = vals[j]
                got.add((e, _face_label(elements[e], (vals[j + 1], vals[j + 2], vals[j + 3]),
                                        _CARD_FAMILY[kinds[e]])))
            surfs[f"Face_{int(f[0])}"] = got
    return ReadBack(nodes, elements, sets, surfs, kinds)


def read_cdb(path: Path | str) -> ReadBack:
    nodes: dict[int, tuple[float, float, float]] = {}
    elements: dict[int, tuple[int, ...]] = {}
    comps: dict[str, set[int]] = {}
    ets: dict[int, int] = {}
    types: dict[int, int] = {}
    lines = Path(path).read_text(encoding="ascii").splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("ET,"):
            _et, num, typ = ln.split(",")[:3]
            ets[int(num)] = int(typ)
        elif ln.startswith("NBLOCK"):
            i += 2
            while not lines[i].startswith("N,"):
                row = lines[i]
                nodes[int(row[0:9])] = (float(row[27:48]), float(row[48:69]), float(row[69:90]))
                i += 1
        elif ln.startswith("EBLOCK"):
            i += 2
            while lines[i].strip() != "-1":
                vals9 = [int(lines[i][k:k + 9]) for k in range(0, len(lines[i]), 9)]
                n, e, conn = vals9[8], vals9[10], vals9[11:]
                if n > 8:
                    i += 1
                    conn += [int(lines[i][k:k + 9]) for k in range(0, len(lines[i]), 9)]
                elements[e] = tuple(conn[:n])
                types[e] = vals9[1]
                i += 1
        elif ln.startswith("CMBLOCK"):
            parts = ln.split(",")
            name, count = parts[1], int(parts[3])
            i += 2
            ids: list[int] = []
            while len(ids) < count:
                ids += [int(lines[i][k:k + 10]) for k in range(0, len(lines[i]), 10)]
                i += 1
            comps[name] = set(ids)
            continue
        i += 1
    faces = {f"Face_{n[5:]}": v for n, v in comps.items() if n.startswith("FACE_") and n[5:].isdigit()}
    kinds = {e: f"SOLID{ets.get(t, 0)}" for e, t in types.items()}
    return ReadBack(nodes, elements, faces, {}, kinds)


__all__ = ["ANSYS_ORDER", "EXPORT_ARTIFACTS", "LINEAR_ELEMENTS", "LINEAR_WORDS", "NASTRAN_CARD", "NASTRAN_ORDER",
           "NOT_TESTED", "Prepared", "solvers", "ReadBack", "SOLVERS", "ansys_name", "prepare", "unique_ansys_name",
           "read_bdf", "read_cdb", "write_all", "write_bdf", "write_cdb", "start_all", "Started"]
