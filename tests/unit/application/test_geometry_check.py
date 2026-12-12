# Responsibility: Verify the geometry check's judgement-free plumbing - how the model's naming is
# merged onto the code's measurements, what the model is told, and what the user's confirmation
# becomes in the session the intake reads.
# Boundaries: pure functions only; no CAD, no rendering, no model, no database.
from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.api.v1.geometry import (
    ConfirmedOpening,
    ConfirmIn,
    confirmation_message,
    patches_from,
    with_declaration,
)
from meshpipeline.application import geometry_check as gc


def _facts():
    return {
        "body_kind": "pipe_wall", "input_kind": "body-surface", "flow": "internal",
        "size_mm": [1448.8, 1233.4, 539.3], "seed_point_mm": [119.7, 86.7, 0.0],
        "confidence": {"input_kind": 0.9, "openings": 0.72}, "notes": [],
        "openings": [
            {"id": 1, "name": "inlet", "role": "inlet", "shape": "circle", "diameter_mm": 466.2,
             "centroid_mm": [0.0, 0.0, 0.0], "normal": [-1, 0, 0], "confidence": 0.85},
            {"id": 2, "name": "outlet", "role": "outlet", "shape": "circle", "diameter_mm": 466.2,
             "centroid_mm": [1197.1, 867.2, 0.0], "normal": [0.36, 0.93, 0], "confidence": 0.6},
        ],
    }


class _Shot:
    def __init__(self, name, facing):
        self.name, self.facing = name, facing


# ------------------------------------------------------------------------------ merging ----
def test_the_model_names_the_stickers_and_the_code_keeps_the_positions():
    vision = {"part": "pipe elbow", "flow": "internal", "input_kind": "body-surface", "confidence": 0.9,
              "openings": [{"id": 2, "name": "inlet", "role": "inlet", "confidence": 0.9},
                           {"id": 1, "name": "outlet", "role": "outlet", "confidence": 0.9}]}
    p = gc._merge(_facts(), vision)
    by_id = {o["id"]: o for o in p["openings"]}
    assert by_id[2]["role"] == "inlet" and by_id[2]["centroid_mm"] == [1197.1, 867.2, 0.0]
    assert by_id[1]["role"] == "outlet" and by_id[1]["diameter_mm"] == 466.2
    assert p["part"] == "pipe elbow" and p["vision_available"] is True


def test_a_sticker_the_model_invents_is_ignored():
    vision = {"part": "x", "flow": "internal", "input_kind": "body-surface", "confidence": 0.5,
              "openings": [{"id": 9, "name": "ghost", "role": "inlet", "confidence": 1.0}]}
    p = gc._merge(_facts(), vision)
    assert [o["id"] for o in p["openings"]] == [1, 2]
    assert [o["name"] for o in p["openings"]] == ["inlet", "outlet"]


def test_the_kind_follows_the_model_only_when_it_is_clearly_surer():
    facts = _facts()
    unsure = {"part": "x", "flow": "external", "input_kind": "solid-body", "confidence": 0.3, "openings": []}
    assert gc._merge(facts, unsure)["input_kind"] == "body-surface"      # the code was surer (0.9)
    sure = dict(unsure, confidence=0.95)
    assert gc._merge(facts, sure)["input_kind"] == "body-surface"        # 0.95 is not 0.15 above 0.9
    facts["confidence"]["input_kind"] = 0.7
    p = gc._merge(facts, sure)
    assert (p["input_kind"], p["flow"]) == ("solid-body", "external")


def test_without_the_model_the_codes_names_stand_and_the_user_is_told():
    p = gc._merge(_facts(), {"error": "TimeoutError"})
    assert [o["name"] for o in p["openings"]] == ["inlet", "outlet"]
    assert p["vision_available"] is False
    assert any("unavailable" in n for n in p["notes"])


def test_the_model_is_told_the_sizes_the_guesses_and_which_stickers_face_each_picture():
    text = gc._facts_text(_facts(), [_Shot("overview", [1, 2]), _Shot("opening-1", [1])], "water through an elbow")
    assert "1449 x 1233 x 539 mm" in text
    assert "1: circle opening, 466 mm across" in text and "guessed inlet" in text
    assert "The user said: water through an elbow" in text
    assert "opening-1 (stickers facing the camera: 1)" in text


def _read_as_a_body():
    """The scout's facts for a closed lumen it read as a body in a flow: the openings it would have
    if the fluid flowed through it are kept beside the reading."""
    facts = _facts()
    facts.update(body_kind="single_solid", input_kind="solid-body", flow="external",
                 confidence={"input_kind": 0.6, "openings": 0.6}, seed_point_mm=None)
    return facts


def test_a_body_read_as_external_keeps_its_openings_for_a_flip_but_draws_no_stickers():
    """The e2e sweep's capped lumens (a tank, a blade passage, a hot-end) were read as bodies and their
    lids dropped, so the user who said "the fluid flows through it" had nothing to confirm and the
    intake refused. The openings stay on the proposal - the stage shows them once the flow is
    "through" - while the pictures and the model still see a body, unstickered, as before."""
    facts = _read_as_a_body()
    assert gc.stickered(facts) == []
    proposal = gc._proposal(facts, None)
    assert proposal["flow"] == "external"
    assert [o["role"] for o in proposal["openings"]] == ["inlet", "outlet"]
    text = gc._facts_text(facts, [_Shot("overview", [])], "")
    assert "Stickers:" not in text and "no stickers are drawn" in text
    # the internal reading draws them, as it always did
    assert [o["id"] for o in gc.stickered(_facts())] == [1, 2]


def test_a_model_that_says_the_fluid_flows_through_finds_the_kept_openings_waiting():
    vision = {"part": "coronary artery tree", "flow": "internal", "input_kind": "fluid-domain",
              "confidence": 0.9, "openings": []}
    proposal = gc._proposal(_read_as_a_body(), vision)
    assert (proposal["flow"], proposal["input_kind"]) == ("internal", "fluid-domain")
    assert [o["name"] for o in proposal["openings"]] == ["inlet", "outlet"]
    confirmed = ConfirmIn(input_kind="fluid-domain", flow="internal",
                          openings=[ConfirmedOpening(**{k: o[k] for k in ("id", "name", "role", "diameter_mm", "centroid_mm")})
                                    for o in proposal["openings"]])
    assert [p["type"] for p in patches_from(confirmed)] == ["inlet", "outlet", "wall"]


# ----------------------------------------------------------------------- confirmation ----
def _confirm():
    return ConfirmIn(input_kind="body-surface", flow="internal", part="pipe elbow",
                     openings=[ConfirmedOpening(id=1, name="inlet", role="inlet", diameter_mm=466.2,
                                                centroid_mm=[0.0, 0.0, 0.0]),
                               ConfirmedOpening(id=2, name="outlet", role="outlet", width_mm=120.0,
                                                height_mm=80.0, centroid_mm=[1197.1, 867.2, 0.0])],
                     seed_point_mm=[119.7, 86.7, 0.0], size_mm=[1448.8, 1233.4, 539.3])


def test_the_confirmation_message_opens_with_the_phrase_the_intake_prompt_names():
    m = confirmation_message(_confirm())
    assert m.startswith("GEOMETRY CHECK (confirmed by the user):")
    assert "hollow inside for the fluid (pipe elbow)" in m and "flows through it" in m
    assert "input_kind body-surface" in m
    assert "inlet (inlet), 466 mm across at (0, 0, 0) mm" in m
    assert "outlet (outlet), 120 x 80 mm at (1197, 867, 0) mm" in m
    assert "A point inside the flow: (120, 87, 0) mm" in m
    assert "Part size: 1449 x 1233 x 539 mm" in m


def test_a_body_the_fluid_flows_around_is_declared_to_the_intake_by_its_own_kind():
    """The message names the kind verbatim, the same word the session stores. "solid-body" with the
    fluid around it is admitted by the flow engines through the gate's equivalence
    (engines/purposes.kinds_admitted_as); a structural request on the same solid still has its kind."""
    body = ConfirmIn(input_kind="solid-body", flow="external", part="car body", openings=[],
                     seed_point_mm=None, size_mm=[1044.0, 389.0, 288.0], flow_axis="+x",
                     reference_length_mm=1044.0, grounded=True)
    m = confirmation_message(body)
    assert "a solid body (car body), input_kind solid-body; the fluid flows around it." in m
    assert "No openings" in m
    # and the gate admits exactly that submission on the flow engines
    from meshpipeline.engines import registry as ec
    from meshpipeline.engines.purposes import is_compatible
    assert is_compatible(ec.get_spec("snappy"), "external_cfd", "solid-body")


def test_the_patches_carry_the_sizes_and_positions_the_port_binding_reads():
    patches = patches_from(_confirm())
    assert patches[0] == {"name": "inlet", "type": "inlet", "diameter_mm": 466.2, "near_mm": [0.0, 0.0, 0.0]}
    assert patches[1] == {"name": "outlet", "type": "outlet", "width_mm": 120.0, "height_mm": 80.0,
                          "near_mm": [1197.1, 867.2, 0.0]}
    assert patches[-1] == {"name": "wall", "type": "wall"}      # internal flow always has its wall


def test_a_body_in_a_flow_confirms_with_no_openings_and_no_wall_patch():
    body = ConfirmIn(input_kind="solid-body", flow="external", openings=[])
    assert patches_from(body) == []
    assert "flows around it" in confirmation_message(body)
    assert "No openings" in confirmation_message(body)


def test_a_second_confirmation_replaces_the_first_in_the_conversation():
    first = confirmation_message(_confirm())
    history = [{"role": "user", "content": "elbow, water"}, {"role": "assistant", "content": "Noted."}]
    once = with_declaration(history, first)
    assert once[:2] == history and once[-1] == {"role": "assistant", "content": first}
    second = confirmation_message(ConfirmIn(input_kind="fluid-domain", flow="internal", openings=[]))
    twice = with_declaration(once, second)
    assert [m["content"] for m in twice] == ["elbow, water", "Noted.", second]   # one declaration, the latest


# --------------------------------------------------------------------------- the workspace ----
class _Store:
    def __init__(self):
        self.written = {}

    def upload_file(self, *, local_path, object_key, **_):
        self.written[object_key] = local_path.read_bytes()


def test_the_workspace_is_removed_even_when_the_check_fails(tmp_path, monkeypatch):
    import tempfile

    from meshpipeline.contracts import object_storage

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))     # every workspace lands here

    def _fetch_fails(ref, work):
        (work / "geometry.step").write_text("partial download")
        raise RuntimeError("the retrieved geometry does not match the upload")

    monkeypatch.setattr(gc, "_fetch", _fetch_fails)
    source = {"source_id": "s1", "owner_id": "o1", "object_key": "uploads/s1/elbow.step", "sha256": "0" * 64,
              "size_bytes": 10, "original_filename": "elbow.step", "suffix_hint": ".step"}
    result = gc.run_geometry_check(session_id="abcdef12-0000", owner_id="o1", source=source)
    assert result["reason"].startswith("RuntimeError")
    assert not list(tmp_path.glob("geometry_check_*"))       # nothing left behind on the worker
    assert "sessions/abcdef12-0000/geometry_check/scout.json" in store.written


# ------------------------------------------------------------------------------ the skin ----
class _Scout:
    def __init__(self, facts):
        self._facts = facts

    def as_dict(self):
        return self._facts


def test_the_check_stores_the_skin_the_viewer_draws(tmp_path, monkeypatch):
    """The stage renders the same skin the pictures were drawn from, in the shape the mesh
    viewer already reads, and the stored result says the skin is there."""
    import json
    import tempfile

    import meshpipeline.cad.scout as scout_mod
    import meshpipeline.render.scout_snapshots as snaps_mod
    from meshpipeline.cad.stl_io import _box_triangles, write_stl_binary
    from meshpipeline.contracts import object_storage

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(gc, "_fetch", lambda ref, work: ((work / "geometry.step").write_text("step"), work / "geometry.step")[1])
    monkeypatch.setattr(gc, "_prepared_coordinates", lambda path, interp_ref, ref: (None, ""))
    monkeypatch.setattr(gc, "_name_with_vision", lambda *a, **k: {"error": "no model in this test"})
    monkeypatch.setattr(scout_mod, "read_cad", lambda path: None)
    monkeypatch.setattr(scout_mod, "scout_cad", lambda path, *, prepared, shape=None: _Scout(_facts()))

    def _skin(path, dest, *, prepared, shape=None, meshed=None):
        write_stl_binary(Path(dest), _box_triangles((0, 0, 0), (1, 1, 1)))
        if meshed is not None:                          # VIEW-health1 reads the view copy: here a meshed box
            from OCP.BRepMesh import BRepMesh_IncrementalMesh
            from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
            box = BRepPrimAPI_MakeBox(1.0, 1.0, 1.0).Shape()
            BRepMesh_IncrementalMesh(box, 0.1, False, 0.5, True)
            meshed.append(box)
        return Path(dest)
    monkeypatch.setattr(scout_mod, "write_view_stl", _skin)
    monkeypatch.setattr(snaps_mod, "render_snapshots", lambda skin, openings, out: [])
    monkeypatch.setattr(snaps_mod, "render_upright_sheet",
                        lambda skin, out, **k: (_ for _ in ()).throw(RuntimeError("nothing is drawn in this test")))

    source = {"source_id": "s1", "owner_id": "o1", "object_key": "uploads/s1/elbow.step", "sha256": "0" * 64,
              "size_bytes": 4, "original_filename": "elbow.step", "suffix_hint": ".step"}
    monkeypatch.setattr(gc, "_name_with_vision", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the scout must not call the model")))
    result = gc.run_geometry_check(session_id="abcdef12-1111", owner_id="o1", source=source)
    assert result.get("reason") is None, result
    assert result["status"] == "scouted" and result["named"] is False
    skin = json.loads(store.written["sessions/abcdef12-1111/geometry_check/skin.json"])
    assert skin["kind"] == "skin" and skin["is_mesh"] is False and skin["mesh_units"] == "m"
    patch_ = skin["patches"][0]
    assert patch_["name"] == "skin" and patch_["tri_count"] == 12
    assert "points_b64" in patch_ and "polys_b64" in patch_ and "normals_b64" in patch_
    assert skin["edges"]["count"] == 12                       # a box has twelve sharp edges
    stored = json.loads(store.written["sessions/abcdef12-1111/geometry_check/scout.json"])
    assert stored["skin_key"] == "sessions/abcdef12-1111/geometry_check/skin.json"
    assert stored["proposal"]["openings"][0]["centroid_mm"] == [0.0, 0.0, 0.0]
    assert stored["proposal"]["holes"] == []                   # a closed box has no hole to snap to
    # VIEW-health1: the box's edges classed and stored beside the skin; only the counts stay on the facts
    health = stored["facts"]["edge_health"]
    assert health["open"] == 0 and health["shared"] == 12 and health["branching"] == 0
    assert health["object_key"] == "sessions/abcdef12-1111/geometry_check/edge_health.json"
    assert json.loads(store.written[health["object_key"]])["counts"]["shared"] == 12
    assert "_edge_health_payload" not in stored["facts"]


def test_a_step_files_check_serves_the_holes_of_the_skin_the_stage_is_clicked_on(tmp_path, monkeypatch):
    """A STEP file's openings are measured from its exact faces; the stage is clicked on its
    tessellated skin, so the holes "Add an opening" snaps to are read from that skin, by the one
    definition the triangle scout uses - a thick tube's two bores, edge and all."""
    import json
    import tempfile

    import meshpipeline.cad.scout as scout_mod
    import meshpipeline.render.scout_snapshots as snaps_mod
    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.contracts import object_storage

    store = _Store()
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(gc, "_fetch", lambda ref, work: ((work / "geometry.step").write_text("step"), work / "geometry.step")[1])
    monkeypatch.setattr(gc, "_prepared_coordinates", lambda path, interp_ref, ref: (None, ""))
    monkeypatch.setattr(scout_mod, "read_cad", lambda path: None)
    monkeypatch.setattr(scout_mod, "scout_cad", lambda path, *, prepared, shape=None: _Scout(_facts()))
    import math

    def at(x, r, k):
        return [x, r * math.cos(2 * math.pi * k / 32), r * math.sin(2 * math.pi * k / 32)]

    tube = []                                    # a 100 mm tube, 10 mm wall, 300 mm long, along x
    for k in range(32):
        a0, a1, b0, b1 = at(0, 0.05, k), at(0, 0.05, k + 1), at(0.3, 0.05, k), at(0.3, 0.05, k + 1)
        c0, c1, d0, d1 = at(0, 0.04, k), at(0, 0.04, k + 1), at(0.3, 0.04, k), at(0.3, 0.04, k + 1)
        tube += [(a0, b1, b0), (a0, a1, b1), (c0, d0, d1), (c0, d1, c1),
                 (a0, c0, c1), (a0, c1, a1), (b0, d1, d0), (b0, b1, d1)]

    def _skin(path, dest, *, prepared, shape=None, meshed=None):
        write_stl_binary(Path(dest), tube)
        return Path(dest)
    monkeypatch.setattr(scout_mod, "write_view_stl", _skin)
    monkeypatch.setattr(snaps_mod, "render_snapshots", lambda skin, openings, out: [])
    monkeypatch.setattr(snaps_mod, "render_upright_sheet",
                        lambda skin, out, **k: (_ for _ in ()).throw(RuntimeError("nothing is drawn in this test")))
    source = {"source_id": "s1", "owner_id": "o1", "object_key": "uploads/s1/tube.step", "sha256": "0" * 64,
              "size_bytes": 4, "original_filename": "tube.step", "suffix_hint": ".step"}
    gc.run_geometry_check(session_id="abcdef12-2222", owner_id="o1", source=source)
    stored = json.loads(store.written["sessions/abcdef12-2222/geometry_check/scout.json"])
    holes = sorted(stored["proposal"]["holes"], key=lambda h: h["centroid_mm"][0])
    assert [h["centroid_mm"][0] for h in holes] == [0.0, 300.0]
    assert all(h["kind"] == "bore" and abs(h["diameter_mm"] - 79.74) < 0.05 for h in holes)
    assert all(len(h["loop_m"]) == 32 and "outer_m" in h for h in holes)
    assert holes[0]["normal"][0] == pytest.approx(-1.0) and holes[1]["normal"][0] == pytest.approx(1.0)


def test_a_skin_the_holes_cannot_be_read_from_gives_none_and_never_fails_the_check(tmp_path):
    bad = tmp_path / "skin.stl"
    bad.write_bytes(b"not an stl")
    assert gc.skin_holes(bad) == []


# ------------------------------------------------------------------------------ the naming ----
class _NamingStore(_Store):
    """A store that also answers reads, so the naming can find the scout it waits for."""

    def __init__(self, objects: dict):
        super().__init__()
        self.objects = dict(objects)

    def upload_file(self, *, local_path, object_key, **_):
        self.objects[object_key] = local_path.read_bytes()
        self.written[object_key] = self.objects[object_key]

    def get_bytes(self, *, object_key):
        from meshpipeline.contracts.object_storage import ObjectNotFound
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        return self.objects[object_key]

    def delete_object(self, *, object_key):
        self.objects.pop(object_key, None)
        self.written["deleted:" + object_key] = b""


def _scouted(session_id: str, *, unit_assumed: bool, scale: float) -> dict:
    facts = dict(_facts(), unit_assumed=unit_assumed, scale_to_m=scale, read_as="mesh")
    # exactly what write_status stores, session id and clock included - the naming must re-store
    # it without handing write_status a second session id
    return {"status": "scouted", "session_id": session_id, "written_at": 1.0, "seconds": 11.4,
            "named": False, "facts": facts, "proposal": {},
            "snapshots": [], "skin_key": f"sessions/{session_id}/geometry_check/skin.json"}


def test_the_naming_rescales_the_facts_and_the_skin_to_the_confirmed_unit(monkeypatch):
    import base64
    import json
    import struct

    from meshpipeline.contracts import object_storage

    sid = "abcdef12-2222"
    stored = _scouted(sid, unit_assumed=True, scale=0.001)
    skin = {"kind": "skin", "patches": [{"name": "skin", "points_b64":
            base64.b64encode(struct.pack("<9f", *[0.0, 0.0, 0.0, 0.001, 0.0, 0.0, 0.0, 0.001, 0.0])).decode()}],
            "edges": {"points_b64": base64.b64encode(struct.pack("<3f", 0.002, 0.0, 0.0)).decode(), "lines_b64": "", "count": 0}}
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(stored).encode(),
                          f"sessions/{sid}/geometry_check/skin.json": json.dumps(skin).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "_name_with_vision", lambda facts, shots, **k: {
        "part": "pipe elbow", "flow": "internal", "input_kind": "body-surface", "confidence": 0.9,
        "openings": [{"id": 1, "name": "water_in", "role": "inlet", "confidence": 0.9}], "_size": facts["size_mm"]})
    metres = {"interpretation_id": "i1", "geometry_source_id": "s1", "unit": "m", "scale_to_metres": 1.0,
              "basis": "user_confirmed", "evidence": "test"}
    result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="water through the elbow",
                                    interpretation=metres)
    assert result["status"] == "ready" and result["named"] is True
    assert result["facts"]["size_mm"] == [1448800.0, 1233400.0, 539300.0]      # a thousand times larger
    assert result["facts"]["openings"][0]["centroid_mm"] == [0.0, 0.0, 0.0]
    assert result["facts"]["openings"][1]["diameter_mm"] == 466200.0
    assert result["proposal"]["openings"][0]["name"] == "water_in"
    assert result["facts"]["unit_assumed"] is False
    new_skin = json.loads(store.objects[f"sessions/{sid}/geometry_check/skin.json"])
    pts = struct.unpack("<9f", base64.b64decode(new_skin["patches"][0]["points_b64"]))
    assert abs(pts[3] - 1.0) < 1e-6 and abs(pts[7] - 1.0) < 1e-6              # the skin moved with the facts
    edge = struct.unpack("<3f", base64.b64decode(new_skin["edges"]["points_b64"]))
    assert abs(edge[0] - 2.0) < 1e-6                                          # and so did its edges
    # and the skin says by how much, for what is placed on it from the kernel's millimetres
    assert abs(new_skin["rescaled_by"] - 1000.0) < 1e-9


def test_the_naming_re_reads_a_declared_units_facts_in_the_unit_in_force(monkeypatch):
    """UNIT-5: the scout read the file in the unit it states (inches); by the naming the session holds another
    unit. The facts are re-read in it whatever the scout's reading was, so the stage size is the size the run
    meshes - an inch propeller was shown 443 mm under the label "mm" and meshed at 17 mm. A second naming of
    the same session moves the skin no further."""
    import base64
    import json
    import struct

    from meshpipeline.contracts import object_storage

    sid = "abcdef12-3333"
    stored = _scouted(sid, unit_assumed=False, scale=0.0254)
    skin = {"kind": "skin", "patches": [{"name": "skin", "points_b64":
            base64.b64encode(struct.pack("<9f", *[0.0, 0.0, 0.0, 0.0254, 0.0, 0.0, 0.0, 0.0254, 0.0])).decode()}]}
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(stored).encode(),
                          f"sessions/{sid}/geometry_check/skin.json": json.dumps(skin).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "_name_with_vision", lambda facts, shots, **k: {
        "part": "pipe elbow", "flow": "internal", "input_kind": "body-surface", "confidence": 0.9,
        "openings": [{"id": 1, "name": "water_in", "role": "inlet", "confidence": 0.9}], "_size": facts["size_mm"]})
    mm = {"interpretation_id": "i1", "geometry_source_id": "s1", "unit": "mm", "scale_to_metres": 0.001,
          "basis": "user_confirmed", "evidence": "test"}
    k = 0.001 / 0.0254
    for _ in range(2):
        store.objects[f"sessions/{sid}/geometry_check/scout.json"] = json.dumps(stored).encode()
        result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="water through the elbow",
                                        interpretation=mm)
        assert result["facts"]["scale_to_m"] == 0.001
        assert result["facts"]["size_mm"][0] == round(_facts()["size_mm"][0] * k, 6)
        new_skin = json.loads(store.objects[f"sessions/{sid}/geometry_check/skin.json"])
        pts = struct.unpack("<9f", base64.b64decode(new_skin["patches"][0]["points_b64"]))
        assert abs(pts[3] - 0.001) < 1e-7 and abs(new_skin["rescaled_by"] - k) < 1e-12


def test_a_naming_that_finds_no_scout_in_time_marks_its_request_withdrawn(monkeypatch):
    """The marker stays, marked withdrawn: the chat hands the words on again once the part is
    measured, and never holds again for a scout that is still not there."""
    import json

    from meshpipeline.application.geometry_hold import hold_decision
    from meshpipeline.contracts import object_storage

    sid = "abcdef12-3333"
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps({"status": "pending"}).encode(),
                          f"sessions/{sid}/geometry_check/naming.json": json.dumps({"requested_at": 1.0, "purpose_text": "a pipe"}).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "NAMING_WAIT_S", 0.0)
    # the wait is the larger of NAMING_WAIT_S and the naming's own soft limit less a minute: both at nothing,
    # or this test sleeps nine minutes (it did, and pushed its CI shard past its 25-minute limit)
    monkeypatch.setattr(gc, "naming_limits_for", lambda sid: (60, 120))
    result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="a pipe")
    assert result == {"status": "pending", "named": False}
    marker = json.loads(store.objects[f"sessions/{sid}/geometry_check/naming.json"])
    assert marker["withdrawn"] is True and marker["purpose_text"] == "a pipe"
    assert gc.naming_pending(marker) is False
    assert hold_decision({"status": "pending"}, marker, None) is None
    assert hold_decision({"status": "scouted"}, marker, None) == "queue"


def test_a_late_naming_failure_never_replaces_a_ready_check(monkeypatch):
    import json

    from meshpipeline.contracts import object_storage

    sid = "abcdef12-4444"
    ready = {"status": "ready", "named": True, "proposal": {"part": "elbow"}, "facts": {}}
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(ready).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "_name", lambda **k: (_ for _ in ()).throw(RuntimeError("provider down")))
    result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="an elbow")
    assert result["status"] == "ready" and result["named"] is True
    assert json.loads(store.objects[f"sessions/{sid}/geometry_check/scout.json"])["status"] == "ready"
    assert not any(k.endswith("scout.json") for k in store.written)      # nothing overwritten


def test_a_naming_failure_on_an_unnamed_check_is_recorded(monkeypatch):
    import json

    from meshpipeline.contracts import object_storage

    sid = "abcdef12-5555"
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps({"status": "scouted"}).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "_name", lambda **k: (_ for _ in ()).throw(RuntimeError("provider down")))
    result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="an elbow")
    assert result["status"] == "failed" and "provider down" in result["reason"]
    assert json.loads(store.written[f"sessions/{sid}/geometry_check/scout.json"])["status"] == "failed"


# ---------------------------------------------------------------- the nose, and the flow from it ----
class _View:
    def __init__(self, name, direction, up=(0.0, 0.0, 1.0)):
        self.name, self.direction, self.up, self.facing = name, direction, up, []


def test_where_the_nose_sits_in_a_named_picture_becomes_the_flow_direction():
    """The top picture looks down -Z with +Y up, so its right is +X: a nose at the left of the top
    picture is at the -X end, and the fluid then travels +x."""
    top = _View("top", (0.0, 0.0, -1.0), up=(0.0, 1.0, 0.0))
    a = gc._flow_from_nose({"nose_view": "top", "nose_side": "left"}, [top])
    assert (a["nose_axis"], a["flow_axis"]) == ("-x", "+x")
    a = gc._flow_from_nose({"nose_view": "top", "nose_side": "right"}, [top])
    assert (a["nose_axis"], a["flow_axis"]) == ("+x", "-x")
    front = _View("front", (0.0, 1.0, 0.0))                    # looks along +Y, up +Z: right is +X
    a = gc._flow_from_nose({"nose_view": "front", "nose_side": "top"}, [front])
    assert (a["nose_axis"], a["flow_axis"]) == ("+z", "-z")


def test_the_users_stated_direction_wins_over_the_nose():
    top = _View("top", (0.0, 0.0, -1.0), up=(0.0, 1.0, 0.0))
    a = gc._flow_from_nose({"nose_view": "top", "nose_side": "left", "flow_axis": "+y"}, [top],
                           "a car, the air flows along +y")
    assert a["flow_axis"] == "+y" and a["flow_from"] == "the user's words"
    a = gc._flow_from_nose({"nose_view": "top", "nose_side": "left", "flow_axis": "unknown"}, [top])
    assert a["flow_axis"] == "+x" and a["flow_from"] == "the nose"


def test_the_models_own_nose_axis_is_the_fallback_and_an_unknown_nose_settles_nothing():
    a = gc._flow_from_nose({"nose_view": "unknown", "nose_side": "unknown", "nose_axis": "+y"}, [])
    assert a["flow_axis"] == "-y"
    a = gc._flow_from_nose({"nose_view": "unknown", "nose_side": "unknown", "flow_axis": "unknown"}, [])
    assert a["flow_axis"] == "unknown" and "nose_axis" not in a


def test_the_model_is_told_which_way_each_picture_looks_and_about_the_axis_marker():
    text = gc._facts_text(_facts(), [_View("top", (0.0, 0.0, -1.0), up=(0.0, 1.0, 0.0))], "")
    assert "red +X, green +Y, blue +Z" in text
    assert "top (stickers facing the camera: none), camera looks along -Z (from above)" in text


def test_the_check_store_turns_numpy_into_plain_json():
    import json

    import numpy as np

    from meshpipeline.application.geometry_check import jsonable

    payload = {"ok": np.bool_(True), "n": np.int64(3), "x": np.float32(1.5), "v": np.array([1, 2]),
               "faces": [{"clear_ahead": np.bool_(False)}], "name": "elbow"}
    out = jsonable(payload)
    assert json.dumps(out) and out == {"ok": True, "n": 3, "x": 1.5, "v": [1, 2],
                                       "faces": [{"clear_ahead": False}], "name": "elbow"}
    assert type(out["ok"]) is bool and type(out["n"]) is int


# ---------------------------------------------------------------- the check fails open ----
def _requested(at: float) -> dict:
    return {"session_id": "s", "purpose_text": "a pipe", "requested_at": at}


def test_a_pending_check_older_than_the_scouts_hard_limit_reads_as_failed_with_a_reason_and_a_retry():
    """A worker that died mid-scout writes nothing: the read path reports the check failed, in
    plain words, with the scout as the step to run again - and stores nothing, so a scout that
    was merely slow still lands."""
    pending = {"status": "pending", "session_id": "s", "written_at": 1000.0}
    late = gc.time_boxed(pending, None, now=1000.0 + gc.SCOUT_HARD_LIMIT_S + gc.STALE_MARGIN_S + 1)
    assert late["status"] == "failed" and late["reason"] == gc.SCOUT_TOO_LONG
    assert late["retry"] == "scout" and late["named"] is False and late["timed_out"] is True
    assert gc.retry_step(late) == "scout"
    assert gc.time_boxed(pending, None, now=1000.0 + gc.SCOUT_HARD_LIMIT_S) is pending   # within the box


def test_a_naming_asked_long_ago_and_never_answered_reads_as_failed_but_keeps_the_scouts_part():
    scouted = _scouted("s", unit_assumed=False, scale=0.001)
    asked = _requested(5000.0)
    late = gc.time_boxed(scouted, asked, now=5000.0 + gc.NAMING_HARD_LIMIT_S + gc.STALE_MARGIN_S + 1)
    assert late["status"] == "failed" and late["reason"] == gc.NAMING_TOO_LONG and late["retry"] == "naming"
    assert late["facts"] == scouted["facts"] and late["skin_key"] == scouted["skin_key"]  # the stage keeps the part
    assert gc.time_boxed(scouted, asked, now=5000.0 + 10) is scouted                       # fresh: still naming
    assert gc.time_boxed(scouted, None, now=1e12) is scouted                     # never asked: waiting on the chat
    withdrawn = dict(asked, withdrawn=True)
    assert gc.time_boxed(scouted, withdrawn, now=1e12) is scouted               # gave up waiting for the scout


def test_a_stale_check_never_holds_the_chat_it_is_said_with_check_again():
    from meshpipeline.application.geometry_hold import hold_decision

    pending = {"status": "pending", "written_at": 0.0}
    assert hold_decision(pending, None, None, now=10.0) == "queue"
    late = gc.time_boxed(pending, None, now=gc.SCOUT_HARD_LIMIT_S + gc.STALE_MARGIN_S + 1)
    # never a wait: the chat says the check did not finish, with Check again (one turn - the next goes on,
    # geometry_hold.carried_on), never flow questions with a guessed engine (dev-areen 2026-12-01)
    assert hold_decision(late, None, None, now=1e9) == "failed"
    # a check that could not even be queued says so itself; the intake asks instead, as before
    unqueued = {"status": "failed", "retry": "scout",
                "reason": "the geometry check could not be started; the intake will ask instead"}
    assert hold_decision(unqueued, None, None, now=1e9) is None


def test_a_naming_that_gave_up_waiting_for_the_scout_holds_again_only_once_the_part_is_measured():
    from meshpipeline.application.geometry_hold import hold_decision

    withdrawn = {"requested_at": 1.0, "withdrawn": True}
    assert hold_decision({"status": "pending"}, withdrawn, None, now=1e6) is None     # not trapped twice
    assert hold_decision({"status": "scouted"}, withdrawn, None, now=1e6) == "queue"  # measured now: the words go on
    assert gc.naming_pending(withdrawn) is False and gc.naming_pending({"requested_at": 1.0}) is True


def test_the_worker_tasks_take_the_limits_the_time_box_reads():
    pytest.importorskip("celery")
    from meshpipeline.adapters.pipeline_execution import celery as tasks

    def limits(task):
        opts = getattr(task, "task_options", None)      # the unit tier's fake records the decorator's options
        return (opts["soft_time_limit"], opts["time_limit"]) if opts else (task.soft_time_limit, task.time_limit)
    assert limits(tasks.scout_geometry) == (gc.SCOUT_SOFT_LIMIT_S, gc.SCOUT_HARD_LIMIT_S)
    assert limits(tasks.name_geometry) == (gc.NAMING_SOFT_LIMIT_S, gc.NAMING_HARD_LIMIT_S)
    assert gc.NAMING_WAIT_S < gc.NAMING_SOFT_LIMIT_S       # the naming withdraws before the worker ends it


def test_a_status_write_that_breaks_still_stores_a_failed_check(tmp_path, monkeypatch):
    """The scout's result is stored as part of the task: when the store refuses it (one numpy
    bool did this once), a failed check with the exception's class is stored instead and the
    task raises nothing - the stage never waits on a pending nothing will replace."""
    import json
    import tempfile

    from meshpipeline.contracts import object_storage

    store = _NamingStore({})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real = gc._store_json

    def _refuses_the_result(object_key, payload):
        if payload.get("status") == "scouted":
            raise TypeError("Object of type bool_ is not JSON serializable")
        real(object_key, payload)
    monkeypatch.setattr(gc, "_store_json", _refuses_the_result)
    monkeypatch.setattr(gc, "_scout", lambda **k: {"status": "scouted", "named": False, "facts": _facts(),
                                                  "proposal": {}, "snapshots": [], "skin_key": "k", "source": {}})
    source = {"source_id": "s1", "owner_id": "o1", "object_key": "uploads/s1/part.stl", "sha256": "0" * 64,
              "size_bytes": 4, "original_filename": "part.stl", "suffix_hint": ".stl"}
    result = gc.run_geometry_check(session_id="abcdef12-6666", owner_id="o1", source=source)
    assert result["status"] == "failed" and result["reason"].startswith("TypeError")
    stored = json.loads(store.objects["sessions/abcdef12-6666/geometry_check/scout.json"])
    assert stored["status"] == "failed" and "could not be stored" in stored["reason"]
    assert stored["retry"] == "scout" and stored["named"] is False


def test_a_naming_failure_keeps_the_scouts_part_for_the_stage_and_a_retry(monkeypatch):
    import json

    from meshpipeline.contracts import object_storage

    sid = "abcdef12-7777"
    scouted = _scouted(sid, unit_assumed=False, scale=0.001)
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(scouted).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    monkeypatch.setattr(gc, "_name", lambda **k: (_ for _ in ()).throw(RuntimeError("provider down")))
    result = gc.run_geometry_naming(session_id=sid, owner_id="o1", purpose_text="an elbow")
    assert result["status"] == "failed" and result["retry"] == "naming"
    stored = json.loads(store.objects[f"sessions/{sid}/geometry_check/scout.json"])
    assert stored["status"] == "failed" and "provider down" in stored["reason"] and stored["step"] == "naming"
    assert stored["facts"] == scouted["facts"] and stored["skin_key"] == scouted["skin_key"]
    assert gc.retry_step(stored) == "naming"


def test_the_retry_of_a_failed_naming_puts_the_check_back_to_scouted_and_stamps_a_fresh_request(monkeypatch):
    import json

    from meshpipeline.contracts import geometry_check as seam
    from meshpipeline.contracts import object_storage

    sid = "abcdef12-8888"
    failed = {**_scouted(sid, unit_assumed=False, scale=0.001), "status": "failed", "reason": "x",
              "step": "naming", "retry": "naming", "named": False}
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(failed).encode(),
                          f"sessions/{sid}/geometry_check/naming.json": json.dumps({"requested_at": 1.0, "purpose_text": "old"}).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    queued: list = []
    seam.set_naming_enqueuer(lambda **kw: queued.append(kw))
    try:
        ok = gc.restart_naming(sid, "o1", purpose_text="a pipe", interpretation=None)
    finally:
        seam.set_naming_enqueuer(None)
    assert ok is True and queued[0]["purpose_text"] == "a pipe" and queued[0]["session_id"] == sid
    stored = json.loads(store.objects[f"sessions/{sid}/geometry_check/scout.json"])
    assert stored["status"] == "scouted" and "reason" not in stored and stored["facts"] == failed["facts"]
    marker = json.loads(store.objects[f"sessions/{sid}/geometry_check/naming.json"])
    assert marker["requested_at"] > 1.0 and marker["purpose_text"] == "a pipe"
    # nothing measured: nothing to name
    store.objects[f"sessions/{sid}/geometry_check/scout.json"] = json.dumps({"status": "pending"}).encode()
    assert gc.restart_naming(sid, "o1", purpose_text="a pipe", interpretation=None) is False


def test_a_naming_retry_that_cannot_be_queued_puts_the_failure_back(monkeypatch):
    """Otherwise the record said scouted and the marker said nothing: a check waiting for a
    naming nobody queued, with the Try again gone."""
    import json

    from meshpipeline.contracts import geometry_check as seam
    from meshpipeline.contracts import object_storage

    sid = "abcdef12-aaaa"
    failed = {**_scouted(sid, unit_assumed=False, scale=0.001), "status": "failed", "reason": "provider down",
              "step": "naming", "retry": "naming", "named": False}
    store = _NamingStore({f"sessions/{sid}/geometry_check/scout.json": json.dumps(failed).encode()})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    for broken in (None, lambda **kw: (_ for _ in ()).throw(ConnectionError("broker unreachable"))):
        seam.set_naming_enqueuer(broken)
        try:
            assert gc.restart_naming(sid, "o1", purpose_text="a pipe", interpretation=None) is False
        finally:
            seam.set_naming_enqueuer(None)
        stored = json.loads(store.objects[f"sessions/{sid}/geometry_check/scout.json"])
        assert stored["status"] == "failed" and stored["reason"] == "provider down" and stored["retry"] == "naming"
        assert stored["facts"] == failed["facts"]
        assert f"sessions/{sid}/geometry_check/naming.json" not in store.objects        # nothing was asked for


def test_a_scout_that_cannot_be_queued_is_marked_failed_with_the_scout_as_the_retry(monkeypatch):
    import json

    from meshpipeline.contracts import geometry_check as seam
    from meshpipeline.contracts import object_storage

    store = _NamingStore({})
    monkeypatch.setattr(object_storage, "get_object_store", lambda: store)
    seam.set_scout_enqueuer(None)
    assert gc.start_scout("abcdef12-9999", "o1", source={"k": "v"}, interpretation=None) is False
    stored = json.loads(store.objects["sessions/abcdef12-9999/geometry_check/scout.json"])
    assert stored["status"] == "failed" and "could not be started" in stored["reason"]
    assert gc.retry_step(stored) == "scout"
    assert gc.retry_step({"status": "ready", "named": True}) is None
    assert gc.retry_step({"status": "unsupported", "reason": "x"}) is None
