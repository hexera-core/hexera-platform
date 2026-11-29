# Responsibility: Verify CFDREQ-38: the wall-function coarsening of an internal flow's bore cells (CFDREQ-18) never leaves an opening sealed.
# Boundaries: engines/snappy/drivers.openings_keep_cells and the records it reads beside the case; nothing native runs.
from __future__ import annotations

import json

from meshpipeline.engines.gate_facts import GATE_FACTS_FILE
from meshpipeline.engines.snappy import drivers as D


def test_the_coarsening_stands_where_the_gap_plan_holds_the_passage(tmp_path):
    # the passage was read (the gap plan refines its narrow spots) and no opening has been lost: CFDREQ-18 as before
    assert D.openings_keep_cells(tmp_path, planned=24, coarser=13, passage_read=True, bore_D=0.0317) == (13, "")
    # ...and nothing to hold back when CFDREQ-18 did not lower the cells
    assert D.openings_keep_cells(tmp_path, planned=24, coarser=24, passage_read=False, bore_D=0.0317) == (24, "")


def test_no_passage_reading_keeps_the_plan_s_cells_across(tmp_path):
    # abc 00136432 (board, 28 Nov): the staged wall's reading was not vouched for by the ports, so no narrow spot was
    # refined, and 13 across a 31.7 mm bore (2.4 mm cells) sealed both ports at castellation on every pass
    n, words = D.openings_keep_cells(tmp_path, planned=24, coarser=13, passage_read=False, bore_D=0.0317)
    assert n == 24
    assert "every opening stays open" in words and "1.3 mm" in words and "not 13" in words
    assert D.OPENINGS_KEEP_RULE == "CFDREQ-38"


def test_an_opening_lost_on_an_earlier_pass_undoes_the_coarsening(tmp_path):
    (tmp_path / ".sealed_ports.json").write_text(json.dumps(["outlet"]))
    n, words = D.openings_keep_cells(tmp_path, planned=24, coarser=13, passage_read=True, bore_D=0.0317)
    assert n == 24 and "outlet came out closed" in words


def test_an_opening_the_manifest_gate_named_undoes_it_on_the_next_attempt(tmp_path):
    (tmp_path / GATE_FACTS_FILE).write_text(json.dumps({"gate": "manifest_valid", "facts": {"patches": ["inlet"]}}))
    n, words = D.openings_keep_cells(tmp_path, planned=20, coarser=13, passage_read=True, bore_D=0.02)
    assert n == 20 and "inlet" in words
