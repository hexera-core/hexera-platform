# Responsibility: Bring a database that took 0026_simplified_cad before main's 0026 up to what main's 0026_review_item_change_origin builds.
# Boundaries: rewrites one CHECK constraint on repair_review_items to main's final list, exactly as main's 0026 does; a
#             database that came through main's 0026 ends with the same constraint. No data changes; the downgrade is
#             empty because main's 0026 owns the constraint.
#
# WHY THIS EXISTS. 0026_simplified_cad was written behind 0025_repair_bypass_reconcile, and a database (the raymond
# environment) ran it there. Main then landed 0026_review_item_change_origin behind 0025. The merged chain puts main's
# 0026 first and ours after it, keeping our id, so an already-migrated database is still at a known revision:
# 0026_simplified_cad. Alembic counts main's 0026 as an ancestor of that revision and will never run it there, so its
# constraint would still refuse the 'change_review' origin. This revision does that work instead - the precedent is
# 0025_repair_bypass_reconcile.

# Revision ID: 0027_review_origin_reconcile
# Revises: 0026_simplified_cad
from __future__ import annotations

from alembic import op

revision = "0027_review_origin_reconcile"
down_revision = "0026_simplified_cad"
branch_labels = None
depends_on = None

_NAME = "ck_repair_review_items_origin"
_TABLE = "repair_review_items"
#: Must equal 0026_review_item_change_origin.ORIGINS (and persistence.models.REVIEW_ITEM_ORIGINS).
ORIGINS = ("triage", "stall", "refusal", "survivor", "change_review")


def _check(origins: tuple[str, ...]) -> str:
    return "origin IN (" + ", ".join(f"'{o}'" for o in origins) + ")"


def upgrade() -> None:
    # main's 0026 body: on a database that came through it, the same constraint written again
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(_NAME, _TABLE, _check(ORIGINS))


def downgrade() -> None:
    # main's 0026 owns the constraint; going back past this revision leaves it as main's 0026 left it
    pass
