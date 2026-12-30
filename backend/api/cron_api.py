import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from core.database import get_db
from core.security import require_admin
from models import DailyBriefing
from schemas.schemas import PaginatedResponse, DailyBriefingOut

router = APIRouter(prefix="/api/cron", tags=["cron"])


@router.post("/trigger")
async def trigger_cron(
    background_tasks: BackgroundTasks,
    staff: dict = Depends(require_admin),
):
    script_path = Path(__file__).parent.parent / "cron_enforcement.py"
    background_tasks.add_task(_run_enforcement_script, str(script_path))
    return {"status": "triggered", "message": "Enforcement worker started in background"}


@router.get("/history", response_model=PaginatedResponse)
async def cron_history(
    page: int = 1,
    page_size: int = 20,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    query = select(DailyBriefing).order_by(DailyBriefing.created_at.desc())
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [DailyBriefingOut.model_validate(b) for b in result.scalars().all()]
    return PaginatedResponse(items=items, total=len(items), page=page, page_size=page_size)


def _run_enforcement_script(script_path: str):
    try:
        result = subprocess.run(
            [sys.executable, script_path, "--now"],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=str(Path(script_path).parent),
        )
        if result.returncode != 0:
            import structlog

            logger = structlog.get_logger("cron.trigger")
            logger.error("cron_trigger_failed", stderr=result.stderr[:1000])
    except Exception as e:
        import structlog

        logger = structlog.get_logger("cron.trigger")
        logger.error("cron_trigger_exception", error=str(e))


@router.get("/booking-actions")
async def pending_booking_actions(db: AsyncSession = Depends(get_db), staff: dict = Depends(require_admin)):
    """Expose delivery backlog without patient details or message contents."""
    from models.models import BookingAction

    rows = await db.scalars(
        select(BookingAction)
        .where(BookingAction.completed_at.is_(None))
        .order_by(BookingAction.id)
        .limit(100)
    )
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "appointment_id": row.appointment_id,
            "attempts": row.attempts,
            "next_attempt": row.available_at,
            "needs_review": row.attempts >= 8,
        }
        for row in rows
    ]


@router.post("/booking-actions/{action_id}/retry")
async def retry_booking_action(
    action_id: int, db: AsyncSession = Depends(get_db), staff: dict = Depends(require_admin)
):
    from datetime import datetime, timezone
    from models import ActorType, AuditLog
    from models.models import BookingAction
    from services.booking_delivery import deliver
    from services.scheduling import utc

    task = await db.scalar(select(BookingAction).filter_by(id=action_id).with_for_update())
    if not task:
        raise HTTPException(404, "Action not found")
    if task.completed_at or utc(task.available_at) > datetime.now(timezone.utc):
        raise HTTPException(409, "Action is complete, leased or in backoff")
    task.attempts = 0
    db.add(
        AuditLog(
            actor_type=ActorType.ADMIN,
            action="RETRY_BOOKING_ACTION",
            entity_type="Appointment",
            entity_id=task.appointment_id,
            details={"by": staff["email"], "action_id": action_id},
        )
    )
    await db.commit()
    await deliver(db, task.appointment_id, include_intake=True)
    await db.refresh(task)
    return {"completed": task.completed_at is not None}


@router.get("/failed-intake")
async def failed_intake(db: AsyncSession = Depends(get_db), staff: dict = Depends(require_admin)):
    from services.intake_queue import IntakeJob, MAX_ATTEMPTS

    rows = await db.scalars(
        select(IntakeJob)
        .where(IntakeJob.completed_at.is_(None), IntakeJob.attempts >= MAX_ATTEMPTS)
        .order_by(IntakeJob.created_at)
        .limit(100)
    )
    return [{"message_id": r.message_id, "attempts": r.attempts, "created_at": r.created_at} for r in rows]


@router.post("/failed-intake/{message_id}/retry")
async def retry_intake(
    message_id: str, db: AsyncSession = Depends(get_db), staff: dict = Depends(require_admin)
):
    from services.intake_queue import replay

    await replay(db, message_id, staff["email"])
    return {"queued": True}


@router.get("/operations")
async def operations(db: AsyncSession = Depends(get_db), staff: dict = Depends(require_admin)):
    """Operational signals only. Independent dependencies do not fail the write probe."""
    from datetime import datetime, timezone
    from sqlalchemy import func
    from models import Appointment, TimeSlot
    from models.models import JobState, BookingAction, IntakeJob
    from services.intake_queue import MAX_ATTEMPTS
    from services.scheduling import CANCELLED, utc
    from core.metrics import metrics
    from api import lives

    now = datetime.now(timezone.utc)
    result = {"local": metrics.summary(), "relay_connected": lives.relay_connected}
    for key, table, limit in (("delivery", BookingAction, 8), ("intake", IntakeJob, MAX_ATTEMPTS)):
        count, oldest, failed = (
            await db.execute(
                select(
                    func.count(), func.min(table.created_at), func.count().filter(table.attempts >= limit)
                ).where(table.completed_at.is_(None))
            )
        ).one()
        result[key] = {
            "pending": count,
            "exhausted": failed,
            "oldest_seconds": max(0, int((now - utc(oldest)).total_seconds())) if oldest else 0,
        }
    result["jobs"] = {}
    for name, seconds in (("worker", 120), ("daily", 26 * 3600)):
        row = await db.get(JobState, name)
        result["jobs"][name] = {
            "last": row.stamp if row else None,
            "overdue": not row or (now - utc(row.stamp)).total_seconds() > seconds,
        }
    result["snapshots"] = [
        {"stamp": r.stamp, "metrics": r.details}
        for r in await db.scalars(
            select(JobState).where(JobState.name.like("api:%")).order_by(JobState.stamp.desc()).limit(20)
        )
    ]
    reservations = (
        select(Appointment.time_slot_id.label("slot"), func.count().label("total"))
        .where(Appointment.time_slot_id.is_not(None), Appointment.status.notin_(CANCELLED))
        .group_by(Appointment.time_slot_id)
        .subquery()
    )
    result["slot_discrepancies"] = await db.scalar(
        select(func.count())
        .select_from(TimeSlot)
        .outerjoin(reservations, reservations.c.slot == TimeSlot.id)
        .where((TimeSlot.is_booked != reservations.c.slot.is_not(None)) | (reservations.c.total > 1))
    )
    return result
