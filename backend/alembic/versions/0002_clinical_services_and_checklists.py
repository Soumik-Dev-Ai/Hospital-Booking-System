"""add checklists, clinical services, service records, time slots, and slot constraints

Revision ID: 0002_clinical_services
Revises: 0001_initial
Create Date: 2026-11-29
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, ENUM

revision = "0002_clinical_services"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

service_record_status = ENUM("BOOKED", "PENDING_RESULTS", "COMPLETED", "CANCELLED", name="servicerecordstatus")


def upgrade() -> None:
    op.add_column("doctors", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("patient_magic_tokens", sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"))

    op.create_table(
        "clinical_services",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("name", sa.String(255), nullable=False, unique=True),
        sa.Column("department", sa.String(255), nullable=False),
        sa.Column("duration", sa.String(64), nullable=False, server_default="45 min"),
        sa.Column("fee", sa.Integer(), nullable=False, server_default="150"),
        sa.Column("prep_instructions", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "clinical_service_doctors",
        sa.Column("clinical_service_id", UUID(as_uuid=True), sa.ForeignKey("clinical_services.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="CASCADE"), primary_key=True),
    )

    op.create_table(
        "time_slots",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("is_booked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("doctor_id", "date", "start_time", name="uq_timeslot_doctor_date_time"),
    )

    op.add_column("appointments", sa.Column("clinical_service_id", UUID(as_uuid=True), sa.ForeignKey("clinical_services.id", ondelete="SET NULL"), nullable=True))
    op.add_column("appointments", sa.Column("service_type", sa.String(32), nullable=False, server_default="consult"))
    op.add_column("appointments", sa.Column("time_slot_id", UUID(as_uuid=True), sa.ForeignKey("time_slots.id", ondelete="SET NULL"), nullable=True))
    op.create_index(
        "uq_appointment_doctor_slot",
        "appointments",
        ["doctor_id", "scheduled_at"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('AUTO_CANCELLED', 'CANCELLED_BY_PATIENT')"),
    )

    op.create_table(
        "service_records",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("patient_id", UUID(as_uuid=True), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("appointment_id", UUID(as_uuid=True), sa.ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("clinical_service_id", UUID(as_uuid=True), sa.ForeignKey("clinical_services.id", ondelete="SET NULL"), nullable=True),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("service_name", sa.String(255), nullable=False),
        sa.Column("department", sa.String(255), nullable=False, server_default="Diagnostics"),
        sa.Column("booking_date", sa.Date(), nullable=False),
        sa.Column("time_slot", sa.String(32), nullable=False),
        sa.Column("status", service_record_status, nullable=False, server_default="BOOKED"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("result_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "patient_checklists",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("patient_id", UUID(as_uuid=True), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("appointment_id", UUID(as_uuid=True), sa.ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("doctor_id", UUID(as_uuid=True), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("assigned_for", sa.String(255), nullable=False),
        sa.Column("due_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "patient_checklist_items",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("checklist_id", UUID(as_uuid=True), sa.ForeignKey("patient_checklists.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("label", sa.String(500), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("done", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("placeholder", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("patient_checklist_items")
    op.drop_table("patient_checklists")
    op.drop_table("service_records")
    op.drop_index("uq_appointment_doctor_slot", table_name="appointments")
    op.drop_column("appointments", "time_slot_id")
    op.drop_column("appointments", "service_type")
    op.drop_column("appointments", "clinical_service_id")
    op.drop_table("time_slots")
    op.drop_table("clinical_service_doctors")
    op.drop_table("clinical_services")
    op.drop_column("patient_magic_tokens", "failed_attempts")
    op.drop_column("doctors", "is_active")
    service_record_status.drop(op.get_bind(), checkfirst=True)
