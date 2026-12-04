"""WORD-tmp9, second pass: a mesher's own error text never reaches a user - not in a step-aside reason, a refusal, a
staging note, a wrap note or a chat reply. Real messages from the lab's failure rows go in; plain words come out."""
from __future__ import annotations

import asyncio
import re
import uuid
from types import SimpleNamespace

import pytest

from meshpipeline.contracts import display_names as DN
from meshpipeline.contracts import engine_text as ET
from meshpipeline.contracts import failure_cause as FC
from meshpipeline.pipeline import cfd_wrap as cw
from meshpipeline.pipeline import engine_fallback as lad

_TOOL = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(t) for t in DN.TOOL_NAMES) + r"|hxt|tetwild)(?![\w-])", re.I)
_CODE = re.compile(r"Exception|Error:|Traceback|::|\(\)|0x[0-9a-f]{4}|\.inp\b|\[[A-Z_]+\]")

#: (what a mesher wrote, what the user reads) - the first two are the 4 Dec stops
REAL = [
    ("gmsh stopped: Exception: PLC Error: Two facets intersect at point (56.01, 16.66, 0.76)",
     "the wall mesh crossed itself at one spot"),
    ("gmsh stopped: Exception: PLC Error:  A segment and a facet intersect at point (0.104,0.39,-0.146)",
     "the wall mesh crossed itself at one spot"),
    ("Invalid boundary mesh (overlapping facets) on surface 12 surface 14",
     "the wall mesh overlapped itself where two faces meet"),
    ("gmsh stopped: Exception: Could not recover boundary mesh: error 2",
     "the volume fill could not keep the wall mesh as its boundary"),
    ("Error: Geom_RectangularTrimmedSurface::U parameters out of range",
     "a curved face of the CAD could not be read where it is trimmed"),
    ("stopped: MemoryError: ", "it ran out of memory"),
    ("[vmtk] stopped: Segmentation fault (core dumped)", "the mesher crashed"),
    ("RuntimeError: std::vector::_M_range_check: __n (which is 7) >= this->size() (which is 7)", ET.OWN_ERROR),
    ("Traceback (most recent call last): File \"x.py\", line 3, in <module>", ET.OWN_ERROR),
    ("[GMSH] no mesh.inp - gmsh stopped: ValueError: bad tag", ET.OWN_ERROR),
]


def _plain(text: str) -> None:
    assert not _TOOL.search(text), text
    assert not _CODE.search(text), text


@pytest.mark.parametrize("raw,said", REAL)
def test_a_real_mesher_message_reads_as_plain_words(raw, said):
    assert ET.plain_reason(raw) == said
    _plain(FC.clean_reason(raw))


def test_our_own_sentences_keep_their_words():
    ours = ("the input surface self-intersects in 2 places - first near x=191, y=209, z=-48 mm. Close the gap "
            "(MeshLab's self-intersecting-face selection, then Close Holes) - or export it again from the source model")
    assert FC.clean_reason(ours) == ours
    assert FC.clean_reason("[Errno 28] No space left on device") == "No space left on device"
    assert FC.clean_reason("its first layer sat under much thinner cells") == "its first layer sat under much thinner cells"


def test_a_tool_name_in_a_sentence_becomes_what_it_builds():
    assert ET.plain_reason("snappyHexMesh left 3 cells inverted") == "A snapped cube mesh left 3 cells inverted"
    assert ET.without_tool_names("mesh it with snappyHexMesh or cfMesh, which take any mix") == \
        "mesh it with a snapped cube mesh or an even-layer cube mesh, which take any mix"
    assert ET.without_tool_names("a snappyHexMesh mesh") == "a snapped cube mesh"
    assert ET.without_tool_names("an OpenFOAM mesh and a Fluent .msh") == "an OpenFOAM mesh and a Fluent .msh"
    assert ET.without_tool_names("the frontal area is 2 m2") == "the frontal area is 2 m2"


def _step_aside(reason: str) -> dict:
    return {"job_id": "j", "engine": "bodyfit", "purpose": "external_cfd", "input_kind": "solid-body",
            "dimensionality": "3D", "engine_params": {}, "request_txt": "External CFD mesh.", "retry_count": 1,
            "executor_success": False, "executor_failed_gate": "finalize", "executor_failure_cause": "engine_crashed",
            "executor_failure_facts": {"engine": "hex core", "stepped_aside": True, "reason": reason,
                                       "meshers_started": 1}}


@pytest.mark.parametrize("raw,said", REAL[:4])
def test_the_step_aside_reason_and_its_switch_note_are_plain(raw, said):
    failure = lad.classify(_step_aside(raw))
    assert failure is not None and failure.reason == f"it stepped aside: {said}"
    note = lad.switch_note("bodyfit", "snappy", failure)
    _plain(note)
    assert said in note


def test_a_refusal_the_result_says_is_plain():
    for cause in ("not_built", "engine_crashed", "engine_timed_out"):
        what, _ = FC.describe(cause, {"engine": "vmtk", "reason": REAL[0][0]})
        _plain(what)
    what, _ = FC.describe("not_built", {"engine": "snappy", "reason": REAL[0][0]})
    assert what.startswith("No mesh was built: the snapped cube mesh could not prepare its input") and REAL[0][1] in what


def test_the_staging_note_and_the_wrap_note_are_plain():
    from meshpipeline.agents.builder.agent import _staging_note
    note = _staging_note(SimpleNamespace(engine="vmtk"),
                         SimpleNamespace(facts={"reason": "[VMTK] stopped: RuntimeError: vtkPolyData::GetPoint"}))
    _plain(note)
    assert note.startswith("The tube mesh could not prepare its input") and ET.OWN_ERROR in note
    note = cw.step_note("bodyfit", "snappy", REAL[0][0])
    _plain(note)
    assert REAL[0][1] in note


# ---- the chat: the model's own words leave without a tool's name; the user's are kept ----------------------------
def test_a_chat_reply_names_no_tool_and_keeps_its_sentence():
    from meshpipeline.api.schemas.chat import ChatResponse
    r = ChatResponse(session_id=uuid.uuid4(), reply="I'd mesh this with snappyHexMesh. cfMesh would also work. Gmsh's "
                                                   "tets are another way. OK?",
                     then={"reply": "Use VMTK for the tube?", "choices": []})
    assert r.reply == ("I'd mesh this with a snapped cube mesh. An even-layer cube mesh would also work. The tetrahedral or shell "
                       "mesh's "
                       "tets are another way. OK?")
    assert r.then["reply"] == "Use a tube mesh for the tube?"


def test_the_stored_reply_names_no_tool_and_the_users_turn_is_kept():
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    s = SimpleNamespace(messages=[])
    repo = SessionRepository()

    async def get_internal(db, sid):
        return s
    repo.get_internal = get_internal                                              # type: ignore[method-assign]
    asyncio.run(repo.append_message(None, uuid.uuid4(), "user", "use cfMesh please"))
    asyncio.run(repo.append_message(None, uuid.uuid4(), "assistant", "cfMesh it is."))
    assert [m["content"] for m in s.messages] == ["use cfMesh please", "An even-layer cube mesh it is."]
    from meshpipeline.agents.intake.vocabulary import engines_named_in
    assert engines_named_in(s.messages[0]["content"]) == ["cfmesh"]          # the typed name still finds its engine
