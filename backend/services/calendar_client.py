"""services/calendar_client.py — Google Calendar API v3 client for clinic bookings."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from google.oauth2.credentials import Credentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.discovery import build

from core.config import settings
from core.logging import get_logger

logger = get_logger("calendar_client")
_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


class GoogleCalendarClient:
    def _creds(self):
        if getattr(settings, "google_service_account_json", None):
            info = json.loads(settings.google_service_account_json)
            return ServiceAccountCredentials.from_service_account_info(info, scopes=_SCOPES)
        if settings.google_sheets_service_account_file:
            return ServiceAccountCredentials.from_service_account_file(
                settings.google_sheets_service_account_file, scopes=_SCOPES
            )
        return Credentials(
            token=None,
            refresh_token=settings.gmail_refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.gmail_client_id,
            client_secret=settings.gmail_client_secret,
            scopes=_SCOPES,
        )

    @property
    def configured(self) -> bool:
        return bool(
            getattr(settings, "google_service_account_json", None)
            or settings.google_sheets_service_account_file
            or settings.gmail_refresh_token
        )

    def _service(self):
        return build("calendar", "v3", credentials=self._creds(), cache_discovery=False)

    async def create_event(
        self,
        *,
        summary: str,
        start_dt: datetime,
        duration_minutes: int = 45,
        description: str = "",
        attendee_emails: list[str] | None = None,
        event_id: str | None = None,
        calendar_id: str | None = None,
    ) -> str | None:
        if not self.configured:
            return None
        cal_id = calendar_id or settings.google_calendar_id or "primary"
        s_utc = start_dt if start_dt.tzinfo else start_dt.replace(tzinfo=timezone.utc)
        e_utc = s_utc + timedelta(minutes=duration_minutes)
        body: dict = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": s_utc.isoformat(), "timeZone": settings.clinic_timezone},
            "end": {"dateTime": e_utc.isoformat(), "timeZone": settings.clinic_timezone},
        }
        if event_id:
            body["id"] = event_id
        using_sa = bool(
            getattr(settings, "google_service_account_json", None)
            or settings.google_sheets_service_account_file
        )
        if attendee_emails and not using_sa:
            # Service accounts without Domain-Wide Delegation cannot invite attendees directly
            body["attendees"] = [{"email": e} for e in attendee_emails if e]

        loop = asyncio.get_running_loop()
        try:
            res = await loop.run_in_executor(
                None,
                lambda: self._service().events().insert(calendarId=cal_id, body=body).execute(),
            )
            ev_id = res.get("id")
            logger.info("gcal_event_created", event_id=ev_id)
            return f"gcal:{ev_id}" if ev_id else None
        except Exception as exc:
            if event_id and getattr(getattr(exc, "resp", None), "status", None) == 409:
                return f"gcal:{event_id}"
            logger.warning("gcal_create_failed", error=str(exc))
            return None

    async def patch_event(
        self,
        event_ref: str,
        *,
        start_dt: datetime,
        duration_minutes: int = 45,
        calendar_id: str | None = None,
    ) -> bool:
        if not self.configured or not event_ref.startswith("gcal:"):
            return False
        cal_id = calendar_id or settings.google_calendar_id or "primary"
        ev_id = event_ref[len("gcal:"):]
        s_utc = start_dt if start_dt.tzinfo else start_dt.replace(tzinfo=timezone.utc)
        e_utc = s_utc + timedelta(minutes=duration_minutes)
        body = {
            "start": {"dateTime": s_utc.isoformat(), "timeZone": settings.clinic_timezone},
            "end": {"dateTime": e_utc.isoformat(), "timeZone": settings.clinic_timezone},
        }
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: self._service().events().patch(calendarId=cal_id, eventId=ev_id, body=body).execute(),
            )
            logger.info("gcal_event_patched", event_id=ev_id)
            return True
        except Exception as exc:
            logger.warning("gcal_patch_failed", event_id=ev_id, error=str(exc))
            return False

    async def delete_event(self, event_ref: str, calendar_id: str | None = None) -> bool:
        if not self.configured or not event_ref.startswith("gcal:"):
            return False
        cal_id = calendar_id or settings.google_calendar_id or "primary"
        ev_id = event_ref[len("gcal:"):]
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: self._service().events().delete(calendarId=cal_id, eventId=ev_id).execute(),
            )
            logger.info("gcal_event_deleted", event_id=ev_id)
            return True
        except Exception as exc:
            if getattr(getattr(exc, "resp", None), "status", None) in (404, 410):
                return True
            logger.warning("gcal_delete_failed", event_id=ev_id, error=str(exc))
            return False


calendar_client = GoogleCalendarClient()
