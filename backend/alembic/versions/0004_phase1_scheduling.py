"""Phase 1 appointment integrity and delivery journal (PostgreSQL)."""
import sqlalchemy as sa
from alembic import op

revision = "0004_phase1_scheduling"
down_revision = "0003_fk_indexes"
branch_labels = depends_on = None

ACTIVE = "status NOT IN ('AUTO_CANCELLED','CANCELLED_BY_PATIENT','CANCELLED_BY_STAFF')"


def upgrade():
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE appointmentstatus ADD VALUE IF NOT EXISTS 'CANCELLED_BY_STAFF'")
    op.add_column("appointments", sa.Column("ends_at", sa.DateTime(timezone=True)))
    op.add_column("appointments", sa.Column("request_id", sa.UUID()))
    op.add_column("appointments", sa.Column("booking_signature", sa.String(255)))
    op.add_column("appointments", sa.Column("intake_state", sa.String(32), nullable=False, server_default="pending"))
    for table in ("clinical_services", "appointments"):
        op.add_column(table, sa.Column("resource_key", sa.String(96)))
    op.create_index("ix_appointments_resource_key", "appointments", ["resource_key"])
    op.add_column("patient_checklists", sa.Column("relative_deadline", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("""
        UPDATE patient_checklists c SET relative_deadline = true FROM appointments a
        WHERE c.appointment_id = a.id AND c.title = 'Pre-Visit Clinical Intake'
          AND c.due_date = a.scheduled_at - interval '24 hours'
    """)
    op.execute("""
        UPDATE appointments a SET
          intake_state = CASE WHEN status = 'COMPLIANT' THEN 'complete'
                              WHEN status = 'NEEDS_MANUAL_REVIEW' THEN 'review' ELSE 'pending' END,
          ends_at = scheduled_at + COALESCE(
              (SELECT end_time - start_time FROM time_slots WHERE id = a.time_slot_id),
              (SELECT substring(duration from '^[0-9]+')::integer * interval '1 minute'
               FROM clinical_services WHERE id = a.clinical_service_id AND duration ~ '^[0-9]+ min'),
              interval '45 minutes'),
          resource_key = CASE WHEN clinical_service_id IS NOT NULL THEN 'service:' || clinical_service_id END
    """)
    op.create_unique_constraint("uq_patient_booking_request", "appointments", ["patient_id", "request_id"])
    op.drop_index("uq_appointment_doctor_slot", table_name="appointments", if_exists=True)
    op.create_index("uq_appointment_doctor_slot", "appointments", ["doctor_id", "scheduled_at"],
                    unique=True, postgresql_where=sa.text(ACTIVE), if_not_exists=True)
    # Existing overlaps require human reconciliation. Never silently cancel one to make DDL pass.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    for column in ("doctor_id", "patient_id", "resource_key"):
        op.execute(f"""ALTER TABLE appointments ADD CONSTRAINT no_overlap_{column}
            EXCLUDE USING gist ({column} WITH =, tstzrange(scheduled_at, ends_at, '[)') WITH &&)
            WHERE ({ACTIVE} AND {column} IS NOT NULL AND ends_at IS NOT NULL)""")
    op.create_table(
        "booking_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("appointment_id", sa.UUID(), sa.ForeignKey("appointments.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_booking_actions_appointment_id", "booking_actions", ["appointment_id"])


def downgrade():
    op.drop_table("booking_actions")
    for column in ("doctor_id", "patient_id", "resource_key"):
        op.execute(f"ALTER TABLE appointments DROP CONSTRAINT no_overlap_{column}")
    op.execute("UPDATE appointments SET status='AUTO_CANCELLED' WHERE status='CANCELLED_BY_STAFF'")
    op.drop_index("uq_appointment_doctor_slot", table_name="appointments")
    op.create_index("uq_appointment_doctor_slot", "appointments", ["doctor_id", "scheduled_at"],
                    unique=True, postgresql_where=sa.text("status NOT IN ('AUTO_CANCELLED','CANCELLED_BY_PATIENT')"))
    op.drop_constraint("uq_patient_booking_request", "appointments", type_="unique")
    op.drop_column("patient_checklists", "relative_deadline")
    op.drop_column("clinical_services", "resource_key")
    for name in ("ends_at", "request_id", "booking_signature", "intake_state", "resource_key"):
        op.drop_column("appointments", name)
