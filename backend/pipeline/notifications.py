"""pipeline/notifications.py — send intake request emails with Ref token."""
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from core.logging import get_logger
from core.config import settings
from services.gmail_client import gmail_client

logger = get_logger("notifications")


async def send_intake_request_email(ctx, appointment_id: str, correlation_id: str = "") -> dict:
    """Send an intake-request email to a patient with a hidden Ref: #<ref_code> token."""
    from uuid import UUID as _UUID
    from zoneinfo import ZoneInfo
    from services.scheduling import utc
    from models import Appointment, AppointmentStatus
    from core.database import async_session_factory
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    try:
        apt_uuid = _UUID(str(appointment_id))
    except (ValueError, TypeError):
        return {"sent": False, "reason": "invalid_appointment_id"}

    async with async_session_factory() as sess:
        result = await sess.execute(
            select(Appointment).options(selectinload(Appointment.patient)).where(Appointment.id == apt_uuid)
        )
        apt = result.scalar_one_or_none()
        if not apt:
            logger.warning("intake_email_skip_no_appointment", appointment_id=appointment_id)
            return {"sent": False, "reason": "appointment_not_found"}

        if apt.status not in (AppointmentStatus.PENDING_INTAKE, AppointmentStatus.WARNED):
            return {"sent": False, "reason": "intake_no_longer_pending"}
        if utc(apt.scheduled_at) <= datetime.now(timezone.utc):
            return {"sent": False, "reason": "visit_elapsed"}
        patient = apt.patient
        if not patient:
            logger.warning("intake_email_skip_no_patient", appointment_id=appointment_id)
            return {"sent": False, "reason": "no_patient"}

        ref_code = apt.ref_code or ""

        template_dir = Path(__file__).parent.parent / "templates"
        env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=select_autoescape(["html"]),
        )
        template = env.get_template("intake_request.html")
        html_body = template.render(
            ref_code=ref_code,
            clinic_name=settings.clinic_name,
            appointment_date=utc(apt.scheduled_at).astimezone(ZoneInfo(settings.clinic_timezone)).strftime("%B %d, %Y at %I:%M %p %Z") if apt.scheduled_at else "",
        )

        subject = f"Intake Request — {settings.clinic_name}"
        msg_id = await gmail_client.send_email(
            to=patient.email,
            subject=subject,
            html_body=html_body,
        )
        logger.info("intake_email_sent", appointment_id=appointment_id, msg_id=msg_id)
        return {"sent": True, "msg_id": msg_id}
