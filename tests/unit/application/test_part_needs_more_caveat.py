# Responsibility: Verify RUN-18's delivery note: a sound mesh whose plan was held under what the part needs (past the
# size built without asking, or the user's own count) is delivered with one plain line - what it needs, roughly how
# long, what is short, what to type - never a failure; a plan that got what it needs carries no note.
# Boundaries: final_result's predicate and its words; the quality record is a plain dict.
from __future__ import annotations

from meshpipeline.application.final_result import (
    FINAL_RESULT_SCHEMA_VERSION,
    PART_NEEDS_MORE,
    FinalResult,
    RunOutcome,
    TerminalStatus,
    part_needs_more_caveat,
    render_message,
)
from meshpipeline.engines import cell_need as CN

WORDS = CN.over_words(44_300_000, 20_000_000, theirs=False,
                      short="the thin parts (down to 1.37 mm thick) got about 1.2 cells across, not the 2 we aim for")


def _q(held: bool) -> dict:
    return {"cell_need": {"rule": CN.RULE, "need": 44_300_000, "limit": 20_000_000, "held": held, "words": WORDS}}


def test_a_held_plan_is_delivered_with_what_the_part_needs_and_what_to_type():
    c = part_needs_more_caveat(RunOutcome(executor_success=True, quality=_q(True)))
    assert c is not None and c["kind"] == PART_NEEDS_MORE and c["needs_cells"] == 44_300_000
    fr = FinalResult(schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id="j", owner_id="o",
                     status=TerminalStatus.succeeded, engine="snappy", purpose="external_cfd",
                     executor_success=True, requirement_caveats=[c])
    text = render_message(fr)
    assert text.startswith("Delivered with a note on its size:")
    assert "A good mesh of this part needs about 44 million cells (roughly 8 hours)" in text
    assert "type a cell count in your notes, for example 45 million" in text


def test_a_plan_that_got_what_it_needs_or_an_unsound_mesh_carries_no_note():
    assert part_needs_more_caveat(RunOutcome(executor_success=True, quality=_q(False))) is None
    assert part_needs_more_caveat(RunOutcome(executor_success=False, quality=_q(True))) is None
    assert part_needs_more_caveat(RunOutcome(executor_success=True, failed_gate="x", quality=_q(True))) is None
    assert part_needs_more_caveat(RunOutcome(executor_success=True, quality={})) is None
