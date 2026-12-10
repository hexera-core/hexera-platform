# Responsibility: Verify NOTE-spec15 - a body's treatment the user's words name but the model's reading dropped is read
# from the words and added as its own row ("Shells on the panels, a hexa bottom plate": the model set the panels only
# and the plate was proposed a shell); never over a body the model set. And the assembly's declaration on a shell
# stage never says "meshed together as solids".
# Boundaries: pure - the facts are built here (four 2 mm panels on a 30 mm plate, and a block), the model stood in for.
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.contracts import model_spec as MS


def _body(pid, name, lo, hi, thin):
    size = sorted((h - l for l, h in zip(lo, hi, strict=True)), reverse=True)
    return {"id": pid, "name": name, "size_mm": size, "box_mm": [list(lo), list(hi)], "thin_axis": thin,
            "thickness_mm": size[-1], "holes": []}


FACTS = {"bodies": [_body("Part_1", "Bottom_Plate", (0, 0, 0), (400, 400, 30), "z"),
                    _body("Part_2", "Y_Panel", (0, 0, 30), (400, 2, 430), "y"),
                    _body("Part_3", "mY_Panel", (0, 398, 30), (400, 400, 430), "y"),
                    _body("Part_4", "Z_Panel", (0, 2, 30), (2, 398, 430), "x"),
                    _body("Part_5", "mZ_Panel", (398, 2, 30), (400, 398, 430), "x"),
                    _body("Part_6", "Block", (180, 180, 30), (220, 220, 70), "z")],
         "neighbours": [["Part_1", p] for p in ("Part_2", "Part_3", "Part_4", "Part_5", "Part_6")], "up": "z"}
PANELS = ["Part_2", "Part_3", "Part_4", "Part_5"]


def _model_sets_panels_only(quote):
    async def ask(messages):
        return json.dumps({"rows": [{"about": {"kind": "part", "ids": PANELS, "name": "panels"},
                                     "point": "Shell elements on the panels", "weight": "stated", "quote": quote,
                                     "source": 0, "status": "applied", "why": "",
                                     "set": [{"path": f"bodies.{p}.treatment", "value": "shell"} for p in PANELS]}],
                           "question": ""})
    return ask


@pytest.mark.parametrize(("words", "want"), [
    ("Shells on the panels, a hexa bottom plate. 6 mm.", "solid_hex"),
    ("CQUAD4 for the panels and CHEXA for the bottom plate.", "solid_hex"),
    ("Mid-surface mesh of the panels, keep the bottom plate 3D. Nastran deck.", "solid"),
])
def test_a_body_the_model_dropped_is_read_from_the_words(words, want):
    quote = words.split(".")[0] + "."
    spec = R.read_sync([{"text": words}], FACTS, ask_fn=_model_sets_panels_only(quote))
    t = MS.treatments(spec)
    assert all(t[p] == "shell" for p in PANELS)                     # the model's own reading stands
    assert t.get("Part_1") == want, (words, t)
    row = next(r for r in spec["brief"] if r["about"]["ids"] == ["Part_1"])
    assert row["quote"] in words and row["status"] == "applied"     # its own row, quoting the user's words
    assert "Part_6" not in t                                         # nothing the words did not name


def test_a_body_the_model_set_is_never_overridden():
    words = "Shells on the panels, a hexa bottom plate."

    async def ask(messages):
        return json.dumps({"rows": [{"about": {"kind": "part", "ids": ["Part_1"], "name": "plate"},
                                     "point": "Plate as a shell", "weight": "stated", "quote": words, "source": 0,
                                     "status": "applied", "why": "",
                                     "set": [{"path": "bodies.Part_1.treatment", "value": "shell"}]}],
                           "question": ""})
    spec = R.read_sync([{"text": words}], FACTS, ask_fn=ask)
    assert MS.treatments(spec)["Part_1"] == "shell"


def test_a_shell_stage_assembly_is_not_said_to_be_solids():
    from meshpipeline.application import geometry_confirmation as GC

    body = SimpleNamespace(part="", bodies=6, parts_summary="6 parts", fea_connection="bonded", fea_mesh_as="shell")
    assert "meshed together as solids" not in GC.fea_confirmation_message(body)
    assert "one shell model" in GC.fea_confirmation_message(body)
    body.fea_mesh_as = ""
    assert "meshed together as solids" in GC.fea_confirmation_message(body)
