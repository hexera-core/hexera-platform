# Responsibility: Verify the merged chain keeps 0026_simplified_cad's applied id behind main's 0026, and that 0027 writes main's 0026 constraint where Alembic will not run it.
# Boundaries: runs the revision bodies against a recording double; the real upgrade is the deploy's migration job.
from __future__ import annotations

import importlib.util
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"


def _load(revision: str):
    spec = importlib.util.spec_from_file_location(f"_rev_{revision}", VERSIONS / f"{revision}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Op:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def drop_constraint(self, name, table, type_=None):
        self.calls.append(("drop", name, table, type_))

    def create_check_constraint(self, name, table, condition):
        self.calls.append(("create", name, table, condition))


def test_the_chain_keeps_our_applied_id_behind_mains_0026():
    chain = {m.revision: m.down_revision for m in map(_load, (
        "0026_review_item_change_origin", "0026_simplified_cad", "0027_review_origin_reconcile"))}
    assert chain == {
        "0026_review_item_change_origin": "0025_repair_bypass_reconcile",
        "0026_simplified_cad": "0026_review_item_change_origin",
        "0027_review_origin_reconcile": "0026_simplified_cad",
    }


def test_the_reconcile_writes_exactly_what_mains_0026_writes(monkeypatch):
    main, ours = _load("0026_review_item_change_origin"), _load("0027_review_origin_reconcile")
    assert ours.ORIGINS == main.ORIGINS
    got, want = _Op(), _Op()
    monkeypatch.setattr(ours, "op", got)
    monkeypatch.setattr(main, "op", want)
    ours.upgrade()
    main.upgrade()
    assert got.calls == want.calls


def test_the_origins_are_the_models():
    from meshpipeline.persistence.models import REVIEW_ITEM_ORIGINS

    assert tuple(_load("0027_review_origin_reconcile").ORIGINS) == tuple(REVIEW_ITEM_ORIGINS)


def test_the_downgrade_leaves_mains_constraint_alone(monkeypatch):
    ours = _load("0027_review_origin_reconcile")
    op = _Op()
    monkeypatch.setattr(ours, "op", op)
    ours.downgrade()
    assert op.calls == []
