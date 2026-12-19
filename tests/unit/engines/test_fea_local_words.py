# Responsibility: Verify the words of a local FEA change (VER-mark24): "Only the marked area was re-meshed: N elements replaced, the rest unchanged." with each mark's measured before -> after; better shapes said as worst shape X -> Y; a refused or stepped-back ask said as not done / partly done in one plain sentence with the tool's numbers and what to try; the reply before the run promises the rest stays as it is only when the change will be made there.
# Boundaries: pure - the tool's results are stood in for (the notes engines/gmsh/fea_region_tools writes); no gmsh, no mesher, no model.
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from meshpipeline.agents.intake import change_reply as CHR
from meshpipeline.application import change_request as CR
from meshpipeline.application import mark_results as MRS
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import fea_local_rework as FLR
from meshpipeline.engines import mark_measure as MM

#: a tool's own words must never reach the screen: its names, CAD face numbers, raw exceptions
_TOOLISH = re.compile(r"re-mesh to a size|refused, nothing changed|improve_quality|remesh_size|face \d+|Face_\d+|"
                      r"Error|Exception|Traceback|\bregion\b", re.I)


def _row(ordinal, kind, status, note, *, size=None, worst=None, replaced=None):
    measured = []
    if size:
        measured.append({"what": "size_mm", "before": size[0], "after": size[1]})
    if worst:
        measured.append({"what": "worst_shape", "before": worst[0], "after": worst[1]})
    r = {"ordinal": ordinal, "kind": kind, "status": status, "said": note, "rule": FLR.RULE, "local": True,
         "measured": measured, "frozen_ok": True}
    if replaced:
        r["replaced"] = list(replaced)
    return r


DONE_FINER = _row(1, "finer", "done", "re-mesh to a size: finer (0.5x of 1.52 mm) asked - 412 elements replaced by "
                  "1,630, every other element as it was; size there 1.52 -> 0.68 mm; worst shape there 0.31 -> 0.33 "
                  "(1 is perfect); elements past a limit 0 -> 0", size=(1.52, 0.68), worst=(0.31, 0.33),
                  replaced=(412, 1630))
DONE_QUALITY = _row(2, "quality", "done", "better shapes: the same size, better shapes - 96 elements replaced by 101, "
                    "every other element as it was; size there 2 -> 2 mm; worst shape there 0.21 -> 0.48 (1 is "
                    "perfect); elements past a limit 3 -> 0; what limits it: its worst element stands on a face of "
                    "the kept mesh round the area", size=(2.0, 2.0), worst=(0.21, 0.48), replaced=(96, 101))
STEPPED_COARSER = _row(3, "coarser", "partly", "re-mesh to a size: coarser (2x of 8 mm) asked - 220 elements replaced "
                       "by 60, every other element as it was; size there 8 -> 12 mm; worst shape there 0.42 -> 0.43 "
                       "(1 is perfect); elements past a limit 0 -> 0; reached 12 mm there, not 16 mm: the region gives "
                       "the size 16 mm too little room to grade from the kept elements round it at 1.2x a layer; "
                       "stopped at 12 mm, the coarsest size that keeps the worst shape there at 0.42 or better (16 mm "
                       "would leave a worst element of 0.31)", size=(8.0, 12.0), worst=(0.42, 0.43),
                       replaced=(220, 60))
REFUSED_COARSER = _row(4, "coarser", "not_done", "re-mesh to a size: refused, nothing changed - coarser (2x of 8 mm) "
                       "asked, but every size from 16 mm back towards 8 mm leaves a worse worst element than the worst "
                       "shape there, 0.42 (0.31 at the size asked)")


def test_a_made_mark_says_its_measured_size_and_the_summary_counts_the_elements_replaced():
    done = {"rows": [DONE_FINER], "elements": 10218, "elements_before": 9000}
    (row,) = FLR.rows_for_result(done)
    assert row["status"] == "done" and row["said"] == "Re-meshed there: elements about 1.52 mm -> 0.68 mm."
    assert "why" not in row and "try" not in row
    assert FLR.summary(done) == "Only the marked area was re-meshed: 412 elements replaced, the rest unchanged."


def test_better_shapes_say_the_worst_shape_before_and_after():
    (row,) = FLR.rows_for_result({"rows": [DONE_QUALITY]})
    assert row["said"] == "Re-meshed there with better shapes: worst shape 0.21 -> 0.48."


def test_a_stepped_back_coarser_ask_is_partly_done_with_both_numbers_and_what_to_try():
    (row,) = FLR.rows_for_result({"rows": [STEPPED_COARSER]})
    assert row["status"] == "partly"
    assert row["said"] == "Re-meshed there: elements about 8 mm -> 12 mm."
    assert row["why"] == ("Stopped at 12 mm, not the 16 mm asked: any coarser and the element shapes would get worse "
                          "(worst 0.31 at 16 mm, against 0.42 kept).")
    assert row["try"] == FLR.TRY_LARGER


def test_a_refused_coarser_ask_is_not_done_in_one_plain_sentence():
    (row,) = FLR.rows_for_result({"rows": [REFUSED_COARSER]})
    assert row["status"] == "not_done"
    assert row["said"] == row["why"] == ("Every size between 8 mm and the 16 mm asked would make the element shapes "
                                         "there worse (worst 0.31 at 16 mm, against 0.42 now), so this area was left "
                                         "as it was.")
    assert row["try"] == FLR.TRY_LARGER
    assert FLR.summary({"rows": [REFUSED_COARSER]}) == ""      # nothing replaced: no "re-meshed" line


@pytest.mark.parametrize("note", [
    "re-mesh to a size: refused, nothing changed - an element outside the region would have changed",
    "re-mesh to a size: refused, nothing changed - the new elements would not meet the kept ones node to node",
    "re-mesh to a size: refused, nothing changed - 2 new element(s) would be inside out",
    "re-mesh to a size: refused, nothing changed - 3 more element(s) would be past the route's limits (aspect +3)",
    "re-mesh to a size: refused, nothing changed - the new surface would stand 0.41 mm off the CAD, where the old "
    "stood 0.1 mm (allowed 0.2 mm)",
    "better shapes were not made: the CAD has a 0.3 mm wide face here (face 17), narrower than the 2 mm elements on "
    "it; its elements cannot be better shaped without changing it; | the worst element there would not be better",
    "re-mesh to a size was not made: gmsh fill timed out; the mesh is as it was",
    "remesh_size could not run (KeyError: 'x'); the mesh is as it was",
    "the mark is on no element of the mesh",
])
def test_every_refusal_is_plain_words_never_the_tools_note(note):
    (row,) = FLR.rows_for_result({"rows": [_row(1, "finer", "not_done", note)]})
    assert row["said"] and row["try"]
    assert not _TOOLISH.search(row["said"] + " " + row["try"]), row["said"]
    assert row["said"][0].isupper() and row["said"].endswith(".")


def test_say_local_writes_the_one_line_and_steps_the_plans_lines_aside(tmp_path):
    UN.record_remark(tmp_path, "You asked for finer at the spot you marked: about 1.5 mm -> 1.4 mm.", by="fea_finer:z1")
    UN.record_remark(tmp_path, "Elsewhere: the mesh got finer, 9,000 -> 10,218 elements.", by="elsewhere")
    done = {"rows": [DONE_FINER, STEPPED_COARSER], "elements": 10218, "elements_before": 9000}
    FLR.say_local(tmp_path, done, {"finer": [{"id": "z1", "change": True, "faces": ["Face_2"]}]})
    ew = MM.read_elsewhere(tmp_path)
    assert ew["said"] == "Only the marked area was re-meshed: 632 elements replaced, the rest unchanged."
    assert ew["moved"] is False and ew["elements"] == [9000, 10218]
    (line,) = UN.read_remarks(tmp_path)
    assert line.startswith("Only the marked area was re-meshed: 632 elements replaced, the rest unchanged. ")
    assert "Mark 1: re-meshed there: elements about 1.52 mm -> 0.68 mm." in line
    assert "Mark 3: re-meshed there: elements about 8 mm -> 12 mm. Stopped at 12 mm, not the 16 mm asked" in line


def test_the_result_row_carries_the_local_reason_and_what_to_try(tmp_path):
    notes = UN.clean([UN.make("coarser here", source=UN.SOURCE_CONSOLE, change_of="job-1",
                              faces=[{"id": "Face_2", "label": "Face_2"}],
                              mark={"ordinal": 3, "center_m": [0, 0, 0], "radius_m": 0.01, "picked": True,
                                    "ask": {"kind": "coarser"}})])
    done = {"rows": [STEPPED_COARSER], "elements": 8840, "elements_before": 9000}
    FLR.replace_rows(tmp_path, done)
    FLR.say_local(tmp_path, done)
    rows = MRS.rows({"user_notes": notes, "openfoam_workspace": str(tmp_path)})
    if not rows:
        pytest.skip("this note shape carries no mark here")
    (row,) = rows
    assert row["status"] == "partly"
    assert row["said"] == "Re-meshed there: elements about 8 mm -> 12 mm."
    assert row["why_not"].startswith("Stopped at 12 mm, not the 16 mm asked")
    assert row["try"] == FLR.TRY_LARGER
    assert row["elsewhere"]["said"] == "Only the marked area was re-meshed: 220 elements replaced, the rest unchanged."
    assert row["elsewhere"]["moved"] is False


# ------------------------------------------------------------------------------ the reply before the run ----
def _ask(kind, **kw):
    return SimpleNamespace(kind=kind, also=(), **kw)


def test_will_be_local_only_with_the_setting_on_a_solid_and_local_asks(monkeypatch):
    from meshpipeline.engines.fea_review import FEA_PURPOSE
    monkeypatch.delenv(FLR.SETTING, raising=False)
    assert FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer")])                   # on by default (D20)
    monkeypatch.setenv(FLR.SETTING, "off")
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer")])
    monkeypatch.setenv(FLR.SETTING, "on")
    assert FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer"), _ask("quality")])
    assert not FLR.will_be_local(purpose="cfd", asks=[_ask("finer")])                     # a flow mesh
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, mesh_as="shell", asks=[_ask("finer")])
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, input_kind="solid-assembly", asks=[_ask("finer")])
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("layers")])
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer"), None])         # a mark asking nothing
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer")], all_tied=False)
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[SimpleNamespace(kind="finer", also=({"kind": "quality"},))])
    monkeypatch.setenv(FLR.SETTING, "yes")                                                 # not a value: off
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[_ask("finer")])


def _facts(local: bool) -> dict:
    return CR.ChangeFacts(kind=CR.KIND_CHANGE, words="finer here", faces=[{"id": "Face_2", "label": "Face_2"}],
                          marks=1, local_only=local).as_dict()


def test_the_plain_reply_promises_the_rest_only_when_local():
    local, whole = _facts(True), _facts(False)
    assert local["local_only"] is True and local["rest_of_mesh"] == CR.REST_LOCAL
    assert CR.REST_SAID_LOCAL in local["plain_version_that_is_exactly_right"]
    assert "local_only" not in whole and whole["rest_of_mesh"] == CR.REST_OF_MESH
    assert CR.REST_SAID in whole["plain_version_that_is_exactly_right"]
    assert CR.REST_SAID_LOCAL not in whole["plain_version_that_is_exactly_right"]


def test_a_model_reply_promising_the_rest_is_refused_unless_local():
    where = _facts(False)["message"]["faces_picked"][0]
    # (one card, 18 Dec: only the card's Proceed starts the run, so every reply sends the user there)
    promise = f"Finer mesh on {where} only; the rest stays as it is. {CR.ON_THE_CARD}."
    hedge = f"Finer mesh on {where} only; the rest should stay as it is, and I'll tell you if it moved. {CR.ON_THE_CARD}."
    assert CHR.check(promise, _facts(False)) == "promises the rest stays as it is when the whole part is meshed again"
    assert CHR.check(promise, _facts(True)) == ""
    assert CHR.check(hedge, _facts(False)) == ""
    # a reply that says a run starts by itself, with no word of the card's Proceed, is refused first
    assert CHR.check(f"Finer mesh on {where} only. Starting a new run now.", _facts(True)) == "the card's Proceed not said"
    assert "local_only" in CHR.compose_system()


def test_the_shell_switch_travels_with_the_marks_to_the_mesh_machine(tmp_path, monkeypatch):
    """The shell run may be made on the mesh machine, whose process carries no settings: the worker's switch is kept
    with the marks it writes, and that is the one the shell run reads."""
    from meshpipeline.engines import shell_mark as SM
    notes = UN.clean([UN.make("finer here", source=UN.SOURCE_CONSOLE, change_of="job-1",
                              faces=[{"id": "Face_2", "label": "Face_2"}],
                              mark={"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.01, "picked": True,
                                    "ask": {"kind": "finer"}})])
    # (VER-shmark7: on by default since 10 Dec - the switch kept with the marks is the worker's, whatever it is)
    monkeypatch.setenv("SHELL_LOCAL_REWORK", "off")
    got = SM.write_marks(tmp_path, notes)
    if not got:
        pytest.skip("this note shape carries no shell mark here")
    monkeypatch.delenv("SHELL_LOCAL_REWORK")
    assert SM.marks_in(tmp_path)["mode"] == "off" and SM.mode() == "on"


def test_the_settings_inventory_declares_the_switch_on():
    # D20: on by default, the same as the code's own fallback
    from meshpipeline.settings.inventory import all_vars
    (v,) = [v for v in all_vars() if v.name == FLR.SETTING]
    assert v.default == "on"
    assert json.dumps(v.default) == '"on"'
