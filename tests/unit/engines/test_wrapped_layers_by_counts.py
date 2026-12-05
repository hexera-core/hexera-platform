# Responsibility: WALL-tmp35 - under the progress watch the wrapped attempt keeps every asked layer and the plan's rounds;
# no planned or measured minutes refuse, thin or end it. Only the cells and the plan machine's memory lower the layers,
# told with numbers; a typed count wins up to the point where the user must be asked.
"""The wrapped attempt's layers and rounds come from counts (engines/bodyfit/wrapped_run.py, WALL-tmp35)."""
from __future__ import annotations

import time

import pytest


class _Stop(Exception):
    pass


def _go(tmp_path, monkeypatch, *, tris: int, layers: int, scale: float = 1.0, typed: bool = False,
        budget: int = 20_000_000, room: float | None = None, cube_fill_ok: bool = True, left_s: float = 1800.0):
    """Run _run_once with a fake wrap stage that made a wall of `tris` triangles; the predicted minutes scaled by
    `scale`. Returns (what reached the layers' prepare or the route, the record, the log lines, the return)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    for k in ("HEXCORE_MIN", "ROUND_MIN", "ROUND_MIN2", "TAIL_MIN", "TAIL_MIN_M", "WRAP_STAGE_MIN", "WRAP_STAGE_MIN_M",
              "TETS_ROUND_MIN"):
        monkeypatch.setattr(WRP, k, getattr(WRP, k) * scale)
    monkeypatch.setattr(BM, "_memory_plan_room", lambda spec=None: room)
    seen: dict = {}

    def stage(ws, name, *, timeout, threads):
        return 0, {"wrap": {"wall_triangles": tris, "alpha_mm": 2.0}, "seconds": 10.0}

    def prepare():
        seen["layers"] = int(spec["layers"])
        if not cube_fill_ok:
            record["hexcore"] = {"ok": False, "why": "the cut stayed pinched"}
            return
        raise _Stop()

    def route(ws, name, spec_, **kw):
        seen["route"] = name
        raise _Stop()
    spec = {"wrap": {"allowed": True}, "layers": layers, "budget": budget, "first_m": 0.0, "hexcore": True,
            **({"layers_typed": True} if typed else {})}
    record: dict = {"routes": []}
    log: list = []
    try:
        got = WRP._run_once(tmp_path, spec, record, stage=stage, route=route, keep=None, restore=None, prepare=prepare,
                            bashrc="", deadline=time.monotonic() + left_s, share_by=0.0, threads=1, log_lines=log,
                            budget_s=None)
    except _Stop:
        got = "stopped"
    return seen, record, log, got


@pytest.mark.parametrize("scale", [1.0, 10.0])
@pytest.mark.parametrize("left_s", [1800.0, 60.0])
def test_the_same_layers_and_rounds_at_any_predicted_or_measured_minutes(tmp_path, monkeypatch, scale, left_s):
    """A 1.2 M-triangle wall with 8 layers: the old plan cut or refused it at 10x the minutes; now 8 layers and the
    plan's rounds whatever the minutes predicted or left - the minutes kept as information only."""
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    seen, record, log, got = _go(tmp_path, monkeypatch, tris=1_200_000, layers=8, scale=scale, left_s=left_s)
    assert got == "stopped" and seen["layers"] == 8
    w = record["wrap"]
    assert "refused" not in w and "over_share" not in w["clock"]
    assert w["clock"]["bare_rounds_allowed"] == WRP.BARE_ROUNDS and w["clock"]["information_only"]
    assert w["clock"]["predicted_min"] > 0 and not any("minutes" in line for line in log)


@pytest.mark.skip(reason="joined 4: joined 3's watched attempt (WATCH-1) has no minutes plan left to switch back to")
def test_the_old_minutes_plan_is_kept_behind_its_switch(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    monkeypatch.setattr(WRP, "TIME_LAYERS", [True])
    seen, record, _log, got = _go(tmp_path, monkeypatch, tris=1_200_000, layers=8, scale=10.0)
    assert got is None and "would take about" in record["wrap"]["refused"] and "layers" not in seen


def test_the_cell_ceiling_lowers_the_planned_layers_and_says_so_with_numbers(tmp_path, monkeypatch):
    seen, record, log, _got = _go(tmp_path, monkeypatch, tris=2_000_000, layers=15)
    # 15 + 3 cells a triangle = 36 M; 7 + 3 = 20 M fits the 20 M ceiling
    assert seen["layers"] == 7
    lay = record["wrap"]["layers_by_counts"]
    assert lay["by"] == "cells" and lay["layers_used"] == 7 and lay["cells"] == 20_000_000
    assert lay["words"].startswith("15 layers asked, 7 built because")
    assert "36,000,000 cells" in lay["words"] and "20,000,000-cell limit" in lay["words"]
    assert record["wrap"]["layers"]["rule"] == "WALL-tmp35"
    assert any("15 layers asked, 7 built" in line for line in log)


def test_a_typed_layer_count_wins_over_the_ceiling_arithmetic(tmp_path, monkeypatch):
    """A typed count is built as typed while the cells stay within the user's own ceiling."""
    seen, record, _log, _got = _go(tmp_path, monkeypatch, tris=2_000_000, layers=15, typed=True, budget=50_000_000)
    assert seen["layers"] == 15 and not record["wrap"]["layers_by_counts"]["words"]


def test_a_typed_count_past_the_ceiling_stops_and_asks_in_plain_words(tmp_path, monkeypatch):
    seen, record, _log, got = _go(tmp_path, monkeypatch, tris=2_000_000, layers=15, typed=True)
    assert got is None and "layers" not in seen
    w = record["wrap"]
    assert w["ask_user"] and w["layers_by_counts"]["stop"]
    said = w["refused"]
    assert said.startswith("15 layers you asked for on this wall of 2,000,000 triangles make about 36,000,000 cells")
    assert "say if it should be built anyway" in said
    for word in ("route", "mmg", "Error", "WALL-", "minutes"):
        assert word not in said and word not in w["words"]


def test_the_plan_machines_memory_lowers_the_layers_told(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    tris = 1_000_000
    room = BM.P_MEM_FLOOR + BM.P_MEM_PER_CELL * tris * (4 + BM.P_BAND_PER_TRIANGLE)
    seen, record, _log, _got = _go(tmp_path, monkeypatch, tris=tris, layers=10, room=room)
    lay = record["wrap"]["layers_by_counts"]
    assert seen["layers"] == 4 and lay["by"] == "memory"
    assert "10 layers asked, 4 built because" in lay["words"] and "memory" in lay["words"]


def test_no_cube_fill_steps_aside_for_cells_only_never_for_minutes(tmp_path, monkeypatch):
    """The cube fill failed: the tetrahedra fill is tried while its cells fit, whatever its predicted minutes."""
    seen, record, _log, got = _go(tmp_path, monkeypatch, tris=1_200_000, layers=8, scale=10.0, cube_fill_ok=False)
    assert got == "stopped" and seen.get("route") == "P" and "refused" not in record["wrap"]
    seen, record, _log, got = _go(tmp_path, monkeypatch, tris=1_500_000, layers=8, cube_fill_ok=False)
    assert got is None and "past the 20,000,000" in record["wrap"]["refused"] and "minutes" not in record["wrap"]["refused"]


def test_the_layer_count_is_the_same_twice():
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    a = WRP.layers_by_counts(1_700_000, 12, ceiling=20_000_000)
    b = WRP.layers_by_counts(1_700_000, 12, ceiling=20_000_000)
    assert a == b and a["layers_used"] == 8
