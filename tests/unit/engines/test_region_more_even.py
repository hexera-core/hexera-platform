# Responsibility: Verify VER-any6..VER-any8 at the region tools - a better-quality re-lay whose one worst element is not
# better is kept when the area's shapes are clearly more even (said with the numbers); the words of the row for it and
# for smoother sizes; a fallback try counts as better on the same test.
# Boundaries: pure - measured dicts and stand-in results, no mesh.
from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.engines import fea_local_rework as FLR
from meshpipeline.engines.gmsh import fea_region_tools as RT


def _m(low=(0.0146, 0.003), low_n=(18, 4), p5=(0.464, 0.52), mean=(0.659, 0.68), worst=(0.338, 0.31)):
    return {"shape_low_share": list(low), "shape_low_n": list(low_n), "shape_p5": list(p5), "shape_mean": list(mean),
            "worst_shape": list(worst)}


def test_more_even_keeps_a_relay_whose_one_worst_is_not_better():
    said = RT.more_even(_m())
    assert said.startswith("the shapes there are more even") and "18 -> 4" in said and "0.34 -> 0.31" in said


def test_more_even_needs_every_measure_to_hold():
    assert not RT.more_even(_m(low=(0.0146, 0.013)))            # the poor ones barely fewer
    assert not RT.more_even(_m(p5=(0.464, 0.45)))                # the 5th percentile lower
    assert not RT.more_even(_m(mean=(0.659, 0.65)))              # the mean lower
    assert not RT.more_even(_m(worst=(0.338, 0.25)))             # the worst gave more than WORST_GIVE
    assert not RT.more_even(_m(low=(0.0, 0.0)))                  # nothing poor to begin with
    assert not RT.more_even({})


def test_a_fallback_try_counts_as_better_when_more_even():
    res = SimpleNamespace(measured=_m(), note="re-mesh to a size: ...")
    assert FLR._better(res) and "more even" in res.note
    worse = SimpleNamespace(measured=_m(p5=(0.464, 0.4)), note="")
    assert not FLR._better(worse)
    up = SimpleNamespace(measured={"worst_shape": [0.30, 0.41]}, note="")
    assert FLR._better(up)


def test_the_row_says_what_changed_with_numbers():
    note = ("better shapes: the same size, better shapes - 4373 elements replaced by 4100, every other element as it "
            "was; worst shape there 0.338 -> 0.31; " + RT.more_even(_m()))
    row = {"kind": "quality", "said": note, "measured": [{"what": "worst_shape", "before": 0.338, "after": 0.31}]}
    words = FLR._made_words(row)
    assert words.startswith("Re-meshed there, the shapes are more even") and "18 -> 4" in words
    smooth = {"kind": "smooth", "said": "smoother sizes: ...; the size spread there 1.90x -> 1.62x",
              "measured": [{"what": "size_spread", "before": 1.9, "after": 1.62},
                           {"what": "worst_shape", "before": 0.33, "after": 0.35}]}
    assert "spread of element sizes there went from 1.90x to 1.62x" in FLR._made_words(smooth)
