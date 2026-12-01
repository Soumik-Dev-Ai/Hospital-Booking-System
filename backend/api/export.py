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
from sqlalchemy.orm import selectinload

from core.database import get_db
from core.security import require_admin
from core.logging import get_logger
from models import ActorType, Appointment, AuditLog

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


@router.get("/appointments.csv")
async def export_appointments_csv(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    """Download appointment ledger as formula-safe CSV."""
    query = (
        select(Appointment)
        .options(selectinload(Appointment.patient), selectinload(Appointment.intake_submission))
        .order_by(Appointment.scheduled_at.asc())
    )
    if from_date:
        query = query.where(Appointment.scheduled_at >= _parse_iso_dt(from_date))
    if to_date:
        query = query.where(Appointment.scheduled_at <= _parse_iso_dt(to_date, end_of_day=True))

    appointments = (await db.execute(query)).scalars().all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "appointment_id", "calendly_event_uuid", "scheduled_at",
        "patient_name", "patient_email", "patient_phone",
        "status", "completeness_score", "missing_fields", "summary_doc_url",
        "warning_sent_at", "reminder_sent_at", "auto_cancelled_at",
    ])
    for apt in appointments:
        patient = apt.patient
        intake = apt.intake_submission
        missing = ",".join(intake.missing_fields) if intake and intake.missing_fields else ""
        score = intake.completeness_score if intake else ""
        doc_url = intake.summary_doc_url if intake else ""
        writer.writerow([
            str(apt.id),
            _csv_safe(apt.calendly_event_uuid),
            apt.scheduled_at.isoformat() if apt.scheduled_at else "",
            _csv_safe(patient.full_name if patient else ""),
            _csv_safe(patient.email if patient else ""),
            _csv_safe(patient.phone if patient else ""),
            apt.status.value if apt.status else "",
            score,
            _csv_safe(missing),
            _csv_safe(doc_url),
            apt.warning_sent_at.isoformat() if apt.warning_sent_at else "",
            apt.reminder_sent_at.isoformat() if apt.reminder_sent_at else "",
            apt.auto_cancelled_at.isoformat() if apt.auto_cancelled_at else "",
        ])

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.ADMIN,
        action="EXPORT_APPOINTMENTS_CSV",
        entity_type="Appointment",
        entity_id=uuid.UUID(int=0),
        details={"by": staff["email"], "row_count": len(appointments)},
    ))
    await db.commit()

    today_stamp = datetime.now(timezone.utc).date().isoformat()
    headers = {"Content-Disposition": f'attachment; filename="patient_intake_{today_stamp}.csv"'}
    logger.info("csv_exported", user=staff["email"], row_count=len(appointments))
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)


@router.get("/audit.csv")
async def export_audit_csv(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    """Download administrative & clinical audit trail as formula-safe CSV."""
    query = select(AuditLog).order_by(AuditLog.created_at.desc())
    if from_date:
        query = query.where(AuditLog.created_at >= _parse_iso_dt(from_date))
    if to_date:
        query = query.where(AuditLog.created_at <= _parse_iso_dt(to_date, end_of_day=True))

    logs = (await db.execute(query)).scalars().all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Timestamp", "Actor Type", "Action", "Entity Type", "Entity ID", "Details"])
    for entry in logs:
        actor = entry.actor_type.value if hasattr(entry.actor_type, "value") else str(entry.actor_type or "")
        det_str = json.dumps(entry.details) if entry.details else ""
        writer.writerow([
            str(entry.id),
            entry.created_at.isoformat() if entry.created_at else "",
            _csv_safe(actor),
            _csv_safe(entry.action or ""),
            _csv_safe(entry.entity_type or ""),
            str(entry.entity_id or ""),
            _csv_safe(det_str),
        ])

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.ADMIN,
        action="EXPORT_AUDIT_CSV",
        entity_type="AuditLog",
        entity_id=uuid.UUID(int=0),
        details={"by": staff["email"], "row_count": len(logs)},
    ))
    await db.commit()

    today_stamp = datetime.now(timezone.utc).date().isoformat()
    headers = {"Content-Disposition": f'attachment; filename="aurelis_audit_trail_{today_stamp}.csv"'}
    logger.info("audit_csv_exported", user=staff["email"], count=len(logs))
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)
