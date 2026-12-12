# Responsibility: Verify PLAN-fea-46 in the chat - a yes in words to an offer to mesh over small features is kept as the
# same ask the stage's button sends (the offer's faces, its words answered), only when the intake model reads the words
# as taking that offer; code asks nothing when no offer stands or nothing is about one; a question, a no or a failure
# takes none. And the chat is given the offers as facts, in the stage's words.
# Boundaries: the model is stood in for; the notes path's own binding (engines/mesh_requirements.bind_picks) is real.
from __future__ import annotations

import asyncio
import json
import uuid

from meshpipeline.agents.intake import offer_yes as OY

ASK = "Mesh these 2 fillets at 4 mm, the size around them"
OFFERS = [{"id": "o1", "kind": "fillet", "count": 2, "words": "2 fillets under {mm:1}", "ask": ASK,
           "faces": ["Face_3", "Face_11"], "saving_pct": 44, "taken": ""},
          {"id": "o2", "kind": "hole", "count": 2, "words": "2 holes under {mm:10}",
           "ask": "Mesh these 2 holes at 5 mm, the size around them", "faces": ["Face_13", "Face_14"],
           "saving_pct": 29, "taken": ""}]
SAID = "The 2 fillets under 1 mm cost about 44% of the elements; I can mesh them at the size around them."


def test_code_asks_nothing_when_no_offer_stands_or_nothing_is_about_one():
    assert not OY.worth_asking("yes, coarsen the small fillets", SAID, [])
    assert OY.worth_asking("yes, coarsen the small fillets", "", OFFERS)            # names a kind, coarsening
    assert OY.worth_asking("sure, do that", SAID, OFFERS)                            # our last line said one
    assert not OY.worth_asking("make the bore finer", "Here is the plan.", OFFERS)
    assert not OY.worth_asking("coarsen the ribs", "Here is the plan.", OFFERS)      # no offer is of ribs


def test_the_model_names_one_offer_or_none():
    assert OY.pick("1", OFFERS) is OFFERS[0] and OY.pick(" 2 ", OFFERS) is OFFERS[1]
    for answer in ("none", "3", "1 or 2", "", "offer 1"):
        assert OY.pick(answer, OFFERS) is None, answer
    msgs = OY.messages_for("yes, coarsen the small fillets", SAID, OFFERS)
    body = json.loads(msgs[1]["content"])
    assert body["offers"][0] == {"number": 1, "features": "2 fillets under 1 mm", "saving_percent": 44}
    assert "nothing is removed" in msgs[0]["content"]


def test_a_yes_takes_the_offer_and_a_failure_or_a_question_takes_none():
    async def says(answer):
        async def ask(messages, *, job_id, user_id):
            return answer
        return await OY.taken("yes, coarsen the small fillets", SAID, "s1", offers=OFFERS, ask=ask)

    async def fails(messages, *, job_id, user_id):
        raise RuntimeError("down")

    assert asyncio.run(says("1")) is OFFERS[0]
    assert asyncio.run(says("none")) is None
    assert asyncio.run(OY.taken("yes", SAID, "s1", offers=OFFERS, ask=fails)) is None
    # nothing about an offer: the model is not asked at all
    asked = []

    async def ask(messages, *, job_id, user_id):
        asked.append(1)
        return "1"
    assert asyncio.run(OY.taken("2 mm overall please", "Here is the plan.", "s1", offers=OFFERS, ask=ask)) is None
    assert not asked


class _Repo:
    def __init__(self):
        self.notes = []

    async def set_user_notes(self, db, session_id, notes):
        self.notes.extend(notes)


def test_the_kept_note_is_the_buttons_ask_on_the_offers_faces(monkeypatch):
    """The note a yes keeps carries the offer's faces and its words as what it answers; the notes path then binds a
    size quoting those words to those faces - as it binds the note the button sends - and the stage reads it taken."""
    from meshpipeline.agents.intake import message as M
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, clean, make
    from meshpipeline.engines import fea_feature_offers as FO
    from meshpipeline.engines import mesh_requirements as MR

    async def taken(text, last_line, session_id, **kw):
        return OFFERS[0]
    picked = [{"id": "Face_3", "label": "fillet", "sig": {"area_m2": 1.0, "centroid_m": [0, 0, 0], "normal": [0, 0, 1]}},
              {"id": "Face_11", "label": "fillet", "sig": {"area_m2": 1.0, "centroid_m": [1, 0, 0], "normal": [0, 0, 1]}}]
    monkeypatch.setattr(OY, "taken", taken)
    monkeypatch.setattr(OY, "faces_of", lambda sid, offer: picked)
    inbound = M.InboundMessage(session_id=uuid.uuid4(), owner_id="u", content="yes, coarsen the small fillets")
    messages = [{"role": "assistant", "content": SAID}, {"role": "user", "content": inbound.content}]
    repo = _Repo()
    note = asyncio.run(M._keep_requirement(inbound, None, locked=None, messages=messages, session_repo=repo))
    assert note["text"] == "yes, coarsen the small fillets" and note["answers"] == ASK
    assert [f["id"] for f in note["faces"]] == ["Face_3", "Face_11"]
    assert FO.view({"offers": OFFERS[:1]}, clean(repo.notes))[0]["taken"] == "n1"
    # the notes path binds the size quoting the offer's words to the offer's faces - for this note and the button's
    answer = json.dumps({"stated_unit": "mm", "local": [{"where": "these", "what": "size", "value": 4, "unit": "mm",
                                                         "quote": ASK}]})
    pressed = make(ASK, source=SOURCE_CONSOLE, faces=picked)
    bound = []
    for n in (clean(repo.notes)[0], pressed):
        req, _d, _o = MR.check(answer, ASK)
        bound.append([(e["faces"], e["mm"]) for e in MR.bind_picks(req, [n])["local"]])
    assert bound[0] == bound[1] == [(["Face_3", "Face_11"], 4.0)]


def test_without_a_yes_the_words_are_kept_as_they_are(monkeypatch):
    from meshpipeline.agents.intake import message as M

    async def taken(text, last_line, session_id, **kw):
        return None
    monkeypatch.setattr(OY, "taken", taken)
    inbound = M.InboundMessage(session_id=uuid.uuid4(), owner_id="u", content="is the fillet important?")
    repo = _Repo()
    note = asyncio.run(M._keep_requirement(inbound, None, locked=None, messages=[{"role": "user",
                                                                                  "content": inbound.content}],
                                           session_repo=repo))
    assert "faces" not in note and "answers" not in note


def test_the_chat_is_given_the_offers_in_the_stages_words(monkeypatch):
    from meshpipeline.agents.intake import reply_writer as RW
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import part_matches as PM
    from meshpipeline.application.fea_check import PLAN_FACT_KEY
    record = {"offers": [{**OFFERS[0], "elements_with": 29389, "elements_without": 16412, "size_mm": 4.0}]}
    monkeypatch.setattr(GC, "read_check", lambda _sid: {"facts": {PLAN_FACT_KEY: {"sized": True, "offers": record}}})
    monkeypatch.setattr(PM, "parts_seen", lambda _c: None)
    got = RW._check_facts("sess")["offers_to_mesh_over_small_features"]
    o = got["offers"][0]
    assert o["features"] == "2 fillets under 1 mm" and o["saving_percent"] == 44
    assert (o["elements_now"], o["elements_if_taken"]) == (29389, 16412) and "taken" not in o
    assert "meshed at the size around them" in o["what_it_does"] and "nothing is removed" in o["what_it_does"]
    assert "Never say a feature is removed" in got["how_to_say_them"]
    # what the user gives up goes with every offer, and the chat never recommends one: the user decides
    assert "less exact" in o["trade_off"] and "Never recommend an offer yourself" in got["how_to_say_them"]
