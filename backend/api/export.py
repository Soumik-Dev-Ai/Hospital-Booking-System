"""api/export.py — CSV export of appointments and audit trail."""
import csv
import io
import json
import uuid
from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from core.security import require_admin
from core.logging import get_logger
from models import ActorType, Appointment, AuditLog, Patient, IntakeSubmission

router = APIRouter(prefix="/api/export", tags=["export"])
logger = get_logger("api.export")

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value) -> str:
    s = "" if value is None else str(value)
    return "'" + s if s.startswith(_CSV_FORMULA_PREFIXES) else s


def _parse_iso_dt(value: str, *, end_of_day: bool = False) -> datetime:
    raw = value.strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid ISO date/datetime: {value}")
    if end_of_day and len(raw) == 10:
        dt = datetime.combine(dt.date(), time(23, 59, 59, 999999), tzinfo=timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


async def _stream(db, query, header, formatter, action, entity, filename, staff):
    # Complete the access audit before disclosing any data. Own the streaming
    # session so a disconnected or slow client cannot outlive a request dependency.
    from sqlalchemy.ext.asyncio import AsyncSession
    bind = db.bind
    db.add(AuditLog(actor_type=ActorType.ADMIN, action=action, entity_type=entity,
                    entity_id=uuid.UUID(int=0), details={"by":staff["email"]}))
    await db.commit()

    async def generate():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(header)
        yield output.getvalue()
        async with AsyncSession(bind) as reader:
            stream = await reader.stream(query.execution_options(yield_per=100))
            try:
                async for batch in stream.partitions(100):
                    output.seek(0)
                    output.truncate()
                    for item in batch:
                        writer.writerow(formatter(item))
                    yield output.getvalue()
            finally:
                await stream.close()

    stamp = datetime.now(timezone.utc).date().isoformat()
    return StreamingResponse(generate(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}_{stamp}.csv"', "Cache-Control":"no-store"})


@router.get("/appointments.csv")
async def export_appointments_csv(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    """Download appointment ledger as formula-safe CSV."""
    query = (
        select(
            Appointment.id, Appointment.calendly_event_uuid, Appointment.scheduled_at,
            Patient.full_name, Patient.email, Patient.phone, Appointment.status,
            IntakeSubmission.completeness_score, IntakeSubmission.missing_fields,
            IntakeSubmission.summary_doc_url, Appointment.warning_sent_at,
            Appointment.reminder_sent_at, Appointment.auto_cancelled_at,
        )
        .select_from(Appointment)
        .outerjoin(Appointment.patient)
        .outerjoin(Appointment.intake_submission)
        .order_by(Appointment.scheduled_at.asc(), Appointment.id)
    )
    if from_date:
        query = query.where(Appointment.scheduled_at >= _parse_iso_dt(from_date))
    if to_date:
        query = query.where(Appointment.scheduled_at <= _parse_iso_dt(to_date, end_of_day=True))

    header = [
        "appointment_id", "calendly_event_uuid", "scheduled_at",
        "patient_name", "patient_email", "patient_phone",
        "status", "completeness_score", "missing_fields", "summary_doc_url",
        "warning_sent_at", "reminder_sent_at", "auto_cancelled_at",
    ]
    def format_row(apt):
        missing = ",".join(apt.missing_fields or [])
        return [
            str(apt.id),
            _csv_safe(apt.calendly_event_uuid),
            apt.scheduled_at.isoformat() if apt.scheduled_at else "",
            _csv_safe(apt.full_name),
            _csv_safe(apt.email),
            _csv_safe(apt.phone),
            apt.status.value if apt.status else "",
            apt.completeness_score,
            _csv_safe(missing),
            _csv_safe(apt.summary_doc_url),
            apt.warning_sent_at.isoformat() if apt.warning_sent_at else "",
            apt.reminder_sent_at.isoformat() if apt.reminder_sent_at else "",
            apt.auto_cancelled_at.isoformat() if apt.auto_cancelled_at else "",
        ]

    return await _stream(db, query, header, format_row, "EXPORT_APPOINTMENTS_CSV", "Appointment", "patient_intake", staff)


@router.get("/audit.csv")
async def export_audit_csv(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    """Download administrative & clinical audit trail as formula-safe CSV."""
    query = select(
        AuditLog.id, AuditLog.created_at, AuditLog.actor_type, AuditLog.action,
        AuditLog.entity_type, AuditLog.entity_id, AuditLog.details,
    ).order_by(AuditLog.created_at.desc(), AuditLog.id)
    if from_date:
        query = query.where(AuditLog.created_at >= _parse_iso_dt(from_date))
    if to_date:
        query = query.where(AuditLog.created_at <= _parse_iso_dt(to_date, end_of_day=True))

    header = ["ID", "Timestamp", "Actor Type", "Action", "Entity Type", "Entity ID", "Details"]
    def format_row(entry):
        actor = entry.actor_type.value if hasattr(entry.actor_type, "value") else str(entry.actor_type or "")
        det_str = json.dumps(entry.details) if entry.details else ""
        return [
            str(entry.id),
            entry.created_at.isoformat() if entry.created_at else "",
            _csv_safe(actor),
            _csv_safe(entry.action or ""),
            _csv_safe(entry.entity_type or ""),
            str(entry.entity_id or ""),
            _csv_safe(det_str),
        ]

    return await _stream(db, query, header, format_row, "EXPORT_AUDIT_CSV", "AuditLog", "aurelis_audit_trail", staff)
