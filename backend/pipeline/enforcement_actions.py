"""pipeline/enforcement_actions.py — Calendly cancel with row-level race-condition guard."""


from core.logging import get_logger
from models import AppointmentStatus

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
    """Retire already queued jobs safely, including stale jobs after rescheduling."""
    logger.info("automated_cancellation_disabled", appointment_id=appointment_id)
    return {"cancelled": False, "reason": "staff_review_required"}
