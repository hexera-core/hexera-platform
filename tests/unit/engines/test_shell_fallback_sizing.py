# Responsibility: Verify A SHELL THAT FELL BACK TO SOLID IS SIZED LIKE THE SHELL (engines/fea_plan SHELL_FALLBACK_KEY):
# the floor is the shell route's own (half the plates' wall), detail zones finer than it set no size and are said,
# and what the user asked (their edges, their areas) and the parts' own sizes are never set aside.
# Boundaries: plain data; the shell extraction's record written in the test.
from __future__ import annotations

import json

from meshpipeline.engines import fea_driver as FD
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines.shell_plan import FLOOR_WALLS


def _zones():
    return [
        {"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.005},          # a 10 mm plate: kept
        {"id": "W9", "kind": "wall", "faces": ["Face_9"], "size_m": 0.00005},        # a sliver's "wall": aside
        {"id": "R3", "kind": "round", "faces": ["Face_3"], "size_m": 0.000098},      # a 0.1 mm round: aside
        {"id": "H4", "kind": "hole", "faces": ["Face_4"], "size_m": 0.004},          # a big hole: kept (over floor)
        {"id": "EDGE1", "kind": "edge", "faces": ["Face_1", "Face_2"], "size_m": 0.0001},   # the user's ask: kept
        {"id": "A1", "kind": "area", "faces": ["Face_5"], "size_m": 0.0001},         # the user's pick: kept
        {"id": "P1", "kind": "part", "faces": ["Face_1"], "size_m": 0.0001},         # the part's own: kept
    ]


def test_details_finer_than_the_shell_floor_size_nothing_and_user_asks_stay():
    kept, aside = P.fallback_floor(_zones(), 0.005)
    assert [z["id"] for z in aside] == ["W9", "R3", "H4"]
    assert [z["id"] for z in kept] == ["W1", "EDGE1", "A1", "P1"]
    kept, aside = P.fallback_floor(_zones(), 0.0035)
    assert [z["id"] for z in aside] == ["W9", "R3"]


def test_the_set_aside_is_said_plainly():
    _kept, aside = P.fallback_floor(_zones(), 0.005)
    said = P.fallback_words(aside, 0.005)
    assert said.startswith("The shell could not be made, so the part is meshed solid at the shell's own sizes: 3 "
                           "details finer than 5 mm")
    assert "holes" in said and "rounds" in said and "walls" in said
    assert P.fallback_words([], 0.005) == ""


def test_the_floor_is_half_the_thinnest_shell_wall_else_the_typical_measured_wall(tmp_path):
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import shell_run

    record = {"faces": {f"Face_{k}": {"thickness_wall_mm": 10.0} for k in range(1, 20)}
              | {"Face_99": {"thickness_wall_mm": 0.01}}}
    assert abs(FD.shell_fallback_floor(tmp_path, record) - FLOOR_WALLS * 0.010) < 1e-12   # no shell record: measured
    # with areas: the thinnest wall a real share of the area has - milled 6 mm plates' many small faces, their 2 mm
    # pocket floors (most of the area) and a sliver (next to none): the floors set it, never the sliver or the median
    milled = {"faces": {f"Side_{k}": {"thickness_wall_mm": 6.0 + 0.01 * k, "area_mm2": 20.0} for k in range(200)}
              | {f"Floor_{k}": {"thickness_wall_mm": 2.0, "area_mm2": 20000.0} for k in range(10)}
              | {"Sliver": {"thickness_wall_mm": 0.15, "area_mm2": 3.0}}}
    assert abs(FD.shell_fallback_floor(tmp_path, milled) - FLOOR_WALLS * 0.002) < 1e-12
    folder = tmp_path / shell_run.FOLDER
    folder.mkdir()
    (folder / ms.RECORD_FILE).write_text(json.dumps({"pairs": [
        {"shell": True, "thickness_mm": 8.0}, {"shell": True, "thickness_mm": 12.0},
        {"shell": False, "thickness_mm": 0.02}]}))
    assert abs(FD.shell_fallback_floor(tmp_path, record) - FLOOR_WALLS * 0.008) < 1e-12
    assert FD.shell_fallback_floor(tmp_path / "none", {}) is None
