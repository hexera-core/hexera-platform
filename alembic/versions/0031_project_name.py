# Responsibility: THE PROJECT'S OWN NAME: one nullable text column on chat_sessions, set when the user renames the
#   project (the part's conversation) from the top bar. Empty means the project is called after its file.
# Boundaries: one column, added nullable with no default, so no row is rewritten. Order-safe for the image before it,
#   which never reads the column.

# Revision ID: 0031_project_name
# Revises: 0030_mesh_versions
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0031_project_name"
down_revision = "0030_mesh_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_sessions", sa.Column("name", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_sessions", "name")
