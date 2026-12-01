"""TIME SPLIT B (owner, 2026-11-30): the class loop / fallback split is data in `limits.py`, read once by the loop."""

from __future__ import annotations

from meshpipeline.cad.repair_v4 import limits
from meshpipeline.cad.repair_v5 import loop


def test_the_split_is_data_in_limits_and_the_loop_reads_it() -> None:
    assert limits.CLASS_LOOP_SHARE == 1.0           # owner: the class loop gets 1.0x the search wall (was 0.5)
    assert limits.MIN_FALLBACK_S == 60.0
    assert loop.SEQ_SHARE == limits.CLASS_LOOP_SHARE
    assert loop.MIN_FALLBACK_S == limits.MIN_FALLBACK_S
    # `repair_v5`'s default share is the limits value, not a literal of its own
    import inspect

    assert inspect.signature(loop.repair_v5).parameters["seq_share"].default == limits.CLASS_LOOP_SHARE


def test_without_a_fallback_floor_the_delivery_reserve_alone_bounds_the_loop() -> None:
    assert loop.fit_loop_wall(600.0, None, 100.0, 60.0) == (600.0, "")        # no file wall: unchanged
    assert loop.fit_loop_wall(600.0, 2000.0, 100.0, 60.0) == (600.0, "")      # room enough for loop + fallback floor
    assert loop.fit_loop_wall(600.0, 500.0, 0.0, 0.0) == (600.0, "")          # nothing to keep: unchanged


def test_the_fallback_keeps_its_floor_when_the_file_wall_cannot_fit_both() -> None:
    # 100 s delivery + 60 s fallback kept; the loop plus its 25% panel share get the rest: (835 - 160) / 1.25 = 540
    got, why = loop.fit_loop_wall(600.0, 835.0, 100.0, limits.MIN_FALLBACK_S)
    assert got == 540.0 and "fallback" in why and "delivery" in why
    assert got * (1.0 + loop.PANEL_SHARE) + 100.0 + limits.MIN_FALLBACK_S <= 835.0
    # the same file wall without a fallback configured gives the loop 48 s more
    assert loop.fit_loop_wall(600.0, 835.0, 100.0)[0] == 588.0
    # a file wall smaller than what is kept leaves the loop nothing (never negative)
    assert loop.fit_loop_wall(600.0, 100.0, 100.0, limits.MIN_FALLBACK_S)[0] == 0.0


def test_the_floor_holds_with_no_delivery_reserve() -> None:
    got, why = loop.fit_loop_wall(600.0, 560.0, None, limits.MIN_FALLBACK_S)
    assert got == 400.0 and "60 s for the fallback" in why
