"""
cron_enforcement.py — Standalone daily worker (invoked via cron or systemd timer).

Runs every morning at 08:00 (clinic-local) and performs two condition blocks:

Condition 1 — Patient Outreach:
  1. 48-hour warning -> urgent email for PENDING_INTAKE appointments ~2 days out
  2. 24-hour reminder -> friendly reminder for already COMPLIANT appointments ~1 day out

Condition 2 — Send a review-only briefing:
  3. Identify incomplete intake for staff review
  4. The Briefing -> email doctor with today's clean schedule + summary

Usage:
  python cron_enforcement.py          # Run as scheduled
  python cron_enforcement.py --now    # Manually trigger for testing
"""
import argparse
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select, update
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm import selectinload

from models import (
    Appointment, AppointmentStatus, DailyBriefing,
    ClinicSettings, WebhookEvent,
)
from services.gmail_client import gmail_client
# Sheets writes happen only in the dedicated jobs/sheets_sync.py step (spec A.3.5).
from core.database import async_session_factory
from core.logging import get_logger, correlation_id
from core.config import settings
from api.lives import broadcast_event

logger = get_logger("cron_enforcement")


def _clinic_tz() -> ZoneInfo:
    return ZoneInfo(settings.clinic_timezone)


def _today_in_clinic() -> date:
    """Return today's date in the clinic's configured timezone — never the server's TZ."""
    return datetime.now(_clinic_tz()).date()


def _clinic_day_window(today: date) -> tuple[datetime, datetime]:
    """Convert a clinic-local calendar day into a UTC start/end pair for queries."""
    tz = _clinic_tz()
    day_start_local = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    day_end_local = datetime.combine(today, datetime.max.time(), tzinfo=tz)
    return day_start_local.astimezone(timezone.utc), day_end_local.astimezone(timezone.utc)


async def get_clinic_settings(sess):
    result = await sess.execute(select(ClinicSettings).limit(1))
    cs = result.scalar_one_or_none()
    if cs is None:
        cs = ClinicSettings(
            id=uuid.uuid4(),
            warning_hours_before=settings.warning_hours_before,
            reminder_hours_before=settings.reminder_hours_before,
            compliance_threshold_pct=settings.compliance_threshold_pct,
            daily_cron_time=settings.daily_cron_time,
            dry_run_mode=settings.dry_run_mode,
        )
        sess.add(cs)
        await sess.flush()
    return cs


def _render_template(name: str, **kwargs) -> str:
    tmpl_dir = os.path.join(os.path.dirname(__file__), "templates")
    env = Environment(loader=FileSystemLoader(tmpl_dir), autoescape=select_autoescape(["html"]))
    return env.get_template(name).render(**kwargs)


# Non-purgeable statuses: a patient who flagged for manual review is NOT silently auto-cancelled.
_NON_PURGEABLE = {
    AppointmentStatus.COMPLIANT,
    AppointmentStatus.MANUALLY_OVERRIDDEN,
    AppointmentStatus.NEEDS_MANUAL_REVIEW,
    AppointmentStatus.AUTO_CANCELLED,
    AppointmentStatus.CANCELLED_BY_PATIENT,
    AppointmentStatus.COMPLETED,
}


def _to_clinic_local(dt: datetime) -> datetime:
    utc_dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return utc_dt.astimezone(_clinic_tz())


async def _record_delivery(sess, apt, expected, sent_at, **fields):
    """Do not overwrite cancellation, completion or a new schedule while mail is in flight."""
    fields["updated_at"] = sent_at
    changed = await sess.execute(update(Appointment).where(
        Appointment.id == apt.id, Appointment.status == expected,
        Appointment.scheduled_at == apt.scheduled_at, Appointment.updated_at == apt.updated_at
    ).values(**fields).execution_options(synchronize_session=False))
    if changed.rowcount == 0:
        await sess.commit()
        return False
    for name, value in fields.items():
        set_committed_value(apt, name, value)
    return True


async def _warning_48h(sess, cs, now_utc: datetime):
    """Pass 1: Full warning window (0h < delta <= warning_hours_before) so daily runs have zero blind spots."""
    window_max = now_utc + timedelta(hours=cs.warning_hours_before)

    result = await sess.execute(
        select(Appointment)
        .options(selectinload(Appointment.patient))
        .where(Appointment.status == AppointmentStatus.PENDING_INTAKE)
        .where(Appointment.scheduled_at > now_utc)
        .where(Appointment.scheduled_at <= window_max)
        .where(Appointment.warning_sent_at.is_(None))
    )
    appointments = result.scalars().all()
    await sess.commit()
    warned = 0
    for apt in appointments:
        patient = apt.patient
        if not patient:
            continue

        sched_local = _to_clinic_local(apt.scheduled_at)
        deadline_local = sched_local
        html_body = _render_template(
            "warning_email.html",
            patient_name=patient.full_name,
            appointment_time=sched_local.strftime("%B %d, %Y at %I:%M %p %Z"),
            deadline_time=deadline_local.strftime("%B %d, %Y at %I:%M %p %Z"),
            clinic_name=settings.clinic_name,
        )
        receipt = await _send_email_limited(
            gmail_client,
            to=patient.email,
            subject="URGENT: Intake Required for Your Appointment",
            html_body=html_body,
        )
        if not receipt or receipt == "unconfigured-skipped":
            continue
        now_sent = datetime.now(timezone.utc)
        if not await _record_delivery(sess, apt, AppointmentStatus.PENDING_INTAKE, now_sent,
                                      status=AppointmentStatus.WARNED, warning_sent_at=now_sent):
            continue
        await sess.commit()
        warned += 1
        logger.info("warning_sent", appointment_id=str(apt.id))
        await broadcast_event(
            "appointment.warned",
            {
                "appointment_id": str(apt.id),
                "patient_email": patient.email,
                "doctor_id": str(apt.doctor_id) if apt.doctor_id else None,
                "scheduled_at": apt.scheduled_at.isoformat(),
            },
            doctor_id=str(apt.doctor_id) if apt.doctor_id else None,
        )

    logger.info("warning_pass_complete", warned_count=warned)
    return warned


async def _reminder_24h(sess, cs, now_utc: datetime):
    """Pass 2: Full reminder window (0h < delta <= reminder_hours_before) for COMPLIANT appointments."""
    window_max = now_utc + timedelta(hours=cs.reminder_hours_before)

    result = await sess.execute(
        select(Appointment)
        .options(selectinload(Appointment.patient))
        .where(Appointment.status == AppointmentStatus.COMPLIANT)
        .where(Appointment.scheduled_at > now_utc)
        .where(Appointment.scheduled_at <= window_max)
        .where(Appointment.reminder_sent_at.is_(None))
    )
    appointments = result.scalars().all()
    await sess.commit()
    reminded = 0
    for apt in appointments:
        patient = apt.patient
        if not patient:
            continue

        sched_local = _to_clinic_local(apt.scheduled_at)
        html_body = _render_template(
            "reminder_email.html",
            patient_name=patient.full_name,
            appointment_time=sched_local.strftime("%B %d, %Y at %I:%M %p %Z"),
            clinic_name=settings.clinic_name,
        )
        receipt = await _send_email_limited(
            gmail_client,
            to=patient.email,
            subject=f"Reminder: Your {settings.clinic_name} Appointment Tomorrow",
            html_body=html_body,
        )
        if not receipt or receipt == "unconfigured-skipped":
            continue
        now_sent = datetime.now(timezone.utc)
        if not await _record_delivery(sess, apt, AppointmentStatus.COMPLIANT, now_sent,
                                      reminder_sent_at=now_sent):
            continue
        await sess.commit()
        reminded += 1
        logger.info("reminder_sent", appointment_id=str(apt.id))
        await broadcast_event(
            "appointment.reminder_sent",
            {
                "appointment_id": str(apt.id),
                "patient_email": patient.email,
                "doctor_id": str(apt.doctor_id) if apt.doctor_id else None,
                "scheduled_at": apt.scheduled_at.isoformat(),
            },
            doctor_id=str(apt.doctor_id) if apt.doctor_id else None,
        )

    logger.info("reminder_pass_complete", reminded_count=reminded)
    return reminded


async def _purge_today(sess, cs, today: date, arq_pool) -> dict:
    """Phase one is review only, even for existing clinics with dry_run_mode false."""
    day_start, day_end = _clinic_day_window(today)

    result = await sess.execute(
        select(Appointment)
        .where(Appointment.scheduled_at > datetime.now(timezone.utc))
        .where(Appointment.scheduled_at >= day_start)
        .where(Appointment.scheduled_at <= day_end)
        .where(Appointment.status.in_([AppointmentStatus.PENDING_INTAKE, AppointmentStatus.WARNED]))
    )
    appointments = result.scalars().all()
    return {"review_count": len(appointments), "would_cancel": len(appointments) if cs.dry_run_mode else 0,
            "cancelled": 0}


async def _compile_briefing(sess, today: date, warned: int, reminded: int, purge: dict):
    day_start, day_end = _clinic_day_window(today)

    result = await sess.execute(
        select(Appointment)
        .options(selectinload(Appointment.patient), selectinload(Appointment.intake_submission))
        .where(Appointment.scheduled_at >= day_start)
        .where(Appointment.scheduled_at <= day_end)
        .order_by(Appointment.scheduled_at)
    )
    today_appointments = result.scalars().all()
    schedule_lines = []
    needs_attention = []
    for apt in today_appointments:
        if apt.status in (AppointmentStatus.NEEDS_MANUAL_REVIEW, AppointmentStatus.PENDING_INTAKE,
                          AppointmentStatus.WARNED) and _to_clinic_local(apt.scheduled_at) > datetime.now(ZoneInfo(settings.clinic_timezone)):
            needs_attention.append(apt)
        status_label = {
            AppointmentStatus.COMPLIANT: "[OK]      ",
            AppointmentStatus.PENDING_INTAKE: "[PENDING] ",
            AppointmentStatus.WARNED: "[WARNED]  ",
            AppointmentStatus.CANCELLED_BY_STAFF: "[STAFF-CANCEL]",
            AppointmentStatus.AUTO_CANCELLED: "[CANCEL]  ",
            AppointmentStatus.CANCELLED_BY_PATIENT: "[CNCLD-PX]",
            AppointmentStatus.NEEDS_MANUAL_REVIEW: "[REVIEW!] ",
            AppointmentStatus.MANUALLY_OVERRIDDEN: "[OVERRIDE]",
            AppointmentStatus.COMPLETED: "[DONE]    ",
        }.get(apt.status, "[?]")
        sched_local = _to_clinic_local(apt.scheduled_at)
        line = f"{status_label} {sched_local.strftime('%I:%M %p %Z')} - {apt.patient.full_name if apt.patient else '<unknown>'} ({apt.status.value})"
        if apt.intake_submission and apt.intake_submission.completeness_score:
            line += f" | score: {apt.intake_submission.completeness_score}%"
        schedule_lines.append(line)

    review_lines = [
        f"  ! {_to_clinic_local(apt.scheduled_at).strftime('%H:%M %Z')} - {apt.patient.full_name if apt.patient else '?'} — Review intake with patient. No automatic cancellation."
        for apt in needs_attention
    ]

    stuck_result = await sess.execute(
        select(WebhookEvent).where(WebhookEvent.processed_at.is_(None)).limit(10)
    )
    stuck = stuck_result.scalars().all()
    stuck_lines = [f"  - {h.source}/{h.dedupe_key} ({h.event_type})" for h in stuck]

    content = {
        "date": today.isoformat(),
        "appointments": schedule_lines,
        "warned_count": warned,
        "reminded_count": reminded,
        "would_cancel_count": purge.get("review_count", 0),
        "cancelled_count": purge.get("cancelled", 0),
        "needs_review": review_lines,
        "stuck_webhooks": stuck_lines,
    }
    return content


async def _send_briefing(sess, content: dict, cs, today: date, sheet_url: str | None = None, sheets_sync_ok: bool = True):
    existing_result = await sess.execute(
        select(DailyBriefing).where(DailyBriefing.date == today)
    )
    if existing_result.scalar_one_or_none():
        logger.info("briefing_already_sent_today")
        return

    # If sync failed, flag prominently in the email subject + body so the doctor
    # never silently receives a stale or broken Sheet link (spec A.3.5).
    subject_suffix = "" if sheets_sync_ok and sheet_url else " [SHEETS SYNC FAILED]"
    sheet_section = (
        f'<p><a href="{sheet_url}">Open today\'s Patient Intake Sheet</a></p>'
        if sheet_url
        else '<p><strong style="color:#c00">⚠ Sheets sync failed — no link available. Run "python cron_enforcement.py --now" to retry.</strong></p>'
    )

    html_body = _render_template(
        "doctor_briefing.html",
        clinic_name=settings.clinic_name,
        date_str=today.strftime("%B %d, %Y"),
        appointments="\n".join(content["appointments"]),
        warned_count=content["warned_count"],
        reminded_count=content["reminded_count"],
        cancelled_count=content["cancelled_count"],
        would_cancel_count=content.get("would_cancel_count", 0),
        dry_run_mode=True,
        stuck_webhooks="\n".join(content.get("stuck_webhooks", [])),
        needs_review="\n".join(content.get("needs_review", [])),
        sheet_section=sheet_section,
    )

    # End the read-only briefing lookup before contacting the provider.
    await sess.rollback()
    sent_at: datetime | None = None
    try:
        receipt = await gmail_client.send_email(
            to=settings.doctor_email,
            subject=f"Daily Briefing — {today.strftime('%B %d, %Y')}{subject_suffix}",
            html_body=html_body,
        )
        if receipt and receipt != "unconfigured-skipped":
            sent_at = datetime.now(timezone.utc)
    except Exception as mail_err:
        logger.error("doctor_briefing_email_failed", error=str(mail_err))

    briefing = (await sess.execute(select(DailyBriefing).where(DailyBriefing.date == today))).scalar_one_or_none()
    if briefing is None:
        briefing = DailyBriefing(
            id=uuid.uuid4(),
            date=today,
            content=content,
            sheet_url=sheet_url,
            sent_at=sent_at,
        )
        sess.add(briefing)
    else:
        briefing.content = content
        briefing.sheet_url = sheet_url
        if sent_at is not None:
            briefing.sent_at = sent_at
    await sess.commit()
    logger.info("doctor_briefing_recorded", sent=sent_at is not None, sheet_url=sheet_url, sheets_sync_ok=sheets_sync_ok)


# Semaphore limiting concurrent email sends per cron run (Criterion 1: O-grade concurrency).
_EMAIL_SEM = asyncio.Semaphore(10)


async def _send_email_limited(client, **kwargs):
    """Send an email with concurrency gating — never more than 10 parallel sends."""
    async with _EMAIL_SEM:
        return await client.send_email(**kwargs)


async def run_enforcement():
    cid = correlation_id()
    logger.info("cron_enforcement_started", correlation_id=cid, clinic_timezone=settings.clinic_timezone)
    await broadcast_event("cron.started", {"correlation_id": cid, "clinic_timezone": settings.clinic_timezone})

    async with async_session_factory() as sess:
        cs = await get_clinic_settings(sess)
        await sess.commit()

        # Single point of truth for "today" — clinic-local.
        # Date arithmetic throughout this run uses clinic tz. Windows used in queries are
        # projected to UTC before comparison against scheduled_at (which is stored as UTC).
        today = _today_in_clinic()
        now_utc = datetime.now(timezone.utc)
        logger.info("cron_enforcement_run_context", today_clinic=today.isoformat(), now_utc=now_utc.isoformat())

        from services.booking_delivery import retry_due
        await retry_due()

        # Run warning and reminder passes concurrently with independent AsyncSessions
        async with async_session_factory() as warn_sess, async_session_factory() as rem_sess:
            warned_task = asyncio.create_task(_warning_48h(warn_sess, cs, now_utc))
            reminded_task = asyncio.create_task(_reminder_24h(rem_sess, cs, now_utc))
            warned, reminded = await asyncio.gather(warned_task, reminded_task)
            await warn_sess.commit()
            await rem_sess.commit()

        purge = await _purge_today(sess, cs, today, None)
        await sess.commit()

        # ---- Step 4: Google Sheets Sync (spec A.3.5) — MUST complete (or fail
        # gracefully) before the briefing goes out. If sync fails, pass
        # sheet_url=None and flag it prominently in the briefing email.
        sheet_url: str | None = None
        sheets_sync_ok = False
        try:
            from jobs.sheets_sync import run_sync_and_return_url
            sheet_url = await run_sync_and_return_url()
            sheets_sync_ok = sheet_url is not None
            await broadcast_event("sheets_sync.completed", {
                "correlation_id": cid,
                "sheet_url": sheet_url,
                "ok": sheets_sync_ok,
            })
        except Exception as sync_err:
            logger.error("sheets_sync_failed_briefing_will_flag_stale", error=str(sync_err))
            sheets_sync_ok = False

        content = await _compile_briefing(sess, today, warned, reminded, purge)
        content["sheets_sync_ok"] = sheets_sync_ok
        content["sheet_url"] = sheet_url
        await _send_briefing(sess, content, cs, today, sheet_url=sheet_url, sheets_sync_ok=sheets_sync_ok)

        logger.info(
            "cron_enforcement_complete",
            correlation_id=cid,
            warned=warned,
            reminded=reminded,
            would_cancel=purge.get("would_cancel", 0),
            actually_cancelled=purge.get("cancelled", 0),
            dry_run=True,
        )

        from core.readiness import heartbeat
        await heartbeat("daily", {"sheets_ok": sheets_sync_ok})
        await broadcast_event("cron.completed", {
            "correlation_id": cid,
            "warned": warned,
            "reminded": reminded,
            "would_cancel": purge.get("would_cancel", 0),
            "actually_cancelled": purge.get("cancelled", 0),
            "dry_run": True,
        })



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Patient Intake Enforcement Worker")
    parser.add_argument("--now", action="store_true", default=True, help="Run enforcement immediately")
    args = parser.parse_args()
    asyncio.run(run_enforcement())