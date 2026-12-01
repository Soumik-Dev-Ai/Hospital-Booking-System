import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.lives import broadcast_event
from core.config import settings
from core.database import get_db
from core.logging import correlation_id, get_logger
from core.security import verify_calendly_webhook
from models import Appointment, AppointmentStatus, Patient, WebhookEvent, generate_ref_code
from pipeline.notifications import send_intake_request_email
from schemas.schemas import CalendlyWebhookPayload

router = APIRouter(tags=["webhooks"])
logger = get_logger("webhooks.calendly")


def _extract_event_uuid(data: dict) -> str:
    scheduled_uri = (data.get("scheduled_event") or {}).get("uri", "")
    if scheduled_uri:
        return scheduled_uri.rstrip("/").split("/")[-1]
    if data.get("event_uuid"):
        return str(data["event_uuid"])
    return (data.get("uri") or "").rstrip("/").split("/")[-1]


@router.post("/calendly")
async def calendly_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    background_tasks: BackgroundTasks = None,
):
    cid = correlation_id()
    logger.info("calendly_webhook_received", correlation_id=cid)

    body_bytes = await request.body()
    raw_body = body_bytes.decode("utf-8")

    if not settings.calendly_webhook_signing_key:
        logger.error("calendly_signing_key_unset_ENDPOINT_DISABLED", correlation_id=cid)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Webhook verification not configured")

    signature = request.headers.get("Calendly-Webhook-Signature")
    timestamp = request.headers.get("Calendly-Webhook-Timestamp")
    if not signature or not timestamp:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing signature headers")

    if not verify_calendly_webhook(body_bytes, signature, timestamp):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        payload = CalendlyWebhookPayload.model_validate_json(raw_body)
    except Exception as e:
        logger.error("calendly_payload_validation_failed", correlation_id=cid, error=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid payload")

    event = payload.event
    data = payload.payload
    event_uuid = _extract_event_uuid(data)

    existing = await db.execute(select(WebhookEvent).where(WebhookEvent.dedupe_key == event_uuid))
    if existing.scalar_one_or_none():
        return {"status": "duplicate_ignored"}

    await broadcast_event("webhook.calendly_received", {
        "event_uuid": event_uuid,
        "event_type": event,
        "correlation_id": cid,
    })

    webhook_event = WebhookEvent(
        id=uuid.uuid4(),
        source="calendly",
        dedupe_key=event_uuid,
        event_type=event,
        raw_payload=data,
    )

    try:
        if event == "invitee.created":
            await _handle_booking(db, data, cid, background_tasks)
        elif event == "invitee.canceled":
            await _handle_cancellation(db, data, cid)
        webhook_event.processed_at = datetime.now(timezone.utc)
    except HTTPException:
        raise
    except Exception as e:
        webhook_event.error_message = str(e)
        logger.error("calendly_handler_error", correlation_id=cid, error=str(e))

    db.add(webhook_event)
    await db.commit()
    return {"status": "ok", "event_uuid": event_uuid}


async def handle_booking_webhook(db: AsyncSession, payload: dict, cid: str | None = None) -> None:
    """Replay helper invoked by api/webhooks_admin.py."""
    await _handle_booking(db, payload, cid or correlation_id(), None)


async def _handle_booking(
    db: AsyncSession,
    data: dict,
    cid: str,
    background_tasks: BackgroundTasks | None = None,
):
    invitee = data.get("invitee") or data
    email = (invitee.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing invitee email")

    name = invitee.get("name", "") or email.split("@")[0]
    phone = ""
    for qa in (invitee.get("questions_and_responses") or []):
        if isinstance(qa, dict) and "phone" in str(qa.get("question", "")).lower():
            phone = qa.get("answer", "")
            break

    event_uuid = _extract_event_uuid(data)
    scheduled_at_iso = (data.get("scheduled_event") or {}).get("start_time") or data.get("start_time")
    if not scheduled_at_iso:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing scheduled_event.start_time")
    scheduled_at = datetime.fromisoformat(scheduled_at_iso.replace("Z", "+00:00"))

    event_type_uri = (data.get("scheduled_event") or {}).get("event_type") or data.get("event_type")
    doctor_id_value = None
    if event_type_uri:
        from models import Doctor
        doc_row = (
            await db.execute(select(Doctor).where(Doctor.calendly_event_type_uri == event_type_uri))
        ).scalar_one_or_none()
        if doc_row:
            doctor_id_value = doc_row.id

    patient = (
        await db.execute(select(Patient).where(func.lower(Patient.email) == email))
    ).scalar_one_or_none()
    if not patient:
        patient = Patient(id=uuid.uuid4(), full_name=name, email=email, phone=phone)
        db.add(patient)
        await db.flush()
    else:
        patient.full_name = name
        if phone:
            patient.phone = phone

    if (await db.execute(select(Appointment).where(Appointment.calendly_event_uuid == event_uuid))).scalar_one_or_none():
        return

    appointment = Appointment(
        id=uuid.uuid4(),
        patient_id=patient.id,
        ref_code=generate_ref_code(),
        calendly_event_uuid=event_uuid,
        scheduled_at=scheduled_at,
        status=AppointmentStatus.PENDING_INTAKE,
        doctor_id=doctor_id_value,
    )
    db.add(appointment)
    await db.flush()

    if background_tasks is not None:
        background_tasks.add_task(send_intake_request_email, {}, str(appointment.id), cid)

    await broadcast_event(
        "intake.request_queued",
        {
            "appointment_id": str(appointment.id),
            "patient_email": patient.email,
            "doctor_id": str(doctor_id_value) if doctor_id_value else None,
            "scheduled_at": appointment.scheduled_at.isoformat(),
            "correlation_id": cid,
        },
        doctor_id=str(doctor_id_value) if doctor_id_value else None,
    )


async def _handle_cancellation(db: AsyncSession, data: dict, cid: str):
    event_uuid = _extract_event_uuid(data)
    appointment = (
        await db.execute(
            select(Appointment).where(Appointment.calendly_event_uuid == event_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if appointment and appointment.status not in (
        AppointmentStatus.COMPLETED,
        AppointmentStatus.CANCELLED_BY_PATIENT,
        AppointmentStatus.AUTO_CANCELLED,
    ):
        appointment.status = AppointmentStatus.CANCELLED_BY_PATIENT
        appointment.updated_at = datetime.now(timezone.utc)
        await broadcast_event(
            "appointment.cancelled_by_patient",
            {
                "appointment_id": str(appointment.id),
                "calendly_event_uuid": event_uuid,
                "doctor_id": str(appointment.doctor_id) if appointment.doctor_id else None,
                "correlation_id": cid,
            },
            doctor_id=str(appointment.doctor_id) if appointment.doctor_id else None,
        )
