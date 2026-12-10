# Responsibility: Hold the purpose map to the phrase set - where each answer to "what are you
# meshing this for?" goes - and to its one-question rule.
# Boundaries: pure; no store, no model. `python tests/unit/application/test_purpose_map.py [origin]`
# prints the score per origin and every miss.
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from purpose_phrases import PHRASES  # noqa: E402

from meshpipeline.application import purpose_map as pm  # noqa: E402


def label_of(reading: pm.PurposeReading) -> str:
    """The phrase-set label a reading earns: "fea_heat" for heat in a solid part, "ask" for a
    question, else its route."""
    if not reading.settled:
        return "ask"
    return "fea_heat" if reading.heat_in_solid else reading.route


def route_of(label: str) -> str:
    """The path a label takes: heat in a solid part is the FEA path."""
    return "fea" if label == "fea_heat" else label


def score(origin: str | None = None) -> tuple[int, int, int, list]:
    """(exact right, route right, total, misses) over the set, or one origin of it."""
    exact = route = total = 0
    misses = []
    for phrase, label, where in PHRASES:
        if origin and where != origin:
            continue
        total += 1
        got = label_of(pm.read_purpose(phrase))
        exact += got == label
        route += route_of(got) == route_of(label)
        if got != label:
            misses.append((where, phrase, label, got, pm.read_purpose(phrase).why))
    return exact, route, total, misses


def test_the_phrase_set_maps_to_the_right_path():
    # the whole set, exactly (heat in a solid told apart from structural): 95% or better
    exact, route, total, misses = score()
    assert exact / total >= 0.95, "\n".join(map(str, misses))
    assert route / total >= 0.95


def test_every_thermal_phrase_reaches_a_thermal_path_or_the_thermal_question():
    for phrase, label, _where in PHRASES:
        if label in ("electronics", "fea_heat"):
            assert label_of(pm.read_purpose(phrase)) in (label, "ask"), phrase


def test_an_ecxml_style_cooling_answer_never_goes_to_fea_and_heat_in_a_solid_never_to_cfd():
    assert pm.read_purpose("cooling of a chip with a fan").route == pm.ROUTE_ELECTRONICS
    assert pm.read_purpose("heat conduction through this solid").route == pm.ROUTE_FEA
    assert pm.read_purpose("heat conduction through this solid").heat_in_solid


def test_unclear_words_get_one_question_and_never_a_second():
    first = [{"role": "assistant", "content": "What are you meshing this for?"},
             {"role": "user", "content": "thermal"}]
    reading = pm.reading_for(first)
    assert pm.question_for(reading, first) == pm.THERMAL_QUESTION
    # answered with a button: settled
    clicked = first + [{"role": "assistant", "content": pm.THERMAL_QUESTION},
                       {"role": "user", "content": pm.THERMAL_CHOICES[1][1]}]
    r2 = pm.reading_for(clicked)
    assert r2.route == pm.ROUTE_FEA and r2.heat_in_solid
    clicked = first + [{"role": "assistant", "content": pm.THERMAL_QUESTION},
                       {"role": "user", "content": pm.THERMAL_CHOICES[0][1]}]
    assert pm.reading_for(clicked).route == pm.ROUTE_ELECTRONICS
    # answered with something still unclear: the generic path, no second question
    vague = first + [{"role": "assistant", "content": pm.THERMAL_QUESTION},
                     {"role": "user", "content": "not sure"}]
    r3 = pm.reading_for(vague)
    assert r3.route == pm.ROUTE_FLOW and pm.question_for(r3, vague) == ""


def test_the_domain_question_buttons_settle_it():
    first = [{"role": "user", "content": "simulation"}]
    assert pm.question_for(pm.reading_for(first), first) == pm.DOMAIN_QUESTION
    for (_label, send), route in zip(pm.DOMAIN_CHOICES, (pm.ROUTE_FLOW, pm.ROUTE_FEA)):
        msgs = first + [{"role": "assistant", "content": pm.DOMAIN_QUESTION},
                        {"role": "user", "content": send}]
        assert pm.reading_for(msgs).route == route


def test_the_answer_to_the_question_holds_after_the_next_reply():
    """Shared dev, 3 Nov: "shaft with an impeller" asked the domain question, the user clicked FEA,
    and the next reply ("Millimetres.") put the part back on the flow route - its check card
    showed the far field, the ground and the stickers. The answer is the reply to the question,
    not the latest message."""
    for (_label, send), route in zip(pm.DOMAIN_CHOICES, (pm.ROUTE_FLOW, pm.ROUTE_FEA)):
        msgs = [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
                {"role": "user", "content": "Shaft with an impeller on it, stress please"},
                {"role": "assistant", "content": pm.DOMAIN_QUESTION},
                {"role": "user", "content": send}]
        assert pm.reading_for(msgs).route == route
        for later in ("Millimetres.", "Go on.", "I confirmed the geometry check. Go on.", "yes"):
            msgs = msgs + [{"role": "assistant", "content": "What unit is the file in?"},
                           {"role": "user", "content": later}]
            assert pm.reading_for(msgs).route == route, (send, later)


def test_buttons_come_with_exactly_the_application_questions():
    # RENDER FIRST (10 Dec): the one go-time question is a plain sentence - answered in the user's own words
    assert pm.choices_for(pm.THERMAL_QUESTION) == [] and pm.choices_for(pm.DOMAIN_QUESTION) == []
    assert pm.choices_for("You said go.\n\n" + pm.DOMAIN_QUESTION) == []
    analysis = pm.choices_for(pm.ANALYSIS_QUESTION)
    assert [c["soon"] for c in analysis] == [False, False, False, True, True, True, True]
    assert pm.choices_for("What fluid is it?") == []


def test_every_analysis_button_reads_back_as_its_own_type():
    for (key, _label, _v1), choice in zip(pm.ANALYSES, pm.choices_for(pm.ANALYSIS_QUESTION)):
        assert pm.analysis_of(choice["send"]) == key, choice


def test_v1_analyses_and_the_coming_soon_note():
    assert pm.V1_ANALYSES == ("static", "modal", "buckling")
    assert pm.coming_soon_note("static") == ""
    assert "coming soon" in pm.coming_soon_note("impact") and "static stress" in pm.coming_soon_note("impact")
    assert pm.analysis_of("modal analysis") == "modal"
    assert pm.analysis_of("linear buckling of this column") == "buckling"
    assert pm.analysis_of("FEA") == ""


if __name__ == "__main__":
    only = sys.argv[1] if len(sys.argv) > 1 else None
    for origin in ([only] if only else ["audit60", "dev", "holdout", None]):
        e, r, t, m = score(origin)
        print(f"{origin or 'all'}: exact {e}/{t} ({100 * e / t:.0f}%), route {r}/{t} ({100 * r / t:.0f}%)")
        for row in m:
            print("   MISS", row)


# PURPOSE-2: a part's name is no purpose beside a real word of the other side (dev-areen, 1 Dec 2026: "CFD mesh for
# water flowing through this pipe bend" read "bend" as FEA and asked the user who wrote "CFD" which one)

import pytest  # noqa: E402


@pytest.mark.parametrize("said, route", [
    ("CFD mesh for water flowing through this pipe bend", "flow"),
    ("water flowing through a 90 degree bend", "flow"),
    ("CFD of compressible flow through the nozzle", "flow"),
    ("structured hex mesh for CFD of the duct", "flow"),
    ("drag on a plastic housing", "flow"),
    ("airflow past the welded frame", "flow"),
    ("pipe stress analysis", "fea"),
    ("stress analysis of the inlet manifold", "fea"),
    ("FEA of the water pump bracket", "fea"),
    ("modal analysis of a gas turbine blade", "fea"),
    ("stress in the wind turbine tower", "fea"),
    ("deflection of the nozzle mount", "fea"),
    ("stress from the pressure of the water", "fea"),          # a fluid as the load: FEA, as before
])
def test_a_part_name_does_not_outvote_the_purpose(said, route):
    reading = pm.read_purpose(said)
    assert reading.settled and reading.route == route, (said, reading.why)


@pytest.mark.parametrize("said", [
    "CFD and FEA of this bracket",
    "CFD of the airflow and the stress on the blades",
    "CFD, and the stress from the flow on the walls",
    "flow and vibration of the impeller",
])
def test_a_really_mixed_ask_still_gets_the_question(said):
    reading = pm.read_purpose(said)
    assert not reading.settled and reading.ask == pm.ASK_DOMAIN, (said, reading.why)


def test_cooling_a_plastic_enclosure_is_cooling_not_a_tie():
    assert pm.read_purpose("cooling the electronics in a plastic enclosure").route == pm.ROUTE_ELECTRONICS


def test_a_later_message_naming_cfd_on_a_pipe_bend_changes_to_cfd():
    assert pm.named_analysis("actually run CFD on the pipe bend instead").route == pm.ROUTE_FLOW
    assert not pm.named_analysis("CFD, and check the stress too").settled


def test_the_site_message_reaches_no_question():
    messages = [{"role": "user", "content": "CFD mesh for water flowing through this pipe bend"}]
    reading = pm.reading_for(messages)
    assert reading.route == pm.ROUTE_FLOW and pm.question_for(reading, messages) == ""
