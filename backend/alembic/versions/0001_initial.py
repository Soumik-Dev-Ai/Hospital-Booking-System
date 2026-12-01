"""initial schema — ref_code, encrypted PHI columns, sheet_url, multi-doctor addendum

Revision ID: 0001_initial
Revises:
Create Date: 2026-08-03
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB, ENUM

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


appointment_status = ENUM(
    "PENDING_INTAKE", "COMPLIANT", "WARNED", "AUTO_CANCELLED",
    "MANUALLY_OVERRIDDEN", "CANCELLED_BY_PATIENT", "NEEDS_MANUAL_REVIEW", "COMPLETED",
    name="appointmentstatus",
)
actor_type = ENUM("SYSTEM", "DOCTOR", "PATIENT", "ADMIN", name="actortype")
staff_role = ENUM("DOCTOR", "ADMIN", name="staffrole")
prescription_status = ENUM("ACTIVE", "DISCONTINUED", "COMPLETED", name="prescriptionstatus")
magic_token_state = ENUM("PENDING", "USED", "EXPIRED", name="magictokenstate")


def upgrade() -> None:
    op.create_table(
        "patients",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(50), nullable=True),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("medical_history", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_patients_email", "patients", ["email"])

    op.create_table(
        "doctors",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("specialty", sa.String(255), nullable=True),
        sa.Column("bio", sa.Text, nullable=True),
        sa.Column("price_per_visit", sa.Integer, nullable=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("calendly_event_type_uri", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_doctors_email", "doctors", ["email"])
    op.create_index("ix_doctors_calendly_event_type_uri", "doctors", ["calendly_event_type_uri"])

    op.create_table(
        "appointments",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("patient_id", UUID(as_uuid=True), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ref_code", sa.String(8), nullable=False),
        sa.Column("calendly_event_uuid", sa.String(255), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", appointment_status, nullable=False),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("warning_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auto_cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("overridden_by_doctor_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("override_reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("ref_code"),
        sa.UniqueConstraint("calendly_event_uuid"),
    )
    op.create_index("ix_appointments_patient_id", "appointments", ["patient_id"])
    op.create_index("ix_appointments_doctor_id", "appointments", ["doctor_id"])
    op.create_index("ix_appointments_scheduled_at", "appointments", ["scheduled_at"])
    op.create_index("ix_appointments_ref_code", "appointments", ["ref_code"])
    op.create_index("ix_appointments_calendly_event_uuid", "appointments", ["calendly_event_uuid"])

    op.create_table(
        "intake_submissions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("appointment_id", UUID(as_uuid=True), sa.ForeignKey("appointments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("raw_reply_text", sa.Text, nullable=False),      # PHI — encrypted at rest
        sa.Column("structured_summary", sa.Text, nullable=False),   # PHI — encrypted at rest
        sa.Column("completeness_score", sa.Integer, nullable=False),
        sa.Column("missing_fields", JSONB, nullable=False),
        sa.Column("summary_doc_url", sa.String(500), nullable=True),
        sa.Column("ai_provider", sa.String(50), nullable=True),
        sa.Column("ai_model_version", sa.String(100), nullable=False),
        sa.Column("ai_processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("appointment_id"),
    )

    op.create_table(
        "prescriptions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("appointment_id", UUID(as_uuid=True), sa.ForeignKey("appointments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("medication_name", sa.String(255), nullable=True),
        sa.Column("dosage", sa.String(255), nullable=True),
        sa.Column("frequency", sa.String(255), nullable=True),
        sa.Column("duration", sa.String(255), nullable=True),
        sa.Column("prescription_text", sa.Text, nullable=True),
        sa.Column("checklist_tests", JSONB, nullable=True),
        sa.Column("status", prescription_status, nullable=False),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("storage_url", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("appointment_id"),
    )
    op.create_index("ix_prescriptions_doctor_id", "prescriptions", ["doctor_id"])

    op.create_table(
        "patient_magic_tokens",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("patient_id", UUID(as_uuid=True), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(255), nullable=False),
        sa.Column("state", magic_token_state, nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_patient_magic_tokens_patient_id", "patient_magic_tokens", ["patient_id"])
    op.create_index("ix_patient_magic_tokens_token_hash", "patient_magic_tokens", ["token_hash"])

    op.create_table(
        "staff_users",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", staff_role, nullable=False),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_staff_users_email", "staff_users", ["email"])
    op.create_index("ix_staff_users_doctor_id", "staff_users", ["doctor_id"])

    op.create_table(
        "webhook_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("raw_payload", JSONB, nullable=True),
        sa.UniqueConstraint("dedupe_key"),
    )
    op.create_index("ix_webhook_events_source_processed", "webhook_events", ["source", "processed_at"])

    op.create_table(
        "gmail_watch_state",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("history_id", sa.String(100), nullable=False),
        sa.Column("watch_expiration", sa.DateTime(timezone=True), nullable=False),
        sa.Column("renewed_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("actor_type", actor_type, nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("entity_type", sa.String(50), nullable=False),
        sa.Column("entity_id", UUID(as_uuid=True), nullable=False),
        sa.Column("metadata", JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("idx_audit_entity", "audit_logs", ["entity_type", "entity_id"])
    op.create_index("idx_audit_created_at", "audit_logs", ["created_at"])

    op.create_table(
        "daily_briefings",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("date", sa.Date, nullable=False),
        sa.Column("content", JSONB, nullable=False),
        sa.Column("sheet_url", sa.String(500), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("date"),
    )
    op.create_index("ix_daily_briefings_date", "daily_briefings", ["date"])

    op.create_table(
        "clinic_settings",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, default=sa.text("gen_random_uuid()")),
        sa.Column("warning_hours_before", sa.Integer, nullable=False),
        sa.Column("reminder_hours_before", sa.Integer, nullable=False),
        sa.Column("compliance_threshold_pct", sa.Integer, nullable=False),
        sa.Column("daily_cron_time", sa.String(5), nullable=False),
        sa.Column("dry_run_mode", sa.Boolean, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("clinic_settings")
    op.drop_table("daily_briefings")
    op.drop_table("audit_logs")
    op.drop_table("gmail_watch_state")
    op.drop_table("webhook_events")
    op.drop_table("staff_users")
    op.drop_table("patient_magic_tokens")
    op.drop_table("prescriptions")
    op.drop_table("intake_submissions")
    op.drop_table("appointments")
    op.drop_table("doctors")
    op.drop_table("patients")
    for name in ("prescriptionstatus", "magictokenstate", "staffrole", "actortype", "appointmentstatus"):
        ENUM(name=name).drop(op.get_bind(), checkfirst=True)
