# Responsibility: Verify the reviewer is shown the CAD beside the mesh and the CAD check's body-relative numbers (VER-21): the close-ups are chosen from measurement (the worst thin miss, else the thinnest region; the knife edge the mesh is farthest from), the facts line says the gap in millimetres against the part's thickness, the pictures enter the opening as evidence, the confirmed setup carries a quotable geometry line, and a shape claim is held to the measured body-relative verdict both ways.
# Boundaries: agents/reviewer (cad_views, unified.cad_view_parts, review_policy, visual.confirmed_setup) on synthetic metre surfaces and records; no model call and no rendering.
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("pyvista")

from meshpipeline.agents.reviewer import cad_views as CV  # noqa: E402
from meshpipeline.agents.reviewer.eligibility import AxisFinding  # noqa: E402
from meshpipeline.agents.reviewer.review_policy import judge, measured_veto, measurements_from  # noqa: E402
from meshpipeline.agents.reviewer.unified import CAD_ARTIFACT, cad_view_parts  # noqa: E402
from meshpipeline.agents.reviewer.visual import GEOMETRY_CONFIRMED, confirmed_setup  # noqa: E402
from meshpipeline.agents.reviewer.visual_surface import OpeningContext  # noqa: E402
from meshpipeline.contracts.evidence_ledger import EvidenceLedger, RenderViewEvidence  # noqa: E402
from meshpipeline.engines.cad_fidelity import Surface  # noqa: E402


def _surface(tris) -> Surface:
    T = np.asarray(tris, dtype=float)
    pts = T.reshape(-1, 3)
    return Surface(pts, np.arange(len(pts)).reshape(-1, 3), np.full(len(T), 0.05))


def _grid(x0, x1, y0, y1, z, nx, ny, flip=False):
    xs, ys = np.linspace(x0, x1, nx + 1), np.linspace(y0, y1, ny + 1)
    out = []
    for i in range(nx):
        for j in range(ny):
            a, b = [xs[i], ys[j], z(xs[i])], [xs[i + 1], ys[j], z(xs[i + 1])]
            c, d = [xs[i + 1], ys[j + 1], z(xs[i + 1])], [xs[i], ys[j + 1], z(xs[i])]
            tri = [[a, b, c], [a, c, d]]
            out += [t[::-1] for t in tri] if flip else tri
    return out


def _wing(root=0.03, chord=0.4, span=1.2):
    """A wedge wing closing to a knife edge at x = chord."""
    top = _grid(0, chord, 0, span, lambda x: root * (1 - x / chord), 40, 12)
    bot = _grid(0, chord, 0, span, lambda _x: 0.0, 40, 12, flip=True)
    le = [[[0, 0, 0], [0, 0, root], [0, span, root]], [[0, 0, 0], [0, span, root], [0, span, 0]]]
    return top + bot + le


def _record(**body) -> dict:
    return {"verdict": "concern", "verdicts": {"cad_to_mesh": "pass", "mesh_to_cad": "pass",
                                               "follows_body": body.pop("verdict", "concern")},
            "patches_compared": ["body"],
            "surface": {"mesh_to_cad": {"max_m": 0.0474}, "cad_to_mesh": {"max_m": 0.0627},
                        "body": {"rule": "VER-20", "cad_to_mesh": {"body_missed_share": 0.031},
                                 "mesh_to_cad": {"body_missed_share": 0.004}, **body}}}


def test_the_close_ups_are_chosen_from_measurement():
    cad = _surface(_wing())
    # a coarse mesh wall: a slab 30 mm thick standing over the whole wing, its trailing edge never followed
    lo, hi = (0.0, 0.0, -0.005), (0.6, 1.2, 0.03)
    import pyvista as pv
    box = pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=2).triangulate()
    f = np.asarray(box.faces).reshape(-1, 4)[:, 1:]
    wall = Surface(np.asarray(box.points), f, np.full(len(f), 0.1))
    spots = CV.choose_spots(cad, wall, None)
    assert [s.view_id for s in spots] == [CV.VIEW_BODY, CV.VIEW_THIN, CV.VIEW_EDGE]
    body, thin, edge = spots
    assert body.span > 1.2
    # no record of a thin miss: the CAD's thinnest region - towards the trailing edge (x near 0.4)
    assert thin.centre[0] > 0.3 and "thinnest part of your CAD" in thin.caption
    # the knife edge the mesh is farthest from - at the trailing edge
    assert edge.centre[0] > 0.3 and "sharpest edge" in edge.caption
    # framed close: at most a quarter of the body, never the body view
    assert thin.span <= CV.CLOSE_MAX_OF_BODY * 1.2 + 1e-9 and edge.span <= CV.CLOSE_MAX_OF_BODY * 1.2 + 1e-9


def test_a_recorded_thin_miss_is_where_the_reviewer_looks():
    cad = _surface(_wing())
    rec = _record(thin_worst_m=0.0627, thin_worst_thickness_m=0.004, thin_worst_at=[0.35, 0.6, 0.004])
    spots = CV.choose_spots(cad, None, rec)
    thin = next(s for s in spots if s.view_id == CV.VIEW_THIN)
    assert thin.centre == pytest.approx((0.35, 0.6, 0.004))
    assert "63 mm off where the part is about 4 mm thick" in thin.caption


def test_the_facts_line_gives_the_gap_against_the_part_in_millimetres():
    line = CV.facts_line({"quality": {"cad_fidelity": _record(
        thin_worst_m=0.0627, thin_worst_thickness_m=0.004, wall_cell_m=0.036, cad_thin5_m=0.003)}})
    assert "up to 63 mm from your CAD" in line
    assert "63 mm off where the part is about 4 mm thick" in line
    assert "3.1% of the CAD surface" in line
    assert "about 36 mm against 3 mm for the thinnest 5%" in line and "0.1 cells across it" in line
    assert "the check's verdict on this: concern" in line
    assert CV.facts_line({"quality": {}}) == "" and CV.facts_line(None) == ""


def test_no_record_no_views_and_no_failure(tmp_path):
    assert CV.build(tmp_path, {"quality": {}}, tmp_path / "out") == ()
    assert CV.build(tmp_path / "missing", None, tmp_path / "out") == ()


def test_the_pictures_enter_the_opening_as_evidence():
    L = EvidenceLedger()
    op = OpeningContext(nav_context={}, patch_colour_legend="", initial_screenshot_b64="AAAA", has_geometry=True,
                        patch_names=["body"], cad_opening=True,
                        cad_views=(CV.CadView(CV.VIEW_THIN, "the thinnest part", "BBBB"),
                                   CV.CadView(CV.VIEW_EDGE, "the sharpest edge", "CCCC")))
    parts = cad_view_parts(op, L)
    assert "FIRST picture above is your CAD" in parts[0]["text"]
    images = [p for p in parts if p.get("type") == "image_url"]
    assert [p["image_url"]["url"][-4:] for p in images] == ["BBBB", "CCCC"]
    ids = [p["text"] for p in parts if p.get("type") == "text" and p["text"].startswith("[evidence:")]
    assert len(ids) == 2
    recs = [L.get(i[len("[evidence: "):-1]) for i in ids]
    assert all(isinstance(r, RenderViewEvidence) and r.usable and r.artifact_key == CAD_ARTIFACT for r in recs)
    # an opening without comparisons adds nothing
    assert cad_view_parts(OpeningContext(nav_context={}, patch_colour_legend="", initial_screenshot_b64=None,
                                         has_geometry=True, patch_names=[]), L) == []


def test_the_confirmed_setup_carries_the_part_itself():
    flow = confirmed_setup({"purpose": "cfd_external_aero", "intake_patches": [{"name": "body", "type": "wall"}]})
    assert GEOMETRY_CONFIRMED in flow
    fea = confirmed_setup({"purpose": "structural", "intake_patches": [{"name": "part", "type": "wall"}]})
    assert GEOMETRY_CONFIRMED not in fea


def _shape_claim(L, eid):
    return AxisFinding(axis_key="surface_capture", finding="the wings are stair-stepped, far off the CAD",
                       evidence_ids=(eid,), passed=False, wrong_problem="shape_changed",
                       brief_requirement=GEOMETRY_CONFIRMED, builder_change="refinement",
                       change_request="finer cells on the wings: about 1 mm, four across the thinnest part",
                       severity="material")


@pytest.mark.parametrize("verdict, blocks", [("concern", False), ("pass", False)])
def test_a_shape_claim_follows_the_measured_body_verdict(verdict, blocks):
    # LAD-cfd-tmp12 (standing rule of 4 Dec): measured as NOT following the part, the claim no longer fails the valid
    # mesh either - what the CAD check found is told with it, and the rebuild at finer cells is still asked for
    L = EvidenceLedger()
    eid = L.add_render_view(CV.VIEW_THIN, CAD_ARTIFACT, "open", image_ok=True)
    manifest = {"quality": {"surface_deviation": {"p95_ratio": 0.25, "frac_beyond_one_cell": 0.0026},
                            "cad_fidelity": _record(verdict=verdict)}}
    measured = measurements_from(manifest, {})
    assert measured["cad_follows_body"] == verdict
    brief = "Fly it.\nCONFIRMED SETUP:\n  " + GEOMETRY_CONFIRMED
    j = judge(_shape_claim(L, eid), brief_text=brief, levers=("domain", "refinement", "layers", "boundaries"),
              ledger=L, measured=measured)
    # a rebuild at finer cells is asked for either way: the claim is cited, inspected and names a lever
    assert j.improve
    if blocks:
        # measured as NOT following the part: the cell-relative snap reading no longer vetoes the claim
        assert j.blocking == "shape_changed"
    elif verdict == "concern":
        assert not j.blocking and "what it found is told with the mesh" in j.reason
    else:
        assert not j.blocking and "within the part's own thickness" in j.reason


def test_without_the_body_record_the_old_snap_veto_stands():
    m = {"surface_deviation": {"p95_ratio": 0.2, "frac_beyond_one_cell": 0.0}}
    assert "within one cell" in measured_veto("shape_changed", "surface_capture", m)


def test_a_close_up_looks_down_the_part_and_the_body_from_above_it():
    # a plate 1 m long, 0.2 m wide, 0.01 m thick
    rng = np.random.default_rng(1)
    pts = rng.random((500, 3)) * np.array([1.0, 0.2, 0.01])
    d, up = CV.view_direction(pts, whole=True)
    assert abs(d[2]) > 0.75 and abs(float(d @ up)) < 1e-9       # mostly from above its largest face
    d, up = CV.view_direction(pts, whole=False)
    assert abs(d[2]) > 0.8                                         # from above too: the outline in view


def test_the_scale_bar_is_a_round_length_under_a_quarter_of_the_view():
    assert CV.scale_bar_m(1.0) == pytest.approx(0.2)
    assert CV.scale_bar_m(0.084) == pytest.approx(0.02)
    assert CV.scale_bar_m(0.003) == pytest.approx(0.0005)


def test_the_fixed_views_come_from_the_cad_alone():
    # the lab's before/after pairs: the same spots whatever mesh is drawn beside the CAD
    cad = _surface(_wing())
    spots = CV.choose_spots(cad, None, None)
    assert [s.view_id for s in spots] == [CV.VIEW_BODY, CV.VIEW_THIN, CV.VIEW_EDGE]
    assert spots == CV.choose_spots(cad, None, None)
    assert spots[2].caption == "the sharpest edge of your CAD" and spots[2].centre[0] > 0.3
