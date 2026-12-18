# Responsibility: THE STUDY RECORD (workspace package 04, spec F10 data): one row per study - its name, kind, aim, limits,
#   what varies, worker mode, plan, build budget, estimate, best build and status - and one row per round, with the
#   lead's why and every worker of the round (its build number, brief and state), shaped as Study and Round in the
#   contract (contracts/workspace, 8.4).
# Boundaries: two new tables and their indexes. No existing row or table is touched; each study point is a normal build
#             (part_builds.study_id, revision 0028). Order-safe for the image before it, which never reads these tables.

# Revision ID: 0029_studies
# Revises: 0028_part_builds
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0029_studies"
down_revision = "0028_part_builds"
branch_labels = None
depends_on = None

STUDIES = "studies"
ROUNDS = "study_rounds"
#: Must equal settings/study.STUDY_KINDS and contracts/workspace.StudyKind.
KINDS = ("study", "family", "region_swarm")
#: Must equal application/study_store.STATUSES and contracts/workspace.StudyStatus.
STATUSES = ("waiting_proceed", "running", "ended", "stopped")
#: Must equal settings/study.WORKER_MODES and contracts/workspace.WorkerMode.
MODES = ("as_set", "fix", "free")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.create_table(
        STUDIES,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(256), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="study"),
        sa.Column("name", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="waiting_proceed"),
        sa.Column("aim", postgresql.JSONB(), nullable=True),
        sa.Column("limits", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("vary", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("worker_mode", sa.String(8), nullable=False),
        sa.Column("plan", sa.Text(), nullable=False, server_default=""),
        sa.Column("budget_builds", sa.Integer(), nullable=False),
        sa.Column("used_builds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimate", postgresql.JSONB(), nullable=True),
        sa.Column("card_numbers", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("best", postgresql.JSONB(), nullable=True),
        # the cells the user typed, when they did: the only way past CELL_BUILD_WITHOUT_ASKING
        sa.Column("user_cells", sa.BigInteger(), nullable=True),
        sa.Column("ended_hook", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("kind", KINDS), name="ck_studies_kind"),
        sa.CheckConstraint(_in("status", STATUSES), name="ck_studies_status"),
        sa.CheckConstraint(_in("worker_mode", MODES), name="ck_studies_worker_mode"),
        sa.CheckConstraint("budget_builds >= 0 AND used_builds >= 0 AND used_builds <= budget_builds",
                           name="ck_studies_budget"),
    )
    op.create_index("ix_studies_session", STUDIES, ["session_id"])
    op.create_index("ix_studies_owner", STUDIES, ["owner_id"])
    op.create_index("ix_studies_status", STUDIES, ["status"])
    op.create_table(
        ROUNDS,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("study_id", sa.String(64), sa.ForeignKey("studies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("why", sa.Text(), nullable=False, server_default=""),
        # each worker: {build, state, doing, step, of, status, numbers, since, brief, queued_at, beat, reason}
        sa.Column("workers", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("done_hook", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("study_id", "n", name="uq_study_rounds_study_n"),
        sa.CheckConstraint("n >= 1", name="ck_study_rounds_n"),
    )


def downgrade() -> None:
    op.drop_table(ROUNDS)
    op.drop_index("ix_studies_status", table_name=STUDIES)
    op.drop_index("ix_studies_owner", table_name=STUDIES)
    op.drop_index("ix_studies_session", table_name=STUDIES)
    op.drop_table(STUDIES)
