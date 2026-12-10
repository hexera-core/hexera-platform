# Responsibility: Verify NOTE-spec6 in a real browser: what the model read from a brief shows on the "Your model" card as
# rows grouped by what they are about (whole model, general, a feature, the parts, not found yet), the stressed ones
# first in each group and tagged, each showing the user's own words when pointed at; a noted fact marked noted; the
# rows mentioned in passing and our proposed defaults under the one "More" fold; removing a row sends "brief.<id>".
# Three different briefs (a stamped bracket, a welded frame, a sloppy two-line message), each on its own look-alike
# part drawn from its measured boxes.
# Boundaries: the readings come from the stood-in model's answers below - or, with BRIEF_RESULTS set, from the live
# readings the brief lab saved (~/custom_lab/brief_lab); the card's view is the server's own (contracts/model_spec.view).
# Only the network is stood in for.
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest
from conftest import assert_clean
from test_model_card import _box, _card, _check, _open, _shot

pytestmark = pytest.mark.ui

RESULTS = os.environ.get("BRIEF_RESULTS", "")


def _r(kind, ids, point, quote, weight="stated", status="noted", why="", sets=(), name=""):
    return {"about": {"kind": kind, "ids": list(ids), "name": name}, "point": point, "weight": weight, "quote": quote,
            "source": 0, "status": status, "why": why, "set": list(sets)}


STOOD_IN = {
    "frame": [
        _r("part", ["Part_1", "Part_2", "Part_3", "Part_4"], "Square hollow section 40x40x3, S355",
           "square hollow section 40x40x3, S355", status="applied",
           sets=[{"path": f"bodies.Part_{k}.material", "value": "steel"} for k in (1, 2, 3, 4)]),
        _r("feature", ["Part_4"], "W3 is critical: refine to 2 mm there", "W3 is the critical one - check it carefully "
           "and refine there to 2 mm.", weight="stressed", status="next_best", sets=[
               {"path": "bodies.Part_4.size_mm", "value": 2}], why="2 mm over the whole crossbar - no size on a weld "
               "line yet", name="W3"),
        _r("model", [], "Welds modelled as bonded", "Model the welds as bonded.", status="applied", sets=[
            {"path": "connections", "value": [{"kind": "bonded", "between": ["Part_1", "Part_2"]},
                                              {"kind": "bonded", "between": ["Part_1", "Part_3"]},
                                              {"kind": "bonded", "between": ["Part_2", "Part_4"]},
                                              {"kind": "bonded", "between": ["Part_3", "Part_4"]}]}]),
        _r("model", [], "Shell model at the mid-plane", "A shell model at the mid-plane is fine.", status="applied",
           sets=[{"path": f"bodies.Part_{k}.treatment", "value": "shell"} for k in (1, 2, 3, 4)]),
        _r("part", ["Part_4"], "5 kN down at the crossbar centre", "Load case: 5 kN down at the centre of the top "
           "crossbar.", status="not_possible", why="no point force setting yet"),
        _r("part", ["Part_5", "Part_6"], "Leave out the cable clips", "Ignore the small cable clips.", weight="passing",
           status="applied", sets=[{"path": "bodies.Part_5.treatment", "value": "leave_out"},
                                   {"path": "bodies.Part_6.treatment", "value": "leave_out"}]),
        _r("general", [], "A test rig frame", "Test rig frame", weight="passing"),
    ],
    "sloppy": [
        _r("general", [], "Needed as soon as possible", "can u mesh this asap", weight="stressed"),
        _r("part", ["Part_1"], "Aluminium", "alu", status="applied",
           sets=[{"path": "bodies.Part_1.material", "value": "aluminium"}]),
        _r("part", ["Part_1"], "Hex if possible, tets are fine", "want hex if posible but tets fine", status="applied",
           sets=[{"path": "bodies.Part_1.treatment", "value": "solid_hex"}]),
        _r("feature", ["Feature_1"], "Fixed at the bottom holes", "fix the bottom holes", status="applied",
           sets=[{"path": "constraints", "value": [{"kind": "fixed", "at": "bolts_of:Feature_1", "dofs": "123456"}]}]),
        _r("feature", ["Feature_2"], "500 N pull on the top eye", "pull 500N on the top eye", status="not_possible",
           why="no point force setting yet"),
    ],
}


def _bracket():
    from tests.unit.agents.intake.test_brief_reader import BRACKET_ANSWER
    return BRACKET_ANSWER["rows"]


def _spec(case: str) -> dict:
    from tests.unit.agents.intake.brief_cases import CASES

    from meshpipeline.agents.intake import model_spec_reader as R
    if RESULTS and (Path(RESULTS) / f"{case}.json").is_file():
        return json.loads((Path(RESULTS) / f"{case}.json").read_text())["spec"]
    rows = _bracket() if case == "bracket" else STOOD_IN[case]
    c = CASES[case]

    async def ask(_m):
        return json.dumps({"rows": rows, "question": ""})
    return R.read_sync([{"text": c["text"], "source": f"document: {c['file']}" if c.get("file") else ""}],
                       c["facts"], ask_fn=ask)


def _view(case: str) -> dict:
    from tests.unit.agents.intake.brief_cases import CASES

    from meshpipeline.application.model_spec import boxes_of, centres_of
    from meshpipeline.contracts import model_spec as MS
    facts = CASES[case]["facts"]
    spec = MS.clean(_spec(case), bodies=[b["id"] for b in facts["bodies"]])
    v = MS.view(spec, parts=[{"id": b["id"], "name": b["name"]} for b in facts["bodies"]],
                names={b["id"]: b["name"] for b in facts["bodies"]}, centres=centres_of(facts), boxes=boxes_of(facts))
    return json.loads(json.dumps({"status": "ready", **v, "said_anything": MS.said_anything(spec), "by": "model"}))


def _part(case: str) -> np.ndarray:
    from tests.unit.agents.intake.brief_cases import CASES
    tris = []
    for b in CASES[case]["facts"]["bodies"]:
        (x0, y0, z0), (x1, y1, z1) = b["box_mm"]
        tris += _box(x0 / 1000, y0 / 1000, z0 / 1000, x1 / 1000, y1 / 1000, z1 / 1000)
    return np.asarray(tris, dtype=float)


def _open_case(live, sid: str, case: str) -> dict:
    v = _view(case)
    part = _part(case)                              # the look-alike part, from its own boxes
    check = _check()
    check["proposal"].update(part=case, size_mm=[round(float(x), 1) for x in np.ptp(part.reshape(-1, 3), axis=0) * 1000])
    check["fea"]["bodies"] = len(v["bodies"])
    _open(live, sid, v, part=part, check=check)
    return v


def _rows(live, sid: str) -> list[dict]:
    return live.evaluate(f"""[...document.querySelectorAll('#gstage-{sid} .ms-card .ms-req')].map((r) => ({{
      id: r.dataset.row, group: r.closest('.ms-group').querySelector('.ms-gname').textContent,
      more: !!r.closest('details.ms-more'), tag: r.querySelector('.ms-tag').textContent,
      noted: !!r.querySelector('.ms-noted'), quote: (r.querySelector('.ms-quote') || {{}}).textContent || '',
      title: r.title}}))""")


@pytest.mark.parametrize("case", ["bracket", "frame", "sloppy"])
def test_a_briefs_rows_show_grouped_weighed_and_quoted(live, case):
    sid = f"brief{case}"
    v = _open_case(live, sid, case)
    rows = _rows(live, sid)
    brief = [r for r in v["rows"] if r.get("quote")]
    assert brief and len([r for r in rows if r["quote"]]) == len(brief)
    for r in rows:
        if r["quote"]:
            assert r["title"].startswith("“") and r["quote"].startswith("“")   # the user's words, on hover
    # in each group shown first, a stressed row comes before the others
    seen: dict[str, list[str]] = {}
    for r in rows:
        if not r["more"]:
            seen.setdefault(r["group"], []).append(r["tag"])
    for tags in seen.values():
        if "stressed" in tags:
            assert tags[0] == "stressed", tags
    # rows said in passing go under More; noted facts say so
    passing = [r for r in v["rows"] if r.get("weight") == "passing"]
    assert all(r["more"] for r in rows if r["tag"] == "in passing") and len(
        [r for r in rows if r["tag"] == "in passing"]) == len(passing)
    noted = {r["id"] for r in v["rows"] if r["status"] == "noted"}
    assert {r["id"] for r in rows if r["noted"]} == noted
    # one row shows its words, for the picture
    first = next(r for r in v["rows"] if r.get("quote"))
    stressed = next((r for r in v["rows"] if r.get("weight") == "stressed"), first)
    row = f"#gstage-{sid} .ms-req[data-row=\"{stressed['id']}\"]"
    live.evaluate(f"""document.querySelector('{row}').classList.add('lit')""")
    assert live.evaluate(f"""!!document.querySelector('{row} .ms-quote').offsetParent""")
    _shot(live, f"general/{case}.png")
    # removing a row sends its brief id
    live.evaluate(f"""document.querySelector('#gstage-{sid} .ms-req[data-row="{first['id']}"] .ms-x').click()""")
    live.wait_for("window.__edits.length === 1", timeout=10, what="the removal")
    assert live.evaluate("window.__edits[0]")[0]["path"] == f"brief.{first['brief']}"
    card = _card(live, sid)
    assert card["visible"]
    assert_clean(live, f"the {case} brief's card")
