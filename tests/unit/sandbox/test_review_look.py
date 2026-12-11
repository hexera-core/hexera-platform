# Responsibility: Verify the reviewer's pictures show the element edges on every fill (VER-look1): whole-pixel edges in
# the colour that contrasts most with the fill (white on the dark blues a one-group body is drawn in, black on light
# fills), and lit drawing, so a one-group body is never a flat colour.
from __future__ import annotations

import pytest

from meshpipeline.render import review_palette as rp


@pytest.mark.parametrize("fill", rp.REVIEW_CATEGORICAL_COLORS)
def test_every_categorical_fill_gets_an_edge_colour_that_clears_the_contrast_floor(fill):
    edge = rp.edge_rgb_for(fill)
    assert edge in (rp.REVIEW_EDGE_DARK, rp.REVIEW_EDGE_LIGHT)
    assert rp.contrast_ratio(fill, edge) >= rp.MIN_CONTRAST_RATIO


def test_the_dark_blue_a_one_group_body_is_drawn_in_gets_white_edges_and_a_light_fill_black():
    assert rp.edge_rgb_for((0, 26, 255)) == rp.REVIEW_EDGE_LIGHT
    assert rp.edge_rgb_for((0, 102, 255)) == rp.REVIEW_EDGE_LIGHT
    assert rp.edge_rgb_for((204, 214, 235)) == rp.REVIEW_EDGE_DARK


def test_the_review_is_drawn_lit_with_whole_pixel_edges():
    assert rp.RULE_LOOK == "VER-look1"
    assert rp.REVIEW_LIGHTING is True and rp.REVIEW_LINE_WIDTH >= 1.0
    assert rp.REVIEW_AMBIENT + rp.REVIEW_DIFFUSE == pytest.approx(1.0) and rp.REVIEW_AMBIENT >= 0.4
