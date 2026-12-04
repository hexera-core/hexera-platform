# Responsibility: Pin the CRS v5 verifier agent (cad/repair_v5/verifier.py) with a FAKE model: it wins over the
#                 metrics both ways (rescue, veto), a mesh-invalid output is never rescued, the reserve keeps it
#                 running after the search spent its share, a cached verdict is reused at no cost, and the customer
#                 paragraph never names a metric, op, threshold, path or model. Plus the $2-5 budget and the customer
#                 contract it feeds (result, API section, report).
from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from meshpipeline.cad.repair_v4.site_renders import Camera, RepairedSite, SitePair, SiteRenders, WholeView
from meshpipeline.cad.repair_v5 import verifier as V


def _png(w: int = 64, h: int = 64) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\0" * 4


CAM = Camera((1.0, 1.0, 1.0), (0.0, 0.0, 0.0), (0.0, 0.0, 1.0))


def _renders(ok: bool = True) -> SiteRenders:
    if not ok:
        return SiteRenders(ok=False, error="no render within 120 s")
    site = RepairedSite("S1", defect_class="low_quality", op="defeature")
    return SiteRenders(sites=(SitePair(site, _png(), _png(), CAM, (0, 0, 0, 1, 1, 1)),),
                       whole=(WholeView("iso_front_right", _png(), _png(), CAM),))


SITES = (V.Site(id="S1", defect_class="low_quality", op="defeature", params=({"faces": ["F12"]},),
                deviation_mm=0.4, points=((1.0, 2.0, 3.0),)),)


def _inputs(*, metric: str = "fail", mesh_valid: bool = True, key: str = "abc:v", renders: Any = None) -> Any:
    metrics = (V.MetricRow("union_volume", metric, "out/in 0.62 (limit 0.30)"),
               V.MetricRow("bbox", "pass", "within 20%"))
    return V.VerifierInputs(output_key=key, mesh_valid=mesh_valid, metric_verdict=metric, metrics=metrics,
                            sites=SITES, edits=({"op": "defeature", "params": {}, "removed": 3},),
                            renders=_renders() if renders is None else renders,
                            problem_words=("tiny or sliver feature",))


def _answer(same: bool, summary: str = "We removed a tiny rounded edge so your part can be meshed. Its overall "
                                       "shape and size are unchanged.") -> dict:
    return {"same_part": same, "confidence": 0.9, "sites": [{"id": "S1", "same_part": same, "reason": "fillet"}],
            "reasons": ["the open faces make the volume reading meaningless"], "relied_on": ["bbox"],
            "overrode": ["union_volume"] if same else [], "customer_summary": summary}


class FakeModel:
    """A `metered_call`-shaped call that answers judge_repair with `answer` and records what it was sent."""

    def __init__(self, answer: dict, cost: float = 0.12) -> None:
        self.answer, self.cost, self.calls = answer, cost, []

    async def __call__(self, messages: list, tools: list, **kw: Any) -> Any:
        self.calls.append({"messages": messages, "tools": tools, **kw})
        reply = SimpleNamespace(failure_marker=None, tool_calls=[
            SimpleNamespace(name="judge_repair", arguments=json.dumps(self.answer))])
        return SimpleNamespace(reply=reply, model="gpt-6-astra", cost_usd=self.cost, provider="openai")


# --------------------------------------------------------------------------- the verdict wins


def test_a_rescue_overrides_a_metric_fail() -> None:
    model = FakeModel(_answer(True))
    j = V.verify(_inputs(metric="fail"), call=model, route="openai:gpt-6-astra", cache=V.MemoryVerdictCache())
    assert (j.same_part, j.repaired, j.decided_by, j.override) == (True, True, "verifier", "rescue")
    assert not j.changes_significant and j.verdict is not None and j.verdict.cost_usd == 0.12
    # it saw the site's before/after images and the whole views, labelled, on the image-capable route
    images = model.calls[0]["images"]
    assert len(images) == 4 and all(getattr(i, "label", "") for i in images)
    assert "site S1" in images[0].label and "before" in images[0].label
    row = j.row()
    assert row["override"] == "rescue" and row["verifier"]["overrode"] == ["union_volume"]
    assert row["verifier"]["model"] == "gpt-6-astra" and row["metrics"][0]["status"] == "fail"


def test_a_veto_overrides_a_metric_pass() -> None:
    model = FakeModel(_answer(False, "Some of the changes to your part may be significant. Please check it."))
    j = V.verify(_inputs(metric="pass"), call=model, route="r", cache=None)
    assert (j.same_part, j.repaired, j.override) == (False, False, "veto")
    assert j.changes_significant


def test_a_mesh_invalid_output_cannot_be_rescued() -> None:
    j = V.verify(_inputs(metric="fail", mesh_valid=False), call=FakeModel(_answer(True)), route="r")
    assert j.same_part and not j.repaired and j.override is None and j.decided_by == "verifier"


def test_without_renders_there_is_no_model_call_and_the_metrics_decide() -> None:
    model = FakeModel(_answer(True))
    j = V.verify(_inputs(metric="fail", renders=_renders(ok=False)), call=model, route="r")
    assert model.calls == [] and j.decided_by == "metrics" and not j.same_part and "no renders" in (j.error or "")
    unreliable = V.verify(_inputs(metric="unreliable", renders=_renders(ok=False)), call=model, route="r")
    assert not unreliable.same_part and unreliable.changes_significant


def test_a_failed_call_never_raises() -> None:
    async def boom(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("provider down")

    j = V.verify(_inputs(metric="pass"), call=boom, route="r")
    assert j.decided_by == "metrics" and j.same_part and "provider down" in (j.error or "")


# --------------------------------------------------------------------------- the cache


def test_a_cached_verdict_is_reused_at_no_cost(tmp_path: Path) -> None:
    cache = V.FileVerdictCache(tmp_path)
    model = FakeModel(_answer(True))
    first = V.verify(_inputs(key="k1"), call=model, route="r", cache=cache)
    again = V.verify(_inputs(key="k1"), call=model, route="r", cache=cache)
    assert len(model.calls) == 1 and not first.cached and again.cached
    assert again.same_part == first.same_part and again.override == "rescue"
    other = V.verify(_inputs(key="k2"), call=model, route="r", cache=cache)
    assert len(model.calls) == 2 and not other.cached


def test_the_cache_key_is_the_step_hash_without_its_write_time_plus_the_version(tmp_path: Path) -> None:
    body = b"DATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\nEND-ISO-10303-21;\n"
    a, b, c = tmp_path / "a.step", tmp_path / "b.step", tmp_path / "c.step"
    a.write_bytes(b"ISO-10303-21;\nHEADER;\nFILE_NAME('out','2026-12-02T10:00:00',(''),(''),'','','');\nENDSEC;\n" + body)
    b.write_bytes(b"ISO-10303-21;\nHEADER;\nFILE_NAME('out','2026-12-03T11:11:11',(''),(''),'','','');\nENDSEC;\n" + body)
    c.write_bytes(a.read_bytes().replace(b"0.,0.,0.", b"1.,0.,0."))
    assert V.output_key(a) == V.output_key(b) != V.output_key(c)
    assert V.output_key(a).endswith(":" + V.VERIFIER_VERSION) and V.output_key(a, "other") != V.output_key(a)


# --------------------------------------------------------------------------- the budget and the reserve


def test_the_budget_scales_from_two_to_five_dollars_by_complexity() -> None:
    assert V.file_budget_usd(bodies=1, faces=30, defects=1) == 2.0
    assert V.file_budget_usd(bodies=40, faces=5000, defects=60) == 5.0
    mid = V.file_budget_usd(bodies=6, faces=400, defects=8)
    assert 2.0 < mid < 5.0
    assert V.file_budget_usd(bodies=40, faces=5000, defects=60, ceiling_usd=3.0) == 3.0
    assert V.search_cap_usd(2.0) == 2.0 - V.VERIFIER_RESERVE_USD and V.search_cap_usd(0.4) == 0.2


def test_the_reserve_keeps_the_verifier_running_after_the_search_spent_its_budget() -> None:
    from meshpipeline.cad.repair_v4 import model_route
    from meshpipeline.cad.repair_v4.model_ledger import WaveLedger
    from meshpipeline.contracts import model_inference as MI

    budget = V.file_budget_usd(bodies=1, faces=10, defects=1)
    ledger = WaveLedger.for_test(budget)
    verifier_model = FakeModel(_answer(True), cost=0.2)

    async def search_reply(messages: list, tools: list, **kw: Any) -> Any:
        reply = SimpleNamespace(failure_marker=None, input_tokens=10, cached_input_tokens=0, output_tokens=10,
                                cache_write_tokens=0, cache_write_30m_tokens=0, tool_calls=[])
        return SimpleNamespace(reply=reply, provider="openai", model="m", cost_usd=0.009)   # under its reservation

    async def routed(messages: list, tools: list, **kw: Any) -> Any:
        if tools and tools[0]["function"]["name"] == "judge_repair":
            got = await verifier_model(messages, tools, **kw)
            got.reply.__dict__.update(input_tokens=10, cached_input_tokens=0, output_tokens=10, cache_write_tokens=0,
                                      cache_write_30m_tokens=0)
            return got
        return await search_reply(messages, tools, **kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(MI, "call_repair_v4_propose", routed)
        mp.setattr(MI, "repair_v4_route_prices", lambda route: (1.0, 10.0, 1.0))
        search = model_route.metered_call(ledger, "f", V.search_cap_usd(budget), kind="v5_agent",
                                          max_output_tokens=1000)     # reserves about $0.01 a call
        refused = False
        for _ in range(400):     # the search spends until its own cap refuses it
            try:
                asyncio.run(search([{"role": "user", "content": "x"}], [], route="openai:x"))
            except model_route.LedgerRefused:
                refused = True
                break
        assert refused and ledger.file_spent_usd("f") > V.search_cap_usd(budget) - 0.02
        call = model_route.metered_call(ledger, "f", budget, kind="v5_verifier",
                                        max_output_tokens=V.VERIFIER_MAX_OUTPUT_TOKENS)
        j = V.verify(_inputs(metric="fail"), call=call, route="openai:x")
    assert j.error is None and j.decided_by == "verifier" and j.override == "rescue"
    assert len(verifier_model.calls) == 1 and ledger.file_spent_usd("f") <= budget


# --------------------------------------------------------------------------- the customer paragraph

LEAKY = [
    "The union_volume metric failed but we overrode it.",
    "We ran defeature on face F12 and the bbox stayed within 20% of the input.",
    "Our AI model (gpt-6-astra) judged it the same part with 0.9 confidence.",
    "The repaired file is at /tmp/v5-run-abc/out.step and passed gmsh.",
    "We applied fuse and remove_small to your part.",
]


@pytest.mark.parametrize("leak", LEAKY)
def test_customer_text_never_names_internal_terms(leak: str) -> None:
    j = V.verify(_inputs(metric="pass"), call=FakeModel(_answer(True, leak)), route="r")
    text = j.customer_summary
    assert text and V.customer_problems(text, internal_terms=["defeature", "union_volume", "fuse"]) == []
    for word in ("union_volume", "metric", "defeature", "bbox", "%", "gpt", "model", "/tmp", "gmsh", "fuse",
                 "remove_small", "confidence"):
        assert word not in text.lower()
    assert "\n" not in text and j.row()["verifier"]["model_summary"] == leak   # the admin still sees what it wrote


def test_a_plain_model_paragraph_is_kept_as_one_paragraph() -> None:
    said = "We removed a tiny rounded edge so your part can be meshed.\n\nIts overall shape and size are unchanged."
    j = V.verify(_inputs(metric="pass"), call=FakeModel(_answer(True, said)), route="r")
    assert j.customer_summary == " ".join(said.split())


def test_the_fallback_paragraph_says_when_changes_may_be_significant() -> None:
    text = V.fallback_summary(same_part=False, problem_words=["thin gap"])
    assert "may be significant" in text and V.customer_problems(text) == []
    assert V.customer_problems(V.fallback_summary(same_part=True, problem_words=())) == []


# --------------------------------------------------------------------------- reading PR C's metrics


def test_metric_rows_read_the_same_part_result_row() -> None:
    row = {"verdict": "unreliable", "metrics": [
        {"name": "union_volume", "status": "unreliable", "reasons": ["input is solidless"], "value": {"ratio": 0.008}},
        {"name": "bbox", "status": "pass", "reasons": [], "value": {}}], "sites": []}
    verdict, rows = V.metric_rows(SimpleNamespace(row=lambda: row, verdict="unreliable", metrics=()))
    assert verdict == "unreliable" and rows[0].reason == "input is solidless" and rows[0].value == {"ratio": 0.008}
    assert V.metric_rows(None) == ("unreliable", ())
    assert V.metric_rows(("fail", ["bbox: z -25%"]))[0] == "fail"


# --------------------------------------------------------------------------- the delivery step


def test_judge_delivery_logs_the_internal_verdict(tmp_path: Path) -> None:
    from meshpipeline.cad.repair_v5 import events as EV

    out = tmp_path / "out.step"
    out.write_bytes(b"ISO-10303-21;\nHEADER;\nFILE_NAME('x','t');\nENDSEC;\nDATA;\nENDSEC;\n")
    match = SimpleNamespace(result="won", defect_id="D1", op="defeature", defect_class="low_quality",
                            params=[{"faces": ["F3"]}], deviation_mm=0.2, volume_change=-0.001)
    defect = SimpleNamespace(id="D1", cls="low_quality", xyz=[(0.0, 0.0, 0.0)], entities=["F3"])
    seen: list[dict] = []
    EV.add_listener(seen.append)
    try:
        j = V.judge_delivery(input_path="in.step", output_path=str(out), delivered=SimpleNamespace(history=[]),
                             out_v=SimpleNamespace(clean=True, faithful=None), loss=None, matches=[match],
                             history=[{"what": "fixed", "defect": defect, "why": None}], ledger=None, file_id="f",
                             budget_usd=2.0, route="r", cache=V.MemoryVerdictCache(),
                             render_fn=lambda i, o, sites, **kw: _renders(), call=FakeModel(_answer(True)))
    finally:
        EV.remove_listener(seen.append)
    assert j is not None and j.same_part and j.decided_by == "verifier"
    logged = [r for r in seen if r.get("event") == "v5_verifier"]
    if EV.enabled():
        assert logged and logged[0]["same_part"] is True and logged[0]["verifier"]["model"] == "gpt-6-astra"


def test_repaired_sites_frame_each_site_on_its_points_never_on_a_face_id() -> None:
    sites = V.repaired_sites(SITES + (V.Site(id="S2", defect_class="x", op="y", entities=("F7", "E2")),))
    assert sites[0].bbox == (0.0, 1.0, 2.0, 2.0, 3.0, 4.0)
    assert sites[1].bbox is None and sites[1].faces_before == ()      # F7 may not be face 7 of the input


def test_only_edits_in_the_delivered_lineage_are_sites() -> None:
    kept = SimpleNamespace(result="won", defect_id="D1", op="defeature", defect_class="c", params=[{"faces": ["F3"]}])
    lost = SimpleNamespace(result="won", defect_id="D2", op="fuse", defect_class="c", params=[{"bodies": ["B1"]}])
    diffs = [SimpleNamespace(op="defeature", params={"faces": ["F3"], "measured": {}})]
    assert [s.op for s in V.sites_from([kept, lost], (), diffs)] == ["defeature"]
    assert len(V.sites_from([kept, lost], (), None)) == 2
    multi = SimpleNamespace(result="won", defect_id="D3", op="sew_gap+make_volume", defect_class="c",
                            params=[{"tol": 0.1}, {}])
    chain = [SimpleNamespace(op="sew_gap", params={"tol": 0.1}), SimpleNamespace(op="make_volume", params={})]
    assert [s.op for s in V.sites_from([multi], (), chain)] == ["sew_gap+make_volume"]
    assert V.sites_from([multi], (), chain[::-1]) == ()


def _delivery(tmp_path: Path, **kw: Any) -> tuple[Any, list]:
    out = tmp_path / "out.step"
    out.write_bytes(b"ISO-10303-21;\nHEADER;\nFILE_NAME('x','t');\nENDSEC;\nDATA;\nENDSEC;\n")
    drawn: list = []

    def render_fn(i: str, o: str, sites: Any, **k: Any) -> Any:
        drawn.append(k.get("budget_s"))
        return _renders()

    j = V.judge_delivery(input_path="in.step", output_path=str(out), delivered=SimpleNamespace(history=[]),
                         out_v=SimpleNamespace(clean=True, faithful=None), loss=None, matches=[], history=[],
                         ledger=None, file_id="f", budget_usd=2.0, route="r", render_fn=render_fn, **kw)
    return j, drawn


def test_a_cached_verdict_is_found_before_anything_is_drawn(tmp_path: Path) -> None:
    cache, model = V.MemoryVerdictCache(), FakeModel(_answer(True))
    first, drawn1 = _delivery(tmp_path, cache=cache, call=model)
    again, drawn2 = _delivery(tmp_path, cache=cache, call=model)
    assert len(drawn1) == 1 and drawn2 == [] and again is not None and again.cached and len(model.calls) == 1


def test_the_verifier_keeps_to_the_files_wall(tmp_path: Path) -> None:
    model = FakeModel(_answer(True))
    j, drawn = _delivery(tmp_path, cache=V.MemoryVerdictCache(), call=model, time_left_s=10.0)
    assert drawn == [] and model.calls == [] and j is not None and j.decided_by == "metrics"
    j, drawn = _delivery(tmp_path, cache=V.MemoryVerdictCache(), call=model, time_left_s=100.0)
    assert drawn == [40.0] and j is not None and j.decided_by == "verifier"


# --------------------------------------------------------------------------- the customer contract


def test_the_result_carries_the_summary_and_the_flag_without_holding_the_part_for_review() -> None:
    from meshpipeline.cad.repair_v5.result import CHANGES_SIGNIFICANT, RepairResultV5, from_v5

    verdict = SimpleNamespace(clean=True, panel=[], faithful=None)
    said = "We removed a tiny rounded edge so your part can be meshed. Its shape and size are unchanged."
    r = from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False), final_verdict=verdict, delivered=True,
                history=(), matches=(), seconds=1.0, spend_usd=0.5, summary=said, changes_significant=True)
    assert r.summary == said and CHANGES_SIGNIFICANT in r.flags and not r.needs_review
    assert RepairResultV5.from_dict(r.to_dict()).summary == said
    leaky = from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False), final_verdict=verdict,
                    delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.5,
                    summary="the search_ai fallback fixed it")
    assert leaky.summary == ""


def test_the_api_section_and_the_report_show_the_paragraph() -> None:
    from meshpipeline.pipeline.repair_result import section
    from meshpipeline.render.repair_report import repair_report_html

    said = "We removed a tiny rounded edge so your part can be meshed. Its shape and size are unchanged."
    result = {"engine": "v5", "outcome": "repaired", "problems": [], "flags": ["changes_significant"],
              "summary": said}
    sec = section({"repair_attempt": {"repair_result_v5": result}}, choice="standalone")
    assert sec["summary"] == said and sec["changes_significant"] is True
    assert any("may be significant" in f for f in sec["flags"])
    html = repair_report_html(sec)
    assert "What changed" in html and said in html


def test_one_worst_case_verifier_call_fits_in_the_reserve_on_the_dearest_route() -> None:
    from meshpipeline.cad.repair_v4 import site_renders as SR
    from meshpipeline.cad.repair_v4.model_route import images_in, with_images
    from meshpipeline.cad.repair_v4.proposer import IMAGE_TOKENS, estimate_call_usd

    sites = tuple(V.Site(id=f"S{i}", defect_class="low_quality", op="defeature", params=({"faces": ["F1"] * 30},),
                         points=((1.0, 2.0, 3.0),) * 3, entities=("F1",) * 12) for i in range(1, V.MAX_SITES + 1))
    big, whole = _png(SR.SITE_PX, SR.SITE_PX), _png(SR.WHOLE_PX, SR.WHOLE_PX)
    renders = SiteRenders(
        sites=tuple(SitePair(SR.RepairedSite(s.id, defect_class="x", op="y"), big, big, CAM, (0, 0, 0, 1, 1, 1))
                    for s in sites),
        whole=tuple(WholeView(n, whole, whole, CAM) for n in SR.WHOLE_VIEWS))
    inputs = V.VerifierInputs(output_key="k", mesh_valid=True, metric_verdict="fail",
                              metrics=tuple(V.MetricRow(f"m{i}", "fail", "x" * 200) for i in range(5)), sites=sites,
                              edits=tuple({"op": "defeature", "params": {"faces": ["F1"] * 8}, "removed": 3}
                                          for _ in range(40)), renders=renders)
    messages = with_images(V.messages_for(inputs), V.images_of(renders))
    est, _ = estimate_call_usd(messages, [V.VERDICT_TOOL], prices=(10.0, 50.0, 1.0),
                               output_tokens=V.VERIFIER_MAX_OUTPUT_TOKENS)
    n, tokens = images_in(messages)
    est += max(0, tokens - n * IMAGE_TOKENS) * 10.0 / 1e6
    assert n == 2 * V.MAX_SITES + 2 * V.MAX_WHOLE_VIEWS and est < V.VERIFIER_RESERVE_USD


def test_when_the_verifier_decides_the_metric_flags_give_way() -> None:
    from meshpipeline.cad.repair_v5.result import CHANGES_SIGNIFICANT, PART_DESTROYED, SAME_PART_FAIL, from_v5

    verdict = SimpleNamespace(clean=True, panel=[], faithful=None)
    failed = SimpleNamespace(verdict="fail", destroyed=True)

    def run(**kw: Any) -> Any:
        return from_v5(choice="meshing", input_verdict=SimpleNamespace(clean=False), final_verdict=verdict,
                       delivered=True, history=(), matches=(), seconds=1.0, spend_usd=0.5, same_part=failed, **kw)

    alone = run()
    # the metric flags are reported, and (owner 2026-12-04) no longer hold the part back by themselves
    assert SAME_PART_FAIL in alone.flags and PART_DESTROYED in alone.flags and not alone.needs_review
    rescued = run(verifier_decided=True)
    assert not ({SAME_PART_FAIL, PART_DESTROYED} & set(rescued.flags)) and not rescued.needs_review
    vetoed = run(verifier_decided=True, changes_significant=True)
    assert vetoed.flags == (CHANGES_SIGNIFICANT,) and not vetoed.needs_review


def test_the_row_the_report_reads_names_rescues_and_vetoes() -> None:
    row = V.verify(_inputs(metric="fail"), call=FakeModel(_answer(True)), route="r").row()
    assert row["rescued"] and not row["vetoed"] and row["verdict"] == "same_part" and row["confidence"] == 0.9
    row = V.verify(_inputs(metric="pass"), call=FakeModel(_answer(False)), route="r").row()
    assert row["vetoed"] and not row["rescued"] and row["verdict"] == "not_same_part"


def test_the_real_metric_check_feeds_the_verifier() -> None:
    sp = V.same_part_check(None, None, [])
    verdict, rows = V.metric_rows(sp)
    assert sp is not None and verdict in V.METRIC_STATUSES and {r.name for r in rows} >= {"bbox", "union_volume"}
