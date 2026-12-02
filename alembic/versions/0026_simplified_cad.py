# Responsibility: Let an artifact row say it holds the SIMPLIFIED geometry a run meshed (CAD simplification).
# Boundaries: one new label on the artifacttype enum, nothing else touched.

# WHY A NEW LABEL AND NOT `repaired_cad`.
#
# A promoted CAD simplification (pipeline/simplify_promote.py) removes small holes and fillets that
# a local simulation check says barely change the result, and the run meshes that part. The
# customer gets those bytes back beside the mesh, so they can solve the same geometry. Filing them
# under `repaired_cad` would call a deliberately defeatured part "repaired"; `simplified_cad` is
# that file, named for what it is.
#
# NOT REQUIRED. artifact_policy keeps it out of the required classes: most jobs are not simplified,
# and a job without it is not short a deliverable.
#
# Same shape as revisions 0011, 0014 and 0022: ADD VALUE IF NOT EXISTS on the existing type
# (idempotent), no autocommit block, and an empty downgrade because PostgreSQL cannot drop an enum
# label and an unused one constrains nothing.

# BEHIND MAIN'S 0026 (2 Dec). This was written behind 0025 and the raymond environment ran it there; main then landed
# 0026_review_item_change_origin behind 0025. As with 0025_repair_bypass_reconcile, the merged chain puts main's
# revision first and keeps this id, so an already-migrated database is still at a known revision, and
# 0027_review_origin_reconcile does main's 0026 work where Alembic will never run it.

# Revision ID: 0026_simplified_cad
# Revises: 0026_review_item_change_origin
from __future__ import annotations

from alembic import op

revision = "0026_simplified_cad"
down_revision = "0026_review_item_change_origin"
branch_labels = None
depends_on = None

#: Must equal persistence.models.ArtifactType.simplified_cad.value, which the unit tier asserts.
_SIMPLIFIED_LABEL = "simplified_cad"


def upgrade() -> None:
    op.execute(f"ALTER TYPE artifacttype ADD VALUE IF NOT EXISTS '{_SIMPLIFIED_LABEL}'")


def downgrade() -> None:
    # DELIBERATELY EMPTY; see revision 0011 for the reasoning.
    pass
