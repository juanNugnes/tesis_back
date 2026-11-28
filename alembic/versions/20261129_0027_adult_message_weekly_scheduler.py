"""Add durable weekly adult-message scheduler runs."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261129_0027"
down_revision = "20261128_0026"
branch_labels = None
depends_on = None


schedule_mode = sa.Enum(
    "SHADOW",
    "REAL",
    name="adult_message_schedule_mode",
)
schedule_status = sa.Enum(
    "PENDING",
    "PROCESSING",
    "READY",
    "BLOCKED",
    "COMPLETED",
    "TECHNICAL_ERROR",
    "MANUAL_REVIEW",
    name="adult_message_schedule_status",
)


def upgrade():
    op.create_table(
        "adult_message_schedule_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "profile_id",
            sa.Uuid(),
            sa.ForeignKey("profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "device_id",
            sa.Uuid(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("series_id", sa.String(128), nullable=False),
        sa.Column("time_zone", sa.String(128), nullable=False),
        sa.Column("measurement_version", sa.String(100), nullable=False),
        sa.Column("evaluation_date", sa.Date(), nullable=False),
        sa.Column("discovered_local_date", sa.Date(), nullable=False),
        sa.Column("recovery_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mode", schedule_mode, nullable=False),
        sa.Column("status", schedule_status, nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retryable", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "diagnostic",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "blocker_codes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "evaluation_job_id",
            sa.Uuid(),
            sa.ForeignKey("adult_message_evaluation_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_error_code", sa.String(100), nullable=True),
        sa.Column("last_error_message", sa.String(500), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "profile_id",
            "series_id",
            "evaluation_date",
            "mode",
            name="uq_adult_message_schedule_run_identity",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="ck_adult_message_schedule_runs_attempts_non_negative",
        ),
    )
    for column in (
        "profile_id",
        "device_id",
        "series_id",
        "evaluation_date",
        "status",
        "evaluation_job_id",
    ):
        op.create_index(
            f"ix_adult_message_schedule_runs_{column}",
            "adult_message_schedule_runs",
            [column],
        )
    op.create_index(
        "ix_adult_message_schedule_runs_claim",
        "adult_message_schedule_runs",
        ["status", "next_attempt_at", "recovery_until"],
    )
    op.create_index(
        "ix_adult_message_schedule_runs_lease",
        "adult_message_schedule_runs",
        ["lease_expires_at"],
    )


def downgrade():
    op.drop_index(
        "ix_adult_message_schedule_runs_lease",
        table_name="adult_message_schedule_runs",
    )
    op.drop_index(
        "ix_adult_message_schedule_runs_claim",
        table_name="adult_message_schedule_runs",
    )
    for column in reversed(
        (
            "profile_id",
            "device_id",
            "series_id",
            "evaluation_date",
            "status",
            "evaluation_job_id",
        )
    ):
        op.drop_index(
            f"ix_adult_message_schedule_runs_{column}",
            table_name="adult_message_schedule_runs",
        )
    op.drop_table("adult_message_schedule_runs")
    schedule_status.drop(op.get_bind(), checkfirst=True)
    schedule_mode.drop(op.get_bind(), checkfirst=True)
