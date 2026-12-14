# Responsibility: Verify PIC-look1 - every picture the reviewer takes gets a user's copy in the viewport's look (its
# gradient, copper parts, dark lines), the page and the report show the copy, and the reviewer's own pictures stay the
# same bytes they were with no copy at all.
from __future__ import annotations

import asyncio
import base64
import io

import numpy as np
import pytest

from meshpipeline.render import user_look as UL

TOP, FOOT = np.array(UL.BACKGROUND_TOP), np.array(UL.BACKGROUND_FOOT)


def _near(px, rgb, tol=6) -> bool:
    return bool(np.all(np.abs(np.asarray(px[:3], dtype=int) - np.asarray(rgb, dtype=int)) <= tol))


def _png(arr) -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(np.asarray(arr, dtype=np.uint8)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


# the palette: the viewport's numbers and its part rule

def test_the_look_is_the_viewports():
    assert UL.BACKGROUND_TOP == (0x14, 0x13, 0x11) and UL.BACKGROUND_FOOT == (0x38, 0x33, 0x2E)
    assert UL.LABEL_PLATE[:3] == (14, 13, 12) and 0.65 <= UL.LABEL_PLATE[3] / 255 <= 0.75
    assert UL.PART_COLOURS[0] == (0xB0, 0x65, 0x3A)
    assert [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in UL.PART_COLOURS[1:]] == [
        "#c58fa3", "#bdb784", "#8fbfbf", "#d4ad3c", "#8aa83a", "#8e5aa6", "#a89f91"]
    assert UL.EDGE == (28, 23, 20) and UL.LINE_WIDTH == 1.0
    assert UL.AMBIENT == pytest.approx(0.2) and UL.DIFFUSE == pytest.approx(0.85) and 0 < UL.SPECULAR < 0.5


def test_one_part_is_copper_whatever_its_faces_or_groups_are_called():
    copper = UL.PART_COLOURS[0]
    assert set(UL.assign(["Face_1", "Face_2", "Face_9"]).values()) == {copper}
    assert set(UL.assign(["free", "solid"]).values()) == {copper}
    assert set(UL.assign(["Model_Bracket", "Model_Bracket_solid"]).values()) == {copper}


def test_an_assembly_takes_one_colour_per_part_in_the_order_parts_appear():
    got = UL.assign(["Part_1_Face_1", "Part_1_Face_2", "Part_2_Face_1", "Part_3_Face_4", "Part_2_Face_7"])
    assert got["Part_1_Face_1"] == got["Part_1_Face_2"] == UL.PART_COLOURS[0]
    assert got["Part_2_Face_1"] == got["Part_2_Face_7"] == UL.PART_COLOURS[1]
    assert got["Part_3_Face_4"] == UL.PART_COLOURS[2]
    model = UL.assign(["Model_A", "Model_A_solid", "Model_B", "Model_B_solid"])
    assert model["Model_A"] == model["Model_A_solid"] != model["Model_B"] == model["Model_B_solid"]


def test_flow_patches_take_one_colour_each_and_a_far_field_stays_quiet():
    got = UL.assign(["inlet", "outlet", "wall", "farfield"], {"farfield": "farfield"})
    assert [got[n] for n in ("wall", "inlet", "outlet")] == list(UL.PART_COLOURS[:3])
    assert got["farfield"] == UL.CONTEXT_COLOUR and UL.CONTEXT_COLOUR not in UL.PART_COLOURS
    assert list(got) == ["inlet", "outlet", "wall", "farfield"], "the patches come back in the order given"


@pytest.mark.parametrize("wall", ["wall", "Wall", "WALL_pipe", "walls"])
def test_a_wall_takes_the_body_copper_first_and_the_other_patches_follow_in_order(wall):
    got = UL.assign(["inlet", "outlet", wall, "symmetry"])
    assert got[wall] == UL.PART_COLOURS[0] == (0xB0, 0x65, 0x3A)
    assert [got[n] for n in ("inlet", "outlet", "symmetry")] == list(UL.PART_COLOURS[1:4])
    # a name that only contains "wall" is not a wall patch
    other = UL.assign(["inlet", "inner_wall"])
    assert other["inlet"] == UL.PART_COLOURS[0] and other["inner_wall"] == UL.PART_COLOURS[1]
    # two walls: both before the rest, in their own order
    two = UL.assign(["inlet", "wall_b", "outlet", "wall_a"])
    assert [two[n] for n in ("wall_b", "wall_a", "inlet", "outlet")] == list(UL.PART_COLOURS[:4])


def test_the_copy_sits_beside_its_picture(tmp_path):
    assert UL.user_path(tmp_path / "004.png") == tmp_path / "004.user.png"
    assert UL.user_path(tmp_path / "cad_compare_body.png").name == "cad_compare_body.user.png"
    assert UL.is_user_copy(UL.user_path("a/b.png")) and not UL.is_user_copy("a/b.png")


def test_the_gradient_runs_near_black_charcoal_at_the_top_to_warm_charcoal_at_the_foot():
    g = UL.gradient(240, 320)
    assert g.shape == (240, 320, 3)
    assert _near(g[0, 0], TOP, 0) and _near(g[-1, -1], FOOT, 0)


def test_a_label_is_light_words_on_a_dark_plate():
    from PIL import Image
    img = Image.new("RGB", (400, 120), (255, 255, 255))
    UL.label(img, "CAD (your file)", (10, 10), size=20)
    a = np.asarray(img)
    plate = a[12:36, 12:150]
    assert plate.mean() < 140, "the plate is not dark"
    assert plate.max() > 200, "no light words on the plate"
    assert _near(a[100, 380], (255, 255, 255), 0), "the label drew outside its plate"


# the render backend: the copy is drawn, and the reviewer's pictures do not change

gmsh = pytest.importorskip("gmsh")


def _box_msh(path, groups=("Part_1_Face_1", "Part_2_Face_1")):
    owned = not gmsh.isInitialized()
    if owned:
        gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("two")
        a = gmsh.model.occ.addBox(0, 0, 0, 0.04, 0.03, 0.02)
        b = gmsh.model.occ.addBox(0.05, 0, 0, 0.02, 0.03, 0.03)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.006)
        gmsh.model.mesh.generate(2)
        for name, sol in zip(groups, (a, b), strict=True):
            faces = [t for _d, t in gmsh.model.getBoundary([(3, sol)], oriented=False)]
            g = gmsh.model.addPhysicalGroup(2, faces)
            gmsh.model.setPhysicalName(2, g, name)
        gmsh.write(str(path))
        gmsh.model.remove()
    finally:
        if owned:
            gmsh.finalize()


def _volume(path):
    import pyvista as pv
    grid = pv.ImageData(dimensions=(9, 7, 5), spacing=(0.005, 0.005, 0.005)).cast_to_unstructured_grid()
    grid.save(str(path))


def _backend(tmp_path, save):
    from meshpipeline.contracts.review_evidence import ArtifactFormat, ResolvedArtifact
    from meshpipeline.sandbox.backend import MeshRenderBackend
    from meshpipeline.sandbox.render_inputs import RenderMetadata, ResolvedRenderInputs
    msh, vol = tmp_path / "two.msh", tmp_path / "vol.vtu"
    if not msh.exists():
        _box_msh(msh)
        _volume(vol)
    inputs = ResolvedRenderInputs(surface=ResolvedArtifact("mesh_paths.surface", msh, ArtifactFormat.GMSH_MSH),
                                  volume=ResolvedArtifact("mesh_paths.volume", vol, ArtifactFormat.VTK_VTU))
    return MeshRenderBackend(inputs, RenderMetadata("m", {}), save_dir=save)


def _views(be):
    from meshpipeline.sandbox.render_inputs import ResolvedRegion
    be.take_screenshot()
    be.set_camera_preset("top")
    be.take_screenshot()
    be.toggle_patch("Part_1_Face_1", False)
    be.take_screenshot()
    be.toggle_patch("Part_1_Face_1", True)
    be.go_to_coordinates(0.02, 0.015, 0.01, 0.05, preset="iso", patch_name="Part_2_Face_1")
    be.take_screenshot()
    be.reset_view()
    be.zoom(1.8)
    be.take_screenshot()
    be.zoom_to_region(0.5, 0.5, 3.0)
    be.inspect_region(ResolvedRegion("slice_z", "slice", (0.0, 0.0, 1.0), (0.02, 0.015, 0.01)))
    be.reset_view()
    be.take_screenshot()


@pytest.fixture(scope="module")
def drawn(tmp_path_factory):
    """The same views drawn twice: with the user's copies, and with them switched off."""
    tmp = tmp_path_factory.mktemp("look")
    out = {}
    try:
        for on in (True, False):
            UL.ENABLED = on
            save = tmp / ("with" if on else "without")
            be = _backend(tmp, save)
            try:
                _views(be)
            finally:
                be.close()
            out[on] = save
    finally:
        UL.ENABLED = True
    return out


def test_the_reviewers_pictures_are_the_same_bytes_with_or_without_the_copies(drawn):
    with_, without = (sorted(drawn[k].glob("[0-9][0-9][0-9].png")) for k in (True, False))
    assert len(with_) == len(without) == 8
    for a, b in zip(with_, without, strict=True):
        assert a.read_bytes() == b.read_bytes(), f"the reviewer's picture {a.name} changed"
    # and they are still the review's own look: a white background
    from PIL import Image
    first = np.asarray(Image.open(with_[0]).convert("RGB"))
    assert _near(first[0, 0], (255, 255, 255), 0) and _near(first[-1, -1], (255, 255, 255), 0)


def test_every_picture_has_its_copy_with_the_viewports_gradient_corners(drawn):
    from PIL import Image
    shots = sorted(drawn[True].glob("[0-9][0-9][0-9].png"))
    for shot in shots:
        copy = UL.user_path(shot)
        assert copy.is_file(), f"no user's copy of {shot.name}"
        a = np.asarray(Image.open(copy).convert("RGB"))
        assert a.shape == np.asarray(Image.open(shot)).shape[:2] + (3,)
        if shot.name in ("005.png", "006.png"):     # zoomed in and a magnified crop: the part fills the corners
            continue
        assert _near(a[0, 0], TOP) and _near(a[0, -1], TOP), f"{copy.name}: the top corners are not near-black charcoal"
        assert _near(a[-1, 0], FOOT) and _near(a[-1, -1], FOOT), f"{copy.name}: the foot corners are not warm charcoal"
    assert not list(drawn[False].glob("*.user.png")), "a copy was drawn while switched off"


def test_the_copy_shows_the_parts_in_their_colours_and_the_lines_dark(drawn):
    from PIL import Image
    a = np.asarray(Image.open(UL.user_path(drawn[True] / "001.png")).convert("RGB")).astype(int)
    drawn_px = a[np.any(np.abs(a - UL.gradient(*a.shape[:2]).astype(int)) > 12, axis=2)]
    assert len(drawn_px) > 5000, "nothing drawn on the gradient"
    hue = drawn_px[:, 0] - drawn_px[:, 2]
    assert (hue > 40).mean() > 0.3, "no copper part in the copy"
    dark = (drawn_px.max(axis=1) < 60).mean()
    assert 0.01 < dark < 0.6, "the mesh lines do not read (or swallow the part)"
    # the slice too: the part's colour on the gradient, not the review's pale blue
    s = np.asarray(Image.open(UL.user_path(drawn[True] / "007.png")).convert("RGB")).astype(int)
    centre = s[s.shape[0] // 2 - 20: s.shape[0] // 2 + 20, s.shape[1] // 2 - 20: s.shape[1] // 2 + 20]
    assert (centre[..., 0] - centre[..., 2]).mean() > 40


def test_a_copy_left_under_a_number_by_an_earlier_session_is_cleared(tmp_path):
    from meshpipeline.sandbox.capture import SessionCapture
    stale = UL.user_path(tmp_path / "001.png")
    stale.write_bytes(b"old")
    cap = SessionCapture(tmp_path)
    cap.save_and_encode(b"new picture")
    assert not stale.exists()
    assert cap.save_user_copy(b"copy") == stale and stale.read_bytes() == b"copy"
    assert SessionCapture(None).save_user_copy(b"x") is None


def test_a_copy_that_cannot_be_drawn_costs_the_review_nothing(tmp_path, monkeypatch):
    be = _backend(tmp_path, tmp_path / "s")
    try:
        def boom(*_a, **_k):
            raise RuntimeError("no copy today")
        monkeypatch.setattr(UL, "png_bytes", boom)
        b64 = be.take_screenshot()
        assert base64.b64decode(b64)[:4] == b"\x89PNG"
        assert be.last_shot_path.is_file() and not UL.user_path(be.last_shot_path).exists()
    finally:
        be.close()


# the CAD beside the mesh

def test_the_cad_comparison_has_a_copy_in_the_look_and_the_reviewers_stays_white(tmp_path):
    import pyvista as pv
    from PIL import Image

    from meshpipeline.agents.reviewer import cad_views as CV
    from meshpipeline.engines.cad_fidelity import Surface
    m = pv.Sphere(radius=0.02, theta_resolution=24, phi_resolution=16).triangulate()
    tris = m.faces.reshape(-1, 4)[:, 1:]
    s = Surface(np.asarray(m.points), tris, np.full(len(tris), 0.004))
    spot = CV.Spot(CV.VIEW_BODY, (0.0, 0.0, 0.0), (1.0, -1.0, 0.8), 0.06, "body")
    ai = CV.render(s, s, spot, tmp_path / "cad_compare_body.png")
    user = CV.render(s, s, spot, UL.user_path(ai), user=True)
    a = np.asarray(Image.open(ai).convert("RGB"))
    u = np.asarray(Image.open(user).convert("RGB"))
    assert _near(a[-1, -1], (255, 255, 255), 0)
    assert _near(u[0, -1], TOP) and _near(u[-1, -1], FOOT)
    # the titles sit on dark plates, never white boxes
    assert u[14:30, 14:120].mean() < 120


# the page and the report get the copy; the model never does

def test_the_runtime_reads_the_copy_beside_a_picture_and_nothing_when_there_is_none(tmp_path):
    from meshpipeline.agents.reviewer.render_runtime import user_copy_b64
    shot = tmp_path / "003.png"
    shot.write_bytes(b"ai")
    assert user_copy_b64(str(shot)) == ""
    UL.user_path(shot).write_bytes(b"copy")
    assert base64.b64decode(user_copy_b64(str(shot))) == b"copy"
    assert user_copy_b64("") == ""


class _Pub:
    def __init__(self):
        self.pictures = []

    async def ascreenshot(self, image_b64: str, op_id: str = "", caption: str = "") -> None:
        self.pictures.append(image_b64)


def test_the_page_is_sent_the_copy_and_an_older_picture_with_none_as_it_is(monkeypatch):
    import meshpipeline.agents.reviewer.visual as visual
    from meshpipeline.trace import policy as trace_policy
    monkeypatch.setattr(trace_policy, "current_mode", lambda: trace_policy.RAW)
    ai = _png(np.full((60, 80, 3), 255) - np.arange(80)[None, :, None])
    copy = _png(UL.gradient(60, 80))
    pub = _Pub()
    pics = visual._LivePictures(pub, "s")

    def content(b64):
        return [{"type": "text", "text": "t"}, {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]
    asyncio.run(pics(content(ai), "Wall, front", copy))
    assert pub.pictures == [visual.compact_picture(copy)]
    # the same view again (the same picture the model saw) is not sent twice, whatever its copy
    asyncio.run(pics(content(ai), "Wall, front", _png(UL.gradient(60, 81))))
    assert len(pub.pictures) == 1
    # no copy (an older renderer): the picture itself
    ai2 = _png(np.full((60, 80, 3), 200) - np.arange(80)[None, :, None])
    asyncio.run(pics(content(ai2), "Mesh, top"))
    assert pub.pictures[-1] == visual.compact_picture(ai2)
    # a blank picture the model saw is not shown, even with a copy on a gradient
    asyncio.run(pics(content(_png(np.full((60, 80, 3), 255))), "Without free", copy))
    assert len(pub.pictures) == 2


def test_the_report_shows_the_copy_and_the_chat_model_still_gets_the_reviewers_picture(tmp_path, monkeypatch):
    from meshpipeline.application import chat_views, signoff_delivery
    review = tmp_path / "review_1"
    review.mkdir()
    ai = np.full((300, 400, 3), 255, dtype=np.uint8)
    ai[5::10, :] = 0
    ai[:, 5::10] = 0
    from PIL import Image
    Image.fromarray(ai).save(review / "001.png")
    Image.fromarray(UL.gradient(300, 400)).save(UL.user_path(review / "001.png"))
    picked = chat_views.pick(tmp_path)
    assert [p.name for p, _c in picked] == ["001.png"], "the chat model must keep the reviewer's own picture"
    pics = signoff_delivery._pictures(tmp_path)
    assert len(pics) == 1
    raw = base64.b64decode(pics[0]["src"].split(",", 1)[1])
    assert raw == UL.user_path(review / "001.png").read_bytes()


def test_a_viewer_tool_hands_the_model_its_picture_and_the_page_the_copy(tmp_path):
    from meshpipeline.agents.reviewer.render_runtime import ReviewerRenderRuntime
    from meshpipeline.contracts.review_evidence import EvidenceItem
    shot = tmp_path / "002.png"
    shot.write_bytes(b"the reviewer's picture")
    UL.user_path(shot).write_bytes(b"the user's copy")

    class _Lane:
        async def run(self, fn, *args):
            return fn(*args)

    class _Session:
        def execute(self, command):
            return EvidenceItem(evidence_id="select_view-001", seq=1, label="top view", purpose="p",
                                image_ref=str(shot), command_kind="select_view")

    rt = ReviewerRenderRuntime(session=_Session(), mesh_units="m", lane=_Lane())
    typed = asyncio.run(rt.execute_typed("set_camera_preset", {"preset": "top"}))
    url = typed.content[1]["image_url"]["url"]
    assert base64.b64decode(url.split(",", 1)[1]) == b"the reviewer's picture"
    assert base64.b64decode(typed.user_image_b64) == b"the user's copy"
    assert "user" not in str(typed.content), "the model was told about the copy"
    # a view with no copy beside it: none, and the page shows the picture
    UL.user_path(shot).unlink()
    assert asyncio.run(rt.execute_typed("set_camera_preset", {"preset": "top"})).user_image_b64 == ""
