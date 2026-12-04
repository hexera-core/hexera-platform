"""LAD-cfd-tmp16: the wrap's closing gap is the smallest that still closes the body. The wrap that stays outside is
stepped down (halved, then once between the last leak and the last hold) while the body stays closed: a finer wrap
LEAKS when its enclosed volume falls short of the held one's by more than a layer one wrap size deep over the skin (air
got inside the body) or the hollow guard reads a double wall. Bounded by counts, a floor and a face limit; told."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import wrap as WR
from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl

_CUBE_F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                    [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], np.int64)


def _box(lo, size) -> tuple[np.ndarray, np.ndarray]:
    lo, s = np.asarray(lo, float), np.asarray(size, float) * np.ones(3)
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    return lo + c * s, _CUBE_F.copy()


# a 100 mm body: wrap size 1 (held), leak when air gets inside a hollow under `leak_below` (the skin then encloses only
# the walls), a groove that a finer wrap follows (`groove` mm^3 carved per halving)
SIZE = 100.0
AREA = 6 * SIZE ** 2


def _program(leak_below: float | None, *, groove: float = 0.0, calls: list | None = None):
    def run(soup, out_stl, alpha, offset, *, timeout, exe=None):
        if calls is not None:
            calls.append(round(alpha, 6))
        if leak_below is not None and alpha < leak_below:
            V, F = _box([0, 0, 0], [SIZE, SIZE, 0.3 * SIZE])          # the hollow lined: most of the volume gone
        else:
            carved = groove * np.log2(1.0 / alpha) if alpha < 1.0 else 0.0
            h = SIZE - carved / SIZE ** 2
            V, F = _box([0, 0, 0], [SIZE, SIZE, h])
        write_stl(Path(out_stl), V, F)
        return {"ok": True, "seconds": 0.1, "faces": 12}
    return run


def _held(alpha: float = 1.0, steps: list | None = None) -> WR.Wrapped:
    V, F = _box([0, 0, 0], SIZE)
    return WR.Wrapped(V, F, alpha, 0.1, {"rule": WR.RULE, "steps": steps or [{"alpha_mm": alpha, "hollow_share": 0.0}]})


def test_a_body_with_no_leak_steps_down_to_the_floor_and_says_so(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(None, calls=calls))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), timeout=60)
    g = out.record["gap"]
    assert calls == [0.5, 0.25, 0.125] and out.alpha == pytest.approx(0.125)
    assert g["stopped"] == "floor" and g["sealed_gap_mm"] == pytest.approx(0.25) and g["leaked_at_mm"] is None
    assert (tmp_path / "wrap_skin.stl").is_file()
    assert WR.gap_words(g) == "Your part stays closed at that size; it was not tried smaller."


def test_the_gap_stops_at_the_smallest_that_keeps_the_body_closed(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(0.4, calls=calls))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), timeout=60)
    g = out.record["gap"]
    # 0.5 held, 0.25 leaked, then once between them (0.354 leaked too): the gap used is 2 x 0.5
    assert calls == [0.5, 0.25, pytest.approx(0.353553, abs=1e-6)]
    assert out.alpha == pytest.approx(0.5) and g["stopped"] == "leak"
    assert [t.get("leaked", False) for t in g["tries"]] == [False, True, True]
    assert g["leaked_at_mm"] == pytest.approx(2 * 0.353553, abs=1e-5)
    said = WR.gap_words(g)
    assert said == "That is the smallest gap that keeps your part closed: at 0.71 mm air got inside it."


def test_finer_concave_detail_is_not_read_as_a_leak(tmp_path, monkeypatch):
    # a finer wrap following grooves the held one bridged: well under a layer one wrap size deep over the skin
    monkeypatch.setattr(WR, "run_alphawrap", _program(None, groove=0.2 * AREA))
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), timeout=60)
    assert not any(t.get("leaked") for t in out.record["gap"]["tries"]) and out.alpha == pytest.approx(0.125)


def test_a_wrap_that_escalated_is_refined_once_between_its_leak_and_its_hold(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(1.2, calls=calls))
    steps = [{"alpha_mm": 1.0, "hollow_share": 0.6}, {"alpha_mm": 2.0, "hollow_share": 0.01}]
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(2.0, steps), timeout=60)
    assert calls == [pytest.approx(np.sqrt(2.0), abs=1e-6)] and out.alpha == pytest.approx(np.sqrt(2.0))
    assert out.record["gap"]["stopped"] == "leak" and out.record["gap"]["leaked_at_mm"] == pytest.approx(2.0)


def test_the_face_limit_and_the_wall_cell_floor_bound_the_stepping(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(WR, "run_alphawrap", _program(None, calls=calls))
    big = _held()
    big.F = np.tile(big.F, (WR.SKIN_FACES_MAX // 12, 1))               # a skin already at the limit: a halving would quadruple it
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, big, timeout=60)
    assert calls == [] and out.alpha == 1.0 and out.record["gap"]["stopped"] == "faces"
    assert "too large to mesh in a sensible time" in WR.gap_words(out.record["gap"])
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, _held(), floor_alpha=0.3, timeout=60)
    assert out.alpha == pytest.approx(0.5) and out.record["gap"]["stopped"] == "floor"


def test_a_finer_wrap_that_fails_keeps_the_held_one_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(WR, "run_alphawrap", lambda *a, **k: {"ok": False, "why": "stopped", "seconds": 1})
    held = _held()
    out = WR.smallest_gap(tmp_path / "soup.stl", tmp_path, held, timeout=60)
    assert out.alpha == 1.0 and out.V is held.V and out.record["gap"]["stopped"] == "failed"


def test_the_delivered_words_tell_the_gap_used():
    from meshpipeline.cad.alpha_wrap.words import delivered_words
    rec = {"reason": "stl", "sealed_gap_mm": 1.69, "wall_pieces": 1,
           "gap": {"rule": WR.GAP_RULE, "sealed_gap_mm": 1.69, "stopped": "leak", "leaked_at_mm": 1.2}}
    said = delivered_words(rec)
    assert ("narrower than about 1.7 mm were sealed over. That is the smallest gap that keeps your part closed: at 1.2 mm "
            "air got inside it.") in said
