# Responsibility: Verify that a solid mesh holding hexahedra, prisms and pyramids (the AI engineer's hex route) is written to the Abaqus / CalculiX deck, the Nastran bulk data and the Ansys archive with the right element types, node orders and face sets, read back with every element the right way out.
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from meshpipeline.engines import fea_quality  # noqa: E402
from meshpipeline.engines import fea_writers as W  # noqa: E402
from meshpipeline.engines.gmsh.abaqus_deck import (  # noqa: E402
    EDGES,
    FACES,
    KINDS,
    from_gmsh,
    non_tet,
    write_inp,
)

CCX = os.environ.get("HEXERA_CCX") or shutil.which("ccx") or ""

# ------------------------------------------------------------------------------------------ the meshes, built here
FAMILY = {4: "tet", 10: "tet", 5: "pyr", 13: "pyr", 6: "wedge", 15: "wedge", 8: "hex", 20: "hex"}
CORNERS = {"tet": 4, "pyr": 5, "wedge": 6, "hex": 8}
#: each family split into tetrahedra on its corners, every one positive for an element the right way out
SPLIT = {"hex": ((0, 1, 3, 4), (1, 2, 3, 6), (1, 4, 5, 6), (3, 4, 6, 7), (1, 3, 4, 6)),
         "wedge": ((0, 1, 2, 3), (1, 2, 3, 4), (2, 3, 4, 5)),
         "pyr": ((0, 1, 2, 4), (0, 2, 3, 4)),
         "tet": ((0, 1, 2, 3),)}


def _start(order: int) -> None:
    gmsh.initialize(["-noenv"], interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("Mesh.ElementOrder", order)
    gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
    gmsh.model.add("mixed")


def _hex_box() -> float:
    gmsh.model.occ.addBox(0, 0, 0, 3, 2, 1)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.5)
    gmsh.model.mesh.setTransfiniteAutomatic(recombine=True)
    return 6.0


def _wedges() -> float:
    geo = gmsh.model.geo
    p = [geo.addPoint(*xy, 0, 0.4) for xy in ((0, 0), (2, 0), (0, 1.5))]
    lines = [geo.addLine(p[i], p[(i + 1) % 3]) for i in range(3)]
    s = geo.addPlaneSurface([geo.addCurveLoop(lines)])
    geo.extrude([(2, s)], 0, 0, 1, numElements=[3], recombine=True)
    geo.synchronize()
    return 1.5


def _hex_and_tet() -> float:
    occ = gmsh.model.occ
    a = occ.addBox(0, 0, 0, 1, 1, 1)
    b = occ.addBox(1, 0, 0, 1, 1, 1)
    occ.fragment([(3, a)], [(3, b)])
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.34)
    vols = sorted(t for _d, t in gmsh.model.getEntities(3))
    gmsh.model.mesh.setTransfiniteAutomatic([(3, vols[0])], recombine=True)
    return 2.0


CASES = {"hex": _hex_box, "wedge": _wedges, "hex_tet": _hex_and_tet}


def _built(case: str, order: int):
    """(SolidMesh, the geometry's volume, {gmsh type: count}, the bounding surfaces' element count)"""
    _start(order)
    try:
        volume = CASES[case]()
        gmsh.model.mesh.generate(3)
        vols = sorted(t for _d, t in gmsh.model.getEntities(3))
        types, tags, _n = gmsh.model.mesh.getElements(3)
        counts = {int(t): len(g) for t, g in zip(types, tags, strict=True)}
        bounding = {int(t) for v in vols for _d, t in gmsh.model.getBoundary([(3, v)], oriented=False,
                                                                                combined=False)}
        surface_elements = sum(len(g) for s in bounding for g in gmsh.model.mesh.getElements(2, s)[1])
        mesh = from_gmsh(gmsh, vols, by_tag=True)
    finally:
        gmsh.finalize()
    return mesh, volume, counts, surface_elements


# --------------------------------------------------------------------------- reading the files back to solver order
def _undegenerate_ansys(conn: tuple[int, ...]) -> tuple[int, ...]:
    """A SOLID185 / SOLID186 brick's degenerate form back to the element it stands for (solver order); a SOLID187 as
    it is."""
    c = list(conn)
    if len(c) == 8:
        if c[2] == c[3] and len(set(c[4:])) == 1:
            return (c[0], c[1], c[2], c[4])
        if len(set(c[4:])) == 1:
            return tuple(c[:5])
        if c[2] == c[3] and c[6] == c[7]:
            return (c[0], c[1], c[2], c[4], c[5], c[6])
        return tuple(c)
    if len(c) == 20:
        if len(set(c[4:8])) == 1:
            return tuple(c[i] for i in (0, 1, 2, 3, 4, 8, 9, 10, 11, 16, 17, 18, 19))
        if c[2] == c[3] and c[6] == c[7]:
            return tuple(c[i] for i in (0, 1, 2, 4, 5, 6, 8, 9, 11, 12, 13, 15, 16, 17, 18))
    return tuple(c)


def _from_nastran(conn: tuple[int, ...]) -> tuple[int, ...]:
    back = np.argsort(W.NASTRAN_ORDER[len(conn)])
    return tuple(conn[i] for i in back)


def _read_inp(path: Path) -> tuple[dict[int, tuple[str, tuple[int, ...]]], dict[str, set[int]], dict[str, list]]:
    """{element: (type, connectivity in solver order)}, {elset: elements}, {surface: [(elset, label)]}"""
    els: dict[int, tuple[str, tuple[int, ...]]] = {}
    sets: dict[str, set[int]] = {}
    surfs: dict[str, list] = {}
    mode, cur, typ = None, None, None
    lines: list[str] = []
    for ln in path.read_text().splitlines():
        # a data line that ends in a comma goes on over the next (a 20-node brick: 21 entries, 16 a line)
        if lines and lines[-1].rstrip().endswith(",") and not lines[-1].startswith("*"):
            lines[-1] = lines[-1].rstrip() + " " + ln
        else:
            lines.append(ln)
    for ln in lines:
        if ln.startswith("**"):
            continue
        if ln.startswith("*"):
            mode = None
            if ln.startswith("*ELEMENT,"):
                mode, typ = "el", re.search(r"TYPE=(\w+)", ln).group(1)
            elif ln.startswith("*ELSET,") and "GENERATE" not in ln:
                mode, cur = "set", re.search(r"ELSET=([\w\-]+)", ln).group(1)
                sets.setdefault(cur, set())
            elif ln.startswith("*SURFACE,"):
                mode, cur = "surf", re.search(r"NAME=([\w\-]+)", ln).group(1)
                surfs[cur] = []
            continue
        vals = [v.strip() for v in ln.split(",") if v.strip()]
        if mode == "el":
            conn = tuple(int(v) for v in vals[1:])
            if typ in ("C3D8", "C3D20"):
                conn = _undegenerate_ansys(conn)        # a collapsed brick is a pyramid, as in Ansys
            els[int(vals[0])] = (typ, conn)
        elif mode == "set":
            sets[cur].update(int(v) for v in vals)
        elif mode == "surf":
            surfs[cur].append((vals[0], int(vals[1][1:])))
    return els, sets, surfs


def _kind_of(conn) -> str:
    return f"{FAMILY[len(conn)]}{len(conn)}"


def _check_shapes(name: str, elements: dict[int, tuple[int, ...]], X: dict[int, np.ndarray], volume: float) -> None:
    """Every element (solver order) the right way out - each corner tetrahedron of its split positive - the volumes
    adding up to the geometry's, and every midside node at the middle of its straight edge."""
    total = 0.0
    for e, conn in elements.items():
        fam = FAMILY[len(conn)]
        P = np.array([X[n] for n in conn])
        for t in SPLIT[fam]:
            a, b, c, d = (P[i] for i in t)
            v = float(np.dot(b - a, np.cross(c - a, d - a))) / 6.0
            assert v > 0, f"{name}: element {e} ({_kind_of(conn)}) is inside out"
            total += v
        if len(conn) > CORNERS[fam]:
            for j, (p, q) in enumerate(EDGES[fam]):
                assert np.allclose(P[CORNERS[fam] + j], (P[p] + P[q]) / 2, atol=1e-9), \
                    f"{name}: element {e} midside {j} is not on edge {p}-{q}"
    # gmsh's own pyramid layer is not closed to 1e-9 (2.000007 on the two boxes, in gmsh's mesh before any file):
    # the files are held to the same elements as gmsh's (compared exactly below), the volume to 1e-5
    assert total == pytest.approx(volume, rel=1e-5), name


def _boundary_faces(elements: dict[int, tuple[int, ...]]) -> set[tuple[int, int]]:
    """(element, face label) of every element face no other element shares."""
    seen: dict[frozenset, list] = {}
    for e, conn in elements.items():
        fam = FAMILY[len(conn)]
        for lab, idx in enumerate(FACES[fam], start=1):
            if idx:
                seen.setdefault(frozenset(conn[i] for i in idx), []).append((e, lab))
    return {v[0] for v in seen.values() if len(v) == 1}


# --------------------------------------------------------------------------------------------------- the tests
def test_gmsh_node_orders_match_the_solver_order():
    """Every kind's gmsh-to-solver map puts each midside node at the middle of the edge the solver says, on gmsh's own
    reference element."""
    gmsh.initialize(["-noenv"], interruptible=False)
    try:
        for kind in KINDS.values():
            _name, _dim, _o, nn, loc, _p = gmsh.model.mesh.getElementProperties(kind.gmsh)
            loc = np.asarray(loc).reshape(-1, 3)[list(kind.gmsh_to_solver)]
            for j, (a, b) in enumerate(EDGES[kind.family][:kind.nodes - kind.corners]):
                assert np.allclose(loc[kind.corners + j], (loc[a] + loc[b]) / 2), (kind.name, j)
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("order", [1, 2])
@pytest.mark.parametrize("case", sorted(CASES))
def test_every_file_carries_every_kind_the_right_way_out(tmp_path, case, order):
    mesh, volume, gmsh_counts, surface_elements = _built(case, order)
    assert non_tet(mesh)
    want = Counter()
    for t, c in gmsh_counts.items():
        kind = next(k for k in KINDS.values() if k.gmsh == t)
        want[kind.name] += c
    if case == "hex":
        assert set(want) == {f"hex{8 if order == 1 else 20}"}
    elif case == "wedge":
        assert set(want) == {f"wedge{6 if order == 1 else 15}"}
    else:  # the block meets the tetrahedra through pyramids
        assert {k[:3] for k in want} == {"hex", "pyr", "tet"}

    deck = write_inp(tmp_path / "mesh.inp", mesh)
    exports = W.write_all(tmp_path, mesh)
    assert "error" not in exports["nastran"] and "error" not in exports["ansys"], exports
    X = {int(i): np.asarray(p) for i, p in zip(mesh.node_ids.tolist(), mesh.xyz, strict=True)}

    # ABAQUS / CALCULIX: never more than 16 entries on a data line (CalculiX stops on a 21-entry C3D20 line)
    too_long = [ln for ln in (tmp_path / "mesh.inp").read_text().splitlines()
                if not ln.startswith("*") and len([v for v in ln.split(",") if v.strip()]) > 16]
    assert not too_long, too_long[:2]
    els, sets, surfs = _read_inp(tmp_path / "mesh.inp")
    assert Counter(_kind_of(c) for _t, c in els.values()) == want
    types = Counter(t for t, _c in els.values())
    assert set(types) <= {"C3D8I", "C3D8", "C3D20", "C3D6", "C3D15", "C3D4", "C3D10"}
    # a linear brick is C3D8I (C3D8 locks in bending); only a pyramid is a (collapsed) C3D8
    assert all(len(set(c)) < 8 for t, c in els.values() if t == "C3D8")
    assert sum(deck["element_types"].values()) == len(els)
    if any(k.startswith("pyr") for k in want):
        assert "collapsed" in deck["pyramids"]
    inp_conn = {e: c for e, (_t, c) in els.items()}
    # the elements gmsh made, node for node (solver order), only numbered by solid and kind
    assert sorted(inp_conn.values()) == sorted(tuple(int(v) for v in r[:n])
                                               for r, n in zip(mesh.elements, mesh.element_nodes, strict=True))
    _check_shapes("inp", inp_conn, X, volume)
    inp_faces = {(e, lab) for name, rows in surfs.items() if re.fullmatch(r"Face_\d+", name)
                 for elset, lab in rows for e in sets[elset]}
    assert len(inp_faces) == surface_elements
    assert _boundary_faces(inp_conn) <= inp_faces

    # NASTRAN
    bdf = W.read_bdf(tmp_path / "mesh.bdf")
    card = {"hex": "CHEXA", "wedge": "CPENTA", "pyr": "CPYRAM", "tet": "CTETRA"}
    assert Counter(bdf.element_kinds.values()) == Counter({card[FAMILY[int(re.sub(r"\D", "", k))]]: c
                                                           for k, c in want.items()})
    bdf_conn = {e: _from_nastran(c) for e, c in bdf.elements.items()}
    assert bdf_conn == inp_conn                     # the same numbers, the same elements, in every file
    _check_shapes("bdf", bdf_conn, X, volume)
    bdf_faces = set().union(*bdf.face_elements.values())
    assert bdf_faces == inp_faces and (0 not in {lab for _e, lab in bdf_faces})
    assert len(bdf.face_nodes) == len(mesh.faces)   # SET3 k for the k-th face

    # ANSYS
    cdb = W.read_cdb(tmp_path / "mesh.cdb")
    ansys = Counter(cdb.element_kinds.values())
    if order == 1:
        assert ansys == Counter({"SOLID185": len(els)})
    else:
        assert ansys == Counter({k: v for k, v in (("SOLID186", sum(c for k, c in want.items() if k != "tet10")),
                                                   ("SOLID187", want.get("tet10", 0))) if v})
    cdb_conn = {e: _undegenerate_ansys(c) for e, c in cdb.elements.items()}
    assert cdb_conn == inp_conn
    _check_shapes("cdb", cdb_conn, X, volume)
    on_faces = set().union(*cdb.face_nodes.values())
    assert {n for e, lab in _boundary_faces(cdb_conn) for n in
            (cdb_conn[e][i] for i in FACES[FAMILY[len(cdb_conn[e])]][lab - 1])} <= on_faces


def test_quality_covers_every_kind():
    mesh, _v, _c, _s = _built("hex_tet", 2)
    q = fea_quality.measure(mesh)
    assert q["elements"] == len(mesh.elements) and q["fea_inverted"] == 0
    assert set(q["kinds"]) == {"hex20", "pyr13", "tet10"}
    assert q["fea_min_scaled_jacobian"] <= q["non_tet"]["min_scaled_jacobian"]
    # an element turned inside out is counted whatever its kind
    hexes = np.flatnonzero(mesh.element_nodes == 20)
    bad = mesh.elements.copy()
    bad[hexes[0], :8] = bad[hexes[0], [4, 5, 6, 7, 0, 1, 2, 3]]
    mesh.elements = bad
    assert fea_quality.measure(mesh)["fea_inverted"] == 1


def test_a_writer_that_fails_leaves_the_other_files(tmp_path, monkeypatch):
    mesh, *_ = _built("hex_tet", 1)

    def broken(*_a, **_k):
        raise ValueError("no CHEXA today")

    monkeypatch.setattr(W, "_WRITERS", (("nastran", "mesh.bdf", broken), ("ansys", "mesh.cdb", W.write_cdb)))
    out = W.write_all(tmp_path, mesh)
    assert "CHEXA" in out["nastran"]["error"] and not (tmp_path / "mesh.bdf").exists()
    assert out["ansys"]["elements"] == len(mesh.elements) and (tmp_path / "mesh.cdb").exists()


def test_a_tetrahedral_mesh_stays_as_it_was():
    _start(2)
    try:
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.5)
        gmsh.model.mesh.generate(3)
        mesh = from_gmsh(gmsh, [1], by_tag=True)
    finally:
        gmsh.finalize()
    assert not non_tet(mesh) and mesh.elements.shape[1] == 10
    assert all(f.shape[1] == 3 for f in mesh.faces.values())


def test_engineer_delivery_of_a_mixed_mesh(tmp_path):
    """fea_engineer.write_delivery on a quadratic hexahedra + pyramids + tetrahedra mesh (millimetres): every file,
    and quality.json's worst over every element kind."""
    from meshpipeline.engines.fea_engineer import write_delivery

    _start(2)
    try:
        _hex_and_tet()
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.affineTransform([10, 0, 0, 0, 0, 10, 0, 0, 0, 0, 10, 0])   # 10 x 10 x 20 mm
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(tmp_path / "built_mm.msh"))
        _t, tags, _n = gmsh.model.mesh.getElements(3)
        sicn = gmsh.model.mesh.getElementQualities(np.concatenate(tags).tolist(), "minSICN")
    finally:
        gmsh.finalize()
    fig = write_delivery(tmp_path, tmp_path / "built_mm.msh", controls=[], report="")
    for f in ("mesh.msh", "mesh.inp", "mesh.bdf", "mesh.cdb", "quality.json", "gmsh_spec.json"):
        assert (tmp_path / f).is_file(), f
    q = json.loads((tmp_path / "quality.json").read_text())
    assert q["cells"] == len(sicn) and q["element_order"] == 2 and not q["fatal"]
    assert q["min_sicn"] == pytest.approx(float(np.min(sicn)), abs=1e-4)
    assert set(q["fea"]["quality"]["kinds"]) == {"hex20", "pyr13", "tet10"}
    assert q["deck"]["element_types"]["C3D20 collapsed to a pyramid"] > 0
    assert all("error" not in v for v in q["fea"]["exports"].values())


@pytest.mark.skipif(not (CCX and Path(CCX).exists()), reason="CalculiX (ccx) not installed - set HEXERA_CCX to run")
@pytest.mark.parametrize("order", [1, 2])
@pytest.mark.parametrize("case", sorted(CASES))
def test_calculix_solves_every_kind_as_written(tmp_path, case, order):
    """The deck as written, with only steel, a section, one face held and its own weight added, runs in CalculiX for
    every kind and both orders - the 20-node bricks included (one line of 21 entries stopped it, 18 Dec)."""
    mesh, _volume, _counts, _surface = _built(case, order)
    write_inp(tmp_path / "mesh.inp", mesh)
    (tmp_path / "job.inp").write_text("""*INCLUDE, INPUT=mesh.inp
*MATERIAL, NAME=STEEL
*ELASTIC
210e9, 0.3
*DENSITY
7850.
*SOLID SECTION, ELSET=solid, MATERIAL=STEEL
*BOUNDARY
Face_1, 1, 3, 0.0
*STEP
*STATIC
*DLOAD
solid, GRAV, 9.81, 0., 0., -1.
*NODE FILE
U
*END STEP
""")
    proc = subprocess.run([CCX, "job"], cwd=tmp_path, capture_output=True, text=True, timeout=1200,
                          env={**os.environ, "OMP_NUM_THREADS": "2"})
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "*ERROR" not in out and "Job finished" in out, out[-1500:]


def test_a_linear_brick_bends_as_beam_theory_says_in_calculix(tmp_path):
    """A 100 x 10 x 10 mm steel cantilever of bricks, 4 through its depth, 1 kN on its tip: the deck as written
    bends within 1.5% of Timoshenko beam theory at both orders (C3D8 locked: 3.8% short; C3D8I and C3D20 come
    within 1%, as code_aster does on the same mesh)."""
    if not (CCX and Path(CCX).exists()):
        pytest.skip("CalculiX (ccx) not installed - set HEXERA_CCX to run")
    L, h, E, nu, F = 0.1, 0.01, 210e9, 0.3, 1000.0
    G, A, I = E / (2 * (1 + nu)), h * h, h ** 4 / 12
    beam = F * L ** 3 / (3 * E * I) + F * L / (5 / 6 * G * A)
    for order in (1, 2):
        _start(order)
        try:
            gmsh.model.occ.addBox(0, 0, 0, L, h, h)
            gmsh.model.occ.synchronize()
            gmsh.option.setNumber("Mesh.MeshSizeMax", h / 4)
            gmsh.model.mesh.setTransfiniteAutomatic(recombine=True)
            gmsh.model.mesh.generate(3)
            mesh = from_gmsh(gmsh, [1], by_tag=True)
        finally:
            gmsh.finalize()
        run = tmp_path / f"o{order}"
        run.mkdir()
        write_inp(run / "mesh.inp", mesh)
        deck = (run / "mesh.inp").read_text()
        assert ("TYPE=C3D8I" if order == 1 else "TYPE=C3D20") in deck
        X = {int(i): p for i, p in zip(mesh.node_ids.tolist(), np.asarray(mesh.xyz).tolist(), strict=True)}
        tip = [i for i, p in X.items() if abs(p[0] - L) < 1e-9]
        (run / "job.inp").write_text(
            "*INCLUDE, INPUT=mesh.inp\n*MATERIAL, NAME=STEEL\n*ELASTIC\n210e9, 0.3\n"
            "*SOLID SECTION, ELSET=solid, MATERIAL=STEEL\n*NSET, NSET=TIPN\n"
            + "\n".join(", ".join(map(str, tip[i:i + 16])) for i in range(0, len(tip), 16))
            + "\n*BOUNDARY\n" + "\n".join(f"{i}, 1, 3, 0.0" for i, p in X.items() if abs(p[0]) < 1e-9)
            + "\n*STEP\n*STATIC\n*CLOAD\n" + "\n".join(f"{i}, 3, {-F / len(tip):.9e}" for i in tip)
            + "\n*NODE PRINT, NSET=TIPN\nU\n*END STEP\n")
        proc = subprocess.run([CCX, "job"], cwd=run, capture_output=True, text=True, timeout=1200,
                              env={**os.environ, "OMP_NUM_THREADS": "2"})
        assert proc.returncode == 0 and "*ERROR" not in proc.stdout + proc.stderr, (proc.stdout + proc.stderr)[-1500:]
        uz = [float(p[3]) for ln in (run / "job.dat").read_text().splitlines()
              if len(p := ln.split()) == 4 and p[0].isdigit()]
        got = -sum(uz) / len(uz)
        assert abs(got / beam - 1) < 0.015, (order, got, beam)


def test_the_unv_record_names_the_groups_code_aster_cuts():
    from meshpipeline.engines.fea_engineer import _unv_names

    assert _unv_names({"tip": {}, "fixed": {}}) == {}
    rec = _unv_names({"fixed_end": {}, "tip": {}})
    assert rec["code_aster_names"] == {"fixed_end": "fixed_en"} and "fixed_end is fixed_en" in rec["note"]
    rec = _unv_names({"load_side_a": {}, "load_side_b": {}})
    assert "read as one group (load_sid)" in rec["note"]
