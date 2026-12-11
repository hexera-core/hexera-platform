# Responsibility: Verify fault 5 (11 Dec): a size whose words name a place that was not found ("put 1 mm elements on
# the threads") waits for the click and never becomes the whole mesh's size - in the card's model reading, the rules'
# reading and the plan's requirements (NOTE-48); and a whole-mesh size no machine can mesh ("0.001 mm everywhere") is
# one clear not-possible row with the finest size that can be done, the whole mesh keeping the size it had (NOTE-49).
# Boundaries: pure - a one-body block built here (no customer file); the largest machine's limit is given.
from __future__ import annotations

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.contracts import model_spec as MS
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import promises as PR

LIMIT = 50_000_000          # elements the largest machine holds, for these tests


def block_facts() -> dict:
    """One 42 x 74 x 76 mm solid (the size of the fault's part, built here)."""
    return {"bodies": [{"id": "Part_1", "name": "", "size_mm": [76, 74, 42], "box_mm": [[0, 0, 0], [42, 74, 76]],
                        "thin_axis": "", "thickness_mm": 10, "holes": []}], "neighbours": [], "up": "z"}


def _row(rid, quote, *, kind="model", name="", value=None, status="applied", why=""):
    return {"id": rid, "about": {"kind": kind, "ids": [], "name": name}, "point": quote.capitalize(),
            "weight": "stated", "quote": quote, "status": status, "why": why,
            "set": [{"path": "options.global_size_mm", "value": value}] if value is not None else []}


def _spec(rows):
    rows = MS.brief_rows(rows)
    spec = MS.fold(rows, bodies=["Part_1"])
    spec.update(brief=rows, question="", by="model",
                said=[{"text": r["quote"], "applied_as": r["point"], "status": r["status"], "why": r["why"]}
                      for r in rows if r["status"] != "noted"])
    return spec


THREADS = "put 1 mm elements on the threads"


# NOTE-48: the model's "1 mm globally is the closest available setting" for threads it did not find
def test_a_size_at_a_place_not_found_never_sets_the_whole_mesh():
    rows = BR.placed(MS.brief_rows([_row("B1", THREADS, kind="feature", name="threads", value=1.0,
                                         status="next_best", why="1 mm globally is the closest available setting")]))
    assert rows[0]["set"] == [] and rows[0]["status"] == "next_best" and rows[0]["why"] == BR.CLICK_WHY
    spec = _spec(rows)
    assert not (spec.get("options") or {}).get("global_size_mm")
    got = PR.turn_outcome({"text": THREADS}, spec)
    assert [g["status"] for g in got] == [PR.WAITING]


def test_a_place_with_whole_mesh_words_keeps_its_whole_size():
    rows = BR.placed(MS.brief_rows([_row("B1", "2 mm overall and finer on the flanges", kind="feature",
                                         name="flanges", value=2.0)]))
    assert rows[0]["set"] == [{"path": "options.global_size_mm", "value": 2.0}]


def test_the_plan_never_takes_a_place_size_as_the_whole_mesh():
    spec = _spec([_row("B1", THREADS, kind="feature", name="threads", value=1.0, status="next_best")])
    spec["options"] = {"global_size_mm": 1.0}            # a reading kept before NOTE-48
    got = MR.with_spec(None, {"model_spec": spec}, route="")
    assert ((got or {}).get("requirements") or {}).get("sizes", {}).get("global_mm") is None
    # a whole-mesh row with the same value stands
    spec2 = _spec([_row("B1", THREADS, kind="feature", name="threads", value=1.0, status="next_best"),
                   _row("B2", "1 mm everywhere", value=1.0)])
    spec2["options"] = {"global_size_mm": 1.0}
    assert MR.with_spec(None, {"model_spec": spec2}, route="")["requirements"]["sizes"]["global_mm"] == 1.0


def test_the_rules_reading_waits_for_the_click():
    spec = R.rules_read([{"text": THREADS}], block_facts())
    assert not spec["bodies"].get("Part_1", {}).get("size_mm") and not (spec.get("options") or {})
    assert spec["said"][0]["status"] == "next_best" and "Click" in spec["question"]
    sized = R.rules_read([{"text": "5 mm elements on the part"}], block_facts())
    assert sized["bodies"]["Part_1"]["size_mm"] == 5.0               # the whole part named: the whole part


# NOTE-49: a size no machine can mesh
def test_a_size_no_machine_can_mesh_is_one_not_possible_row():
    why = R.not_meshable(0.001, block_facts(), LIMIT)
    assert why.startswith("not possible: about ") and "the finest we can do here is 0.36 mm" in why
    assert R.not_meshable(0.3, block_facts(), LIMIT) == ""            # past the machine, within reach: the user's
    assert R.not_meshable(2.0, block_facts(), LIMIT) == ""


def test_the_whole_mesh_keeps_the_size_it_had():
    spec = _spec([_row("B1", "use 2 mm on the whole part", value=2.0), _row("B2", "make it 0.001 mm everywhere",
                                                                             value=0.001)])
    assert spec["options"]["global_size_mm"] == 0.001
    out = R.with_meshable_sizes(spec, block_facts(), LIMIT)
    assert out["options"]["global_size_mm"] == 2.0
    b2 = next(r for r in out["brief"] if r["id"] == "B2")
    assert b2["status"] == "not_possible" and b2["set"] == [] and b2["why"].startswith("not possible")
    got = PR.turn_outcome({"text": "make it 0.001 mm everywhere"}, out)
    assert [g["status"] for g in got] == [PR.NOT_PLACED] and "the finest we can do here is" in got[0]["words"]
    assert PR.turn_outcome({"text": "use 2 mm on the whole part"}, out)[0]["status"] == PR.SET


def test_the_rules_reading_says_not_possible_too():
    spec = R.with_meshable_sizes(R.rules_read([{"text": "make it 0.001 mm everywhere"}], block_facts()),
                                 block_facts(), LIMIT)
    assert not (spec.get("options") or {}).get("global_size_mm")
    assert spec["said"][0]["status"] == "not_possible" and "finest" in spec["said"][0]["why"]
