"""add covering indexes for unindexed foreign keys

Revision ID: 0003_fk_indexes
Revises: 0002_clinical_services
Create Date: 2026-12-01
"""
from alembic import op

revision = "0003_fk_indexes"
down_revision = "0002_clinical_services"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_appointments_time_slot_id", "appointments", ["time_slot_id"], if_not_exists=True)
    op.create_index("ix_clinical_service_doctors_doctor_id", "clinical_service_doctors", ["doctor_id"], if_not_exists=True)
    op.create_index("ix_service_records_doctor_id", "service_records", ["doctor_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_service_records_doctor_id", table_name="service_records", if_exists=True)
    op.drop_index("ix_clinical_service_doctors_doctor_id", table_name="clinical_service_doctors", if_exists=True)
    op.drop_index("ix_appointments_time_slot_id", table_name="appointments", if_exists=True)
