"""jobs/gmail_watch_renewal.py — Gmail Watch renewal job and health verification."""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.database import async_session_factory
from core.logging import get_logger
from models import GmailWatchState
from services.gmail_client import gmail_client

logger = get_logger("jobs.gmail_watch_renewal")


async def check_watch_health(sess: AsyncSession) -> dict:
    """Check Gmail Watch lease status and health."""
    try:
        result = await sess.execute(
            select(GmailWatchState).order_by(GmailWatchState.renewed_at.desc()).limit(1)
        )
        state = result.scalar_one_or_none()
        if not state:
            return {"active": False, "error": "No watch state found"}
        now = datetime.now(timezone.utc)
        hours_remaining = (state.watch_expiration - now).total_seconds() / 3600
        return {
            "active": state.watch_expiration > now,
            "history_id": state.history_id,
            "expiration": state.watch_expiration.isoformat() if state.watch_expiration else None,
            "hours_remaining": round(hours_remaining, 2) if hours_remaining > 0 else 0,
        }
    except Exception as e:
        return {"active": False, "error": str(e)}


async def renew_gmail_watch() -> dict:
    """Call Gmail users.watch() and persist updated GmailWatchState expiration."""
    try:
        res = await gmail_client.watch()
    except (HttpError, RefreshError) as exc:
        logger.warning(
            "gmail_watch_renewal_skipped",
            topic=settings.gmail_topic_name,
            error=str(exc),
        )
        return {"active": False, "skipped": True, "error": str(exc)}
    now = datetime.now(timezone.utc)
    exp_ms = int(res.get("expiration", 0))
    expiration = (
        datetime.fromtimestamp(exp_ms / 1000.0, tz=timezone.utc)
        if exp_ms
        else now + timedelta(days=7)
    )
    history_id = str(res.get("historyId", "0"))

    async with async_session_factory() as sess:
        state = GmailWatchState(
            id=uuid.uuid4(),
            history_id=history_id,
            watch_expiration=expiration,
            renewed_at=now,
        )
        sess.add(state)
        await sess.commit()

    logger.info("gmail_watch_state_persisted", history_id=history_id, expiration=expiration.isoformat())
    return {"history_id": history_id, "expiration": expiration.isoformat()}


if __name__ == "__main__":
    asyncio.run(renew_gmail_watch())
