# Responsibility: THE BUILD LEDGER (workspace A1, spec F3): one row per build the user sees - a first mesh, a rebuild after a
#   send-back or a chat change, a study point - numbered per part (chat session), with its parent build, its study and
#   round, its version label, status, engine, times, and the flat facts, checks, steps, tries and pictures; and each
#   part's check list (what every build of it is checked against).
# Boundaries: two new tables, their indexes, and one expression index on simulation_jobs so a part's jobs are found by
#             the session id their dispatch payload carries (jobs have no session column). No existing row is changed;
#             the backfill is application code (application/build_ledger_db.sync, run on read, and
#             application/build_ledger_backfill), so this revision is order-safe for the image before it.

# Revision ID: 0028_part_builds
# Revises: 0027_signoff_report_artifact
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0028_part_builds"
down_revision = "0027_signoff_report_artifact"
branch_labels = None
depends_on = None

TABLE = "part_builds"
CHECK_LISTS = "part_check_lists"
#: Must equal persistence.models.PART_BUILD_STATUSES and contracts/workspace.BuildStatus.
STATUSES = ("building", "passed", "notes", "not_delivered", "stopped")
#: the expression index that finds a part's jobs
JOBS_BY_SESSION = "ix_simulation_jobs_payload_session"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(256), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("simulation_jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("parent_build_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("part_builds.id", ondelete="SET NULL"), nullable=True),
        sa.Column("study_id", sa.String(64), nullable=True),
        sa.Column("round", sa.Integer(), nullable=True),
        sa.Column("version", sa.String(128), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="building"),
        sa.Column("engine", sa.String(32), nullable=False, server_default=""),
        sa.Column("started_by", sa.String(8), nullable=False, server_default="user"),
        sa.Column("worker_mode", sa.String(8), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("facts", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("checks", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("steps", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("tries", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("pictures", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("final", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("session_id", "number", name="uq_part_builds_session_number"),
        sa.UniqueConstraint("job_id", name="uq_part_builds_job"),
        sa.CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")",
                           name="ck_part_builds_status"),
        sa.CheckConstraint("number >= 1", name="ck_part_builds_number"),
    )
    op.create_index("ix_part_builds_owner", TABLE, ["owner_id"])
    op.create_index("ix_part_builds_organization", TABLE, ["organization_id"])
    op.create_index("ix_part_builds_study", TABLE, ["study_id"])
    op.create_table(
        CHECK_LISTS,
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.String(256), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("checks", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_part_check_lists_owner", CHECK_LISTS, ["owner_id"])
    op.create_index("ix_part_check_lists_organization", CHECK_LISTS, ["organization_id"])
    op.execute(f"CREATE INDEX IF NOT EXISTS {JOBS_BY_SESSION} ON simulation_jobs "
               "((dispatch_payload->>'session_id'))")


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {JOBS_BY_SESSION}")
    op.drop_index("ix_part_check_lists_organization", table_name=CHECK_LISTS)
    op.drop_index("ix_part_check_lists_owner", table_name=CHECK_LISTS)
    op.drop_table(CHECK_LISTS)
    op.drop_index("ix_part_builds_study", table_name=TABLE)
    op.drop_index("ix_part_builds_organization", table_name=TABLE)
    op.drop_index("ix_part_builds_owner", table_name=TABLE)
    op.drop_table(TABLE)
