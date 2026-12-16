# Responsibility: Verify CFDREQ-64 layers on chosen faces hold on the hex core's real path: route B (snappyHexMesh's layers on the whole wall alike) is not run once route P kept the groups, a mesh that cannot hold them is said, each column is its group's own stack cut at its count, and groups of one count taper to a bare face with every layer instead of a stair of steps.
# Boundaries: pure numpy and the runner with its stages faked; no mesher, no OpenFOAM.
from __future__ import annotations

import numpy as np

from meshpipeline.engines.bodyfit import prism_layers as PL

GROUPS = {"layer_groups": [{"id": "C7", "faces": ["F1"], "count": 5, "first_m": 1e-4, "growth": 1.1,
                            "file": "layer_group_1.stl"},
                           {"id": "C8", "faces": ["F3"], "count": 5, "first_m": 1e-4, "growth": 1.3,
                            "file": "layer_group_2.stl"}],
          "layers_rest": 0}


def _run(tmp_path, monkeypatch, p_record, spec_extra):
    """The runner on a closed wall with every stage faked: (the routes run, the run's bodyfit record)."""
    from meshpipeline.engines.bodyfit import runner as R
    (tmp_path / "bodyfit_cad.json").write_text("{}")
    spec = {"wall_name": "body", "layers": 5, "first_m": 1e-4, "layer_growth": 1.3, "wall_m": 6e-3, **spec_extra}
    monkeypatch.setattr(R.P, "read_spec", lambda ws: dict(spec))
    monkeypatch.setattr(R, "_stage", lambda ws, stage, **kw: (0, {"seconds": 1.0}))
    ran: list[str] = []

    def route(ws, name, spec, **kw):
        ran.append(name)
        if name == "A":
            return {"route": "A", "why": "gmsh stopped (exit 1)"}
        return {"route": name, "mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 0,
                "faces": 680000, "layer_area_full_pct": 85.0}

    def route_p(ws, spec, *, record, log_lines, **kw):
        ran.append("P")
        return dict(p_record)

    monkeypatch.setattr(R, "_route", route)
    monkeypatch.setattr(R, "_route_p", route_p)
    monkeypatch.setattr(R, "_census", lambda *a, **kw: {})
    monkeypatch.setattr(R, "export_volume_vtk", lambda *a, **kw: None)
    monkeypatch.setattr(R, "fill_probe", lambda ws, **kw: {"ok": True, "why": None, "seconds": 1.0})
    out = R._run_bodyfit_local(tmp_path, timeout=3600)
    return ran, out["bodyfit"]


# route P as the v2412 lab built it (16 Dec): sound, the groups kept, 445 faces past 70 degrees (over 1 in 10,000)
P_SOUND = {"route": "P", "mesh_ok": True, "fatal": [], "failed_checks": 0, "severe_non_ortho_faces": 445,
           "faces": 680067, "layer_area_full_pct": 89.5}


def test_route_b_is_not_run_when_route_p_kept_the_layers_on_chosen_faces(tmp_path, monkeypatch):
    # the bug: P was not clean, so B ran and its clean mesh - the stack on the whole wall alike, at the fastest
    # growth - was delivered: F1 grew at 1.3 instead of 1.1 and the faces asked bare got 3 layers
    ran, rec = _run(tmp_path, monkeypatch, P_SOUND, GROUPS)
    assert ran == ["P"]
    b = next(r for r in rec["routes"] if r["route"] == "B")
    assert b["rule"] == "CFDREQ-64" and "whole wall" in b["why"] and "mesh_ok" not in b
    assert rec["pick"]["route"] == "P" and "groups_lost_words" not in rec["pick"]


def test_without_groups_route_b_is_still_weighed_against_p(tmp_path, monkeypatch):
    ran, rec = _run(tmp_path, monkeypatch, P_SOUND, {})
    assert ran == ["A", "P", "B"] and rec["pick"]["route"] == "B" and "groups_lost_words" not in rec["pick"]


def test_when_route_p_gave_no_mesh_route_b_stands_and_the_lost_groups_are_said(tmp_path, monkeypatch):
    ran, rec = _run(tmp_path, monkeypatch, {"route": "P", "why": "gmsh stopped (exit 1)"}, GROUPS)
    assert ran == ["P", "B"] and rec["pick"]["route"] == "B"
    words = rec["pick"]["groups_lost_words"]
    assert "faces you chose" in words and "whole wall" in words and "5 layers" in words


def test_the_helpers_say_nothing_without_groups_or_without_a_sound_p():
    from meshpipeline.engines.bodyfit import runner as R
    assert R.b_skipped_for_groups(GROUPS, P_SOUND)
    assert not R.b_skipped_for_groups({}, P_SOUND)
    assert not R.b_skipped_for_groups(GROUPS, None)
    assert not R.b_skipped_for_groups(GROUPS, {**P_SOUND, "fatal": ["negative volume"]})
    assert R.groups_lost_words(GROUPS, "P") == "" and R.groups_lost_words({}, "B") == ""
    assert R.groups_lost_words(GROUPS, "A2")


def test_a_column_a_count_lower_keeps_its_groups_own_levels():
    # the stack planned at 0.1 mm growing 1.3 (the fastest group); a group asking 0.1 mm at 1.1 holds its own levels,
    # and a column stepped down to c layers holds the first c of them - the same levels as its full neighbour (before:
    # a count-4 column was squeezed to 0.418 mm against its neighbour's 4th level at 0.464, and the step's cells lay
    # flat on tilted prisms: 395 faces past 70 degrees on the gentle group's border)
    H = PL.stack_heights(0.1, 1.3, 5)
    own = PL.stack_heights(0.1, 1.1, 5)
    s = np.r_[0.0, 0.03, H[1:] / H[-1]]
    st = PL.LayerStack(V=np.zeros((len(s), 3)), T=np.zeros((0, 3), np.int64), D=np.zeros((len(s), 3)), s=s, H=H,
                       layered=np.zeros(0, bool), stepped=True, own=np.tile([0.1, 1.1], (len(s), 1)))
    hz = st.heights(np.arange(len(s)))
    assert np.allclose(hz[0], 0.0)
    assert np.allclose(hz[1], PL.stepped_heights(H, [0.03])[0])          # thinner than one layer: as planned
    for c in range(1, 6):
        row = hz[c + 1]
        assert np.allclose(row[: c + 1], own[: c + 1]) and np.allclose(row[c + 1:], own[c])
    # a group as tall as the stack, or none (first 0), is the planned stack as before
    st.own = np.tile([0.1, 1.3], (len(s), 1))
    assert np.allclose(st.heights(np.arange(len(s))), PL.stepped_heights(H, s))
    st.own = np.zeros((len(s), 2))
    assert np.allclose(st.heights(np.arange(len(s))), PL.stepped_heights(H, s))


def test_one_count_groups_taper_to_a_bare_face_with_every_layer():
    # a box half asked for layers (0.1 mm at 1.1 under a 1.3 stack), half bare: scaled whole, every layered column
    # keeps all 5 layers and its own growth; it comes down over a few cells towards the bare half, never in steps
    from tests.unit.engines.test_bodyfit_stepped_layers import _graded_box
    V, T = _graded_box(power=1.0)
    bare = V[:, 0] > 6.0
    own = np.column_stack([np.where(bare, 0.0, 0.1), np.full(len(V), 1.1)])
    # (no kept-first table: layered_wall builds a grouped wall with keep_first off, each column its own stack)
    st = PL.build(V, T, first=0.1, growth=1.3, n=5, bare_nodes=bare, own=own, keep_first=False)
    live = st.s > 0
    assert live.any() and not live[bare].any()
    assert (st.counts()[live] == 5).all() and int(st.prism_live().sum()) == 5 * int(st.layered.sum())
    hz = st.heights(np.flatnonzero(live))
    dz = np.diff(hz, axis=1)
    assert (dz > 0).all()                                                  # no level collapsed: no step cells
    assert np.allclose(dz[:, 1:] / dz[:, :-1], 1.1)                       # the group's own growth everywhere
    # each column the group own stack at its scale (the whole stack where nothing lowers it)
    assert np.allclose(hz, st.s[live][:, None] * PL.stack_heights(0.1, 1.1, 5)[None, :])
    # beside the bare half: at most STEP_FOOT of the column, then up by NEIGHBOUR_RATIO a cell at most
    E = PL._edges(T)
    edge_nodes = np.unique(E[bare[E[:, 0]] != bare[E[:, 1]]].ravel())
    edge_nodes = edge_nodes[live[edge_nodes]]
    assert len(edge_nodes) and (st.s[edge_nodes] <= PL.STEP_FOOT + 1e-9).all()
