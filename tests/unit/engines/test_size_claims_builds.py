# Responsibility: Verify the size checks across the part's builds (engines/size_claims): the builds a reply names by
#   number, and a whole-mesh bound or largest / smallest figure held to every mesh the reply may be about.
# Boundaries: pure functions over text; no session.
from __future__ import annotations

from meshpipeline.engines import size_claims as BND

DELIVERED = {"size_min": 0.5, "size_max": 2.3}
FINE = {"size_min": 0.2035, "size_max": 2.984}


def test_build_numbers_reads_hash_build_and_mesh_numbers_once_each():
    assert BND.build_numbers("#4 and # 5, then build 7, builds #8 and mesh 4") == [4, 5, 7, 8]
    assert BND.build_numbers("no numbers b6 F12 here") == []


def test_a_claim_true_of_one_named_mesh_stands():
    assert BND.misses_of_any("#5's largest elements are 2.98 mm.", [DELIVERED, FINE]) == []


def test_a_claim_true_of_no_mesh_is_a_miss_in_the_first_meshs_words():
    got = BND.misses_of_any("The largest elements are 1.0 mm.", [DELIVERED, FINE])
    assert len(got) == 1 and "2.3 mm" in got[0]


def test_one_mesh_is_the_old_check_and_no_mesh_is_none():
    text = "Sizes stay under 1.5 mm everywhere."
    assert BND.misses_of_any(text, [DELIVERED]) == BND.misses(text, **DELIVERED) + BND.extreme_misses(text, **DELIVERED)
    assert BND.misses_of_any(text, []) == []


def test_a_scale_letter_after_a_space_scales_the_number():
    from meshpipeline.engineer import numbers as NUM
    got = [(raw, v) for raw, v, _tol in NUM.numbers_in("#4 came to 83.8 k cells, #5 to 313 k and 1.2\u202fM in all")]
    assert got == [("4", 4.0), ("83.8 k", 83800.0), ("5", 5.0), ("313 k", 313000.0), ("1.2\u202fM", 1200000.0)]
    # a unit that starts with the letter is not a scale ("4 kN", "2 Mesh")
    assert [v for _r, v, _t in NUM.numbers_in("a 4 kN load on 2 Meshes")] == [4.0, 2.0]
    assert NUM.unknown("#4 has 83.8 k cells", [83810.0]) == []
