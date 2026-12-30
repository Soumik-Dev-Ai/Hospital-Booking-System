"""Acknowledge messages only after the encrypted job and cursor are committed."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from core.database import async_session_factory
from core.encryption import encrypt_text, decrypt_text
from models import AuditLog, ActorType
from models.models import IntakeJob
from pipeline.ai_parser import process_intake_reply
from services.scheduling import utc

MAX_ATTEMPTS = 5


def now():
    return datetime.now(timezone.utc)


async def enqueue(db, message_id, appointment_id, reply):
    if not message_id or not reply.strip():
        raise ValueError("A message ID and nonempty reply are required")
    if await db.get(IntakeJob, message_id):
        return False
    try:
        async with db.begin_nested():
            db.add(IntakeJob(message_id=message_id, appointment_id=appointment_id, body=encrypt_text(reply)))
            await db.flush()
    except IntegrityError:
        if await db.get(IntakeJob, message_id) is None:
            raise
        return False
    return True


async def replay(db, key, email):
    item = await db.get(IntakeJob, key, with_for_update=True)
    if not item:
        raise HTTPException(404, "Job not found")
    if item.completed_at or item.attempts < MAX_ATTEMPTS or (item.lease and utc(item.available_at) > now()):
        raise HTTPException(409, "Only exhausted and unleased jobs may be replayed")
    item.attempts, item.available_at, item.lease = 0, now(), None
    db.add(
        AuditLog(
            actor_type=ActorType.ADMIN,
            action="REPLAY_INTAKE",
            entity_type="Appointment",
            entity_id=item.appointment_id,
            details={"by": email},
        )
    )
    await db.commit()


async def finish(db, key, lease):
    result = await db.execute(
        update(IntakeJob)
        .where(IntakeJob.message_id == key, IntakeJob.lease == lease, IntakeJob.completed_at.is_(None))
        .values(body=None, completed_at=now(), lease=None)
    )
    if result.rowcount != 1:
        raise RuntimeError("Intake lease changed")


async def drain(factory=async_session_factory, limit=20):
    async with factory() as db:
        ids = (
            await db.scalars(
                select(IntakeJob.message_id)
                .where(
                    IntakeJob.completed_at.is_(None),
                    IntakeJob.attempts < MAX_ATTEMPTS,
                    IntakeJob.available_at <= now(),
                )
                .order_by(IntakeJob.available_at)
                .limit(limit)
            )
        ).all()
    for key in ids:
        lease = uuid.uuid4()
        async with factory() as db:
            item = (
                await db.execute(
                    update(IntakeJob)
                    .where(
                        IntakeJob.message_id == key,
                        IntakeJob.completed_at.is_(None),
                        IntakeJob.attempts < MAX_ATTEMPTS,
                        IntakeJob.available_at <= now(),
                    )
                    .values(
                        attempts=IntakeJob.attempts + 1,
                        available_at=now() + timedelta(minutes=5),
                        lease=lease,
                    )
                    .returning(IntakeJob)
                )
            ).scalar_one_or_none()
            await db.commit()
            if not item:
                continue
        try:
            body = decrypt_text(item.body)
            if not body:
                raise RuntimeError("Unreadable encrypted reply")
            async with asyncio.timeout(150):
                result = await process_intake_reply(
                    {"job": (key, lease), "factory": factory}, str(item.appointment_id), body
                )
            if result.get("status") == "error":
                raise RuntimeError("Intake processing failed")
            # The parser acknowledges in its own business transaction. Also support
            # idempotent handlers that do not mutate the visit.
            async with factory() as db:
                current = await db.get(IntakeJob, key)
                if current.lease == lease:
                    await finish(db, key, lease)
                    await db.commit()
        except Exception:
            async with factory() as db:
                await db.execute(
                    update(IntakeJob)
                    .where(IntakeJob.message_id == key, IntakeJob.lease == lease)
                    .values(lease=None, available_at=now() + timedelta(seconds=30 * 2**item.attempts))
                )
                await db.commit()
