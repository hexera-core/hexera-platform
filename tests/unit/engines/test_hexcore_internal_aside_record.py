"""INT-tmp7: an internal step-aside is the run's reason (never the empty case's "polyMesh is incomplete"), and its
sentence never promises another mesher when the user named the hex core."""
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


def test_a_named_hex_core_never_promises_the_standard_mesher():
    words = f"{FS.ASIDE_LEAD}{WHY}. {FS.ASIDE_TAIL}"
    said = I.aside_said(words, {"engine_source": "user_direct"})
    assert FS.ASIDE_TAIL not in said and said.endswith(FS.PINNED_TAIL) and WHY in said
    assert I.aside_said(words, {"engine_source": "system"}) == words
    wrap = f"{FS.ASIDE_LEAD}{WHY}. The standard mesher tries the part as it was staged."
    assert I.aside_said(wrap, {"engine_source": "user_direct"}).endswith(f"{WHY}. {FS.PINNED_TAIL}")
