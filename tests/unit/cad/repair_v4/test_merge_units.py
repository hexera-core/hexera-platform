"""merge_sliver's removal order (`ops.quality._merge_units`): several slivers go ONE AT A TIME, never in one
defeaturing call (dev 7f07861fcd0f: six chamfer strips merged alone in 2-5 s each, all six in one call never
returned). Pure: the OCCT helpers are replaced by fakes over sets of face names."""

from __future__ import annotations

from typing import Any

import pytest

from meshpipeline.cad.repair_v4.ops import quality as Q


class _History:
    def __init__(self, removed: set[str]) -> None:
        self.removed = set(removed)

    def Merge(self, other: _History) -> None:  # noqa: N802 - the OCCT name
        self.removed |= other.removed


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []

    def defeatured(shape: frozenset, faces: list[str]) -> tuple[Any, Any]:
        seen.append(sorted(faces))
        return shape - set(faces), _History(set(faces))

    monkeypatch.setattr(Q, "_defeatured", defeatured)
    monkeypatch.setattr(Q, "_settled", lambda old, new, history: (new, history))
    monkeypatch.setattr(Q, "_left", lambda shape, faces: any(f in shape for f in faces))
    monkeypatch.setattr(Q, "_now", lambda history, face: None if history and face in history.removed else face)
    return seen


def test_several_slivers_are_removed_one_at_a_time(calls: list[list[str]]) -> None:
    old = frozenset({"A", "B", "C", "D"})
    new, history, left = Q._merge_units(old, [["A"], ["B"], ["C"]])
    assert calls == [["A"], ["B"], ["C"]]                 # no call with all three
    assert new == frozenset({"D"}) and history.removed == {"A", "B", "C"} and left == []


def test_one_sliver_is_still_one_call(calls: list[list[str]]) -> None:
    new, _history, left = Q._merge_units(frozenset({"A", "D"}), [["A"]])
    assert calls == [["A"]] and new == frozenset({"D"}) and left == []
    assert Q.BATCH_MAX_UNITS == 1
