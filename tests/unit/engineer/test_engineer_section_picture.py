# Responsibility: The AI engineer cuts its own mesh the way the user's Section does (Areen, 15 Dec): a section picture
# keeps whole elements on one side and draws the elements cut through on the plane, so it can count elements across a
# wall; a section of the part alone (no mesh) is refused with the way to ask.
# Boundaries: a synthetic block of tetrahedra for the picture; one real gmsh build with recorded model replies.
# Collaborates with: meshpipeline.engineer.pictures, meshpipeline.engineer.session.
from __future__ import annotations

import asyncio
import io

import numpy as np
import pytest

from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer.ports import Recorded, reply


def _block_cells(n=5, size=10.0):
    from tests.unit.engines.test_fea_section import _block
    pts, tets, _p = _block(n, size)
    return pts, [tets]


def test_the_section_faces_are_whole_elements_with_the_plane_filled():
    pts, cells = _block_cells(5)
    got = PIC.section_faces(pts, cells, 0, 5.1)
    assert got["cells"] == len(cells[0]) and got["cut"].any()
    # the faces on the plane are element faces within one element of it, filling the 10 x 10 cross-section
    on = got["tris"][got["cut"]]
    c = pts[on].mean(axis=1)
    assert np.all(np.abs(c[:, 0] - 5.1) < 10 / 5)
    area = 0.5 * np.linalg.norm(np.cross(pts[on[:, 1]] - pts[on[:, 0]], pts[on[:, 2]] - pts[on[:, 0]]), axis=1)
    projected = 0.5 * np.abs(np.cross(pts[on[:, 1]] - pts[on[:, 0]], pts[on[:, 2]] - pts[on[:, 0]])[:, 0])
    assert abs(projected.sum() - 100.0) < 1e-6 and area.sum() >= 100.0


def test_a_hexahedral_mesh_cuts_by_its_quads():
    g = np.linspace(0, 4, 5)
    X, Y, Z = np.meshgrid(g, g, g, indexing="ij")
    pts = np.stack([X.ravel(), Y.ravel(), Z.ravel()], axis=1)
    idx = np.arange(125).reshape(5, 5, 5)
    hexes = np.asarray([[idx[i, j, k], idx[i + 1, j, k], idx[i + 1, j + 1, k], idx[i, j + 1, k],
                         idx[i, j, k + 1], idx[i + 1, j, k + 1], idx[i + 1, j + 1, k + 1], idx[i, j + 1, k + 1]]
                        for i in range(4) for j in range(4) for k in range(4)])
    got = PIC.section_faces(pts, [hexes], 2, 2.5)
    # 16 quads on the plane (a 4 x 4 cut), drawn as 32 triangles; their edges are the quads' own
    assert int(got["cut"].sum()) == 32
    assert int((got["faces"][:, 3] >= 0).sum()) > 0


def test_the_picture_looks_at_the_cut_and_says_what_it_shows(tmp_path):
    pts, cells = _block_cells(5)

    class _Scene:
        box = [0, 0, 0, 10, 10, 10]
        diag = float(np.sqrt(300))
    data, info = PIC.section(_Scene(), pts, cells, axis="x", at_mm=5.1)
    from PIL import Image
    img = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))
    assert info["section"]["faces_on_cut"] > 0 and "cut face" in info["view"]
    # the middle of the picture is the cut, not the background
    h, w = img.shape[:2]
    assert tuple(img[h // 2, w // 2]) != tuple(PIC.BG)
    other, info2 = PIC.section(_Scene(), pts, cells, axis="x", at_mm=5.1, keep="above")
    assert info2["section"]["kept"] == "above" and other != data


def test_the_engineer_cuts_its_own_build(tmp_path):
    pytest.importorskip("gmsh")
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import QUALITY, checker_passes, derived, result, session
    seen = {}

    def look(messages):
        seen["part"] = result(messages, "look_picture")
        return reply(("look_picture", {"show": "mesh", "section": {"axis": "y", "keep": "below"}}))

    def done(messages):
        seen["mesh"] = result(messages, "look_picture")
        return reply(("ask_user", {"question": "Fine like this?"}))
    eng = Recorded([
        reply(("set_size", {"where": ["all"], "size_mm": 4, "sources": {"size_mm": derived("20 mm block / 5")}}),
              ("state_plan", {"message": "Both blocks at 4 mm. Engine: gmsh.", "acceptance": [*QUALITY]}),
              ("build", {})),
        reply(("look_picture", {"show": "part", "section": {"axis": "y"}})),
        look,
        done,
    ])
    s = session(tmp_path, SP.two_blocks(tmp_path), eng, checker_passes())
    asyncio.run(s.turn("something reasonable"))
    assert "show 'mesh'" in seen["part"]["refused"]
    got = seen["mesh"]
    assert got["section"]["axis"] == "y" and got["section"]["faces_on_cut"] > 0 and got["section"]["elements"] > 100
    assert (s.dir / "pictures" / f"{got['look']}.png").stat().st_size > 1000
