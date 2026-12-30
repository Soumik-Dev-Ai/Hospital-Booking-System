"""A page is anchored to visits, service bookings or directory entries.

Linked rows are fetched by the page's keys, never by an independent offset.
"""
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, Query, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from core.config import settings
from core.security import require_admin
from models import Appointment, AppointmentStatus, Checklist, Patient, ServiceRecord, ServiceRecordStatus
from services.scheduling import CLOSED, clinic_time

PAGE = 50


class DirectoryPerson(BaseModel):
    id: UUID
    full_name: str
    email: str
    phone: str | None
    created_at: datetime


class VisitSummary(BaseModel):
    id: UUID
    patient_id: UUID
    doctor_id: UUID | None
    clinical_service_id: UUID | None
    scheduled_at: datetime
    status: AppointmentStatus
    pending_results: bool
    assigned: bool
    pending: bool


class ServiceSummary(BaseModel):
    id: UUID
    patient_id: UUID
    doctor_id: UUID | None
    clinical_service_id: UUID | None
    service_name: str
    department: str
    booking_date: date
    time_slot: str
    status: ServiceRecordStatus


class WorklistPage(BaseModel):
    total: int
    page: int
    page_size: int
    today: date
    timezone: str
    patients: list[DirectoryPerson]
    appointments: list[VisitSummary]
    records: list[ServiceSummary]


async def staff_worklist(
    scope: Literal["day", "week", "open", "all"] = "day",
    view: Literal["visits", "services", "directory"] = "visits",
    day: date | None = None,
    service: UUID | None = None,
    patient: UUID | None = None,
    page: int = Query(1, ge=1, le=2_147_483_647),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
) -> WorklistPage:
    today = datetime.now(ZoneInfo(settings.clinic_timezone)).date()
    start = day or today
    if start > date.max - timedelta(days=7) or start < date.min + timedelta(days=1):
        raise HTTPException(422, "Date outside supported schedule")
    end = start + timedelta(days=7 if scope == "week" else 1)
    primary = {"visits": Appointment, "services": ServiceRecord, "directory": Patient}[view]
    filters = []
    if patient:
        filters.append((Patient.id if view == "directory" else primary.patient_id) == patient)
    if view == "directory":
        sort = Patient.created_at.desc()
    else:
        if service:
            filters.append(primary.clinical_service_id == service)
        if view == "services":
            field = ServiceRecord.booking_date
            if scope == "open":
                filters.append(ServiceRecord.status.in_([ServiceRecordStatus.BOOKED, ServiceRecordStatus.PENDING_RESULTS]))
            elif scope != "all":
                filters.extend([field >= start, field < end])
        else:
            field = Appointment.scheduled_at
            if scope == "open":
                filters.append(Appointment.status.notin_(CLOSED))
            elif scope != "all":
                filters.extend([field >= clinic_time(start, time.min), field < clinic_time(end, time.min)])
        sort = field.desc() if scope == "all" else field.asc()
    # Keep the offset scan narrow. Only join details for this page and take
    # the uncorrelated count in the same snapshot as the rows.
    order = (sort, primary.id.desc() if scope == "all" or view == "directory" else primary.id)
    offset = (page - 1) * PAGE
    count = select(func.count()).select_from(primary).where(*filters).correlate(None)
    keys = select(primary.id).where(*filters).order_by(*order).offset(offset).limit(PAGE).subquery()
    query = select(
        count.scalar_subquery().label("total"), Patient.id.label("person_id"),
        Patient.full_name, Patient.email, Patient.phone, Patient.created_at,
    ).select_from(keys).join(primary, primary.id == keys.c.id)
    if view != "directory":
        query = query.join(Patient, Patient.id == primary.patient_id)
    if view == "services":
        query = query.add_columns(
            ServiceRecord.id, ServiceRecord.patient_id, ServiceRecord.doctor_id,
            ServiceRecord.clinical_service_id, ServiceRecord.service_name, ServiceRecord.department,
            ServiceRecord.booking_date, ServiceRecord.time_slot, ServiceRecord.status,
        )
    if view == "visits":
        check = select(Checklist.id).where(Checklist.appointment_id == Appointment.id)
        query = query.add_columns(
            Appointment.id, Appointment.patient_id, Appointment.doctor_id,
            Appointment.clinical_service_id, Appointment.scheduled_at, Appointment.status,
            select(ServiceRecord.id).where(
                ServiceRecord.appointment_id == Appointment.id,
                ServiceRecord.status == ServiceRecordStatus.PENDING_RESULTS,
            ).exists().label("pending_results"),
            check.exists().label("assigned"),
            check.where(Checklist.submitted.is_(False)).exists().label("pending"),
        )
    rows = (await db.execute(query.order_by(*order))).mappings().all()
    total = rows[0]["total"] if rows else await db.scalar(count)
    if len(rows) != min(PAGE, max(0, total - offset)):
        raise HTTPException(409, "Schedule changed while paging. Refresh the worklist.")

    people, visits, records = {}, [], []
    for row in rows:
        pid = row["person_id"]
        if pid not in people:
            people[pid] = DirectoryPerson(id=pid, full_name=row["full_name"], email=row["email"],
                                          phone=row["phone"], created_at=row["created_at"])
        if view == "services":
            records.append(ServiceSummary.model_validate(row))
        if view == "visits":
            visit = VisitSummary.model_validate(row)
            if visit.status in CLOSED:
                visit.assigned, visit.pending = True, False
            visits.append(visit)
    return WorklistPage(total=total, page=page, page_size=PAGE, today=today,
                        timezone=settings.clinic_timezone, patients=list(people.values()),
                        appointments=visits, records=records)
