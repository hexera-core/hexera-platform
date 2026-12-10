"""The FEA model deck: the spec adapter, the prism reading of a milled plate, its sweep and projected shell, the
local brick/tetrahedra fallback, bolt joints and bolt circles, and the Nastran / CalculiX decks. Every part here is
synthetic, built with the CAD kernel or by hand."""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines import bolt_joints as bj
from meshpipeline.engines import model_deck as md
from meshpipeline.engines import model_spec as msp

# ------------------------------------------------------------------------------------------------ the spec adapter

SPEC = {
    "analysis": ["modal", "static"],
    "bodies": {"bottom": {"treatment": "solid_hex", "size_mm": 8}, "top": {"treatment": "shell",
                                                                          "element_order": 1}},
    "connections": [{"kind": "bolt", "between": ["bottom", "top"], "at": "holes", "element": "CBUSH",
                     "stiffness": {"K1": 1e5}}],
    "constraints": [{"kind": "spc", "at": "central_node_of:bottom.bolt_circle", "dofs": "123456", "via": "rbe2"}],
    "loads": [{"kind": "grav", "g": 1.0, "axes": ["x", "y", "z"], "separate_subcases": True}],
    "notes": "kept",
}


def test_the_spec_is_read_through_one_key_table():
    s = msp.read_spec(SPEC)
    assert s.analysis == ("modal", "static")
    assert s.body("bottom").treatment == "solid_hex" and s.body("bottom").size_mm == 8.0
    assert s.body("top").element_order == 1 and s.body("nowhere").treatment is None
    assert s.connections[0].between == ("bottom", "top") and s.connections[0].stiffness == {"K1": 1e5}
    assert msp.target(s.constraints[0].at) == ("central_node_of", "bottom.bolt_circle")
    assert s.loads[0].axes == ("x", "y", "z") and s.loads[0].separate
    assert s.extra == {"notes": "kept"}


def test_a_renamed_intake_key_is_one_line(monkeypatch):
    raw = {"bodies": {"bottom": {"how": "solid_hex"}}}
    assert msp.read_spec(raw).body("bottom").treatment is None
    monkeypatch.setitem(msp.KEYS, "treatment", "how")
    assert msp.read_spec(raw).body("bottom").treatment == "solid_hex"


def test_nothing_in_the_spec_raises():
    s = msp.read_spec({"bodies": {"a": "junk"}, "connections": ["x"], "constraints": [None], "loads": [3]})
    assert s.body("a").treatment is None and not s.connections and not s.constraints and not s.loads
    assert msp.read_spec(None).analysis == ("modal", "static")


# ------------------------------------------------------------------------------------------------- bolt joints

def _hole(body, centre, axis, r, lo, hi):
    return bj.BodyHole(body=body, centre=np.array(centre, float), axis=np.array(axis, float), radius=r, lo=lo, hi=hi)


def test_coaxial_holes_that_meet_are_a_joint_at_their_contact_point():
    a = _hole("bottom", [7.5, 5, 60], [1, 0, 0], 3.3, -7.5, 7.5)         # through a 15 mm plate, x 0..15
    b = _hole("side", [22, 5, 60], [1, 0, 0], 2.5, -7, 7)                # tapped, x 15..29
    c = _hole("side", [22, 5, 120], [1, 0, 0], 2.5, -7, 7)               # another axis
    got = bj.find_joints({"bottom": [a], "side": [b, c]})
    assert len(got) == 1
    assert np.allclose(got[0].point, [15, 5, 60]) and np.allclose(got[0].axis, [1, 0, 0])


def test_holes_apart_along_the_axis_are_no_joint():
    a = _hole("a", [7.5, 0, 0], [1, 0, 0], 3.3, -7.5, 7.5)
    b = _hole("b", [30, 0, 0], [1, 0, 0], 2.5, -7, 7)                    # starts at 23: a 8 mm gap
    assert not bj.find_joints({"a": [a], "b": [b]})


def test_a_ring_of_free_holes_is_a_bolt_circle():
    hs = [_hole("bottom", [7.5, 300 + 200 * math.cos(t), 300 + 200 * math.sin(t)], [1, 0, 0], 3.3, -7.5, 7.5)
          for t in np.linspace(0, 2 * math.pi, 24, endpoint=False)]
    stray = _hole("bottom", [7.5, 20, 20], [1, 0, 0], 3.3, -7.5, 7.5)
    circles = bj.bolt_circles({"bottom": hs + [stray]}, [])
    assert len(circles) == 0                                              # the stray hole spoils the fit ...
    circles = bj.bolt_circles({"bottom": hs}, [])
    assert len(circles) == 1 and abs(circles[0].radius - 200) < 1e-6 and circles[0].name == "bottom.bolt_circle"
    assert np.allclose(circles[0].centre, [7.5, 300, 300])


def test_the_default_stiffness_is_cited_and_the_spec_wins():
    k, src = bj.stiffness(None)
    assert k == bj.DEFAULT_STIFFNESS and "VDI 2230" in src and "Huth" in src
    k, src = bj.stiffness({"k1": 1e5})
    assert k["K1"] == 1e5 and k["K2"] == bj.DEFAULT_STIFFNESS["K2"] and src.startswith("from the spec (K1)")
    k, src = bj.stiffness([1, 2, 3, 4, 5, 6])
    assert k["K6"] == 6.0 and src == "from the spec"


def test_a_fastener_is_one_axis_of_convex_cylinders():
    shank = (np.array([0, 0, 0.0]), np.array([0, 0, 1.0]), 3.0, True)
    head = (np.array([0, 0, 20.0]), np.array([0, 0, -1.0]), 5.0, True)
    assert bj.fastener_axis([shank, head])[2] == 3.0
    off = (np.array([1.0, 0, 0]), np.array([0, 0, 1.0]), 5.0, True)
    assert bj.fastener_axis([shank, off]) is None


def test_a_spider_on_a_line_is_flagged():
    assert not bj.spread(np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0.0]]))
    assert bj.spread(np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0.0]]))


# ------------------------------------------------------------------------------------------------------- decks

def _small_model() -> md.Model:
    """A 2 x 2 x 1 block of bricks bolted to a 2 x 2 shell above it, held by an RBE2 under the block."""
    m = md.Model(title="small")
    g = np.array([[i * 10.0, j * 10.0, k * 10.0] for k in range(2) for j in range(3) for i in range(3)])
    ids = m.add_nodes(g)
    n = lambda i, j, k: ids[k * 9 + j * 3 + i]  # noqa: E731
    hexa = [[n(i, j, 0), n(i + 1, j, 0), n(i + 1, j + 1, 0), n(i, j + 1, 0),
             n(i, j, 1), n(i + 1, j, 1), n(i + 1, j + 1, 1), n(i, j + 1, 1)] for j in range(2) for i in range(2)]
    m.blocks.append(md.Block("CHEXA", np.array(hexa), m.new_pid({"kind": "PSOLID", "body": "b", "label": "b"}), "b"))
    s = m.add_nodes(np.array([[i * 10.0, j * 10.0, 15.0] for j in range(3) for i in range(3)]))
    q = [[s[j * 3 + i], s[j * 3 + i + 1], s[(j + 1) * 3 + i + 1], s[(j + 1) * 3 + i]] for j in range(2) for i in range(2)]
    m.blocks.append(md.Block("CQUAD4", np.array(q), m.new_pid({"kind": "PSHELL", "t": 2.0, "body": "p",
                                                                "label": "p"}), "p", zoffs=np.full(4, -1.0)))
    k, src = bj.stiffness(None)
    bp = m.new_pid({"kind": "PBUSH", "k": k, "label": src})
    a, b = m.add_node([10, 10, 10]), m.add_node([10, 10, 10])
    m.rigids.append(md.Rigid("RBE2", a, ids[9:], "123", "block top"))
    m.rigids.append(md.Rigid("RBE2", b, s, "123456", "plate", shell=True))
    x, y, _z = bj.bolt_frame(np.array([0, 0, 1.0]))
    m.bushes.append(md.Bush(a, b, bp, m.coord_for(x, y), "bolt"))
    c = m.add_node([10, 10, 0])
    m.rigids.append(md.Rigid("RBE2", c, ids[:9], "123", "base"))
    m.spc[c] = "123456"
    m.grav = [("x", np.array([1.0, 0, 0])), ("y", np.array([0, 1.0, 0])), ("z", np.array([0, 0, 1.0]))]
    return m


def test_small_field_reals_fit_eight_characters():
    for v in (70000.0, 0.33, 2.7e-9, 9810.0, -1.25e-12, 1e12, 123456.789, -0.000123):
        s = md._f8(v)
        assert len(s) <= 8 and "." in s
        assert abs(_nastran_float(s) - v) <= 1e-4 * abs(v)


def _nastran_float(s: str) -> float:
    body = s[1:] if s[0] in "+-" else s
    sign = -1.0 if s[0] == "-" else 1.0
    for k in range(1, len(body)):
        if body[k] in "+-":
            return sign * float(body[:k] + "e" + body[k:])
    return sign * float(body)


def test_the_nastran_decks_read_back_whole(tmp_path):
    from meshpipeline.engines import model_check as mc

    m = _small_model()
    md.write_sol101(tmp_path / "s101.bdf", m)
    md.write_sol103(tmp_path / "s103.bdf", m)
    for f in ("s101.bdf", "s103.bdf"):
        got = mc.read_bdf(tmp_path / f)
        assert got["missing"] == {"grids": 0, "pids": 0, "cids": 0, "mids": 0, "loads": 0, "sets": 0}
        assert got["cards"]["CHEXA"] == 4 and got["cards"]["CQUAD4"] == 4 and got["cards"]["CBUSH"] == 1
        assert got["cards"]["RBE2"] == 3 and got["cards"]["GRID"] == len(m.xyz)
    text = (tmp_path / "s101.bdf").read_text()
    cards = [ln.split()[0] for ln in text.splitlines() if ln and not ln.startswith("$")]
    assert cards.count("SUBCASE") == 3 and cards.count("GRAV") == 3 and "SOL" in cards
    assert "EIGRL" in (tmp_path / "s103.bdf").read_text()
    # NOTE-spec12: each subcase's LOAD combines its GRAV; the PARAMs a Nastran user expects
    assert cards.count("LOAD") == 6 and all(p in text for p in md.PARAMS)       # 3 selected, 3 bulk


def test_the_read_back_catches_a_missing_set_material_or_load(tmp_path):
    from meshpipeline.engines import model_check as mc

    m = _small_model()
    md.write_sol101(tmp_path / "s101.bdf", m)
    text = (tmp_path / "s101.bdf").read_text()
    lines = text.splitlines()
    lines = [ln for ln in lines if not ln.startswith(("MAT1", "GRAV    ,      102", "SPC1"))]
    (tmp_path / "bad.bdf").write_text("\n".join(lines) + "\n")
    got = mc.read_bdf(tmp_path / "bad.bdf")["missing"]
    assert got["mids"] > 0 and got["sets"] > 0


def test_a_free_model_selects_no_spc_set(tmp_path):
    from meshpipeline.engines import model_check as mc

    m = _small_model()
    m.spc.clear()
    md.write_sol103(tmp_path / "free.bdf", m)
    assert "SPC = 1" not in (tmp_path / "free.bdf").read_text()
    assert mc.read_bdf(tmp_path / "free.bdf")["missing"]["sets"] == 0


def test_each_joint_gets_its_own_default_stiffness():
    # an M6 through two 10 mm aluminium plates is the table's own joint
    k, src = bj.joint_stiffness(6.6, 10.0, 10.0, 70000.0, 70000.0)
    assert abs(k["K1"] - bj.DEFAULT_STIFFNESS["K1"]) / bj.DEFAULT_STIFFNESS["K1"] < 0.05
    assert abs(k["K2"] - bj.DEFAULT_STIFFNESS["K2"]) / bj.DEFAULT_STIFFNESS["K2"] < 0.05
    assert src.startswith("default for an M6") and "replace" in src
    # a bigger bolt through thinner plates: stiffer along the bolt, the size read from the clearance hole
    k8, _ = bj.joint_stiffness(9.0, 2.0, 2.0, 70000.0, 70000.0)
    assert bj.bolt_size(9.0) == 8 and k8["K1"] > k["K1"]
    # steel plates are stiffer in shear than aluminium ones
    ks, _ = bj.joint_stiffness(6.6, 10.0, 10.0, 210000.0, 210000.0)
    assert ks["K2"] > k["K2"]
    # a hole no bolt size fits keeps the cited M6 table, and the spec's values still win
    assert bj.joint_stiffness(60.0, 10, 10, 7e4, 7e4)[0] == bj.DEFAULT_STIFFNESS
    assert bj.stiffness({"K1": 1.0}, (k, src))[0]["K2"] == k["K2"]


def test_the_calculix_deck_reals_and_grounded_support(tmp_path):
    m = _small_model()
    md.write_inp(tmp_path / "a.inp", m, analysis="static")
    text = (tmp_path / "a.inp").read_text().splitlines()
    for i, ln in enumerate(text):
        if ln.startswith("*SPRING"):
            assert "." in text[i + 2]                    # a bare integer stiffness is read as a DOF line
    assert any(ln.startswith("*NSET, NSET=NSPC") for ln in text)
    assert sum(ln.startswith("*ELEMENT, TYPE=SPRING2, ELSET=G") for ln in text) == 6   # 3 forces + 3 moments
    assert any("OFFSET=0.5" in ln for ln in text)     # ZOFFS -1 on a 2 mm wall


def test_the_model_mass_and_connectivity():
    from meshpipeline.engines import model_check as mc

    m = _small_model()
    assert abs(m.mass() - (20 * 20 * 10 + 20 * 20 * 2) * 2.7e-9) < 1e-15
    got = mc.connectivity(m)
    assert got == {"parts": 1, "parts_without_spc": 0, "orphan_nodes": 0}
    assert mc.spiders(m)["on_a_line"] == []


# ---------------------------------------------------------------------------------------- the plate, with OCC

def _plate():
    """120 x 80 x 10 plate (z up), a 60 x 40 pocket 7 deep from the top, a through hole."""
    pytest.importorskip("OCP.BRepPrimAPI")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    b = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 120, 80, 10).Shape()
    p = BRepPrimAPI_MakeBox(gp_Pnt(30, 20, 3), 60, 40, 10).Shape()
    h = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(15, 40, -1), gp_Dir(0, 0, 1)), 3.3, 12).Shape()
    s = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(b, p).Shape(), h).Shape()
    return s


def test_a_milled_plate_reads_as_a_prism_stack():
    from meshpipeline.engines import plate_prism as pp

    pr = pp.read(pp.solids_of(_plate())[0])
    assert np.allclose(pr.axis, [0, 0, 1]) and np.allclose(pr.levels, [0, 3, 10], atol=1e-6)
    assert pr.sweepable and abs(pr.volume_check()) < 1e-6
    assert len(pr.holes) >= 1 and any(h.through for h in pr.holes)
    t = sorted({round(pr.column(c)[0], 6) for c in range(len(pr.cells))})
    assert t == [3.0, 10.0]


def test_a_hole_across_the_plate_is_filled_for_the_sweep_and_kept():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines import plate_prism as pp

    e = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-1, 10, 5), gp_Dir(1, 0, 0)), 2.5, 15).Shape()   # clear of the rest
    s = pp.solids_of(BRepAlgoAPI_Cut(_plate(), e).Shape())[0]
    pr = pp.read(s)
    assert len(pr.cross_holes) == 1 and pr.sweepable
    assert abs(pr.filled_mm3 - math.pi * 2.5 ** 2 * 14) < 0.5
    assert not pp.read(s, fill_cross_holes=False).sweepable


def test_the_sweep_and_the_projected_shell_carry_the_plate():
    from meshpipeline.engines import plate_prism as pp
    from meshpipeline.engines import plate_sweep as ps

    pr = pp.read(pp.solids_of(_plate())[0])
    # a hand-made flat mesh: one quad per cell (each cell's box corners are not needed: the sweep reads cells only)
    pts, quads, cells = [], [], []
    for c, p in enumerate(pr.cell_points):
        k = len(pts)
        pts += [p + d for d in ([-0.5, -0.5, 0], [0.5, -0.5, 0], [0.5, 0.5, 0], [-0.5, 0.5, 0])]
        quads.append([k, k + 1, k + 2, k + 3])
        cells.append(c)
    flat = ps.Flat(xyz=np.array(pts), quads=np.array(quads), trias=np.zeros((0, 3), int), cell=np.array(cells),
                   level=pr.levels[0])
    sw = ps.sweep(pr, flat, 5.0)
    assert sw.hex_share == 1.0 and sum(sw.layers) >= ps.MIN_LAYERS
    v = md.solid_volumes(sw.xyz, sw.hexa, "CHEXA")
    assert (v > 0).all()
    t = {c: pr.column(c)[0] for c in range(len(pr.cells))}
    assert abs(v.sum() - sum(t[c] for c in cells)) < 1e-6
    sh = ps.plate_shell(pr, ps.Flat(xyz=flat.xyz + [0, 0, 5.0], quads=flat.quads, trias=flat.trias, cell=flat.cell,
                                    level=5.0))
    floor = [e for e, c in enumerate(cells) if abs(t[c] - 3.0) < 1e-9]
    assert np.allclose(sh.thickness[floor], 3.0) and np.allclose(np.abs(sh.zoffs[floor]), 3.5)


def test_two_triangles_side_by_side_become_a_quad():
    from meshpipeline.engines import plate_sweep as ps

    flat = ps.Flat(xyz=np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0.0]]), quads=np.zeros((0, 4), int),
                   trias=np.array([[0, 1, 2], [0, 2, 3]]), cell=np.array([0, 0]), level=0.0)
    assert ps.pair_triangles(flat) == 1 and len(flat.trias) == 0 and len(flat.quads) == 1
    other = ps.Flat(xyz=flat.xyz, quads=np.zeros((0, 4), int), trias=np.array([[0, 1, 2], [0, 2, 3]]),
                    cell=np.array([0, 1]), level=0.0)
    assert ps.pair_triangles(other) == 0                         # never across a cell's edge


def test_the_local_fallback_bricks_tetrahedra_and_pyramids(tmp_path):
    pytest.importorskip("gmsh")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.engines import plate_fallback as pf
    from meshpipeline.engines import plate_prism as pp

    e = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-1, 10, 5), gp_Dir(1, 0, 0)), 2.5, 15).Shape()   # clear of the rest
    s = pp.solids_of(BRepAlgoAPI_Cut(_plate(), e).Shape())[0]
    got = pf.mesh_mixed(s, None, tmp_path, size_mm=5.0)
    r = got.record
    assert "fallback" not in r
    assert r["hexa"] > 0 and r["tetra"] > 0 and r["pyramids"] > 0 and r["tet_pieces"] >= 1
    assert abs(r["mesh_volume_mm3"] - r["cad_volume_mm3"]) < 1e-3 * r["cad_volume_mm3"]
    # no crack between the bricks and the tetrahedra: the free faces are the CAD's surface
    assert abs(r["free_face_area_mm2"] - r["cad_area_mm2"]) < 1e-3 * r["cad_area_mm2"]


# ------------------------------------------------------------------------------------------------------- bonds

def test_an_rbe3_in_equations_follows_any_rigid_motion():
    m = md.Model(title="r")
    face = m.add_nodes(np.array([[0, 0, 0], [6, 0, 0], [6, 4, 1.0], [0, 5, 0.5]]))
    ref = m.add_node([2.0, 1.0, 3.0])
    r = md.Rigid("RBE3", ref, face, "123456", "t")
    eqs = dict(md._rbe3_equations(m, r))
    t, th = np.array([0.3, -0.2, 0.5]), np.array([0.01, -0.02, 0.015])
    u = {int(n): t + np.cross(th, m.nodes[n - 1]) for n in face}
    got = {d: sum(c * u[j][q - 1] for j, q, c in terms) for d, terms in eqs.items()}
    want = np.r_[t + np.cross(th, m.nodes[ref - 1]), th]
    assert np.allclose([got[d] for d in range(1, 7)], want)


def test_a_wall_standing_on_a_block_is_bonded_along_its_edge():
    from meshpipeline.engines import model_build as mb

    m = md.Model(title="bond")
    g = np.array([[i * 5.0, j * 5.0, k * 5.0] for k in range(3) for j in range(5) for i in range(5)])
    ids = m.add_nodes(g)
    n = lambda i, j, k: ids[k * 25 + j * 5 + i]  # noqa: E731
    hexa = [[n(i, j, k), n(i + 1, j, k), n(i + 1, j + 1, k), n(i, j + 1, k), n(i, j, k + 1), n(i + 1, j, k + 1),
             n(i + 1, j + 1, k + 1), n(i, j + 1, k + 1)] for k in range(2) for j in range(4) for i in range(4)]
    m.blocks.append(md.Block("CHEXA", np.array(hexa), m.new_pid({"kind": "PSOLID", "body": "block"}), "block"))
    s = m.add_nodes(np.array([[x, 10.0, z] for z in np.linspace(10, 30, 5) for x in np.linspace(0, 20, 7)]))
    q = [[s[j * 7 + i], s[j * 7 + i + 1], s[(j + 1) * 7 + i + 1], s[(j + 1) * 7 + i]] for j in range(4) for i in range(6)]
    m.blocks.append(md.Block("CQUAD4", np.array(q), m.new_pid({"kind": "PSHELL", "t": 2.0, "body": "wall"}), "wall"))
    bodies = {"block": mb.Body("block", None, kind="solid", ids=ids, size=5.0),
              "wall": mb.Body("wall", None, kind="shell", ids=s, size=5.0)}
    spec = msp.read_spec({"connections": [{"kind": "bonded", "between": ["wall", "block"]}]})
    got = mb.make_bonds(m, bodies, spec)
    assert got["made"] == 7 and got["pairs"][0]["dependent"] == "wall"      # the 7 nodes of its lower edge
    tied = sorted(r.centre for r in m.rigids)
    assert tied == sorted(int(x) for x in s[:7])
    assert all(r.kind == "RBE3" and r.cm == "123456" and len(r.nodes) == 4 for r in m.rigids)
