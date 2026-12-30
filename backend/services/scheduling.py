"""Clinic-local scheduling. Each published slot is one exclusive reservation."""
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import selectinload

from core.config import settings
from models import (Appointment, AppointmentStatus as Status, AuditLog, ActorType, ClinicalService,
                    Doctor, ServiceRecord, ServiceRecordStatus, TimeSlot)
from models.models import BookingAction

CANCELLED = (Status.AUTO_CANCELLED, Status.CANCELLED_BY_PATIENT, Status.CANCELLED_BY_STAFF)
CLOSED = (*CANCELLED, Status.COMPLETED)


def utc(dt):
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def clinic_time(day, wall):
    zone = ZoneInfo(settings.clinic_timezone)
    local = datetime.combine(day, wall, tzinfo=zone)
    # Wall-clock input cannot disambiguate a repeated hour.
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise HTTPException(409, "This time falls in a clock change. Choose another slot.")
    return utc(local)


def parse_filter(value, end_of_day=False):
    raw = value.strip()
    try:
        if len(raw) == 10:
            return clinic_time(date.fromisoformat(raw), time.max if end_of_day else time.min)
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return utc(dt) if dt.tzinfo else clinic_time(dt.date(), dt.time())
    except ValueError:
        raise HTTPException(400, "Invalid date or timestamp")


async def service_for(db, service_id, lock=False):
    if not service_id:
        return None
    q = select(ClinicalService).options(selectinload(ClinicalService.doctors)).where(
        ClinicalService.id == service_id, ClinicalService.is_active.is_(True))
    svc = await db.scalar(q.with_for_update() if lock else q)
    if not svc:
        raise HTTPException(404, "Service not available")
    return svc


def resource(svc):
    return (svc.resource_key or f"service:{svc.id}") if svc else None


def interval(slot, svc):
    start = clinic_time(slot.date, slot.start_time)
    end = clinic_time(slot.date, slot.end_time)
    if svc:
        duration = re.fullmatch(r"([1-9]\d{0,3})\s*(?:min(?:ute)?s?)?", svc.duration.strip(), re.I)
        if not duration:
            raise HTTPException(409, "Service duration needs staff review")
        end = start + timedelta(minutes=int(duration[1]))
    if end <= start or end > clinic_time(slot.date, slot.end_time):
        raise HTTPException(409, "Service does not fit this slot")
    return start, end


def overlap(row, start, end):
    existing_start = utc(row.scheduled_at)
    existing_end = utc(row.ends_at) if row.ends_at else existing_start + timedelta(minutes=45)
    return existing_start < end and existing_end > start


def reservations(start, end):
    return select(Appointment).where(
        Appointment.status.notin_(CANCELLED), Appointment.scheduled_at < end,
        or_(Appointment.ends_at > start, Appointment.ends_at.is_(None) &
            (Appointment.scheduled_at > start - timedelta(minutes=45))))


async def availability(db, day, doctor_id=None, service_id=None):
    svc = await service_for(db, service_id)
    first = day or datetime.now(ZoneInfo(settings.clinic_timezone)).date()
    last = day or first + timedelta(days=2)
    q = select(TimeSlot).join(Doctor).where(
        Doctor.is_active.is_(True), TimeSlot.date.between(first, last), TimeSlot.is_booked.is_(False))
    if doctor_id:
        q = q.where(TimeSlot.doctor_id == doctor_id)
    if svc:
        q = q.where(TimeSlot.doctor_id.in_([d.id for d in svc.doctors]))
    slots = (await db.scalars(q.order_by(TimeSlot.date, TimeSlot.start_time, TimeSlot.id))).all()
    if not slots:
        return []
    conditions = [Appointment.doctor_id.in_({slot.doctor_id for slot in slots})]
    if svc:
        conditions.append(Appointment.resource_key == resource(svc))
    visits = (await db.scalars(reservations(clinic_time(first, time.min), clinic_time(last, time.max))
                               .where(or_(*conditions)))).all()
    available = []
    for slot in slots:
        try:
            start, end = interval(slot, svc)
        except HTTPException:
            continue
        if start <= datetime.now(timezone.utc):
            continue
        if not any((v.doctor_id == slot.doctor_id or (svc and v.resource_key == resource(svc)))
                   and overlap(v, start, end) for v in visits):
            available.append(slot)
    return available


async def claim(db, patient_id, day, wall, doctor_id=None, svc=None, slot_id=None, exclude=None):
    if svc:
        allowed = {d.id for d in svc.doctors if d.is_active}
        if not doctor_id and len(allowed) == 1:
            doctor_id = next(iter(allowed))
        if doctor_id not in allowed:
            raise HTTPException(409, "Choose an available clinician for this service")
    if not doctor_id:
        raise HTTPException(409, "A clinician is required")
    if not await db.scalar(select(Doctor.id).where(Doctor.id == doctor_id, Doctor.is_active.is_(True)).with_for_update()):
        raise HTTPException(409, "Clinician unavailable")
    slot = await db.scalar(select(TimeSlot).where(
        TimeSlot.doctor_id == doctor_id, TimeSlot.date == day, TimeSlot.start_time == wall
    ).execution_options(populate_existing=True).with_for_update())
    if not slot or slot.is_booked or (slot_id and slot.id != slot_id):
        raise HTTPException(409, "Slot no longer available. Please refresh.")
    start, end = interval(slot, svc)
    if start <= datetime.now(timezone.utc):
        raise HTTPException(409, "Slot has passed")
    conditions = [Appointment.doctor_id == doctor_id, Appointment.patient_id == patient_id]
    if svc:
        conditions.append(Appointment.resource_key == resource(svc))
    q = reservations(start, end).where(or_(*conditions))
    if exclude:
        q = q.where(Appointment.id != exclude)
    if await db.scalar(q.limit(1)):
        raise HTTPException(409, "Overlapping appointment or resource reservation")
    slot.is_booked = True
    return slot, end


async def release(db, apt):
    if apt.time_slot_id:
        await db.execute(update(TimeSlot).where(TimeSlot.id == apt.time_slot_id).values(is_booked=False))
        apt.time_slot_id = None


async def cancel(db, apt, actor, reason, *, external=False):
    if apt.status in CLOSED:
        raise HTTPException(409, "Appointment already closed")
    await release(db, apt)
    apt.status = Status.CANCELLED_BY_STAFF if actor in (ActorType.DOCTOR, ActorType.ADMIN) else Status.CANCELLED_BY_PATIENT
    apt.updated_at = datetime.now(timezone.utc)
    rec = await db.scalar(select(ServiceRecord).where(ServiceRecord.appointment_id == apt.id))
    if rec:
        rec.status = ServiceRecordStatus.CANCELLED
    db.add(AuditLog(actor_type=actor, action="CANCEL_APPOINTMENT", entity_type="Appointment",
                    entity_id=apt.id, details={"by": reason, "external": external}))
    if not external:
        db.add(BookingAction(appointment_id=apt.id, kind="cancel"))
    return rec
