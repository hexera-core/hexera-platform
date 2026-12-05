"""INT-tmp45: the one-click way forward every run-ending place of the hex core's internal run (and a delivery flagged
for its fluid region) carries - the product build's own click record {"label", "send"}, carried in one plain sentence
as 'reply "<send>"' so the product build's final_result.next_step_of draws the button from the run's one offer.
Synthetic records only."""
from __future__ import annotations

import re

import pytest

from meshpipeline.contracts import one_click as OC
from meshpipeline.engines.bodyfit import internal as I
from meshpipeline.engines.bodyfit import leak_close as LC
from meshpipeline.engines.bodyfit import region_sanity as RS

#: the product build's reading of a run's one offer (application/final_result._REPLY_PHRASE and next_step_of's button,
#: copied word for word): the button a way's sentence must give
_REPLY_PHRASE = re.compile(r"[Rr]eply\s+[\"“]([^\"”]{2,80})[\"”]")


def _product_button(text: str) -> dict | None:
    found = _REPLY_PHRASE.search(text)
    if not found:
        return None
    said = " ".join(found.group(1).split())
    return {"label": said[:1].upper() + said[1:], "send": said}


EVERY_WAY = {**{f"internal:{k}": v for k, v in I.STOP_WAYS.items()}, "leak": LC.LEAK_WAY, "region": RS.REGION_WAY}


def test_the_click_is_the_product_builds_button() -> None:
    assert OC.click("mark the openings again") == {"label": "Mark the openings again",
                                                   "send": "mark the openings again"}
    assert OC.click("  mark   the openings again ") == OC.click("mark the openings again")
    assert RS.REMARK_CHOICE == OC.click(OC.REMARK_SEND)


@pytest.mark.parametrize("name", sorted(EVERY_WAY))
def test_every_way_is_one_plain_sentence_whose_button_is_its_click(name: str) -> None:
    way = EVERY_WAY[name]
    words = way["words"]
    assert _product_button(words) == way["choices"][0]               # next_step_of draws exactly this click
    assert len(way["choices"]) == 1 and way["choices"][0]["send"] in OC.SENDS
    assert words[:1].isupper() and words.endswith(".") and words.count(". ") == 0 and "\n" not in words
    # plain words: no tool names, no internal ids, no file or record names
    assert not re.search(r"INT-|INS-|tmp\d|hex core|bodyfit|snappy|cfMesh|gmsh|OCC|_|\.json|\.stl", words, re.I)
    assert OC.way_of(way) == way and OC.way_of({OC.WAY_KEY: way}) == way


def test_the_sentence_builder() -> None:
    assert OC.sentence("and I will do it") == 'Reply "mark the openings again" and I will do it.'
    assert OC.sentence("and I will do it.", before="If it is wrong,") == \
        'If it is wrong, reply "mark the openings again" and I will do it.'


def test_a_way_the_intake_does_not_answer_is_never_taken() -> None:
    assert OC.way_of({"words": 'Reply "close it" and I will.', "choices": [OC.click("close it")]}) is None
    assert OC.way_of({"words": "Mark the openings again.", "choices": [OC.click(OC.REMARK_SEND)]}) is None  # no reply
    two = {"words": 'Reply "mark the openings again".', "choices": [OC.click(OC.REMARK_SEND)] * 2}
    assert OC.way_of(two) is None
    assert OC.way_of(None) is None and OC.way_of({}) is None
    assert OC.offer_of({}) is None


def test_the_offer_is_the_ladders_record_with_the_way_as_its_text() -> None:
    way = I.STOP_WAYS["part_closed"]
    got = OC.offer_of(way)
    assert got == {"kind": "way_forward", "engine": "", "same_contract": False, "changes": [],
                   "reply": "mark the openings again", "text": way["words"], "rule": "INT-tmp45"}
    assert OC.offer_of(way, optional=True)["optional"] is True          # type: ignore[index]


def test_answered_send_reads_the_click_and_the_same_words_typed() -> None:
    for said in ("mark the openings again", "Mark the openings again", " Mark  the openings again. ",
                 "MARK THE OPENINGS AGAIN!"):
        assert OC.answered_send(said) == OC.REMARK_SEND
    for said in ("", "mark the openings", "please mark the openings again", "close it", "use it as an opening"):
        assert OC.answered_send(said) == ""


def test_a_staging_stop_records_its_way_and_the_ladder_offers_it_first(tmp_path) -> None:
    from meshpipeline.cad.internal_surface import record_staging_stop
    from meshpipeline.engines.preflight import read_refusal
    from meshpipeline.pipeline import engine_fallback as EF
    way = I.STOP_WAYS["into_nothing"]
    record_staging_stop(tmp_path, "hex core", "the opening outlet opens into nothing a mesh can fill", way=way)
    ref = read_refusal(tmp_path)
    assert ref is not None and ref.facts["way_forward"] == way and ref.facts["deterministic"] is True
    record_staging_stop(tmp_path, "hex core", "the same stop", way={"words": "no click", "choices": []})
    assert "way_forward" not in read_refusal(tmp_path).facts         # type: ignore[union-attr]
    record_staging_stop(tmp_path, "hex core", "the same stop")
    assert "way_forward" not in read_refusal(tmp_path).facts         # type: ignore[union-attr]
    state = {"engine": "bodyfit", "executor_success": False, "executor_failed_gate": ref.gate,
             "executor_failure_cause": ref.cause, "executor_failure_facts": dict(ref.facts)}
    assert EF.stop_way_offer(state) == OC.offer_of(way)
    offer = EF.offer(state, {"attempts": []})
    assert offer is not None and offer["kind"] == "way_forward" and offer["text"] == way["words"]
    assert _product_button(offer["text"]) == way["choices"][0]
    plain = {**state, "executor_failure_facts": {k: v for k, v in ref.facts.items() if k != "way_forward"}}
    assert EF.stop_way_offer(plain) is None


def test_a_delivered_mesh_with_no_region_problem_offers_nothing_new() -> None:
    from meshpipeline.pipeline import engine_fallback as EF
    assert EF.region_way_offer({"mesh_manifest": {"quality": {}}}) is None
    assert EF.region_way_offer({}) is None
    q = {"region_way": RS.REGION_WAY}
    assert EF.region_way_offer({"mesh_manifest": {"quality": q}}) == OC.offer_of(RS.REGION_WAY, optional=True)
