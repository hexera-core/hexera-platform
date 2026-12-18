# Responsibility: THE VERSION RECORD (workspace package 06, spec F11 data): one row per version - a build saved under a
#   name and a major.minor number with its note, key numbers, settings, the build's facts as tagged, its bundle (the
#   files copied to versions/{id}/ in the bucket) and its family role - with a soft delete; and one row per proposal
#   (a version card, a family card, or the version offered when a study ended) so nothing is tagged without Proceed.
# Boundaries: two new tables and their indexes. No existing row or table is touched. Order-safe for the image before
#   it, which never reads these tables.

# Revision ID: 0030_mesh_versions
# Revises: 0029_studies
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0030_mesh_versions"
down_revision = "0029_studies"
branch_labels = None
depends_on = None

VERSIONS = "mesh_versions"
PROPOSALS = "version_proposals"
#: Must equal application/version_service.PROPOSAL_KINDS and PROPOSAL_STATES.
KINDS = ("version", "family", "offer")
STATES = ("proposed", "made", "pending", "offered", "skipped", "started", "done")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.create_table(
        VERSIONS,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("major", sa.Integer(), nullable=False),
        sa.Column("minor", sa.Integer(), nullable=False),
        # the ledger's build id and the build's number on its part (part_builds, revision 0028)
        sa.Column("build_id", sa.String(64), nullable=True),
        sa.Column("build_number", sa.Integer(), nullable=False),
        sa.Column("follows_id", sa.String(64), sa.ForeignKey(f"{VERSIONS}.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        # the archive the download link serves; the copied files sit beside it under versions/{id}/files/
        sa.Column("bundle_key", sa.String(1024), nullable=True),
        sa.Column("bundle", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("key_numbers", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("settings", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("facts", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("family", postgresql.JSONB(), nullable=True),
        sa.Column("study_id", sa.String(64), nullable=True),
        sa.Column("proposal_id", sa.String(64), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("major >= 0 AND minor >= 0", name="ck_mesh_versions_number"),
    )
    op.create_index("ix_mesh_versions_session", VERSIONS, ["session_id", "created_at"])
    op.create_table(
        PROPOSALS,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("study_id", sa.String(64), nullable=True),
        sa.Column("build_number", sa.Integer(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("version_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("kind", KINDS), name="ck_version_proposals_kind"),
        sa.CheckConstraint(_in("status", STATES), name="ck_version_proposals_status"),
    )
    op.create_index("ix_version_proposals_session", PROPOSALS, ["session_id", "kind", "status"])
    op.create_index("ix_version_proposals_study", PROPOSALS, ["study_id"])


def downgrade() -> None:
    op.drop_index("ix_version_proposals_study", table_name=PROPOSALS)
    op.drop_index("ix_version_proposals_session", table_name=PROPOSALS)
    op.drop_table(PROPOSALS)
    op.drop_index("ix_mesh_versions_session", table_name=VERSIONS)
    op.drop_table(VERSIONS)
