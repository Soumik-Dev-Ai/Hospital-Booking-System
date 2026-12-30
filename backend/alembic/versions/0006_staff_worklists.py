"""Bounded staff views. Keep all unique constraints and JSONB columns intact."""
from alembic import op
import sqlalchemy as sa

revision = "0006_staff_worklists"
down_revision = "0005_phase3"
branch_labels = depends_on = None

INDEXES = (
    ("appointments", ["clinical_service_id"]),
    ("patient_checklists", ["doctor_id"]),
    ("patient_checklists", ["due_date"]),
    ("service_records", ["clinical_service_id"]),
    ("patients", ["created_at", "id"]),
    ("appointments", ["scheduled_at", "id"]),
    ("service_records", ["booking_date", "id"]),
    ("service_records", ["created_at", "id"]),
)

# Separate nonunique copies of single-column UNIQUE indexes from 0001.
DUPLICATES = (
    ("patients", "email"), ("doctors", "email"), ("staff_users", "email"),
    ("appointments", "ref_code"), ("appointments", "calendly_event_uuid"),
    ("daily_briefings", "date"), ("patient_magic_tokens", "token_hash"),
)


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table, field in DUPLICATES:
        name = f"ix_{table}_{field}"
        unique = inspector.get_unique_constraints(table)
        indexes = inspector.get_indexes(table)
        has_unique_idx = any(
            i["name"] == name and i["unique"] and i["column_names"] == [field]
            for i in indexes
        )
        if has_unique_idx:
            continue
        if not any(c["column_names"] == [field] for c in unique) or not any(
            i["name"] == name and not i["unique"] and i["column_names"] == [field]
            for i in indexes
        ):
            raise RuntimeError(f"Review unexpected index or constraint for {name}")
        op.drop_index(name, table_name=table)
    for table, fields in INDEXES:
        op.create_index("ix_" + table + "_" + "_".join(fields), table, fields, if_not_exists=True)


def downgrade():
    for table, fields in reversed(INDEXES):
        op.drop_index("ix_" + table + "_" + "_".join(fields), table_name=table, if_exists=True)
    for table, field in DUPLICATES:
        op.create_index(f"ix_{table}_{field}", table, [field])
