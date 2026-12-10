# Responsibility: Verify that a shell asked with some of the part kept solid is a shell (NOTE-spec7) and that bodies
# with no plate are kept solid in the same mesh (NOTE-spec8): the word table reads every common wording of such an
# ask as a shell; words the table cannot settle go to the model on the run-start notes path too; the simple rules
# reader makes the named plate solid (hexa when said) and the rest shells; the spec never turns a shell the words
# asked into a solid unless the card was edited; the plan and the stage each say what is kept solid in one sentence;
# a shell run of an assembly hands its bodies with no plate to the per-body route as solids.
# Boundaries: pure or stood-in - stand-in assemblies of thin panels and one thick plate built here, an in-memory
# object store, the model and the extraction stood in for. No customer geometry.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from meshpipeline.agents.intake import model_spec_reader as R
from meshpipeline.application import geometry_confirmation as gcf
from meshpipeline.application import model_spec as SPEC
from meshpipeline.application import purpose_map as pm
from meshpipeline.application import shell_check as sc
from meshpipeline.contracts import model_spec as MS
from meshpipeline.contracts import object_storage

SID = "5e55-7007"

#: a shell ask of the kind that was meshed as 4.5 M tetrahedra (9 Dec) - our own wording of it
SHELL_ASK = ("Shell model for Nastran, units mm. Every panel and plate that can be a shell is a shell; keep the thick "
             "regions solid. 6 mm elements.")


# ------------------------------------------------------------------ the word table ----------------------------
@pytest.mark.parametrize("words", [
    SHELL_ASK,
    "shells on the panels, a hexa bottom plate",
    "Shell the panels, keep the bottom plate solid",
    "shell where thin, solid where thick",
    "mid surface mesh of the panels, the bolts as solid",
    "midsurface mesh; whatever can't be a shell stays solid",
    "CQUAD4 for the skins and CHEXA for the fittings",
    "2D mesh of the panels, 3D tets for the base plate",
    "plate elements on the walls, the rest solid",
    "Shell everything except the bottom plate, keep it 3D",
    "shell what can be shelled, the rest as solid tets",
])
def test_a_shell_with_some_kept_solid_is_a_shell(words):
    got = pm.mesh_as_of(words)
    assert got.value == pm.MESH_SHELL and not got.unsure, words
    assert got.by == "table"


@pytest.mark.parametrize("words", ["shell", "shells please", "mid-surface mesh", "midsurface", "plate elements",
                                   "CQUAD4 mesh", "2D mesh of the panels", "shelled model for Nastran"])
def test_every_shell_wording_alone_is_a_shell(words):
    assert pm.mesh_as_of(words).value == pm.MESH_SHELL, words


@pytest.mark.parametrize("words", ["shell or solid, not sure", "solid tet mesh of the pump shell",
                                   "mixed shell and solid mesh"])
def test_words_still_open_are_left_to_the_model(words):
    got = pm.mesh_as_of(words)
    assert got.unsure and not got.value, words


def test_a_whole_solid_stays_a_solid():
    assert pm.mesh_as_of("solid tet mesh, 3 mm").value == pm.MESH_SOLID
    assert pm.mesh_as_of("FEA mesh, 3 mm").value == ""


# ------------------------------------------------------------------ the run-start notes path -------------------
class _Store:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def get_bytes(self, *, object_key):
        if object_key not in self.objects:
            raise object_storage.ObjectNotFound(object_key)
        return self.objects[object_key]

    def upload_file(self, *, local_path, object_key, **_):
        self.objects[object_key] = Path(local_path).read_bytes()


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: s)
    return s


def test_open_words_in_a_note_are_read_by_the_model_at_the_run(store, monkeypatch):
    from meshpipeline.application import mesh_as

    store.objects[f"sessions/{SID}/geometry_check/confirmed.json"] = json.dumps(
        {"fea_mesh_as": "solid", "fea_mesh_as_picked": ""}).encode()
    asked: list[str] = []

    def model(text, *, session_id="", owner_id=""):
        asked.append(text)
        return pm.MeshAsReading(value=pm.MESH_SHELL, by="model", why="a shell")

    monkeypatch.setattr(mesh_as, "read_mesh_as_sync", model)
    assert sc.confirmed_choice(SID, [{"text": "mixed shell and solid mesh"}]) == ("shell", "")
    assert asked == ["mixed shell and solid mesh"]
    # words the table reads alone never reach the model
    asked.clear()
    assert sc.confirmed_choice(SID, [{"text": SHELL_ASK}]) == ("shell", "")
    assert asked == []


# ------------------------------------------------------------------ the simple rules reader --------------------
def _plate(pid: str, name: str, lo, hi) -> dict:
    size = sorted((h - l for l, h in zip(lo, hi, strict=True)), reverse=True)
    ext = [h - l for l, h in zip(lo, hi, strict=True)]
    return {"id": pid, "name": name, "size_mm": size, "box_mm": [list(lo), list(hi)], "thickness_mm": size[-1],
            "thin_axis": "xyz"[ext.index(min(ext))], "holes": []}


def panels_and_a_thick_plate() -> dict:
    """A stand-in assembly: four 2 mm panels round a 400 mm box on a 30 mm bottom plate."""
    bodies = [_plate("Part_1", "Bottom_Plate", (0, 0, 0), (400, 400, 30)),
              _plate("Part_2", "Y_Panel", (0, 0, 30), (400, 2, 430)),
              _plate("Part_3", "mY_Panel", (0, 398, 30), (400, 400, 430)),
              _plate("Part_4", "Z_Panel", (0, 2, 30), (2, 398, 430)),
              _plate("Part_5", "mZ_Panel", (398, 2, 30), (400, 398, 430))]
    pairs = [["Part_1", p] for p in ("Part_2", "Part_3", "Part_4", "Part_5")]
    return {"bodies": bodies, "neighbours": pairs, "up": "z"}


def test_the_rules_reader_never_makes_every_body_solid_on_a_shell_ask():
    spec = R.rules_read([{"text": SHELL_ASK}], panels_and_a_thick_plate())
    t = MS.treatments(spec)
    assert "solid" not in t.values() and "solid_hex" not in t.values()
    assert MS.mesh_as(spec) in ("", "shell")


def test_a_keep_solid_sentence_on_its_own_follows_the_shell_ask_before_it():
    facts = panels_and_a_thick_plate()
    for text in ("Shell model, 6 mm. Keep the thick regions solid.", "Shell model.\nThick parts stay solid."):
        t = MS.treatments(R.rules_read([{"text": text}], facts))
        assert "solid" not in t.values(), text
    spec = R.rules_read([{"text": "Shell the panels. Keep everything else solid."}], facts)
    t = MS.treatments(spec)
    assert t.get("Part_1") == "solid" and all(t.get(f"Part_{k}") == "shell" for k in range(2, 6))
    # with no shell asked anywhere, a solid ask is a solid as before
    t = MS.treatments(R.rules_read([{"text": "Keep it all solid, 3 mm tets."}], facts))
    assert set(t.values()) == {"solid"}


def test_the_named_plate_is_kept_solid_and_hexa_when_said():
    facts = panels_and_a_thick_plate()
    spec = R.rules_read([{"text": "shells on the panels, a hexa bottom plate"}], facts)
    t = MS.treatments(spec)
    assert t.get("Part_1") == "solid_hex"
    assert all(t.get(p) == "shell" for p in ("Part_2", "Part_3", "Part_4", "Part_5"))
    spec = R.rules_read([{"text": "Shell the panels, keep the bottom plate solid"}], facts)
    t = MS.treatments(spec)
    assert t.get("Part_1") == "solid" and t.get("Part_2") == "shell"


# ------------------------------------------------------------------ the spec and the settled choice ------------
def _all(treatment: str) -> dict:
    spec = MS.empty()
    spec["bodies"] = {f"Part_{k}": {"treatment": treatment} for k in range(1, 6)}
    return spec


def test_a_spec_reading_every_body_solid_never_turns_a_shell_ask_solid():
    assert SPEC.run_mesh_as(_all("solid"), "shell", edited=False, texts=[SHELL_ASK]) == "shell"
    assert SPEC.run_mesh_as(_all("solid"), "mixed", edited=False, texts=[]) == "mixed"
    # the user set it on the card: their click stands
    assert SPEC.run_mesh_as(_all("solid"), "shell", edited=True, texts=[SHELL_ASK]) == "solid"


def test_a_spec_shell_stands_only_where_the_words_or_clicks_back_it():
    shell = _all("shell")
    assert SPEC.run_mesh_as(shell, "solid", edited=False, texts=[SHELL_ASK]) == "shell"
    assert SPEC.run_mesh_as(shell, "solid", edited=True, texts=[]) == "shell"
    assert SPEC.run_mesh_as(shell, "solid", edited=False, texts=["6 mm elements"]) == "solid"
    assert SPEC.run_mesh_as(MS.empty(), "shell", edited=False, texts=[]) == "shell"


def test_a_shell_run_drops_treatments_that_kept_no_body_a_shell():
    spec = _all("solid")
    spec["options"] = {"global_size_mm": 6.0}
    out = SPEC.for_shell_run(spec)
    assert MS.treatments(out) == {} and out["options"] == {"global_size_mm": 6.0}
    assert MS.treatments(spec)            # (the input is not changed)
    mixed = _all("shell")
    mixed["bodies"]["Part_1"]["treatment"] = "solid_hex"
    assert SPEC.for_shell_run(mixed) == mixed


# ------------------------------------------------------------------ what the plan and the stage say ------------
def test_the_plan_says_what_is_kept_solid_in_one_sentence():
    from meshpipeline.agents.intake.flow import fea_submission

    said = [{"role": "user", "content": SHELL_ASK},
            {"role": "assistant", "content": f"{gcf.CONFIRMED_MARK} {gcf.FEA_LEAD}, {sc.SHELL_HEAD} for Nastran."}]
    request = fea_submission(said, engine="gmsh", engine_params={})["request_txt"]
    assert sc.KEPT_SOLID_PLAN in request
    assert sc.TET_WORDS.findall(request) == []          # (the executor's guard: a shell plan names no tetrahedra)
    solid = [{"role": "assistant", "content": f"{gcf.CONFIRMED_MARK} {gcf.FEA_LEAD}, Part size: 1 x 1 x 1 mm."}]
    assert sc.KEPT_SOLID_PLAN not in fea_submission(solid, engine="gmsh", engine_params={})["request_txt"]


def test_the_stage_names_the_bodies_kept_solid():
    assert sc.kept_bodies_words([]) == ""
    assert sc.kept_bodies_words(["Bolt_1"]) == ("Bolt_1 is kept as solid elements in the same mesh: no wall of it is "
                                                "a plate.")
    assert sc.kept_bodies_words(["Bolt_1", "Bolt_2"]).startswith("Bolt_1 and Bolt_2 are kept as solid")
    summary = {"keeps_bodies": ["Part_1"], "left_out": {"whole": ["Part_1"], "thick": 0, "volume_share": 0.6},
               "solid_regions": [{"body": "Part_1", "whole": True, "volume_share": 0.6}]}
    kept, left = sc._kept_and_left(summary)
    assert kept.startswith("Part_1 is kept as solid") and left == ""


# ------------------------------------------------------------------ the shell run of an assembly ---------------
def _record(*verdicts: str) -> dict:
    return {"bodies": [{"body": f"Part_{k}", "verdict": v} for k, v in enumerate(verdicts, start=1)],
            "surface_faces": 12}


def test_bodies_with_no_plate_are_kept_solid_beside_the_shells():
    from meshpipeline.engines import shell_run

    assert shell_run.solid_bodies_to_keep(_record("solid", "shell", "shell", "mixed")) == ["Part_1"]
    assert shell_run.solid_bodies_to_keep(_record("solid")) == []                  # one body: MIXED-12's own
    assert shell_run.solid_bodies_to_keep(_record("solid", "solid")) == []         # nothing to shell
    said = MS.empty()
    said["bodies"] = {"Part_1": {"treatment": "solid_hex"}}
    assert shell_run.solid_bodies_to_keep(_record("solid", "shell", "solid"), said) == ["Part_3"]
    assert shell_run.kept_bodies_why(["Part_1"]).startswith("Part_1: no wall of it is a plate")


def test_the_shell_run_hands_the_kept_bodies_to_the_bodies_route(tmp_path, monkeypatch):
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import body_treatment as BT
    from meshpipeline.engines import shell_run

    monkeypatch.setattr(ms, "extract_file", lambda step, out, **kw: _record("solid", "shell", "shell"))
    seen: dict = {}

    def bodies_route(ws, step, **kw):
        seen.update(kw)
        return {"made": True}

    monkeypatch.setattr(BT, "run", bodies_route)
    assert shell_run.run(tmp_path, tmp_path / "part.step", mm_per_unit=1.0) == {"made": True}
    assert MS.treatments(seen["spec"]) == {"Part_1": "solid"}
    assert seen["told_first"] == [shell_run.kept_bodies_why(["Part_1"])]
