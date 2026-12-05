"""The CFD surface wrap's pure parts (cad/alpha_wrap, WRAP-1..6) on synthetic shapes: a box with a hole, a cracked box,
two overlapping boxes, a sheet. The native programs (hexera-alphawrap, mmgs) are exercised in tests/native."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import caps as C
from meshpipeline.cad.alpha_wrap import gate as G
from meshpipeline.cad.alpha_wrap import measure as M
from meshpipeline.cad.alpha_wrap import mesh_ops as O
from meshpipeline.cad.alpha_wrap import project as PJ
from meshpipeline.cad.alpha_wrap import remesh as RM
from meshpipeline.cad.alpha_wrap import words as WD
from meshpipeline.cad.alpha_wrap import wrap as WR


def box(lo=(0.0, 0.0, 0.0), hi=(10.0, 10.0, 10.0), n: int = 6) -> tuple[np.ndarray, np.ndarray]:
    """A closed, outward box surface of 6 x 2 n^2 triangles."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    V: list = []
    F: list = []
    for ax in range(3):
        for side in (0, 1):
            u, v = [a for a in range(3) if a != ax]
            g = np.linspace(0, 1, n + 1)
            base = len(V)
            for i in range(n + 1):
                for j in range(n + 1):
                    p = np.zeros(3)
                    p[ax] = (lo, hi)[side][ax]
                    p[u] = lo[u] + g[i] * (hi[u] - lo[u])
                    p[v] = lo[v] + g[j] * (hi[v] - lo[v])
                    V.append(p)
            for i in range(n):
                for j in range(n):
                    a, b = base + i * (n + 1) + j, base + (i + 1) * (n + 1) + j
                    c, d = b + 1, a + 1
                    F += [(a, b, c), (a, c, d)]
    V = np.array(V)
    F = np.array(F, np.int64)
    V, F = O.weld(V[F], tol=1e-9)
    # every triangle turned out of the box
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    inward = np.einsum("ij,ij->i", n, V[F].mean(axis=1) - 0.5 * (lo + hi)) < 0
    F[inward] = F[inward][:, [0, 2, 1]]
    return V, F


def test_box_is_closed_outward_one_piece():
    V, F = box()
    assert O.open_and_shared(F) == (0, 0)
    assert len(O.volumes(V, F)) == 1
    assert O.volumes(V, F).sum() == pytest.approx(1000.0)


def test_a_small_hole_is_capped_and_a_big_one_is_left():
    V, F = box(n=6)
    # one triangle out of the top: a pin hole about 1.4 mm across
    top = np.flatnonzero(np.all(np.isclose(V[F][:, :, 2], 10.0), axis=1))
    G1 = np.delete(F, top[:1], axis=0)
    V2, F2, rec = C.cap_and_bridge(V, G1, cap_mm=3.0)
    assert rec["capped"] == 1 and rec["left"] == 0
    assert O.open_and_shared(F2)[0] == 0
    # the same hole with a cap size under it is listed, not closed
    _V3, F3, rec3 = C.cap_and_bridge(V, G1, cap_mm=0.1)
    assert rec3["capped"] == 0 and rec3["left"] == 1 and len(F3) == len(G1)


def test_a_crack_between_two_rims_is_bridged():
    V, F = box(n=6)
    # cut the box in two along x = 5 and pull one half 0.3 mm away: two big openings facing each other
    Fc = F[~np.isclose(V[F][:, :, 0].mean(axis=1), 5.0)]
    c = V[Fc].mean(axis=1)
    right = Fc[c[:, 0] > 5.0]
    left = Fc[c[:, 0] < 5.0]
    T = np.vstack([V[left], V[right] + np.array([0.3, 0.0, 0.0])])
    V2, F2 = O.weld(T, tol=1e-9)
    _V3, F3, rec = C.cap_and_bridge(V2, F2, cap_mm=1.0)
    assert rec["bridged"] == 2 and rec["capped"] == 0
    assert rec["bridge_triangles"] > 0 and len(F3) > len(F2)


def test_inner_faces_of_overlapping_boxes_are_not_wetted():
    V1, F1 = box((0, 0, 0), (10, 10, 10))
    V2, F2 = box((5, 2, 2), (15, 8, 8))
    T = np.vstack([V1[F1], V2[F2]])
    wet, rec = M.wetted_faces(T, 0.25)
    c = T.mean(axis=1)
    inside_1 = np.all((c > [0.01, 0.01, 0.01]) & (c < [9.99, 9.99, 9.99]), axis=1)
    inside_2 = np.all((c > [5.01, 2.01, 2.01]) & (c < [14.99, 7.99, 7.99]), axis=1)
    assert not wet[inside_1 | inside_2].any()          # faces inside the other box: dry
    assert wet[~(inside_1 | inside_2)].mean() > 0.95    # the outside: wet
    assert 0 < rec["wetted_area_share"] < 1


def test_projection_pulls_an_offset_skin_onto_the_box():
    V, F = box(n=6)
    skin = (V - 5.0) * 1.02 + 5.0                        # 0.1 mm outside every face
    wet = np.ones(len(F), bool)
    Vp, rec = PJ.project_back(skin, F, V[F], wet, offset=0.1)
    assert rec["moved"] > 0.9 * len(V)
    d = np.abs(np.abs(Vp - 5.0).max(axis=1) - 5.0)
    corner = np.all(np.isclose(np.abs(V - 5.0), 5.0), axis=1)
    assert d[~corner].max() < 1e-6                       # a corner may stay: its skin normal faces no one face
    assert d.max() <= 0.1 + 1e-9
    assert O.open_and_shared(F) == (0, 0)


def test_hollow_guard_reads_a_double_wall_and_not_a_solid():
    V, F = box(n=8)
    Vi = (V - 5.0) * 0.98 + 5.0                          # an inner copy 0.1 mm inside, facing in
    T = np.vstack([V[F], Vi[F][:, [0, 2, 1]]])
    Vd, Fd = O.weld(T, tol=1e-9)
    hollow = WR.hollow_share(Vd, Fd, offset=0.05, samples=2000)
    solid = WR.hollow_share(V, F, offset=0.05, samples=2000)
    assert hollow["hollow"] and hollow["share_under_limit"] > 0.9
    assert not solid["hollow"] and solid["share_under_limit"] == 0.0


def test_the_wrap_size_doubles_until_it_stays_outside_then_refuses_open_surfaces(tmp_path, monkeypatch):
    V, F = box(n=4)
    calls: list[float] = []

    def fake_wrap(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append(alpha)
        O.write_stl(out, V, F)
        return {"ok": True, "seconds": 0.1, "faces": len(F)}
    monkeypatch.setattr(WR, "run_alphawrap", fake_wrap)
    states = iter([True, True, False])
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": next(states), "share_under_limit": 0.5})
    w = WR.wrap_outside(tmp_path / "soup.stl", tmp_path, 1000.0, timeout=60)
    assert calls == [1.0, 2.0, 4.0]
    assert w.record["sealed_openings_up_to_mm"] == pytest.approx(8.0)
    calls.clear()
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": True, "share_under_limit": 0.9})
    with pytest.raises(WR.WrapRefused) as exc:
        WR.wrap_outside(tmp_path / "soup.stl", tmp_path, 1000.0, timeout=60)
    assert "open surfaces, not a closed body" in exc.value.words
    assert max(calls) <= WR.ALPHA_MAX_SHARE * 1000.0 + 1e-9


def test_size_field_follows_a_thin_plate_and_ignores_pinches_under_the_floor():
    V, F = box((0, 0, 0), (40, 40, 1.0), n=10)
    sv, lim, rec = RM.size_field(V, F, hmax=4.0, hmin=0.05, thin_floor=0.1)
    assert sv.min() <= 0.6                               # two cells across 1 mm
    assert rec["estimate_after_budget"] > 0
    sv2, _lim2, rec2 = RM.size_field(V, F, hmax=4.0, hmin=0.05, thin_floor=2.0)
    assert sv2.min() > sv.min()                          # a floor over the thickness: the plate reads as a panel
    assert rec2["thin_floor_area_share"] > 0.5


def test_hausdorff_groups_tighten_only_the_thin_faces():
    lim = np.array([np.inf, np.inf, 1.0, 0.1])
    ref, bounds = RM.hausdorff_groups(lim, hmax=20.0, hmin=0.01)
    assert bounds[0] == pytest.approx(1.0)
    assert ref[0] == ref[1] == 1
    assert bounds[ref[2] - 1] <= 0.2 and bounds[ref[3] - 1] <= 0.02
    assert ref[3] > ref[2]


def test_gate_removes_slivers_and_keeps_the_wall_closed():
    V, F = box(n=6)
    # split two faces with a point almost on their shared edge, next to one end: needle slivers
    f = 0
    a, b, c = F[f]
    p = V[a] + 0.01 * (V[b] - V[a]) + 1e-4 * (V[c] - V[a])
    V2 = np.vstack([V, p])
    m = len(V)
    nb = np.flatnonzero(np.isin(F[:, 0], [a, b]) & np.isin(F[:, 1], [a, b]) |
                        np.isin(F[:, 1], [a, b]) & np.isin(F[:, 2], [a, b]) |
                        np.isin(F[:, 2], [a, b]) & np.isin(F[:, 0], [a, b]))
    g = [x for x in nb.tolist() if x != f][0]
    d = [x for x in F[g].tolist() if x not in (a, b)][0]
    F2 = np.delete(F, [f, g], axis=0)
    F2 = np.vstack([F2, [[a, m, c], [m, b, c], [b, m, d], [m, a, d]]])
    if O.volumes(V2, F2).sum() < 0:
        F2 = F2[:, [0, 2, 1]]
    assert O.open_and_shared(F2) == (0, 0)
    assert (O.quality(V2, F2) < G.QBAD).sum() >= 2
    W, WF, rec = G.gate(V2, F2, tol=0.05)
    assert rec["checks"]["passes"]
    assert rec["checks"]["slivers"] == 0
    assert rec["max_surface_move_mm"] <= 0.05 + 1e-9


def test_the_words_carry_the_parts_own_numbers():
    rec = {"reason": "not_closed", "sealed_gap_mm": 2.6,
           "distances": {"wall_to_file_p95_mm": 0.06, "wall_to_file_max_mm": 0.49, "file_to_wall_p95_mm": 0.07,
                         "file_to_wall_max_mm": 4.0, "sharp_edges_p95_mm": 0.8, "sharp_edges_max_mm": 3.1}}
    s = WD.delivered_words(rec, bare_spots=3, bare_share=0.0004)
    for part in ("wrapped surface", "0.06 mm", "0.49 mm", "2.6 mm", "0.8 mm", "3 small spots", "repair the CAD"):
        assert part in s
    r = WD.refused_words("this file is open surfaces, not a closed body")
    assert "open surfaces" in r and "Repair the CAD" in r


def test_faces_behind_a_sealed_opening_are_left_out_and_said():
    V1, F1 = box((0, 0, 0), (10, 10, 10))
    Vin, Fin = box((4, 4, 4), (6, 6, 6))                 # a part deep inside: the wrap never reaches it
    T = np.vstack([V1[F1], Vin[Fin]])
    wet = np.ones(len(T), bool)
    keep, rec = M.behind_sealed(T, wet, V1, F1, alpha=0.5)
    assert keep[:len(F1)].all() and not keep[len(F1):].any()
    assert 0 < rec["behind_sealed_share"] < 0.1
    s = WD.delivered_words({"reason": "stl", "sealed_gap_mm": 1.0, "wetted": {"behind_sealed_share": 0.04}})
    assert "4% of your file's outside surface lies behind such sealed openings" in s


def _two(V1, F1, V2, F2):
    return np.vstack([V1, V2]), np.vstack([F1, F2 + len(V1)])


def test_external_gate_passes_separate_outward_pieces_one_piece_gate_does_not():
    # two loose blades of a propeller: separate closed outward skins, apart
    V, F = _two(*box(), *box(lo=(20.0, 0.0, 0.0), hi=(30.0, 10.0, 10.0)))
    one = G.checks(V, F)
    many = G.checks(V, F, several=True)
    assert one["pieces"] == 2 and not one["passes"]
    assert many["passes"] and many["nested_pieces"] == 0 and many["inward_pieces"] == 0


def test_external_gate_refuses_a_piece_inside_another_and_a_piece_facing_inward():
    # a skin inside another is a hollow, not air
    V, F = _two(*box(), *box(lo=(3.0, 3.0, 3.0), hi=(6.0, 6.0, 6.0)))
    ck = G.checks(V, F, several=True)
    assert ck["nested_pieces"] == 1 and not ck["passes"]
    Vb, Fb = box(lo=(20.0, 0.0, 0.0), hi=(30.0, 10.0, 10.0))
    V2, F2 = _two(*box(), Vb, Fb[:, [0, 2, 1]])
    ck2 = G.checks(V2, F2, several=True)
    assert ck2["inward_pieces"] == 1 and not ck2["passes"]


def test_the_wrap_sentence_counts_the_skins():
    one = WD.delivered_words({"reason": "loose", "wall_pieces": 1})
    three = WD.delivered_words({"reason": "loose", "wall_pieces": 3})
    assert "one closed skin laid over it" in one
    assert "3 closed skins, one over each separate part of it, laid over it" in three


def test_open_sheets_wrapped_on_both_sides_are_kept_at_their_size_never_escalated(tmp_path, monkeypatch):
    # WALL-tmp20: a file of open sheets (most edges open) - the wrap that goes inside is the sheets wrapped on both
    # sides, kept at its size and said; a closed body that leaks still escalates
    V, F = box(n=4)
    assert WR.open_edge_share(F) == 0.0
    sheet = np.array([[0, 1, 2], [0, 2, 3]])
    assert WR.open_edge_share(sheet) == pytest.approx(0.8)
    calls: list[float] = []

    def fake_wrap(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        calls.append(alpha)
        O.write_stl(out, V, F)
        return {"ok": True, "seconds": 0.1, "faces": len(F)}
    monkeypatch.setattr(WR, "run_alphawrap", fake_wrap)
    monkeypatch.setattr(WR, "hollow_share", lambda V_, F_, off: {"hollow": True, "share_under_limit": 0.6})
    w = WR.wrap_outside(tmp_path / "soup.stl", tmp_path, 1000.0, timeout=60, alpha=5.0, sheets=True)
    assert calls == [5.0]
    assert w.record["sheets"]["rule"] == "WALL-tmp20" and w.record["sheets"]["thickness_mm"] == pytest.approx(1.0)
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    said = delivered_words({"reason": "not_closed", "sheets": w.record["sheets"], "sealed_gap_mm": 10.0})
    assert "wraps each one on both sides" in said and "sealed over" not in said
