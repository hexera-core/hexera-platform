# Responsibility: Verify the simplified STEP reaches the customer labelled for what it is - never repaired, never their
# own - that its label matches its revision and is not a required deliverable, that the console lists it, and that the
# terminal path hands it back in its own fenced block, not inside the repair evidence a repair-off run never has.
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from tests.object_store_double import InMemoryObjectStore

from meshpipeline.application.repair_report_delivery import (
    SIMPLIFIED_CAD_LOGICAL_KEY,
    deliver_simplified_cad,
)
from meshpipeline.contracts.object_storage import set_object_store
from meshpipeline.persistence.models import ArtifactType
from meshpipeline.persistence.repositories.artifact_repository import DeliveryOutcome

REPO = Path(__file__).resolve().parents[3]


class _Db:
    async def commit(self):
        return None


def _factory():
    @asynccontextmanager
    async def _f():
        yield _Db()
    return _f


@pytest.fixture
def store():
    s = InMemoryObjectStore()
    set_object_store(s)
    yield s
    set_object_store(None)


@pytest.fixture
def rows(monkeypatch):
    seen: list[dict] = []

    async def _deliver(self, db, **kw):
        seen.append(kw)
        return DeliveryOutcome.created

    monkeypatch.setattr("meshpipeline.persistence.repositories.artifact_repository."
                        "ArtifactRepository.deliver_artifact", _deliver)
    return seen


def test_the_simplified_step_is_delivered_under_its_own_label(tmp_path, store, rows):
    job = str(uuid.uuid4())
    part = tmp_path / "part-simplified.step"
    part.write_bytes(b"ISO-10303-21; a part with two holes filled")
    out = asyncio.run(deliver_simplified_cad(_factory(), job_id=job, local_path=part))
    assert out == "created"
    (row,) = rows
    assert row["artifact_type"] is ArtifactType.simplified_cad
    assert row["logical_key"] == SIMPLIFIED_CAD_LOGICAL_KEY
    assert row["storage_key"].startswith(f"jobs/{job}/simplified-") and row["storage_key"].endswith(".step")
    assert "repaired" not in row["storage_key"] and "returned" not in row["storage_key"]
    assert store.get_bytes(object_key=row["storage_key"]) == b"ISO-10303-21; a part with two holes filled"


def test_the_label_matches_its_revision_and_is_not_required():
    import ast

    from meshpipeline.application import artifact_policy as ap

    source = (REPO / "alembic" / "versions" / "0026_simplified_cad.py").read_text()
    values = {n.targets[0].id: n.value.value for n in ast.parse(source).body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
              and isinstance(n.value, ast.Constant)}
    assert values["_SIMPLIFIED_LABEL"] == ArtifactType.simplified_cad.value
    # behind main's 0026, which runs first; 0027_review_origin_reconcile covers a database that ran this one first
    assert values["down_revision"] == "0026_review_item_change_origin"
    assert not ap.is_required_class("gmsh", ArtifactType.simplified_cad.value)


def test_the_customer_is_shown_it_with_an_honest_name():
    from meshpipeline.api.v1 import simulation
    from meshpipeline.application import delivery_manifest

    assert "simplified_cad" in delivery_manifest._CUSTOMER_VISIBLE
    assert simulation._artifact_label(ArtifactType.simplified_cad, "gmsh", "simplified_cad") == \
        "Simplified geometry (.step)"
    console = (REPO / "apps" / "console" / "src" / "app" / "_components" / "run-files.ts").read_text()
    assert "simplified_cad:" in console


def test_the_terminal_path_hands_it_back_in_its_own_fenced_block():
    import inspect

    import meshpipeline.application.pipeline_run as wt
    body = Path(inspect.getfile(wt)).read_text()
    at = body.index("deliver_simplified_cad(")
    block = body[body.rindex('if _simp_lineage.get("simplified_geometry") and simplified_cad_is_meshed(final_state):', 0, at):at]
    assert "execution_ownership" in block and "lock_ownership_for_commit" in block
    # not inside the repair evidence block: that runs only on a run with a repair report
    repair_block = body.index('if final_state.get("repair_report"):')
    assert body.index("Worker FENCED at repair report registration") < at
    assert repair_block < at
