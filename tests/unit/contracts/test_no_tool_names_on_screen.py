"""WORD-tmp9: no tool name anywhere a user reads an engine - its label, what it builds, the switch notes, the wrap's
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


def test_three_whole_sentences_read_right():
    """The owner reads sentences, not labels: a chat reply, a switch note and a delivered note, word for word."""
    from meshpipeline.contracts.engine_text import without_tool_names
    assert without_tool_names("I'd mesh this with snappyHexMesh. cfMesh would also work.") == \
        "I'd mesh this with a snapped cube mesh. An even-layer cube mesh would also work."
    fail = lad.Failure(kind="ENGINE", cause="engine_crashed", reason="it stopped before it finished the mesh")
    assert lad.switch_note("bodyfit", "snappy", fail) == (
        "Hex core could not mesh this shape: it stopped before it finished the mesh. Trying a snapped cube mesh next "
        "- same boundaries, same units, same settings you approved.")
    rec = {"attempts": [{"attempt": 1, "engine": "vmtk", "reason": fail.reason},
                        {"attempt": 2, "engine": "cfmesh", "kind": "passed"}],
           "switches": [{"from": "vmtk", "to": "cfmesh", "reason": fail.reason, "changes": []}], "delivered_by": "cfmesh"}
    assert lad.delivered_note(rec) == (
        "The first engine, the tube mesh, could not mesh this shape (it stopped before it finished the mesh), so this "
        "mesh was built with an even-layer cube mesh - same boundaries, same units, same settings you approved.")


def test_the_two_cube_meshes_are_told_apart_and_typed_names_find_them():
    from meshpipeline.agents.intake.vocabulary import engines_named_in
    assert engine_label("snappy") == "snapped cube mesh" and engine_label("cfmesh") == "even-layer cube mesh"
    for said, key in (("use even-layer cube mesh", "cfmesh"), ("use snapped cube mesh", "snappy"),
                      ("use cfMesh", "cfmesh"), ("use snappyHexMesh", "snappy")):
        assert engines_named_in(said) == [key], said
    assert not any("second" in v for v in (*DN.MESH_ENGINES.values(), *DN.MESH_ENGINE_BUILDS.values()))


def test_the_meshers_raw_output_never_reaches_a_screen():
    """The attempt's raw output ("[SNAPPY] snappyHexMesh polyMesh cells=... fatal=[]") is the builder's and the
    training export's, never the user's: no API route, no event and no console code carries it (fb3 lab, 4 Dec)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    raw = re.compile(r"executor_?[oO]utput")
    where = [root / "src" / "meshpipeline" / "api", root / "src" / "meshpipeline" / "events",
             root / "apps" / "console", root / "ui" / "js", root / "packages" / "hexera-api-client"]
    seen = [str(p.relative_to(root)) for d in where if d.exists() for p in d.rglob("*")
            if p.is_file() and p.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".vue"}
            and "node_modules" not in p.parts and raw.search(p.read_text(errors="ignore"))]
    assert seen == []
    assert (root / "src" / "meshpipeline" / "api").exists() and (root / "apps" / "console").exists()


def test_a_typed_tool_name_still_finds_its_engine():
    from meshpipeline.agents.intake.vocabulary import ENGINE, engines_named_in, to_key
    assert to_key(ENGINE, "snappyHexMesh") == "snappy" and to_key(ENGINE, "cfMesh") == "cfmesh"
    assert to_key(ENGINE, "Gmsh") == "gmsh" and to_key(ENGINE, "VMTK") == "vmtk"
    assert engines_named_in("please mesh it with snappyHexMesh") == ["snappy"]
    assert engines_named_in("use cfMesh") == ["cfmesh"]
    # the plain names are descriptions too: a sentence that only describes a mesh names no engine
    assert engines_named_in("I want a cube mesh around the car with wall layers") == []
    assert engines_named_in("use cube mesh.") == ["snappy"]
