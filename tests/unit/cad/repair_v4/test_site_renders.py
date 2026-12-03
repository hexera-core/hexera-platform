# Responsibility: Prove the site-render framing (one camera per site, both sides; whole views around the union box)
#                 and how `render_sites` turns the bounded child's answer - or its silence - into a `SiteRenders`.
# Boundaries: hermetic: no OCCT, no vtk. The real draw on a real STEP is tests/native/test_native_repair_v4_site_renders.
from __future__ import annotations

import math

import pytest

from meshpipeline.cad.repair import bounded_child
from meshpipeline.cad.repair_v4 import site_renders as sr
from meshpipeline.cad.repair_v4.model_route import ModelImage

PART = (0.0, 0.0, 0.0, 100.0, 50.0, 20.0)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (16).to_bytes(4, "big") * 2 + b"\x08\x02\x00\x00\x00"


def _inside(point, box) -> bool:
    return all(box[i] <= point[i] <= box[i + 3] for i in range(3))


def test_a_site_camera_looks_at_the_frame_from_outside_the_part():
    frame = (95.0, 45.0, 18.0, 99.0, 49.0, 20.0)           # a corner
    cam = sr.site_camera(frame, PART)
    assert cam.focal_point == pytest.approx((97.0, 47.0, 19.0))
    assert not _inside(cam.position, PART)
    # the frame (times the margin) fits the 30 degree view
    distance = math.dist(cam.position, cam.focal_point)
    assert distance * math.sin(math.radians(15)) >= sr.box_diagonal(frame) / 2 * sr.MARGIN - 1e-9


def test_a_tiny_site_is_framed_no_closer_than_a_share_of_the_part():
    frame = (50.0, 25.0, 20.0, 50.001, 25.001, 20.0)
    cam = sr.site_camera(frame, PART)
    radius = math.dist(cam.position, cam.focal_point) * math.sin(math.radians(15))
    assert radius == pytest.approx(sr.box_diagonal(PART) * sr.MIN_FRAME_SHARE)


def test_a_site_at_the_part_centre_still_gets_a_camera():
    cam = sr.site_camera((49.0, 24.0, 9.0, 51.0, 26.0, 11.0), PART)
    assert all(math.isfinite(v) for v in cam.position) and cam.position != cam.focal_point


def test_a_top_down_view_does_not_use_z_as_up():
    assert sr.fit_camera(PART, (0.0, 0.0, 1.0)).up == (0.0, 1.0, 0.0)
    assert sr.fit_camera(PART, (1.0, 0.0, 0.0)).up == (0.0, 0.0, 1.0)


def test_union_box():
    assert sr.union_box([None, (0, 0, 0, 1, 1, 1), (-1, 2, 0, 0, 3, 5)]) == (-1, 0, 0, 1, 3, 5)
    assert sr.union_box([None]) is None


def _site_json(site_id: str) -> dict:
    cam = sr._camera_json(sr.fit_camera(PART, (1, 1, 1)))
    return {"site_id": site_id, "camera": cam, "frame_bbox": list(PART), "before": PNG, "after": PNG}


def test_render_sites_reads_the_childs_answer(monkeypatch):
    seen = {}

    def run(fn, args, budget):
        seen.update(fn=fn, args=args, budget=budget)
        return {"sites": [_site_json("S1")], "skipped": ["S2"], "diagonal": 112.0,
                "whole": [{"name": "top", "camera": sr._camera_json(sr.fit_camera(PART, (0, 0, 1))),
                           "before": PNG, "after": None}], "seconds": {"read": 0.1}}

    monkeypatch.setattr(bounded_child, "run", run)
    sites = [sr.RepairedSite("S1", "sliver", "remove_face", bbox=(1, 1, 1, 2, 2, 2)),
             sr.RepairedSite("S2", "proximity", "defeature")]
    out = sr.render_sites("in.step", "out.step", sites, budget_s=30)
    assert seen["fn"] is sr._site_render_kernel and seen["budget"] == 30
    assert seen["args"][2][0] == {"site_id": "S1", "defect_class": "sliver", "op": "remove_face",
                                  "bbox": [1, 1, 1, 2, 2, 2], "faces_before": [], "faces_after": []}
    assert out.ok and out.skipped_sites == ("S2",) and out.diagonal_mm == 112.0
    [pair] = out.sites
    assert pair.site is sites[0] and pair.before_png == PNG and pair.after_png == PNG
    assert out.whole[0].after_png is None
    images = out.model_images()
    assert [i.label for i in images] == [
        "site S1 (sliver, op remove_face), before the repair, close-up",
        "site S1 (sliver, op remove_face), after the repair, close-up",
        "whole part, top view, before the repair"]
    assert all(isinstance(i, ModelImage) for i in images)
    assert images[0].detail == "high"


def test_the_site_render_kernel_is_on_the_bounded_child_allow_list():
    assert bounded_child.key_for(sr._site_render_kernel) == "repair_v4.site_renders"


@pytest.mark.parametrize("answer", [None, {"error": "could not read a shape: ValueError"}])
def test_a_timeout_or_unreadable_input_is_a_result_not_a_raise(monkeypatch, answer):
    monkeypatch.setattr(bounded_child, "run", lambda fn, args, budget: answer)
    out = sr.render_sites("in.step", "out.step", [sr.RepairedSite("S1", "c", "o", bbox=PART)], budget_s=5)
    assert not out.ok and out.error and out.sites == () and out.skipped_sites == ("S1",)


def test_sites_past_the_cap_are_skipped_not_drawn(monkeypatch):
    seen = {}

    def run(fn, args, budget):
        seen["n"] = len(args[2])
        return {"sites": [], "whole": [], "skipped": []}

    monkeypatch.setattr(bounded_child, "run", run)
    many = [sr.RepairedSite(f"S{i}", "c", "o", bbox=PART) for i in range(sr.MAX_SITES + 3)]
    out = sr.render_sites("a", "b", many)
    assert seen["n"] == sr.MAX_SITES and len(out.skipped_sites) == 3
