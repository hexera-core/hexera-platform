# Responsibility: Let an artifact row hold a delivered run's sign-off report (RESULT-tmp5).
# Boundaries: one new label on the artifacttype enum, nothing else touched. Order-safe for the image: the previous
#             image never writes the label, and an unused enum label constrains nothing.

# Revision ID: 0027_signoff_report_artifact
# Revises: 0026_review_item_change_origin
from __future__ import annotations

from alembic import op

revision = "0027_signoff_report_artifact"
down_revision = "0026_review_item_change_origin"
branch_labels = None
depends_on = None

#: Must equal persistence.models.ArtifactType.signoff_report.value, which the unit tier asserts.
_LABEL = "signoff_report"


def upgrade() -> None:
    op.execute(f"ALTER TYPE artifacttype ADD VALUE IF NOT EXISTS '{_LABEL}'")


def downgrade() -> None:
    # The label stays (PostgreSQL cannot drop a label - see revision 0011).
    pass
