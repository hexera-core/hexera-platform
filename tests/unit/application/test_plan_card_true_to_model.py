# Responsibility: Pin NOTE-spec20 (11 Dec): what a mesh is made of is said truly before the run and after it - the plan card of a hex model names bricks and shows no tetrahedral count, a shell that kept parts solid counts "elements", a part is named by its CAD name in the treatment rows, and a model of solid elements only is held to the CAD like any solid.
# Boundaries: plain records and a temp folder; no mesher, no model call.
from __future__ import annotations

import json

from meshpipeline.application import intake_brief as IB
from meshpipeline.application import model_spec as AMS

STAGE = {"known": True, "element_order": 2, "coarsest_mm": 2.0, "finest_mm": 0.5, "planned": 120000}


def test_the_engine_is_named_by_what_the_model_will_be_built_of():
    assert AMS.plan_engine_words(["solid_hex"]) == "hex mesh (hexahedra where the part sweeps)"
    assert AMS.plan_engine_words(["solid", "solid_hex"]) == "hex mesh (hexahedra where the part sweeps)"
    assert AMS.plan_engine_words(["shell", "solid_hex"]) == "shell and hex mesh"
    assert AMS.plan_engine_words(["shell", "solid"]) == "shell and solid mesh"
    # one kind the stage already names: its own words stand
    assert AMS.plan_engine_words(["solid"]) == AMS.plan_engine_words(["shell"]) == AMS.plan_engine_words(None) == ""


def test_a_hex_models_plan_rows_say_bricks_and_no_tetrahedral_count():
    plain = IB.mesh_plan_of({"purpose": "structural"}, None, STAGE)
    assert plain["elements"] == "10-node tets" and plain["planned"] == 120000
    plan = IB.mesh_plan_of({"purpose": "structural", "model_kinds": ["solid_hex"]}, None, STAGE)
    assert plan["elements"] == "8-node hexahedra where the part sweeps; tetrahedra where it does not"
    # NOTE-spec23: with no size from the user the tetrahedral plan's default is not shown as the bricks' size
    assert "planned" not in plan and "finest_size_mm" not in plan and "base_size_mm" not in plan
    # ...the size the model sets is the card's base size, from the user (dev, 11 Dec: "18.4 mm: our default" beside
    # "Use 2 mm elements")
    sized = IB.mesh_plan_of({"purpose": "structural", "model_kinds": ["solid_hex"], "model_sizes": {"Part_1": 2.0}},
                            None, STAGE)
    assert sized["base_size_mm"] == 2.0 and sized["base_size_why"] == "from you" and "planned" not in sized
    two = IB.mesh_plan_of({"purpose": "structural", "model_kinds": ["solid_hex"],
                           "model_sizes": {"Part_1": 4.0, "Part_2": 2.0}}, None, STAGE)
    assert two["base_size_mm"] == 4.0 and two["finest_size_mm"] == 2.0
    # a size typed for the whole mesh (the plan the typed asks cost) stands when the model sets none
    cost = {"cost": {"after": {"plan": {"base_mm": 3.0, "from_you": ["sizes"], "elements": 5000,
                                        "element": "10-node tetrahedra"}}}}
    typed = IB.mesh_plan_of({"purpose": "structural", "model_kinds": ["solid_hex"]}, cost, STAGE)
    assert typed["base_size_mm"] == 3.0 and typed["base_size_why"] == "from you" and "planned" not in typed
    both = IB.mesh_plan_of({"purpose": "structural", "model_kinds": ["solid", "solid_hex"]}, None, STAGE)
    assert both["elements"].endswith("; tetrahedra on the other solid parts")


def test_a_size_typed_for_a_hex_part_is_on_the_card_as_soon_as_the_words_are_read():
    """NOTE-spec27 (dev, 11 Dec): "FEA, static stress, hex mesh, 2 mm" showed "Base size 2 mm: from you" on 3 parts of
    7. The row rode on the costing of the tetrahedral plan, which lands later or not at all on a brick part; the
    notes' own reading holds the size as soon as the words are read."""
    from meshpipeline.application import part_matches as PM

    sec = {"status": "used", "requirements": {
        "rows": [{"field": "global", "asked": "global element size 2 mm", "quote": "2 mm", "from": "notes"}],
        "sizes": {"global_mm": 2.0}}}
    asks = PM.reader_asks(sec, route="fea")
    assert asks[0]["field"] == "global" and asks[0]["mm"] == 2.0
    hexed = {"purpose": "structural", "model_kinds": ["solid_hex"], "model_sizes": {}}
    # no costing has landed (no "cost"), the model holds no size of its own: the size typed is still shown
    got = IB.mesh_plan_of(hexed, {"status": "done", "asks": asks}, STAGE)
    assert (got["base_size_mm"], got["base_size_why"]) == (2.0, "from you")
    assert "planned" not in got and "finest_size_mm" not in got
    # the model's own size on the part comes first; nothing typed: no size row (the run sizes the bricks)
    own = IB.mesh_plan_of({**hexed, "model_sizes": {"Part_1": 3.0}}, {"status": "done", "asks": asks}, STAGE)
    assert own["base_size_mm"] == 3.0
    assert "base_size_mm" not in IB.mesh_plan_of(hexed, {"status": "done", "asks": []}, STAGE)
    # an ask this kind of mesh does not take is not a size set
    off = [{**asks[0], "how": "not_here"}]
    assert "base_size_mm" not in IB.mesh_plan_of(hexed, {"status": "done", "asks": off}, STAGE)


def test_a_mix_with_a_hex_part_never_says_tets_for_it():
    brief = {"purpose": "structural", "mesh_as": "Shell: 5 parts; solid (hex): Block",
             "model_kinds": ["shell", "solid_hex"]}
    plan = IB.mesh_plan_of(brief, None, STAGE)
    assert plan["elements"].endswith("on the shell parts; hexahedra on the hex parts") and "tets" not in plan["elements"]
    tets = IB.mesh_plan_of({**brief, "mesh_as": "Shell: 5 parts; solid: Block", "model_kinds": ["shell", "solid"]},
                           None, STAGE)
    assert tets["elements"].endswith("on the shell parts; tets on the solid parts")


def test_the_cards_engine_label_and_checked_line_follow_the_model():
    brief = {"purpose": "structural", "engine": "gmsh", "input_kind": "solid-body", "model_kinds": ["solid_hex"]}
    IB._add_display_labels(brief)
    assert brief["engine_label"] == "hex mesh (hexahedra where the part sweeps)"
    row = next(c for c in IB.build_checks(brief) if c["id"] == "engine_compatible")
    assert row["label"].startswith("Hex mesh (hexahedra where the part sweeps) can mesh this part for"), row
    plain = {"purpose": "structural", "engine": "gmsh", "input_kind": "solid-body"}
    IB._add_display_labels(plain)
    assert "hex" not in plain["engine_label"].lower()
    row = next(c for c in IB.build_checks(plain) if c["id"] == "engine_compatible")
    assert "Hex" not in row["label"]


def test_a_shell_that_kept_parts_solid_counts_elements():
    from meshpipeline.application.final_result import _quality_noun
    from meshpipeline.contracts.narration import count_noun

    kept = {"fea": {"plan": True, "shell": True}, "element_counts": {"shell": 7156, "solid": 100}}
    assert count_noun(kept) == "elements" and _quality_noun(kept, "structural") == "elements"
    shell = {"fea": {"plan": True, "shell": True}, "element_counts": {"shell": 7156, "solid": 0}}
    assert count_noun(shell) == "shell elements" and _quality_noun(shell, "structural") == "shell elements"
    assert count_noun({"fea": {"plan": True, "shell": True}}) == "shell elements"


def test_a_part_is_named_by_its_cad_name_in_the_treatment_rows():
    from meshpipeline.engines import promises as PK

    spec = {"bodies": {"Part_6": {"treatment": "solid"}, "Part_1": {"treatment": "shell", "name": "Base"}}}
    rec = {"made": True, "parts": [{"id": "Part_6", "name": "Block", "cad_name": True},
                                   {"id": "Part_1", "name": "Bottom_Plate", "cad_name": True}],
           "kept_solid": {"bodies": ["Part_6"], "counts": {"solid_elements": 100, "shell_elements": 7156}},
           "faces": [{"tag": 1, "name": "Mid_1", "part": "Part_1", "elements": 100}]}
    asked = {r["body"]: r["asked"] for r in PK.treatment_rows(spec, rec)}
    # the CAD's name where the model gave none; the model's own name where it did
    assert asked == {"Part_6": "mesh Block as a solid", "Part_1": "mesh Base as a shell"}
    bare = {**rec, "parts": [{"id": "Part_6", "name": "Part_6", "cad_name": False}]}
    assert PK.treatment_rows(spec, bare)[0]["asked"] == "mesh part 6 as a solid"


def test_a_model_of_solids_is_held_to_the_cad_and_one_with_plates_says_why_not(tmp_path):
    from meshpipeline.engines import cad_fidelity as CF

    def why(model):
        fea = {"plan": True, "shell": True, **({"model": model} if model else {})}
        (tmp_path / "quality.json").write_text(json.dumps({"cells": 10, "fea": fea}))
        return CF.measure(tmp_path, intake_patches=[])

    shell = why(None)
    assert shell["verdict"] == CF.UNMEASURED and "a shell mesh lies on the part's mid-surface" in shell["why"]
    mixed = why({"kind": "mixed", "plates": 50, "bricks": 10})
    assert mixed["verdict"] == CF.UNMEASURED and mixed["why"] == CF.MODEL_PLATES_WHY
    # a model of solid elements only goes on to the measure itself (here: nothing on disk to measure)
    solid = why({"kind": "solid", "plates": 0, "bricks": 10})
    assert "mid-surface" not in str(solid.get("why")) and "plate" not in str(solid.get("why"))


class _Session:
    id = "s-card-waits"
    job_id = None
    intake_gate = None
    messages = [{"role": "user", "content": "FEA, static stress, hex mesh, 2 mm"}]
    user_notes = None


def test_the_card_says_the_notes_are_being_read_until_the_first_reading_lands(monkeypatch):
    """NOTE-spec30 (dev, 11 Dec): for about 50 s after "hex mesh, 2 mm" the card read "tetrahedral or shell mesh /
    Tetrahedra, 10-node", then changed to the hex card. Until the words are read the first time the engine and
    element rows say so, with no size or count of a plan that was not asked for."""
    from meshpipeline.application import card_read as CR

    reading = {"purpose": "structural", "model_reading": True, "engine": "gmsh", "engine_label": "x"}
    cost = {"cost": {"after": {"plan": {"base_mm": 18.4, "elements": 5000, "element": "10-node tetrahedra"}}}}
    assert IB.mesh_plan_of(reading, cost, STAGE) == {"elements": "Reading your notes…", "noun": "elements"}
    IB._add_display_labels(reading)
    assert reading["engine_label"] == "Reading your notes…"

    state: dict = {"record": {}, "mark": {}}
    monkeypatch.setattr(CR, "current_key", lambda s: "k1")
    monkeypatch.setattr(CR, "_mark", lambda sid: state["mark"])
    monkeypatch.setattr(AMS, "load", lambda sid: state["record"])
    s = _Session()
    # words said, nothing read yet, no read tried: waited for
    assert CR.first_read_pending(s) is True
    # the read is in flight
    import time
    state["mark"] = {"key": "k1", "at": time.time(), "done": False}
    assert CR.first_read_pending(s) is True
    # a read that was tried and gave nothing, or hangs past its time, is not waited for: the card shows what it has
    state["mark"] = {"key": "k1", "at": time.time(), "done": True}
    assert CR.first_read_pending(s) is False
    state["mark"] = {"key": "k1", "at": time.time() - 10 * CR.MARK_STALE_S, "done": False}
    assert CR.first_read_pending(s) is False
    # a reading is held (current or of older words): the card shows it
    state["mark"] = {}
    state["record"] = {"key": "k0", "read": {"bodies": {}}}
    assert CR.first_read_pending(s) is False
    # Proceed pressed: nothing waits
    state["record"] = {"for_run": True}
    assert CR.first_read_pending(s) is False
    # no words, or the parts not measured yet
    state["record"] = {}
    monkeypatch.setattr(CR, "current_key", lambda s: None)
    assert CR.first_read_pending(s) is False
    assert CR.first_read_pending(None) is False


def test_the_card_keeps_the_last_reading_while_newer_words_are_read(monkeypatch):
    """NOTE-spec30: once "Proceed" (or anything more) was typed the words had moved on from the reading, and the card
    of a hex ask went back to "tetrahedral or shell mesh". The reading held stands until the new one lands."""
    facts = {"bodies": [{"id": "Part_1", "name": ""}]}
    record = {"key": "the-key-of-older-words", "route": "fea",
              "read": {"bodies": {"Part_1": {"treatment": "solid_hex", "size_mm": 2.0}}}}
    monkeypatch.setattr(AMS, "load", lambda sid: record)
    monkeypatch.setattr(AMS, "_facts", lambda sid: facts)
    s = _Session()
    s.messages = [*_Session.messages, {"role": "user", "content": "Proceed"}]
    assert AMS.plan_kinds(s) == ["solid_hex"]
    assert AMS.plan_sizes(s) == {"Part_1": 2.0}
    # nothing held: nothing said
    monkeypatch.setattr(AMS, "load", lambda sid: {})
    assert AMS.plan_kinds(s) == [] and AMS.plan_sizes(s) == {} and AMS.plan_mix(s) == ""
