"""pipeline/enforcement_actions.py — Calendly cancel with row-level race-condition guard."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from api.lives import broadcast_event
from core.config import settings
from core.database import async_session_factory
from core.logging import get_logger
from models import ActorType, Appointment, AppointmentStatus, AuditLog, ClinicSettings
from services.calendar_client import calendar_client
from services.calendly_client import calendly_client

logger = get_logger("enforcement_actions")

_NON_CANCELABLE = {
    AppointmentStatus.COMPLIANT,
    AppointmentStatus.NEEDS_MANUAL_REVIEW,
    AppointmentStatus.AUTO_CANCELLED,
    AppointmentStatus.CANCELLED_BY_PATIENT,
    AppointmentStatus.COMPLETED,
    AppointmentStatus.MANUALLY_OVERRIDDEN,
}


async def cancel_appointment_via_calendly(ctx, appointment_id: str) -> dict:
    """Cancel a Calendly event for an appointment using row-level race protection."""
    try:
        apt_uuid = uuid.UUID(str(appointment_id))
    except (ValueError, TypeError):
        return {"cancelled": False, "reason": "invalid_appointment_id"}

    sess_or_coro = async_session_factory()
    sess = sess_or_coro if hasattr(sess_or_coro, "execute") else await sess_or_coro
    try:
        apt = (
            await sess.execute(
                select(Appointment).where(Appointment.id == apt_uuid).with_for_update()
            )
        ).scalar_one_or_none()
        if not apt:
            logger.warning("cancel_skip_no_appointment", appointment_id=appointment_id)
            return {"cancelled": False, "reason": "appointment_not_found"}

        if apt.status in _NON_CANCELABLE:
            logger.info("cancel_skip_status_changed", appointment_id=appointment_id, status=apt.status.value)
            return {"cancelled": False, "reason": f"status={apt.status.value}"}

        cs = (await sess.execute(select(ClinicSettings).limit(1))).scalar_one_or_none()
        if cs and cs.dry_run_mode:
            logger.info("cancel_skip_dry_run", appointment_id=appointment_id)
            return {"cancelled": False, "reason": "dry_run"}

        if not apt.calendly_event_uuid or apt.calendly_event_uuid == "N/A":
            logger.warning("cancel_skip_no_calendly_uuid", appointment_id=appointment_id)
            return {"cancelled": False, "reason": "no_calendly_uuid"}

        if apt.calendly_event_uuid.startswith("gcal:"):
            await calendar_client.delete_event(apt.calendly_event_uuid)
        elif not apt.calendly_event_uuid.startswith("portal-"):
            try:
                await calendly_client.cancel_event(apt.calendly_event_uuid)
            except Exception as exc:
                logger.error("cancel_failed", appointment_id=appointment_id, error=str(exc))
                return {"cancelled": False, "reason": str(exc)}

        await sess.refresh(apt)
        if apt.status in _NON_CANCELABLE:
            return {"cancelled": False, "reason": f"status={apt.status.value}"}

        now = datetime.now(timezone.utc)
        apt.status = AppointmentStatus.AUTO_CANCELLED
        apt.auto_cancelled_at = now
        apt.updated_at = now
        sess.add(AuditLog(
            id=uuid.uuid4(),
            actor_type=ActorType.SYSTEM,
            action="AUTO_CANCEL_NON_COMPLIANT",
            entity_type="Appointment",
            entity_id=apt.id,
            details={"calendly_event_uuid": apt.calendly_event_uuid},
        ))
        await sess.commit()
        doc_id = str(apt.doctor_id) if apt.doctor_id else None
    finally:
        if hasattr(sess, "close"):
            await sess.close()

    await broadcast_event(
        "appointment.cancelled",
        {"appointment_id": appointment_id, "reason": "auto_cancelled"},
        doctor_id=doc_id,
    )
    logger.info("cancel_success", appointment_id=appointment_id)
    return {"cancelled": True}
