from datetime import datetime, time, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from core.database import get_db
from core.security import require_admin
from models import AuditLog
from schemas.schemas import AuditLogOut, PaginatedResponse

router = APIRouter(prefix="/api/audit-log", tags=["audit"])


def _parse_iso_dt(value: str, *, end_of_day: bool = False) -> datetime:
    raw = value.strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid ISO date/datetime: {value}")
    if end_of_day and len(raw) == 10:
        dt = datetime.combine(dt.date(), time(23, 59, 59, 999999), tzinfo=timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@router.get("", response_model=PaginatedResponse)
async def list_audit_logs(
    entity_type: str | None = Query(None),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(require_admin),
):
    query = select(AuditLog)
    count_query = select(func.count(AuditLog.id))
    if entity_type:
        query = query.where(AuditLog.entity_type == entity_type)
        count_query = count_query.where(AuditLog.entity_type == entity_type)
    if from_date:
        dt_from = _parse_iso_dt(from_date)
        query = query.where(AuditLog.created_at >= dt_from)
        count_query = count_query.where(AuditLog.created_at >= dt_from)
    if to_date:
        dt_to = _parse_iso_dt(to_date, end_of_day=True)
        query = query.where(AuditLog.created_at <= dt_to)
        count_query = count_query.where(AuditLog.created_at <= dt_to)

    total = await db.scalar(count_query)
    query = query.order_by(AuditLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [AuditLogOut.model_validate(a) for a in result.scalars().all()]
    return PaginatedResponse(items=items, total=total or 0, page=page, page_size=page_size)
