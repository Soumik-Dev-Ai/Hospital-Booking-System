"""jobs/sheets_sync.py — Cron-only Google Sheets sync with month-rollover support."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, tuple_
from core.readiness import heartbeat
from models.models import JobState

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
        return None

    try:
        async with sheets_write_lock():
            now = datetime.now(timezone.utc)
            async with async_session_factory() as sess:
                state = await sess.get(JobState, "sheets")
            # Overlap the last window for transactions in flight at the previous cutoff.
            since = state.stamp - timedelta(minutes=5) if state else None
            cursor = None
            url = None
            total = 0
            while True:
                query = select(Appointment).where(Appointment.updated_at <= now)
                if since:
                    query = query.where(Appointment.updated_at >= since)
                else:
                    query = query.where(Appointment.scheduled_at >= now - timedelta(days=7))
                if cursor:
                    query = query.where(tuple_(Appointment.updated_at, Appointment.id) > cursor)
                async with async_session_factory() as sess:
                    appts = (
                        await sess.scalars(query.order_by(Appointment.updated_at, Appointment.id).limit(100))
                    ).all()
                if not appts:
                    break
                rows = [
                    dict(
                        ref_code=a.ref_code,
                        appointment_id=str(a.id),
                        scheduled_at=a.scheduled_at,
                        status=a.status.value,
                        warning_sent_at=a.warning_sent_at,
                        reminder_sent_at=a.reminder_sent_at,
                        auto_cancelled_at=a.auto_cancelled_at,
                        created_at=a.created_at,
                        updated_at=a.updated_at,
                    )
                    for a in appts
                ]
                urls = await sheets_client.sync_appointments_by_month(rows)
                if not all(urls.get(_filename_for(row["scheduled_at"])) for row in rows):
                    raise RuntimeError("Incomplete monthly sync")
                url = urls.get(_filename_for(now)) or url or next(iter(urls.values()))
                total += len(rows)
                cursor = (appts[-1].updated_at, appts[-1].id)
            if not url:
                url = await sheets_client.get_public_url(now)
            await heartbeat("sheets", {"rows": total}, async_session_factory, now)

        set_sheets_sync_state(True, None)
        logger.info("sheets_sync_job_ok", row_count=total)
        return url
    except Exception as exc:
        set_sheets_sync_state(False, str(exc))
        logger.error("sheets_sync_job_failed", error=str(exc))
        return None
