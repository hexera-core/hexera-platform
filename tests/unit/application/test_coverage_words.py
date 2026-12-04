"""WORD-tmp6: a reviewer note says one measured layer-coverage figure per wall (S09-12, C-10)."""
from __future__ import annotations

from meshpipeline.application import coverage_words as CW

CAR = {"layer_coverage_pct": 25.47, "per_patch_layers": {
    "body": {"target": 10, "layers": 10, "coverage_pct": 24.1},
    "wheels": {"target": 10, "layers": 10, "coverage_pct": 31.2},
    "ground": {"target": 0, "layers": 0, "coverage_pct": 0.0}}}


def test_a_finding_with_three_figures_for_one_wall_says_the_measured_one_once():
    finding = ("Measured layer coverage is only 25.47%. All 10 layers occur on 74.83% of wall area and at least one "
               "layer on 90.42%. The stack thins at the sharp rear edges.")
    said = CW.one_figure(finding, CAR)
    assert "74.83" not in said and "90.42" not in said
    assert "Measured layer coverage is only 25.47%." in said          # the measured figure, as the reviewer said it
    assert "The stack thins at the sharp rear edges." in said          # what holds is kept
    assert said.endswith("Measured: wall layers cover 25% of the wall (body 24%, wheels 31%).")
    assert said.count("Measured:") == 1


def test_over_a_hundred_percent_is_never_said():
    q = {"layer_coverage_pct": 93.32, "per_patch_layers": {"hull": {"target": 15, "coverage_pct": 93.32}}}
    finding = ("93.32% requested-cell coverage, mean 14.541 of 15 layers, and at least one layer over 100% of wall "
               "area. All 15 layers occur over 92.57%.")
    said = CW.one_figure(finding, q)
    assert "100%" not in said and "92.57" not in said
    assert said == "Measured: wall layers cover 93% of the wall."


def test_a_bar_the_sentence_states_is_not_a_figure_to_check():
    said = "Layers cover 25.5% of the wall; the check needs 80%."
    assert CW.check(said, CW.facts(CAR)) == ""
    assert CW.one_figure(said, CAR) == said


def test_a_finding_about_something_else_is_left_as_it_is():
    said = "Cells degrade at the sharp trailing edge: 12% of them are skewed past 0.9."
    assert CW.one_figure(said, CAR) == said


def test_with_no_measured_figure_only_the_impossible_goes():
    said = CW.one_figure("All 5 layers cover 104% of the wall. The wake is coarse.", {})
    assert said == "The wake is coarse."


def test_the_guard_names_why():
    f = CW.facts(CAR)
    assert CW.check("At least one layer on 101% of the wall.", f) == "over 100%"
    assert CW.check("All 10 layers occur on 74.83% of wall area.", f) == "not the measured figure"
    assert CW.check("The wheels' layers cover 31% of their faces.", f) == ""
