"""`remove_small` on SPOT faces (CRS v5 lane periodic/netgen, standing b25999e0f8be): a face with no area is
collapsed by ShapeFix_FixSmallFace, not defeatured (defeaturing handed it back or hung), and the collapse's precision
is never under the kernel's working floor (1e-6 x diagonal). Pure: the helpers' decisions, and the history check over
a fake history."""

from __future__ import annotations

from meshpipeline.cad.repair_v4.ops import shells as S


def test_a_face_no_wider_than_the_floor_is_a_spot() -> None:
    floor = S.ladder_floor(724.09)                     # 7.2e-4 mm on the 724 mm tube
    assert S.spot_faces([0.0], floor)
    assert S.spot_faces([0.0, 1.43e-5], floor)


def test_a_real_face_is_not_a_spot_and_nothing_is_no_spot() -> None:
    floor = S.ladder_floor(724.09)
    assert not S.spot_faces([0.0, 0.05], floor)        # one real sliver: defeature as before
    assert not S.spot_faces([], floor)


def test_the_collapse_precision_never_goes_under_the_floor() -> None:
    floor = S.ladder_floor(724.09)
    assert S.collapse_precision(1.43e-5, floor) == floor   # the measured width found nothing at 1.43e-5 mm
    assert S.collapse_precision(0.05, floor) == 0.05


class _History:
    def __init__(self, removed: set[str], modified: dict[str, list[str]]) -> None:
        self.removed, self.modified = removed, modified

    def IsRemoved(self, face: str) -> bool:  # noqa: N802 - OCCT's name
        return face in self.removed

    def Modified(self, face: str) -> list[str]:  # noqa: N802 - OCCT's name
        return self.modified.get(face, [])


def test_defeaturing_that_left_the_targets_in_place_is_untouched() -> None:
    assert S._targets_untouched(_History(set(), {"X": ["X2"]}), ["F4"])
    assert not S._targets_untouched(_History({"F4"}, {}), ["F4"])
    assert not S._targets_untouched(_History(set(), {"F4": ["F4a"]}), ["F4", "F9"])
