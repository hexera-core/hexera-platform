"""ENG-tmp8: the wall-function band's low edge has one tolerance, used by the plan and the built-mesh check alike."""
from __future__ import annotations

from meshpipeline.contracts import flow_conditions as FC
from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import mesh_requirements as MR


def _ask(engine: str = "snappy") -> CR.Ask:
    text = ("Internal flow through the part, confirmed by the user on the geometry stage. "
            + FC.sentence("water at 20 °C", "1 m/s", "functions", internal=True, wall_said=False)
            + f" {FC.ACCEPTED_LEAD} the fluid, its speed, the wall treatment.")
    sec = CR.with_conditions(MR.section("none"), {"request_txt": text, "intake_patches": [], "purpose": "internal_cfd"})
    return CR.Ask(MR.requirements_of(sec), engine)


def _fit_at(y_centre: float):
    """wall_fit with a wall cell whose thickest first layer puts the first cell centre at `y_centre`."""
    ask, D = _ask(), 0.032
    h, _missing, how = CR.y_plus_height(50.0, ask.req.get("physics"), length_m=D, length_from="the bore")
    assert h is not None
    ask.how = how
    cap = 2.0 * y_centre * float(how["visc_m"])
    return CR.wall_fit(ask, h, cap / CR.FIRST_CAP_REL)


def test_the_tolerance_is_ten_percent_under_thirty():
    assert CR.WALL_FUNCTIONS_TOLERANCE == 0.10 and abs(CR.WALL_FUNCTIONS_FLOOR - 27.0) < 1e-9


def test_a_first_cell_a_little_under_thirty_keeps_wall_functions():
    fit = _fit_at(29.0)                                  # 3% under: the water bore of 4 Dec
    assert fit["treatment"] == "functions" and 28.5 < fit["y_plus"] < 29.5
    assert _fit_at(27.5)["treatment"] == "functions"


def test_past_the_tolerance_it_is_the_buffer_layer_and_the_wall_is_resolved():
    fit = _fit_at(25.0)
    assert fit["treatment"] == "resolved" and "buffer layer" in fit["why"]


def test_the_check_meets_what_the_plan_built():
    for y in (27.5, 29.0, 30.0, 50.0):
        assert CR.y_plus_met(50.0, y), y
    assert not CR.y_plus_met(50.0, 26.0)
    assert not CR.y_plus_met(50.0, 101.0)
    # every first cell wall_fit keeps as wall functions is met by the check
    for y in (27.2, 28.0, 29.0):
        fit = _fit_at(y)
        assert fit["treatment"] == "functions" and CR.y_plus_met(50.0, fit["y_plus"])


def test_the_regime_words_follow_the_same_edge():
    assert CR.y_plus_regime(28.0) == "functions" and CR.y_plus_regime(26.0) == "buffer"
    assert CR.typed_first_regime(56e-6, {"visc_m": 1e-6}) == ("functions", 28.0)
