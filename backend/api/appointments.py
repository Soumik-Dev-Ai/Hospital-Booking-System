import uuid
from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

from api.lives import broadcast_event

from core.config import settings
from core.database import get_db
from core.encryption import decrypt_text, encrypt_text
from core.security import get_current_staff
from core.sheets_lock import sheets_write_lock
from core.logging import get_logger
from services.calendar_client import calendar_client
from models import (
    Appointment, AppointmentStatus, AuditLog, ActorType,
    Patient, Prescription, PrescriptionStatus,
)
from schemas.schemas import (
    AppointmentOut, AppointmentDetailOut, AppointmentOverrideRequest,
    AppointmentCompleteRequest,
    IntakeSubmissionOut, PaginatedResponse,
    PrescriptionOut,
)

router = APIRouter(prefix="/api/appointments", tags=["appointments"])
logger = get_logger("api.appointments")

_TERMINAL_CANCELLED = {AppointmentStatus.AUTO_CANCELLED, AppointmentStatus.CANCELLED_BY_PATIENT}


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


def _staff_actor(staff: dict) -> ActorType:
    return ActorType.ADMIN if staff.get("role") == "admin" else ActorType.DOCTOR


def _assert_staff_apt_access(apt: Appointment, staff: dict) -> None:
    if staff.get("role") == "admin":
        return
    doc_id_str = staff.get("doctor_id")
    if not doc_id_str or str(apt.doctor_id) != str(doc_id_str):
        raise HTTPException(status_code=403, detail="Not authorized for this appointment")


@router.get("", response_model=PaginatedResponse)
async def list_appointments(
    status: str | None = Query(None),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    doctor_id: uuid.UUID | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    query = select(Appointment)
    count_query = select(func.count(Appointment.id))
    if staff.get("role") != "admin":
        doc_id_str = staff.get("doctor_id")
        if not doc_id_str:
            raise HTTPException(status_code=403, detail="Doctor profile not linked to staff account")
        scoped_doc = uuid.UUID(str(doc_id_str))
        query = query.where(Appointment.doctor_id == scoped_doc)
        count_query = count_query.where(Appointment.doctor_id == scoped_doc)
    elif doctor_id is not None:
        query = query.where(Appointment.doctor_id == doctor_id)
        count_query = count_query.where(Appointment.doctor_id == doctor_id)
    if status:
        try:
            s = AppointmentStatus(status)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid appointment status: {status}")
        query = query.where(Appointment.status == s)
        count_query = count_query.where(Appointment.status == s)
    if from_date:
        dt_from = _parse_iso_dt(from_date)
        query = query.where(Appointment.scheduled_at >= dt_from)
        count_query = count_query.where(Appointment.scheduled_at >= dt_from)
    if to_date:
        dt_to = _parse_iso_dt(to_date, end_of_day=True)
        query = query.where(Appointment.scheduled_at <= dt_to)
        count_query = count_query.where(Appointment.scheduled_at <= dt_to)

    total = await db.scalar(count_query)
    query = query.order_by(Appointment.scheduled_at.desc()).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [AppointmentOut.model_validate(a) for a in result.scalars().all()]

    return PaginatedResponse(items=items, total=total or 0, page=page, page_size=page_size)


@router.get("/{appointment_id}", response_model=AppointmentDetailOut)
async def get_appointment(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    result = await db.execute(
        select(Appointment)
        .options(selectinload(Appointment.patient), selectinload(Appointment.intake_submission))
        .where(Appointment.id == appointment_id)
    )
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    _assert_staff_apt_access(apt, staff)
    # AuditLog on clinical data access (spec A.6).
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=_staff_actor(staff),
        action="READ_APPOINTMENT",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": staff["email"], "has_intake": apt.intake_submission is not None},
    ))
    await db.commit()
    return AppointmentDetailOut(
        id=apt.id,
        patient_id=apt.patient_id,
        calendly_event_uuid=apt.calendly_event_uuid,
        scheduled_at=apt.scheduled_at,
        status=apt.status.value,
        warning_sent_at=apt.warning_sent_at,
        reminder_sent_at=apt.reminder_sent_at,
        auto_cancelled_at=apt.auto_cancelled_at,
        overridden_by_doctor_at=apt.overridden_by_doctor_at,
        override_reason=apt.override_reason,
        created_at=apt.created_at,
        updated_at=apt.updated_at,
        patient=apt.patient,
        intake_submission=IntakeSubmissionOut.model_validate(apt.intake_submission) if apt.intake_submission else None,
    )


@router.post("/{appointment_id}/override")
async def override_appointment(
    appointment_id: uuid.UUID,
    body: AppointmentOverrideRequest,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    result = await db.execute(
        select(Appointment).where(Appointment.id == appointment_id).with_for_update()
    )
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    _assert_staff_apt_access(apt, staff)
    if apt.status in _TERMINAL_CANCELLED or apt.status == AppointmentStatus.COMPLETED:
        raise HTTPException(status_code=409, detail=f"Cannot override appointment in status {apt.status.value}")

    if body.action == "mark_compliant":
        apt.status = AppointmentStatus.COMPLIANT
        apt.overridden_by_doctor_at = datetime.now(timezone.utc)
        apt.override_reason = body.reason
    elif body.action == "prevent_cancellation":
        apt.status = AppointmentStatus.MANUALLY_OVERRIDDEN
        apt.overridden_by_doctor_at = datetime.now(timezone.utc)
        apt.override_reason = body.reason
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {body.action}")

    audit = AuditLog(
        id=uuid.uuid4(),
        actor_type=_staff_actor(staff),
        action=body.action,
        entity_type="Appointment",
        entity_id=apt.id,
        details={"reason": body.reason, "by": staff["email"]},
    )
    db.add(audit)
    apt.updated_at = datetime.now(timezone.utc)
    await db.commit()
    logger.info("appointment_overridden", appointment_id=str(apt.id), action=body.action)
    return {"status": "ok"}


@router.post("/{appointment_id}/force-cancel")
async def force_cancel(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    result = await db.execute(
        select(Appointment).where(Appointment.id == appointment_id).with_for_update()
    )
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    _assert_staff_apt_access(apt, staff)
    if apt.status == AppointmentStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="Cannot cancel a completed appointment")

    apt.status = AppointmentStatus.CANCELLED_BY_PATIENT
    apt.updated_at = datetime.now(timezone.utc)
    audit = AuditLog(
        id=uuid.uuid4(),
        actor_type=_staff_actor(staff),
        action="FORCE_CANCEL",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": staff["email"]},
    )
    db.add(audit)
    await db.commit()
    if apt.calendly_event_uuid and apt.calendly_event_uuid.startswith("gcal:"):
        await calendar_client.delete_event(apt.calendly_event_uuid)
    return {"status": "ok"}


# ---------------------------------------------------------------
#  Phase 3 addendum: POST /api/appointments/{id}/complete
#  Marks the appointment COMPLETED + upserts the Prescription row
#  (UNIQUE on appointment_id) + appends to Patient.medical_history.
#  Post-commit: pushes the COMPLETED row to the appointment's month file.
# ---------------------------------------------------------------

_MEDICAL_HISTORY_SEP = "\n\n---\n\n"


def _format_medical_entry(
    prescription_text: str,
    checklist_tests: list[str],
    when: datetime,
) -> str:
    """Format one timestamped entry to append to patient.medical_history."""
    ts = when.strftime("%Y-%m-%d %H:%M:%S UTC")
    tests_str = ", ".join(checklist_tests) if checklist_tests else "(none)"
    return f"[{ts}]\nPrescription: {prescription_text}\nTests: {tests_str}"


@router.post("/{appointment_id}/complete", response_model=PrescriptionOut)
async def complete_appointment(
    appointment_id: uuid.UUID,
    body: AppointmentCompleteRequest,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    """ACID transaction:
      1. Set Appointment.status = COMPLETED.
      2. Upsert Prescription (UNIQUE appointment_id) with prescription_text + checklist_tests.
      3. Append a timestamped entry to Patient.medical_history.
    After commit, fire sheets_client.upsert_appointment() with the new status."""
    result = await db.execute(
        select(Appointment)
        .options(selectinload(Appointment.intake_submission))
        .where(Appointment.id == appointment_id)
        .with_for_update()
    )
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    _assert_staff_apt_access(apt, staff)
    if apt.status == AppointmentStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="Appointment already completed")
    if apt.status in _TERMINAL_CANCELLED:
        raise HTTPException(status_code=409, detail=f"Cannot complete appointment in status {apt.status.value}")

    patient_result = await db.execute(
        select(Patient).where(Patient.id == apt.patient_id).with_for_update()
    )
    patient = patient_result.scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    now = datetime.now(timezone.utc)

    # ---- 2. Upsert Prescription (UNIQUE on appointment_id) ----
    rx_result = await db.execute(
        select(Prescription).where(Prescription.appointment_id == apt.id)
    )
    rx = rx_result.scalar_one_or_none()
    if rx is None:
        rx = Prescription(
            id=uuid.uuid4(),
            appointment_id=apt.id,
            doctor_id=apt.doctor_id,
            prescription_text=body.prescription_text,
            checklist_tests=body.checklist_tests,
            status=PrescriptionStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
        db.add(rx)
    else:
        rx.prescription_text = body.prescription_text
        rx.checklist_tests = body.checklist_tests
        rx.status = PrescriptionStatus.ACTIVE
        rx.updated_at = now

    # ---- 3. Append to Patient.medical_history ----
    entry = _format_medical_entry(body.prescription_text, body.checklist_tests, now)
    existing_history = decrypt_text(patient.medical_history) if patient.medical_history else ""
    combined_history = f"{existing_history}{_MEDICAL_HISTORY_SEP}{entry}" if existing_history else entry
    patient.medical_history = (
        encrypt_text(combined_history) if settings.phi_encryption_key else combined_history
    )

    # ---- 4. Set status + audit ----
    apt.status = AppointmentStatus.COMPLETED
    apt.updated_at = now
    intake = apt.intake_submission
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=_staff_actor(staff),
        action="COMPLETE_APPOINTMENT",
        entity_type="Appointment",
        entity_id=apt.id,
        details={
            "by": staff["email"],
            "prescription_id": str(rx.id),
            "tests_count": len(body.checklist_tests),
        },
    ))

    # ---- 5. COMMIT (all three writes atomic) ----
    await db.commit()
    await db.refresh(rx)
    logger.info(
        "appointment_completed",
        appointment_id=str(apt.id),
        prescription_id=str(rx.id),
        by=staff["email"],
    )

    # ---- 6. Post-commit Sheets push (best-effort; non-fatal, locked) ----
    try:
        from services.sheets_client import sheets_client
        if sheets_client.configured:
            async with sheets_write_lock():
                sheet_url = await sheets_client.upsert_appointment(
                    ref_code=apt.ref_code,
                    appointment_id=apt.id,
                    patient_name=patient.full_name,
                    patient_email=patient.email,
                    patient_phone=patient.phone,
                    calendly_event_uuid=apt.calendly_event_uuid,
                    scheduled_at=apt.scheduled_at,
                    status=apt.status.value,
                    warning_sent_at=apt.warning_sent_at,
                    reminder_sent_at=apt.reminder_sent_at,
                    auto_cancelled_at=apt.auto_cancelled_at,
                    override_reason=apt.override_reason,
                    created_at=apt.created_at,
                    updated_at=apt.updated_at,
                    ai_provider=intake.ai_provider if intake else None,
                    ai_model=intake.ai_model_version if intake else None,
                    completeness_score=intake.completeness_score if intake else None,
                    summary_link=intake.summary_doc_url if intake else None,
                )
            logger.info(
                "completion_sheets_push_ok",
                appointment_id=str(apt.id),
                sheet_url=sheet_url,
            )
    except Exception as sheets_err:
        logger.error(
            "completion_sheets_push_failed",
            appointment_id=str(apt.id),
            error=str(sheets_err),
        )

    await broadcast_event(
        "appointment.completed",
        {
            "appointment_id": str(apt.id),
            "prescription_id": str(rx.id),
            "patient_id": str(apt.patient_id),
            "patient_email": patient.email,
            "doctor_id": str(apt.doctor_id) if apt.doctor_id else None,
        },
        doctor_id=str(apt.doctor_id) if apt.doctor_id else None,
        patient_email=patient.email,
    )

    return PrescriptionOut.model_validate(rx)
