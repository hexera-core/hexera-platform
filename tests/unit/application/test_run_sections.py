# Responsibility: Verify the read of a run's last checkpoint behind a cancel's sections (application/run_sections): its thread, its bound, and that a store that is down, slow or empty is no state and never an error.
# Boundaries: the store is faked; the sections' own words are proven with their pipeline modules.
from __future__ import annotations

import asyncio

from meshpipeline.application import run_sections as R
from meshpipeline.contracts.pipeline_state import STATE_SCHEMA_VERSION


async def test_the_state_read_is_the_thread_the_run_writes(monkeypatch):
    seen: list = []

    async def read(thread):
        seen.append(thread)
        return {"simplify_requested": True}
    monkeypatch.setattr(R, "_read", read)
    assert await R.last_state("job-1", 3) == {"simplify_requested": True}
    assert seen == [f"job-1:s{STATE_SCHEMA_VERSION}:g3"]


async def test_a_store_that_is_down_or_slow_is_no_state_and_never_an_error(monkeypatch):
    async def down(_thread):
        raise ConnectionError("no database")
    monkeypatch.setattr(R, "_read", down)
    assert await R.last_state("job-1", 1) == {}

    async def slow(_thread):
        await asyncio.sleep(60)
    monkeypatch.setattr(R, "_read", slow)
    monkeypatch.setattr(R, "READ_S", 0.01)
    assert await R.last_state("job-1", 1) == {}


def test_no_state_says_nothing_of_the_run():
    assert R.cancelled_sections({}) == ({}, {}) and R.cancelled_sections(None) == ({}, {})


def test_a_cancelled_repair_no_longer_waits_for_a_review():
    # the cancel closed its park: nothing is left for a person to decide
    state = {"repair_attempt": {"outcome": "x", "result": {"needs_review": True, "waiting_for_review": True}}}
    assert R.repair_section(state)["waiting_for_review"] is True
    repair, _ = R.cancelled_sections(state)
    assert repair["ran"] is True and repair["needs_review"] is False and repair["waiting_for_review"] is False
