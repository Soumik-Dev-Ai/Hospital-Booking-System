"""jobs/sheets_sync.py — Cron-only Google Sheets sync with month-rollover support."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from core.database import async_session_factory
from core.logging import get_logger
from core.sheets_lock import sheets_write_lock
from core.sheets_state import set_sheets_sync_state
from models import Appointment
from services.sheets_client import _filename_for, sheets_client

logger = get_logger("jobs.sheets_sync")


async def run_sync_and_return_url() -> str | None:
    """Sync recent and upcoming appointments into per-month spreadsheets under flock."""
    if not sheets_client.configured:
        set_sheets_sync_state(True, None)
        return None

    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        async with async_session_factory() as sess:
            appts = (
                await sess.execute(
                    select(Appointment)
                    .options(
                        selectinload(Appointment.patient),
                        selectinload(Appointment.intake_submission),
                    )
                    .where(Appointment.scheduled_at >= cutoff)
                    .order_by(Appointment.scheduled_at.asc())
                )
            ).scalars().all()

        rows = []
        for apt in appts:
            intake = apt.intake_submission
            rows.append({
                "ref_code": apt.ref_code,
                "appointment_id": str(apt.id),
                "patient_name": apt.patient.full_name if apt.patient else "",
                "patient_email": apt.patient.email if apt.patient else "",
                "patient_phone": apt.patient.phone if apt.patient else None,
                "calendly_event_uuid": apt.calendly_event_uuid,
                "scheduled_at": apt.scheduled_at,
                "status": apt.status.value,
                "warning_sent_at": apt.warning_sent_at,
                "reminder_sent_at": apt.reminder_sent_at,
                "auto_cancelled_at": apt.auto_cancelled_at,
                "override_reason": apt.override_reason,
                "created_at": apt.created_at,
                "updated_at": apt.updated_at,
                "ai_provider": intake.ai_provider if intake else None,
                "ai_model": intake.ai_model_version if intake else None,
                "completeness_score": intake.completeness_score if intake else None,
                "summary_link": intake.summary_doc_url if intake else None,
            })

        async with sheets_write_lock():
            now_utc = datetime.now(timezone.utc)
            if not rows:
                url = await sheets_client.get_public_url(now_utc)
            else:
                urls = await sheets_client.sync_appointments_by_month(rows)
                current_fname = _filename_for(now_utc)
                url = urls.get(current_fname) or next(iter(urls.values()), None)
                if url is None:
                    raise RuntimeError("Failed to write appointment rows to Google Sheets")

        set_sheets_sync_state(True, None)
        logger.info("sheets_sync_job_ok", row_count=len(rows), url=url)
        return url
    except Exception as exc:
        set_sheets_sync_state(False, str(exc))
        logger.error("sheets_sync_job_failed", error=str(exc))
        return None
