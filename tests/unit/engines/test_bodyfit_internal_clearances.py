# Responsibility: Verify INT-tmp44 on synthetic shapes: the internal plan's wall cell comes from the main passage, never
# from a clearance far narrower than it; a clearance is refined to a counted cap only while the plan affords it, else
# kept at the wall cell (or closed over on the inside wrap's wall) and said with its numbers; a plan with no such
# clearance is the plan it was; the inside wrap is sized to the passage, not to the clearance.
from __future__ import annotations

import math
import re
from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.engines import passage as PA
from meshpipeline.engines.bodyfit import internal_mesh as IM
from meshpipeline.engines.bodyfit import internal_plan as IP


def _sheet(nx: int, ny: int, sx: float, sy: float):
    """A flat wall of nx x ny points (metres) and its triangles."""
    xs, ys = np.linspace(0.0, sx, nx), np.linspace(0.0, sy, ny)
    pts = np.array([(x, y, 0.0) for y in ys for x in xs])
    faces = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = i + nx * j
            faces += [(a, a + 1, a + nx + 1), (a, a + nx + 1, a + nx)]
    return pts, np.array(faces)


def _drum(n_theta: int = 120, nz: int = 12, R: float = 0.02, H: float = 0.01):
    """A cylinder's wall (the frame round a rotor): n_theta x nz points, closed round."""
    th = np.linspace(0.0, 2 * np.pi, n_theta, endpoint=False)
    zs = np.linspace(0.0, H, nz)
    pts = np.array([(R * math.cos(t), R * math.sin(t), z) for z in zs for t in th])
    faces = []
    for j in range(nz - 1):
        for i in range(n_theta):
            a, b = i + n_theta * j, (i + 1) % n_theta + n_theta * j
            faces += [(a, b, b + n_theta), (a, b + n_theta, a + n_theta)]
    return pts, np.array(faces), th


def _slot_duct():
    """A 5 mm duct's wall with a 0.2 mm slot beside it over a tenth of the wall."""
    pts, faces = _sheet(40, 40, 0.05, 0.05)
    r = np.full(len(pts), 0.005)
    slot = pts[:, 0] < 0.005
    r[slot] = 0.0001
    return pts, faces, r, slot


def _tip_gaps(blades: int = 7):
    """An annulus 8 mm across round a hub, with a ring of 0.1 mm gaps where the blade tips pass the frame."""
    pts, faces, th = _drum()
    r = np.full(len(pts), 0.004)
    tips = np.zeros(len(pts), bool)
    for k in range(blades):
        c = 2 * np.pi * k / blades
        d = np.abs(np.angle(np.exp(1j * (np.tile(th, len(pts) // len(th)) - c))))
        tips |= d < 0.06
    r[tips] = 0.00005
    return pts, faces, r, tips


KW = {"port_diameters": [0.02, 0.02], "volume_m3": 2e-5, "wall_area_m2": 0.0, "layers": 5}


def _plan(pts, faces, r, **kw):
    return IP.make_sizes(points=pts, faces=faces, radius=r, **{**KW, "cell_limit": 10 ** 12, **kw})


def test_the_main_passage_is_where_the_fluid_lies_not_where_most_wall_is():
    # 60% of the wall in 0.05-0.1 mm gaps (a rotor's rim in its frame), the fluid in the 8 mm annulus
    r = np.concatenate([np.full(60, 0.00005), np.full(40, 0.004)])
    s = PA.clearance_split(r, np.ones(100))
    assert s is not None and s["main"] == pytest.approx(0.004)
    assert s["under"] == pytest.approx(PA.CLEARANCE_SHARE * 0.004)
    assert int(s["mask"].sum()) == 60 and s["wall_share"] == pytest.approx(0.6)
    assert s["fluid_share"] < PA.CLEARANCE_FLUID_MAX


def test_narrow_passages_the_flow_goes_through_are_no_clearances():
    # a fin stack: 0.4 mm gaps over 90% of the wall hold a quarter of the fluid - they are the flow's way
    fins = np.concatenate([np.full(90, 0.0002), np.full(10, 0.005)])
    assert PA.clearance_split(fins, np.ones(100)) is None
    # a 12 mm side passage off a 140 mm chamber is far over a twentieth of it
    side = np.concatenate([np.full(30, 0.006), np.full(70, 0.07)])
    assert PA.clearance_split(side, np.ones(100)) is None
    # one passage width, or a mild narrowing: none
    assert PA.clearance_split(np.full(50, 0.005), np.ones(50)) is None
    assert PA.clearance_split(np.concatenate([np.full(10, 0.003), np.full(90, 0.005)]), np.ones(100)) is None


def test_a_plain_duct_plans_exactly_as_before():
    pts, faces = _sheet(30, 30, 0.05, 0.05)
    r = np.full(len(pts), 0.005)
    r[pts[:, 0] < 0.005] = 0.003                    # a real narrower passage beside it: no clearance
    s = _plan(pts, faces, r)
    assert "clearances" not in s
    areas = IP.point_areas(pts, faces)
    floor = min(0.02 / IP.FLOOR_DIVISIONS, 2.0 * IP.area_percentile(r, areas, IP.GATE_PERCENTILE) / IP.CELLS_ACROSS)
    ceiling = 0.02 / IP.CEILING_DIVISIONS
    assert np.allclose(s["sizes"], np.clip(2.0 * r / IP.CELLS_ACROSS, floor, ceiling))
    assert s["floor_m"] == pytest.approx(floor) and s["cells_across"] == IP.CELLS_ACROSS
    assert not any("gaps under" in n for n in s["notes"])


def test_a_slot_beside_a_duct_sets_no_floor_and_is_refined_to_the_cap_when_affordable(monkeypatch):
    monkeypatch.setattr(IP, "CLEARANCE_ADDED_MAX", 100.0)       # a plan that affords the slot
    pts, faces, r, slot = _slot_duct()
    s = _plan(pts, faces, r)
    c = s["clearances"]
    assert c["rule"] == IP.RULE_CLEARANCE and c["refined"] is True
    assert c["main_passage_mm"] == pytest.approx(10.0) and c["under_mm"] == pytest.approx(0.5)
    # the duct's wall is the duct's: 2 r / 13 of its own 5 mm, never the slot's
    assert np.allclose(s["sizes"][~slot], 2 * 0.005 / IP.CELLS_ACROSS)
    # the slot: CLEARANCE_CELLS across its 0.2 mm, no more
    assert np.allclose(s["sizes"][slot], 2 * 0.0001 / IP.CLEARANCE_CELLS)
    assert c["open"]["places"] == 1
    assert any("meshed with about 4 cells across" in n and "10 mm main passage" in n for n in s["notes"])


def test_a_slot_the_plan_cannot_afford_keeps_the_wall_cell_and_is_said_with_numbers(monkeypatch):
    pts, faces, r, slot = _slot_duct()
    # the slot's 4 cells across would more than add half the duct's cells: not afforded
    held = _plan(pts, faces, r)
    need = int(held["clearances"]["refine_cells"])
    assert need - held["needed_cells"] > IP.CLEARANCE_ADDED_MAX * held["needed_cells"]
    # ...and with that share allowed, the cell budget holds it the same way
    monkeypatch.setattr(IP, "CLEARANCE_ADDED_MAX", 100.0)
    over = _plan(pts, faces, r, soft_budget=need - 1, cell_limit=need - 1)
    assert over["clearances"]["refined"] is False and over["clearances"]["refine_cells"] == need
    c = held["clearances"]
    assert c["refined"] is False and c["refine_cells"] == need
    # bridged: the slot keeps the duct's smallest wall cell, the duct keeps its 13 across
    assert np.allclose(held["sizes"][slot], held["floor_m"])
    assert held["floor_m"] == pytest.approx(min(0.02 / IP.FLOOR_DIVISIONS, 2 * 0.005 / IP.CELLS_ACROSS))
    assert held["cells_across"] == IP.CELLS_ACROSS
    words = c["words"]
    share = round(100.0 * c["open"]["wall_share"])
    assert 8 <= share <= 10
    assert words.startswith(f"gaps under 0.5 mm, at 1 place that makes up {share}% of the wall, are not resolved")
    assert f"{IP._about_cells(need)} cells" in words and "10 mm main passage" in words
    assert re.search(r"\d,\d{3}", words) is None                       # big numbers rounded, never 93,526,001
    assert words in held["notes"]
    # the part's need is the duct's, not the slot's (before INT-tmp44 the slot set the floor and the need)
    assert held["needed_cells"] < need


def test_a_ring_of_tip_gaps_is_counted_by_place_and_closed_over_on_the_wrapped_wall(monkeypatch):
    pts, faces, r, tips = _tip_gaps(7)
    s = _plan(pts, faces, r, sealed_m=0.0005)          # the wrap sealed gaps up to 0.5 mm
    c = s["clearances"]
    assert c["closed"]["places"] == 7 and "open" not in c and c["refined"] is False
    assert c["words"].startswith("gaps under 0.4 mm are closed over: 7 places")
    assert np.allclose(s["sizes"][tips], s["floor_m"])                 # never refined: the wall is closed there
    assert np.allclose(s["sizes"][~tips], 2 * 0.004 / IP.CELLS_ACROSS)
    # on the CAD's own faces (no wrap) the same gaps are left at the wall cell and said...
    s1 = _plan(pts, faces, r)
    assert s1["clearances"]["open"]["places"] == 7 and s1["clearances"]["refined"] is False
    assert "gaps under 0.4 mm, at 7 places that together make up" in s1["clearances"]["words"]
    assert "are not resolved" in s1["clearances"]["words"]
    # ...or refined to the cap when the plan affords them
    monkeypatch.setattr(IP, "CLEARANCE_ADDED_MAX", 100.0)
    s2 = _plan(pts, faces, r, soft_budget=10 ** 9)
    assert s2["clearances"]["open"]["places"] == 7 and s2["clearances"]["refined"] is True
    assert np.allclose(s2["sizes"][tips], 2 * 0.00005 / IP.CLEARANCE_CELLS)


def test_a_crevice_of_microns_is_never_chased():
    pts, faces = _sheet(30, 30, 0.05, 0.05)
    r = np.full(len(pts), 0.01)
    r[:5] = 1e-6
    s = _plan(pts, faces, r)
    assert s["clearances"]["refined"] is False
    assert s["h_min_m"] == pytest.approx(0.02 / IP.FLOOR_DIVISIONS)


def test_the_plan_words_carry_the_clearances():
    pts, faces, r, _tips = _tip_gaps(5)
    s = _plan(pts, faces, r, sealed_m=0.0005)
    plan = {"cells_across": s["cells_across"], "h_narrow_m": s["h_narrow_m"], "h_max_m": s["h_max_m"],
            "layer_words": "5 layers", "estimated_cells": s["estimated_cells"], "size_notes": s["notes"]}
    said = IP.plan_words(plan)
    assert "gaps under 0.4 mm are closed over: 5 places" in said
    for tool in ("alpha", "wrap", "gmsh", "mmg", "snappy"):
        assert tool not in s["clearances"]["words"]


def test_the_gate_pass_does_not_chase_a_clearance_the_plan_kept():
    law = SimpleNamespace(many=lambda X: np.full(len(X), 0.5))      # 0.5 mm cells at every node
    nodes = np.zeros((3, 3))
    across = np.array([0.2, 10.0, 5.0])                              # gaps of 0.1, 5 and 2.5 mm
    spec = {"clearances": {"under_mm": 0.5, "refined": False}}
    out = IM.clearances_set_aside(spec, nodes, across, law)
    assert np.isinf(out[0]) and out[1] == 10.0 and out[2] == 5.0
    assert np.array_equal(IM.clearances_set_aside({"clearances": {"under_mm": 0.5, "refined": True}}, nodes, across,
                                                  law), across)
    assert np.array_equal(IM.clearances_set_aside({}, nodes, across, law), across)




def _box(lo, hi):
    """A closed box's triangles (mm), wound with its normals out of the box."""
    import pyvista as pv
    b = pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2])).triangulate()
    F = np.asarray(b.faces).reshape(-1, 4)[:, 1:]
    T = np.asarray(b.points, float)[F]
    vol = float(np.einsum("ij,ij->i", T[:, 0], np.cross(T[:, 1], T[:, 2])).sum()) / 6.0
    return T if vol > 0 else T[:, ::-1]


def _chamber(gap: float):
    """A 40 x 40 x 60 mm chamber round a block that comes within `gap` mm of one side wall: the part's inside faces,
    and their fluid sides as the wrap marks them (+1: the fluid on the normal side)."""
    outer = _box((-20.0, -20.0, -30.0), (20.0, 20.0, 30.0))
    block = _box((-15.0, -15.0, -20.0), (20.0 - gap, 15.0, 20.0))
    T = np.concatenate([outer, block])
    sides = np.concatenate([np.full(len(outer), -1), np.full(len(block), 1)]).astype(np.int8)
    return T, sides


def test_the_wrap_reads_the_clearance_on_the_parts_own_faces_as_the_plan_does():
    from meshpipeline.cad.alpha_wrap import inside as IW
    T, sides = _chamber(0.1)
    c = IW.inside_clearances(T, sides, 80.0)
    assert c is not None and c["rule"] == "INT-tmp44"
    assert c["narrowest_mm"] < 0.2 and c["under_mm"] == pytest.approx(PA.CLEARANCE_SHARE * c["main_mm"])
    assert c["passage_mm"] > c["under_mm"] > c["narrowest_mm"]      # the passage left is wider than any clearance
    # a chamber with no clearance: nothing set aside, the wrap sized as before
    T2, sides2 = _chamber(5.0)
    assert IW.inside_clearances(T2, sides2, 80.0) is None


def test_the_inside_wrap_is_sized_to_the_passage_and_seals_the_clearance(tmp_path, monkeypatch):
    from tests.unit.cad.test_alpha_wrap_inside import PORTS, cylinder, stub_program, tube

    from meshpipeline.cad import thin_features as TF
    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.alpha_wrap import remesh as RM

    def remesh(V, F, workdir, *, hmax, hmin, thin_floor, timeout, budget=RM.TRI_BUDGET, exe=None, patch=None):
        return V, F, {"hausdorff_mm": [hmax / 20.0], "patch_labels": np.asarray(patch), "triangles": int(len(F))}
    monkeypatch.setattr(RM, "remesh", remesh)                     # mmgs is native
    part = tube()
    real = TF.measure_from_triangles

    def reading(gap_of):
        """The part's gaps across the fluid as the face probe gives them, the rest real."""
        def measure(T, **kw):
            T = np.asarray(T, float)
            if T.shape == part.shape and np.allclose(T, part):
                return SimpleNamespace(fluid_gap_m=gap_of(T.mean(axis=1)))
            return real(T, **kw)
        return measure

    def skin(offset):
        return [cylinder(5.0 - offset, offset, 100.0 - offset)]

    # the face probe reads 0.1 mm over a band of the 10 mm bore - a clearance, as the passage field reads it: the
    # wrap is sized to the 10 mm passage (one wrap) and seals the clearance
    monkeypatch.setattr(TF, "measure_from_triangles",
                        reading(lambda c: np.where((c[:, 2] > 40.0) & (c[:, 2] < 45.0), 0.1, 10.0)))
    clear = {"rule": "INT-tmp44", "passage_mm": 10.0, "main_mm": 10.0, "under_mm": 0.5, "narrowest_mm": 0.1,
             "wall_share": 0.05, "fluid_share": 0.001}
    monkeypatch.setattr(IW, "inside_clearances", lambda T, s, d: clear)
    w = IW.wrap_inside(part, IW.openings_of(PORTS), tmp_path / "gap", timeout_s=600, program=stub_program(skin),
                       log=lambda s: None)
    assert len(w.record["attempts"]) == 1
    assert w.record["clearances_set_aside"]["under_mm"] == pytest.approx(0.5)
    assert w.record["sealed_gap_mm"] > 0.1
    # a real narrow passage (0.4 mm all along, no clearance) still asks the finer wrap, as before
    monkeypatch.setattr(IW, "inside_clearances", lambda T, s, d: None)
    monkeypatch.setattr(TF, "measure_from_triangles", reading(lambda c: np.full(len(c), 0.4)))
    w2 = IW.wrap_inside(part, IW.openings_of(PORTS), tmp_path / "narrow", timeout_s=600, program=stub_program(skin),
                        log=lambda s: None)
    assert len(w2.record["attempts"]) == 2 and w2.record["alpha_mm"] < w.record["alpha_mm"]
    assert "clearances_set_aside" not in w2.record
    # a clearance under a narrow passage: the finer wrap still comes, never finer than half the clearance bound
    a = 0.5 * (w2.record["alpha_mm"] + IW.REWRAP_SHARE * w.record["alpha_mm"])     # between the two wraps above
    bound = a / IW.CLEARANCE_SEAL_SHARE
    monkeypatch.setattr(IW, "inside_clearances", lambda T, s, d: {**clear, "passage_mm": 0.4, "under_mm": bound})
    w3 = IW.wrap_inside(part, IW.openings_of(PORTS), tmp_path / "both", timeout_s=600, program=stub_program(skin),
                        log=lambda s: None)
    assert len(w3.record["attempts"]) == 2
    assert w3.record["alpha_mm"] == pytest.approx(a, rel=1e-4) and w3.record["sealed_gap_mm"] >= 0.99 * bound


def test_the_numbers_are_said_as_a_person_says_them():
    assert IP._about_cells(93_526_001) == "about 94 million"
    assert IP._about_cells(3_240_000) == "about 3.2 million"
    assert IP._about_cells(2_000_000) == "about 2 million"
    assert IP._about_cells(120_400) == "about 120 thousand"
    assert IP._where_on_wall(1, 0.55) == "at 1 place that makes up 55% of the wall"
    assert IP._where_on_wall(3, 0.004) == "at 3 places that together make up under 1% of the wall"
