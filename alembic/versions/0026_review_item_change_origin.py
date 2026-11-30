# Responsibility: Let a review item carry the origin 'change_review' - a repair change that waits for a person.
# Boundaries: rewrites one CHECK constraint on repair_review_items; no data changes. The downgrade puts the old
#             list back and fails, as it should, while any 'change_review' item is still stored.
#
# WHY THIS EXISTS. The CRS v5 repair parks a change past the auto-accept threshold for review with items
# whose origin is pipeline/repair_result.REVIEW_ORIGIN ('change_review'). The constraint 0015 wrote only
# knew the v3 origins, so every such park was refused by the database. terminal_finalize writes the park
# in a savepoint and falls back to a plain failure when it cannot, so the job ended FAILED, its message
# said "Download the repaired STEP" for a file that was never kept, and no review screen opened (found
# on repair-only runs of 0057_00578564 once #558 sent every change over 0.1 mm to review).

# Revision ID: 0026_review_item_change_origin
# Revises: 0025_repair_bypass_reconcile
from __future__ import annotations

from alembic import op

revision = "0026_review_item_change_origin"
down_revision = "0025_repair_bypass_reconcile"
branch_labels = None
depends_on = None

_NAME = "ck_repair_review_items_origin"
_TABLE = "repair_review_items"
#: Must equal persistence.models.REVIEW_ITEM_ORIGINS.
ORIGINS = ("triage", "stall", "refusal", "survivor", "change_review")
_BEFORE = ("triage", "stall", "refusal", "survivor")


def _check(origins: tuple[str, ...]) -> str:
    return "origin IN (" + ", ".join(f"'{o}'" for o in origins) + ")"


def upgrade() -> None:
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(_NAME, _TABLE, _check(ORIGINS))


def downgrade() -> None:
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(_NAME, _TABLE, _check(_BEFORE))
