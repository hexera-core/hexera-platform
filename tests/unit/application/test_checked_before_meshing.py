# Responsibility: Verify a doubt about the part that the check told the user, and they went on with (CHECK-1, CHECK-3),
# is said once on the run's result as "Checked before meshing: ...", and never when the check raised none.
from __future__ import annotations

import json

from meshpipeline.application import final_result as fr
from meshpipeline.application.final_result import (
    CHECKED_BEFORE,
    FINAL_RESULT_SCHEMA_VERSION,
    FinalResult,
    TerminalStatus,
    render_message,
)
from meshpipeline.application.geometry_confirmation import check_said, confirmed_check_said
from meshpipeline.application.terminal_finalize import TerminalAssembly, build_terminal_result
from meshpipeline.persistence.models import FailedReason, JobStatus

DOUBT = ("You called it a reducer, but both ends are 96 mm across, so this file has no change of size. It will be "
         "meshed as it is; upload the reducer if that is the part you meant.")
FITTING = ("The flow region has no straight pipe before or after the fitting; add pipe lengths in CAD if you want the "
           "fitting's own loss.")
DELIVERED = {"engine": "snappy", "purpose": "internal_cfd", "required_ready": True, "executor_success": True,
             "mesh_size": {"cells": 412_000, "noun": "cells", "machine": "the standard machine"}}


def _fr(status=TerminalStatus.succeeded, **kw) -> FinalResult:
    return FinalResult(schema_version=FINAL_RESULT_SCHEMA_VERSION, job_id="j", owner_id="o", status=status, **kw)


def test_a_doubt_the_user_went_on_with_is_one_line_on_the_result():
    text = render_message(fr.with_check_said(_fr(**DELIVERED), [DOUBT, FITTING]))
    lines = [x for x in text.splitlines() if x.startswith(CHECKED_BEFORE)]
    assert lines == [f"Checked before meshing: {DOUBT} {FITTING}"]


def test_no_doubt_no_line():
    assert CHECKED_BEFORE not in render_message(_fr(**DELIVERED))
    assert CHECKED_BEFORE not in render_message(fr.with_check_said(_fr(**DELIVERED), ["", "  "]))


def test_a_failed_run_says_it_and_a_cancelled_one_does_not():
    failed = fr.with_check_said(_fr(TerminalStatus.failed, engine="snappy", purpose="internal_cfd"), [DOUBT])
    assert f"{CHECKED_BEFORE} {DOUBT}" in render_message(failed)
    cancelled = fr.with_check_said(_fr(TerminalStatus.cancelled, purpose="internal_cfd"), [DOUBT])
    assert CHECKED_BEFORE not in render_message(cancelled)


def test_the_line_survives_the_stored_record_and_an_older_record_reads_none():
    run = fr.with_check_said(_fr(**DELIVERED), [DOUBT])
    again = FinalResult.from_dict(json.loads(json.dumps(run.to_dict())))
    assert again.check_said == [DOUBT] and render_message(again) == render_message(run)
    older = run.to_dict()
    older.pop("check_said")
    assert FinalResult.from_dict(older).check_said == []


def test_the_run_reads_what_the_confirmation_kept(monkeypatch):
    # the declaration's own sentence, as the stage stores it in confirmed.json
    from types import SimpleNamespace

    body = SimpleNamespace(flow="internal")
    stored = {"check_said": check_said(body, {"part_doubt": DOUBT, "fitting_note": FITTING})}

    class _Store:
        def get_bytes(self, *, object_key):
            assert object_key.endswith("confirmed.json")
            return json.dumps(stored).encode()

    import meshpipeline.contracts.object_storage as store_mod
    monkeypatch.setattr(store_mod, "get_object_store", lambda: _Store())
    assert confirmed_check_said("11111111-2222-3333-4444-555555555555") == [DOUBT, FITTING]
    stored["check_said"] = ""
    assert confirmed_check_said("11111111-2222-3333-4444-555555555555") == []
    assert confirmed_check_said("") == []

    class _Down:
        def get_bytes(self, *, object_key):
            raise OSError("store down")

    monkeypatch.setattr(store_mod, "get_object_store", lambda: _Down())
    assert confirmed_check_said("11111111-2222-3333-4444-555555555555") == []


def test_the_terminal_result_carries_it_to_the_closing():
    asm = TerminalAssembly(job_id="j", owner_id="o", status=JobStatus.failed, failed_reason=FailedReason.unhandled,
                           engine="snappy", purpose="internal_cfd", check_said=[DOUBT])
    out = build_terminal_result(asm, delivered_types=[])
    assert out.result.check_said == [DOUBT]
    assert f"{CHECKED_BEFORE} {DOUBT}" in out.closing_message
