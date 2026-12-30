"""API routes for Alder & Sage clinic backend."""

from config.settings import settings
import asyncio
from functools import wraps
import os
import httpx
from fastapi.responses import RedirectResponse
import uuid
from urllib.parse import quote
from sqlalchemy.exc import IntegrityError
from models import Patient, StaffUser, StaffRole, Doctor as CoreDoctor
from core.security import create_patient_access_token, create_staff_access_token, hash_password

import json
import logging
import secrets
from typing import List, Optional
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Doctor, Appointment, ClinicalService
from schemas.schemas import LoginRequest, ClinicalServiceOut
from core.security import require_admin
from database.schemas import (
    CompliancePatient,
    ComplianceResponse,
    DoctorPublicOut,
    FreeSlotRequest,
    TimeSlotResponse,
    WorkloadDoctor,
    WorkloadResponse,
)
from core.database import get_db
from .auth import security, logout as auth_logout

logger = logging.getLogger(__name__)
router = APIRouter()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@router.post("/auth/login", response_model=dict, deprecated=True)
@router.post("/auth/staff/login", response_model=dict)
async def staff_login_endpoint(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """POST /api/v1/auth/staff/login — unified StaffUser login (doctor / admin)."""
    from models import StaffUser
    from core.security import create_staff_access_token, verify_password_async

    schema = body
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


@router.post("/auth/forgot-password", deprecated=True, status_code=410)
async def forgot_password_endpoint():
    raise HTTPException(410, "Legacy recovery is retired. Contact the service desk.")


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

def _share_public_read(load):
    """Only for public, unfiltered catalogues. Never retain a completed read."""
    @wraps(load)
    async def shared(request: Request, db: AsyncSession):
        if not hasattr(request.app.state, "public_reads"):
            request.app.state.public_reads = {}
        pending = request.app.state.public_reads
        loop = asyncio.get_running_loop()
        key = (loop, db.bind, load)
        if key in pending:
            return await asyncio.shield(pending[key])
        future = pending[key] = loop.create_future()
        try:
            rows = await load(request=request, db=db)
            future.set_result(rows)
            return rows
        except asyncio.CancelledError:
            future.set_exception(HTTPException(503, "Catalogue refresh interrupted"))
            future.exception()  # May have no followers.
            raise
        except Exception as exc:
            future.set_exception(exc)
            future.exception()
            raise
        finally:
            pending.pop(key, None)

    shared.lazy_checkout = True
    return shared


@router.get("/public/doctors")
@_share_public_read
async def list_public_doctors(request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Doctor).where(Doctor.is_active.is_(True)).order_by(Doctor.full_name, Doctor.id)
    )
    return [
        DoctorPublicOut(id=d.id, full_name=d.full_name, specialty=d.specialty,
                        bio=d.bio, price_per_visit=d.price_per_visit, is_active=d.is_active)
        for d in result.scalars()
    ]


@router.get("/public/services")
@_share_public_read
async def list_public_services(request: Request, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ClinicalService).where(ClinicalService.is_active.is_(True))
        .order_by(ClinicalService.department, ClinicalService.name)
    )
    return [ClinicalServiceOut.model_validate(s) for s in result.scalars()]


@router.get("/public/clinic")
async def clinic_clock(response: Response):
    from core.config import settings as clinic
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(clinic.clinic_timezone))
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    ttl = max(0, min(60, int(midnight.timestamp() - now.timestamp())))
    response.headers["Cache-Control"] = f"private, max-age={ttl}, must-revalidate"
    return {"timezone": clinic.clinic_timezone, "today": now.date()}


@router.get("/public/doctors/{doctor_id}/free-slots", response_model=List[TimeSlotResponse])
async def get_free_slots(
    doctor_id: UUID,
    slot_date: Optional[str] = Query(None, alias="date"),
    body: FreeSlotRequest = FreeSlotRequest(),
    db: AsyncSession = Depends(get_db),
):
    from datetime import date
    from services.scheduling import availability
    try:
        day = date.fromisoformat(slot_date) if isinstance(slot_date, str) else body.date
    except ValueError:
        raise HTTPException(400, "Invalid date")
    return await availability(db, day, doctor_id=doctor_id)


@router.get("/public/services/{service_id}/free-slots", response_model=List[TimeSlotResponse])
async def get_service_slots(service_id: UUID, slot_date: str = Query(..., alias="date"),
                            doctor_id: UUID | None = None, db: AsyncSession = Depends(get_db)):
    from datetime import date
    from services.scheduling import availability
    try:
        day = date.fromisoformat(slot_date)
    except ValueError:
        raise HTTPException(400, "Invalid date")
    return await availability(db, day, doctor_id, service_id)


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------

@router.post("/doctors/appointments/{appointment_id}/inline-upload", deprecated=True, status_code=410)
async def inline_upload(appointment_id: UUID):
    raise HTTPException(410, "Inline upload is unavailable")


@router.get("/admin/patients/compliance", response_model=ComplianceResponse)
async def get_compliance(
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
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
        CoreAptStatus.CANCELLED_BY_STAFF,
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
    staff: dict = Depends(require_admin),
):
    """GET /api/v1/admin/doctors/workload — aggregated appointments."""
    now = datetime.now(timezone.utc)
    thirty_days_ago = now - timedelta(days=30)

    result = await db.execute(
        select(
            Doctor.id,
            Doctor.full_name,
            Appointment.status,
            func.count(Appointment.id).label("cnt"),
        )
        .outerjoin(
            Appointment,
            and_(Appointment.doctor_id == Doctor.id, Appointment.scheduled_at >= thirty_days_ago, Appointment.scheduled_at <= now),
        )
        .group_by(Doctor.id, Doctor.full_name, Appointment.status)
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

@router.post("/service-records", deprecated=True, status_code=410)
async def create_service_record():
    """A service booking must reserve capacity through the appointment transaction."""
    raise HTTPException(410, "Use POST /api/patient/appointments with a clinical_service_id and a published slot")


@router.get("/service-records")
async def list_service_records(
    page: int | None = Query(None, ge=1), page_size: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(__import__("core.security", fromlist=["get_current_staff"]).get_current_staff),
):
    """List clinical service records (admin/doctor view)."""
    from models import ServiceRecord as CoreServiceRecord
    from schemas.schemas import ServiceRecordOut as CoreServiceRecordOut

    q = select(CoreServiceRecord).order_by(CoreServiceRecord.created_at.desc())
    if staff.get("role") == "doctor" and not staff.get("is_master"):
        if not staff.get("doctor_id"):
            raise HTTPException(403, "Doctor profile not linked to staff account")
        q = q.where(CoreServiceRecord.doctor_id == UUID(str(staff["doctor_id"])))
    q = q.order_by(CoreServiceRecord.id)
    if page is not None:
        total = await db.scalar(select(func.count()).select_from(q.order_by(None).subquery()))
        rows = (await db.scalars(q.offset((page-1)*page_size).limit(page_size))).all()
        return {"items":[CoreServiceRecordOut.model_validate(r) for r in rows], "total":total}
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
