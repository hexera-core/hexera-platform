# Responsibility: Verify the live narration says plain words only: every mesher stage has user words, the leak guard drops what must never reach the page, and the relay and the FEA pass publish what they should.
from __future__ import annotations

import asyncio
import re

import pytest

from meshpipeline import events as E
from meshpipeline.contracts import mesh_progress
from meshpipeline.contracts import narration as N
from meshpipeline.contracts.event_stream import EventStreamError


class _Rec:
    """A publisher double that records what it was asked to narrate."""

    def __init__(self):
        self.said: list[dict] = []
        self.stages: list[tuple] = []
        self.meshing: list[tuple] = []

    async def anarrate(self, kind, text, *, n=None, of=None, unit="", op_id=""):
        self.said.append({"kind": kind, "text": text, "n": n, "of": of, "unit": unit, "op_id": op_id})

    async def amesh_stage(self, key, label, op_id=""):
        self.stages.append((key, label, op_id))

    async def ameshing(self, engine, budget_s, history=None, op_id=""):
        self.meshing.append((engine, budget_s, op_id))


LEAKY = [
    "Wrote /tmp/ws/generation_1/attempt_2/plan.json",
    "see plan.json for details",
    "Rule RUN-4 moved it",
    "PLAN-fea-13 says so",
    "[FEA_PLAN] the part could not be measured",
    "the zone_floor_m is 0.2",
    "snappyHexMesh is castellating",
    "gmsh switched to HXT",
    "Netgen gave up",
    "the model said so",
    "gpt-5.6 picked it",
    "DeepSeek answered",
    "from the prompt",
    "size={0.2}",
    "Face_31 is thin",
]

PLAIN = [
    "Filling the volume",
    "Meshing on a 32-core machine",
    "The 26 fillets and 3 holes carry the stress, so they get the finest cells.",
    "Two parts sit 0.2 mm apart, which reads as a weld. Joining them.",
    "Quality looks good: worst element 0.25, every wall at least 2 cells thick.",
    "Still filling the volume · 34 min",
]


@pytest.mark.parametrize("text", LEAKY)
def test_the_guard_drops_what_must_never_reach_the_page(text):
    assert N.leaks(text)
    assert N.plain(text) is None


@pytest.mark.parametrize("text", PLAIN)
def test_the_guard_lets_plain_sentences_through(text):
    assert N.plain(text) == text


def test_a_line_too_long_is_dropped_not_cut():
    assert N.plain("word " * 100) is None
    assert N.plain("  two   spaces  ") == "two spaces"
    assert N.plain("") is None


def _known_stage_keys() -> set[str]:
    """Every stage key a mesher reports today: the log readers, the gmsh FEA stage file, the runner."""
    from meshpipeline.engines import mesher_stage as MS
    from meshpipeline.runtime import mesh_runner
    keys = {k for k, _ in MS._TOOLS.values()}
    keys |= {k for _, k, _ in MS._SNAPPY} | {k for _, k, _ in MS._CFMESH}
    from pathlib import Path
    engines = Path(__file__).parents[3] / "src" / "meshpipeline" / "engines"
    for src in (engines / "gmsh" / "fea_adapter.py", engines / "fea_tetwild.py"):
        keys |= set(re.findall(r'(?:note_stage|_stage_note)\(ws, "([a-z_]+)"', src.read_text()))
    keys.add(mesh_runner.RETURNING["key"])
    return keys


def test_every_stage_a_mesher_reports_has_its_own_plain_words():
    keys = _known_stage_keys()
    assert len(keys) > 10, keys
    missing = sorted(k for k in keys if k not in N.STAGES)
    assert not missing, f"stages with no user words (they would read as plain meshing): {missing}"
    for key, (kind, words) in N.STAGES.items():
        assert kind in N.KINDS and kind != "say", key
        assert N.plain(words) == words, f"{key}: {words!r} fails the guard"


def test_an_unknown_stage_still_narrates_and_never_as_its_label():
    assert N.stage_words("brand_new_phase") == N.UNKNOWN_STAGE


def test_the_machine_is_told_by_its_cores_never_its_name():
    # RUN-10: a big FEA mesh goes to more cores, so the cores are what the line names
    # a VM's vCPU is half a core: n2-highmem-32 has 16 cores, n2-highmem-16 8
    assert N.machine_words({"where": "gce", "machine": "n2-highmem-32", "memory_gib": 256}) == \
        "Meshing on a 16-core machine"
    assert N.machine_words({"where": "gce", "machine": "n2-highmem-16", "memory_gib": 128}) == \
        "Meshing on an 8-core machine"
    fast = {"where": "gce", "machine": "c2d-standard-32", "memory_gib": 128, "why": "speed"}
    assert N.machine_words(fast) == "Meshing on a faster machine (16 cores)"
    assert N.machine_words({"where": "cloud_run", "memory_gib": 32}) == "Meshing on the standard machine"
    assert N.machine_words(None) == "Meshing on the standard machine"
    for m in (fast, {"where": "gce", "machine": "n2-highmem-32", "memory_gib": 256}):
        assert not any(t in N.machine_words(m) for t in ("n2", "c2d", "highmem", "standard-32"))


def test_the_heartbeat_reads_as_still_working():
    assert N.still_words("Filling the volume", 34 * 60) == "Still filling the volume · 34 min"
    assert N.still_words("Filling the volume", 5) == "Still filling the volume · 1 min"


def test_plan_lines_are_the_records_own_words_only_when_plain():
    decisions = [
        {"words": "Version 1 meshes the solid with 10-node tetrahedra."},
        {"words": "Base size 12.8 mm: a tenth of the part, the rules refine below it."},
        {"words": "gmsh's HXT fills it."},                       # dropped: a mesher internal
        {"words": "26 fillet zone(s), the finest 0.4 mm."},        # softened
        {"words": "4 more"},
    ]
    lines = N.plan_lines(decisions)
    assert lines == ["Meshing the solid with 10-node tetrahedra.",
                     "Base size 12.8 mm: a tenth of the part, the rules refine below it.",
                     "26 fillet areas, the finest 0.4 mm."]
    assert N.plan_lines(None) == []


def test_the_plans_group_names_are_not_said_twice_plural():
    # dev-areen 2026-10-30: the live line read "87 walls areas, the finest 0.719 mm."
    words = [f"{n} {what} zone(s), the finest 0.7 mm." for n, what in
             ((87, "walls"), (33, "hot spots"), (2, "capped corners"), (4, "rounds"))]
    assert N.plan_lines([{"words": w} for w in words], limit=4) == [
        "87 wall areas, the finest 0.7 mm.", "33 hot spot areas, the finest 0.7 mm.",
        "2 capped corner areas, the finest 0.7 mm.", "4 round areas, the finest 0.7 mm."]


def test_a_retry_says_why_and_never_a_leaky_reason():
    assert N.retry_line(2, {"words": "a degenerate element, so the next pass grows sizes more gently."}) == \
        "The last try missed a quality check · trying again: a degenerate element, so the next pass grows sizes more gently"
    line = N.retry_line(3, {"words": "the next pass uses gmsh's other 3D algorithm (HXT)."})
    assert line.startswith("The last try missed a quality check") and not N.leaks(line)


def test_astep_publishes_only_plain_lines_of_a_known_kind():
    rec = _Rec()

    async def go():
        assert await N.astep(rec, "fill", "Filling the volume", n=1200000, of=1900000, unit="cells")
        assert not await N.astep(rec, "fill", "snappyHexMesh is filling")
        assert not await N.astep(rec, "dance", "Filling the volume")
        assert await N.asay(rec, "Joining them.")
        assert not await N.asay(object(), "Joining them.")       # a double that cannot narrate
    asyncio.run(go())
    assert [s["kind"] for s in rec.said] == ["fill", "say"]
    assert rec.said[0]["n"] == 1200000 and rec.said[0]["of"] == 1900000


def test_a_lost_claim_is_raised_and_any_other_failure_is_swallowed():
    class Lost:
        async def anarrate(self, *a, **k):
            raise EventStreamError("gone")

    class Broken:
        async def anarrate(self, *a, **k):
            raise RuntimeError("redis hiccup")

    with pytest.raises(EventStreamError):
        asyncio.run(N.asay(Lost(), "Joining them."))
    assert asyncio.run(N.asay(Broken(), "Joining them.")) is False


def test_the_event_carries_a_known_kind_only():
    ev = E.narrate("builder", "fill", "Filling the volume", 10, 20, "cells")
    assert ev.type == E.NARRATE and E.NARRATE in E.EVENT_TYPES
    assert ev.data == {"kind": "fill", "text": "Filling the volume", "n": 10, "of": 20, "unit": "cells"}
    with pytest.raises(ValueError):
        E.narrate("builder", "dance", "x")


def test_the_relay_says_each_new_stage_in_plain_words_and_beats_while_quiet():
    rec = _Rec()

    async def go():
        loop = asyncio.get_running_loop()
        sink = mesh_progress.publishing_sink(rec, loop, op_prefix="mesh_stage:g1/a1:1")

        def remote():
            with mesh_progress.relaying(sink):
                mesh_progress.report({"key": "castellating", "label": "refining and cutting the cells (castellating)"})
                mesh_progress.report({"key": "castellating", "label": "again"})      # a repeat: dropped
                mesh_progress.beat()
                mesh_progress.report({"key": "layers", "label": "adding wall layers", "n": 3, "of": 5})
        await asyncio.to_thread(remote)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert [k for k, _, _ in rec.stages] == ["castellating", "layers"]
    texts = [s["text"] for s in rec.said]
    assert texts[0] == "Refining the cells around your part"
    assert texts[1].startswith("Still refining the cells around your part")
    assert texts[2] == "Building boundary layers" and rec.said[2]["n"] == 3 and rec.said[2]["of"] == 5
    assert not any(N.leaks(t) for t in texts)
    assert len({s["op_id"] for s in rec.said}) == len(rec.said)


def test_a_beat_before_any_stage_says_nothing():
    rec = _Rec()

    async def go():
        sink = mesh_progress.publishing_sink(rec, asyncio.get_running_loop(), op_prefix="p")
        with mesh_progress.relaying(sink):
            mesh_progress.beat()
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert rec.said == []


def test_an_fea_pass_says_its_plan_its_machine_and_starts_the_mesh():
    from meshpipeline.engines import fea_driver as FD
    rec = _Rec()
    plan = {"decisions": [{"words": "Base size 12.8 mm: a tenth of the part, the rules refine below it.",
                           "rule": "PLAN-fea-3"}]}
    machine = {"where": "gce", "machine": "n2-highmem-32", "memory_gib": 256}
    asyncio.run(FD._narrate_pass(rec, n=1, first=True, plan=plan, levers=[], machine=machine, budget_s=7200))
    assert [s["kind"] for s in rec.said] == ["say", "machine"]
    assert rec.said[1]["text"] == "Meshing on a 16-core machine"
    assert rec.meshing == [(FD.ENGINE, 7200, "meshing:fea:1")]
    rec2 = _Rec()
    asyncio.run(FD._narrate_pass(rec2, n=2, first=False, plan=plan, levers=[{"words": "the sizes grow more gently."}],
                                 machine={"where": "cloud_run", "memory_gib": 32}, budget_s=3600))
    assert rec2.said[0]["kind"] == "plan" and rec2.said[0]["text"].startswith("The last try missed a quality check")
    assert not any(N.leaks(s["text"]) for s in rec.said + rec2.said)


def test_a_retry_says_the_pass_records_own_reason_in_plain_words():
    from meshpipeline.contracts import narration as N
    line = N.retry_line(2, {"words": "Smaller elements where 40 elements in the ribs fell short."},
                        "5 flat or inside-out element(s) could not be mended in place")
    assert line == ("5 flat or inside-out elements could not be mended in place · trying again: smaller elements "
                    "where 40 elements in the ribs fell short")
    # no measure's name, no exit code; no reason keeps the plain fact
    assert N.reason_words("its worst element (SICN -0.01) is not above 0") == "An element came out flat or inside-out"
    assert N.reason_words("no mesh came back (exit 3)") == "No mesh came back"
    assert N.retry_line(2, None).startswith("The last try missed a quality check · trying again")


def test_a_mended_pass_says_how_many_and_where():
    from meshpipeline.contracts import narration as N
    m = {"elements": 113, "left": 0, "places": [{"face": "Part_1_Face_14", "elements": 100},
                                                {"face": "rib_top", "elements": 13}, {"at_mm": [1, 2, 3]}]}
    # a bare face id is never said ("near face 14" named a face no screen shows): a named boundary is
    assert N.mended_line(m) == "Mended 113 elements in place near rib top and 1 other place"
    # a face in the words its producer wrote (the face picker's plain label) is said as written
    m2 = {"elements": 9, "places": [{"face": "Face_9", "where": "the flat face, 143 \u00d7 112 mm"}]}
    assert N.mended_line(m2) == "Mended 9 elements in place near the flat face, 143 \u00d7 112 mm"
    # faces known only by their ids are counted, never named
    m3 = {"elements": 4, "places": [{"face": "Face_12"}, {"face": "Part_2_Face_3"}]}
    assert N.mended_line(m3) == "Mended 4 elements in place at 2 spots"
    assert N.mended_line({"elements": 1, "places": []}) == "Mended 1 element in place"
    assert N.mended_line({"elements": 0}) == ""


def test_the_size_jump_note_says_where_and_rides_with_the_reviews_numbers():
    from meshpipeline.contracts import narration as N
    q = {"cells": 1204331, "min_sicn": 0.21, "fea": {"through_wall_min": 3},
         "fea_size_jump": {"smooth": False, "limit": 1.3, "max": 1.84, "places": [{"face": "Face_4"}]}}
    rows = N.quality_facts(q, worst_limit=0.1)
    assert [r["label"] for r in rows] == ["Count", "Worst element", "Thinnest wall", "Note"]
    assert rows[-1]["why"] == ("Element sizes change faster than 1.3x from one element to the next "
                               "(at most 1.8x); the mesh is valid")
    assert N.review_notes({"fea_size_jump": {"smooth": True, "limit": 1.3}}) == []


def test_the_wall_layer_figure_is_named_as_what_it_is_in_the_run_box():
    """RESULT-9: snappy's figure (its log's "Added N out of M cells") is the layer cells built of those asked - never
    said as a share of the walls; its per-wall fallback is a thickness; another route's figure is a share of the
    walls and keeps its words."""
    from meshpipeline.contracts.narration import layer_cover_words, quality_facts

    def facts(**q):
        return {r["label"]: r["why"] for r in quality_facts({"cells": 590131, **q})}.get("Wall layers")
    assert layer_cover_words({"layer_coverage_pct": 98.3373, "layer_coverage_source": "overall"}) \
        == "98% of the wall-layer cells asked were built"
    assert facts(layer_coverage_pct=98.3373, layer_coverage_source="overall", layers=8) \
        == "8 wall layers asked: 98% of the wall-layer cells asked were built"
    assert "of the walls" not in facts(layer_coverage_pct=61.0, layer_coverage_source="per_patch_min", layers=5)
    assert facts(layer_coverage_pct=93.0, layers=5) == "5 wall layers on 93% of the walls"      # a share of the walls
    assert layer_cover_words({}) is None


def test_the_engineers_run_box_quotes_the_delivered_minsicn_not_the_scaled_jacobian():
    # live run 2, 15 Dec: the run box said 0.13 and 0.057 (scaled Jacobian) beside a panel and chat saying 0.274 / 0.143
    q = {"cells": 5072, "min_sicn": 0.274, "fea_min_scaled_jacobian": 0.13,
         "fea": {"made_by": "engineer"}, "engineer": {"panel": {"worst_shape": 0.274, "floor": 0.1}}}
    why = {r["label"]: r["why"] for r in N.quality_facts(q, worst_limit=0.2)}["Worst element"]
    assert "0.27" in why and "0.13" not in why and "limit 0.1" in why
    other = {r["label"]: r["why"] for r in N.quality_facts({**q, "fea": {}}, worst_limit=0.2)}["Worst element"]
    assert "0.13" in other                              # another route keeps its own figure


def test_a_worst_element_under_its_limit_gives_the_reason_in_plain_words():
    # live on dev, 18 Dec: "Not delivered" said no why - the run box now says how many elements are under the limit
    q = {"cells": 664428, "min_sicn": 0.00976, "fea": {"made_by": "engineer"},
         "engineer": {"panel": {"worst_shape": 0.00976, "floor": 0.1, "under_floor": 61}}}
    rows = {r["label"]: r["why"] for r in N.quality_facts(q)}
    assert rows["Why"] == "61 elements are under the 0.1 shape limit (worst 0.00976)"
    one = {**q, "engineer": {"panel": {"worst_shape": 0.05, "floor": 0.1, "under_floor": 1}}}
    assert {r["label"]: r["why"] for r in N.quality_facts(one)}["Why"].startswith("1 element is under the 0.1 ")
    rules = {"cells": 900, "min_sicn": 0.05, "elements_under_floor": 7}         # another route: the limit it was given
    assert {r["label"]: r["why"] for r in N.quality_facts(rules, worst_limit=0.1)}["Why"].startswith("7 elements are")
    met = {**q, "engineer": {"panel": {"worst_shape": 0.3, "floor": 0.1, "under_floor": 0}}}
    assert "Why" not in {r["label"] for r in N.quality_facts(met)}              # no reason when the limit is met
