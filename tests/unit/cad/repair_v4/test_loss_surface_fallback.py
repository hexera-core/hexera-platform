# Responsibility: Verify the catastrophic-loss rule's SURFACE FALLBACK (CRS v5 round 2, item loss): where the volume
#                 rule cannot speak (a solid-less input, a volume measurement that produced nothing), face area and
#                 bounding box stand in - refusing a fragment, never a heal, and failing open when they too are unread.
# Boundaries: no OCCT and no real pool. The kernel's numbers are faked; what is tested is the RULE.
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from meshpipeline.cad.repair_v4.loss import (
    AREA_KEEP_FRACTION,
    BBOX_KEEP_FRACTION,
    LossReport,
    check_loss,
    from_kernel,
    surface_kept,
)

BOX = [0.0, 0.0, 0.0, 100.0, 60.0, 40.0]


def _surface(area_in: float, area_out: float, box_out: list[float] | None = None,
             box_in: list[float] | None = None) -> dict:
    return {"area_in": area_in, "area_out": area_out, "box_in": box_in or BOX,
            "box_out": BOX if box_out is None else box_out}


def _solidless(surface: dict | None) -> dict:
    return {"solidless": True, "bodies": {}, "bodies_total": 1, "part_kept": None, "volume_ratio": None,
            "surface": surface}


def test_a_solidless_FRAGMENT_is_refused_on_the_AREA_rule() -> None:
    """An open-shell input the kernel calls solid-less, output keeping ~11% of its face area inside an unchanged box:
    the volume rule had nothing to measure and delivered it. (The case reported this way, 782680a42964, turned out to
    keep every face; its numbers came from one broken input face, which the kernel now leaves out - loss.py.)"""
    report = from_kernel(_solidless(_surface(1000.0, 107.7)))
    assert report.solidless
    assert report.catastrophic
    assert report.reason == "part_area_lost"
    row = report.row()
    assert row["reason"] == "part_area_lost" and row["catastrophic"]
    assert abs(row["area_kept"] - 0.1077) < 1e-9 and row["bbox_kept"] == 1.0


def test_a_heal_of_loose_faces_into_a_solid_is_never_refused() -> None:
    """Sewing / closing keeps every face and adds the fills: area grows (3e727f1145e0, repaired: 1.41), box kept."""
    report = from_kernel(_solidless(_surface(1000.0, 1411.0, box_out=[0.0, 0.0, 0.0, 100.0, 60.0, 43.6])))
    assert not report.catastrophic and report.reason is None
    assert report.area_kept is not None and report.area_kept > 1.0


def test_dropping_a_duplicate_copy_of_every_face_is_not_a_loss() -> None:
    """The largest legitimate area drop: a doubly-stored input de-duplicated keeps half its area."""
    assert not from_kernel(_solidless(_surface(1000.0, 500.0))).catastrophic
    assert not from_kernel(_solidless(_surface(1000.0, 1000.0 / 3.0))).catastrophic


def test_the_area_threshold_is_UNDER_a_quarter() -> None:
    assert not from_kernel(_solidless(_surface(1.0, AREA_KEEP_FRACTION))).catastrophic
    assert from_kernel(_solidless(_surface(1.0, AREA_KEEP_FRACTION - 1e-9))).reason == "part_area_lost"


def test_a_collapsed_box_is_refused_when_the_area_went_with_it() -> None:
    small = [0.0, 0.0, 0.0, 5.0, 3.0, 2.0]                    # 5% of every extent
    report = from_kernel(_solidless(_surface(1000.0, 400.0, box_out=small)))
    assert report.reason == "bbox_collapsed"
    flat = [0.0, 0.0, 0.0, 100.0, 60.0, 0.5 * BBOX_KEEP_FRACTION * 40.0]   # one real axis crushed
    assert from_kernel(_solidless(_surface(1000.0, 400.0, box_out=flat))).reason == "bbox_collapsed"


def test_removing_far_away_DEBRIS_is_not_a_collapse() -> None:
    """A stray face far from the part sets the input's box; removing it collapses the box but keeps the surface."""
    part = [0.0, 0.0, 0.0, 10.0, 6.0, 4.0]
    assert not from_kernel(_solidless(_surface(1000.0, 995.0, box_out=part))).catastrophic


def test_a_sheet_thickness_is_not_an_axis() -> None:
    """A flat input has no real extent along its normal: that axis's ratio is noise and is not compared."""
    sheet = [0.0, 0.0, 0.0, 100.0, 60.0, 1e-6]
    got = surface_kept(_surface(1000.0, 1000.0, box_in=sheet, box_out=[0.0, 0.0, 0.0, 100.0, 60.0, 0.0]))
    assert got["axis_kept_min"] == 1.0


def test_an_UNMEASURABLE_surface_fails_open_as_before() -> None:
    for surface in (None, {"error": "StdFail_NotDone"}, {"area_in": 0.0, "area_out": 0.0, "box_in": [], "box_out": []},
                    {"area_in": 1.0}):
        report = from_kernel(_solidless(surface))
        assert report.measured and report.solidless and not report.catastrophic, surface
        assert report.area_kept is None


def test_a_MEASURED_volume_decides_alone() -> None:
    """The fallback runs only where the volume rule cannot: a kept part is not refused for a surface number, and a
    lost one is refused on the volume rule."""
    kept = {"solidless": False, "bodies": {"S1": 1.0}, "bodies_total": 1, "part_kept": 1.0, "volume_ratio": 0.6,
            "surface": _surface(1000.0, 10.0)}
    assert not from_kernel(kept).catastrophic
    assert LossReport(measured=True, part_kept=0.01, area_kept=1.0).reason == "part_volume_lost"


def test_a_volume_measurement_that_measured_NOTHING_falls_back_to_the_surface() -> None:
    """Every body's Boolean failed (or an output solid could not be oriented): unmeasured volume, measured surface."""
    nothing = {"solidless": False, "bodies": {"S1": None}, "bodies_total": 1, "part_kept": None,
               "surface": _surface(1000.0, 50.0)}
    report = from_kernel(nothing)
    assert not report.measured and report.reason == "part_area_lost"
    unorientable = {"solidless": False, "bodies": {}, "bodies_total": 8, "part_kept": None,
                    "unmeasured_why": "1 output solid(s) could not be oriented positive", "surface": _surface(1.0, 0.9)}
    assert not from_kernel(unorientable).catastrophic


class _Pool:
    """A pool whose volume call fails outright, and whose surface-only call answers `surface` (or fails too)."""

    def __init__(self, surface: dict | None, *, volume_status: str = "crashed") -> None:
        self.surface, self.volume_status, self.calls = surface, volume_status, []  # type: list[dict]

    def call(self, fn: str, payload: dict, *, timeout_s: float) -> Any:
        assert fn == "v4_volume_loss", fn
        self.calls.append(payload)
        if not payload.get("surface_only"):
            return SimpleNamespace(ok=False, value=None, status=self.volume_status, error="worker died")
        if self.surface is None:
            return SimpleNamespace(ok=False, value=None, status="crashed", error="again")
        return SimpleNamespace(ok=True, value={"surface_only": True, "surface": self.surface}, status="ok", error=None)


def test_a_FAILED_volume_call_asks_for_the_surface_and_refuses_a_fragment() -> None:
    pool = _Pool(_surface(1000.0, 30.0))
    report = check_loss(pool, "/a.brep", "/b.brep")
    assert [bool(p.get("surface_only")) for p in pool.calls] == [False, True]
    assert not report.measured and report.reason == "part_area_lost"


def test_a_FAILED_volume_call_with_a_kept_surface_delivers() -> None:
    assert not check_loss(_Pool(_surface(1000.0, 990.0)), "/a.brep", "/b.brep").catastrophic


def test_both_calls_failing_refuses_nothing() -> None:
    report = check_loss(_Pool(None), "/a.brep", "/b.brep")
    assert not report.measured and not report.catastrophic and report.area_kept is None


def test_a_TIMED_OUT_volume_call_does_not_spend_a_second_call() -> None:
    pool = _Pool(_surface(1000.0, 30.0), volume_status="timeout")
    report = check_loss(pool, "/a.brep", "/b.brep")
    assert len(pool.calls) == 1 and not report.catastrophic


def test_a_FACE_MERGE_that_makes_an_output_face_dominant_is_not_a_loss() -> None:
    """Review of PR #589: an open sheet of two equal faces (neither dominant) unified into ONE face leaves the output's
    only face dominant, so the filtered output area is 0 and the filtered box void. The raw areas agree nothing went:
    not refused, and the box is unmeasured."""
    surface = {"area_in": 200.0, "area_out": 0.0, "box_in": BOX, "box_out": [], "raw_area_in": 200.0,
               "raw_area_out": 200.0, "dominant_in": 0, "dominant_out": 1}
    report = from_kernel(_solidless(surface))
    assert not report.catastrophic
    assert report.area_kept == 1.0 and report.bbox_kept is None


def test_a_real_fragment_is_still_refused_when_the_dominant_face_went_with_it() -> None:
    """The dominant face repaired away AND most of the rest gone: raw and filtered both say the area went."""
    surface = {"area_in": 1000.0, "area_out": 50.0, "box_in": BOX, "box_out": BOX, "raw_area_in": 10000.0,
               "raw_area_out": 50.0, "dominant_in": 1, "dominant_out": 0}
    report = from_kernel(_solidless(surface))
    assert report.catastrophic and report.reason == "part_area_lost"
