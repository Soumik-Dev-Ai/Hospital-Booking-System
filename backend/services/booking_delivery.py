"""Deliver committed scheduling changes with a short claim and retry lease."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, select, update
from sqlalchemy.orm import aliased, selectinload

from core.logging import get_logger
from models import Appointment, AppointmentStatus
from models.models import BookingAction
from services.calendar_client import calendar_client
from services.calendly_client import calendly_client
from services.scheduling import CANCELLED, utc

logger = get_logger("booking_delivery")


async def deliver(db, visit_id=None, *, limit=50, include_intake=False):
    earlier = aliased(BookingAction)
    now = datetime.now(timezone.utc)
    q = select(BookingAction.id).where(
        BookingAction.completed_at.is_(None),
        BookingAction.available_at <= now,
        BookingAction.attempts < 8,
        ~exists().where(
            earlier.appointment_id == BookingAction.appointment_id,
            earlier.id < BookingAction.id,
            earlier.completed_at.is_(None),
            earlier.kind != "intake",
            BookingAction.kind != "intake",
        ),
    )
    if visit_id:
        q = q.where(BookingAction.appointment_id == visit_id)
        if not include_intake:
            q = q.where(BookingAction.kind != "intake")
    ids = (await db.scalars(q.order_by(BookingAction.id).limit(limit))).all()
    for key in ids:
        now = datetime.now(timezone.utc)
        lease = now + timedelta(minutes=10)
        claim = await db.execute(
            update(BookingAction)
            .where(
                BookingAction.id == key,
                BookingAction.completed_at.is_(None),
                BookingAction.available_at <= now,
                BookingAction.attempts < 8,
            )
            .values(available_at=lease, attempts=BookingAction.attempts + 1)
        )
        if claim.rowcount != 1:
            await db.commit()
            continue
        task = await db.get(BookingAction, key, populate_existing=True)
        apt = await db.scalar(
            select(Appointment)
            .options(
                selectinload(Appointment.patient),
                selectinload(Appointment.doctor),
                selectinload(Appointment.clinical_service),
                selectinload(Appointment.prescriptions),
            )
            .where(Appointment.id == task.appointment_id)
            .execution_options(populate_existing=True)
        )
        await db.commit()
        try:
            ok = await _dispatch(apt, task.kind)
        except Exception as exc:
            logger.warning("booking_action_failed", action_id=key, error_type=type(exc).__name__)
            ok = False
        with db.no_autoflush:
            owned = await db.scalar(
                select(BookingAction.id)
                .where(
                    BookingAction.id == key,
                    BookingAction.completed_at.is_(None),
                    BookingAction.available_at == lease,
                )
                .with_for_update()
            )
        if owned is None:
            await db.rollback()
            continue
        if ok:
            task.completed_at = datetime.now(timezone.utc)
        else:
            task.available_at = now + timedelta(minutes=2**task.attempts)
        await db.commit()


async def _dispatch(apt, kind):
    ref = apt.calendly_event_uuid
    if kind == "cancel":
        if ref.startswith("gcal:"):
            return await calendar_client.delete_event(ref)
        if not ref.startswith("portal-"):
            await calendly_client.cancel_event(ref, reason="Visit cancelled by clinic or patient")
        return True
    if apt.status in CANCELLED:
        # A create may have reached Google before the worker lost its acknowledgement.
        if kind == "calendar" and ref.startswith("portal-") and calendar_client.configured:
            return await calendar_client.delete_event(f"gcal:{apt.id.hex}")
        return True
    if apt.status == AppointmentStatus.COMPLETED:
        return True
    if kind == "intake":
        if apt.status not in (AppointmentStatus.PENDING_INTAKE, AppointmentStatus.WARNED):
            return True
        from pipeline.notifications import send_intake_request_email

        result = await send_intake_request_email({}, str(apt.id))
        if result.get("reason") in ("intake_no_longer_pending", "visit_elapsed"):
            return True
        return bool(result.get("msg_id")) and result["msg_id"] != "unconfigured-skipped"
    duration = int((utc(apt.ends_at) - utc(apt.scheduled_at)).total_seconds() / 60)
    if ref.startswith("gcal:"):
        return await calendar_client.patch_event(ref, start_dt=apt.scheduled_at, duration_minutes=duration)
    if not ref.startswith("portal-"):
        return True
    created = await calendar_client.create_event(
        summary="Clinic appointment",
        event_id=apt.id.hex,
        start_dt=apt.scheduled_at,
        duration_minutes=duration,
        description=f"Ref: {apt.ref_code}",
        attendee_emails=[apt.patient.email],
    )
    if created:
        apt.calendly_event_uuid = created
    return bool(created)


async def retry_due():
    from core.database import async_session_factory

    async with async_session_factory() as db:
        await deliver(db)
