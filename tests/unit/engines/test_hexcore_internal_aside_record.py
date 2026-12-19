"""INT-tmp7: an internal step-aside is the run's reason (never the empty case's "polyMesh is incomplete"), and its
sentence never promises another mesher (nothing meshes after Opus)."""
from __future__ import annotations

from meshpipeline.contracts.failure_cause import FailureCause
from meshpipeline.engines.bodyfit import fluid_solid as FS
from meshpipeline.engines.bodyfit import internal as I
from meshpipeline.engines.preflight import read_refusal

WHY = "inlet does not reach outlet: the inside of your part is 2 separate spaces (inlet; outlet)"


def test_the_step_aside_is_written_as_the_runs_refusal_with_its_own_words(tmp_path):
    words = f"{FS.ASIDE_LEAD}{WHY}. {FS.ASIDE_TAIL}"
    I.write_aside_record(tmp_path, "two_fluids", words)
    r = read_refusal(tmp_path)
    assert r is not None and r.cause == FailureCause.NOT_BUILT.value
    assert r.builder_text.endswith(words)
    assert r.facts["stepped_aside"] and r.facts["deterministic"] and r.facts["meshers_started"] == 0
    assert r.facts["reason"] == WHY and r.facts["code"] == "two_fluids"


def test_a_stop_on_the_engineers_route_never_promises_another_mesher():
    words = f"{FS.ASIDE_LEAD}{WHY}. {FS.ASIDE_TAIL}"
    said = I.plain_stop_words(words)
    assert FS.ASIDE_LEAD not in said and "standard mesher" not in said and FS.PINNED_TAIL not in said
    assert WHY[1:] in said and said.endswith("Nothing was meshed.")
    wrap = f"{FS.ASIDE_LEAD}{WHY}. The standard mesher tries the part as it was staged."
    assert I.plain_stop_words(wrap) == f"{WHY[:1].upper()}{WHY[1:]}. Nothing was meshed."
