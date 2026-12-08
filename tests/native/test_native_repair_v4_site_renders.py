# Responsibility: Prove `site_renders.render_sites` draws REAL before/after pictures of a repaired site from two real
#                 STEP files - a plate with a thin fin (the input) and the plate with the fin removed (the output) -
#                 inside its time limit, with one camera for both sides.
# Boundaries: the native tier (OCCT + vtk off screen). The framing rules are unit-tested in
#             tests/unit/cad/repair_v4/test_site_renders.py.
from __future__ import annotations

import io
from pathlib import Path

import pytest

pytest.importorskip("OCP.BRepPrimAPI", reason="the CAD kernel is a native-tier dependency")
pytest.importorskip("pyvista", reason="vtk is a native-tier dependency")

from meshpipeline.cad.repair_v4.site_renders import WHOLE_VIEWS, RepairedSite, render_sites  # noqa: E402

FIN = (38.0, 9.5, 10.0, 40.0, 10.5, 14.0)       # a 2 x 1 x 4 mm fin on the plate's top edge


def _write_step(shape, path: Path) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    assert writer.Write(str(path)) == IFSelect_RetDone


@pytest.fixture(scope="module")
def pair(tmp_path_factory) -> tuple[Path, Path]:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    root = tmp_path_factory.mktemp("site-renders")
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(40, 20, 10)).Shape()
    fin = BRepPrimAPI_MakeBox(gp_Pnt(*FIN[:3]), gp_Pnt(*FIN[3:])).Shape()
    fused = BRepAlgoAPI_Fuse(plate, fin).Shape()
    _write_step(fused, root / "in.step")
    _write_step(plate, root / "out.step")
    return root / "in.step", root / "out.step"


def test_a_removed_fin_is_drawn_before_and_after_with_one_camera(pair):
    from PIL import Image

    before_path, after_path = pair
    site = RepairedSite("S1", defect_class="fin", op="remove_fin", bbox=FIN)
    out = render_sites(before_path, after_path, [site], budget_s=120)
    assert out.ok, out.error
    assert out.seconds < 120
    [drawn] = out.sites
    assert drawn.site is site and drawn.before_png and drawn.after_png
    assert drawn.before_png != drawn.after_png, "the fin's removal does not show"
    for png in (drawn.before_png, drawn.after_png):
        assert Image.open(io.BytesIO(png)).size == (768, 768)
    # framed on the site: the camera looks at the fin's centre
    centre = tuple((FIN[i] + FIN[i + 3]) / 2 for i in range(3))
    assert drawn.camera.focal_point == pytest.approx(centre)
    assert [v.name for v in out.whole] == list(WHOLE_VIEWS)
    assert all(v.before_png and v.after_png for v in out.whole)
    assert len(out.model_images()) == 2 + 2 * len(WHOLE_VIEWS)


def test_named_faces_frame_a_site_and_a_missing_one_is_skipped(pair):
    before_path, after_path = pair
    out = render_sites(before_path, after_path, [
        RepairedSite("S1", "fin", "remove_fin", faces_before=(1,)),
        RepairedSite("S2", "fin", "remove_fin", faces_before=(9999,)),
    ], budget_s=120, whole_views=False)
    assert out.ok, out.error
    assert [p.site.site_id for p in out.sites] == ["S1"] and out.skipped_sites == ("S2",)
    assert out.whole == ()


def test_an_unreadable_input_is_a_result(tmp_path):
    bad = tmp_path / "bad.step"
    bad.write_text("not a step file")
    out = render_sites(bad, bad, [RepairedSite("S1", "c", "o", bbox=FIN)], budget_s=60)
    assert not out.ok and out.error
