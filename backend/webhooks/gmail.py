import base64
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.lives import broadcast_event
from core.database import get_db
from core.logging import correlation_id, get_logger
from core.security import verify_pubsub_token
from models import (
    ActorType,
    Appointment,
    AppointmentStatus,
    AuditLog,
    GmailWatchState,
    Patient,
    WebhookEvent,
)
from pipeline.ai_parser import process_intake_reply
from services.ai_edge_cases import filter_attachments, sanitize_incoming_text
from services.gmail_client import gmail_client

router = APIRouter(tags=["webhooks"])
logger = get_logger("webhooks.gmail")

_REPLY_ELIGIBLE_STATUSES = [AppointmentStatus.PENDING_INTAKE, AppointmentStatus.WARNED]


def _extract_history_id(body: dict) -> str | None:
    message = body.get("message") or {}
    if message.get("historyId") or message.get("history_id"):
        return str(message.get("historyId") or message.get("history_id"))
    raw_data = message.get("data")
    if raw_data:
        try:
            padded = raw_data + "=" * (-len(raw_data) % 4)
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
            inner = json.loads(decoded)
            if isinstance(inner, dict) and (inner.get("historyId") or inner.get("history_id")):
                return str(inner.get("historyId") or inner.get("history_id"))
        except Exception:
            pass
    return None


@router.post("/gmail")
async def gmail_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    background_tasks: BackgroundTasks = None,
):
    cid = correlation_id()
    logger.info("gmail_webhook_received", correlation_id=cid)

    auth_header = request.headers.get("Authorization", "")
    if not verify_pubsub_token(auth_header):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Pub/Sub token")

    body = await request.json()
    return await _process_gmail_push(db, body, cid, background_tasks)


async def handle_gmail_push(db: AsyncSession, body: dict, cid: str | None = None) -> dict:
    """Replay helper invoked by api/webhooks_admin.py."""
    return await _process_gmail_push(db, body, cid or correlation_id(), None, is_replay=True)


async def _process_gmail_push(
    db: AsyncSession,
    body: dict,
    cid: str,
    background_tasks: BackgroundTasks | None = None,
    *,
    is_replay: bool = False,
) -> dict:
    history_id = _extract_history_id(body)
    if not history_id:
        return {"status": "acked_no_history_id"}

    if not is_replay:
        existing = await db.execute(select(WebhookEvent).where(WebhookEvent.dedupe_key == history_id))
        if existing.scalar_one_or_none():
            return {"status": "duplicate_ignored"}

    await broadcast_event("webhook.gmail_received", {"history_id": history_id, "correlation_id": cid})

    webhook_event = None
    if not is_replay:
        webhook_event = WebhookEvent(
            id=uuid.uuid4(),
            source="gmail_pubsub",
            dedupe_key=history_id,
            event_type="gmail_push",
            raw_payload=body,
        )
        db.add(webhook_event)

    prior_watch_state = await _get_latest_watch_state(db)
    last_id = prior_watch_state.history_id if prior_watch_state else "0"
    new_history_id = None
    processed = 0
    processing_failed = False

    try:
        history_result = await gmail_client.history_list(last_id)
        new_history_id = history_result.get("historyId", last_id)

        for change in history_result.get("history", []):
            for msg_added in change.get("messagesAdded", []):
                msg_id = (msg_added.get("message") or {}).get("id")
                full_msg = await gmail_client.get_message(msg_id)
                if not full_msg:
                    continue

                from_addr = gmail_client.extract_from_address(full_msg)
                if not from_addr:
                    continue
                sender_norm = from_addr.strip().lower()

                subj = " ".join(
                    h.get("value", "")
                    for h in full_msg.get("payload", {}).get("headers", [])
                    if (h.get("name") or "").lower() == "subject"
                )
                body_text = gmail_client.decode_message_body(full_msg)
                combined_text = f"{body_text} {subj}".strip()

                firewall_result = sanitize_incoming_text(combined_text)
                if firewall_result.matched_patterns:
                    logger.warning(
                        "gmail_prompt_injection_quarantined",
                        correlation_id=cid,
                        from_addr=sender_norm,
                        patterns=firewall_result.matched_patterns,
                    )
                    continue

                attachments = gmail_client.extract_attachments(full_msg)
                _, rejected = filter_attachments(attachments)
                if rejected:
                    logger.warning(
                        "gmail_unsafe_attachments_rejected",
                        correlation_id=cid,
                        from_addr=sender_norm,
                        filenames=[i.get("filename") for i in rejected],
                    )

                ref_code = gmail_client.extract_ref_id(combined_text)
                appointment: Appointment | None = None
                if ref_code:
                    appointment = (
                        await db.execute(
                            select(Appointment)
                            .options(selectinload(Appointment.patient))
                            .where(Appointment.ref_code == ref_code)
                        )
                    ).scalar_one_or_none()
                    if appointment and appointment.patient:
                        if appointment.patient.email.strip().lower() != sender_norm:
                            db.add(AuditLog(
                                id=uuid.uuid4(),
                                actor_type=ActorType.SYSTEM,
                                action="SPOOFED_REF_REPLY",
                                entity_type="Appointment",
                                entity_id=appointment.id,
                                details={"from_addr": sender_norm, "ref_code": ref_code},
                            ))
                            appointment = None
                            continue

                reply_text = gmail_client.extract_reply_text(full_msg)
                if not reply_text.strip():
                    continue

                if not appointment:
                    appointment = (
                        await db.execute(
                            select(Appointment)
                            .join(Patient, Appointment.patient_id == Patient.id)
                            .where(
                                func.lower(Patient.email) == sender_norm,
                                Appointment.status.in_(_REPLY_ELIGIBLE_STATUSES),
                            )
                            .order_by(Appointment.scheduled_at.asc())
                        )
                    ).scalars().first()

                if not appointment:
                    db.add(AuditLog(
                        id=uuid.uuid4(),
                        actor_type=ActorType.SYSTEM,
                        action="UNMATCHED_REPLY",
                        entity_type="Patient",
                        entity_id=uuid.UUID(int=0),
                        details={"from_addr": sender_norm, "subject": subj[:200]},
                    ))
                    continue

                if background_tasks is not None:
                    background_tasks.add_task(process_intake_reply, {}, str(appointment.id), reply_text, cid)
                else:
                    await process_intake_reply({}, str(appointment.id), reply_text, cid)

                await broadcast_event(
                    "intake.reply_received",
                    {
                        "appointment_id": str(appointment.id),
                        "from_addr": sender_norm,
                        "ref_code": ref_code,
                        "doctor_id": str(appointment.doctor_id) if appointment.doctor_id else None,
                        "correlation_id": cid,
                    },
                    doctor_id=str(appointment.doctor_id) if appointment.doctor_id else None,
                )
                processed += 1

        if new_history_id and not processing_failed:
            if prior_watch_state:
                prior_watch_state.history_id = str(new_history_id)
            else:
                db.add(GmailWatchState(
                    id=uuid.uuid4(),
                    history_id=str(new_history_id),
                    watch_expiration=datetime.now(timezone.utc),
                ))

        if webhook_event is not None:
            webhook_event.processed_at = datetime.now(timezone.utc)
            webhook_event.error_message = None

    except Exception as e:
        processing_failed = True
        if webhook_event is not None:
            webhook_event.error_message = str(e)
        logger.error("gmail_handler_error_no_cursor_advance", correlation_id=cid, error=str(e))

    await db.commit()
    return {"status": "ok", "processed_messages": processed, "cursor_advanced": not processing_failed}


async def _get_latest_watch_state(db: AsyncSession) -> GmailWatchState | None:
    result = await db.execute(
        select(GmailWatchState).order_by(GmailWatchState.renewed_at.desc()).limit(1)
    )
    return result.scalar_one_or_none()
