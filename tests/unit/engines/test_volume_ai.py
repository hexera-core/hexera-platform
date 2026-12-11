"""AIVOL-1..4: the FEA / CFD AI loop's reader, finder, pictures and decision call, on small synthetic meshes."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.engines import volume_ai_decide as VD
from meshpipeline.engines import volume_ai_find as VF
from meshpipeline.engines import volume_ai_mesh as VM
from meshpipeline.engines import volume_ai_pictures as VP
from meshpipeline.engines.shell_ai_decide import Usage

KUHN = np.array([[0, 1, 2, 6], [0, 2, 3, 6], [0, 3, 7, 6], [0, 7, 4, 6], [0, 4, 5, 6], [0, 5, 1, 6]])


def _plate(n_through: int, size: float | None = None) -> VM.VolumeMesh:
    """A 16 x 8 x 4 mm plate of tetrahedra, `n_through` element layers through its 4 mm, each CAD side its own
    face tag."""
    h = size or 4.0 / n_through
    xs, ys, zs = np.arange(0, 16 + 1e-9, h), np.arange(0, 8 + 1e-9, h), np.linspace(0, 4, n_through + 1)
    X = np.stack(np.meshgrid(xs, ys, zs, indexing="ij"), axis=-1).reshape(-1, 3)
    nx, ny, nz = len(xs), len(ys), len(zs)
    i, j, k = (a.ravel() for a in np.meshgrid(np.arange(nx - 1), np.arange(ny - 1), np.arange(nz - 1), indexing="ij"))

    def n(a, b, c):
        return (a * ny + b) * nz + c
    H = np.stack([n(i, j, k), n(i + 1, j, k), n(i + 1, j + 1, k), n(i, j + 1, k), n(i, j, k + 1),
                  n(i + 1, j, k + 1), n(i + 1, j + 1, k + 1), n(i, j + 1, k + 1)], axis=1)
    T = H[:, KUHN].reshape(-1, 4)
    m, _p, _f = VM.tets_to_faces(X, T)
    F = m["verts"].reshape(-1, 3)[len(m["neighbour"]):]
    P = X[F]
    nrm = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    ax = np.argmax(np.abs(nrm), axis=1)
    tag = ax * 2 + (nrm[np.arange(len(nrm)), ax] > 0)
    v = VM.from_tets(X, T, tri_keys={int(t): F[tag == t] for t in np.unique(tag)}, source="plate")
    v.order = 2
    return v


def test_tets_become_closed_cells_with_outward_boundary():
    v = _plate(2)
    C, S = v.face_geometry
    vol, cc = v.cell_geometry
    acc = np.zeros((v.n_cells, 3))
    np.add.at(acc, v.m["owner"], S)
    np.add.at(acc, v.m["neighbour"], -S[: v.n_internal])
    assert np.abs(acc).max() < 1e-9
    assert np.isclose(vol.sum(), 16 * 8 * 4)
    b = np.arange(v.n_internal, v.n_faces)
    assert (np.einsum("ij,ij->i", S[b], C[b] - cc[v.m["owner"][b]]) > 0).all()
    assert len({p["name"] for p in v.patches}) == 6


def test_finder_flags_one_element_through_a_wall_and_not_three():
    bad = VF.find(_plate(1))
    good = VF.find(_plate(3))
    assert any("thin_wall" in s.kinds for s in bad.sections)
    assert not any("thin_wall" in s.kinds for s in good.sections)
    fact = next(f for s in bad.sections for f in s.facts if f.startswith("too few elements through a wall"))
    assert "aim at least 2" in fact


def test_the_findings_keep_each_kinds_own_figures():
    """A change is judged on the measure flagged for its area: the findings carry every spot with its per-kind
    figures (a thin wall: the elements through it)."""
    f = VF.find(_plate(1))
    walls = [sp for sp in f.found if sp.kind == "thin_wall"]
    assert walls and f.spots["thin_wall"] == sum(len(sp.at) for sp in walls)
    assert all(float(c) < 2 for sp in walls for c in sp.vals["count"])


def test_the_finder_counts_a_wall_as_the_region_tool_does():
    """VER-mark29: one through-wall measure - each flagged line's count is the region tool's through_layers on the
    same line (a one-layer plate reads 1 layer, however many tets the layer is cut into)."""
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    v = _plate(1)
    f = VF.find(v)
    sp = next(sp for sp in f.found if sp.kind == "thin_wall")
    C, S = v.face_geometry
    N = S / np.linalg.norm(S, axis=1)[:, None]
    fs = np.array([int(x[0]) for x in sp.faces])
    o = C[fs] - N[fs] * 1e-9
    _th, ly, _a = RT.through_layers(v.points, v.tets, v.m["owner"][fs], o, -N[fs], length=sp.vals["thick"])
    assert np.allclose(ly, sp.vals["count"], atol=0.02) and np.allclose(ly, 1.0, atol=0.1)


def test_a_rework_that_changes_the_mesh_elsewhere_is_flagged():
    base = _plate(2)
    same, line = VF.changed_elsewhere(base, base, (2.0, 2.0, 2.0), 2.0)
    assert same is None and "100%" in line
    moved, line = VF.changed_elsewhere(base, _plate(2, size=4.0), (2.0, 2.0, 2.0), 2.0)
    assert moved is not None and moved.kind == "changed_elsewhere"
    assert "changed by more than 15%" in line


def test_the_cut_crosses_every_cell_on_the_plane_once():
    v = _plate(2)
    faces, seg = VP.plane_cut(v, (8.0, 4.3, 2.0), (0.0, 1.0, 0.0))
    assert len(faces) and seg.shape == (len(faces), 2, 3)
    assert np.allclose(seg[:, :, 1], 4.3)


def test_a_section_picture_is_three_panels():
    v = _plate(1)
    f = VF.find(v)
    png = VP.section_picture(v, f.sections[0], cad=None)
    import io

    from PIL import Image
    im = Image.open(io.BytesIO(png))
    assert im.width > 2 * im.height - 50          # mesh | cut (no CAD given): two panels side by side


def test_every_menu_tool_says_how_it_acts_today():
    for kind in ("fea", "cfd"):
        menu = VD.menu_for(kind)
        for name in menu:
            assert VD.status_of(menu, name), name
    # the three FEA region tools are built (gmsh/fea_region_tools): truly local today
    for name in ("remesh_size", "improve_quality", "n_through_wall"):
        assert VD.status_of(VD.FEA_TOOLS, name) == "truly local today", name
    assert VD.status_of(VD.CFD_TOOLS, "wake_box") == "whole part re-meshed today"
    assert VD.status_of(VD.FEA_TOOLS, "size_here") == "whole part re-meshed today"
    assert VD.status_of(VD.FEA_TOOLS, "better_quality_here") == "truly local today"
    assert "box" not in VD.schema(VD.FEA_TOOLS)["function"]["parameters"]["properties"]


def test_one_ask_one_tool_a_local_tool_hides_the_whole_remesh():
    fea = VD.menu_for("fea")
    assert "remesh_size" in fea and "size_here" not in fea and "size_on_edges" not in fea
    assert "better_quality_here" in fea and "n_through_wall" in fea
    cfd = VD.menu_for("cfd")
    for name in cfd:
        assert VD.status_of(cfd, name)
    # the volume split serves the wake box's ask; the wall's own size stays the wall sizing tool's, both ways
    assert "refine_box" in cfd and "refine_near_patch" in cfd and "wake_box" not in cfd
    assert "size_on_faces" in cfd and "directions" not in cfd["size_on_faces"]
    assert VD.status_of(cfd, "refine_box") == "truly local today"


def _answer(payload: dict):
    call = SimpleNamespace(name="decide", arguments=json.dumps(payload))
    r = SimpleNamespace(ok=True, tool_calls=[call], assistant_text="", input_tokens=10, output_tokens=5,
                        cached_input_tokens=0, provider=SimpleNamespace(attempts=1))

    async def fake(**_k):
        return r
    return fake


@pytest.mark.parametrize("payload,verdict,tool", [
    ({"verdict": "fix", "tool": "n_through_wall", "args": {"count": 3}, "reason": "one element through", "sure": True},
     "fix", "n_through_wall"),
    ({"verdict": "fix", "tool": "size_here", "args": {"direction": "sideways"}, "reason": "x", "sure": True},
     "need_tool", ""),
    ({"verdict": "fix", "tool": "no_such_tool", "reason": "x", "sure": True}, "need_tool", ""),
    ({"verdict": "need_tool", "wanted": "a hex layer through this wall", "reason": "x", "sure": False},
     "need_tool", ""),
])
def test_the_decision_is_validated(payload, verdict, tool):
    v = _plate(1)
    f = VF.find(v)
    d = asyncio.run(VD.decide(kind="fea", sec=f.sections[0], summary=f.summary, picture=b"", geometry="plate",
                              usage=Usage(), call=_answer(payload), examples=False))
    assert d.verdict == verdict and d.tool == tool
    if verdict == "need_tool" and payload["verdict"] != "need_tool":
        assert d.source == "fallback"


def test_a_refused_change_is_told_to_the_next_round():
    """AIVOL-9: the loop's second round hears what was tried and why it was not kept; the first round hears nothing."""
    from types import SimpleNamespace
    sec = SimpleNamespace(signature="s", label="S1", kinds=["quality"], where="", facts=["worst 0.1"],
                          centre=(0.0, 0.0, 0.0), half_u_mm=1.0, half_v_mm=1.0, half_w_mm=1.0, h_mm=1.0)

    def text(**kw):
        m = VD.messages(kind="fea", sec=sec, summary=["x"], picture=b"", geometry="g", examples=False, **kw)
        return m[1]["content"][0]["text"]
    assert "Already tried" not in text()
    said = text(tried="remesh_size {\"size_mm\": 1.4}: 4 more elements past the limits")
    assert "Already tried here and NOT kept" in said and "4 more elements past the limits" in said
