# Responsibility: Verify a build's check list (application/build_checks): each value is the build's own measured
#   number, a missing measure is "not measured" (never passed), Opus's list is cleaned with plain reasons, and a build's
#   list is written into the ledger.
from __future__ import annotations

import pytest

from meshpipeline.application import build_checks as BC


def test_keep_cells_under_two_million_on_a_three_million_build_fails_the_cells_check():
    got = BC.evaluate([{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000}], {"cells": 3_000_000})
    assert got == [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2_000_000, "value": 3_000_000,
                    "result": "failed", "measure": None}]


def test_a_measure_not_taken_is_not_measured_never_passed():
    specs = [{"field": "y_plus_est_max", "op": "<=", "limit": 1.0},
             {"field": "cad_gap_max_mm", "op": "<=", "limit": 0.05}]
    got = BC.evaluate(specs, {"cad_gap_max_mm": None, "y_plus_est_max": "high"})
    assert [c["result"] for c in got] == ["not_measured", "not_measured"]
    assert [c["value"] for c in got] == [None, None]
    assert got[0]["name"] == "Highest y+ estimate" and got[0]["measure"] == "y_plus_est"
    assert got[1]["measure"] == "cad_gap_mm"


@pytest.mark.parametrize("op,value,result", [("<=", 1.0, "passed"), ("<", 1.0, "failed"), (">=", 1.0, "passed"),
                                             (">", 1.0, "failed"), ("==", 1.0, "passed"), ("<=", 1.0000001, "failed"),
                                             (">=", 0.97, "failed")])
def test_a_value_at_its_limit_is_inside_it(op, value, result):
    assert BC.evaluate([{"field": "worst_shape", "op": op, "limit": 1.0}], {"worst_shape": value})[0]["result"] == result


def test_every_value_is_the_builds_own_number():
    facts = {"cells": 3_400_000, "worst_shape": 0.23, "layer_cover_pct": 97.2, "cad_gap_max_mm": 0.03}
    specs = [{"field": k, "op": ">=", "limit": 0} for k in facts]
    for c in BC.evaluate(specs, facts):
        assert c["value"] == facts[c["field"]]


def test_opus_list_is_cleaned_with_plain_reasons():
    kept, said = BC.clean_specs([{"field": "cells", "op": "<=", "limit": 2e6},
                                 {"field": "magic", "op": "<=", "limit": 1},
                                 {"field": "cells", "op": "~", "limit": 1},
                                 {"field": "growth", "op": "<="},
                                 "nonsense",
                                 {"field": "custom_fact", "op": ">=", "limit": 2, "name": "Mine"}],
                                known=["custom_fact"])
    assert kept == [{"name": "Cells", "field": "cells", "op": "<=", "limit": 2e6, "measure": None},
                    {"name": "Mine", "field": "custom_fact", "op": ">=", "limit": 2.0, "measure": None}]
    assert len(said) == 4
    assert all(isinstance(s, str) and "Traceback" not in s for s in said)


def test_hexeras_defaults_apply_only_to_their_route():
    assert [d["field"] for d in BC.defaults_for("hexcore")] == ["cells"]
    assert BC.defaults_for("gmsh") == []
    assert BC.defaults_for(None) == []
    assert BC.default_facts()[0]["limit"] == 20_000_000


# ------------------------------------------------------------------------------------- written into the ledger ----
class _Ledger:
    """The seam's in-memory ledger (conftest.fake_ledger) as these tests write it: builds by number, the part's check
    list, and each build's checks as they were written."""

    def __init__(self, ledger, sid="s1"):
        self.l, self.sid, self.written = ledger, sid, {}
        put = ledger.set_checks

        def record(session_id, number, checks):
            put(session_id, number, checks)
            self.written[int(number)] = ledger.rows[session_id][int(number)]["checks"]
        ledger.set_checks = record

    @property
    def builds(self):
        return _Rows(self)

    @builds.setter
    def builds(self, rows):
        self.l.rows.pop(self.sid, None)
        self.l.top.pop(self.sid, None)
        _Rows(self).update(rows)

    @property
    def part(self):
        return self.l.part_checks(self.sid)

    @part.setter
    def part(self, checks):
        self.l.set_part_checks(self.sid, checks)

    def put(self, n, row):
        while self.l.top.get(self.sid, 0) < n:       # the numbers between are reserved and left building
            self.l.reserve_build(self.sid, parent=None, study_id=None, round=None, started_by="user",
                                 worker_mode=None, engine=None)
        self.l.finish_build(self.sid, n, **{k: ("" if k == "job_id" and v is None else v)
                                            for k, v in row.items() if k != "number"})


class _Rows(dict):
    def __init__(self, view):
        super().__init__(view.l.rows.get(view.sid) or {})
        self.v = view

    def __setitem__(self, n, row):
        self.v.put(int(n), row)
        super().__setitem__(n, self.v.l.rows[self.v.sid][int(n)])

    def update(self, rows):
        for n, row in dict(rows).items():
            self[n] = row


@pytest.fixture
def ledger(fake_ledger):
    return _Ledger(fake_ledger)


def test_a_builds_list_is_the_parts_own_else_hexeras_defaults(ledger):
    ledger.builds[3] = {"number": 3, "engine": "hexcore", "status": "passed", "facts": {"cells": 21_400_000}}
    got = BC.check_build("s1", 3)
    assert got == ledger.written[3]
    assert got[0]["field"] == "cells" and got[0]["result"] == "failed"
    ledger.part = [{"name": "Cells", "field": "cells", "op": "<=", "limit": 30_000_000}]
    assert BC.check_build("s1", 3)[0]["result"] == "passed"
    assert BC.check_build("s1", 99) is None


def test_recheck_skips_builds_still_building(ledger):
    ledger.builds = {1: {"number": 1, "engine": "gmsh", "status": "passed", "facts": {}},
                     2: {"number": 2, "engine": "gmsh", "status": "building", "facts": {}}}
    assert BC.recheck_part("s1") == 1
    assert set(ledger.written) == {1}


def test_a_broken_ledger_never_raises(ledger, monkeypatch):
    def boom(*_a):
        raise RuntimeError("db down")
    monkeypatch.setattr(ledger.l, "get_build", boom)
    assert BC.check_build("s1", 1) is None


def test_a_study_builds_own_limits_survive_a_change_of_the_parts_list_and_are_judged_again(ledger):
    """04's study limits are checks on the study's builds ("... (study limit)"), not on the part's list: when Opus or the
    user changes the part's list, a re-check keeps them and judges them again on the build's facts."""
    ledger.builds[3] = {"number": 3, "engine": "hexcore", "status": "passed", "study_id": "st1",
                        "facts": {"cells": 1_500_000, "worst_shape": 0.25}}
    study = {"name": "Worst shape (study limit)", "field": "worst_shape", "op": ">=", "limit": 0.3, "value": 0.25,
             "result": "failed", "measure": None}
    ledger.l.set_checks("s1", 3, [{"name": "Cells", "field": "cells", "op": "<=", "limit": 20_000_000,
                                   "value": 1_500_000, "result": "passed", "measure": None}, study])
    ledger.part = [{"name": "Cells", "field": "cells", "op": "<=", "limit": 1_000_000}]
    assert BC.recheck_part("s1") == 1
    rows = {r["name"]: r for r in ledger.written[3]}
    assert rows["Cells"]["limit"] == 1_000_000 and rows["Cells"]["result"] == "failed"
    assert rows["Worst shape (study limit)"]["result"] == "failed" and rows["Worst shape (study limit)"]["limit"] == 0.3
    ledger.l.add_facts("s1", 3, {"worst_shape": 0.35})                      # judged again, never copied
    BC.recheck_part("s1")
    assert {r["name"]: r["result"] for r in ledger.written[3]}["Worst shape (study limit)"] == "passed"
    ledger.part = [{"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.3}]
    BC.recheck_part("s1")                                                   # the part's list checks it now: said once
    assert [r["field"] for r in ledger.written[3]] == ["worst_shape"]
