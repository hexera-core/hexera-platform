"""WORD-tmp7: no tool name anywhere a user reads an engine - its label, what it builds, the switch notes, the wrap's
notes, the account of the attempts and the delivered line. Typed tool names still find their engine."""
from __future__ import annotations

import itertools
import re

import pytest

from meshpipeline.contracts import display_names as DN
from meshpipeline.engines.registry import ENGINE_CATALOG, engine_label, engine_names
from meshpipeline.pipeline import cfd_wrap as cw
from meshpipeline.pipeline import engine_fallback as lad

_TOOL = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(t) for t in DN.TOOL_NAMES) + r")(?![\w-])", re.I)
KEYS = sorted(set(engine_names()) | set(DN.MESH_ENGINES))


def _clean(text: str) -> None:
    hit = _TOOL.search(text)
    assert hit is None, (hit.group(0) if hit else "", text)


@pytest.mark.parametrize("key", KEYS)
def test_every_engine_word_is_plain(key):
    for text in (engine_label(key), engine_label(key, start=True), DN.engine_builds(key),
                 DN.display_name("mesh_engine", key), lad.engine_label(key, start=True)):
        _clean(text)
        assert text and text.lower() != key, text


def test_two_engines_never_read_the_same():
    assert len(set(DN.MESH_ENGINES.values())) == len(DN.MESH_ENGINES)
    assert len(set(DN.MESH_ENGINE_BUILDS.values())) == len(DN.MESH_ENGINE_BUILDS)


def test_every_switch_note_and_account_is_plain():
    fail = lad.Failure(kind="ENGINE", cause="engine_crashed", reason="it stopped before it finished the mesh")
    specs = {k: s for k, s in ENGINE_CATALOG.items() if s.implemented}
    for frm, to in itertools.permutations(sorted(specs), 2):
        changes = lad._kind_changes(specs[frm], specs[to])
        for text in (lad.switch_note(frm, to, fail), lad.switch_note(frm, to, fail, changes),
                     cw.step_note(frm, to, "its first layer sat under much thinner cells")):
            _clean(text)
            assert text[:1].isupper(), text
        rec = {"attempts": [{"attempt": 1, "engine": frm, "reason": fail.reason},
                            {"attempt": 2, "engine": to, "kind": "passed"}],
               "switches": [{"from": frm, "to": to, "reason": fail.reason, "changes": list(changes)}],
               "delivered_by": to}
        for text in [*lad.attempts_account(rec), lad.delivered_note(rec)]:
            _clean(text)


def test_the_next_attempts_levers_name_no_tool():
    for row in (*lad.GATE_LEVERS.values(), lad.HARD_NON_ORTHO_LEVERS, lad.LAYER_STACK_RELATIVE_LEVER):
        for words in row.values():
            _clean(words)


def test_the_run_box_engine_is_plain():
    from meshpipeline.events import meshing
    for key in KEYS:
        ev = meshing("builder", key, 60)
        _clean(str(getattr(ev, "data", {}).get("engine") or ""))


def test_a_typed_tool_name_still_finds_its_engine():
    from meshpipeline.agents.intake.vocabulary import ENGINE, engines_named_in, to_key
    assert to_key(ENGINE, "snappyHexMesh") == "snappy" and to_key(ENGINE, "cfMesh") == "cfmesh"
    assert to_key(ENGINE, "Gmsh") == "gmsh" and to_key(ENGINE, "VMTK") == "vmtk"
    assert engines_named_in("please mesh it with snappyHexMesh") == ["snappy"]
    assert engines_named_in("use cfMesh") == ["cfmesh"]
    # the plain names are descriptions too: a sentence that only describes a mesh names no engine
    assert engines_named_in("I want a cube mesh around the car with wall layers") == []
    assert engines_named_in("use cube mesh.") == ["snappy"]
