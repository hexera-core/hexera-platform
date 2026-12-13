# Responsibility: Verify the served client configuration matches the values the browser falls back to.
from __future__ import annotations

from pathlib import Path

import meshpipeline.settings.policy as polcfg


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meshpipeline.api.v1 import client_config

    app = FastAPI()
    app.include_router(client_config.router, prefix="/api/v1/client-config")
    return TestClient(app)


def test_ui_config_serves_the_config_values(monkeypatch):
    monkeypatch.setattr(polcfg, "VIEWER_GRID_PX", 3.25)
    monkeypatch.setattr(polcfg, "DISPUTE_MAX_FLAGS", 7)
    d = _client().get("/api/v1/client-config").json()
    v = d["viewer"]
    assert v["grid_px"] == 3.25            # env-tunable, no JS edit needed
    assert v["max_flags"] == 7
    assert set(v) == {"grid_px", "fine_fill", "frame_frac",
                      "flag_span_factor", "max_flags"}


def test_client_defaults_match_served_defaults():
    import json
    import re as _re
    src = (Path(__file__).parent.parent.parent.parent / "ui" / "js" / "viewer"
           / "config.js").read_text()
    body = _re.search(r"Object\.freeze\((\{[^}]*\})\)", src)
    assert body, "the viewer no longer declares a frozen fallback object"
    fallback = json.loads(_re.sub(r"(\w+):", r'"\1":', body.group(1)).replace(",\n}", "\n}"))
    assert fallback == {
        "grid_px": polcfg.VIEWER_GRID_PX,
        "fine_fill": polcfg.VIEWER_FINE_FILL,
        "frame_frac": polcfg.VIEWER_FRAME_FRAC,
        "flag_span_factor": polcfg.VIEWER_FLAG_SPAN_FACTOR,
        "max_flags": polcfg.DISPUTE_MAX_FLAGS,
    }


def test_dispute_endpoint_reads_flag_limit_from_config():
    src = (Path(__file__).parent.parent.parent.parent / "src" / "meshpipeline" / "api" / "v1" / "simulation.py").read_text()
    assert "polcfg.DISPUTE_MAX_FLAGS" in src
    assert "> 20:" not in src              # the old hardcoded literal is gone


# A REQUEST DESIGNED TO FAIL. `CAD_REPAIR_REVIEW_ENABLED` defaults to false
# (settings/cad_repair.py), so `repair_review.get_review` answers 409 "Per-defect repair review is
# not enabled" for every run. The console asked anyway, on every finished job, because nothing told
# it the feature was off - leaving "Failed to load resource: the server responded with a status of
# 409 (Conflict)" in the browser console of a DELIVERED, PASSING mesh. Observed opening job
# 3e50f7df in the viewer, 2026-12-13.
#
# The page already fetches this document; publishing the flag here lets it not ask. Advisory, like
# every other key: `repair_review` re-checks the setting itself and refuses either way, so a client
# that ignores this is wrong about the offer and never about the gate.

def test_the_page_is_told_whether_to_ask_for_a_repair_review(monkeypatch):
    import meshpipeline.settings.cad_repair as rcfg

    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", False)
    assert _client().get("/api/v1/client-config").json()["review"] == {"enabled": False}

    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    assert _client().get("/api/v1/client-config").json()["review"] == {"enabled": True}


def test_the_flag_is_the_one_the_route_itself_refuses_on(monkeypatch):
    """THE TWO MUST NOT DRIFT. If the published flag ever stopped being the setting the route
    reads, the console would be told to ask and then refused, which is the state this removed."""
    import pytest
    from fastapi import HTTPException

    import meshpipeline.settings.cad_repair as rcfg
    from meshpipeline.api.v1 import repair_review

    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", False)
    served = _client().get("/api/v1/client-config").json()["review"]["enabled"]
    assert served is False
    # the route's own gate, read through the same module object the route holds
    with pytest.raises(HTTPException) as refused:
        repair_review._require_enabled()
    assert refused.value.status_code == 409 and "not enabled" in refused.value.detail

    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    assert _client().get("/api/v1/client-config").json()["review"]["enabled"] is True
    repair_review._require_enabled()          # no raise: the published flag and the gate agree
