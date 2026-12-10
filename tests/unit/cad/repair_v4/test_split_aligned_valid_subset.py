"""split_aligned keeps the coaxial faces whose aligned split leaves the part valid (`imprint._valid_parts`).

Measured on trj4_s1-ug-214: splitting the tube body's r73/r74 cylinders left the adjacent BSpline elbow face
unorientable, which declined EVERY split_aligned on the part (part-wide and aimed at the diagnosed pair) and left the
close_faces edge_through_face defect with no survivor. The op now drops the faces that invalidate the part and keeps the
rest, still at the same absolute angles. Hermetic: the splitter and the validity guard are faked."""

from __future__ import annotations

from typing import Any

import pytest

from meshpipeline.cad.repair_v4.ops import imprint as I
from meshpipeline.cad.repair_v4.ops import split as S


def _entry(face: int, n: int = 12) -> tuple[int, Any, int]:
    return (face, [face] * n, n)    # the "tools" are the face's id, once per section edge


@pytest.fixture
def splitter(monkeypatch: pytest.MonkeyPatch) -> dict:
    """A fake splitter: the built shape is the set of faces whose tools were given; `bad` faces invalidate it."""
    state: dict = {"bad": set(), "runs": 0}

    def split_with(old: Any, tool_lists: list[Any]) -> Any:
        state["runs"] += 1
        faces = {t for tools in tool_lists for t in tools}
        return frozenset(faces) if faces else None

    def guard(old: Any, new: Any) -> str | None:
        return "invalidated: the result is not BRepCheck-valid" if new & state["bad"] else None

    monkeypatch.setattr(I, "_split_with", split_with)
    monkeypatch.setattr(S, "guard", guard)
    return state


def _faces(kept: list[tuple[int, Any, int]]) -> list[int]:
    return [face for face, _, _ in kept]


def test_every_face_kept_when_the_whole_split_is_valid(splitter: dict) -> None:
    groups = [[_entry(1), _entry(10)], [_entry(4), _entry(6), _entry(9)]]
    assert _faces(I._valid_parts(object(), groups)) == [1, 10, 4, 6, 9]
    assert splitter["runs"] == 1


def test_a_group_that_invalidates_is_left_out_the_other_kept(splitter: dict) -> None:
    # trj4's B2: the r73/r74 group (1, 10) invalidates the elbow; the r19-21 group (4, 6, 9) does not
    splitter["bad"] = {1, 10}
    groups = [[_entry(1), _entry(10)], [_entry(4), _entry(6), _entry(9)]]
    assert _faces(I._valid_parts(object(), groups)) == [4, 6, 9]


def test_inside_a_group_only_the_bad_face_is_dropped(splitter: dict) -> None:
    # one part-wide group holding two bodies' cylinders: only the face next to the elbow is left out
    splitter["bad"] = {24}
    groups = [[_entry(3), _entry(24), _entry(5)]]
    assert _faces(I._valid_parts(object(), groups)) == [3, 5]


def test_nothing_valid_returns_nothing(splitter: dict) -> None:
    splitter["bad"] = {1, 2}
    assert I._valid_parts(object(), [[_entry(1), _entry(2)]]) == []


def test_faces_with_no_section_edge_are_not_tried(splitter: dict) -> None:
    splitter["bad"] = {1}
    groups = [[_entry(1), _entry(2, n=0), _entry(3)]]
    assert _faces(I._valid_parts(object(), groups)) == [3]


def test_the_search_is_bounded(splitter: dict) -> None:
    splitter["bad"] = {0}
    groups = [[_entry(0), *(_entry(i) for i in range(1, 40))]]
    I._valid_parts(object(), groups)
    assert splitter["runs"] <= I.MAX_SUBSET_TRIES + 1
