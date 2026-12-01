# Responsibility: The cross-section ladder in prismatic_check reports its own resolution and refuses a verdict it cannot support.
# Owns: devtools/semiconductor/prismatic_check.py's ladder_plan, steps_for and ladder_verdict.
# Boundaries: pure arithmetic over a span and a step count. Sectioning real CAD is the devtool's own job and needs OCC.
"""The ladder said "one sweep covers the part" from an instrument that could not see the band.

`band_ladder` walks the sweep axis with 24 samples and reports where the cross-section signature
changes. Its resolution is `span / (steps - 1)`, and that number was never printed or checked.

On the real Corintis plate the span along y is 41.836 mm, so the default step is **1.8117 mm** and
the fin band the whole route exists to find is **1.500 mm**. A band thinner than one step can have
BOTH its faces inside one interval, so no sample lands in it, the signature never changes, and the
run prints `SWEEP BANDS 1. One sweep covers the part.` - which is not a measurement, it is the
absence of one. The break at 21.6102 mm was found because a sample happened to land inside the
band, not because the ladder could resolve it. Three verdicts came out of this wrong.

Two smaller things in the same function:

  THE ENDS ARE BLIND BY CONSTRUCTION. The ladder insets 0.2% of the span off each cap, because a
  section exactly on a cap returns the cap outline instead of the band. On the plate that is 83.7
  um at each end and nothing said so.

  A FAILED SECTION WAS A BAND BOUNDARY. `BRepAlgoAPI_Section` can come back not-done, and the
  comparison `sig is not None and run_sig is not None and ...` made `None` differ from everything
  including itself: one failed section split a band in two, and two consecutive failures reported
  a break between two failures.

So the verdict is a function of the bands AND the resolution, a single band is never an unqualified
pass, and a ladder too coarse for the band you care about is refused with the step count it needs.
"""
from __future__ import annotations

import importlib.util
import math
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
TOOL = REPO / "devtools" / "semiconductor" / "prismatic_check.py"


def _tool():
    spec = importlib.util.spec_from_file_location("_prismatic_check", TOOL)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


P = _tool()

#: The real plate, measured: 177.500 x 41.836 x 101.000 mm, and a 1.500 mm fin band inside it.
PLATE_SPAN = 41.836
FIN_BAND = 1.500


def test_the_default_ladder_cannot_see_the_fin_band_it_exists_to_find():
    """The headline, in two numbers that were never printed next to each other."""
    m = P.ladder_plan(PLATE_SPAN, 24)
    assert m["ok"]
    assert m["step_mm"] == pytest.approx(1.8117, abs=0.0005)
    assert m["step_mm"] > FIN_BAND, (
        f"the default ladder's step is {m['step_mm']:.4f} mm against a {FIN_BAND} mm band, so the "
        f"band can sit inside one interval and never change the signature")
    assert m["end_blind_mm"] == pytest.approx(0.0837, abs=0.0005)


def test_the_resolution_is_the_span_over_the_steps_minus_one_and_not_over_the_steps():
    """Twenty-four samples make twenty-three intervals. Dividing by 24 understates the step by 4%,
    which is the kind of error that puts a 1.50 mm band just inside a bar it is outside of."""
    m = P.ladder_plan(PLATE_SPAN, 24)
    sampled = PLATE_SPAN * (1 - 2 * P.INSET_FRAC)
    assert m["sampled"] == pytest.approx(sampled, rel=1e-12)
    assert m["step_mm"] == pytest.approx(sampled / 23, rel=1e-12)
    assert m["step_mm"] != pytest.approx(sampled / 24, rel=1e-6)


def test_steps_for_says_what_it_takes_to_resolve_a_band():
    need = P.steps_for(PLATE_SPAN, FIN_BAND)
    assert need == 29
    got = P.ladder_plan(PLATE_SPAN, need)
    assert got["step_mm"] <= FIN_BAND, "the count it returns must actually resolve the band"
    # and one fewer does not
    assert P.ladder_plan(PLATE_SPAN, need - 1)["step_mm"] > FIN_BAND


def test_steps_for_never_returns_a_ladder_with_no_step():
    assert P.steps_for(1.0, 1e9) == 2, "a 2-sample ladder is the smallest thing with a step"
    with pytest.raises(ValueError, match="positive length"):
        P.steps_for(1.0, 0.0)


# ------------------------------------------------------------------------ the verdict itself --
def _meta(span=PLATE_SPAN, steps=24, failed=0):
    m = P.ladder_plan(span, steps)
    m["failed"] = failed
    return m


def test_one_band_with_no_finest_is_not_a_pass():
    """THE DEFECT, stated as the sentence it used to print. One band means one of two things - the
    part is one band, or the ladder stepped over every break - and only the resolution tells them
    apart."""
    line, ok = P.ladder_verdict([{"lo": 0.0, "hi": PLATE_SPAN, "sig": (10, 1.0, "h", ())}],
                                _meta(), finest=None)
    assert not ok
    assert "NOT a pass" in line
    assert "1.8117" in line, "the resolution has to be in the sentence"
    assert "One sweep covers the part" not in line


def test_a_ladder_too_coarse_for_the_band_asked_about_is_refused_with_the_count_it_needs():
    line, ok = P.ladder_verdict([{"lo": 0.0, "hi": PLATE_SPAN, "sig": (10, 1.0, "h", ())}],
                                _meta(), finest=FIN_BAND)
    assert not ok
    assert "LADDER REFUSED" in line
    assert "--steps=29" in line
    assert "1.5000" in line and "1.8117" in line


def test_a_ladder_fine_enough_is_a_pass_and_says_what_it_is_a_pass_for():
    line, ok = P.ladder_verdict([{"lo": 0.0, "hi": PLATE_SPAN, "sig": (10, 1.0, "h", ())}],
                                _meta(steps=29), finest=FIN_BAND)
    assert ok
    assert "One sweep covers the part, down to bands of 1.5000 mm" in line


def test_a_band_thinner_than_the_end_inset_is_refused_however_many_steps_there_are():
    """The ends cannot be sampled at all, so more steps do not help there."""
    line, ok = P.ladder_verdict([{"lo": 0.0, "hi": PLATE_SPAN, "sig": (10, 1.0, "h", ())}],
                                _meta(steps=4000), finest=0.05)
    assert not ok
    assert "inset off each end cap" in line
    assert "invisible by construction" in line


def test_more_than_one_band_is_a_fail_and_still_quotes_the_resolution():
    bands = [{"lo": 0.0, "hi": 21.6, "sig": (10, 1.0, "a", ())},
             {"lo": 21.7, "hi": 23.1, "sig": (7810, 2.0, "b", ())}]
    line, ok = P.ladder_verdict(bands, _meta(), finest=FIN_BAND)
    assert not ok
    assert "SWEEP BANDS   2" in line
    assert "1.8117" in line, (
        "two bands found is not the same as two bands existing; a third could be hidden inside "
        "either of them and the sentence has to say so")


def test_a_ladder_with_a_failed_section_refuses_rather_than_reporting_bands():
    """A hole in the ladder means a missing break cannot be told from an absent one."""
    line, ok = P.ladder_verdict([{"lo": 0.0, "hi": PLATE_SPAN, "sig": (10, 1.0, "h", ())}],
                                _meta(failed=3), finest=FIN_BAND)
    assert not ok
    assert "3 of 24 sections could not be built" in line
    assert "holes in it" in line


def test_a_part_with_no_extent_or_a_one_sample_ladder_is_refused_and_not_divided_by_zero():
    for span, steps, needle in ((0.0, 24, "no extent"), (-1.0, 24, "no extent"),
                                (math.inf, 24, "no extent"), (10.0, 1, "at least 2 samples"),
                                (10.0, 0, "at least 2 samples")):
        m = P.ladder_plan(span, steps)
        assert not m["ok"], f"span {span} steps {steps} should not produce a ladder"
        assert needle in m["why"]
        line, ok = P.ladder_verdict([], m, finest=FIN_BAND)
        assert not ok
        assert "LADDER REFUSED" in line
