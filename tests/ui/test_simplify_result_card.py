# Responsibility: Verify the job's CAD simplification card in a real browser: drawn only for a run that asked, the
# removed features and the estimate against the limit for one that was simplified, the plain reason for one that was
# not, once per job however often the page re-draws, and never the pipeline's internal words.
# Boundaries: the console's own modules in the page, fed the job API's `simplification` section as
# pipeline/simplify_result.section builds it. It reads the DOM, never pixels.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

from meshpipeline.pipeline.simplify_result import section

pytestmark = pytest.mark.ui

SIMPLIFIED = section({"simplify_requested": True, "simplify_attempt": {
    "attempted": True, "outcome": "simplified",
    "operations": [{"feature": "hole0", "kind": "hole", "status": "kept", "estimate": -0.0002},
                   {"feature": "blend3", "kind": "blend", "status": "kept", "estimate": -0.00005},
                   {"feature": "blend4", "kind": "blend", "status": "rejected", "estimate": -0.004}],
    "verification": {"budget": 0.001, "estimated_change": -0.00025}, "t0": {"volume_change": 0.001}}})
DECLINED = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                     "reason": "refused: ledger over budget"}})
CHECKED = section({"simplify_requested": True, "simplify_attempt": {
    "attempted": False, "outcome": "refused", "reason": "refused: ledger over budget",
    "detail": {"measurements": {"budget": 0.001, "operations": [
        {"feature": "hole4", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02376},
        {"feature": "hole6", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02368},
        {"feature": "blend8", "status": "skipped", "reason": "near_boundary_condition"}]}}}})
NOT_ASKED = section({"simplify_attempt": {"attempted": False, "outcome": "not_requested"}})


FILES = [{"id": "a1", "type": "mesh_bundle", "label": "Everything", "size": 9999, "url": "/d/mesh"},
         {"id": "a2", "type": "simplified_cad", "label": "Simplified geometry (.step)", "size": 20480, "url": "/d/simp"}]


def _draw(live, sections: dict, files: list | None = None) -> dict:
    return live.evaluate(f"""(async () => {{
      const {{ openSimplificationCard }} = await import('/static/js/render/simplify_result.js');
      const {{ terminalResult }} = await import('/static/js/realtime/stream.js');
      const out = {{}};
      for (const [job, s] of Object.entries({json.dumps(sections)})) {{
        const anchor = document.createElement('div'); document.body.appendChild(anchor);
        const data = terminalResult({{status: 'succeeded', simplification: s,
                                      artifacts: {json.dumps(files or [])}.map((f) => ({{id: f.id, artifact_type: f.type,
                                        label: f.label, size_bytes: f.size, download_url: f.url}}))}}, '');
        openSimplificationCard(job, anchor, data.simplification, data.files);
        openSimplificationCard(job, anchor, data.simplification, data.files);   // a re-draw must not stack a second card
        const cards = document.querySelectorAll('#simplify-' + job);
        const card = cards[0];
        out[job] = {{n: cards.length, mapped: data.simplification !== null,
                     text: card ? card.textContent.replace(/\\s+/g, ' ').trim() : '',
                     rows: card ? [...card.querySelectorAll('.sr-row')].map((r) => r.textContent.trim()) : [],
                     dl: card ? [...card.querySelectorAll('a.sr-dl')].map((a) => [a.textContent.replace(/\\s+/g, ' ').trim(),
                                                                     a.getAttribute('href'), a.dataset.artifactId]) : []}};
      }}
      return out;
    }})()""")


def test_a_simplified_run_shows_what_was_removed_and_the_estimate_against_the_limit(live):
    out = _draw(live, {"jsimp": SIMPLIFIED})["jsimp"]
    assert out["n"] == 1
    assert "Simplified for a faster solve" in out["text"]
    assert "Removed 1 hole and 1 fillet" in out["text"]
    assert "Estimated stiffness change 0.025% of a 0.10% limit" in out["text"]
    assert out["rows"] == ["hole 1 0.020%", "fillet 1 0.005%"]       # never the recogniser's ids
    assert "blend4" not in out["text"]                # rejected, so not removed
    assert_clean(live, "a simplified run's card")


def test_a_choice_that_could_not_be_read_gets_its_card(live):
    # not "asked" - whether the box was ticked is not known - but said, never a ticked run with no card
    unread = section({"simplify_requested": False, "simplify_faces": {"choice_unread": True}})
    out = _draw(live, {"junread": unread})["junread"]
    assert out["n"] == 1 and out["mapped"] and "could not be read" in out["text"]
    assert _draw(live, {"jnot": NOT_ASKED})["jnot"]["n"] == 0
    assert_clean(live, "an unread choice's card")


def test_a_run_that_asked_and_was_not_simplified_says_why_in_plain_words(live):
    out = _draw(live, {"jdecl": DECLINED})["jdecl"]
    assert out["n"] == 1 and "could not be removed safely" in out["text"]
    assert "ledger" not in out["text"] and "refused" not in out["text"]


def test_a_refusal_lists_what_was_checked_and_by_how_much(live):
    out = _draw(live, {"jchk": CHECKED})["jchk"]
    assert out["n"] == 1
    assert "removing any of them would change stiffness by at least 2.37% (limit 0.10%)" in out["text"]
    assert "1 other feature sits where the check holds or loads the part" in out["text"]
    assert "2 checked" in out["text"]
    assert out["rows"] == ["hole 1 2.376%", "hole 2 2.368%"]
    assert "cut_mismatch" not in out["text"] and "near_boundary" not in out["text"]
    assert_clean(live, "a refused run's card")


def test_a_run_that_did_not_ask_draws_no_card(live):
    out = _draw(live, {"jnone": NOT_ASKED})["jnone"]
    assert out["mapped"] is False and out["n"] == 0


def test_the_simplified_step_is_offered_on_the_card_when_it_was_delivered(live):
    out = _draw(live, {"jdl": SIMPLIFIED}, FILES)["jdl"]
    assert out["dl"] == [["Simplified STEP20.0 KB", "/d/simp", "a2"]]   # name and size are two spans, as in the repair panel
    none = _draw(live, {"jnodl": SIMPLIFIED})["jnodl"]
    assert none["dl"] == []
    declined = _draw(live, {"jdecldl": DECLINED}, FILES)["jdecldl"]
    assert declined["dl"] == []                       # nothing simplified, so nothing to offer


def test_a_run_with_nothing_to_say_draws_no_card_and_never_claims_it_was_meshed(live):
    # a dispute's re-review: the section says nothing, so no "meshed as uploaded" fallback is drawn
    silent = _draw(live, {"jsilent": {"asked": True, "ran": False, "outcome": "not_reached", "said": ""}})["jsilent"]
    assert silent["n"] == 0
    stopped = {"asked": True, "ran": False, "outcome": "not_reached",
               "said": "Not simplified: the run stopped before simplification."}
    out = _draw(live, {"jstop": stopped})["jstop"]
    assert out["n"] == 1 and "stopped before simplification" in out["text"] and "meshed" not in out["text"]


def test_a_change_that_rounds_to_nothing_is_said_as_the_sentence_says_it(live):
    # the sentence says "less than 0.001%" (simplify_result._amount): the meter and the rows say the same, never 0.000%
    tiny = section({"simplify_requested": True, "simplify_attempt": {
        "attempted": True, "outcome": "simplified",
        "operations": [{"feature": "blend3", "kind": "blend", "status": "kept", "estimate": -0.000002}],
        "verification": {"budget": 0.001, "estimated_change": -0.000002}, "t0": {"volume_change": 0.0}}})
    out = _draw(live, {"jtiny": tiny})["jtiny"]
    assert "less than 0.001%" in tiny["said"]
    assert "Estimated stiffness change less than 0.001% of a 0.10% limit" in out["text"]
    assert out["rows"] == ["fillet 1 less than 0.001%"]
    assert "0.000%" not in out["text"]
    assert_clean(live, "a tiny change's card")


def test_a_small_limit_is_shown_to_the_decimals_it_needs(live):
    # a 0.002% limit shown "0.00%" beside a 0.001% estimate reads as a run that broke its own limit
    small = section({"simplify_requested": True, "simplify_attempt": {
        "attempted": True, "outcome": "simplified",
        "operations": [{"feature": "blend3", "kind": "blend", "status": "kept", "estimate": 0.00001}],
        "verification": {"budget": 0.00002, "estimated_change": 0.00001}, "t0": {"volume_change": 0.0}}})
    out = _draw(live, {"jsmall": small})["jsmall"]
    assert "of a 0.002% limit" in out["text"] and "0.00%" not in out["text"]
    assert_clean(live, "a small limit's card")
