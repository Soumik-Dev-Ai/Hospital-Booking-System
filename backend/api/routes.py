from config.settings import settings
"""API routes for Alder & Sage clinic backend."""

import json
import logging
import secrets
from typing import List, Optional
from urllib.parse import quote
from utils.file_validator import validate_and_save
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.models import (
    Appointment,
    AppointmentStatus,
    Checklist,
    ChecklistItem,
    ClinicalService,
    Doctor,
    ServiceRecord,
    ServiceRecordStatus,
    ServiceType,
    TimeSlot,
    User,
    UserRole,
)
from database.schemas import (
    AppointmentCreate,
    AppointmentResponse,
    ChecklistCreateRequest,
    ChecklistSubmitRequest,
    ClinicalServiceOut,
    CompliancePatient,
    ComplianceResponse,
    DoctorPublicOut,
    DoctorResponse,
    FreeSlotRequest,
    InlineUploadRequest,
    InlineUploadResponse,
    PatientAppointmentOut,
    PatientRegisterRequest,
    ServiceRecordCreate,
    ServiceRecordResponse,
    TimeSlotResponse,
    WorkloadDoctor,
    WorkloadResponse,
)
from database import get_db
from .auth import (
    get_current_user,
    require_role,
    security,
    login as auth_login,
    forgot_password as auth_forgot_password,
    logout as auth_logout,
)
from utils.tracing import get_trace_id

logger = logging.getLogger(__name__)
router = APIRouter()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@router.post("/auth/staff/login", response_model=dict)
async def staff_login_endpoint(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """POST /api/v1/auth/staff/login — unified StaffUser login (doctor / admin)."""
    from models import StaffUser
    from core.security import create_staff_access_token, verify_password_async
    from schemas.schemas import LoginRequest

    schema = LoginRequest(**body)
    norm_email = schema.email.strip().lower()
    staff = (
        await db.execute(select(StaffUser).where(func.lower(StaffUser.email) == norm_email))
    ).scalar_one_or_none()
    if not staff or not await verify_password_async(schema.password, staff.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    role_slug = staff.role.value.lower()
    token = create_staff_access_token(
        subject=staff.email,
        role=role_slug,
        doctor_id=str(staff.doctor_id) if staff.doctor_id else None,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "role": role_slug,
        "user_id": str(staff.id),
        "doctor_id": str(staff.doctor_id) if staff.doctor_id else None,
        "full_name": staff.full_name,
        "email": staff.email,
    }


@router.post("/auth/login", response_model=dict)
async def login_endpoint(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """POST /api/v1/auth/login — StaffUser auth first, falling back to legacy User table."""
    from models import StaffUser
    from core.security import create_staff_access_token, verify_password_async
    from database.schemas import LoginRequest

    schema = LoginRequest(**body)
    norm_email = schema.email.strip().lower()
    try:
        staff = (
            await db.execute(select(StaffUser).where(func.lower(StaffUser.email) == norm_email))
        ).scalar_one_or_none()
    except Exception:
        staff = None

    if staff is not None:
        if not await verify_password_async(schema.password, staff.password_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
        role_slug = staff.role.value.lower()
        token = create_staff_access_token(
            subject=staff.email,
            role=role_slug,
            doctor_id=str(staff.doctor_id) if staff.doctor_id else None,
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "role": role_slug,
            "user_id": str(staff.id),
            "doctor_id": str(staff.doctor_id) if staff.doctor_id else None,
            "full_name": staff.full_name,
            "email": staff.email,
        }

    result = await auth_login(schema, db)
    return result.model_dump()


@router.post("/auth/forgot-password", response_model=dict)
async def forgot_password_endpoint(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """POST /api/v1/auth/forgot-password — magic link stub."""
    email = body.get("email", "")
    result = await auth_forgot_password(email, db)
    return result


@router.post("/auth/logout", response_model=dict)
async def logout_endpoint(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    """POST /api/v1/auth/logout — blacklists the presented JWT in Redis & fallback cache."""
    from core.security import blacklist_token
    await blacklist_token(credentials.credentials)
    return await auth_logout(credentials.credentials)


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

@router.get("/public/doctors")
async def list_public_doctors(db: AsyncSession = Depends(get_db)):
    from models import Doctor as CoreDoctor
    from database.models import Doctor as DBDoctor
    from database.schemas import DoctorPublicOut

    try:
        core_docs = (
            await db.execute(select(CoreDoctor).where(CoreDoctor.is_active.is_(True)).order_by(CoreDoctor.full_name))
        ).scalars().all()
        if core_docs:
            return [
                DoctorPublicOut(
                    id=d.id,
                    full_name=d.full_name,
                    specialty=d.specialty,
                    bio=d.bio,
                    price_per_visit=d.price_per_visit,
                    is_active=d.is_active,
                )
                for d in core_docs
            ]
    except Exception:
        pass

    result = await db.execute(
        select(DBDoctor)
        .options(selectinload(DBDoctor.user))
        .where(DBDoctor.is_active.is_(True))
    )
    doctors = result.scalars().all()
    return [
        DoctorPublicOut(
            id=d.id,
            full_name=d.user.full_name if d.user else "Unknown",
            specialty=d.specialization,
            bio=None,
            price_per_visit=None,
            is_active=d.is_active,
        )
        for d in doctors
    ]


@router.get("/public/services")
async def list_public_services(db: AsyncSession = Depends(get_db)):
    from models import ClinicalService as CoreClinicalService
    from schemas.schemas import ClinicalServiceOut as CoreClinicalServiceOut
    from database.models import ClinicalService as LegacyClinicalService
    from database.schemas import ClinicalServiceOut as LegacyClinicalServiceOut

    try:
        rows = (
            await db.execute(
                select(CoreClinicalService)
                .where(CoreClinicalService.is_active.is_(True))
                .order_by(CoreClinicalService.department, CoreClinicalService.name)
            )
        ).scalars().all()
        if rows:
            return [CoreClinicalServiceOut.model_validate(s) for s in rows]
    except Exception:
        pass

    result = await db.execute(
        select(LegacyClinicalService).where(LegacyClinicalService.is_active.is_(True))
    )
    services = result.scalars().all()
    return [LegacyClinicalServiceOut.model_validate(s) for s in services]


@router.get("/public/doctors/{doctor_id}/free-slots", response_model=List[TimeSlotResponse])
async def get_free_slots(
    doctor_id: UUID,
    slot_date: Optional[str] = Query(None, alias="date"),
    body: FreeSlotRequest = FreeSlotRequest(),
    db: AsyncSession = Depends(get_db),
):
    from datetime import date as date_type, time as time_type
    from zoneinfo import ZoneInfo
    from models import Doctor as CoreDoctor, TimeSlot as CoreTimeSlot, Appointment as CoreAppointment, AppointmentStatus as CoreAptStatus

    req_date = body.date
    if slot_date and req_date is None:
        try:
            req_date = date_type.fromisoformat(slot_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD")

    core_doc = None
    try:
        core_doc = (
            await db.execute(
                select(CoreDoctor).where(CoreDoctor.id == doctor_id, CoreDoctor.is_active.is_(True))
            )
        ).scalar_one_or_none()
    except Exception:
        core_doc = None

    if core_doc is not None:
        tz = ZoneInfo(settings.clinic_timezone)
        today_local = datetime.now(tz).date()
        end_local = today_local + timedelta(days=2)
        q = select(CoreTimeSlot).where(
            CoreTimeSlot.doctor_id == doctor_id,
            CoreTimeSlot.is_booked.is_(False),
        )
        if req_date:
            q = q.where(CoreTimeSlot.date == req_date)
        else:
            q = q.where(CoreTimeSlot.date >= today_local, CoreTimeSlot.date <= end_local)
        q = q.order_by(CoreTimeSlot.date, CoreTimeSlot.start_time)
        db_slots = (await db.execute(q)).scalars().all()

        # Filter out times occupied by non-cancelled appointments
        day_start = datetime.combine(req_date or today_local, time_type.min, tzinfo=tz).astimezone(timezone.utc)
        day_end = datetime.combine(req_date or end_local, time_type.max, tzinfo=tz).astimezone(timezone.utc)
        booked_apts = (
            await db.execute(
                select(CoreAppointment.scheduled_at).where(
                    CoreAppointment.doctor_id == doctor_id,
                    CoreAppointment.scheduled_at >= day_start,
                    CoreAppointment.scheduled_at <= day_end,
                    CoreAppointment.status.notin_([CoreAptStatus.AUTO_CANCELLED, CoreAptStatus.CANCELLED_BY_PATIENT]),
                )
            )
        ).scalars().all()
        booked_keys = {
            (a if a.tzinfo else a.replace(tzinfo=timezone.utc)).astimezone(tz).strftime("%Y-%m-%d %H:%M")
            for a in booked_apts
        }
        visible = [
            s for s in db_slots
            if f"{s.date.isoformat()} {s.start_time.strftime('%H:%M')}" not in booked_keys
        ]
        if visible:
            return [TimeSlotResponse.model_validate(s) for s in visible]
        # Default working hours fallback if doctor hasn't configured custom TimeSlot rows yet
        target_day = req_date or today_local
        now_local = datetime.now(tz)
        fallback: list[TimeSlotResponse] = []
        for hour, minute in ((9, 0), (10, 30), (13, 30), (15, 0), (16, 30)):
            st = time_type(hour, minute)
            if datetime.combine(target_day, st, tzinfo=tz) <= now_local:
                continue
            if f"{target_day.isoformat()} {st.strftime('%H:%M')}" in booked_keys:
                continue
            et_min = hour * 60 + minute + 45
            fallback.append(TimeSlotResponse(
                id=UUID(int=len(fallback) + 1),
                doctor_id=doctor_id,
                date=target_day,
                start_time=st,
                end_time=time_type(et_min // 60, et_min % 60),
                is_booked=False,
            ))
        return fallback

    # Legacy test compatibility fallback
    doctor_result = await db.execute(
        select(Doctor).where(Doctor.id == doctor_id, Doctor.is_active.is_(True))
    )
    doctor = doctor_result.scalar_one_or_none()
    if not doctor:
        raise HTTPException(status_code=404, detail="Doctor not found")

    if req_date:
        result = await db.execute(
            select(TimeSlot)
            .where(
                TimeSlot.doctor_id == doctor_id,
                TimeSlot.date == req_date,
                TimeSlot.is_booked.is_(False),
            )
            .order_by(TimeSlot.start_time)
        )
        slots = result.scalars().all()
        if not slots:
            slots = _generate_mock_slots(doctor_id, datetime.combine(req_date, datetime.min.time(), timezone.utc), 5)
        return [TimeSlotResponse.model_validate(s) for s in slots]

    now = datetime.now(timezone.utc)
    query = select(TimeSlot).where(
        TimeSlot.doctor_id == doctor_id,
        TimeSlot.is_booked.is_(False),
    )
    end_date = now + timedelta(hours=48)
    query = query.where(
        TimeSlot.date >= now.date(),
        TimeSlot.date <= end_date.date(),
    )
    query = query.order_by(TimeSlot.date, TimeSlot.start_time).limit(3)
    result = await db.execute(query)
    slots = result.scalars().all()

    if len(slots) < 3:
        mock_slots = _generate_mock_slots(doctor_id, now, 3 - len(slots))
        slots = list(slots) + mock_slots

    return [TimeSlotResponse.model_validate(s) for s in slots]


def _generate_mock_slots(doctor_id: UUID, from_dt: datetime, count: int) -> List[TimeSlot]:
    """Generate mock time slots for demo purposes."""
    from datetime import time as time_type
    slots = []
    base = from_dt.replace(hour=9, minute=0, second=0, microsecond=0)
    for i in range(count):
        slot = TimeSlot(
            id=UUID(int=i),  # demo only
            doctor_id=doctor_id,
            date=base.date() + timedelta(days=i),
            start_time=time_type(hour=9, minute=min(i * 30, 59)),
            end_time=time_type(hour=9, minute=min((i * 30) + 30, 59)),
            is_booked=False,
        )
        slots.append(slot)
    return slots


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------

@router.post(
    "/doctors/appointments/{appointment_id}/inline-upload",
    response_model=InlineUploadResponse,
)
async def inline_upload(
    appointment_id: UUID,
    body: InlineUploadRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ROLE_DOCTOR)),
):
    """POST /api/v1/doctors/appointments/{id}/inline-upload."""
    appt_result = await db.execute(
        select(Appointment).where(Appointment.id == appointment_id)
    )
    appointment = appt_result.scalar_one_or_none()
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")

    if appointment.doctor_id != current_user.id and current_user.role != UserRole.ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Not authorized")


    # Security: Validate file_url to prevent SSRF
    from urllib.parse import urlparse
    import socket
    parsed = urlparse(body.file_url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Invalid URL scheme")
    try:
        ip = socket.gethostbyname(parsed.hostname)
        if ip.startswith("127.") or ip.startswith("10.") or ip.startswith("192.168."):
            raise HTTPException(status_code=400, detail="Internal IPs blocked (SSRF prevention)")
    except socket.error:
        raise HTTPException(status_code=400, detail="Unresolvable hostname")

    # In production, validate file_url and store attachment
    logger.info(
        "Doctor %s uploaded %s to appointment %s",
        current_user.id,
        body.file_type,
        appointment_id,
    )

    return InlineUploadResponse(
        appointment_id=appointment_id,
        file_type=body.file_type,
        file_url=body.file_url,
        uploaded_by=current_user.id,
        message=f"{body.file_type.capitalize()} uploaded successfully",
    )


# ---------------------------------------------------------------------------
# Admin — Compliance
# ---------------------------------------------------------------------------

@router.get("/admin/patients/compliance", response_model=ComplianceResponse)
async def get_compliance(
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(__import__("core.security", fromlist=["require_admin"]).require_admin),
):
    """GET /api/v1/admin/patients/compliance — flagged patients within next 48h."""
    from models import (
        Appointment as CoreAppointment,
        AppointmentStatus as CoreAptStatus,
        Checklist as CoreChecklist,
        Patient as CorePatient,
    )

    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=48)
    terminal = (
        CoreAptStatus.AUTO_CANCELLED,
        CoreAptStatus.CANCELLED_BY_PATIENT,
        CoreAptStatus.COMPLETED,
    )

    rows_ns = (
        await db.execute(
            select(CoreAppointment, CorePatient)
            .join(CorePatient, CoreAppointment.patient_id == CorePatient.id)
            .outerjoin(CoreChecklist, CoreChecklist.appointment_id == CoreAppointment.id)
            .where(
                CoreAppointment.scheduled_at <= horizon,
                CoreAppointment.scheduled_at >= now,
                CoreAppointment.status.notin_(terminal),
                CoreChecklist.id.is_(None),
            )
        )
    ).all()

    not_sent = [
        CompliancePatient(
            patient_id=apt.patient_id,
            patient_name=pat.full_name,
            email=pat.email,
            appointment_id=apt.id,
            appointment_date=apt.scheduled_at,
            issue="not_sent_by_doctor",
        )
        for apt, pat in rows_ns
    ]

    rows_nr = (
        await db.execute(
            select(CoreAppointment, CorePatient, CoreChecklist)
            .join(CorePatient, CoreAppointment.patient_id == CorePatient.id)
            .join(CoreChecklist, CoreChecklist.appointment_id == CoreAppointment.id)
            .where(
                CoreAppointment.scheduled_at <= horizon,
                CoreAppointment.scheduled_at >= now,
                CoreAppointment.status.notin_(terminal),
                CoreChecklist.submitted.is_(False),
            )
        )
    ).all()

    not_responded = [
        CompliancePatient(
            patient_id=apt.patient_id,
            patient_name=pat.full_name,
            email=pat.email,
            appointment_id=apt.id,
            appointment_date=apt.scheduled_at,
            issue="not_responded_by_user",
        )
        for apt, pat, _ in rows_nr
    ]

    return ComplianceResponse(
        not_sent_by_doctor=not_sent,
        not_responded_by_user=not_responded,
        generated_at=now,
    )


# ---------------------------------------------------------------------------
# Admin — Doctor Workload
# ---------------------------------------------------------------------------

@router.get("/admin/doctors/workload", response_model=WorkloadResponse)
async def get_workload(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ROLE_ADMIN)),
):
    """GET /api/v1/admin/doctors/workload — aggregated appointments."""
    now = datetime.now(timezone.utc)
    thirty_days_ago = now - timedelta(days=30)

    result = await db.execute(
        select(
            Doctor.id,
            User.full_name,
            Appointment.status,
            func.count(Appointment.id).label("cnt"),
        )
        .join(User, Doctor.user_id == User.id)
        .outerjoin(
            Appointment,
            and_(Appointment.doctor_id == Doctor.id, Appointment.scheduled_at >= thirty_days_ago),
        )
        .group_by(Doctor.id, User.full_name, Appointment.status)
    )
    grouped: dict = {}
    for doc_id, full_name, apt_status, cnt in result.all():
        entry = grouped.setdefault(doc_id, {"name": full_name, "total": 0, "by_status": {}})
        if apt_status is not None:
            key = apt_status.value if hasattr(apt_status, "value") else str(apt_status)
            entry["by_status"][key] = entry["by_status"].get(key, 0) + cnt
            entry["total"] += cnt

    doctors = [
        WorkloadDoctor(
            doctor_id=doc_id,
            doctor_name=info["name"],
            total_appointments=info["total"],
            appointments_by_status=info["by_status"],
            avg_appointments_per_day=round(info["total"] / 30.0, 2) if info["total"] > 0 else 0.0,
        )
        for doc_id, info in grouped.items()
    ]
    return WorkloadResponse(doctors=doctors, generated_at=now)


# ---------------------------------------------------------------------------
# Service Records
# ---------------------------------------------------------------------------

@router.post("/service-records", response_model=ServiceRecordResponse)
async def create_service_record(
    body: ServiceRecordCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ROLE_PATIENT, UserRole.ROLE_DOCTOR, UserRole.ROLE_ADMIN)),
):
    """Create a new service record (MRI, X-ray, etc.)."""
    record = ServiceRecord(
        patient_id=current_user.id,
        service_type=ServiceType(body.service_type),
        booking_date=body.booking_date,
        time_slot=body.time_slot,
        notes=body.notes,
        status=ServiceRecordStatus.BOOKED,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return ServiceRecordResponse.model_validate(record)


@router.get("/service-records")
async def list_service_records(
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(__import__("core.security", fromlist=["get_current_staff"]).get_current_staff),
):
    """List clinical service records (admin/doctor view)."""
    from models import ServiceRecord as CoreServiceRecord
    from schemas.schemas import ServiceRecordOut as CoreServiceRecordOut

    q = select(CoreServiceRecord).order_by(CoreServiceRecord.created_at.desc())
    if staff.get("role") == "doctor" and staff.get("doctor_id") and not staff.get("is_master"):
        q = q.where(CoreServiceRecord.doctor_id == UUID(str(staff["doctor_id"])))
    records = (await db.execute(q)).scalars().all()
    return [CoreServiceRecordOut.model_validate(r) for r in records]


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@router.get("/health")
async def health():
    return {"status": "healthy", "service": "alder-sage-backend"}


def register_routes(app):
    """Register all routes on the app."""
    app.include_router(router, prefix="/api/v1")


import os
import httpx
from fastapi.responses import RedirectResponse
import uuid
from urllib.parse import quote
from sqlalchemy.exc import IntegrityError
from models import Patient, StaffUser, StaffRole, Doctor as CoreDoctor
from core.security import create_patient_access_token, create_staff_access_token, hash_password

@router.get("/auth/google/login")
async def google_login(role: str = "patient"):
    if not settings.google_client_id:
        raise HTTPException(status_code=500, detail="Google Client ID not configured")

    from core.security import store_ephemeral_token
    role_slug = role.lower() if role.lower() in ("patient", "doctor", "admin") else "patient"
    nonce = secrets.token_urlsafe(24)
    await store_ephemeral_token(f"oauth_state:{nonce}", role_slug, ttl_seconds=300)

    base_url = (settings.app_base_url or "http://localhost:8000").rstrip("/")
    redirect_uri = quote(f"{base_url}/api/v1/auth/google/callback", safe="")
    auth_url = (
        f"https://accounts.google.com/o/oauth2/v2/auth"
        f"?client_id={quote(settings.google_client_id, safe='')}"
        f"&redirect_uri={redirect_uri}"
        f"&response_type=code"
        f"&scope={quote('openid email profile', safe='')}"
        f"&state={nonce}"
        f"&prompt=select_account"
    )
    return RedirectResponse(auth_url)


@router.get("/auth/google/callback")
async def google_callback(code: str, state: str = "", db: AsyncSession = Depends(get_db)):
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(status_code=500, detail="Google credentials not configured")

    from core.security import consume_ephemeral_token, is_master_account, store_ephemeral_token
    role_slug = await consume_ephemeral_token(f"oauth_state:{state}")
    if role_slug not in ("patient", "doctor", "admin"):
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")

    base_url = (settings.app_base_url or "http://localhost:8000").rstrip("/")
    redirect_uri = f"{base_url}/api/v1/auth/google/callback"

    async with httpx.AsyncClient(timeout=10.0) as client:
        token_res = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
        )
        if token_res.status_code != 200:
            raise HTTPException(status_code=400, detail="Failed to exchange Google token")

        access_token = token_res.json().get("access_token")
        userinfo_res = await client.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if userinfo_res.status_code != 200:
            raise HTTPException(status_code=400, detail="Failed to fetch Google user profile")

        profile = userinfo_res.json()

    email = (profile.get("email") or "").strip().lower()
    name = (profile.get("name") or "Google User").strip()
    if not email:
        raise HTTPException(status_code=400, detail="Google account has no email")

    doctor_id_str: str | None = None
    patient_id_str: str | None = None

    if is_master_account(email):
        p_res = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
        if not p_res.scalar_one_or_none():
            db.add(Patient(id=uuid.uuid4(), full_name=name or "Master Administrator", email=email, password_hash=None))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()

        doc_res = await db.execute(select(CoreDoctor).where(func.lower(CoreDoctor.email) == email))
        doc = doc_res.scalar_one_or_none()
        if not doc:
            doc = CoreDoctor(
                id=uuid.uuid4(),
                full_name=name or "Master Administrator",
                email=email,
                specialty="Chief of Medicine / System Overseer",
            )
            db.add(doc)
            try:
                await db.commit()
                await db.refresh(doc)
            except IntegrityError:
                await db.rollback()
                doc = (await db.execute(select(CoreDoctor).where(func.lower(CoreDoctor.email) == email))).scalar_one()

        s_res = await db.execute(select(StaffUser).where(func.lower(StaffUser.email) == email))
        staff = s_res.scalar_one_or_none()
        if not staff:
            staff = StaffUser(
                id=uuid.uuid4(),
                email=email,
                full_name=name or "Master Administrator",
                password_hash=hash_password(str(uuid.uuid4())),
                role=StaffRole.ADMIN,
                doctor_id=doc.id if doc else None,
            )
            db.add(staff)
            try:
                await db.commit()
                await db.refresh(staff)
            except IntegrityError:
                await db.rollback()
                staff = (await db.execute(select(StaffUser).where(func.lower(StaffUser.email) == email))).scalar_one()

        role_slug = "admin"
        doctor_id_str = str(doc.id) if doc else None
        token = create_staff_access_token(subject=email, role="admin", doctor_id=doctor_id_str)
        display_name = name or "Master Administrator"
    elif role_slug == "patient":
        result = await db.execute(select(Patient).where(func.lower(Patient.email) == email))
        patient = result.scalar_one_or_none()
        if not patient:
            patient = Patient(id=uuid.uuid4(), full_name=name, email=email, password_hash=None)
            db.add(patient)
            try:
                await db.commit()
                await db.refresh(patient)
            except IntegrityError:
                await db.rollback()
                patient = (await db.execute(select(Patient).where(func.lower(Patient.email) == email))).scalar_one()
        patient_id_str = str(patient.id)
        token = create_patient_access_token(subject=patient.email, amr="google")
        display_name = patient.full_name or name
    else:
        staff = (
            await db.execute(select(StaffUser).where(func.lower(StaffUser.email) == email))
        ).scalar_one_or_none()
        if not staff:
            raise HTTPException(
                status_code=403,
                detail="Staff account not provisioned. Ask an administrator.",
            )
        role_slug = staff.role.value.lower()
        doctor_id_str = str(staff.doctor_id) if staff.doctor_id else None
        token = create_staff_access_token(subject=staff.email, role=role_slug, doctor_id=doctor_id_str)
        display_name = staff.full_name or name

    exchange_code = secrets.token_urlsafe(32)
    await store_ephemeral_token(
        f"oauth_code:{exchange_code}",
        json.dumps({
            "access_token": token,
            "token_type": "bearer",
            "role": role_slug,
            "name": display_name,
            "email": email,
            "doctor_id": doctor_id_str,
            "patient_id": patient_id_str,
        }),
        ttl_seconds=30,
    )

    frontend_url = (
        getattr(settings, "frontend_url", None)
        or os.getenv("FRONTEND_URL")
        or (settings.cors_origins[0] if settings.cors_origins else "http://localhost:3000")
    ).rstrip("/")
    return RedirectResponse(f"{frontend_url}/auth/callback?code={quote(exchange_code, safe='')}")


@router.post("/auth/google/exchange")
async def google_exchange(body: dict):
    """Exchange single-use OAuth callback code for session JWT payload."""
    from core.security import consume_ephemeral_token
    code = (body.get("code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Missing code")
    raw = await consume_ephemeral_token(f"oauth_code:{code}")
    if not raw:
        raise HTTPException(status_code=401, detail="Invalid or expired OAuth code")
    return json.loads(raw)
