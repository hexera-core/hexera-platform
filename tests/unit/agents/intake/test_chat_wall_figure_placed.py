# Responsibility: Verify CHAT-F2 (dev, 11 Dec, job afad3050, exercise_jion at 2 mm): after delivery the reply said "0.86
# elements through the thinnest wall, versus 2 planned; target at least 1.8" with no place and no thickness. That is the
# checks' row (fea.check.rows through_wall_min) and the result's caveat, which carry no place; the overview placed the
# figure (the 1.68 mm thin spot on Face_7 at about (4.33, -31.82, 9.01)). Every copy of the figure in the chat's block
# now carries that place and the wall's thickness, and "Not measured on this mesh." beside the measured 0.86 is gone.
# Boundaries: the job store stubbed with the job's real stored shapes.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from meshpipeline.application import run_context as RC

ROW = {"gating": False, "key": "through_wall_min", "label": "Elements through the thinnest wall (2 planned; read to "
       "within 10%)", "limit": 1.8, "measured": 0.86, "ok": False, "op": ">=",
       "words": "Elements through the thinnest wall (2 planned; read to within 10%): measured 0.86, limit at least 1.8"}
THROUGH_WALL = {"min": 0.86, "needed": 2, "ok": False, "short": [], "words": "Not measured on this mesh."}
INDEX = {
    "version": 1, "rule": "CHAT-llm13", "unit": "mm", "through_wall": {"min": 0.86, "needed": 2},
    "walls": [{"zone": "W3", "faces": ["Face_3"], "thickness_mm": 1.9351, "measured_size_mm": 1.9791,
               "through_wall": 0.98, "needed": 0.968, "at_mm": [-6.388, 22.048, 20.413]}],
    "faces": {
        "Face_7": {"centre_mm": [6.349, -29.5, 0.0], "edge_mm": [1.2034, 1.9603, 2.6608],
                   "thin_spots": [{"at_mm": [4.329, -31.819, 9.014], "thickness_mm": 1.6839, "size_mm": 1.9603,
                                   "through_wall": 0.86}],
                   "through_wall": 1.11, "wall_mm": 2.1855, "wall_faces": ["Face_7"]},
        "Face_3": {"centre_mm": [-6.388, 22.048, 20.413], "edge_mm": [1.1753, 1.9791, 2.6523],
                   "through_wall": 0.98, "wall_mm": 1.9351, "wall_faces": ["Face_3"]}}}
FINAL = {"requirement_caveats": [{"kind": "measured_verdict", "rule": "VER-2", "missed": [
    {"op": ">=", "key": "through_wall_min", "label": ROW["label"], "limit": 1.8, "words": ROW["words"],
     "measured": 0.86}]}]}


def _reader(index):
    async def read(job_id):
        job = SimpleNamespace(status="succeeded", final_result=FINAL, created_at=None, completed_at=None)
        return job, {"surface": {"fea": {"check": {"rows": [dict(ROW)]}, "through_wall": dict(THROUGH_WALL)},
                                 "place_index": index}}
    return read


def test_every_copy_of_the_thin_wall_figure_names_the_face_and_the_thickness():
    block = asyncio.run(RC.for_chat("afad3050", "", reader=_reader(INDEX)))
    at = block["thinnest_wall_is_at"]
    assert at["where"] == "a thin spot on Face_7" and at["face"] == "Face_7", at
    assert at["wall_mm"] == 1.6839 and at["at_mm"] == [4.329, -31.819, 9.014], at
    row = next(r for r in block["asks"] if "thinnest wall" in r["label"])
    assert row["where"] == "a thin spot on Face_7" and row["wall_mm_there"] == 1.6839, row
    tw = block["measured"]["through_the_wall"]
    assert tw["where"] == "a thin spot on Face_7" and "words" not in tw, tw
    assert "with its face" in RC.block_text(block) or "Face_7" in RC.block_text(block)


def test_an_unplaced_figure_is_left_as_it_was():
    bare = {**INDEX, "walls": [], "faces": {"Face_3": INDEX["faces"]["Face_3"]}}
    block = asyncio.run(RC.for_chat("afad3050", "", reader=_reader(bare)))
    assert "thinnest_wall_is_at" not in block
    row = next(r for r in block["asks"] if "thinnest wall" in r["label"])
    assert "where" not in row
