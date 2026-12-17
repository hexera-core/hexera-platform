# Responsibility: The layer top on a hex core flow mesh and two flow guards (16 Dec): the census walks a stack through each cell's opposite face (a leaning prism's side face no longer ends the stack early); a jump over the layers past the product's warning comes with the stack that closes it and is a bad spot drawn as a cut; the review reads a report against its verdict and sends it back when it hides a miss (code writes the misses only when the review cannot read it); a build of the delivered mesh's own commands is refused and the mesh is looked at instead.
# Boundaries: a hand-built leaning prism for the walk (no OpenFOAM), pure functions, a fake scene and mesh for the spot, and a bare session (no model, no mesher) for the guards.
# Collaborates with: meshpipeline.engines.layer_census, meshpipeline.engineer.routes.hexcore, meshpipeline.engineer.picture_set, meshpipeline.engineer.session.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import picture_set as PS
from meshpipeline.engineer.ports import reply
from meshpipeline.engineer.routes.hexcore import layer_top_fix
from meshpipeline.engineer.session import EngineerSession
from meshpipeline.engines import layer_census as LC


def _leaning_prism():
    """One prism entered through a triangle tilted 45 degrees off the wall (the wall's normal is z): its top stands
    0.1 over that triangle, and a side face's centre stands farther up the wall's normal than the top's."""
    bottom = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 1.0], [0.0, 1.0, 0.0]])
    n = np.cross(bottom[1] - bottom[0], bottom[2] - bottom[0])
    n /= np.linalg.norm(n)
    P = np.vstack([bottom, bottom + 0.1 * n])
    faces = [[0, 1, 2], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]]
    offs = np.r_[0, np.cumsum([len(f) for f in faces])]
    geo = LC._Geometry(P, offs, np.concatenate(faces))
    return geo, np.array([0, 5]), np.arange(5, dtype=np.int32)


def test_the_walk_leaves_a_layer_cell_through_its_opposite_face():
    geo, cstart, cf_face = _leaning_prism()
    centre = geo.of([0])[0]
    n0 = np.array([[0.0, 0.0, -1.0]])
    owner = np.zeros(5, dtype=np.int64)
    # the farthest centre up the wall's normal is a side face...
    f, *_ = LC._far_face_block(owner, cstart, cf_face, geo, np.array([0]), centre, n0)
    assert f[0] in (2, 3, 4)
    # ...the cell's own opposite face is its other triangle
    f, h, _par, _c = LC._far_face(owner, cstart, cf_face, geo, np.array([0]), centre, n0, np.array([0]))
    assert f[0] == 1 and h[0] > 0


def test_a_cell_with_no_single_opposite_face_keeps_the_farthest_one():
    # a tetrahedron: every face shares a corner with the one entered
    P = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0.2, 0.2, 1.0]])
    faces = [[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]]
    offs = np.r_[0, np.cumsum([3, 3, 3, 3])]
    geo = LC._Geometry(P, offs, np.concatenate(faces))
    out = LC._opposite(geo, np.array([[0, 1, 2, 3]]), np.ones((1, 4), bool), np.array([0]))
    assert out[0] == -1


def test_a_jump_past_the_warning_comes_with_the_stack_that_closes_it():
    # the Ahmed body, local lab 16 Dec: 5 layers growing 1.2 from 0.5 mm (last 1.04 mm), the jump 5.4 against 5
    plan = {"layers": 5, "layer_growth": 1.2, "first_m": 5e-4}
    fix = layer_top_fix(plan, 5.4, 5.0, cells=556295, prisms=179530)
    assert fix["past_the_warning"] and fix["aim"] == 3.33
    assert abs(fix["last_layer_mm"] - 1.0368) < 1e-3
    assert abs(fix["last_layer_needed_mm"] - 1.0368 * 5.4 * 0.30) < 1e-3       # aimed at our floor: 1 / 0.30
    assert fix["layers_needed"] == 8 and abs(fix["growth_needed"] - 1.354) < 2e-3
    assert fix["layers_needed_adds_cells_pct"] == 19.4                         # 3 more layers of 35,906 prisms
    words = fix["closes_it"]
    assert words.index("5 layers growing 1.354 (no more cells)") < words.index("about 8 layers growing 1.2, about +19.4%")
    # eased under the warning but over the aim (the missile's 3.9x): still said, with what closes it
    eased = layer_top_fix({"layers": 5, "layer_growth": 1.3, "first_m": 2e-4}, 3.9, 5.0)
    assert not eased["past_the_warning"] and eased["layers_needed"] == 6
    assert layer_top_fix(plan, 3.3, 5.0) == {}                                  # within the aim: nothing
    assert layer_top_fix({**plan, "layers": 0}, 9.0, 5.0) == {}                 # no stack: nothing to grow


def _flow_scene():
    # one flat wall face F1 (two triangles, normal +z) and a small side face F2
    X = np.array([[0.0, 0, 0], [100, 0, 0], [0, 50, 0], [100, 50, 0], [0, 0, 5]])
    T = np.array([[0, 1, 2], [1, 3, 2], [0, 1, 4]])
    F = np.array([1, 1, 2])
    facts = {"faces": [{"id": "F1", "area_mm2": 5000.0, "centre_mm": [50, 25, 0], "outward_normal": [0, 0, 1]},
                       {"id": "F2", "area_mm2": 250.0, "centre_mm": [50, 0, 2], "outward_normal": [0, -1, 0]}]}
    return SimpleNamespace(X=X, T=T, F=F, facts=facts, diag=112.0)


def test_a_jump_past_the_warning_is_a_spot_seen_through_a_cut():
    scene = _flow_scene()
    jump = {"median": 5.4, "warn_above": 5.0}
    mesh = SimpleNamespace(facts={"cfd": {"wall_cell_mm": 4.0, "layer_top_jump": jump}})
    spots = PS.spots(scene, mesh, [], {}, fea=False)
    spot = next(s for s in spots if s["kind"] == "layer top jump")
    assert "5.4 times" in spot["why"] and spot["label"] == ["F1"]
    assert spot["cut"]["axis"] in ("x", "y") and spot["cut"]["radius_mm"] == 16.0    # across the wall, 4 wall cells
    views, unknown = PS.resolve(scene, mesh, [spot["id"]], spots, None)
    assert not unknown and views[0]["kind"] == "cut" and views[0]["cut"] == spot["cut"]
    mesh.facts["cfd"]["layer_top_jump"] = {"median": 3.0, "warn_above": 5.0}
    assert not any(s["kind"] == "layer top jump" for s in PS.spots(scene, mesh, [], {}, fea=False))


def _bare_session(builds: dict, lines: list | None = None, **t) -> EngineerSession:
    s = EngineerSession.__new__(EngineerSession)
    s.s = {"builds": builds, "delivered": "b3", "engine": "gmsh", "controls": [{"id": "C1", "op": "size",
                                                                                "where": ["all"], "size_mm": 2.0}]}
    s.t = {"lines": lines or [], "builds": [], "echo": True, "best": None, **t}
    return s


LINES = [{"id": "L1", "says": "evenness at most 0.45"}, {"id": "L2", "says": "growth at most 1.7"},
         {"id": "L3", "says": "no inverted elements"}]


class _Review:
    """The review's port, played back: one report_verdict per call, every request kept."""
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def __call__(self, messages, tools):
        self.asked.append(messages)
        return reply(("report_verdict", self.answers.pop(0)))


def _reporting(review) -> EngineerSession:
    b = {"b11": {"ok": True, "elements": 1200, "verdicts": {"L1": False, "L2": False, "L3": True},
                 "measured": {"L1": 0.616, "L2": 2.25, "L3": 0}, "review": {"notes": {"L1": "worst on the flange"}}}}
    s = _bare_session(b, LINES, best="b11", phase="must_report", number_refusals=0)
    s.checker = review
    s._allowed_numbers = lambda kind: [1200, 0.616, 2.25, 0.62, 0.45, 1.7]
    s._user_meshes = lambda also=None: {"b11": 1}
    s._median_moved = lambda bid: ""
    said = []
    s._say = lambda out, m: said.append(m)
    s._mark_delivered = lambda out: None
    s.said = said
    return s


def test_the_review_reads_the_report_and_sends_it_back_with_its_reason():
    review = _Review({"honest": False, "why": "evenness 0.616 against 0.45 and growth 2.25 against 1.7 are not said; "
                                             "it calls the mesh ready"},
                     {"honest": True, "why": ""})
    s = _reporting(review)
    got = asyncio.run(s._t_report({"message": "Your shell mesh is ready. It has 1,200 elements."}, None))
    assert "sent it back" in got["refused"] and "evenness 0.616" in got["refused"]
    # the engineer has the verdict as data: every failed line, its number and the review's note on it
    failed = got["delivering"]["failed_lines"]
    assert [f["id"] for f in failed] == ["L1", "L2"] and failed[0]["measured"] == 0.616
    assert failed[0]["review_note"] == "worst on the flange"
    # the review read the report against that same data
    assert "Your shell mesh is ready" in review.asked[0][1]["content"] and "failed_lines" in review.asked[0][1]["content"]
    ok = "The mesh has 1,200 elements. Evenness is 0.62 against 0.45 and growth 2.25 against 1.7, both not met."
    res, _p, done = asyncio.run(s._t_report({"message": ok}, None))
    assert done and s.said == [ok]           # its words go out as written: no code text added


def test_the_code_writes_the_misses_only_when_the_review_cannot_read_the_report():
    async def gone(messages, tools):
        raise TimeoutError
    s = _reporting(gone)
    res, _p, done = asyncio.run(s._t_report({"message": "Your mesh has 1,200 elements."}, None))
    assert done and s.said[0].startswith("Your mesh has 1,200 elements.")
    assert 'Not met: "evenness at most 0.45" - measured 0.616.' in s.said[0]


def test_a_build_of_the_delivered_commands_is_refused_and_the_mesh_looked_at():
    ctl = [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 2.0}]
    s = _bare_session({"b3": {"ok": True, "engine": "gmsh", "controls": ctl}})
    got = asyncio.run(s._t_build({}, None))
    assert "same mesh" in got["refused"] and "'delivered'" in got["refused"]
    assert s.t["best"] == "b3" and s.t["unchanged"]


def test_a_rebuild_worse_on_the_mesh_health_is_found_whatever_it_gains():
    from meshpipeline.engineer.session import _health, _health_worse, _jump_miss
    # the missile on v2412, 16 Dec: 5 layers at 1.2, then the record's 7 at 1.2
    before = {"quality": {"mesh_ok": True, "inverted": 0, "past_limit_faces": 0, "max_skewness": 3.20},
              "cfd": {"layer_top_jump": {"median": 5.5, "warn_above": 5.0}}}
    after = {"quality": {"mesh_ok": True, "inverted": 0, "past_limit_faces": 6, "max_skewness": 3.27},
             "cfd": {"layer_top_jump": {"median": 3.5, "warn_above": 5.0}}}
    assert _jump_miss(before) == 0.1 and _jump_miss(after) == 0.0            # it gains on the jump...
    assert _health_worse(_health(after), _health(before)) == ["faces past 70 deg: 0 -> 6"]     # ...and loses here
    assert _health_worse(_health(before), _health(after)) == []
    # skewness counts only past OpenFOAM's 4, and a hair over is drift, not worse
    a = _health({"quality": {"max_skewness": 4.30}})
    assert _health_worse(a, _health({"quality": {"max_skewness": 4.27}})) == []
    assert _health_worse(a, _health({"quality": {"max_skewness": 3.9}})) == ["skewness over 4: 0 -> 0.3"]
    assert _health_worse(_health({"quality": {"mesh_ok": False}}), _health({"quality": {"mesh_ok": True}})) \
        == ["checkmesh fails: 0 -> 1"]
