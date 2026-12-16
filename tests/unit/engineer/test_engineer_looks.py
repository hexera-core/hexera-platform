# Responsibility: The engineer and the checker each look at a built mesh before judging it, with views they choose from the bad spots the build lists (Areen, 16 Dec: nothing is a fixed shot list; whole views of a real mesh are mostly grey, close-ups count).
# Boundaries: a real gmsh build of a synthetic plate with holes; the models are recorded replies.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.checker, meshpipeline.engineer.picture_set.
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402
from tests.unit.engineer.recorded import QUALITY, decide, locked_ids, result, session, user  # noqa: E402

from meshpipeline.engineer.ports import Recorded, reply  # noqa: E402


def _engineer():
    def look_at_spots(messages):
        got = result(messages, "build")
        assert got["spots"] and all(s["id"].startswith("S") for s in got["spots"])     # the build lists its spots
        assert "look_views" in got["next"]
        return reply(("look_views", {"show": [got["spots"][0]["id"], "F1",
                                              {"why": "a hole rim", "at_mm": [20, 20, 2], "radius_mm": 6},
                                              "iso"]}))
    return Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 2.0, "sources": {"size_mm": user("2 mm")}}),
              ("state_plan", {"message": "2 mm everywhere.", "acceptance": [
                  {"id": "A1", "says": "about 2 mm", "kind": "asked", "measure": {"what": "element_size",
                                                                                    "where": ["all"]},
                   "target": 2.0, "tolerance_pct": 40}, *QUALITY]}),
              ("build", {})),
        reply(decide("deliver")),                 # refused: not looked at yet
        look_at_spots,
        reply(decide("deliver")),
        reply(("report", {"message": "Done: 2 mm."})),
    ])


class _LookingChecker(Recorded):
    """A checker that looks at the first spot and a whole view, then passes every line."""

    def __init__(self):
        super().__init__([])
        self.looked = None

    async def __call__(self, messages, tools):
        names = [t["function"]["name"] for t in tools]
        self.requests.append(([dict(m) for m in messages], names))
        last = messages[-1]["content"]
        if not isinstance(last, list) or not any(p.get("type") == "image_url" for p in last):
            assert "look_views" in names
            return reply(("look_views", {"show": ["S1", "opposite"]}))
        self.looked = True                                                     # it got its own pictures
        return reply(("verdict", {"lines": [{"id": i, "pass": True, "measured": "ok"}
                                            for i in locked_ids(messages)], "summary": "all met"}))


def test_a_mesh_is_looked_at_with_chosen_views_before_the_engineer_or_the_checker_judges_it(tmp_path):
    cad = SP.plate_with_holes(tmp_path)
    chk = _LookingChecker()
    eng = _engineer()
    s = session(tmp_path, cad, eng, chk)
    out = asyncio.run(s.turn("Mesh it at 2 mm."))
    assert out.delivered
    told = [str(m.get("content")) for msgs, _t in eng.requests for m in msgs if m.get("role") == "tool"]
    assert any("look at b1 first" in t for t in told), "deciding before looking is refused once"
    pics = sorted(p.name for p in (s.dir / "pictures").glob("*.png"))
    assert any(n.endswith("_4.png") and "review" not in n for n in pics), pics   # the engineer's 4 chosen views
    assert any("_review_1" in n for n in pics), pics                       # the checker's own look was drawn
    assert chk.looked


class _ManyLooks(Recorded):
    """A checker that takes four different looks, then asks for the second one again (a stall)."""

    SHOWS = [["S1"], ["S2", "iso"], ["F1"], [{"at_mm": [0, 0, 0], "radius_mm": 3}], ["iso", "S2"]]

    def __init__(self):
        super().__init__([])
        self.tools_seen: list[list[str]] = []

    async def __call__(self, messages, tools):
        names = [t["function"]["name"] for t in tools]
        self.tools_seen.append(names)
        k = len(self.tools_seen) - 1
        if k < len(self.SHOWS) and "look_views" in names:
            return reply(("look_views", {"show": self.SHOWS[k]}))
        return reply(("verdict", {"lines": [{"id": "A1", "pass": True, "measured": "ok"}], "summary": "met"}))


def test_the_checker_looks_as_often_as_it_needs_and_stops_on_a_repeated_look():
    # Areen, 16 Dec: no artificial cap on looks - the review stops on a stall (the same look again), with only a
    # high safety net behind it
    from meshpipeline.engineer import checker as CHK
    drawn: list = []

    def look(show):
        drawn.append(show)
        return ["data:image/png;base64,AAAA"], {"views": [str(v) for v in show]}

    port = _ManyLooks()
    line = {"id": "A1", "says": "about 2 mm", "kind": "asked", "target": 2.0, "tolerance_pct": 40,
            "measure": {"what": "element_size", "where": ["all"]}}
    got = asyncio.run(CHK.judge(port, review={}, lines=[line], measured={}, look=look))
    assert len(drawn) == 4                        # four different looks, more than the old cap of 2
    assert got["by"] == "checker" and got["verdicts"] == {"A1": True}
    assert "look_views" not in port.tools_seen[-1]   # the repeat stalled it: verdict next, no more looks
    assert CHK.LOOKS >= 10


def test_rebuild_and_sendback_counts_are_only_a_high_safety_net():
    from meshpipeline.engineer.session import STUCK_STOP, Caps
    assert Caps().rebuilds >= 10 and Caps().checker_sendbacks >= 10 and STUCK_STOP == 2


def test_every_picture_carries_its_own_scale_strip_and_the_bad_element_is_drawn():
    # Areen, 16 Dec: each tile has its own colour scale, so each says its two end sizes; the offending element is
    # drawn itself (magenta, its neighbour across a jump orange), not only a small cross
    import numpy as np

    from meshpipeline.engineer import pictures as PIC
    img = np.full((540, 720, 3), 250, np.uint8)
    PIC.scale_strip(img, 0.11, 0.23)
    strip = img[540 - PIC.STRIP_H - 12 - 9 * PIC.STRIP_TEXT - 6:, :PIC.STRIP_W + 20]
    assert (strip != 250).any() and len(np.unique(strip.reshape(-1, 3), axis=0)) > 20
    from meshpipeline.engineer.scene import view_basis
    basis = {**view_basis({"eye": [0, 0, 10], "target": [0, 0, 0], "up": [0, 1, 0]}, [-1, -1, -1, 1, 1, 1]),
             "source": "test"}
    X = np.array([[-1, -1, 0], [1, -1, 0], [0, 1, 0]], float)
    cv = PIC.Canvas(basis, X, 320, 240)
    cv.triangles(X, np.array([[0, 1, 2]]), np.array([[120, 190, 110]], float), np.array([1]))
    said = PIC._outline_elements(cv, X, np.array([[0, 1, 2]]), [
        {"at_mm": [0, 0, 0.1], "size_mm": 0.5, "corners_mm": [[0, 0, 0.3], [0.4, 0, 0.3], [0, 0.4, 0.3], [0, 0, 0.6]]}],
        0.01)
    assert "magenta" in said[0]
    assert (np.all(cv.img == PIC.ELEMENT_OUTLINE[0], axis=-1)).sum() > 20


def test_a_label_is_never_put_under_the_scale_strip():
    import numpy as np

    from meshpipeline.engineer import pictures as PIC
    from meshpipeline.engineer.scene import view_basis
    basis = {**view_basis({"eye": [0, 0, 10], "target": [0, 0, 0], "up": [0, 1, 0]}, [-1, -1, -1, 1, 1, 1]),
             "source": "test"}
    cv = PIC.Canvas(basis, np.array([[-1, -1, 0], [1, 1, 0]], float), 720, 540)
    PIC.scale_strip(cv.img, 0.1, 0.2)
    under = cv.img.copy()
    cv.text("E44", 40, 530)                       # asked right on the strip's corner
    x0, y0, x1, y1 = PIC.strip_box(540, 720)
    assert np.array_equal(cv.img[y0:y1, x0:x1], under[y0:y1, x0:x1])     # the strip is untouched
    assert (cv.img[:y0] != under[:y0]).any()                               # the label went just above it
