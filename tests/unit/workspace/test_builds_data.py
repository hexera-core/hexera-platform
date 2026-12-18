# Responsibility: Verify the builds' plot data (workspace A1, application/build_ledger_data): the fields a part offers, a plot's points with its
#   limits and the spread of repeats, a measure's histogram bands from the stored spread, and which files are outputs.
from __future__ import annotations

import pytest

from meshpipeline.application import build_ledger_data as WD
from meshpipeline.contracts import workspace as W
from meshpipeline.render.quality_spread import spread


def _b(n, facts, checks=()):
    return {"number": n, "facts": facts, "checks": list(checks)}


def _check(field, op, limit, value, result, name=None):
    return {"name": name or field, "field": field, "op": op, "limit": limit, "value": value, "result": result,
            "measure": None}


BUILDS = [
    _b(5, {"base_size_mm": 2.0, "growth": 1.3, "worst_shape": 0.08, "cells": 9_000_000},
       [_check("worst_shape", ">=", 0.1, 0.08, "failed", "Worst shape")]),
    _b(6, {"base_size_mm": 4.0, "growth": 1.2, "worst_shape": 0.21, "cells": 3_400_000},
       [_check("worst_shape", ">=", 0.1, 0.21, "passed", "Worst shape")]),
    _b(7, {"base_size_mm": 4.0, "growth": 1.2, "worst_shape": 0.23, "cells": 3_500_000},
       [_check("worst_shape", ">=", 0.1, 0.23, "passed", "Worst shape")]),
    _b(8, {"base_size_mm": 8.0}),                       # no shape measured: no point on a shape plot
]


def test_fields_are_what_the_builds_have_settings_first():
    fields = WD.fields_of(BUILDS)
    keys = [f["key"] for f in fields]
    assert keys[:2] == ["base_size_mm", "growth"]
    assert set(keys) == {"base_size_mm", "growth", "worst_shape", "cells"}
    for f in fields:
        W.Field.model_validate(f)
    assert WD.field_info("worst_shape")["better"] == "high"
    assert WD.field_info("odd_new_number")["label"] == "Odd new number"


def test_a_scatter_has_a_point_per_build_with_both_numbers_its_fails_its_limit_and_the_spread():
    got = WD.series_of({"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "colour_by": "growth",
                        "builds": [], "checks": True}, BUILDS)
    W.Series.model_validate(got)
    assert [p["build"] for p in got["points"]] == [5, 6, 7]
    assert got["points"][0]["fails"] == ["Worst shape"] and got["points"][1]["fails"] == []
    assert got["points"][0]["c"] == 1.3
    assert got["limits"] == [{"field": "worst_shape", "op": ">=", "value": 0.1, "label": "limit 0.10"}]
    assert got["spread"] == [{"x": 4.0, "y_min": 0.21, "y_max": 0.23, "n": 2}]


def test_named_builds_only_and_no_spread_without_repeats():
    got = WD.series_of({"kind": "line", "x": "base_size_mm", "y": "cells", "builds": [5, 6]}, BUILDS)
    assert [p["build"] for p in got["points"]] == [5, 6]
    assert "spread" not in got


def test_a_bar_of_builds_by_number():
    got = WD.series_of({"kind": "bar", "y": "cells", "builds": []}, BUILDS)
    assert [(p["x"], p["y"]) for p in got["points"]] == [(5, 9_000_000), (6, 3_400_000), (7, 3_500_000)]


def test_a_check_not_measured_does_not_pass_and_is_told_apart():
    """A study's judge never passes a check that was not measured, so the plot must not either: the build is not a
    clean point (fails), and `unmeasured` says which of its fails were never measured."""
    def build(n, shape, result):
        return {"number": n, "facts": {"base_size_mm": float(n), "worst_shape": shape},
                "checks": [{"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1,
                            "value": shape, "result": "passed"},
                           {"name": "y+", "field": "y_plus_est_max", "op": "<=", "limit": 1.0, "value": None,
                            "result": result}]}
    got = WD.series_of({"kind": "scatter", "x": "base_size_mm", "y": "worst_shape"},
                       [build(1, 0.3, "not_measured"), build(2, 0.2, "passed"), build(3, 0.25, "failed")])
    one, two, three = got["points"]
    assert one["fails"] == ["y+"] and one["unmeasured"] == ["y+"]
    assert two["fails"] == [] and "unmeasured" not in two
    assert three["fails"] == ["y+"] and "unmeasured" not in three
    W.Series.model_validate(got)
    assert WD.series_of({"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "checks": False},
                        [build(1, 0.3, "not_measured")])["points"][0]["fails"] == []


def test_checks_off_leaves_out_fails_and_limits():
    got = WD.series_of({"kind": "scatter", "x": "base_size_mm", "y": "worst_shape", "checks": False}, BUILDS)
    assert got["limits"] == [] and all(p["fails"] == [] for p in got["points"])


def _surface(values, limit, *, low):
    sp = spread(values, limit, low=low)
    return {"quality_fields": {"metrics": {"scaled_jacobian": {"limit": limit, "low": low, "best": 1.0,
                                                               "spread": sp}}}}


def test_the_histogram_bars_go_low_to_high_and_carry_the_viewer_bands():
    import numpy as np
    vals = np.concatenate([np.full(5, 0.05), np.full(20, 0.11), np.linspace(0.3, 1.0, 400)])
    h = WD.histogram_of(_surface(vals, 0.1, low=True), "scaled_jacobian")
    W.Histogram.model_validate(h)
    assert h["n"] == 425 and h["limit"] == 0.1
    froms = [b["from"] for b in h["bins"]]
    assert froms == sorted(froms)
    assert sum(b["count"] for b in h["bins"]) == 425
    by_band = {}
    for b in h["bins"]:
        by_band[b["band"]] = by_band.get(b["band"], 0) + b["count"]
    assert by_band.get("past", 0) == 5           # under the limit
    assert by_band.get("near", 0) >= 20          # within the last fifth of the way to it
    assert by_band.get("ok", 0) > 0


def test_a_measure_with_no_spread_has_no_histogram():
    assert WD.histogram_of({}, "scaled_jacobian") is None
    assert WD.histogram_of(_surface([0.5, 0.6], 0.1, low=True), "skewness") is None


@pytest.mark.parametrize(("t", "key", "kind"), [("mesh_bundle", "", "bundle"), ("mesh", "", "mesh"),
                                                ("signoff_report", "", "report"), ("viewer_data", "", None),
                                                ("repair_viewer", "", None), ("mesh", "export_inp", "mesh")])
def test_output_kinds(t, key, kind):
    assert WD.output_kind(t, key) == kind


def test_series_gives_the_contracts_points_and_limits_for_its_builds(fixtures_dir):
    """The contract's series example (tests/fixtures/workspace/series.json), from builds with those numbers."""
    import json
    want = json.loads((fixtures_dir / "series.json").read_text(encoding="utf-8"))
    spec = json.loads((fixtures_dir / "plot_spec.json").read_text(encoding="utf-8"))
    builds = [_b(9, {"base_size_mm": 4.0, "worst_shape": 0.21, "growth": 1.2},
                 [_check("worst_shape", ">=", 0.1, 0.21, "passed", "Worst shape")]),
              _b(6, {"base_size_mm": 2.0, "worst_shape": 0.08, "growth": 1.3},
                 [_check("worst_shape", ">=", 0.1, 0.08, "failed", "Worst shape")])]
    got = WD.series_of({**spec, "builds": [6, 9]}, builds)
    assert sorted(got["points"], key=lambda p: p["build"]) == sorted(want["points"], key=lambda p: p["build"])
    assert got["limits"] == want["limits"]
    W.Series.model_validate(got)
