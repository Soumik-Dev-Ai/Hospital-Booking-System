"""api/patient.py — Patient-portal routes (role == "patient").

Auth model (situation-based, per user direction):
  - Default: email + password login (Patient.password_hash)
  - Fallback: magic-link OTP for forgotten passwords — code is emailed,
    then verified to mint a fresh patient JWT.

All routes here are guarded by get_current_patient (which requires role=="patient").
Patients can read their OWN appointments, intake summaries, and prescriptions only.
"""
import hashlib
import html
import re
import secrets
import uuid
from datetime import datetime, timezone, timedelta, date
from zoneinfo import ZoneInfo

from fastapi import Query, APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload

from api.lives import broadcast_event
from core.database import get_db
from core.security import (
    blacklist_token,
    check_rate_limit,
    create_patient_access_token,
    get_current_patient,
    hash_password_async,
    is_master_account,
    verify_access_token,
    verify_password_async,
)
from core.logging import get_logger
from core.config import settings
from models import (
    Patient, Appointment, IntakeSubmission, Prescription,
    PatientMagicToken, MagicTokenState, AuditLog, ActorType,
    Checklist, ChecklistItem, ServiceRecord,
    ServiceRecordStatus, StaffUser, generate_ref_code, AppointmentStatus,
)
from models.models import BookingAction
from services import scheduling
from services.booking_delivery import deliver, retry_due
from services.calendar_client import calendar_client
from schemas.schemas import (
    PatientOut, PatientLoginRequest, PatientTokenResponse,
    PatientMagicLinkRequest, PatientMagicVerifyRequest, MagicLinkSentResponse,
    DoctorOut,
    IntakeSummaryOut,
    PrescriptionOutWithDoctor,
    PatientAppointmentOut,
    PatientRescheduleRequest,
    ServiceRecordOut,
    ChecklistOut, ChecklistSubmitRequest, PatientRegisterRequest, PatientBookAppointmentRequest,
)

router = APIRouter(prefix="/api/patient", tags=["patient"])
logger = get_logger("api.patient")

_MAGIC_TOKEN_TTL_MINUTES = 15
_OTP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no ambiguous chars


def _hash_otp(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _gen_otp() -> str:
    return "".join(secrets.choice(_OTP_ALPHABET) for _ in range(8))


# ── Login + magic-link ─────────────────────────────────────

@router.post("/login", response_model=PatientTokenResponse)
async def patient_login(
    body: PatientLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """Email + password login (default)."""
    email = body.email.strip().lower()
    result = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
    patient = result.scalar_one_or_none()
    if not patient or not patient.password_hash:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not await verify_password_async(body.password, patient.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_patient_access_token(subject=patient.email, amr="password")
    return PatientTokenResponse(
        access_token=token, patient_id=patient.id, full_name=patient.full_name,
    )


@router.post("/magic-link", response_model=MagicLinkSentResponse)
async def request_magic_link(
    body: PatientMagicLinkRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Request an OTP login code with per-email/per-IP throttling and prior-OTP invalidation."""
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    if not (
        await check_rate_limit(f"magic_req:email:{email}", 3, 3600)
        and await check_rate_limit(f"magic_req:ip:{client_ip}", 10, 3600)
    ):
        raise HTTPException(status_code=429, detail="Too many login code requests. Try again later.")

    result = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
    patient = result.scalar_one_or_none()
    if patient is None:
        return MagicLinkSentResponse()

    await db.execute(
        update(PatientMagicToken)
        .where(
            PatientMagicToken.patient_id == patient.id,
            PatientMagicToken.state == MagicTokenState.PENDING,
        )
        .values(state=MagicTokenState.EXPIRED)
    )

    code = _gen_otp()
    now = datetime.now(timezone.utc)
    token = PatientMagicToken(
        id=uuid.uuid4(),
        patient_id=patient.id,
        token_hash=_hash_otp(code),
        state=MagicTokenState.PENDING,
        requested_at=now,
        expires_at=now + timedelta(minutes=_MAGIC_TOKEN_TTL_MINUTES),
        failed_attempts=0,
    )
    db.add(token)
    await db.commit()

    try:
        from services.gmail_client import gmail_client
        safe_name = html.escape(patient.full_name or "Patient")
        html_body = (
            f"<p>Hello {safe_name},</p>"
            f"<p>Your one-time login code for the patient portal is:</p>"
            f"<p style='font-size:24px; font-weight:bold; letter-spacing:4px;'>{code}</p>"
            f"<p>This code expires in {_MAGIC_TOKEN_TTL_MINUTES} minutes. "
            f"If you did not request it, ignore this email.</p>"
        )
        await gmail_client.send_email(
            to=patient.email, subject="Your patient portal login code", html_body=html_body,
        )
    except Exception as e:
        logger.error("magic_link_email_failed", patient_id=str(patient.id), error=str(e))
    return MagicLinkSentResponse()


@router.post("/magic-link/verify", response_model=PatientTokenResponse)
async def verify_magic_link(
    body: PatientMagicVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Exchange an OTP for a patient JWT (with brute-force lockout & atomic single-use)."""
    email = body.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    if not (
        await check_rate_limit(f"magic_ver:email:{email}", 15, 900)
        and await check_rate_limit(f"magic_ver:ip:{client_ip}", 30, 900)
    ):
        raise HTTPException(status_code=429, detail="Too many verification attempts. Try again later.")

    result = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
    patient = result.scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=401, detail="Invalid code")

    token_result = await db.execute(
        select(PatientMagicToken)
        .where(
            PatientMagicToken.patient_id == patient.id,
            PatientMagicToken.state == MagicTokenState.PENDING,
        )
        .order_by(PatientMagicToken.requested_at.desc())
        .limit(1)
        .with_for_update()
    )
    token = token_result.scalar_one_or_none()
    if not token:
        raise HTTPException(status_code=401, detail="Invalid or expired code")

    now = datetime.now(timezone.utc)
    expires_at = token.expires_at if token.expires_at.tzinfo else token.expires_at.replace(tzinfo=timezone.utc)
    if expires_at < now:
        token.state = MagicTokenState.EXPIRED
        await db.commit()
        raise HTTPException(status_code=401, detail="Invalid or expired code")

    if token.failed_attempts >= 5:
        token.state = MagicTokenState.EXPIRED
        await db.commit()
        raise HTTPException(status_code=429, detail="Too many failed attempts; request a new code")

    submitted_hash = _hash_otp(body.code.strip().upper())
    if not secrets.compare_digest(token.token_hash, submitted_hash):
        token.failed_attempts += 1
        if token.failed_attempts >= 5:
            token.state = MagicTokenState.EXPIRED
        await db.commit()
        raise HTTPException(status_code=401, detail="Invalid or expired code")

    claim = await db.execute(
        update(PatientMagicToken)
        .where(
            PatientMagicToken.id == token.id,
            PatientMagicToken.state == MagicTokenState.PENDING,
        )
        .values(state=MagicTokenState.USED, used_at=now)
    )
    await db.commit()
    if (claim.rowcount or 0) != 1:
        raise HTTPException(status_code=401, detail="Invalid or expired code")

    jwt_tok = create_patient_access_token(subject=patient.email, amr="magic_link")
    return PatientTokenResponse(
        access_token=jwt_tok, patient_id=patient.id, full_name=patient.full_name,
    )


_opt_bearer = HTTPBearer(auto_error=False)


class SetPasswordRequest(BaseModel):
    new_password: str
    current_password: str | None = None

    @field_validator("new_password")
    @classmethod
    def check_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password exceeds 72-byte maximum length")
        if not (re.search(r"[A-Za-z]", v) and re.search(r"\d", v)):
            raise ValueError("Password must contain at least one letter and one number")
        return v

    model_config = {"json_schema_extra": {"examples": [{"new_password": "Str0ngP@ssw0rd"}]}}


@router.post("/set-password")
async def set_password(
    body: SetPasswordRequest,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
    credentials: HTTPAuthorizationCredentials | None = Depends(_opt_bearer),
):
    """Allow a logged-in patient to set/update their password."""
    result = await db.execute(
        select(Patient).where(func.lower(Patient.email) == patient_email.strip().lower())
    )
    patient = result.scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    amr = "password"
    if credentials:
        payload = verify_access_token(credentials.credentials)
        if payload:
            amr = payload.get("amr", "password")

    if patient.password_hash and amr != "magic_link":
        if not body.current_password or not await verify_password_async(body.current_password, patient.password_hash):
            raise HTTPException(status_code=401, detail="Current password is required and must match")

    patient.password_hash = await hash_password_async(body.new_password)
    await db.commit()
    if credentials:
        await blacklist_token(credentials.credentials)
    return {"status": "ok"}


# ── Self-service reads ─────────────────────────────────────

async def _get_own_patient(db: AsyncSession, email: str) -> Patient:
    result = await db.execute(
        select(Patient).where(func.lower(Patient.email) == email.strip().lower())
    )
    patient = result.scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient


async def _patient_own_appointment(
    db: AsyncSession, patient: Patient, appointment_id: uuid.UUID,
) -> Appointment:
    result = await db.execute(
        select(Appointment).where(
            Appointment.id == appointment_id,
            Appointment.patient_id == patient.id,
        )
    )
    apt = result.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    return apt


@router.get("/me", response_model=PatientOut)
async def get_me(
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    return PatientOut.model_validate(patient)


PAGE = 20


async def _visits(db, person, query):
    # Only fetch identifiers for the overview. Clinical details are audited on disclosure.
    rows = (await db.execute(query.options(
        joinedload(Appointment.doctor), joinedload(Appointment.clinical_service),
        selectinload(Appointment.prescriptions).load_only(Prescription.id)
    ))).scalars().all()
    if not rows:
        return []
    records = dict((await db.execute(select(ServiceRecord.appointment_id, ServiceRecord.id).where(
        ServiceRecord.patient_id == person.id, ServiceRecord.appointment_id.in_([r.id for r in rows])
    ))).all())
    return [_apt_to_patient_out(row, person, record_id=records.get(row.id)) for row in rows]


async def _history(db, person, page):
    rows = await _visits(db, person, select(Appointment).where(
        Appointment.patient_id == person.id, Appointment.status.in_(scheduling.CLOSED)
    ).order_by(Appointment.scheduled_at.desc(), Appointment.id).offset(page*PAGE).limit(PAGE+1))
    return {"items":rows[:PAGE], "more":len(rows)>PAGE}


@router.get("/overview")
async def overview(db: AsyncSession = Depends(get_db), patient_email: str = Depends(get_current_patient)):
    person = await _get_own_patient(db, patient_email)
    upcoming = await _visits(db, person, select(Appointment).where(
        Appointment.patient_id == person.id, Appointment.status.notin_(scheduling.CLOSED)
    ).order_by(Appointment.scheduled_at, Appointment.id))
    past = await _history(db, person, 0)
    count = await db.scalar(select(func.count(Prescription.id)).join(Appointment).where(
        Appointment.patient_id == person.id))
    return {"upcoming":upcoming, "history":past["items"], "more":past["more"], "prescription_count":count}


@router.get("/history")
async def history(page: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                  patient_email: str = Depends(get_current_patient)):
    return await _history(db, await _get_own_patient(db, patient_email), page)


@router.get("/prescriptions")
async def prescriptions(page: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                        patient_email: str = Depends(get_current_patient), focus: uuid.UUID | None = None):
    person = await _get_own_patient(db, patient_email)
    rows = (await db.scalars(select(Prescription).join(Appointment).where(
        Appointment.patient_id == person.id).options(joinedload(Prescription.doctor))
        .order_by(*([(Prescription.id == focus).desc()] if focus else []),
                  Prescription.created_at.desc(), Prescription.id).offset(page*PAGE).limit(PAGE+1))).all()
    items = [PrescriptionOutWithDoctor.model_validate(row) for row in rows[:PAGE]]
    if items:
        db.add(AuditLog(actor_type=ActorType.PATIENT, action="READ_PRESCRIPTION_PAGE",
                        entity_type="Patient", entity_id=person.id,
                        details={"prescription_ids":[str(i.id) for i in items]}))
        await db.commit()
    return {"items":items, "more":len(rows)>PAGE}


@router.get("/records")
async def record_page(page: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                      patient_email: str = Depends(get_current_patient), focus: uuid.UUID | None = None):
    person = await _get_own_patient(db, patient_email)
    records = select(ServiceRecord).filter_by(patient_id=person.id)
    if focus:
        records = records.order_by((ServiceRecord.id == focus).desc())
    rows = (await db.scalars(records.order_by(ServiceRecord.created_at.desc(), ServiceRecord.id)
                             .offset(page * PAGE).limit(PAGE + 1))).all()
    submitted = (await db.scalars(select(Checklist).options(selectinload(Checklist.items))
        .filter_by(patient_id=person.id, submitted=True)
        .order_by(Checklist.submitted_at.desc(), Checklist.id)
        .offset(page * PAGE).limit(PAGE + 1))).all()
    return {
        "items": [ServiceRecordOut.model_validate(r) for r in rows[:PAGE]],
        "checklists": [ChecklistOut.model_validate(c) for c in submitted[:PAGE]],
        "more": len(rows) > PAGE or len(submitted) > PAGE,
    }


@router.get("/appointments", response_model=list[PatientAppointmentOut])
async def list_my_appointments(
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    result = await db.execute(
        select(Appointment)
        .options(
            selectinload(Appointment.doctor),
            selectinload(Appointment.clinical_service),
            selectinload(Appointment.prescriptions),
        )
        .where(Appointment.patient_id == patient.id)
        .order_by(Appointment.scheduled_at.desc())
    )
    appts = result.scalars().all()
    rec_result = await db.execute(
        select(ServiceRecord.appointment_id, ServiceRecord.id).where(
            ServiceRecord.patient_id == patient.id,
            ServiceRecord.appointment_id.isnot(None),
        )
    )
    rec_by_apt = {row[0]: row[1] for row in rec_result.all()}
    return [
        _apt_to_patient_out(apt, patient, record_id=rec_by_apt.get(apt.id))
        for apt in appts
    ]


@router.get("/service-records", response_model=list[ServiceRecordOut])
async def list_my_service_records(
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    result = await db.execute(
        select(ServiceRecord)
        .where(ServiceRecord.patient_id == patient.id)
        .order_by(ServiceRecord.created_at.desc())
    )
    return [ServiceRecordOut.model_validate(r) for r in result.scalars().all()]


@router.get("/appointments/{appointment_id}/intake-summary", response_model=IntakeSummaryOut)
async def get_my_intake_summary(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    from core.encryption import decrypt_json
    patient = await _get_own_patient(db, patient_email)
    apt = await _patient_own_appointment(db, patient, appointment_id)
    intake_result = await db.execute(
        select(IntakeSubmission).where(IntakeSubmission.appointment_id == apt.id)
    )
    intake = intake_result.scalar_one_or_none()
    if not intake:
        raise HTTPException(status_code=404, detail="Intake not yet submitted")
    summary_data = decrypt_json(intake.structured_summary)
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.PATIENT,
        action="READ_OWN_INTAKE",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": patient_email},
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


@router.get("/appointments/{appointment_id}/prescriptions", response_model=list[PrescriptionOutWithDoctor])
async def list_my_prescriptions(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    apt = await _patient_own_appointment(db, patient, appointment_id)
    result = await db.execute(
        select(Prescription)
        .options(selectinload(Prescription.doctor))
        .where(Prescription.appointment_id == apt.id)
    )
    items = [
        PrescriptionOutWithDoctor(
            id=p.id,
            appointment_id=p.appointment_id,
            doctor_id=p.doctor_id,
            medication_name=p.medication_name,
            dosage=p.dosage,
            frequency=p.frequency,
            duration=p.duration,
            prescription_text=p.prescription_text,
            checklist_tests=p.checklist_tests,
            status=p.status.value,
            notes=p.notes,
            storage_url=p.storage_url,
            created_at=p.created_at,
            updated_at=p.updated_at,
            doctor=DoctorOut.model_validate(p.doctor) if p.doctor else None,
        )
        for p in result.scalars().all()
    ]
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.PATIENT,
        action="VIEW_OWN_PRESCRIPTIONS",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": patient_email},
    ))
    await db.commit()
    return items


def _apt_to_patient_out(
    apt: Appointment,
    patient: Patient,
    *,
    record_id: uuid.UUID | None = None,
) -> PatientAppointmentOut:
    """Convert an Appointment to the frontend-compatible PatientAppointmentOut shape."""
    tz = ZoneInfo(settings.clinic_timezone)
    today = datetime.now(tz).date()
    sched = apt.scheduled_at if apt.scheduled_at.tzinfo else apt.scheduled_at.replace(tzinfo=timezone.utc)
    sched_local = sched.astimezone(tz)
    day_offset = (sched_local.date() - today).days
    time_str = sched_local.strftime("%H:%M")

    kind = apt.service_type or ("service" if apt.clinical_service_id else "consult")
    svc = getattr(apt, "clinical_service", None)
    if svc is not None:
        title = svc.name
        provider = apt.doctor.full_name if apt.doctor else "Verdant Diagnostics"
        dept = svc.department
        duration = svc.duration or "45 min"
        location = "Diagnostics Wing · Level 2"
    elif apt.doctor:
        title = f"{apt.doctor.full_name} · {apt.doctor.specialty or 'Consultation'}"
        provider = apt.doctor.full_name
        dept = apt.doctor.specialty or "General Medicine"
        duration = "45 min"
        location = "In-clinic · Suite 12"
    else:
        title = "Clinical Service"
        provider = "Verdant Diagnostics"
        dept = "Diagnostics"
        duration = "30 min"
        location = "Diagnostics Wing · Level 2"

    if apt.ends_at:
        duration = f"{int((scheduling.utc(apt.ends_at) - sched).total_seconds() / 60)} min"
    rxs = getattr(apt, "prescriptions", None) or []
    prescription_id = rxs[0].id if rxs else None

    return PatientAppointmentOut(
        intake_state=apt.intake_state,
        id=apt.id,
        doctor_id=apt.doctor_id,
        clinical_service_id=apt.clinical_service_id,
        scheduled_at=sched,
        clinic_timezone=settings.clinic_timezone,
        kind=kind,
        title=title,
        provider=provider,
        dept=dept,
        day_offset=day_offset,
        time=time_str,
        duration=duration,
        location=location,
        status=apt.status.value,
        note=apt.ref_code,
        ref_code=apt.ref_code,
        has_record=record_id is not None or prescription_id is not None,
        record_id=record_id,
        prescription_id=prescription_id,
        created_at=apt.created_at,
    )


# ── Patient Registration ───────────────────────────────────────

@router.post("/register", response_model=PatientTokenResponse, status_code=201)
async def register_patient(body: PatientRegisterRequest, db: AsyncSession = Depends(get_db)):
    email = body.email.strip().lower()
    expected_doc = (settings.doctor_email or "").strip().lower()
    if is_master_account(email) or (expected_doc and email == expected_doc):
        raise HTTPException(status_code=403, detail="Reserved clinic email cannot self-register as patient")
    staff_match = await db.execute(select(StaffUser.id).where(func.lower(StaffUser.email) == email))
    if staff_match.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Staff email cannot self-register as patient")

    result = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Email already registered")

    patient = Patient(
        id=uuid.uuid4(),
        email=email,
        full_name=body.full_name.strip(),
        password_hash=await hash_password_async(body.password),
    )
    db.add(patient)
    await db.commit()
    await db.refresh(patient)

    token = create_patient_access_token(subject=patient.email, amr="password")
    return PatientTokenResponse(
        access_token=token, patient_id=patient.id, full_name=patient.full_name,
    )


# ── Appointment Booking, Reschedule & Cancel ──────────────────

_CANCELLED_STATES = scheduling.CANCELLED


def _parse_clinic_slot_to_utc(scheduled_date: date, time_slot: str) -> tuple[datetime, datetime.time]:
    try:
        parsed_time = datetime.strptime(time_slot.strip(), "%H:%M").time()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid time format. Use HH:MM")
    tz = ZoneInfo(settings.clinic_timezone)
    local_dt = datetime.combine(scheduled_date, parsed_time, tzinfo=tz)
    if local_dt <= datetime.now(tz):
        raise HTTPException(status_code=400, detail="Cannot schedule in the past")
    return local_dt.astimezone(timezone.utc), parsed_time


async def _replay(db, patient, body, signature):
    existing = await db.scalar(select(Appointment).where(
        Appointment.patient_id == patient.id, Appointment.request_id == body.request_id
    ).options(selectinload(Appointment.doctor), selectinload(Appointment.clinical_service),
              selectinload(Appointment.prescriptions)))
    if existing is None:
        return None
    if existing.booking_signature != signature:
        raise HTTPException(409, "Booking request ID already used for another selection")
    record = await db.scalar(select(ServiceRecord.id).where(ServiceRecord.appointment_id == existing.id))
    return _apt_to_patient_out(existing, patient, record_id=record)


@router.post("/appointments", response_model=PatientAppointmentOut, status_code=201)
async def book_appointment(
    body: PatientBookAppointmentRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    if body.doctor_id is None and body.clinical_service_id is None:
        raise HTTPException(status_code=400, detail="Either doctor_id or clinical_service_id is required")

    signature = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    await db.scalar(select(Patient.id).where(Patient.id == patient.id).with_for_update())
    if body.request_id:
        replay = await _replay(db, patient, body, signature)
        if replay:
            return replay
    scheduled_dt, slot_time = _parse_clinic_slot_to_utc(body.scheduled_date, body.time_slot)
    svc = await scheduling.service_for(db, body.clinical_service_id, lock=True)
    claimed_slot, ends_at = await scheduling.claim(
        db, patient.id, body.scheduled_date, slot_time, body.doctor_id, svc, body.slot_id)
    resolved_doc_id = claimed_slot.doctor_id

    service_kind = "service" if svc is not None else "consult"
    apt = Appointment(
        id=uuid.uuid4(),
        patient_id=patient.id,
        doctor_id=resolved_doc_id,
        clinical_service_id=svc.id if svc else None,
        service_type=service_kind,
        time_slot_id=claimed_slot.id,
        ends_at=ends_at,
        resource_key=scheduling.resource(svc),
        request_id=body.request_id,
        booking_signature=signature,
        scheduled_at=scheduled_dt,
        status=AppointmentStatus.PENDING_INTAKE,
        ref_code=generate_ref_code(),
        calendly_event_uuid=f"portal-{uuid.uuid4()}",
    )
    db.add(apt)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Selected time slot is already booked")

    created_record: ServiceRecord | None = None
    if svc is not None:
        created_record = ServiceRecord(
            id=uuid.uuid4(),
            patient_id=patient.id,
            appointment_id=apt.id,
            clinical_service_id=svc.id,
            doctor_id=resolved_doc_id,
            service_name=svc.name,
            department=svc.department,
            booking_date=body.scheduled_date,
            time_slot=body.time_slot,
            status=ServiceRecordStatus.BOOKED,
            notes=body.notes,
        )
        db.add(created_record)

    intake_cl = Checklist(
        id=uuid.uuid4(),
        patient_id=patient.id,
        appointment_id=apt.id,
        doctor_id=resolved_doc_id,
        title="Pre-Visit Clinical Intake",
        assigned_for=svc.name if svc else "Consultation Preparation",
        relative_deadline=True,
        due_date=scheduled_dt - timedelta(hours=24),
        submitted=False,
    )
    db.add(intake_cl)
    db.add(BookingAction(appointment_id=apt.id, kind="intake"))
    if calendar_client.configured:
        db.add(BookingAction(appointment_id=apt.id, kind="calendar"))
    await db.flush()
    for pos, (label, req, ph) in enumerate([
        ("Chief complaint / reason for visit", True, "Describe primary symptoms or goals"),
        ("Current medications & dosages", True, "List medications or write None"),
        ("Known drug or food allergies", True, "List allergies or write None known"),
    ]):
        db.add(ChecklistItem(
            id=uuid.uuid4(),
            checklist_id=intake_cl.id,
            position=pos,
            label=label,
            required=req,
            placeholder=ph,
        ))

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.PATIENT,
        action="BOOK_APPOINTMENT",
        entity_type="Appointment",
        entity_id=apt.id,
        details={
            "by": patient_email,
            "doctor_id": str(resolved_doc_id) if resolved_doc_id else None,
            "clinical_service_id": str(svc.id) if svc else None,
            "scheduled_at": scheduled_dt.isoformat(),
        },
    ))

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Selected time slot is already booked")

    loaded_apt = (
        await db.execute(
            select(Appointment)
            .options(
                selectinload(Appointment.doctor),
                selectinload(Appointment.clinical_service),
                selectinload(Appointment.prescriptions),
            )
            .where(Appointment.id == apt.id)
        )
    ).scalar_one()

    if calendar_client.configured:
        await deliver(db, apt.id)
    background_tasks.add_task(retry_due)
    await broadcast_event(
        "appointment.created",
        {
            "appointment_id": str(apt.id),
            "patient_id": str(patient.id),
            "patient_email": patient_email,
            "doctor_id": str(resolved_doc_id) if resolved_doc_id else None,
            "status": apt.status.value,
            "scheduled_at": scheduled_dt.isoformat(),
        },
        doctor_id=str(resolved_doc_id) if resolved_doc_id else None,
        patient_email=patient_email,
    )
    return _apt_to_patient_out(loaded_apt, patient, record_id=created_record.id if created_record else None)


@router.post("/appointments/{appointment_id}/cancel", response_model=PatientAppointmentOut)
async def cancel_my_appointment(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    apt = (
        await db.execute(
            select(Appointment)
            .options(
                selectinload(Appointment.doctor),
                selectinload(Appointment.clinical_service),
                selectinload(Appointment.prescriptions),
            )
            .where(Appointment.id == appointment_id, Appointment.patient_id == patient.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    if apt.status == AppointmentStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="Completed appointments cannot be cancelled")
    if apt.status in _CANCELLED_STATES:
        raise HTTPException(status_code=409, detail="Appointment is already cancelled")

    rec = await scheduling.cancel(db, apt, ActorType.PATIENT, patient_email)
    await db.commit()
    await deliver(db, apt.id)

    await broadcast_event(
        "appointment.cancelled",
        {
            "appointment_id": str(apt.id),
            "doctor_id": str(apt.doctor_id) if apt.doctor_id else None,
            "patient_email": patient_email,
        },
        doctor_id=str(apt.doctor_id) if apt.doctor_id else None,
        patient_email=patient_email,
    )
    return _apt_to_patient_out(apt, patient, record_id=rec.id if rec else None)


@router.patch("/appointments/{appointment_id}", response_model=PatientAppointmentOut)
async def reschedule_my_appointment(
    appointment_id: uuid.UUID,
    body: PatientRescheduleRequest,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    apt = (
        await db.execute(
            select(Appointment)
            .options(
                selectinload(Appointment.doctor),
                selectinload(Appointment.clinical_service),
                selectinload(Appointment.prescriptions),
            )
            .where(Appointment.id == appointment_id, Appointment.patient_id == patient.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    if apt.status == AppointmentStatus.COMPLETED or apt.status in _CANCELLED_STATES:
        raise HTTPException(status_code=409, detail=f"Cannot reschedule appointment in status {apt.status.value}")

    scheduled_dt, slot_time = _parse_clinic_slot_to_utc(body.scheduled_date, body.time_slot)

    if not apt.calendly_event_uuid.startswith(("portal-", "gcal:")):
        raise HTTPException(409, "Please reschedule this visit through its original calendar provider")
    await db.scalar(select(Patient.id).where(Patient.id == patient.id).with_for_update())
    svc = await scheduling.service_for(db, apt.clinical_service_id, lock=True)
    new_slot, end = await scheduling.claim(db, patient.id, body.scheduled_date, slot_time,
                                           apt.doctor_id, svc, body.slot_id, exclude=apt.id)
    await scheduling.release(db, apt)
    apt.time_slot_id = new_slot.id
    apt.ends_at = end
    apt.resource_key = scheduling.resource(svc)
    await db.execute(update(Checklist).where(
        Checklist.appointment_id == apt.id, Checklist.relative_deadline.is_(True),
        Checklist.submitted.is_(False)
    ).values(due_date=scheduled_dt - timedelta(hours=24)))
    if calendar_client.configured or apt.calendly_event_uuid.startswith("gcal:"):
        db.add(BookingAction(appointment_id=apt.id, kind="calendar"))

    apt.scheduled_at = scheduled_dt
    apt.warning_sent_at = None
    apt.reminder_sent_at = None
    if apt.status == AppointmentStatus.WARNED:
        apt.status = AppointmentStatus.PENDING_INTAKE
    apt.updated_at = datetime.now(timezone.utc)

    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Slot no longer available")
    rec = (
        await db.execute(select(ServiceRecord).where(ServiceRecord.appointment_id == apt.id))
    ).scalar_one_or_none()
    if rec:
        rec.booking_date = body.scheduled_date
        rec.time_slot = body.time_slot

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.PATIENT,
        action="RESCHEDULE_APPOINTMENT",
        entity_type="Appointment",
        entity_id=apt.id,
        details={"by": patient_email, "scheduled_at": scheduled_dt.isoformat()},
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Selected time slot is already booked")

    await deliver(db, apt.id)

    await broadcast_event(
        "appointment.updated",
        {
            "appointment_id": str(apt.id),
            "doctor_id": str(apt.doctor_id) if apt.doctor_id else None,
            "patient_email": patient_email,
            "scheduled_at": scheduled_dt.isoformat(),
            "status": apt.status.value,
        },
        doctor_id=str(apt.doctor_id) if apt.doctor_id else None,
        patient_email=patient_email,
    )
    return _apt_to_patient_out(apt, patient, record_id=rec.id if rec else None)


# ── Checklists ────────────────────────────────────────────────

@router.get("/checklists", response_model=list[ChecklistOut])
async def list_my_checklists(
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
    actionable: bool = False,
):
    patient = await _get_own_patient(db, patient_email)
    result = await db.execute(
        select(Checklist)
        .options(selectinload(Checklist.items))
        .where(Checklist.patient_id == patient.id,
               Checklist.appointment_id.is_(None) | Checklist.submitted.is_(True) |
               Checklist.appointment.has(Appointment.status.notin_(scheduling.CLOSED)))
        .where(Checklist.submitted.is_(False) if actionable else True)
        .order_by(Checklist.due_date.desc().nullslast())
    )
    return [ChecklistOut.model_validate(cl) for cl in result.scalars().all()]


@router.post("/checklists/{checklist_id}/submit", response_model=ChecklistOut)
async def submit_checklist(
    checklist_id: uuid.UUID,
    body: ChecklistSubmitRequest,
    db: AsyncSession = Depends(get_db),
    patient_email: str = Depends(get_current_patient),
):
    patient = await _get_own_patient(db, patient_email)
    # Match rescheduling's lock order. Recheck the link under the checklist lock.
    link = (await db.execute(select(Checklist.patient_id, Checklist.appointment_id)
                            .where(Checklist.id == checklist_id))).one_or_none()
    if not link:
        raise HTTPException(status_code=404, detail="Checklist not found")
    if link.patient_id != patient.id:
        raise HTTPException(status_code=403, detail="Forbidden")
    apt = None
    if link.appointment_id:
        apt = await db.scalar(select(Appointment).where(
            Appointment.id == link.appointment_id, Appointment.patient_id == patient.id
        ).execution_options(populate_existing=True).with_for_update())
        if not apt or apt.status in scheduling.CLOSED:
            raise HTTPException(409, "This appointment is closed")
    checklist = await db.scalar(select(Checklist).options(selectinload(Checklist.items)).where(
        Checklist.id == checklist_id, Checklist.patient_id == patient.id,
        Checklist.appointment_id == link.appointment_id,
    ).execution_options(populate_existing=True).with_for_update())
    if not checklist or checklist.submitted:
        raise HTTPException(status_code=409, detail="Checklist changed or already submitted")

    by_id = {str(item.id): item for item in checklist.items}
    answers = {}
    for entry in body.items:
        key = str(entry.get("id"))
        if key not in by_id or key in answers:
            raise HTTPException(400, "Invalid or repeated checklist item")
        value = entry.get("value", "")
        done = entry.get("done", False)
        if not isinstance(value, str) or not isinstance(done, bool):
            raise HTTPException(400, "Invalid answer")
        answers[key] = (done, value.strip())
    for key, item in by_id.items():
        done, value = answers.get(key, (False, ""))
        if item.required and (not done or not value):
            raise HTTPException(400, f"Answer required: {item.label}")
    for key, (done, value) in answers.items():
        by_id[key].done, by_id[key].value = done, value

    now = datetime.now(timezone.utc)
    checklist.submitted = True
    checklist.submitted_at = now

    linked_doc_id = checklist.doctor_id
    if apt:
        await db.flush()
        outstanding = await db.scalar(select(Checklist.id).where(
            Checklist.appointment_id == apt.id, Checklist.submitted.is_(False)).limit(1))
        if not outstanding and apt.status in (AppointmentStatus.PENDING_INTAKE, AppointmentStatus.WARNED):
            apt.intake_state = "complete"
            apt.status = AppointmentStatus.COMPLIANT
            apt.updated_at = now
            linked_doc_id = apt.doctor_id

    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.PATIENT,
        action="SUBMIT_CHECKLIST",
        entity_type="Checklist",
        entity_id=checklist.id,
        details={"by": patient_email, "appointment_id": str(checklist.appointment_id) if checklist.appointment_id else None},
    ))
    await db.commit()

    await broadcast_event(
        "checklist.submitted",
        {
            "checklist_id": str(checklist.id),
            "appointment_id": str(checklist.appointment_id) if checklist.appointment_id else None,
            "patient_id": str(patient.id),
            "patient_email": patient_email,
            "doctor_id": str(linked_doc_id) if linked_doc_id else None,
        },
        doctor_id=str(linked_doc_id) if linked_doc_id else None,
        patient_email=patient_email,
    )
    return ChecklistOut.model_validate(checklist)
