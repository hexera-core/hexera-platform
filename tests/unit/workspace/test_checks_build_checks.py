# Responsibility: Verify a build's check list (application/build_checks): each value is the build's own measured
#   number, a missing measure is "not measured" (never passed), Opus's list is cleaned with plain reasons, and a build's
#   list is written into the ledger.
from __future__ import annotations

import sys
import types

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
class _Ledger(types.ModuleType):
    def __init__(self):
        super().__init__("meshpipeline.application.build_ledger")
        self.builds: dict[int, dict] = {}
        self.part: list[dict] = []
        self.written: dict[int, list] = {}

    def get_build(self, sid, n):
        return self.builds.get(int(n))

    def list_builds(self, sid, *, study_id=None):
        return list(self.builds.values())

    def set_checks(self, sid, n, checks):
        self.written[int(n)] = [c if isinstance(c, dict) else c.model_dump() for c in checks]

    def part_checks(self, sid):
        return list(self.part)

    def set_part_checks(self, sid, checks):
        self.part = list(checks)


@pytest.fixture
def ledger(monkeypatch):
    fake = _Ledger()
    import meshpipeline.application as app
    monkeypatch.setitem(sys.modules, "meshpipeline.application.build_ledger", fake)
    monkeypatch.setattr(app, "build_ledger", fake, raising=False)
    return fake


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
    monkeypatch.setattr(ledger, "get_build", boom)
    assert BC.check_build("s1", 1) is None
