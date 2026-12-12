# Responsibility: Verify that the user's words read into the model spec (NOTE-spec1, NOTE-spec2): the space prospect's
# satellite spec, fed verbatim, gives shells with the bottom plate kept solid (hex), a CBUSH per bolted join, the SPC
# through one RBE2 at the bottom's interface ring, modal + static and 1 g in each axis - each ask told back; "shell
# everything except this body" with a picked face; nothing said, nothing set; the model's answer checked and its gaps
# filled from the rules' draft; an unknown body asked about in one question.
# Boundaries: pure - the facts are built here (a box of six plates), the model is stood in for.
from __future__ import annotations

import asyncio
import json

from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.contracts import model_spec as MS

#: the prospect's words, as the cofounder passed them on (verbatim)
SATELLITE = """A satellite dummy of 6 milled aluminium plates (bottom, top, 2 side Y, 2 side Z) bolted together. Their spec:
- plates as 2D first-order quad shells;
- bonus: the bottom plate as a 3D solid, ideally hex;
- every bolt as a spring element (CBUSH) so forces and moments can be read;
- the bottom plate's circular interface constrained by SPC, either at each bolt or with all bolts joined by one rigid element (RBE2) to a central node with the SPC there;
- the model ready for modal analysis and for quasi-static analysis with 1g GRAV cards in each axis."""


def _plate(pid: str, lo, hi, thin: str, holes=()) -> dict:
    size = sorted((h - l for l, h in zip(lo, hi, strict=True)), reverse=True)
    return {"id": pid, "name": "", "size_mm": size, "box_mm": [list(lo), list(hi)], "thin_axis": thin,
            "thickness_mm": size[-1], "holes": list(holes)}


def satellite_facts() -> dict:
    """Six plates of a 600 mm box: the bottom and top across X (the launch axis), two sides across Y, two across Z;
    the bottom carries a 12-bolt interface ring."""
    ring = {"id": "Feature_7", "name": "12 holes, 6.6 mm across", "count": 12, "diameter_mm": 6.6, "ring": True,
            "ring_diameter_mm": 300.0}
    bodies = [_plate("Part_1", (0, 0, 0), (12, 600, 600), "x", [ring]),
              _plate("Part_2", (588, 0, 0), (600, 600, 600), "x"),
              _plate("Part_3", (12, 0, 0), (588, 10, 600), "y"),
              _plate("Part_4", (12, 590, 0), (588, 600, 600), "y"),
              _plate("Part_5", (12, 10, 0), (588, 590, 10), "z"),
              _plate("Part_6", (12, 10, 590), (588, 590, 600), "z")]
    pairs = [[a, b] for a in ("Part_1", "Part_2") for b in ("Part_3", "Part_4", "Part_5", "Part_6")]
    pairs += [[a, b] for a in ("Part_3", "Part_4") for b in ("Part_5", "Part_6")]
    return {"bodies": bodies, "neighbours": pairs, "up": "z"}


def test_the_satellite_spec_read_verbatim():
    spec = R.rules_read([{"text": SATELLITE}], satellite_facts())
    t = MS.treatments(spec)
    assert t["Part_1"] == "solid_hex"                                   # the bottom plate, kept 3D, ideally hex
    assert all(t[p] == "shell" for p in ("Part_2", "Part_3", "Part_4", "Part_5", "Part_6"))
    assert MS.mesh_as(spec) == "shell" and MS.kept_solid(spec) == {"Part_1": "solid_hex"}
    assert spec["shell_elements"] == "quads"
    assert all(spec["bodies"][p]["element_order"] == 1 for p in ("Part_2", "Part_3", "Part_6"))
    assert "element_order" not in spec["bodies"]["Part_1"]                # the order was said of the shells
    assert {b["material"] for b in spec["bodies"].values()} == {"aluminium"}
    assert spec["bodies"]["Part_1"]["name"] == "Bottom plate" and spec["bodies"]["Part_2"]["name"] == "Top plate"
    # every bolted join a CBUSH, at its holes
    assert len(spec["connections"]) == 12
    assert all(c["kind"] == "bolt" and c["element"] == "CBUSH" and c["at"] == "holes" for c in spec["connections"])
    # the interface ring: one RBE2 to a central node, all six DOF held there
    assert spec["constraints"] == [{"kind": "spc", "at": "central_node_of:Feature_7", "dofs": "123456", "via": "rbe2"}]
    assert spec["places"]["Feature_7"]["part"] == "Part_1" and spec["places"]["Feature_7"]["ring"] is True
    assert spec["analysis"] == ["modal", "static"]
    assert spec["loads"] == [{"kind": "grav", "g": 1.0, "axes": ["x", "y", "z"], "separate_subcases": True}]
    # every ask told back, none dropped, no question needed
    said = spec["said"]
    # NOTE-spec11: an ask that sets bolts, supports, loads or the analysis is applied only when the file carries it
    in_deck = [s for s in said if s["status"] != "applied" and "solver file" in s["why"]]
    assert len(said) == 6 and len(in_deck) + [s["status"] for s in said].count("applied") == 6
    hexed = next(s for s in said if "hex" in s["text"])
    assert hexed["status"] == "applied" and "hex" in hexed["applied_as"]    # swept by the model route (NOTE-spec4)
    assert any("RBE2" in s["applied_as"] and "two ways" in s["applied_as"] for s in said)
    assert spec["question"] == ""
    # survives the contract's own checks untouched
    again = MS.clean(spec, bodies=[f"Part_{k}" for k in range(1, 7)])
    assert MS.treatments(again) == t and again["constraints"] == spec["constraints"] and again["places"]


def test_the_panel_and_the_deck_lines():
    spec = R.rules_read([{"text": SATELLITE}], satellite_facts())
    v = MS.view(spec, parts=[{"id": f"Part_{k}"} for k in range(1, 7)])
    rows = {r["id"]: r for r in v["bodies"]}
    assert rows["Part_1"]["line"].startswith("Solid (hex) · Aluminium")
    assert rows["Part_3"]["line"] == "Shell · Aluminium · 1st order"
    assert v["analysis_line"] == "Modal + Static"
    assert v["loads"][0]["line"] == "Gravity 1 g in X, Y, Z, 3 subcases"
    assert "Bottom plate" in v["connections"][0]["line"] and "CBUSH" in v["connections"][0]["line"]
    deck = " | ".join(v["deck"])
    assert "CBUSH" in deck and "RBE2" in deck and "GRAV 1 g along X, Y, Z" in deck
    assert "SOL 103" in deck and "SOL 101" in deck and "MAT1 Aluminium" in deck


def test_shell_everything_except_the_picked_body():
    facts = satellite_facts()
    words = [{"text": "Shell everything except this body, leave it 3D",
              "faces": [{"id": "Part_4_Face_2", "label": "Face 2"}]}]
    spec = R.rules_read(words, facts)
    t = MS.treatments(spec)
    assert t["Part_4"] == "solid" and sum(v == "shell" for v in t.values()) == 5


def test_nothing_said_sets_nothing():
    spec = R.rules_read([{"text": "Structural FEA please"}], satellite_facts())
    assert not MS.said_anything(spec) and spec["question"] == ""
    assert MS.write("/nonexistent-never-written", spec) is False


def test_a_size_on_picked_faces():
    words = [{"text": "2 mm elements on this face", "faces": [{"id": "Part_2_Face_5", "label": "Face 5"}]}]
    spec = R.rules_read(words, satellite_facts())
    assert spec["faces"] == {"Part_2_Face_5": {"size_mm": 2.0, "role": ""}} and not MS.treatments(spec)


def test_a_body_that_cannot_be_found_is_asked_once():
    facts = {"bodies": [{"id": "Part_1", "name": "", "size_mm": [100, 50, 5]}], "neighbours": []}
    spec = R.rules_read([{"text": "Keep the top plate solid and shell the rest"}], facts)
    assert spec["question"].startswith("Which part do you mean")
    assert any(s["status"] == "next_best" for s in spec["said"])


def test_the_models_settings_are_checked_like_any_spec():
    """The model reads first (brief_reader, NOTE-spec6): its rows' settings go through the same checks."""
    facts = satellite_facts()
    rows = [{"about": {"kind": "model"}, "point": "Modal", "quote": "Modal analysis", "status": "applied",
             "set": [{"path": "analysis", "value": ["modal", "nonsense"]}]},
            {"about": {"kind": "part", "ids": ["Part_2"]}, "point": "shell", "quote": "first-order quad shells",
             "status": "applied", "set": [{"path": "bodies.Part_2.treatment", "value": "shell"},
                                          {"path": "bodies.Part_2.thickness_mm", "value": -3}]},
            {"about": {"kind": "model"}, "point": "bolts", "quote": "CBUSH", "status": "applied",
             "set": [{"path": "connections", "value": [{"kind": "bolt", "between": ["Part_1", "Part_3"],
                                                        "element": "cbush"}]}]}]

    async def ask(_messages):
        return "Here it is:\n" + json.dumps({"rows": rows, "question": ""})

    spec = asyncio.run(R.read([{"text": SATELLITE}], facts, ask_fn=ask))
    assert spec["by"] == "model" and spec["analysis"] == ["modal"]
    assert spec["bodies"]["Part_2"]["treatment"] == "shell"
    assert spec["bodies"]["Part_2"].get("thickness_mm") is None        # not a believable thickness: not kept
    assert spec["connections"][0]["element"] == "CBUSH"
    assert spec["places"]                                                # the hole groups, for the deck writer


def test_no_model_answer_leaves_the_rules_reading():
    async def ask(_messages):
        raise TimeoutError

    spec = asyncio.run(R.read([{"text": SATELLITE}], satellite_facts(), ask_fn=ask))
    assert spec["by"] == "rules" and MS.kept_solid(spec) == {"Part_1": "solid_hex"}


def test_edits_win_until_newer_words_change_the_same_field():
    facts = satellite_facts()
    read1 = R.rules_read([{"text": SATELLITE}], facts)
    edits = [{"path": "bodies.Part_1.treatment", "value": "solid"},
             {"path": "bodies.Part_3.thickness_mm", "value": 8}]
    shown = MS.with_edits(read1, edits)
    assert shown["bodies"]["Part_1"]["treatment"] == "solid" and shown["bodies"]["Part_3"]["thickness_mm"] == 8
    read2 = R.rules_read([{"text": SATELLITE}, {"text": "Actually shell the bottom plate too"}], facts)
    kept = MS.edits_overtaken(edits, read1, read2)
    assert kept == [edits[1]]
    assert MS.with_edits(read2, kept)["bodies"]["Part_1"]["treatment"] == "shell"


def test_requirement_rows_group_by_target_and_never_hide_an_ask():
    """NOTE-spec5: the card's rows - grouped by target, shared body settings once, the hex as the next best, an ask with
    no field shown as not possible yet, proposed defaults out of the key rows, the user's edits marked as theirs."""
    from meshpipeline.application.model_spec import boxes_of, centres_of

    facts = satellite_facts()
    words = SATELLITE + "\nWe need the first 20 modes. Also add non-structural mass of 2 kg."
    spec = R.rules_read([{"text": words}], facts)
    parts = [{"id": b["id"]} for b in facts["bodies"]]
    rows = MS.requirements(spec, parts=parts, centres=centres_of(facts), boxes=boxes_of(facts))
    bottom = next(b for b in facts["bodies"] if b["id"] == "Part_1")
    assert next(r for r in rows if r["what"] == "3D solid, hex (swept hexahedra)")["boxes_mm"] == [[
        [float(v) for v in bottom["box_mm"][0]], [float(v) for v in bottom["box_mm"][1]]]]   # outlined on the part
    by = {(r["target"]["name"], r["what"]): r for r in rows}
    assert rows[0]["target"]["kind"] == "model" and rows[0]["what"] == "Modal analysis (SOL 103)"
    assert by[("Whole model", "First 20 modes")]["source"] == "said"               # a registry kind, read generically
    mass = by[("Whole model", "Also add non-structural mass of 2 kg.")]
    assert mass["status"] == "not_possible" and mass["key"] is None and mass["why"] and mass["key_row"]
    hexed = by[("Bottom plate", "3D solid, hex (swept hexahedra)")]
    assert hexed["status"] == "applied" and hexed["at_mm"] == [6.0, 300.0, 300.0]
    # a run that could not sweep says so: its outcome turns the row into the next best, with why
    ran = MS.requirements(spec, parts=parts, outcome={"bodies": {"Part_1": {
        "treatment": "solid_hex", "status": "next_best", "why": "hex where it sweeps, tetrahedra round the rest"}}})
    after = next(r for r in ran if r["what"] == "3D solid, hex (swept hexahedra)")
    assert after["status"] == "next_best" and "tetrahedra" in after["why"]
    shells = next(r for r in rows if r["what"] == "Shell (mid-surface)")
    assert shells["target"]["kind"] == "bodies" and shells["target"]["ids"] == [f"Part_{k}" for k in range(2, 7)]
    assert shells["edit"]["paths"] == [f"bodies.Part_{k}.treatment" for k in range(2, 7)]
    alu = next(r for r in rows if r["what"] == "Aluminium")
    assert alu["target"]["name"] == "All parts" and len(alu["target"]["ids"]) == 6
    support = next(r for r in rows if r["key"] == "constraints")
    assert support["target"] == {"kind": "feature", "ids": ["Feature_7"], "name": "Bolt circle on Bottom plate"}
    assert support["edit"]["bolts"][0]["at"] == "bolts_of:Feature_7"
    proposed = [r for r in rows if r["source"] == "proposed"]
    assert proposed and not any(r["key_row"] for r in proposed if r["status"] == "applied")
    assert {r["what"] for r in proposed} == {"8-node hexahedra (CHEXA)"}            # the bottom plate's order, unsaid
    # an edit on the card is the user's own
    edited = MS.with_edits(spec, [{"path": "bodies.Part_3.material", "value": "steel"}])
    rows2 = MS.requirements(edited, parts=parts, edited=["bodies.Part_3.material"])
    steel = next(r for r in rows2 if r["what"] == "Steel")
    assert steel["source"] == "clicked" and steel["target"]["ids"] == ["Part_3"]
    assert next(r for r in rows2 if r["what"] == "Aluminium")["target"]["ids"] == ["Part_1", "Part_2", "Part_4",
                                                                                   "Part_5", "Part_6"]
    # nothing said: no rows
    assert MS.requirements(MS.empty(), parts=parts) == []


def test_a_new_kind_is_one_registry_entry():
    """NOTE-spec5: a kind with a hint and an options field is read, kept, shown and written to the deck with nothing
    else wired - here the registry's own modal options."""
    spec = R.rules_read([{"text": "Modal analysis please, first 12 modes, up to 2000 Hz."}], satellite_facts())
    assert spec["options"] == {"modes": 12, "freq_max_hz": 2000.0}
    assert MS.clean(spec)["options"] == spec["options"]
    assert MS.clean({"options": {"modes": -3, "colour": "red"}})["options"] == {}
    lines = [line.removesuffix(MS.NOT_IN_FILE_LINE) for line in MS.deck_lines(spec)]
    assert "EIGRL: the first 12 modes" in lines and "EIGRL: modes up to 2000 Hz" in lines
    assert {r["what"] for r in MS.requirements(spec)} >= {"First 12 modes", "Modes up to 2000 Hz"}
    for name, a in MS.ACTIONS.items():
        assert a["field"] and a["hook"], name
        if a["field"].startswith("options."):
            assert a["hint"] and callable(a["check"]) and callable(a["row"]) and callable(a["deck"]), name
    edited = MS.with_edits(spec, [{"path": "options.modes", "value": None}])
    assert edited["options"] == {"freq_max_hz": 2000.0}
