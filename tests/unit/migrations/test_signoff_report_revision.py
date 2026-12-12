# Responsibility: Verify the sign-off report revision extends the chain and adds exactly the one enum label the model declares.
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SOURCE = (REPO / "alembic" / "versions" / "0027_signoff_report_artifact.py").read_text()


def _constants() -> dict:
    tree = ast.parse(SOURCE)
    return {n.targets[0].id: n.value.value for n in tree.body
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
            and isinstance(n.value, ast.Constant)}


def test_it_extends_the_chain_rather_than_branching_it():
    values = _constants()
    assert values["revision"] == "0027_signoff_report_artifact"
    assert values["down_revision"] == "0026_review_item_change_origin"
    assert values["branch_labels"] is None


def test_upgrade_adds_one_enum_label_and_touches_no_table():
    up = SOURCE[SOURCE.index("def upgrade"):SOURCE.index("def downgrade")]
    assert up.count("op.execute(") == 1
    assert "ALTER TYPE artifacttype ADD VALUE IF NOT EXISTS" in up
    assert "autocommit_block" not in up
    for unwanted in ("create_table", "add_column", "alter_column", "drop_", "UPDATE "):
        assert unwanted not in up


def test_the_label_matches_the_model():
    from meshpipeline.persistence.models import ArtifactType
    assert _constants()["_LABEL"] == ArtifactType.signoff_report.value


def test_downgrade_keeps_the_label():
    down = SOURCE[SOURCE.index("def downgrade"):]
    assert "op.execute(" not in down
