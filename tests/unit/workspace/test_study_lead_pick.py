# Responsibility: Verify best by aim: only delivered builds that pass every check (their own checks and the study's
#   limits) are ranked, by the aim's direction; a fact not measured is never counted as passing; the closest build
#   when none passes misses least; builds still building are left out.
from __future__ import annotations

from meshpipeline.application.study_pick import best_by_aim, judge, meets

from .test_study_lead_fakes import check

AIM_HIGH = {"field": "worst_shape", "better": "high", "tolerance": 0.02}
AIM_LOW = {"field": "cells", "better": "low"}
LIMITS = [{"field": "cells", "op": "<=", "value": 20_000_000}, {"field": "layer_cover_pct", "op": ">=", "value": 95}]


def b(n, status="passed", **facts):
    checks = [check("Cells", "cells", "<=", 20_000_000, facts.get("cells"))] if "cells" in facts else []
    return {"number": n, "status": status, "facts": facts, "checks": checks, "summary": f"build {n}"}


def test_meets_and_not_measured():
    assert meets(3, "<=", 3) and not meets(4, "<=", 3) and meets(0.2, ">=", 0.1)
    assert meets(None, "<=", 3) is None and meets("x", "<=", 3) is None and meets(1, "~", 3) is None


def test_judge_uses_checks_and_limits_and_never_passes_an_unmeasured_limit():
    j = judge(b(1, cells=3e6, worst_shape=0.2), LIMITS)
    assert not j["passes"] and j["not_measured"] == ["layer_cover_pct"]
    j = judge(b(2, cells=3e6, layer_cover_pct=97), LIMITS)
    assert j["passes"]
    j = judge(b(3, cells=30e6, layer_cover_pct=97), LIMITS)
    assert j["failed"] == ["Cells"] and not j["passes"]
    assert not judge(b(4, status="not_delivered"), [])["passes"]


def test_ranked_by_aim_high_with_the_tolerance_band():
    builds = [b(1, cells=3e6, layer_cover_pct=97, worst_shape=0.20),
              b(2, cells=4e6, layer_cover_pct=96, worst_shape=0.23),
              b(3, cells=25e6, layer_cover_pct=99, worst_shape=0.40),      # fails cells
              b(4, cells=5e6, layer_cover_pct=98, worst_shape=0.22),
              b(5, cells=5e6, layer_cover_pct=98),                           # aim not measured
              b(6, status="not_delivered"), b(7, status="building")]
    got = best_by_aim(builds, AIM_HIGH, LIMITS, ["cells", "worst_shape"])
    assert [r["build"] for r in got["ranked"]] == [2, 4, 1]
    assert got["ranked"][0] == {"build": 2, "value": 0.23, "numbers": {"cells": 4e6, "worst_shape": 0.23}}
    assert got["near_best"] == [4]
    assert got["aim_not_measured"] == [5]
    assert got["not_delivered"] == [{"build": 6, "status": "not_delivered", "why": "build 6"}]
    assert got["building"] == [7]
    assert got["closest"] is None


def test_ranked_by_aim_low():
    builds = [b(1, cells=9e6, layer_cover_pct=97), b(2, cells=3e6, layer_cover_pct=97)]
    assert [r["build"] for r in best_by_aim(builds, AIM_LOW, LIMITS)["ranked"]] == [2, 1]


def test_the_closest_build_when_none_passes():
    builds = [b(1, cells=40e6, layer_cover_pct=80, worst_shape=0.3),     # fails two
              b(2, cells=22e6, layer_cover_pct=97, worst_shape=0.2),     # fails cells by 10 %
              b(3, cells=21e6, layer_cover_pct=97, worst_shape=0.1)]     # fails cells by 5 %
    got = best_by_aim(builds, AIM_HIGH, LIMITS, ["cells"])
    assert got["ranked"] == [] and got["closest"]["build"] == 3
    assert got["closest"]["failed"] == ["Cells"] and "_miss" not in got["closest"]


def test_no_builds_gives_empty_facts():
    got = best_by_aim([], AIM_HIGH, LIMITS)
    assert got == {"ranked": [], "near_best": [], "closest": None, "aim_not_measured": [], "not_delivered": [],
                   "building": []}


def test_equal_aim_values_go_fewer_cells_first_then_the_newer_build():
    # (the lab study's three builds at worst shape 0.137, plus a newer twin of #5 and one with no cell count)
    builds = [b(2, cells=5921, layer_cover_pct=97, worst_shape=0.137),
              b(5, cells=5901, layer_cover_pct=97, worst_shape=0.137),
              b(6, cells=9910, layer_cover_pct=97, worst_shape=0.137),
              b(8, cells=5901, layer_cover_pct=97, worst_shape=0.137),
              b(9, layer_cover_pct=97, worst_shape=0.137),
              b(4, cells=7578, layer_cover_pct=97, worst_shape=0.167)]
    limits = [{"field": "layer_cover_pct", "op": ">=", "value": 95}]
    got = best_by_aim(builds, AIM_HIGH, limits, ["cells", "worst_shape"])
    assert [r["build"] for r in got["ranked"]] == [4, 8, 5, 2, 6, 9]
    assert all(set(r) <= {"build", "value", "numbers"} for r in got["ranked"])
    # aim low: the same rule on a tie
    low = best_by_aim([b(1, cells=3e6, layer_cover_pct=97), b(3, cells=3e6, layer_cover_pct=97)], AIM_LOW, LIMITS)
    assert [r["build"] for r in low["ranked"]] == [3, 1]
