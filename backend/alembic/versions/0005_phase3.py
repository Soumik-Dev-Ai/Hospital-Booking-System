"""Worklist indexes, delivery leases and replayable intake."""

from alembic import op
import sqlalchemy as sa

revision = "0005_phase3"
down_revision = "0004_phase1_scheduling"
branch_labels = depends_on = None

INDEXES = [
    ("appointments", ["doctor_id", "scheduled_at", "id"]),
    ("appointments", ["patient_id", "scheduled_at", "id"]),
    ("appointments", ["updated_at", "id"]),
    ("patient_checklist_items", ["checklist_id"]),
    ("patient_checklists", ["appointment_id"]),
    ("patient_checklists", ["patient_id"]),
    ("service_records", ["patient_id", "created_at", "id"]),
    ("service_records", ["appointment_id"]),
    ("booking_actions", ["completed_at", "available_at"]),
]


def upgrade():
    for table, fields in INDEXES:
        op.create_index("ix_" + table + "_" + "_".join(fields), table, fields, if_not_exists=True)
    op.add_column(
        "booking_actions",
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "intake_jobs",
        sa.Column("message_id", sa.String(255), primary_key=True),
        sa.Column("appointment_id", sa.UUID(), sa.ForeignKey("appointments.id"), nullable=False),
        sa.Column("body", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease", sa.UUID()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_intake_jobs_due", "intake_jobs", ["completed_at", "available_at"])
    op.create_table(
        "job_state",
        sa.Column("name", sa.String(96), primary_key=True),
        sa.Column("stamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details", sa.JSON()),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM intake_jobs WHERE completed_at IS NULL)")):
        raise RuntimeError("Drain or reconcile all intake jobs before downgrade")
    op.drop_table("job_state")
    op.drop_table("intake_jobs")
    op.drop_column("booking_actions", "created_at")
    for table, fields in reversed(INDEXES):
        op.drop_index("ix_" + table + "_" + "_".join(fields), table_name=table)
