# Responsibility: Addendum 2's engineer proof: faces picked on the part and pictures pasted in the chat reach the engineer with the user's words - the picked faces as its own face ids plus a picture with them highlighted, the pasted pictures as images - and both are kept in the job record with that message.
# Boundaries: a real gmsh scene of a synthetic plate; recorded model replies; no database, no object store.
# Collaborates with: meshpipeline.engineer.session, meshpipeline.engineer.scene, meshpipeline.application.engineer_chat, tests/unit/engineer/recorded.py.
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json

import pytest

from meshpipeline.engineer.ports import Recorded, reply

pytestmark = pytest.mark.skipif(not importlib.util.find_spec("gmsh"), reason="gmsh")

#: a 1 x 1 PNG (what a pasted screenshot is, to the session: bytes with a picture type)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _holes(s):
    faces = s._ensure_scene().facts["faces"]
    return [f for f in faces if f.get("kind") == "Cylinder"][:2]


def _sig(f):
    """The console's face map signature of a face (metres), as face_pick.verify keeps it."""
    return {"area_m2": f["area_mm2"] / 1e6, "centroid_m": [v / 1000 for v in f["centre_mm"]],
            "normal": f.get("outward_normal") or [0, 0, 1]}


def _user_message(messages):
    return [m for m in messages if m.get("role") == "user"][-1]


def _session(tmp_path, eng):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, session
    return session(tmp_path, SP.plate_with_holes(tmp_path), eng, checker_passes())


def test_two_picks_and_make_these_coarser_reach_the_engineer_and_the_plan_names_them(tmp_path):
    from tests.unit.engineer.recorded import derived

    from meshpipeline.application.engineer_chat import _picks
    seen = {}

    def answer(messages):
        mine = _user_message(messages)
        seen["content"] = mine["content"]
        text = mine["content"][0]["text"]
        ids = [p["face"] for p in json.loads(text.split("They picked: ", 1)[1].split("\n", 1)[0])]
        seen["ids"] = ids
        return reply(("set_size", {"where": ids, "size_mm": 4.0, "sources": {"size_mm": derived("coarser: 2x")}}),
                     ("reply", {"message": "I'll make the two holes you picked coarser, about 4 mm there.",
                                "plan": f"{ids[0]}, {ids[1]} at 4 mm (targets)"}))
    eng = Recorded([answer])
    s = _session(tmp_path, eng)
    holes = _holes(s)
    faces = [{"id": f"Face_{i}", "label": f"Face {i} · round Ø5.5 mm", "sig": _sig(f)} for i, f in enumerate(holes, 90)]
    out = asyncio.run(s.talk("make these coarser", picks=_picks(faces, "make these coarser")))

    want = [f["id"] for f in holes]
    # the console's ids were not the engineer's: the faces were matched by area and centre
    assert seen["ids"] == want
    # the words, the ids and one picture with the picked faces highlighted
    images = [p for p in seen["content"] if p.get("type") == "image_url"]
    assert len(images) == 1 and images[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "highlighted" in seen["content"][0]["text"]
    # the plan names those two faces
    # (the places said in words: the user never sees a face id - live run 4)
    assert out.messages == ["I'll make the two holes you picked coarser, about 4 mm there."]
    assert s.s["controls"][-1]["where"] == want and want[0] in s.s["card_plan"]
    # the record keeps the picks and the picture with the message
    said = [c for c in s.s["chat"] if c["role"] == "user"][-1]
    assert [p["face"] for p in said["picks"]] == want and said["picks"][0]["picked_as"] == "Face_90"
    assert said["pictures"] == ["user_t1_picked.png"]
    assert (s.dir / "pictures" / "user_t1_picked.png").stat().st_size > 1000


def test_a_pasted_picture_goes_to_the_model_as_an_image_and_into_the_record(tmp_path):
    seen = {}

    def answer(messages):
        seen["content"] = _user_message(messages)["content"]
        return reply(("reply", {"message": "I see the screenshot: the corner you circled. I'll refine there."}))
    s = _session(tmp_path, Recorded([answer]))
    asyncio.run(s.talk("this area looks bad", images=[{"name": "shot.png", "mime": "image/png", "data": PNG},
                                                      {"name": "notes.pdf", "mime": "application/pdf", "data": b"x"}]))
    images = [p for p in seen["content"] if p.get("type") == "image_url"]
    assert [i["image_url"]["url"] for i in images] == ["data:image/png;base64," + base64.b64encode(PNG).decode()]
    assert "pasted or attached" in seen["content"][0]["text"]
    said = [c for c in s.s["chat"] if c["role"] == "user"][-1]
    assert said["pictures"] == ["user_t1_1.png"]
    assert (s.dir / "pictures" / "user_t1_1.png").read_bytes() == PNG
    # the saved thread never keeps the bytes; the record's pictures folder does
    s.save()
    assert "base64" not in json.dumps(s.s["messages"])
    # and the record that travels to another worker carries the picture
    import tarfile

    from meshpipeline.engineer import record as REC
    tar = REC.pack(s.dir, tmp_path / "record.tar.gz")
    with tarfile.open(tar) as t:
        assert "pictures/user_t1_1.png" in t.getnames()


def test_the_worker_reads_the_pasted_pictures_from_the_store(monkeypatch):
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.contracts import object_storage

    class _Store:
        def get_bytes(self, *, object_key):
            assert object_key == "sessions/S1/attachments/0123456789abcdef/file"
            return PNG
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store())
    got = EC._pictures("S1", [{"id": "0123456789abcdef", "kind": "image", "mime": "image/png", "name": "a.png"},
                              {"id": "fedcba9876543210", "kind": "image", "mime": "application/pdf"}])
    assert got == [{"name": "a.png", "mime": "image/png", "data": PNG}]
