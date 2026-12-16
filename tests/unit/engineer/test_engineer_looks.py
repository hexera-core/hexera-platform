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
