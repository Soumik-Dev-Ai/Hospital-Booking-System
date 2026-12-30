"""api/doctor.py — Doctor-scoped routes (role == "doctor", doctor_id check)."""
import uuid
from datetime import date, datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

from services.scheduling import CLOSED, CANCELLED, parse_filter as _parse_iso_dt
from api.lives import broadcast_event
from core.database import get_db
from core.security import require_staff_doctor
from core.logging import get_logger
from core.encryption import decrypt_json
from models import (
    Appointment, AppointmentStatus, Prescription, PrescriptionStatus, Doctor, TimeSlot,
    AuditLog, ActorType,
    Checklist, ChecklistItem,
)
from schemas.schemas import (
    AppointmentDoctorOut, AppointmentDetailOut, DoctorOut, PatientOut,
    IntakeSummaryOut, IntakeSubmissionOut,
    PrescriptionCreateRequest, PrescriptionOutWithDoctor,
    PaginatedResponse, TimeSlotOut,
    ChecklistCreateRequest, ChecklistOut,
)

router = APIRouter(prefix="/api/doctor", tags=["doctor"])
logger = get_logger("api.doctor")

_AUDIT_ACTOR_TYPE = ActorType.DOCTOR
_ROUTE_OWNERSHIP_DENIED = "This appointment is not yours"


async def _resolve_doctor_id(db: AsyncSession, staff: dict) -> uuid.UUID | None:
    if staff.get("doctor_id"):
        return uuid.UUID(staff["doctor_id"])
    if staff.get("is_master"):
        res = await db.execute(select(Doctor.id).where(func.lower(Doctor.email) == staff["email"].lower()))
        return res.scalar_one_or_none()
    return None


async def _fetch_own_appointment(
    db: AsyncSession,
    appointment_id: uuid.UUID,
    doctor_id: uuid.UUID | None,
    *,
    is_master: bool = False,
    for_update: bool = False,
) -> Appointment:
    q = select(Appointment).where(Appointment.id == appointment_id).options(
        selectinload(Appointment.patient),
        selectinload(Appointment.doctor),
        selectinload(Appointment.intake_submission),
    )
    if for_update:
        q = q.with_for_update()
    result = await db.execute(q)
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    if not is_master and (doctor_id is None or apt.doctor_id != doctor_id):
        raise HTTPException(status_code=403, detail=_ROUTE_OWNERSHIP_DENIED)
    return apt


@router.get("/appointments", response_model=PaginatedResponse)
async def list_own_appointments(
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    status_filter: str | None = Query(None, alias="status"),
    open_only: bool = False,
    service: uuid.UUID | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    is_master = bool(staff.get("is_master"))
    if doctor_id_val is None and not is_master:
        raise HTTPException(status_code=403, detail="Doctor role requires doctor_id")

    query = select(Appointment).options(
        selectinload(Appointment.doctor),
        selectinload(Appointment.patient),
    )
    count_q = select(func.count(Appointment.id))
    if doctor_id_val is not None:
        query = query.where(Appointment.doctor_id == doctor_id_val)
        count_q = count_q.where(Appointment.doctor_id == doctor_id_val)

    if open_only:
        query = query.where(Appointment.status.notin_(CLOSED))
        count_q = count_q.where(Appointment.status.notin_(CLOSED))
    if service:
        query = query.where(Appointment.clinical_service_id == service)
        count_q = count_q.where(Appointment.clinical_service_id == service)
    if status_filter:
        try:
            s = AppointmentStatus(status_filter)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid appointment status: {status_filter}")
        query = query.where(Appointment.status == s)
        count_q = count_q.where(Appointment.status == s)
    if from_date:
        dt_from = _parse_iso_dt(from_date)
        query = query.where(Appointment.scheduled_at >= dt_from)
        count_q = count_q.where(Appointment.scheduled_at >= dt_from)
    if to_date:
        dt_to = _parse_iso_dt(to_date, end_of_day=True)
        query = query.where(Appointment.scheduled_at <= dt_to)
        count_q = count_q.where(Appointment.scheduled_at <= dt_to)

    total = await db.scalar(count_q)
    order = Appointment.scheduled_at.asc() if open_only or from_date else Appointment.scheduled_at.desc()
    query = query.order_by(order, Appointment.id).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [
        AppointmentDoctorOut(
            id=apt.id,
            patient_id=apt.patient_id,
            calendly_event_uuid=apt.calendly_event_uuid,
            scheduled_at=apt.scheduled_at,
            ends_at=apt.ends_at,
            intake_state=apt.intake_state,
            doctor_id=apt.doctor_id,
            clinical_service_id=apt.clinical_service_id,
            status=apt.status.value,
            warning_sent_at=apt.warning_sent_at,
            reminder_sent_at=apt.reminder_sent_at,
            auto_cancelled_at=apt.auto_cancelled_at,
            overridden_by_doctor_at=apt.overridden_by_doctor_at,
            override_reason=apt.override_reason,
            created_at=apt.created_at,
            updated_at=apt.updated_at,
            ref_code=apt.ref_code,
            doctor=DoctorOut.model_validate(apt.doctor) if apt.doctor else None,
            patient=PatientOut.model_validate(apt.patient) if apt.patient else None,
        )
        for apt in result.scalars().all()
    ]
    return PaginatedResponse(items=items, total=total or 0, page=page, page_size=page_size)


@router.get("/appointments/{appointment_id}", response_model=AppointmentDetailOut)
async def get_own_appointment(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    apt = await _fetch_own_appointment(
        db, appointment_id, doctor_id_val, is_master=bool(staff.get("is_master")),
    )
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=_AUDIT_ACTOR_TYPE,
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
        ends_at=apt.ends_at,
        intake_state=apt.intake_state,
        doctor_id=apt.doctor_id,
        clinical_service_id=apt.clinical_service_id,
        status=apt.status.value,
        warning_sent_at=apt.warning_sent_at,
        reminder_sent_at=apt.reminder_sent_at,
        auto_cancelled_at=apt.auto_cancelled_at,
        overridden_by_doctor_at=apt.overridden_by_doctor_at,
        override_reason=apt.override_reason,
        created_at=apt.created_at,
        updated_at=apt.updated_at,
        patient=PatientOut.model_validate(apt.patient) if apt.patient else None,
        intake_submission=IntakeSubmissionOut.model_validate(apt.intake_submission) if apt.intake_submission else None,
    )


@router.get("/{appointment_id}/intake-summary", response_model=IntakeSummaryOut)
async def get_intake_summary(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    apt = await _fetch_own_appointment(
        db, appointment_id, doctor_id_val, is_master=bool(staff.get("is_master")),
    )
    intake = apt.intake_submission
    if not intake:
        raise HTTPException(status_code=404, detail="Intake not yet submitted")
    summary_data = decrypt_json(intake.structured_summary)
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.DOCTOR,
        action="READ_INTAKE",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": staff["email"]},
    ))
    await db.commit()
    return IntakeSummaryOut(
        appointment_id=apt.id,
        chief_complaint=summary_data.get("chief_complaint", "[Not provided]"),
        current_medications=summary_data.get("current_medications", []),
        allergies=summary_data.get("allergies", []),
        past_medical_history=summary_data.get("past_medical_history", "[Not provided]"),
        past_surgical_history=summary_data.get("past_surgical_history", "[Not provided]"),
        family_history=summary_data.get("family_history", "[Not provided]"),
        social_history=summary_data.get("social_history", "[Not provided]"),
        additional_notes=summary_data.get("additional_notes", "[Not provided]"),
        completeness_score=summary_data.get("completeness_score", 0),
        missing_fields=summary_data.get("missing_fields", []),
        ai_provider=intake.ai_provider,
        ai_model_version=intake.ai_model_version,
        ai_processed_at=intake.ai_processed_at,
    )


@router.post("/{appointment_id}/prescription", response_model=PrescriptionOutWithDoctor)
async def create_prescription(
    appointment_id: uuid.UUID,
    body: PrescriptionCreateRequest,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    apt = await _fetch_own_appointment(
        db, appointment_id, doctor_id_val, is_master=bool(staff.get("is_master")), for_update=True,
    )
    if apt.status in CANCELLED:
        raise HTTPException(status_code=409, detail="Cannot issue prescription for a cancelled appointment")

    now = datetime.now(timezone.utc)
    existing_rx_res = await db.execute(select(Prescription).where(Prescription.appointment_id == apt.id))
    prescription = existing_rx_res.scalar_one_or_none()
    effective_doctor_id = doctor_id_val or apt.doctor_id
    if prescription is None:
        prescription = Prescription(
            id=uuid.uuid4(),
            appointment_id=apt.id,
            doctor_id=effective_doctor_id,
            medication_name=body.medication_name,
            dosage=body.dosage,
            frequency=body.frequency,
            duration=body.duration,
            status=PrescriptionStatus.ACTIVE,
            notes=body.notes,
            storage_url=None,
            created_at=now,
            updated_at=now,
        )
        db.add(prescription)
    else:
        prescription.doctor_id = effective_doctor_id
        prescription.medication_name = body.medication_name
        prescription.dosage = body.dosage
        prescription.frequency = body.frequency
        prescription.duration = body.duration
        prescription.notes = body.notes
        prescription.status = PrescriptionStatus.ACTIVE
        prescription.updated_at = now

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.DOCTOR,
        action="CREATE_PRESCRIPTION",
        entity_type="Prescription",
        entity_id=prescription.id,
        details={"by": staff["email"], "appointment_id": str(apt.id)},
    ))
    await db.commit()
    res_rx = await db.execute(
        select(Prescription).where(Prescription.id == prescription.id).options(selectinload(Prescription.doctor))
    )
    prescription = res_rx.scalar_one()
    pat_email = apt.patient.email if apt.patient else None
    await broadcast_event(
        "prescription.issued",
        {
            "appointment_id": str(apt.id),
            "prescription_id": str(prescription.id),
            "patient_id": str(apt.patient_id),
            "patient_email": pat_email,
            "doctor_id": str(effective_doctor_id) if effective_doctor_id else None,
        },
        doctor_id=str(effective_doctor_id) if effective_doctor_id else None,
        patient_email=pat_email,
    )
    return PrescriptionOutWithDoctor(
        id=prescription.id,
        appointment_id=prescription.appointment_id,
        doctor_id=prescription.doctor_id,
        medication_name=prescription.medication_name,
        dosage=prescription.dosage,
        frequency=prescription.frequency,
        duration=prescription.duration,
        prescription_text=prescription.prescription_text,
        checklist_tests=prescription.checklist_tests,
        status=prescription.status.value,
        notes=prescription.notes,
        storage_url=prescription.storage_url,
        created_at=prescription.created_at,
        updated_at=prescription.updated_at,
        doctor=DoctorOut.model_validate(prescription.doctor) if prescription.doctor else None,
    )


@router.get("/me", response_model=DoctorOut)
async def get_doctor_me(
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    if doctor_id_val is None:
        raise HTTPException(status_code=404, detail="Doctor profile not found")
    result = await db.execute(select(Doctor).where(Doctor.id == doctor_id_val))
    doctor = result.scalar_one_or_none()
    if not doctor:
        raise HTTPException(status_code=404, detail="Doctor profile not found")
    return DoctorOut.model_validate(doctor)


@router.post("/{appointment_id}/checklist", status_code=201, response_model=ChecklistOut)
async def assign_checklist(
    appointment_id: uuid.UUID,
    body: ChecklistCreateRequest,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    apt = await _fetch_own_appointment(
        db, appointment_id, doctor_id_val, is_master=bool(staff.get("is_master")), for_update=True,
    )
    if apt.status in CLOSED:
        raise HTTPException(409, "Cannot assign a checklist to a closed appointment")
    if not body.items:
        raise HTTPException(400, "A checklist needs at least one item")
    if apt.status == AppointmentStatus.COMPLIANT:
        apt.status = AppointmentStatus.PENDING_INTAKE
        apt.intake_state = "pending"

    doctor_name = apt.doctor.full_name if apt.doctor else "Your Care Team"
    checklist = Checklist(
        id=uuid.uuid4(),
        patient_id=apt.patient_id,
        appointment_id=apt.id,
        doctor_id=doctor_id_val or apt.doctor_id,
        title=body.title,
        assigned_for=body.assigned_for or doctor_name,
        due_date=body.due_date,
        submitted=False,
    )
    db.add(checklist)
    await db.flush()

    for position, item_data in enumerate(body.items):
        db.add(ChecklistItem(
            id=uuid.uuid4(),
            checklist_id=checklist.id,
            position=position,
            label=item_data.get("label", ""),
            required=bool(item_data.get("required", False)),
            placeholder=item_data.get("placeholder", ""),
        ))

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.DOCTOR,
        action="CREATE_CHECKLIST",
        entity_type="Checklist",
        entity_id=checklist.id,
        details={"by": staff["email"], "appointment_id": str(apt.id)},
    ))
    await db.commit()
    res_cl = await db.execute(
        select(Checklist).where(Checklist.id == checklist.id).options(selectinload(Checklist.items))
    )
    checklist = res_cl.scalar_one()
    pat_email = apt.patient.email if apt.patient else None
    await broadcast_event(
        "checklist.assigned",
        {
            "checklist_id": str(checklist.id),
            "appointment_id": str(apt.id),
            "patient_id": str(apt.patient_id),
            "patient_email": pat_email,
            "doctor_id": str(checklist.doctor_id) if checklist.doctor_id else None,
        },
        doctor_id=str(checklist.doctor_id) if checklist.doctor_id else None,
        patient_email=pat_email,
    )
    return ChecklistOut.model_validate(checklist)


class DoctorSlotCreateRequest(BaseModel):
    date: date
    start_time: time
    end_time: time


@router.get("/slots", response_model=list[TimeSlotOut])
async def list_own_slots(
    from_date: date | None = Query(None, alias="from"),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    if doctor_id_val is None and not staff.get("is_master"):
        raise HTTPException(status_code=403, detail="Doctor profile required")
    q = select(TimeSlot).order_by(TimeSlot.date, TimeSlot.start_time)
    if doctor_id_val is not None:
        q = q.where(TimeSlot.doctor_id == doctor_id_val)
    if from_date:
        q = q.where(TimeSlot.date >= from_date)
    slots = (await db.execute(q)).scalars().all()
    return [TimeSlotOut.model_validate(s) for s in slots]


@router.post("/slots", response_model=TimeSlotOut, status_code=201)
async def create_own_slot(
    body: DoctorSlotCreateRequest,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    if doctor_id_val is None:
        raise HTTPException(status_code=400, detail="Doctor profile required to create slots")
    if body.end_time <= body.start_time:
        raise HTTPException(status_code=400, detail="end_time must be after start_time")

    await db.scalar(select(Doctor.id).where(Doctor.id == doctor_id_val).with_for_update())
    if any((body.start_time.second, body.start_time.microsecond, body.end_time.second, body.end_time.microsecond)):
        raise HTTPException(400, "Publish whole-minute slots only")
    existing = (
        await db.execute(
            select(TimeSlot.id).where(
                TimeSlot.doctor_id == doctor_id_val,
                TimeSlot.date == body.date,
                TimeSlot.start_time < body.end_time,
                TimeSlot.end_time > body.start_time,
            ).limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="Time slot already exists")

    slot = TimeSlot(
        id=uuid.uuid4(),
        doctor_id=doctor_id_val,
        date=body.date,
        start_time=body.start_time,
        end_time=body.end_time,
        is_booked=False,
    )
    db.add(slot)
    await db.commit()
    await db.refresh(slot)
    return TimeSlotOut.model_validate(slot)


@router.delete("/slots/{slot_id}")
async def delete_own_slot(
    slot_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_staff_doctor),
):
    doctor_id_val = await _resolve_doctor_id(db, staff)
    slot = (await db.execute(select(TimeSlot).where(TimeSlot.id == slot_id).with_for_update())).scalar_one_or_none()
    if not slot:
        raise HTTPException(status_code=404, detail="Slot not found")
    if not staff.get("is_master") and slot.doctor_id != doctor_id_val:
        raise HTTPException(status_code=403, detail="This slot is not yours")
    if slot.is_booked:
        raise HTTPException(status_code=409, detail="Cannot delete a booked time slot")
    await db.delete(slot)
    await db.commit()
    return {"status": "deleted"}
