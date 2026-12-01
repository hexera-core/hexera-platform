"""CRS v5 blocker fixes (quality group): a round that ties on validity, passes and the score's min SICN (both at the
unmeasured -1 of a member with no mesh) is not kept for moving the part less when the members measured both times got
worse (f1eef4cd072e: gmsh_prod 0.0077 -> 9e-9, kept by the deviation tie-break)."""

from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.cad.repair_v4.seq import sicn_regressed


def _v(**members: tuple[float | None, str | None]) -> SimpleNamespace:
    return SimpleNamespace(panel=[SimpleNamespace(name=n, min_sicn=s, error_kind=k) for n, (s, k) in members.items()])


OLD = _v(gmsh_prod=(0.0077, "low_quality"), gmsh_default=(0.0087, "low_quality"),
         gmsh_alt=(None, "capped_after_doom"), netgen_occ=(None, "capped_after_doom"))
TIE_OLD, TIE_NEW = (1, 0, -1.0, -1.5, 0), (1, 0, -1.0, -1.1, 0)


def test_a_tie_at_unmeasured_is_decided_by_the_members_measured_both_times() -> None:
    worse = _v(gmsh_prod=(9e-9, "low_quality"), gmsh_default=(0.0036, "low_quality"),
               gmsh_alt=(None, "no_volume"), netgen_occ=(None, "capped_after_doom"))
    why = sicn_regressed(OLD, worse, TIE_OLD, TIE_NEW)
    assert why is not None and "fell" in why
    better = _v(gmsh_prod=(0.009, "low_quality"), gmsh_default=(0.0087, "low_quality"),
                gmsh_alt=(None, "capped_after_doom"), netgen_occ=(None, "capped_after_doom"))
    assert sicn_regressed(OLD, better, TIE_OLD, TIE_NEW) is None


def test_a_member_that_meshed_before_and_makes_none_now_is_a_regression_but_a_doomed_cap_is_not() -> None:
    lost = _v(gmsh_prod=(0.0077, "low_quality"), gmsh_default=(None, "no_volume"),
              gmsh_alt=(None, "capped_after_doom"), netgen_occ=(None, "capped_after_doom"))
    assert "made a mesh before" in (sicn_regressed(OLD, lost, TIE_OLD, TIE_NEW) or "")
    capped = _v(gmsh_prod=(0.0077, "low_quality"), gmsh_default=(None, "capped_after_doom"),
                gmsh_alt=(None, "capped_after_doom"), netgen_occ=(None, "capped_after_doom"))
    assert sicn_regressed(OLD, capped, TIE_OLD, TIE_NEW) is None


def test_only_a_tie_on_the_first_three_keys_is_judged_here() -> None:
    worse = _v(gmsh_prod=(9e-9, "low_quality"))
    assert sicn_regressed(OLD, worse, TIE_OLD, (1, 1, -1.0, -1.1, 0)) is None
    assert sicn_regressed(OLD, worse, (1, 0, 0.001, 0, 0), (1, 0, 0.002, 0, 0)) is None
