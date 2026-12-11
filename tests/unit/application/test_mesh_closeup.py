# Responsibility: Verify CHAT-llm13 2b, the chat's close-up look at the delivered mesh at a place
# (application/mesh_closeup + render/mesh_closeup): the place is found from a point, a pick's signature, a face the
# lookup found or the thinnest wall; the picture is drawn from the stored surface (triangles and polyMesh records alike)
# with the part's sharp edges only when they lie in the mesh's frame; one vision call reads it with the numbers there,
# its words come back marked as from a picture and are kept per place; every failure is said, never raised; and the
# intake's look_up_mesh takes it only when the model asks (close_up).
# Boundaries: no live model (the call is replaced); a small written payload; an in-memory store.
from __future__ import annotations

import asyncio
import base64
import json

import numpy as np

from meshpipeline.application import mesh_closeup as MCL
from meshpipeline.render import mesh_closeup as MC


def _grid_surface(n: int = 12, size_m: float = 0.01) -> dict:
    """A flat plate of n x n quads (size_m wide), as a polyMesh-style patch: points + [4, a, b, c, d] records."""
    xs = np.linspace(0, size_m, n + 1)
    pts = np.array([(x, y, 0.0) for y in xs for x in xs], dtype="<f4")
    recs = []
    for j in range(n):
        for i in range(n):
            a = j * (n + 1) + i
            recs += [4, a, a + 1, a + n + 2, a + n + 1]
    return {"kind": "polymesh", "mesh_units": "m", "patches": [{
        "name": "wall", "type": "wall", "face_count": n * n,
        "points_b64": base64.b64encode(pts.tobytes()).decode(),
        "polys_b64": base64.b64encode(np.asarray(recs, dtype="<u4").tobytes()).decode()}]}


def _tri_surface() -> dict:
    tris = np.array([[[0, 0, 0], [0.01, 0, 0], [0, 0.01, 0]], [[0.01, 0, 0], [0.01, 0.01, 0], [0, 0.01, 0]]],
                    dtype="<f4")
    return {"kind": "stl", "mesh_units": "m", "patches": [{"name": "Face_1", "tri_count": 2,
                                                           "positions_b64": base64.b64encode(tris.tobytes()).decode()}]}


def _skin(scale: float = 1.0) -> dict:
    pts = np.array([[0, 0, 0], [0.01, 0, 0], [0.01, 0.01, 0], [0, 0.01, 0]], dtype="<f4") * scale
    lines = np.array([2, 0, 1, 2, 1, 2, 2, 2, 3, 2, 3, 0], dtype="<u4")
    return {"kind": "skin", "mesh_units": "m", "edges": {"points_b64": base64.b64encode(pts.tobytes()).decode(),
                                                         "lines_b64": base64.b64encode(lines.tobytes()).decode(),
                                                         "count": 4}}


INDEX = {"kind": "polymesh", "faces": {
    "wall@1": {"patch": "wall", "centre_mm": [5.0, 5.0, 0.0], "box_mm": [[0, 0, 0], [10, 10, 0]],
               "face_width_mm": [0.83, 0.83, 0.83], "first_cell_mm": [0.05, 0.05, 0.05]}}}


class _Store:
    def __init__(self):
        self.held: dict[str, bytes] = {}

    def get_bytes(self, *, object_key):
        if object_key not in self.held:
            raise KeyError(object_key)
        return self.held[object_key]

    def upload_file(self, *, local_path, object_key, content_type=None, metadata=None):
        self.held[object_key] = local_path.read_bytes()


def test_the_picture_is_drawn_from_records_and_triangles_alike_with_cad_edges():
    got = MC.picture(_grid_surface(), [5.0, 5.0, 0.0], 2.0, skin=_skin(), ring_mm=0.8)
    assert got is not None
    png, drawn = got
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and drawn["faces_drawn"] >= 16 and drawn["cad_edges_drawn"]
    assert drawn["window_mm"] == 4.0 and abs(abs(drawn["looking_along"][2]) - 1.0) < 1e-6
    tri = MC.picture(_tri_surface(), [5.0, 5.0, 0.0], 3.0)
    assert tri is not None and tri[1]["faces_drawn"] == 2 and not tri[1]["cad_edges_drawn"]
    # nothing of the mesh there: no picture, never an error
    assert MC.picture(_grid_surface(), [500.0, 500.0, 0.0], 1.0) is None
    assert MC.picture({"patches": []}, [0, 0, 0], 1.0) is None


def test_the_place_comes_from_a_point_a_pick_a_found_face_or_the_thinnest_wall():
    p = MCL.place_of(INDEX, {"point_mm": [2, 3, 0], "radius_mm": 1.0}, {})
    assert p["at_mm"] == [2.0, 3.0, 0.0] and p["size_mm"] == 0.83 and p["half_mm"] == 5.0
    pick = {"id": "Face_7", "sig": {"centroid_m": [0.004, 0.006, 0.0], "area_m2": 4e-6, "normal": [0, 0, 1]}}
    p = MCL.place_of(INDEX, {}, {}, [pick])
    assert p["at_mm"] == [4.0, 6.0, 0.0] and p["normal"] == [0.0, 0.0, 1.0]
    found = {"at_faces": {"faces": {"Face_7": {"matched": {"region": "wall@1"}}}}}
    assert MCL.place_of(INDEX, {"faces": ["Face_7"]}, found)["at_mm"] == [5.0, 5.0, 0.0]
    ov = {"overview": {"thinnest_walls": [{"at_mm": [1, 1, 0], "size_mm": 0.5}]}}
    assert MCL.place_of(INDEX, {}, ov)["at_mm"] == [1.0, 1.0, 0.0]
    assert MCL.place_of(INDEX, {"kind": "hole"}, {"by_kind": {"not_held": "no hole"}}) is None


def test_one_look_its_words_marked_and_kept_and_every_failure_said(monkeypatch):
    seen: list = []

    async def reader(job_id):
        return {"id": job_id}, {"surface": _grid_surface()}

    async def skin_reader(_sid):
        return _skin()

    async def ask(messages, *, session_id, owner_id):
        seen.append(messages)
        return {"looks": "Even rows of square quads, one size across the plate.", "problems": [],
                "against_cad": "The quads end on the plate's edges.", "confidence": "high"}

    monkeypatch.setattr("meshpipeline.application.geometry_check.check_object_key",
                        lambda sid, name: f"sessions/{sid}/geometry_check/{name}")
    store = _Store()
    found = {"at_point": {"faces_there": {"wall@1": INDEX["faces"]["wall@1"]}}}
    where = {"point_mm": [5, 5, 0], "radius_mm": 1}
    got = asyncio.run(MCL.look("job-1", "s-1", "u-1", INDEX, where, found, reader=reader, skin_reader=skin_reader,
                               ask_fn=ask, store=store))
    assert got["looks"].startswith("Even rows") and got["how_it_was_got"] == MCL.HOW and got["cad_edges_drawn"]
    user = seen[0][1]["content"]
    assert "first_cell_mm" in user[0]["text"] and user[1]["image_url"]["url"].startswith("data:image/png;base64,")
    # the same place again: the kept look, no second call
    again = asyncio.run(MCL.look("job-1", "s-1", "u-1", INDEX, where, found, reader=reader, skin_reader=skin_reader,
                                 ask_fn=ask, store=store))
    assert again["looks"] == got["looks"] and len(seen) == 1

    # a skin in another frame is never drawn over the mesh
    async def far_skin(_sid):
        return _skin(scale=40.0)

    other = asyncio.run(MCL.look("job-1", "s-1", "u-1", INDEX, {"point_mm": [4, 4, 0]}, found, reader=reader,
                                 skin_reader=far_skin, ask_fn=ask, store=_Store()))
    assert other["cad_edges_drawn"] is False

    async def broken(messages, *, session_id, owner_id):
        raise RuntimeError("no vision")

    failed = asyncio.run(MCL.look("job-1", "s-1", "u-1", INDEX, {"point_mm": [3, 3, 0]}, found, reader=reader,
                                  skin_reader=skin_reader, ask_fn=broken, store=_Store()))
    assert "answer from the numbers" in failed["not_held"]

    async def no_payload(job_id):
        return {}, None

    gone = asyncio.run(MCL.look("job-1", "s-1", "u-1", INDEX, where, found, reader=no_payload, ask_fn=ask,
                                store=_Store()))
    assert "could not be read" in gone["not_held"]


def test_the_intake_lookup_takes_the_close_up_only_when_the_model_asks(monkeypatch):
    from meshpipeline.agents.intake.executor import IntakeExecutionState, IntakeToolExecutor
    from meshpipeline.application import mesh_lookup as ML

    async def delivered(job_id, *, reader=None):
        return INDEX

    looks: list = []

    async def fake_look(job_id, session_id, owner_id, index, where, found, *, picks=()):
        looks.append((job_id, session_id, owner_id, dict(where), list(picks)))
        return {"looks": "rows", "problems": [], "confidence": "high", "how_it_was_got": MCL.HOW}

    monkeypatch.setattr(ML, "delivered_index", delivered)
    monkeypatch.setattr(MCL, "look", fake_look)
    st = IntakeExecutionState(session_id="s-1", owner_id="u-1", delivered_job="job-1")
    st.change_faces = [{"id": "Face_7", "sig": {"centroid_m": [0.004, 0.006, 0.0]}}]
    ex = IntakeToolExecutor(state=st, job_id="j", implemented_engines=["gmsh"], search_tool=None)
    plain = json.loads(asyncio.run(ex.run("look_up_mesh", {"point_mm": [5, 5, 0]})).content)
    assert "seen_close_up" not in plain and not looks
    got = json.loads(asyncio.run(ex.run("look_up_mesh", {"point_mm": [5, 5, 0], "close_up": True})).content)
    assert got["seen_close_up"]["looks"] == "rows" and looks[0][:3] == ("job-1", "s-1", "u-1")
    assert looks[0][4][0]["id"] == "Face_7" and "close_up" not in looks[0][3]
    # before any run there is no mesh to picture: said, no look taken
    monkeypatch.setattr(ML, "kept_plan", lambda _sid: {})
    st2 = IntakeExecutionState(session_id="s-1", owner_id="u-1")
    ex2 = IntakeToolExecutor(state=st2, job_id="j", implemented_engines=["gmsh"], search_tool=None)
    before = json.loads(asyncio.run(ex2.run("look_up_mesh", {"close_up": True})).content)
    assert "no mesh" in before["seen_close_up"]["not_held"] and len(looks) == 1
