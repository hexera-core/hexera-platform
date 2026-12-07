"""LAD-cfd-tmp16 / tmp20: the wrap's closing gap is the smallest that still closes the body. Smaller sizes are judged
by floods of the drawn file on a voxel grid (cheap tests, not wraps): a size LEAKS when the body it closes falls short
of the first size's by more than a layer one wrap size deep over the skin (air got inside the body). Then ONE finer
wrap at the smallest size that held, bounded by its predicted time and faces, checked as before; told."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import wrap as WR
from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl


@pytest.fixture(autouse=True)
def _priced_wrap_size(monkeypatch):
    """These tests hold the time price of the wrap's size (WALL-tmp3/14), off by default since WRAP-SIZE-1."""
    from meshpipeline.cad.alpha_wrap import wrap as _WR
    monkeypatch.setattr(_WR, "PRICED_SIZE", [True])

_CUBE_F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                    [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], np.int64)


def _box(lo, size) -> tuple[np.ndarray, np.ndarray]:
    lo, s = np.asarray(lo, float), np.asarray(size, float) * np.ones(3)
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    return lo + c * s, _CUBE_F.copy()


def _soup(boxes) -> tuple[np.ndarray, np.ndarray]:
    Vs, Fs, n = [], [], 0
    for lo, hi in boxes:
        V, F = _box(lo, np.asarray(hi, float) - np.asarray(lo, float))
        Vs.append(V)
        Fs.append(F + n)
        n += len(V)
    return np.vstack(Vs), np.vstack(Fs)


# a 400 mm box (the held wrap's skin), its first wrap size 16 mm
SIZE = 400.0


def _hollow_with_a_slit(slit: float):
    """A hollow box 400 across of 20 mm slabs, its lid raised `slit` over the walls: the inside is reached only
    through that slit all round."""
    t, top = 20.0, SIZE - 20.0 + slit
    return _soup([((0, 0, 0), (SIZE, SIZE, t)), ((0, 0, t), (t, SIZE, SIZE - t)),
                  ((SIZE - t, 0, t), (SIZE, SIZE, SIZE - t)), ((t, 0, t), (SIZE - t, t, SIZE - t)),
                  ((t, SIZE - t, t), (SIZE - t, SIZE, SIZE - t)), ((0, 0, top), (SIZE, SIZE, top + t))])


def _program(calls: list, *, leak_below: float | None = None, ok: bool = True):
    def run(soup, out_stl, alpha, offset, *, timeout, exe=None, **_k):
        calls.append((round(alpha, 6), timeout))
        if not ok:
            return {"ok": False, "why": "stopped", "seconds": 1.0}
        h = 0.3 * SIZE if leak_below is not None and alpha < leak_below else SIZE
        V, F = _box([0, 0, 0], [SIZE, SIZE, h])
        write_stl(Path(out_stl), V, F)
        return {"ok": True, "seconds": 0.1, "faces": 12}
    return run


def _held(alpha: float = 16.0, *, seconds: float = 1.0, faces: int = 12, steps: list | None = None) -> WR.Wrapped:
    V, F = _box([0, 0, 0], SIZE)
    F = np.tile(F, (max(1, faces // 12), 1))
    return WR.Wrapped(V, F, alpha, 1.6, {"rule": WR.RULE, "steps": steps or [
        {"alpha_mm": alpha, "hollow_share": 0.0, "seconds": seconds}]})


def test_the_floods_see_a_slit_close_at_the_size_that_bridges_it():
    V, F = _hollow_with_a_slit(14.0)
    fl = WR.flood_closed(V, F, [16.0, 8.0, 5.66])
    by = {r["alpha_mm"]: r for r in fl["sizes"]}
    assert all(r["judged"] for r in fl["sizes"]) and fl["rule"] == WR.RULE_FLOOD
    closed = SIZE ** 2 * (SIZE + 14.0)
    assert by[16.0]["enclosed_mm3"] == pytest.approx(closed, rel=0.05)      # 2 x 16 bridges the 14 mm slit
    assert by[8.0]["enclosed_mm3"] == pytest.approx(closed, rel=0.05)       # ...and so does 2 x 8
    assert by[5.66]["enclosed_mm3"] < 0.5 * closed                           # 2 x 5.66 does not: the air is inside


def test_a_size_finer_than_the_grid_can_tell_is_not_judged():
    V, F = _soup([((0, 0, 0), (SIZE, SIZE, SIZE))])
    fl = WR.flood_closed(V, F, [16.0, 0.5], voxels=3_000_000)
    assert [r["judged"] for r in fl["sizes"]] == [True, False] and "enclosed_mm3" not in fl["sizes"][1]


def test_a_body_with_no_leak_gets_one_finer_wrap_at_the_floor(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "GAP_FACES_GROWTH_MAX", 100.0)
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), floor_alpha=8.0, timeout=600,
                          soup=_soup([((0, 0, 0), (SIZE, SIZE, SIZE))]))
    g = out.record["gap"]
    assert [c[0] for c in calls] == [pytest.approx(8.0)] and out.alpha == pytest.approx(8.0)   # the floor, one wrap
    assert g["stopped"] == "floor" and g["sealed_gap_mm"] == pytest.approx(16.0) and g["leaked_at_mm"] is None
    assert (tmp_path / "wrap_skin.stl").is_file() and len(g["flood"]["sizes"]) == 3
    assert WR.gap_words(g) == "Your part stays closed at that size; it was not tried smaller."


def test_the_gap_stops_at_the_smallest_size_the_floods_held(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "GAP_FACES_GROWTH_MAX", 100.0)
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), floor_alpha=5.5, timeout=600,
                          soup=_hollow_with_a_slit(14.0))
    g = out.record["gap"]
    assert [c[0] for c in calls] == [pytest.approx(8.0)] and out.alpha == pytest.approx(8.0)
    assert g["stopped"] == "leak" and g["leaked_at_mm"] == pytest.approx(2 * 5.656854, abs=1e-3)
    assert WR.gap_words(g) == "That is the smallest gap that keeps your part closed: at 11.3 mm air got inside it."


def test_the_finer_wrap_is_bounded_by_its_predicted_time_and_faces(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls))
    solid = _soup([((0, 0, 0), (SIZE, SIZE, SIZE))])
    # WALL-tmp13: the first wrap's time is PRICED from its skin's faces (wrap_seconds), never as measured - a skin
    # priced at 200 s: a finer one in 300 s is at most sqrt(200/300) = 0.82 x finer - not worth a wrap, however
    # quick the first wrap really was
    price = WR.wrap_seconds

    def priced(seconds: float) -> WR.Wrapped:
        monkeypatch.setattr(WR, "wrap_seconds", lambda faces: seconds)
        return _held(seconds=1.0)
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, priced(200.0), floor_alpha=8.0, timeout=600, soup=solid)
    assert calls == [] and out.alpha == 16.0 and out.record["gap"]["stopped"] == "time"
    assert "too large to mesh in a sensible time" in WR.gap_words(out.record["gap"])
    # its skin at most GAP_FACES_GROWTH_MAX x the first's: 16 / sqrt(2), however slow the first wrap was measured
    monkeypatch.setattr(WR, "wrap_seconds", price)
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(seconds=250.0), floor_alpha=8.0, timeout=600,
                          soup=solid)
    assert calls[-1][0] == pytest.approx(16.0 / np.sqrt(2.0)) and out.record["gap"]["stopped"] == "faces"
    # a skin priced at 120 s: the finer wrap is no finer than 16 x sqrt(120 / 300), its limit twice its prediction
    monkeypatch.setattr(WR, "GAP_FACES_GROWTH_MAX", 100.0)
    held = priced(120.0)
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, held, floor_alpha=8.0, timeout=600, soup=solid)
    a = 16.0 * np.sqrt(120.0 / WR.GAP_WRAP_MAX_S)
    assert calls[-1][0] == pytest.approx(a, abs=1e-5) and calls[-1][1] == pytest.approx(2 * WR.GAP_WRAP_MAX_S)
    assert out.alpha == pytest.approx(a, abs=1e-5) and out.record["gap"]["stopped"] == "time"
    # a skin already near the face limit: priced past the time a finer wrap may take
    monkeypatch.setattr(WR, "wrap_seconds", price)
    big = _held(faces=WR.SKIN_FACES_MAX - 12)
    n = len(calls)
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, big, floor_alpha=8.0, timeout=600, soup=solid)
    assert len(calls) == n and out.alpha == 16.0 and out.record["gap"]["stopped"] == "time"


def test_the_wall_cell_floor_and_a_coarse_grid_bound_the_sizes(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "GAP_FACES_GROWTH_MAX", 100.0)
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls))
    solid = _soup([((0, 0, 0), (SIZE, SIZE, SIZE))])
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), floor_alpha=7.0, timeout=600, soup=solid)
    assert out.alpha == pytest.approx(7.0) and out.record["gap"]["stopped"] == "floor"
    # a grid of 200,000 voxels on a 400 mm part tells gaps of about 2 x 15 mm only: nothing finer is judged or wrapped
    monkeypatch.setattr(WR, "GAP_FLOOD_VOXELS", 200_000)
    n = len(calls)
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), timeout=600, soup=solid)
    g = out.record["gap"]
    assert len(calls) == n and out.alpha == 16.0 and g["stopped"] == "coarse"
    assert WR.gap_words(g) == "Smaller gaps were not checked: the part is too large to check them quickly."


def test_a_finer_wrap_that_fails_or_leaks_keeps_the_held_one_and_says_so(tmp_path, monkeypatch):
    solid = _soup([((0, 0, 0), (SIZE, SIZE, SIZE))])
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls, ok=False))
    held = _held()
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, held, floor_alpha=8.0, timeout=600, soup=solid)
    assert len(calls) == 1 and out.alpha == 16.0 and out.V is held.V and out.record["gap"]["stopped"] == "failed"
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls, leak_below=100.0))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), floor_alpha=8.0, timeout=600, soup=solid)
    assert out.alpha == 16.0 and out.record["gap"]["stopped"] == "leak" and out.record["gap"]["tries"][0]["leaked"]


def test_a_wrap_that_escalated_is_not_stepped_past_the_size_that_leaked(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "GAP_FACES_GROWTH_MAX", 100.0)
    monkeypatch.setattr(WR, "run_alphawrap", _program(calls))
    steps = [{"alpha_mm": 8.0, "hollow_share": 0.6}, {"alpha_mm": 16.0, "hollow_share": 0.01, "seconds": 1.0}]
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(16.0, steps=steps), timeout=600,
                          soup=_soup([((0, 0, 0), (SIZE, SIZE, SIZE))]))
    assert [c[0] for c in calls] == [pytest.approx(16.0 / np.sqrt(2.0))] and out.alpha < 16.0
    assert out.record["gap"]["leaked_at_mm"] == pytest.approx(16.0)


def test_the_delivered_words_tell_the_gap_used():
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    rec = {"reason": "stl", "sealed_gap_mm": 1.69, "wall_pieces": 1,
           "gap": {"rule": WR.GAP_RULE, "sealed_gap_mm": 1.69, "stopped": "leak", "leaked_at_mm": 1.2}}
    said = delivered_words(rec)
    assert ("narrower than about 1.7 mm were sealed over. That is the smallest gap that keeps your part closed: at 1.2 mm "
            "air got inside it.") in said


# LAD-cfd-tmp21's fixed first-wrap limit was replaced by WALL-tmp3 in the merge (the probe sizes the first wrap; the
# clock is the backstop): tests/unit/engines/test_hexcore_wall_robust.py


def test_wrap_size_is_the_parts_rule_not_a_time_price(tmp_path, monkeypatch):
    """WRAP-SIZE-1: with the price off (the default) a part whose rule size the price would coarsen is wrapped at the
    rule size, its counted faces the plan WALL-tmp29 holds it to; the finer gap wrap gets no time bound."""
    monkeypatch.setattr(WR, "PRICED_SIZE", [False])
    diag, area = 458.0, 4.0e5

    def probe(soup, out, alpha, offset, *, timeout, exe=None, **_k):
        return {"ok": True, "faces": int(1.0 * area / alpha ** 2), "seconds": 16.0}
    monkeypatch.setattr(WR, "run_alphawrap", probe)
    a, rec = WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=202.5, soup_triangles=773_585)
    assert a == pytest.approx(WR.sizes(diag)[0])
    assert rec["coarser"] == 1.0 and rec["size_rule"] == "WRAP-SIZE-1"
    assert rec["faces_allowed"] >= rec["faces_predicted"] > 1_000_000
    # the same call priced (the old rule) is many times coarser
    monkeypatch.setattr(WR, "PRICED_SIZE", [True])
    a_priced, _r = WR.first_size(tmp_path / "s.stl", tmp_path, diag, area, seconds=202.5, soup_triangles=773_585)
    assert a_priced > 4 * a
