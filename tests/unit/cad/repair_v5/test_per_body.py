"""Per-body diagnosis (owner 2026-11-30): pure rules, and the driver on a fake pool, fake meshers and a fake site
finder. No kernel, no mesher."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.seq import params_for
from meshpipeline.cad.repair_v4.types import Site
from meshpipeline.cad.repair_v4.verdict.panel import MemberResult
from meshpipeline.cad.repair_v4.verdict.valid import ValidReport
from meshpipeline.cad.repair_v5 import per_body as PB
from meshpipeline.cad.repair_v5.diagnose import classify_site


def _r(name: str, status: str = "fail", kind: str | None = "overlapping_facets", seconds: float = 1.0) -> MemberResult:
    return MemberResult(name, status, None if status == "pass" else kind, seconds=seconds)  # type: ignore[arg-type]


def _verdict(*results: MemberResult) -> SimpleNamespace:
    return SimpleNamespace(panel=list(results), valid=ValidReport(True, [], [], "mm", 2, True))


def test_fails_alone_ignores_the_cap_the_pool_and_a_timeout():
    assert PB.fails_alone(_r("gmsh_prod", kind="other"))
    assert PB.fails_alone(_r("gmsh_prod", "crashed", "gmsh_crash"))
    assert not PB.fails_alone(_r("gmsh_prod", kind="capped_after_doom"))
    assert not PB.fails_alone(_r("gmsh_prod", "crashed", "infrastructure"))
    assert not PB.fails_alone(_r("gmsh_prod", "timeout", "timeout"))
    assert not PB.fails_alone(_r("gmsh_prod", "pass"))


def test_failing_members_cheapest_first_without_inconclusive():
    v = _verdict(_r("gmsh_prod", seconds=4.0), _r("gmsh_default", seconds=0.5), _r("gmsh_alt", "pass"),
                 _r("netgen_occ", "crashed", "infrastructure"))
    assert PB.failing_members(v) == ["gmsh_default", "gmsh_prod"]


def test_body_order_named_first_then_smallest():
    bodies = [{"body": "B1", "faces": list("abcdef")}, {"body": "B2", "faces": list("abc")},
              {"body": "B3", "faces": list("ab")}]
    assert [b["body"] for b in PB.body_order(bodies, {"B1"})] == ["B1", "B3", "B2"]


def test_blockers_summary_says_when_the_whole_part_named_another_body():
    shaft = PB.Alone("body", ("B2",), ["F9"], 17.6, [_r("gmsh_prod", kind="other"), _r("gmsh_default")])
    housing = PB.Alone("body", ("B3",), ["F20"], 30.0, [_r("gmsh_prod", "pass"), _r("gmsh_default", "pass")])
    got = PB.blockers_summary([shaft, housing], {"gmsh_prod": {"B3"}, "gmsh_default": {"B2", "B3"}},
                              ["gmsh_prod", "gmsh_default"])
    assert got["gmsh_prod"] == {"fail_alone": ["B2"], "pairs_fail_alone": [], "whole_part_named": ["B3"],
                                "different": True}
    assert got["gmsh_default"]["different"] is False


def test_a_member_gets_a_fair_slot_of_what_is_left_never_under_the_floor():
    from meshpipeline.cad.repair_v4 import limits as LIM

    full = PB._full_timeout()
    assert PB._timeout(1000.0, 1) == pytest.approx(full)                       # one run left: the per-body clock
    assert PB._timeout(100.0, 4) == pytest.approx(25.0)                        # four runs left: a quarter each
    assert PB._timeout(100.0, 40) == pytest.approx(LIM.PER_BODY_MIN_MEMBER_S)   # never under the floor
    assert PB._timeout(LIM.PER_BODY_MIN_START_S / 2, 1) is None                # too little left to start


def test_within_keeps_an_alone_defects_pairs_to_its_own_body():
    pairs = [{"a": "F9", "b": "F30", "body_a": "B2", "body_b": "B3"},
             {"a": "F9", "b": "F11", "body_a": "B2", "body_b": "B2"}]
    alone = Defect("S@F9@alone:B2", "mesher", "other", ("F9",), member="gmsh_prod",
                   measurement={"alone": {"what": "body", "bodies": ["B2"], "h_mm": 17.6}})
    whole = Defect("S@F9", "mesher", "other", ("F9",), member="gmsh_prod")
    assert PB.within(pairs, alone) == pairs[1:]
    assert PB.within(pairs, whole) == pairs
    assert PB.h_for(alone, 40.0) == 17.6 and PB.h_for(whole, 40.0) == 40.0


def test_the_coaxial_pair_is_not_close_faces_once_the_shaft_fails_alone():
    """PR #582's shaft-in-bore: the whole-part diagnosis named the coaxial pair; kept to the shaft's own body the pair
    is gone, so the defect is not close_faces at the pair (facet_local then measures the face itself)."""
    coaxial = {"a": "F9", "b": "F30", "gap_mm": 0.254, "surface_a": "cylinder", "surface_b": "cylinder",
               "radius_a_mm": 6.096, "radius_b_mm": 6.35, "axis_angle_deg": 0.0, "axis_offset_mm": 0.0,
               "split_aligned_coaxial": True, "solid_a": 2, "solid_b": 3, "body_a": "B2", "body_b": "B3"}
    site = Site("s", "self_overlap", ["F9"], [], ["gmsh_default"], None,
                {"failures": [{"mesher": "gmsh_default", "error_kind": "overlapping_facets", "tag": "", "message": ""}]},
                None)
    whole = Defect("s", "mesher", "overlapping_facets", ("F9",), member="gmsh_default")
    alone = Defect("s", "mesher", "overlapping_facets", ("F9",), member="gmsh_default",
                   measurement={"alone": {"what": "body", "bodies": ["B2"], "h_mm": 17.6}})
    assert classify_site(site, pairs=PB.within([coaxial], whole), h_mm=40.0, hard=[], min_sicn={})[0] == "close_faces"
    assert classify_site(site, pairs=PB.within([coaxial], alone), h_mm=17.6, hard=[], min_sicn={})[0] != "close_faces"


def test_annotate_aims_split_aligned_at_the_one_face_and_params_for_takes_it():
    d = Defect("S@F9@alone:B2", "mesher", "overlapping_facets", ("F9",), member="gmsh_default",
               measurement={"alone": {"what": "body", "bodies": ["B2"], "h_mm": 17.6}}, cls="unknown")
    [got] = PB.annotate([d])
    assert got.cause["aligned_faces"] == ["F9"] and got.cause["alone"]["bodies"] == ["B2"]
    targets, params = params_for("split_aligned", got, live={"F9"})
    assert targets == ["F9"] and params["scope"] == "targets"
    # a whole-part defect is untouched, and split_aligned stays part-wide for it
    plain = Defect("S@F9", "mesher", "overlapping_facets", ("F9",), member="gmsh_default")
    assert PB.annotate([plain]) == [plain]
    assert params_for("split_aligned", plain)[1]["scope"] == "all"


class _Pool:
    """Answers the two per-body kernel fns; records every call."""

    def __init__(self, bodies: list[dict], pairs: list[dict] | None = None) -> None:
        self.bodies, self.pairs, self.calls = bodies, pairs or [], []

    def call(self, fn: str, payload: dict, *, timeout_s: float):
        self.calls.append(fn)
        if fn == "v5_body_parts":
            if payload.get("reach_mm") is not None:
                value = {"bodies": [], "pairs": self.pairs,
                         "pair_breps": [{**p, "brep": f"/x/pair_{p['a']}_{p['b']}.brep"} for p in self.pairs]}
            else:
                value = {"bodies": self.bodies}
            return SimpleNamespace(ok=True, value=value)
        return SimpleNamespace(ok=False, value=None)


def _ws(n_bodies: int, faces_per_body: int = 3) -> SimpleNamespace:
    indices = {f"B{b}": b for b in range(1, n_bodies + 1)}
    indices.update({f"F{f}": f for f in range(1, n_bodies * faces_per_body + 1)})
    return SimpleNamespace(ids={k: k for k in indices}, indices=indices, brep_path="/x/part.brep")


def _bodies(n: int, faces_per_body: int = 3) -> list[dict]:
    return [{"solid": b, "faces": list(range((b - 1) * faces_per_body + 1, b * faces_per_body + 1)),
             "brep": f"/x/body_{b}.brep", "box": [0, 0, 0, 100, 100, 100]} for b in range(1, n + 1)]


def _find(face_of: dict[str, str]):
    """A site finder that puts each failing member's site on the face `face_of[member]`."""
    def find(pool, ws, verdict, *, h_mm):
        out = []
        for r in verdict.panel:
            out.append(Site(f"S@{face_of[r.name]}", "self_overlap", [face_of[r.name]], [], [r.name], None,
                            {"failures": [{"mesher": r.name, "error_kind": r.error_kind, "tag": "", "message": ""}],
                             "mesher_faces": [face_of[r.name]]}, None))
        return out
    return find


@pytest.fixture
def meshed(monkeypatch):
    """`per_body._mesh` replaced: brep path -> member results (default: pass)."""
    answers: dict[str, list[MemberResult]] = {}
    seen: list[tuple[str, tuple]] = []

    def mesh(pool, brep, names, *, timeout_s):
        seen.append((brep, tuple(names)))
        got = {r.name: r for r in answers.get(brep, answers.get(os.path.basename(brep), []))}
        return [got.get(n, _r(n, "pass")) for n in names], False

    monkeypatch.setattr(PB, "_mesh", mesh)
    monkeypatch.setattr(PB, "_timeout", lambda left, slots=1: 60.0 if left > 0 else None)
    return answers, seen


def _clock():
    t = [0.0]

    def clock():
        t[0] += 0.01
        return t[0]
    return clock


def test_driver_replaces_the_whole_part_defect_with_the_body_that_fails_alone(meshed):
    answers, seen = meshed
    answers["/x/body_2.brep"] = [_r("gmsh_prod", kind="other")]
    ws = _ws(3)
    # the whole part named the coaxial pair F5 (B2) - F8 (B3); B2 fails alone, at F4
    whole = Defect("S@F5", "mesher", "other", ("F5", "F8"), member="gmsh_prod")
    validity = Defect("S@B1", "validity", "small_face", ("F1",))
    out, sites, report = PB.diagnose_alone(_Pool(_bodies(3)), ws, _verdict(_r("gmsh_prod", kind="other")),
                                           [validity, whole], h_mm=40.0, budget_s=100.0, clock=_clock(),
                                           find_sites=_find({"gmsh_prod": "F4"}))
    assert [d.id for d in out] == ["S@F4@alone:B2", "S@B1"]
    assert out[0].entities == ("F4",) and out[0].member == "gmsh_prod"
    assert out[0].measurement["alone"] == {"what": "body", "bodies": ["B2"], "h_mm": pytest.approx(17.32, abs=0.01),
                                           "members": {"gmsh_prod": "other"}}
    assert [s.id for s in sites] == ["S@F4@alone:B2"]
    # the bodies the whole part named go first
    assert [b for b, _ in seen][:2] == ["/x/body_2.brep", "/x/body_3.brep"]
    assert report.blockers["gmsh_prod"]["fail_alone"] == ["B2"] and report.replaced == ["S@F5"]
    assert report.blockers["gmsh_prod"]["different"] is False


def test_driver_meshes_contact_pairs_only_when_every_body_passes_alone(meshed):
    answers, seen = meshed
    answers["/x/pair_1_2.brep"] = [_r("netgen_occ", kind="netgen_meshing_failed")]
    pool = _Pool(_bodies(2), pairs=[{"a": 1, "b": 2, "gap_mm": 0.0}])
    whole = Defect("S@coarse", "mesher", "netgen_meshing_failed", ("B1", "B2"), member="netgen_occ")
    out, _sites, report = PB.diagnose_alone(pool, _ws(2), _verdict(_r("netgen_occ", kind="netgen_meshing_failed")),
                                            [whole], h_mm=40.0, budget_s=100.0, clock=_clock(),
                                            find_sites=_find({"netgen_occ": "F2"}))
    assert [b for b, _ in seen] == ["/x/body_1.brep", "/x/body_2.brep", "/x/pair_1_2.brep"]
    assert [d.id for d in out] == ["S@F2@alone:B1+B2"]
    assert report.blockers["netgen_occ"]["pairs_fail_alone"] == ["B1+B2"]


def test_a_pair_with_a_body_the_member_could_not_finish_alone_is_not_meshed_by_it(meshed):
    # f9501251fb30: Netgen on the housing alone was cut by the doomed cap; its pairs then timed out deciding nothing
    answers, seen = meshed
    answers["/x/body_3.brep"] = [_r("netgen_occ", kind="capped_after_doom")]
    pool = _Pool(_bodies(3), pairs=[{"a": 1, "b": 3, "gap_mm": 0.0}, {"a": 1, "b": 2, "gap_mm": 0.1}])
    whole = Defect("S@coarse", "mesher", "netgen_meshing_failed", ("B1",), member="netgen_occ")
    PB.diagnose_alone(pool, _ws(3), _verdict(_r("netgen_occ", kind="netgen_meshing_failed")), [whole], h_mm=40.0,
                      budget_s=100.0, clock=_clock(), find_sites=_find({"netgen_occ": "F2"}))
    assert [b for b, _ in seen if "pair" in b] == ["/x/pair_1_2.brep"]
    alone = [PB.Alone("body", ("B3",), [], None, [_r("netgen_occ", kind="capped_after_doom"), _r("gmsh_prod", "pass")])]
    assert PB.undecided(alone, "netgen_occ") == {"B3"} and PB.undecided(alone, "gmsh_prod") == set()
    assert PB.pair_members(["netgen_occ", "gmsh_prod"], ("B1", "B3"), alone) == ["gmsh_prod"]
    assert PB.pair_members(["netgen_occ"], ("B1", "B2"), alone) == ["netgen_occ"]


def test_driver_leaves_everything_when_nothing_fails_alone_and_a_located_nothing_is_aimed_at_the_body(meshed):
    answers, _seen = meshed
    whole = Defect("S@F1", "mesher", "low_quality", ("F1",), member="gmsh_alt")
    out, _s, report = PB.diagnose_alone(_Pool(_bodies(2)), _ws(2), _verdict(_r("gmsh_alt", kind="low_quality")),
                                        [whole], h_mm=40.0, budget_s=100.0, clock=_clock(),
                                        find_sites=lambda *a, **k: [])
    assert out == [whole] and report.blockers["gmsh_alt"]["fail_alone"] == []
    # located nothing: the defect is aimed at the failing body's own faces
    answers["/x/body_2.brep"] = [_r("gmsh_alt", kind="low_quality")]
    out, _s, _r2 = PB.diagnose_alone(_Pool(_bodies(2)), _ws(2), _verdict(_r("gmsh_alt", kind="low_quality")),
                                     [whole], h_mm=40.0, budget_s=100.0, clock=_clock(),
                                     find_sites=lambda *a, **k: [])
    assert out[0].entities == ("F4", "F5", "F6") and out[0].code == "low_quality"


def test_driver_is_off_without_a_failing_member_or_budget(meshed):
    d = Defect("S@F1", "mesher", "other", ("F1",), member="gmsh_prod")
    pool = _Pool(_bodies(2))
    assert PB.diagnose_alone(pool, _ws(2), _verdict(_r("gmsh_prod", "pass")), [d], h_mm=1.0, budget_s=10.0,
                             clock=_clock())[0] == [d]
    assert PB.diagnose_alone(pool, _ws(2), _verdict(_r("gmsh_prod")), [d], h_mm=1.0, budget_s=0.0,
                             clock=_clock())[0] == [d]
    assert pool.calls == []


def test_single_body_part_meshes_the_region_round_each_failure(meshed):
    answers, seen = meshed

    class RegionPool(_Pool):
        def call(self, fn, payload, *, timeout_s):
            self.calls.append(fn)
            if fn == "v5_region_part":
                return SimpleNamespace(ok=True, value={"empty": False, "brep": payload["out"], "faces": [2, 3]})
            return SimpleNamespace(ok=False, value=None)

    d = Defect("S@F2", "mesher", "overlapping_facets", ("F2",), member="gmsh_default", box=(0, 0, 0, 1, 1, 1))
    out, _s, report = PB.diagnose_alone(RegionPool([]), _ws(1), _verdict(_r("gmsh_default")), [d], h_mm=10.0,
                                        budget_s=100.0, clock=_clock(), find_sites=_find({"gmsh_default": "F3"}))
    assert report.mode == "regions" and seen[0][1] == ("gmsh_default",)
    # the region passes alone: the defect needs the rest of the part, kept as it was
    assert out == [d] and report.blockers["gmsh_default"]["regions_pass_alone"] == ["S@F2"]
    # the region fails alone: the defect is re-aimed where the member located it inside the region
    answers["region_0.brep"] = [_r("gmsh_default")]
    out, _s, report = PB.diagnose_alone(RegionPool([]), _ws(1), _verdict(_r("gmsh_default")), [d], h_mm=10.0,
                                        budget_s=100.0, clock=_clock(), find_sites=_find({"gmsh_default": "F3"}))
    assert [x.id for x in out] == ["S@F3@alone:region:S@F2"] and out[0].entities == ("F3",)
    assert out[0].measurement["alone"]["what"] == "region" and report.replaced == ["S@F2"]
    assert report.blockers["gmsh_default"]["regions_fail_alone"] == ["S@F2"]
