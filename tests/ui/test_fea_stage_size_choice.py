# Responsibility: Verify PLAN-fea-22's size choice on an FEA part's stage, read-only (INFO-ONLY, 17 Dec): while the check
# sizes the mesh the panel says so and the part still goes on by itself; once sized with a choice, the recommended mesh
# is shown with its size, machine, time and shortfalls, and the other is one line to ask for in the chat - no radio;
# the part goes on with no pick of the panel's (the server keeps the recommended one); with nothing to choose, only the
# size.
# Boundaries: the skin is built through the worker's own code from a tube made here; the FEA view is the server's own
# (application/fea_check.plan_view) over a plan record written here. Only the network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_geometry_stage_open_ends import R_IN, R_OUT, _open, _skin, _tube

pytestmark = pytest.mark.ui

FULL = {"elements": 5_400_000, "standard": False, "memory_gib": 64, "minutes": 82, "usual_minutes": 40}
QUICKER = {"elements": 3_380_000, "standard": True, "minutes": 52, "usual_minutes": 25, "short_zones": 19,
           "short": ["19 rounds kept for their shape, coarsened"], "short_kinds": ["round"]}


def _check(plan_fact: dict) -> dict:
    from meshpipeline.application import fea_check

    plan = fea_check.plan_view({fea_check.PLAN_FACT_KEY: plan_fact})
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "proposal": {
        "part": "extrusion", "input_kind": "body-surface", "size_mm": [150.0, 10.0, 10.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 1, "clean": True,
                "clean_summary": "watertight", "single_part_only": "", "can_proceed": True,
                "measure": {"measured": True, "basis": "cad", "thickness_min_mm": 0.25, "thickness_face": "Face_1",
                            "hot_spots": [], "counts": {}, "more": 0, "summary": "", "notes": []},
                **({"plan": plan} if plan else {})}}


def _plan(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const box = root.querySelector('.fea-plan');
      return {{box: !!box, text: box ? box.textContent.replace(/\\s+/g, ' ').trim() : '',
               radios: root.querySelectorAll('.fea-panel input, .fea-panel select').length,
               rec: [...root.querySelectorAll('.fea-plan .fea-plan-rec')].map((r) => r.previousElementSibling.textContent),
               alt: (root.querySelector('.fea-plan-alt') || {{}}).textContent || '',
               short: [...root.querySelectorAll('.fea-plan-short li')].map((li) => li.textContent.trim())}};
    }})()""")


def _line(p: dict) -> str:
    """The size line under the panel's "Mesh size" label, all of it."""
    assert p["text"].startswith("Mesh size"), p["text"]
    return p["text"].removeprefix("Mesh size").strip()


def test_the_quicker_mesh_is_shown_recommended_and_the_other_is_for_the_chat(live):
    sid = "feasize"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check({
        "sized": True, "choice": True, "recommended": "quicker", "full": FULL, "quicker": QUICKER,
        "why": "The quicker mesh coarsens only rounds kept for their shape."}), go=True)
    p = _plan(live, sid)
    assert p["box"] and p["radios"] == 0, p
    assert len(p["rec"]) == 1 and "Full" not in p["rec"][0], p
    assert "3.4 million elements" in p["text"] and "the standard machine" in p["text"]
    assert "19 zones made coarser" in p["text"] and "A retry can take longer." in p["text"]
    assert p["short"] == ["19 rounds kept for their shape, coarsened"]
    # the full-rules mesh is there to ask for in the chat, with its size and machine
    assert p["alt"].startswith("Also possible:") and p["alt"].endswith("Say so in the chat to use it."), p
    assert "5.4 million elements" in p["alt"] and "a 64 GiB machine" in p["alt"], p
    # it goes on by itself with no pick of the panel's: the server keeps the recommended mesh
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the part to go on by itself")
    assert "fea_plan" not in live.evaluate(f"window.__confirmed['{sid}']")
    assert_clean(live, "an FEA part's size choice")


def test_while_sizing_the_panel_says_so_and_the_part_still_goes_on(live):
    # every screen goes on by itself now (17 Dec, one panel): a part still being sized goes on at once, with no pick
    sid = "feasizinggo"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check({"sizing": True}), go=True)
    live.wait_for(f"window.__confirmed['{sid}']", timeout=30, what="the part to go on while it is sized")
    assert "fea_plan" not in live.evaluate(f"window.__confirmed['{sid}']")
    # WORD-tmp2: the "Sizing..." line never outlives the step it names: once confirmed it says what the run does,
    # and a later poll that still reads "sizing" (the stage told the confirmed check) does not draw it back
    live.wait_for(f"!document.querySelector('#gstage-{sid} .fea-plan').textContent.includes('Sizing')", timeout=30,
                  what="the sizing line to settle")
    assert _line(_plan(live, sid)) == "The run sizes the mesh when it starts: the sizes you set, and our rules for the rest."
    check = _check({"sizing": True})
    live.evaluate(f"window.__stages['{sid}'].update({{...{json.dumps(check)}, confirmed: {{unit: 'mm'}}}})")
    assert "Sizing" not in _plan(live, sid)["text"]
    assert live.evaluate(f"window.__stages['{sid}'].awaitsPlan()") is False
    assert_clean(live, "an FEA part being sized")


def test_a_reload_after_it_went_on_never_shows_sizing_for_good(live):
    sid = "feasizedreload"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), {**_check({"sizing": True}), "confirmed": {"unit": "mm"}})
    # the page is reopened on a check answered while the mesh was still being sized: the composer tells the stage the
    # confirmed check, and the line says what the run does
    live.evaluate(f"window.__stages['{sid}'].update({{...{json.dumps(_check({'sizing': True}))}, confirmed: {{unit: 'mm'}}}})")
    p = _plan(live, sid)
    assert "Sizing" not in p["text"], p["text"]
    assert _line(p) == "The run sizes the mesh when it starts: the sizes you set, and our rules for the rest."
    assert_clean(live, "an FEA part reloaded after it went on")


def test_nothing_to_choose_shows_the_size_only(live):
    sid = "feafits"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _check({
        "sized": True, "choice": False, "recommended": "full", "why": "",
        "full": {"elements": 180_000, "standard": True, "minutes": 6, "usual_minutes": 3}}))
    p = _plan(live, sid)
    assert p["box"] and p["radios"] == 0
    # ONE PLAIN LINE (s06, 3 Dec): the count and the time - no machine named when it is the standard one, no note
    # under it, no "A retry can take longer." said twice
    assert _line(p) == "About 180,000 elements, usually about 3 minutes, up to 6 minutes.", p["text"]
    assert_clean(live, "an FEA part with nothing to choose")


def test_a_shells_size_is_the_shell_plans_count_and_follows_a_typed_size(live):
    """SHSTAGE-n (card size): a part meshed as a shell shows the shell plan's count, never the solid's, and the count at the
    user's size once a size is typed (the server counts again)."""
    from meshpipeline.application import shell_check

    sid = "feashellsize"
    check = _check({"sized": True, "choice": False, "recommended": "full", "why": "",
                    "full": {"elements": 132_103, "standard": True, "minutes": 2}})
    shell_view = {"mesh_as": "shell", "state": shell_check.READY, "said": "shell", "plan": {"elements": 548}}
    check["fea"] = shell_check.with_shell_card(check["fea"], shell_view, requirements={})
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), check)
    p = _plan(live, sid)
    assert _line(p) == "About 548 elements.", p["text"]
    # the user typed 3 mm: the server counts again and the line says the new count at their size
    typed = _check({"sized": True, "choice": False, "recommended": "full", "why": "",
                    "full": {"elements": 132_103, "standard": True, "minutes": 2}})
    typed["fea"] = dict(typed["fea"], plan=shell_check.card_plan(
        shell_view, {"elements": 2114, "size_mm": 3.0, "user_size": True}))
    _open(live, sid + "3", _skin(_tube(R_OUT, R_IN)), typed)
    assert _line(_plan(live, sid + "3")) == "About 2,114 elements, at your 3 mm size."
    assert_clean(live, "a shell part's size")
