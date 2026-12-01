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

    async with async_session_factory() as sess:
        result = await sess.execute(select(Appointment).where(Appointment.id == apt_uuid))
        apt = result.scalar_one_or_none()
        if not apt:
            logger.warning("intake_reply_skip_no_appointment", appointment_id=appointment_id)
            return {"status": "error", "reason": "appointment_not_found"}

        # Parse with AI fallback chain
        try:
            summary, provider, model = await parse_intake_with_fallback(raw_reply_text)
        except RuntimeError:
            apt.status = AppointmentStatus.NEEDS_MANUAL_REVIEW
            await sess.commit()
            logger.warning("intake_reply_manual_review", appointment_id=appointment_id)
            return {"status": "needs_manual_review"}

        # Evaluate compliance
        if not _core_fields_present(summary):
            apt.status = AppointmentStatus.NEEDS_MANUAL_REVIEW
        else:
            threshold = await _resolve_threshold(sess)
            apt.status = (
                AppointmentStatus.COMPLIANT
                if summary.completeness_score >= threshold
                else AppointmentStatus.PENDING_INTAKE
            )

        now = datetime.now(timezone.utc)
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

        await sess.commit()

        logger.info(
            "intake_reply_processed",
            appointment_id=appointment_id,
            status=apt.status.value,
            provider=provider,
        )
        return {"status": apt.status.value, "provider": provider}
