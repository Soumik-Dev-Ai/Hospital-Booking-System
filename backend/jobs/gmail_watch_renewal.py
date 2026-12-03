"""jobs/gmail_watch_renewal.py — Gmail Watch renewal, expiry tracking, and alert reminders."""
import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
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

_REMINDER_WINDOW_HOURS = 36.0  # Covers "1 day before expiry" for once-daily 08:00 IST cron


def _parse_iso_utc(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def _get_redis():
    dsn = os.getenv("REDIS_URL") or settings.redis_url
    if not dsn or "localhost" in dsn and settings.app_env == "test":
        return None
    try:
        return aioredis.from_url(dsn, decode_responses=True, socket_connect_timeout=2.0, socket_timeout=2.0)
    except Exception:
        return None


async def _resolve_refresh_issued_at(rc, token_fp: str, now: datetime) -> datetime:
    env_dt = _parse_iso_utc(os.getenv("GMAIL_REFRESH_TOKEN_ISSUED_AT") or settings.gmail_refresh_token_issued_at)
    if env_dt is not None:
        return env_dt
    key = f"gmail:refresh_token:issued:{token_fp}"
    if rc is not None:
        try:
            cached = await rc.get(key)
            parsed = _parse_iso_utc(cached or "")
            if parsed is not None:
                return parsed
            await rc.set(key, now.isoformat(), ex=14 * 86400)
        except Exception:
            pass
    return now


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


async def check_and_send_expiry_reminders(now: datetime | None = None) -> dict:
    """Email ALERT_RECIPIENT_EMAIL ~1 day before Gmail watch or OAuth refresh token expires."""
    recipient = (os.getenv("ALERT_RECIPIENT_EMAIL") or settings.alert_recipient_email or "").strip()
    if not recipient:
        return {"sent": False, "reason": "alert_recipient_email_not_configured"}

    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.clinic_timezone or "Asia/Kolkata")
    rc = await _get_redis()
    alerts: list[str] = []
    dedup_keys: list[tuple[str, int]] = []

    try:
        # 1. Check Gmail Pub/Sub watch lease (stored in DB)
        async with async_session_factory() as sess:
            watch_health = await check_watch_health(sess)
        hrs_watch = watch_health.get("hours_remaining", 0)
        watch_due = (not watch_health.get("active")) or hrs_watch <= _REMINDER_WINDOW_HOURS
        if watch_due:
            watch_key = f"gmail:watch_expiry_reminded:{watch_health.get('history_id') or 'none'}"
            already = bool(await rc.get(watch_key)) if rc else False
            if not already:
                exp_str = watch_health.get("expiration") or "expired / missing"
                alerts.append(
                    f"<li><strong>Gmail Pub/Sub Watch Lease</strong>: "
                    f"{'inactive/expired' if not watch_health.get('active') else f'~{hrs_watch:.1f}h left'} "
                    f"(expires <code>{exp_str}</code>).</li>"
                )
                dedup_keys.append((watch_key, 86400))

        # 2. Check Testing-mode Gmail OAuth refresh token (~7-day TTL)
        token = (os.getenv("GMAIL_REFRESH_TOKEN") or settings.gmail_refresh_token or "").strip()
        ttl_days = int(os.getenv("GMAIL_OAUTH_REFRESH_TTL_DAYS") or settings.gmail_oauth_refresh_ttl_days or 7)
        if token and ttl_days > 0:
            fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
            issued_at = await _resolve_refresh_issued_at(rc, fp, now)
            expires_at = issued_at + timedelta(days=ttl_days)
            hrs_oauth = (expires_at - now).total_seconds() / 3600
            if hrs_oauth <= _REMINDER_WINDOW_HOURS:
                oauth_key = f"gmail:oauth_expiry_reminded:{fp}"
                already = bool(await rc.get(oauth_key)) if rc else False
                if not already:
                    exp_ist = expires_at.astimezone(tz).strftime("%Y-%m-%d %H:%M IST")
                    status_lbl = "expired" if hrs_oauth <= 0 else f"~{hrs_oauth:.1f}h left"
                    alerts.append(
                        f"<li><strong>Gmail OAuth Refresh Token</strong> (Testing mode 7-day limit): "
                        f"{status_lbl} (estimated expiry <code>{exp_ist}</code>).</li>"
                    )
                    dedup_keys.append((oauth_key, 2 * 86400))

        if not alerts:
            return {"sent": False, "reason": "no_expiring_tokens"}

        subject = "[Aurelis Action Required] Gmail Watch / OAuth Token Expiring Soon"
        body = (
            "<h3>Aurelis Credential Expiry Reminder</h3>"
            "<p>The following Gmail integration token(s) expire within ~1 day (or need attention):</p>"
            f"<ul>{''.join(alerts)}</ul>"
            "<p><strong>How to renew:</strong><br>"
            "1. Re-generate <code>GMAIL_REFRESH_TOKEN</code> via Google OAuth 2.0 Playground (Offline + Server-side).<br>"
            "2. Update <code>GMAIL_REFRESH_TOKEN</code> &amp; <code>GMAIL_REFRESH_TOKEN_ISSUED_AT</code> in GitHub Secrets/Vars, Render, and local <code>backend/.env</code>.</p>"
        )
        await gmail_client.send_email(to=recipient, subject=subject, html_body=body)
        if rc:
            for k, ttl in dedup_keys:
                await rc.set(k, "1", ex=ttl)
        logger.info("gmail_expiry_reminder_sent", recipient=recipient, items=len(alerts))
        return {"sent": True, "recipient": recipient, "items": len(alerts)}
    except Exception as exc:
        logger.warning("gmail_expiry_reminder_failed", recipient=recipient, error=str(exc))
        return {"sent": False, "error": str(exc)}
    finally:
        if rc is not None:
            await rc.aclose()


async def renew_gmail_watch() -> dict:
    """Renew Gmail users.watch() lease, persist state, and check token expiry reminders."""
    result: dict = {}
    if not (os.getenv("GMAIL_TOPIC_NAME") or settings.gmail_topic_name):
        logger.info("gmail_watch_renewal_no_topic")
        result = {"active": False, "skipped": True, "reason": "no_topic"}
    else:
        try:
            res = await gmail_client.watch()
            now = datetime.now(timezone.utc)
            exp_ms = int(res.get("expiration", 0))
            expiration = (
                datetime.fromtimestamp(exp_ms / 1000.0, tz=timezone.utc)
                if exp_ms
                else now + timedelta(days=7)
            )
            history_id = str(res.get("historyId", "0"))

            async with async_session_factory() as sess:
                sess.add(GmailWatchState(
                    id=uuid.uuid4(),
                    history_id=history_id,
                    watch_expiration=expiration,
                    renewed_at=now,
                ))
                await sess.commit()

            logger.info("gmail_watch_state_persisted", history_id=history_id, expiration=expiration.isoformat())
            result = {"history_id": history_id, "expiration": expiration.isoformat()}
        except (HttpError, RefreshError) as exc:
            logger.warning("gmail_watch_renewal_skipped", topic=settings.gmail_topic_name, error=str(exc))
            result = {"active": False, "skipped": True, "error": str(exc)}

    result["reminder"] = await check_and_send_expiry_reminders()
    return result


if __name__ == "__main__":
    asyncio.run(renew_gmail_watch())
