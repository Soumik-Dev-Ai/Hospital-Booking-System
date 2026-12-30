"""pipeline/ai_parser.py — intake reply processing and compliance evaluation."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from core.logging import get_logger
from core.database import async_session_factory
from core.encryption import encrypt_json, encrypt_text
from services.ai_provider import parse_intake_with_fallback, _core_fields_present, _resolve_threshold
from models import Appointment, AppointmentStatus, IntakeSubmission

logger = get_logger("ai_parser")


async def process_intake_reply(ctx, appointment_id: str, raw_reply_text: str, correlation_id: str = "") -> dict:
    """Parse a patient's reply and update the appointment compliance state."""
    try:
        apt_uuid = uuid.UUID(str(appointment_id))
    except (ValueError, TypeError):
        return {"status": "error", "reason": "invalid_appointment_id"}

    async def commit(sess):
        if ctx.get("job"):
            from services.intake_queue import finish
            await finish(sess, *ctx["job"])
        await sess.commit()
        if ctx.get("job"):
            from api.lives import broadcast_event
            await broadcast_event("intake.processed", {"appointment_id": appointment_id},
                                  doctor_id=str(apt.doctor_id) if apt and apt.doctor_id else None)

    async with ctx.get("factory", async_session_factory)() as sess:
        result = await sess.execute(select(Appointment).where(Appointment.id == apt_uuid))
        apt = result.scalar_one_or_none()
        if not apt:
            logger.warning("intake_reply_skip_no_appointment", appointment_id=appointment_id)
            return {"status": "error", "reason": "appointment_not_found"}

        from models import Checklist, AuditLog, ActorType
        from services.scheduling import CLOSED
        if apt.status in CLOSED:
            sess.add(AuditLog(actor_type=ActorType.SYSTEM, action="LATE_INTAKE_REVIEW",
                              entity_type="Appointment", entity_id=apt_uuid, details={"correlation_id": correlation_id}))
            await commit(sess)
            return {"status": "closed"}
        revision = apt.updated_at
        await sess.rollback()  # Never hold a transaction open during model inference.
        try:
            summary, provider, model = await parse_intake_with_fallback(raw_reply_text)
        except RuntimeError:
            summary = None
        apt = await sess.scalar(select(Appointment).where(Appointment.id == apt_uuid)
                                .execution_options(populate_existing=True).with_for_update())
        if not apt or apt.status in CLOSED or apt.updated_at != revision or apt.status in (
                AppointmentStatus.COMPLIANT, AppointmentStatus.MANUALLY_OVERRIDDEN):
            sess.add(AuditLog(actor_type=ActorType.SYSTEM, action="LATE_INTAKE_REVIEW",
                              entity_type="Appointment", entity_id=apt_uuid, details={"correlation_id": correlation_id}))
            await commit(sess)
            return {"status": "review"}
        if summary is None:
            apt.intake_state = "review"
            apt.status = AppointmentStatus.NEEDS_MANUAL_REVIEW
            await commit(sess)
            return {"status": "needs_manual_review"}

        # Evaluate compliance
        if not _core_fields_present(summary):
            apt.status = AppointmentStatus.NEEDS_MANUAL_REVIEW
        else:
            outstanding = await sess.scalar(select(Checklist.id).where(
                Checklist.appointment_id == apt.id, Checklist.submitted.is_(False)).limit(1))
            threshold = await _resolve_threshold(sess)
            apt.status = (
                AppointmentStatus.COMPLIANT
                if not outstanding and summary.completeness_score >= threshold
                else AppointmentStatus.PENDING_INTAKE
            )

        now = datetime.now(timezone.utc)
        apt.intake_state = {AppointmentStatus.COMPLIANT: "complete",
                            AppointmentStatus.NEEDS_MANUAL_REVIEW: "review"}.get(apt.status, "pending")
        enc_raw = encrypt_text(raw_reply_text)
        enc_summary = encrypt_json(summary.model_dump())

        existing_res = await sess.execute(
            select(IntakeSubmission).where(IntakeSubmission.appointment_id == apt.id)
        )
        submission = existing_res.scalar_one_or_none()
        if submission is None:
            submission = IntakeSubmission(
                appointment_id=apt.id,
                raw_reply_text=enc_raw,
                structured_summary=enc_summary,
                missing_fields=summary.missing_fields,
                ai_processed_at=now,
                ai_provider=provider,
                ai_model_version=model,
                completeness_score=summary.completeness_score,
            )
            sess.add(submission)
        else:
            submission.raw_reply_text = enc_raw
            submission.structured_summary = enc_summary
            submission.missing_fields = summary.missing_fields
            submission.ai_processed_at = now
            submission.ai_provider = provider
            submission.ai_model_version = model
            submission.completeness_score = summary.completeness_score

        await commit(sess)

        logger.info(
            "intake_reply_processed",
            appointment_id=appointment_id,
            status=apt.status.value,
            provider=provider,
        )
        return {"status": apt.status.value, "provider": provider}
