# Responsibility: THE TARGET MESHER, owner decision 2026-12-05: in `product` mode a repair is judged by Hexera's own
#                 FEA mesh pass (`product_fea`, on final verdicts only); the search ranks with the gmsh_prod proxy; the
#                 other panel members are diagnostics that decide nothing. `portable` mode keeps the all-four rule.
# Boundaries: hermetic; no OCCT, no gmsh. The product pass itself is faked at the worker-call boundary.
from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.cad.repair_v4.verdict import assemble
from meshpipeline.cad.repair_v4.verdict import product_member as PM
from meshpipeline.cad.repair_v4.verdict.assemble import clean_of, score
from meshpipeline.cad.repair_v4.verdict.panel import INFRASTRUCTURE_KIND, MemberResult
from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable
from meshpipeline.cad.repair_v4.worker_pool import CallResult
from meshpipeline.settings.env import ConfigurationError


def _r(name: str, status: str = "pass", sicn: float | None = 0.3, kind: str | None = None) -> MemberResult:
    return MemberResult(name, status, kind, "", [], sicn, 10 if status == "pass" else 0, 1.0)  # type: ignore[arg-type]


def _valid(ok: bool = True):
    return SimpleNamespace(ok=ok, hard=[], soft=[], unbounded=False)


@pytest.fixture
def product(monkeypatch):
    monkeypatch.setenv("CRS_TARGET_MESHER", "product")


@pytest.fixture
def portable(monkeypatch):
    monkeypatch.setenv("CRS_TARGET_MESHER", "portable")


# --------------------------------------------------------------------------- the setting


def test_the_default_is_the_product_and_a_typo_is_refused(monkeypatch) -> None:
    from meshpipeline.settings.cad_repair import crs_target_mesher

    monkeypatch.delenv("CRS_TARGET_MESHER", raising=False)
    assert crs_target_mesher() == "product"
    monkeypatch.setenv("CRS_TARGET_MESHER", " Portable ")
    assert crs_target_mesher() == "portable"
    monkeypatch.setenv("CRS_TARGET_MESHER", "netgen")
    with pytest.raises(ConfigurationError):
        crs_target_mesher()


# --------------------------------------------------------------------------- clean_of, both modes


def _rule(**over) -> bool:
    args = {"tier": "full", "inconclusive": False, "valid": _valid(), "panel": [_r("gmsh_prod")], "faithful": None}
    args.update(over)
    return clean_of(**args)


def test_with_a_target_the_target_alone_decides_clean() -> None:
    passing, failing = _r("product_fea"), _r("product_fea", "fail", None, PM.MESH_FAILED_KIND)
    assert _rule(target=passing) is True
    # the proxy failing does not stop a part Hexera meshes from being clean ...
    assert _rule(target=passing, panel=[_r("gmsh_prod", "fail", 0.001, "low_quality")]) is True
    # ... and the proxy passing does not make a part Hexera refuses clean
    assert _rule(target=failing) is False
    # layer 1, the tier and an inconclusive verdict still gate it
    assert _rule(target=passing, valid=_valid(False)) is False
    assert _rule(target=passing, tier="cheap") is False
    assert _rule(target=passing, inconclusive=True) is False


def test_without_a_target_every_panel_member_must_pass_as_before() -> None:
    four = [_r("gmsh_prod"), _r("gmsh_default"), _r("gmsh_alt"), _r("netgen_occ")]
    assert _rule(panel=four) is True
    assert _rule(panel=[*four[:3], _r("netgen_occ", "fail", None, "netgen_meshing_failed")]) is False
    assert _rule(panel=[]) is False


# --------------------------------------------------------------------------- who is in which verdict


def test_product_mode_members(product) -> None:
    assert [m.name for m in assemble.default_members("cheap")] == ["gmsh_prod"]
    assert [m.name for m in assemble.default_members("full")] == ["gmsh_prod"]
    assert [m.name for m in assemble.final_members()] == ["product_fea", "gmsh_prod"]
    assert assemble.diagnostic_members() == []


def test_product_mode_diagnostics_are_the_other_three(product, monkeypatch) -> None:
    monkeypatch.setenv("CRS_PANEL_DIAGNOSTICS", "1")
    assert [m.name for m in assemble.diagnostic_members()] == ["gmsh_default", "gmsh_alt", "netgen_occ"]


def test_portable_mode_is_the_four_member_panel_everywhere(portable, monkeypatch) -> None:
    monkeypatch.setenv("CRS_PANEL_DIAGNOSTICS", "1")
    four = ["gmsh_prod", "gmsh_default", "gmsh_alt", "netgen_occ"]
    assert [m.name for m in assemble.default_members("full")] == four
    assert [m.name for m in assemble.final_members()] == four
    assert [m.name for m in assemble.default_members("cheap")] == ["gmsh_default", "gmsh_prod"]
    assert assemble.diagnostic_members() == []


def test_a_defect_can_name_any_panel_member_in_either_mode(product) -> None:
    assert assemble.member_named("netgen_occ").name == "netgen_occ"
    with pytest.raises(ValueError):
        assemble.member_named("product_fea")       # the target opens no defect, so nothing re-runs it locally


# --------------------------------------------------------------------------- the final verdict, assembled


def _final(monkeypatch, results: dict[str, MemberResult], *, diagnostics: dict[str, MemberResult] | None = None):
    monkeypatch.setattr(assemble, "check_valid", lambda pool, step, *, original_units: _valid())
    monkeypatch.setattr(assemble, "check_faithful_steps", lambda *a, **k: None)
    calls: list[dict] = []

    def run_panel(pool, step, members, *, timeout_s, doomed_cap_s=None, panel_threads=1, order=None, retries=1):
        calls.append({"names": [m.name for m in members], "doomed_cap_s": doomed_cap_s})
        table = {**results, **(diagnostics or {})}
        return [table[m.name] for m in members]

    diag = [SimpleNamespace(name=n, config={"profile": n}) for n in (diagnostics or {})]
    members = [SimpleNamespace(name=n, config={"profile": n}) for n in results]
    v = assemble.final_verdict(object(), "x.step", "x.step", members=members, run_panel=run_panel, diagnostics=diag)
    return v, calls


def test_final_verdict_puts_the_target_aside_and_lets_it_decide(monkeypatch) -> None:
    v, calls = _final(monkeypatch, {"product_fea": _r("product_fea"),
                                    "gmsh_prod": _r("gmsh_prod", "fail", 0.002, "low_quality")})
    assert v.target.name == "product_fea" and [r.name for r in v.panel] == ["gmsh_prod"]
    assert v.clean is True and v.meshes_with_hexera is True
    assert calls[0]["doomed_cap_s"] is None      # the target is never cut by the doomed cap
    # the SCORE (what the search ranks by) is the proxy's: the target is not a panel member
    assert score(v)[1] == 0


def test_final_verdict_refused_by_the_target_is_not_clean(monkeypatch) -> None:
    v, _ = _final(monkeypatch, {"product_fea": _r("product_fea", "fail", None, PM.MESH_FAILED_KIND),
                                "gmsh_prod": _r("gmsh_prod")})
    assert v.clean is False and v.meshes_with_hexera is False and not v.inconclusive


def test_diagnostics_are_recorded_and_decide_nothing(monkeypatch) -> None:
    v, calls = _final(monkeypatch, {"product_fea": _r("product_fea"), "gmsh_prod": _r("gmsh_prod")},
                      diagnostics={"netgen_occ": _r("netgen_occ", "fail", None, "netgen_meshing_failed"),
                                   "gmsh_alt": _r("gmsh_alt", "crashed", None, INFRASTRUCTURE_KIND)})
    assert v.clean is True and not v.inconclusive          # an infrastructure loss on a diagnostic says nothing
    assert [r.name for r in v.diagnostics] == ["netgen_occ", "gmsh_alt"]
    assert [r.name for r in v.panel] == ["gmsh_prod"]       # no diagnostic in the panel: no score, site or defect
    assert calls[1]["names"] == ["netgen_occ", "gmsh_alt"] and calls[1]["doomed_cap_s"] == assemble.DOOMED_CAP_S


def test_a_target_lost_to_the_pool_makes_the_final_verdict_inconclusive(monkeypatch) -> None:
    v, _ = _final(monkeypatch, {"product_fea": _r("product_fea", "crashed", None, INFRASTRUCTURE_KIND),
                                "gmsh_prod": _r("gmsh_prod")})
    assert v.inconclusive and v.meshes_with_hexera is None and not v.clean


@pytest.mark.parametrize("cause", ["product_timeout", "pool_timeout"])
def test_a_target_timeout_on_a_wall_clipped_panel_is_an_answer_not_inconclusive(monkeypatch, cause) -> None:
    # standing eval 202612061804-3d9f: 5 of 19 files were excluded because the OUTPUT's product pass timed out under
    # a wall-clipped budget and the clipped-timeout rule read it as unmeasured. It is "didn't mesh with Hexera yet".
    monkeypatch.setattr(assemble, "clip_member_timeout", lambda n, base, **k: (300.0, True))
    reruns: list[object] = []
    monkeypatch.setattr(assemble, "_rerun_at_full_limit", lambda *a, **k: reruns.append(a) or (a[3], set()))
    late = MemberResult("product_fea", "timeout", "timeout", "", [], None, 0, 300.0, cause)  # type: ignore[arg-type]
    v, _ = _final(monkeypatch, {"product_fea": late, "gmsh_prod": _r("gmsh_prod", "fail", None, "other")})
    assert not v.inconclusive and not v.clean and v.meshes_with_hexera is False
    assert reruns == []      # no lane F re-run of the target's panel: its timeout is already the answer


def test_a_clipped_panel_without_the_target_keeps_the_four_member_rule(monkeypatch) -> None:
    monkeypatch.setattr(assemble, "clip_member_timeout", lambda n, base, **k: (300.0, True))
    monkeypatch.setattr(assemble, "_rerun_at_full_limit", lambda *a, **k: (a[3], set()))
    late = MemberResult("gmsh_alt", "timeout", "timeout", "", [], None, 0, 300.0)  # type: ignore[arg-type]
    v, _ = _final(monkeypatch, {"gmsh_prod": _r("gmsh_prod"), "gmsh_alt": late})
    assert v.inconclusive


def test_a_proxy_lost_to_the_pool_does_not_hide_the_targets_answer(monkeypatch) -> None:
    v, _ = _final(monkeypatch, {"product_fea": _r("product_fea"),
                                "gmsh_prod": _r("gmsh_prod", "crashed", None, INFRASTRUCTURE_KIND)})
    assert not v.inconclusive and v.clean


# --------------------------------------------------------------------------- the product member's parsing


def _call(value: dict | None = None, status: str = "ok", seconds: float = 12.0) -> CallResult:
    return CallResult(ok=status == "ok", value=value, error=None if status == "ok" else "boom", status=status,
                      seconds=seconds)  # type: ignore[arg-type]


def test_a_pass_is_a_pass_with_the_quality_record() -> None:
    r = PM.member_result("product_fea", _call({"status": "pass", "bodies": 2, "seconds": 11.5, "rc": 0,
                                               "quality": {"min_sicn": 0.12, "elements": 4321, "valid": True}}))
    assert (r.status, r.error_kind, r.min_sicn, r.elements) == ("pass", None, 0.12, 4321)


@pytest.mark.parametrize("rec, kind", [
    ({"status": "fail", "rc": 0, "quality": {"fatal": "3D meshing failed", "valid": False}}, PM.MESH_FAILED_KIND),
    ({"status": "fail", "rc": 1, "quality": {}}, PM.MESH_FAILED_KIND),
    ({"status": "plan_failed", "rc": 1, "error": "Traceback ..."}, PM.PLAN_FAILED_KIND),
])
def test_a_refusal_is_a_fail_against_the_file(rec, kind) -> None:
    r = PM.member_result("product_fea", _call(rec))
    assert (r.status, r.error_kind) == ("fail", kind)
    assert r.error_kind != INFRASTRUCTURE_KIND


def test_any_clock_stopping_the_pass_is_a_genuine_timeout_and_only_a_dead_worker_is_infrastructure() -> None:
    own = PM.member_result("product_fea", _call({"status": "timeout", "stage": "mesh"}))
    assert own.status == "timeout" and own.error_kind != INFRASTRUCTURE_KIND
    pool = PM.member_result("product_fea", _call(None, status="timeout"))
    assert pool.status == "timeout" and pool.error_kind != INFRASTRUCTURE_KIND and pool.cause == "pool_timeout"
    died = PM.member_result("product_fea", _call(None, status="crashed"))
    assert died.status == "crashed" and died.error_kind == INFRASTRUCTURE_KIND


def test_a_segfault_votes_against_the_file_and_a_sigkill_does_not() -> None:
    assert PM.member_result("product_fea", _call({"status": "crashed", "signal": 11})).error_kind != INFRASTRUCTURE_KIND
    assert PM.member_result("product_fea", _call({"status": "crashed", "signal": 9})).error_kind == INFRASTRUCTURE_KIND


def test_a_kernel_failure_is_the_checker_not_the_part() -> None:
    with pytest.raises(CheckerUnavailable):
        PM.member_result("product_fea", _call(None, status="error"))
    with pytest.raises(CheckerUnavailable):
        PM.member_result("product_fea", _call({"status": "something new"}))


def test_the_member_asks_the_worker_for_one_pass_inside_its_budget(monkeypatch) -> None:
    seen: list[tuple[str, dict, float]] = []

    class Pool:
        def call(self, fn_name, payload, *, timeout_s):
            seen.append((fn_name, payload, timeout_s))
            return _call({"status": "pass", "quality": {"min_sicn": 0.2, "elements": 9}})

    from meshpipeline.cad.repair_v4.limits import PRODUCT_MESH_THREADS, PRODUCT_TIMEOUT_S

    monkeypatch.setattr(PM, "member_scale", lambda: 1.5)
    r = PM.ProductFEA().run(Pool(), "/w/part.step", timeout_s=900.0 * 1.5)  # type: ignore[arg-type]
    assert r.status == "pass" and len(seen) == 1              # no retry
    fn, payload, budget = seen[0]
    # the product's OWN budget (x the part's scale), not the gmsh members' 900 s, on a capped thread count
    assert fn == "mesh_product_fea" and budget == PRODUCT_TIMEOUT_S * 1.5 and payload["timeout_s"] < budget
    assert payload["threads"] == PRODUCT_MESH_THREADS
    # a wall-clipped panel budget below it wins
    PM.ProductFEA().run(Pool(), "/w/part.step", timeout_s=120.0)  # type: ignore[arg-type]
    assert seen[1][2] == 120.0
    assert PM.ProductFEA().config["profile"] == "product_fea"


def test_the_pass_rule_matches_the_product() -> None:
    from meshpipeline.engines.product_mesh_check import passes

    assert passes(0, {"elements": 10})
    assert not passes(0, {})                          # no quality record
    assert not passes(1, {"elements": 10})
    assert not passes(0, {"fatal": "x"})
    assert not passes(0, {"valid": False})


def test_the_kernel_function_runs_the_shared_pass(monkeypatch) -> None:
    from meshpipeline.cad.repair_v4.kernel_calls import REGISTRY

    got: dict = {}

    def fake_run(src, *, to_metres, timeout_s, threads=None):
        got.update(src=str(src), to_metres=to_metres, timeout_s=timeout_s, threads=threads)
        return {"status": "pass"}

    monkeypatch.setattr(PM.PMC, "run", fake_run)
    assert REGISTRY["mesh_product_fea"]({"step": "/w/p.step", "timeout_s": 870.0, "threads": 8}) == {"status": "pass"}
    assert got == {"src": "/w/p.step", "to_metres": 1e-3, "timeout_s": 870.0, "threads": 8}


# --------------------------------------------------------------------------- the engine's blind guard


def test_an_input_only_the_target_refuses_is_blind_to_the_search() -> None:
    from meshpipeline.cad.repair_v5.engine import target_blind

    def v(target: str | None, proxy: str = "pass", valid: bool = True):
        return SimpleNamespace(valid=_valid(valid), panel=[_r("gmsh_prod", proxy)],
                               target=None if target is None else _r("product_fea", target))

    assert target_blind(v("fail")) is True
    assert target_blind(v("fail", proxy="fail")) is False       # the proxy sees something to aim at
    assert target_blind(v("fail", valid=False)) is False        # layer 1 does
    assert target_blind(v("pass")) is False
    assert target_blind(v(None)) is False                       # portable mode: no target
